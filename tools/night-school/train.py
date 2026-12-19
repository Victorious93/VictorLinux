"""Unsloth GPU worker: train only on an exported synthetic training JSONL."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

BASE = "Qwen/Qwen2.5-1.5B-Instruct"

def load_rows(path):
    raw = path.read_bytes()
    if len(raw) > 2_000_000:
        raise ValueError("Expected the small courier demo export")
    fingerprint = hashlib.sha256(raw).hexdigest()
    if path.stem != fingerprint:
        raise ValueError("Input filename must be its export SHA-256")
    data = [json.loads(line) for line in raw.splitlines()]
    if len(data) != 64 or len({r["case_id"] for r in data}) != 64:
        raise ValueError("Expected 64 unique verified training rows")
    if any(int(r["case_id"].split(":")[2]) not in range(4) for r in data):
        raise ValueError("Held-out templates cannot enter training")
    return data, fingerprint

def train(input_file, output, steps=60, export_gguf=False):
    data, fingerprint = load_rows(input_file)
    # Import Unsloth first, before transformers/TRL.
    from unsloth import FastLanguageModel
    import torch
    from datasets import Dataset
    from trl import SFTConfig, SFTTrainer

    if not torch.cuda.is_available():
        raise RuntimeError("Enable an NVIDIA GPU in Kaggle or use a compatible training host")
    if output.exists():
        raise FileExistsError("Use a fresh artifact directory")
    output.parent.mkdir(parents=True, exist_ok=True)
    stage = Path(tempfile.mkdtemp(prefix=".training-", dir=output.parent))
    try:
        model, tokenizer = FastLanguageModel.from_pretrained(
            model_name=BASE, max_seq_length=768, load_in_4bit=True)
        model = FastLanguageModel.get_peft_model(
            model, r=8, lora_alpha=16, lora_dropout=0, bias="none",
            target_modules=["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
            use_gradient_checkpointing="unsloth", random_state=42)
        rows = Dataset.from_list([{"messages": x["messages"]} for x in data])
        trainer = SFTTrainer(
            model=model, processing_class=tokenizer, train_dataset=rows,
            args=SFTConfig(output_dir=str(stage / "checkpoints"), max_length=768,
                           assistant_only_loss=False, per_device_train_batch_size=2,
                           gradient_accumulation_steps=4, learning_rate=1e-4,
                           max_steps=steps, logging_steps=5, packing=False,
                           report_to="none", save_strategy="no", seed=42))
        trainer.train()
        model.save_pretrained(stage / "adapter")
        tokenizer.save_pretrained(stage / "adapter")
        if export_gguf:
            # Export a merged candidate, avoiding cross-runtime adapter/base mismatches.
            model.save_pretrained_gguf(str(stage / "gguf"), tokenizer, quantization_method="q4_k_m")
        (stage / "manifest.json").write_text(json.dumps(
            {"base": BASE, "training_sha256": fingerprint, "steps": steps,
             "status": "trained_unverified", "gguf_requested": export_gguf}, indent=2))
        stage.rename(output)
    finally:
        if stage.exists():
            shutil.rmtree(stage)
    return output

if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--steps", type=int, default=60, choices=range(1, 1001), metavar="1..1000")
    p.add_argument("--gguf", action="store_true")
    p.add_argument("data", type=Path)
    args = p.parse_args()
    print(train(args.data, args.output, args.steps, args.gguf))
