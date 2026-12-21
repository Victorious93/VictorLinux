"""Merge a LoRA adapter, export GGUF, quantize, and register the file in the model library.

Dry-run writes a tiny synthetic GGUF fixture so CI never downloads a model. Registration
hashes the file with modellib and never selects or overwrites an existing model.
"""
import os
import struct
import subprocess

import finetune_presets as presets

try:
    import modellib
except ImportError:  # Debian package layout
    from victorlib import modellib

QUANTS = presets.QUANTS
FTYPE = {"Q4_K_M": 15, "Q5_K_M": 17, "Q8_0": 7}


class ExportError(ValueError):
    """Export or registration refused."""


def write_synthetic_gguf(path, quant="Q4_K_M", name="synthetic-finetune"):
    """Minimal GGUF v3 header plus padding. Enough for SHA-256 registration tests."""
    if quant not in QUANTS:
        raise ExportError(f"Unsupported quantization {quant}. Use one of: {', '.join(QUANTS)}")

    def s(text):
        raw = text.encode("utf-8")
        return struct.pack("<Q", len(raw)) + raw

    kvs = [
        ("general.architecture", 8, s("llama")),
        ("general.name", 8, s(name)),
        ("general.file_type", 4, struct.pack("<I", FTYPE[quant])),
        ("llama.block_count", 4, struct.pack("<I", 2)),
    ]
    body = b"".join(s(k) + struct.pack("<I", t) + v for k, t, v in kvs)
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"GGUF" + struct.pack("<IQQ", 3, 0, len(kvs)) + body + b"\0" * 64)
    return path


def _run_hook(argv, label, timeout=3600):
    if not argv:
        raise ExportError(f"No local {label} command configured. Pass --{label}-cmd or use --dry-run.")
    if not os.path.isfile(argv[0]) or not os.access(argv[0], os.X_OK):
        raise ExportError(f"{label} command is not an executable file: {argv[0]}")
    try:
        proc = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise ExportError(f"{label} failed: {e}") from e
    if proc.returncode != 0:
        tail = ((proc.stderr or proc.stdout) or "")[-400:]
        raise ExportError(f"{label} exited {proc.returncode}: {tail}")
    return {"returncode": 0}


def export_gguf(
    output_path,
    quant="Q4_K_M",
    dry_run=True,
    adapter_dir=None,
    base_model=None,
    merge_cmd=None,
    convert_cmd=None,
    quantize_cmd=None,
    library_path=None,
    register=True,
):
    quant = (quant or "").upper()
    if quant not in QUANTS:
        raise ExportError(f"Unsupported quantization {quant}. Use one of: {', '.join(QUANTS)}")
    output_path = os.path.abspath(output_path)
    if os.path.exists(output_path):
        raise ExportError(f"Refusing to overwrite existing file: {output_path}")
    work = {
        "ok": False,
        "dry_run": bool(dry_run),
        "quant": quant,
        "output": output_path,
        "promoted": False,
        "selected": False,
        "registered": False,
    }
    if dry_run:
        write_synthetic_gguf(output_path, quant=quant)
        work["synthetic"] = True
    else:
        if adapter_dir and not os.path.isdir(adapter_dir):
            raise ExportError(f"Adapter directory not found: {adapter_dir}")
        if base_model and not os.path.exists(base_model):
            raise ExportError(f"Base model not found: {base_model}")
        merged = output_path + ".merged"
        converted = output_path + ".f16.gguf"
        if os.path.exists(merged) or os.path.exists(converted):
            raise ExportError("Refusing to overwrite existing merge or convert intermediates")
        _run_hook(merge_cmd, "merge")
        _run_hook(convert_cmd, "convert")
        qcmd = list(quantize_cmd or [])
        if qcmd:
            _run_hook(qcmd, "quantize")
        if not os.path.isfile(output_path):
            raise ExportError("Quantizer did not produce the output GGUF")
        work["synthetic"] = False
    digest = modellib.sha256_file(output_path)
    work["sha256"] = digest
    work["size"] = os.path.getsize(output_path)
    if register:
        if not library_path:
            raise ExportError("Library path is required to register the exported GGUF")
        work["library"] = register_gguf(library_path, output_path, expected=digest)
        work["registered"] = True
    work["ok"] = True
    return work


def register_gguf(library_path, model_path, expected=None):
    """Hash into modellib. Refuse collisions. Never select or promote the model."""
    model_path = os.path.abspath(model_path)
    if not os.path.isfile(model_path):
        raise ExportError(f"GGUF not found: {model_path}")
    lib = modellib.Library(library_path)
    existing = lib.load()["models"]
    for path, entry in existing.items():
        if os.path.abspath(path) == model_path and entry:
            raise ExportError(f"Refusing to overwrite existing library entry: {model_path}")
    integrity = lib.hash_model(model_path, expected=expected)
    if integrity.get("state") == "mismatch":
        raise ExportError("SHA-256 mismatch while registering the exported GGUF")
    entry = lib.entry(model_path)
    return {
        "path": model_path,
        "sha256": (entry.get("hash") or {}).get("sha256"),
        "integrity": integrity,
        "settings": entry.get("settings"),
        "promoted": False,
        "selected": False,
    }


def plan_export(quant, output_path):
    return {
        "quant": quant,
        "output": output_path,
        "steps": ["merge-adapter", "convert-gguf", f"quantize-{quant}", "sha256-register"],
        "promoted": False,
        "note": "Dry-run writes a synthetic GGUF. Real merge/convert/quantize needs owner-local binaries.",
    }
