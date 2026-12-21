# Small-LLM LoRA/QLoRA fine-tuning and GGUF export

Owner-local pipeline for **0.5B–8B** chat, instruction, and tool-call models. Training and export stay on this PC. Nothing is downloaded, nothing is sent to a cloud, and a finished GGUF is **registered, not promoted**.

This is software in the tree. It has **not** been run on a physical Radeon RX 6800 XT.

## Hardware assumptions

| Item | Design target |
|---|---|
| GPU | AMD Radeon RX 6800 XT, 16 GB VRAM, `gfx1030`, ROCm/HIP |
| ROCm note | `gfx1030` often needs `HSA_OVERRIDE_GFX_VERSION=10.3.0` |
| System RAM | 16 GB |
| Host OS for the physical target | Ubuntu 24.04 (the VictorLinux images are Arch/Debian live systems) |
| Not used | CUDA-only flags, NVIDIA trainer defaults, automatic model downloads |

Presets refuse CUDA backends and CUDA device flags. Inference on this card can still use Vulkan; **training** presets are written for ROCm.

## What you need already on disk

- A JSONL dataset you prepared
- A base model directory or file the local trainer understands
- A local trainer executable (owner-installed). VictorLinux does not fetch Unsloth, PyTorch, or weights
- For a real GGUF export: local merge, convert, and quantize binaries (`llama.cpp` tools you already have)

Dry-run needs none of the trainer binaries. It validates the dataset, runs preflight, writes a `TRAINING_RECEIPT` v1 log, and can emit a tiny synthetic GGUF for registration tests.

## Commands

Arch edition:

```sh
victor-finetune dataset validate train.jsonl
victor-finetune dataset prepare train.jsonl --out train.normalized.jsonl
victor-finetune preset list
victor-finetune preset show 7B-8B
victor-finetune preflight --tier 3B-4B
victor-finetune train --dataset train.jsonl --tier 3B-4B --output ./run1 --dry-run
victor-finetune export --out ./model-Q4_K_M.gguf --quant Q4_K_M --dry-run --library "$VICTOR_DATA/config/library.json"
```

Debian edition (`victor-ctl` feature group `finetune`):

```sh
victor-ctl finetune dataset validate train.jsonl
victor-ctl finetune preset show 0.5B-1.5B
victor-ctl finetune preflight --tier 7B-8B
victor-ctl finetune train --dataset train.jsonl --tier 0.5B-1.5B --output ./run1 --dry-run
victor-ctl finetune export --out ./model-Q5_K_M.gguf --quant Q5_K_M --dry-run --library "$VICTOR_DATA/settings/library.json"
```

A real trainer run is opt-in: omit `--dry-run` and pass `--trainer /path/to/local-trainer`. The runner executes that file with no shell. If the trainer is missing, the job fails closed and still writes a failed receipt.

## Dataset rules

Accepted JSONL shapes:

- **chat:** `{"messages":[{"role":"user","content":"..."},{"role":"assistant","content":"..."}]}`
- **instruction:** `{"instruction":"...","input":"...","output":"..."}` (`input` may be empty)
- **tool-call:** chat `messages` plus `tools` and/or `tool_calls`

The validator reports record counts, detected format, malformed lines, and character/token length stats (min / median / p95 / max). Token counts are a character estimate (`chars/4`); no tokenizer is downloaded.

Secret lint is **fail-closed**. API keys, GitHub tokens, private keys, bearer tokens, Hugging Face tokens, Slack tokens, AWS access key ids, and password assignments reject the file. Reports name the line and the kind of secret; they do not print the secret.

`prepare` writes normalized chat JSONL (mode 0600).

## Presets (16 GB VRAM, 16 GB RAM)

| Tier | Method | Rank / alpha | Micro-batch × accum | Seq cap | Notes |
|---|---|---|---|---|---|
| 0.5B–1.5B | LoRA bf16/fp16 if preflight agrees | 16 / 32 | 2 × 8 | 2048 | Gradient checkpointing on |
| 3B–4B | QLoRA 4-bit | 16 / 32 | 1 × 16 | 2048 | bf16 LoRA blocked |
| 7B–8B | QLoRA 4-bit | 8 / 16 | 1 × 16 | 1024 | bf16 LoRA blocked |

Target modules: `q_proj`, `k_proj`, `v_proj`, `o_proj`, `gate_proj`, `up_proj`, `down_proj`.

Preflight checks VRAM, RAM, disk, backend, sequence/batch caps, and CUDA flags. Estimates are conservative and are not a measurement from the RX 6800 XT.

## Training receipts

Jobs write `receipt.jsonl` using the existing [TRAINING_RECEIPT v1](../fleet/experiments/TRAINING_RECEIPT.md) schema:

- fields: `version`, `synthetic`, `run_id`, `revision`, `stage`, `progress`
- `run_id` matches `synthetic-[a-z0-9]{1,32}`
- revisions increase; progress does not go backwards; terminal states are final

The receipt format stays the synthetic Training Center contract. A completed receipt does **not** mean the model was evaluated, promoted, or selected. Phone monitoring and start/stop of real training are still unverified.

## GGUF export and library registration

Quantization presets: `Q4_K_M`, `Q5_K_M`, `Q8_0`.

Registration uses the shared `modellib.py` SHA-256 library (Arch `config/library.json`, Debian `settings/library.json`):

- refuses to overwrite an existing output file
- refuses to overwrite an existing library entry
- does **not** change the active/default model
- does **not** write remembered runtime settings

Phone and fleet apps can later import the GGUF through the existing model library. That handoff is optional.

## What has not been tested

- Physical RX 6800 XT / ROCm training or export
- A real Unsloth, PEFT, or llama.cpp quantize run
- ISO boot with these commands
- Automatic promotion (intentionally absent)

Unit tests use synthetic JSONL, synthetic GGUF headers, dry-run receipts, and mock trainer/quantizer hooks.
