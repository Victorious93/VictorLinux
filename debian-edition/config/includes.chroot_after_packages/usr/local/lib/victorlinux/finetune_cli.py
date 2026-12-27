"""Shared CLI verbs for Arch victor-finetune and Debian victor-ctl finetune."""
import argparse
import json
import os
import sys

import finetune_dataset as dataset
import finetune_export as export
import finetune_job as job
import finetune_presets as presets
import model_package as package
import task_adapter as adapter


class CliError(ValueError):
    pass


def add_commands(subparsers):
    ds = subparsers.add_parser("dataset", help="validate or prepare a JSONL dataset")
    dss = ds.add_subparsers(dest="dataset_cmd", required=True)
    val = dss.add_parser("validate", help="validate chat, instruction, or tool-call JSONL")
    val.add_argument("path")
    prep = dss.add_parser("prepare", help="validate and write normalized chat JSONL")
    prep.add_argument("path")
    prep.add_argument("--out", required=True)

    pr = subparsers.add_parser("preset", help="inspect 16 GB ROCm LoRA/QLoRA presets")
    prs = pr.add_subparsers(dest="preset_cmd", required=True)
    prs.add_parser("list")
    show = prs.add_parser("show")
    show.add_argument("tier")
    show.add_argument("--dry-run", action="store_true")

    pf = subparsers.add_parser("preflight", help="check VRAM, RAM, disk, and ROCm backend")
    pf.add_argument("--tier", required=True)
    pf.add_argument("--vram-total-mib", type=int)
    pf.add_argument("--vram-free-mib", type=int)
    pf.add_argument("--ram-total-mib", type=int)
    pf.add_argument("--ram-available-mib", type=int)
    pf.add_argument("--disk-free-mib", type=int)
    pf.add_argument("--backend", default=None)
    pf.add_argument("--flag", action="append", default=[])

    tr = subparsers.add_parser("train", help="owner-local training job with TRAINING_RECEIPT v1")
    tr.add_argument("--dataset", required=True)
    tr.add_argument("--tier", required=True)
    tr.add_argument("--output", required=True)
    tr.add_argument("--base-model")
    tr.add_argument("--dry-run", action="store_true")
    tr.add_argument("--trainer")
    tr.add_argument("--trainer-arg", action="append", default=[])
    tr.add_argument("--flag", action="append", default=[])
    tr.add_argument("--vram-total-mib", type=int)
    tr.add_argument("--vram-free-mib", type=int)
    tr.add_argument("--ram-total-mib", type=int)
    tr.add_argument("--ram-available-mib", type=int)
    tr.add_argument("--disk-free-mib", type=int)
    tr.add_argument("--backend", default=None)

    ex = subparsers.add_parser("export", help="merge, convert, quantize, and register a GGUF")
    ex.add_argument("--out", required=True)
    ex.add_argument("--quant", default="Q4_K_M", choices=list(presets.QUANTS))
    ex.add_argument("--dry-run", action="store_true")
    ex.add_argument("--adapter")
    ex.add_argument("--base-model")
    ex.add_argument("--library")
    ex.add_argument("--merge-cmd", nargs="+")
    ex.add_argument("--convert-cmd", nargs="+")
    ex.add_argument("--quantize-cmd", nargs="+")
    ex.add_argument("--no-register", action="store_true")

    ad = subparsers.add_parser("adapter", help="build a LoRA task adapter package (sms-reply, urgency, file-category)")
    ads = ad.add_subparsers(dest="adapter_cmd", required=True)
    ab = ads.add_parser("build", help="dataset -> task adapter package; --dry-run needs no GPU or downloads")
    ab.add_argument("--task", required=True)
    ab.add_argument("--dataset", required=True)
    ab.add_argument("--output", required=True)
    ab.add_argument("--base-model-id", choices=sorted(adapter.BASE_CANDIDATES))
    ab.add_argument("--base-model", help="local base model file or folder to hash")
    ab.add_argument("--base-config", help="JSON with shared_base_model")
    ab.add_argument("--dry-run", action="store_true")
    ab.add_argument("--trainer")
    ab.add_argument("--trainer-arg", action="append", default=[])
    ab.add_argument("--license", dest="license_id")
    ab.add_argument("--min-ram-mb", type=int, default=adapter.DEFAULT_MIN_RAM_MB)
    ab.add_argument("--eval-score", action="append", default=[])
    ab.add_argument("--sign-key", help="Ed25519 private key PEM kept outside the repo")
    ab.add_argument("--vram-total-mib", type=int)
    ab.add_argument("--vram-free-mib", type=int)
    ab.add_argument("--ram-total-mib", type=int)
    ab.add_argument("--ram-available-mib", type=int)
    ab.add_argument("--disk-free-mib", type=int)
    ab.add_argument("--backend", default=None)
    ac = ads.add_parser("config", help="show the shared base model config")
    ac.add_argument("--base-config")
    ads.add_parser("tasks", help="list known tasks")

    pk = subparsers.add_parser("package", help="sign or validate a model package")
    pks = pk.add_subparsers(dest="package_cmd", required=True)
    ps = pks.add_parser("sign", help="sign manifest.json with an Ed25519 private key")
    ps.add_argument("dir")
    ps.add_argument("--sign-key", required=True)
    pv = pks.add_parser("validate", help="check manifest, hashes, license and signature")
    pv.add_argument("dir")
    pv.add_argument("--trusted-key", help="trusted Ed25519 public (or private) key PEM")
    pv.add_argument("--allow-unsigned", action="store_true")
    pv.add_argument("--refuse-synthetic", action="store_true")


def _mib(value):
    return None if value is None else int(value) * 1024 * 1024


def host_from_args(a):
    overrides = {}
    mapping = {
        "vram_total": _mib(getattr(a, "vram_total_mib", None)),
        "vram_free": _mib(getattr(a, "vram_free_mib", None)),
        "ram_total": _mib(getattr(a, "ram_total_mib", None)),
        "ram_available": _mib(getattr(a, "ram_available_mib", None)),
        "disk_free": _mib(getattr(a, "disk_free_mib", None)),
        "backend": getattr(a, "backend", None),
    }
    for key, value in mapping.items():
        if value is not None:
            overrides[key] = value
    if overrides.get("backend") == "rocm":
        overrides.setdefault("gpu_vendor", "amd")
        overrides.setdefault("gfx", presets.GFX)
    facts = presets.probe_host(overrides or None)
    if overrides:
        facts.update(overrides)
    return facts


def default_library():
    data = os.environ.get("VICTOR_DATA")
    if data:
        settings = os.path.join(data, "settings")
        config = os.path.join(data, "config")
        if os.path.isdir(settings) or not os.path.isdir(config):
            return os.path.join(settings, "library.json")
        return os.path.join(config, "library.json")
    return os.path.join(os.getcwd(), "library.json")


def handle(args):
    cmd = args.cmd
    if cmd == "dataset":
        if args.dataset_cmd == "validate":
            return dataset.validate_jsonl(args.path)
        return dataset.validate_jsonl(args.path, prepare_path=args.out)
    if cmd == "preset":
        if args.preset_cmd == "list":
            return {"presets": presets.list_presets(), "hardware": "16 GB VRAM gfx1030 ROCm, 16 GB RAM"}
        return presets.preset_for(args.tier, dry_run=args.dry_run)
    if cmd == "preflight":
        facts = host_from_args(args)
        try:
            return presets.preflight(args.tier, facts=facts, extra_flags=args.flag)
        except presets.PreflightError:
            # Re-run without raising so the CLI can print diagnostics, then fail.
            raise
    if cmd == "train":
        facts = None
        if any(getattr(args, n, None) is not None for n in (
            "vram_total_mib", "vram_free_mib", "ram_total_mib", "ram_available_mib", "disk_free_mib", "backend"
        )):
            facts = host_from_args(args)
        return job.run_job(
            args.dataset, args.tier, args.output, dry_run=args.dry_run, trainer=args.trainer,
            trainer_args=args.trainer_arg, host_facts=facts, extra_flags=args.flag, base_model=args.base_model,
        )
    if cmd == "export":
        library = None if args.no_register else (args.library or default_library())
        return export.export_gguf(
            args.out, quant=args.quant, dry_run=args.dry_run, adapter_dir=args.adapter,
            base_model=args.base_model, merge_cmd=args.merge_cmd, convert_cmd=args.convert_cmd,
            quantize_cmd=args.quantize_cmd, library_path=library, register=not args.no_register,
        )
    if cmd == "adapter":
        if args.adapter_cmd == "config":
            return adapter.load_base_config(args.base_config)
        if args.adapter_cmd == "tasks":
            return {"tasks": adapter.KNOWN_TASKS}
        return adapter.build_task_adapter(
            args.task, args.dataset, args.output, base_model_id=args.base_model_id,
            base_model_path=args.base_model, base_config=args.base_config, dry_run=args.dry_run,
            trainer=args.trainer, trainer_args=args.trainer_arg, license_id=args.license_id,
            host_facts=host_from_args(args) if any(getattr(args, n, None) is not None for n in (
                "vram_total_mib", "vram_free_mib", "ram_total_mib", "ram_available_mib", "disk_free_mib", "backend"
            )) else None,
            min_ram_mb=args.min_ram_mb, eval_scores=adapter.parse_scores(args.eval_score), sign_key=args.sign_key,
        )
    if cmd == "package":
        if args.package_cmd == "sign":
            return package.sign_package(args.dir, args.sign_key)
        report = package.validate_package(
            args.dir, public_key_path=args.trusted_key, require_signature=not args.allow_unsigned,
            allow_synthetic=not args.refuse_synthetic,
        )
        if not report["ok"]:
            raise package.PackageError("Package invalid: " + "; ".join(report["errors"]))
        return report
    raise CliError(f"unknown command {cmd}")


def build_parser(prog):
    ap = argparse.ArgumentParser(prog=prog, description="Owner-local small-LLM LoRA/QLoRA and GGUF export")
    ap.add_argument("--json", action="store_true")
    sp = ap.add_subparsers(dest="cmd", required=True)
    add_commands(sp)
    return ap


def main(argv=None, prog="victor-finetune"):
    args = build_parser(prog).parse_args(argv)
    try:
        result = handle(args)
    except (CliError, dataset.DatasetError, presets.PreflightError, job.JobError, export.ExportError, adapter.AdapterError, package.PackageError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    if args.json or not isinstance(result, str):
        print(json.dumps(result, indent=2, default=str))
    else:
        print(result)
    return 0
