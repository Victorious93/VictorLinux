"""Owner-local LoRA/QLoRA job runner that emits TRAINING_RECEIPT v1 frames.

No HTTP listener, no remote trigger, no cloud fallback. Receipts use the existing
fail-closed schema in training_receipt.py (synthetic wire format, monotonic revision).
"""
import hashlib
import json
import os
import subprocess
import time

import finetune_dataset as dataset
import finetune_presets as presets
import training_receipt as receipt

MAX_TRAINER_OUTPUT = 64 * 1024
DEFAULT_TIMEOUT = 24 * 3600


class JobError(ValueError):
    """Training job refused or failed."""


def make_run_id(seed):
    digest = hashlib.sha256(str(seed).encode("utf-8")).hexdigest()[:16]
    return "synthetic-" + digest


class ReceiptLog:
    """Append-only monotonic TRAINING_RECEIPT v1 writer."""

    def __init__(self, path, run_id):
        self.path = path
        self.run_id = run_id
        self.previous = None
        self.revision = 0
        self.frames = []

    def emit(self, stage, progress):
        self.revision += 1
        frame = receipt._validate({
            "version": receipt.VERSION,
            "synthetic": True,
            "run_id": self.run_id,
            "revision": self.revision,
            "stage": stage,
            "progress": progress,
        })
        if not receipt.accepts(self.previous, frame, self.run_id):
            raise JobError("Receipt would regress or rewrite a terminal state")
        payload = receipt.encode(frame)
        receipt.decode(payload)
        parent = os.path.dirname(os.path.abspath(self.path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = f"{self.path}.tmp{os.getpid()}"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            for old in self.frames:
                f.write(receipt.encode(old) + b"\n")
            f.write(payload + b"\n")
        os.replace(tmp, self.path)
        self.previous = frame
        self.frames.append(frame)
        return frame


def _write_json(path, obj):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(obj, f, indent=2, sort_keys=True)
        f.write("\n")
    os.replace(tmp, path)


def _refuse_http_trigger():
    for key in ("VICTOR_FINETUNE_HTTP", "VICTOR_TRAIN_LISTEN"):
        if os.environ.get(key):
            raise JobError("Training jobs are owner-local only; HTTP triggers are refused.")


def run_job(
    dataset_path,
    tier,
    output_dir,
    dry_run=True,
    trainer=None,
    trainer_args=None,
    host_facts=None,
    extra_flags=None,
    base_model=None,
    timeout=DEFAULT_TIMEOUT,
):
    """Validate, preflight, optionally invoke a local trainer, always emit receipts."""
    _refuse_http_trigger()
    output_dir = os.path.abspath(output_dir)
    os.makedirs(output_dir, mode=0o700, exist_ok=True)
    receipt_path = os.path.join(output_dir, "receipt.jsonl")
    report_path = os.path.join(output_dir, "job.json")
    run_id = make_run_id(f"{dataset_path}|{tier}|{output_dir}|{time.time_ns()}")
    log = ReceiptLog(receipt_path, run_id)
    log.emit("queued", None)
    total = 3
    result = {
        "ok": False,
        "dry_run": bool(dry_run),
        "run_id": run_id,
        "receipt": receipt_path,
        "promoted": False,
        "selected": False,
    }
    try:
        log.emit("running", {"done": 0, "total": total})
        prepared = os.path.join(output_dir, "dataset.normalized.jsonl")
        ds = dataset.validate_jsonl(dataset_path, prepare_path=prepared, fail_on_secrets=True)
        log.emit("running", {"done": 1, "total": total})
        cfg = presets.preset_for(tier, dry_run=dry_run)
        pf = presets.preflight(tier, facts=host_facts, config=cfg, extra_flags=extra_flags, disk_path=output_dir)
        log.emit("running", {"done": 2, "total": total})
        trainer_result = None
        if dry_run:
            trainer_result = {"invoked": False, "reason": "dry-run"}
        else:
            trainer_result = _invoke_trainer(
                trainer, trainer_args, cfg, prepared, output_dir, base_model, timeout
            )
        log.emit("completed", {"done": total, "total": total})
        result.update({
            "ok": True,
            "dataset": ds,
            "preflight": pf,
            "preset": cfg,
            "trainer": trainer_result,
            "stage": "completed",
        })
        _write_json(report_path, result)
        result["report"] = report_path
        return result
    except Exception as e:
        progress = log.previous["progress"] if log.previous and log.previous.get("progress") else {"done": 0, "total": total}
        if log.previous is None or log.previous["stage"] not in receipt.TERMINAL:
            try:
                if log.previous and log.previous["stage"] == "queued":
                    log.emit("running", {"done": 0, "total": total})
                    progress = {"done": 0, "total": total}
                log.emit("failed", progress)
            except Exception:
                pass
        result.update({"ok": False, "error": str(e), "stage": "failed"})
        try:
            _write_json(report_path, result)
        except OSError:
            pass
        if isinstance(e, (JobError, dataset.DatasetError, presets.PreflightError)):
            raise
        raise JobError(str(e)) from e


def _invoke_trainer(trainer, trainer_args, cfg, dataset_path, output_dir, base_model, timeout):
    if not trainer:
        raise JobError(
            "No local trainer command was configured. Pass --trainer PATH, or use --dry-run. "
            "VictorLinux does not download a trainer."
        )
    if not os.path.isfile(trainer) or not os.access(trainer, os.X_OK):
        raise JobError(f"Trainer is not an executable file: {trainer}")
    argv = [trainer]
    if trainer_args:
        argv.extend(list(trainer_args))
    env = os.environ.copy()
    env.update(cfg.get("env") or {})
    env["VICTOR_FINETUNE_DATASET"] = dataset_path
    env["VICTOR_FINETUNE_OUTPUT"] = output_dir
    env["VICTOR_FINETUNE_TIER"] = cfg["tier"]
    if base_model:
        env["VICTOR_FINETUNE_BASE"] = base_model
    try:
        proc = subprocess.run(
            argv, cwd=output_dir, env=env, capture_output=True, text=True, timeout=timeout, check=False
        )
    except subprocess.TimeoutExpired as e:
        raise JobError(f"Trainer timed out after {timeout}s") from e
    except OSError as e:
        raise JobError(f"Trainer failed to start: {e}") from e
    out = ((proc.stdout or "") + (proc.stderr or ""))[-MAX_TRAINER_OUTPUT:]
    if proc.returncode != 0:
        raise JobError(f"Trainer exited {proc.returncode}: {out.strip() or 'no output'}")
    return {"invoked": True, "returncode": proc.returncode, "output_tail": out[-2000:]}
