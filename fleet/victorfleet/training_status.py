"""Read-only Training Center status for paired phones.

The owner may point the coordinator at one TRAINING_RECEIPT v1 log (``training_receipt_path``
in config.json), such as the ``receipt.jsonl`` that ``victor-finetune`` or Night School writes.
A paired device can then read the last accepted receipt: run ID, revision, stage and progress.
Nothing here starts, stops or changes a run, and no path, text, model name or credential is
returned. Off until the owner sets the path.
"""
import os
import stat

from . import training_receipt as receipt

VERSION = 1
MAX_LOG_BYTES = 256 << 10
MAX_FRAMES = 2000


def _read_bounded(path):
    """The file's bytes and mtime, or a reason. Refuses links, non-regular files and large files."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    try:
        fd = os.open(path, flags)
    except FileNotFoundError:
        return None, None, "no_receipt_yet"
    except OSError:
        return None, None, "unreadable"
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return None, None, "unreadable"
        if st.st_size > MAX_LOG_BYTES:
            return None, None, "too_large"
        chunks, total = [], 0
        while True:
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_LOG_BYTES:
                return None, None, "too_large"
            chunks.append(chunk)
        return b"".join(chunks), int(st.st_mtime * 1000), None
    finally:
        os.close(fd)


def latest(lines):
    """The last accepted frame of the last run in the log, or raise ValueError.

    Every line must decode. The frames of the newest run (the run ID on the last line) must form
    an accepted sequence; an older run earlier in the log is ignored but must still be valid.
    """
    frames = [receipt.decode(line) for line in lines]
    if not frames:
        return None
    if len(frames) > MAX_FRAMES:
        raise ValueError("Too many receipts")
    run_id = frames[-1]["run_id"]
    previous = None
    for frame in frames:
        if frame["run_id"] != run_id:
            continue
        if not receipt.accepts(previous, frame, run_id):
            raise ValueError("Receipt sequence regresses")
        previous = frame
    return previous


def status(path, now_ms):
    """The wire reply for GET /v1/training/receipt."""
    out = {"version": VERSION, "configured": bool(path), "receipt": None, "read_ms": int(now_ms)}
    if not path:
        return out
    data, mtime_ms, reason = _read_bounded(path)
    if reason:
        out["reason"] = reason
        return out
    lines = [line for line in data.split(b"\n") if line.strip()]
    try:
        out["receipt"] = latest(lines)
    except ValueError:
        out["reason"] = "invalid"
        return out
    if out["receipt"] is None:
        out["reason"] = "no_receipt_yet"
    else:
        out["updated_ms"] = mtime_ms
    return out
