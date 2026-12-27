"""Task-adapter pipeline: turn a dataset into a LoRA adapter package for a named task.

Example tasks: `sms-reply`, `urgency`, `file-category`. The pipeline reuses the
owner-local fine-tuning job (dataset validation with fail-closed secret lint,
ROCm presets, TRAINING_RECEIPT v1) and then writes a signed-package directory
(see model_package.py).

Dry-run needs no GPU, no trainer and no downloads. It validates the dataset, runs
preflight, writes receipts, and writes a small synthetic adapter marked
`synthetic: true` so packaging and validation can be tested end to end.

The shared base model is Qwen3 0.6B or Qwen3 0.8B (both Apache-2.0). Which one is
picked later by a phone test, so the base config keeps `shared_base_model` unset
until then. Nothing here downloads a model.
"""
import hashlib
import json
import os
import re

import finetune_dataset as dataset
import finetune_job as job
import finetune_presets as presets
import model_package as pkg

TASK_RE = pkg.TASK_RE
KNOWN_TASKS = {
    "sms-reply": "Draft a text reply for the owner to approve. Never sends.",
    "urgency": "Label how urgent a message is.",
    "file-category": "Sort a file into a category.",
}
BASE_CANDIDATES = {
    "qwen3-0.6b": {"license": "Apache-2.0", "tier": "0.5B-1.5B"},
    "qwen3-0.8b": {"license": "Apache-2.0", "tier": "0.5B-1.5B"},
}
DEFAULT_BASE_CONFIG = {
    "shared_base_model": None,
    "selection": "pending-phone-test",
    "candidates": sorted(BASE_CANDIDATES),
    "license": "Apache-2.0",
}
SYNTHETIC_HEADER = b"VICTOR-SYNTHETIC-LORA v1 (dry-run, not trained)\n"
DEFAULT_MIN_RAM_MB = 1200


class AdapterError(ValueError):
    """Task adapter request refused."""


def check_task(task):
    if not isinstance(task, str) or not TASK_RE.match(task):
        raise AdapterError("Task must be lowercase letters, digits and dashes, 2 to 48 characters")
    return task


def load_base_config(path=None):
    cfg = dict(DEFAULT_BASE_CONFIG)
    if path:
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as e:
            raise AdapterError("Base config is not readable JSON") from e
        if not isinstance(data, dict):
            raise AdapterError("Base config must be an object")
        unknown = set(data) - set(DEFAULT_BASE_CONFIG)
        if unknown:
            raise AdapterError("Unknown base config fields: " + ", ".join(sorted(unknown)))
        cfg.update(data)
    chosen = cfg.get("shared_base_model")
    if chosen is not None and chosen not in BASE_CANDIDATES:
        raise AdapterError("shared_base_model must be qwen3-0.6b, qwen3-0.8b, or null until the phone test")
    return cfg


def resolve_base(base_model_id, base_config=None):
    cfg = load_base_config(base_config)
    chosen = base_model_id or cfg.get("shared_base_model")
    if not chosen:
        raise AdapterError(
            "No base model chosen. Pass --base-model-id qwen3-0.6b or qwen3-0.8b, "
            "or set shared_base_model after the phone test"
        )
    low = chosen.lower()
    if any(m in low for m in pkg.BLOCKED_BASE_MARKERS):
        raise AdapterError("That base model is non-commercial and is not allowed")
    if chosen not in BASE_CANDIDATES:
        raise AdapterError("Base model must be one of: " + ", ".join(sorted(BASE_CANDIDATES)))
    return chosen, BASE_CANDIDATES[chosen]


def _hash_path(path):
    if os.path.isfile(path):
        return pkg.sha256_file(path)
    if os.path.isdir(path):
        h = hashlib.sha256()
        for root, dirs, files in os.walk(path):
            dirs.sort()
            for name in sorted(files):
                full = os.path.join(root, name)
                if os.path.islink(full) or not os.path.isfile(full):
                    continue
                h.update(os.path.relpath(full, path).encode("utf-8") + b"\0")
                h.update(pkg.sha256_file(full).encode("ascii") + b"\n")
        return h.hexdigest()
    raise AdapterError("Base model path not found")


def _find_adapter(output_dir):
    for name in ("adapter_model.safetensors", "adapter_model.bin", "adapter.gguf"):
        p = os.path.join(output_dir, name)
        if os.path.isfile(p):
            return p
    return None


def build_task_adapter(
    task,
    dataset_path,
    output_dir,
    base_model_id=None,
    base_model_path=None,
    base_config=None,
    dry_run=True,
    trainer=None,
    trainer_args=None,
    host_facts=None,
    license_id=None,
    min_ram_mb=DEFAULT_MIN_RAM_MB,
    eval_scores=None,
    sign_key=None,
):
    """Build a task adapter package. Returns a report dict."""
    task = check_task(task)
    base_id, base_info = resolve_base(base_model_id, base_config)
    license_id = license_id or base_info["license"]
    if license_id not in pkg.ALLOWED_LICENSES:
        raise AdapterError(f"License {license_id!r} is not cleared")
    if not isinstance(min_ram_mb, int) or min_ram_mb <= 0:
        raise AdapterError("min_ram_mb must be a positive integer")
    output_dir = os.path.abspath(output_dir)
    if os.path.exists(os.path.join(output_dir, "package")):
        raise AdapterError("Output already has a package directory; refusing to overwrite")

    train_dir = os.path.join(output_dir, "train")
    trained = job.run_job(
        dataset_path, base_info["tier"], train_dir, dry_run=dry_run, trainer=trainer,
        trainer_args=trainer_args, host_facts=host_facts, base_model=base_model_path,
    )

    if base_model_path:
        base_sha = _hash_path(base_model_path)
        hash_source = "file"
    elif dry_run:
        base_sha = hashlib.sha256(("id-only:" + base_id).encode("utf-8")).hexdigest()
        hash_source = "id-only-dry-run"
    else:
        raise AdapterError("A real run needs --base-model pointing at the local base model so it can be hashed")

    package_dir = os.path.join(output_dir, "package")
    os.makedirs(package_dir, mode=0o755)
    if dry_run:
        adapter_name = "adapter.synthetic"
        blob = SYNTHETIC_HEADER + json.dumps(
            {"task": task, "base_model": base_id, "dataset_sha256": pkg.sha256_file(dataset_path)},
            sort_keys=True,
        ).encode("utf-8") + b"\n"
        with open(os.path.join(package_dir, adapter_name), "wb") as f:
            f.write(blob)
    else:
        found = _find_adapter(train_dir)
        if not found:
            raise AdapterError("Trainer finished but no adapter file was found in the training output")
        adapter_name = "adapter" + os.path.splitext(found)[1]
        with open(found, "rb") as src, open(os.path.join(package_dir, adapter_name), "wb") as dst:
            dst.write(src.read())

    manifest = pkg.build_manifest(
        task, base_id, base_sha, adapter_name, pkg.sha256_file(os.path.join(package_dir, adapter_name)),
        license_id, min_ram_mb, eval_scores=None if dry_run else eval_scores, synthetic=bool(dry_run), base_hash_source=hash_source,
    )
    pkg.write_manifest(package_dir, manifest)
    signed = None
    if sign_key:
        signed = pkg.sign_package(package_dir, sign_key)
    validation = pkg.validate_package(package_dir, require_signature=bool(sign_key))
    return {
        "ok": bool(validation["ok"]),
        "dry_run": bool(dry_run),
        "task": task,
        "task_note": KNOWN_TASKS.get(task, "custom task"),
        "base_model": base_id,
        "base_hash_source": hash_source,
        "package": package_dir,
        "signed": bool(signed),
        "validation": validation,
        "training": {"run_id": trained.get("run_id"), "receipt": trained.get("receipt"), "stage": trained.get("stage")},
        "downloaded": False,
        "gpu_used": False if dry_run else None,
        "promoted": False,
    }


def parse_scores(items):
    scores = {}
    for item in items or []:
        if "=" not in item:
            raise AdapterError("Eval scores look like name=0.9")
        name, value = item.split("=", 1)
        name = name.strip()
        if not re.match(r"^[a-z][a-z0-9_-]{0,31}$", name):
            raise AdapterError("Eval score names are short lowercase words")
        try:
            scores[name] = float(value)
        except ValueError as e:
            raise AdapterError("Eval score must be a number") from e
    return scores
