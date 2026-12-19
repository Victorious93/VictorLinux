"""Read-only wire fixture for a synthetic Training Center run; no trainer or network."""

import argparse
import json
import re

MAX_BYTES = 4096
MAX_COUNT = 1_000_000
VERSION = 1
STAGES = ("queued", "running", "completed", "failed", "cancelled")
TERMINAL = frozenset(STAGES[2:])
FIELDS = {"version", "synthetic", "run_id", "revision", "stage", "progress"}


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _validate(frame):
    if not isinstance(frame, dict) or frame.keys() != FIELDS:
        raise ValueError("Unexpected receipt fields")
    run_id, stage, progress = (frame[k] for k in ("run_id", "stage", "progress"))
    if (
        not _integer(frame["version"], VERSION, VERSION)
        or frame["synthetic"] is not True
        or not isinstance(run_id, str)
        or not re.fullmatch(r"synthetic-[a-z0-9]{1,32}", run_id)
        or not _integer(frame["revision"], 1, MAX_COUNT)
        or stage not in STAGES
    ):
        raise ValueError("Invalid synthetic receipt")
    if progress is not None:
        if not isinstance(progress, dict) or progress.keys() != {"done", "total"}:
            raise ValueError("Invalid progress fields")
        done, total = progress["done"], progress["total"]
        if not _integer(total, 1, MAX_COUNT) or not _integer(done, 0, total):
            raise ValueError("Invalid progress counts")
    if stage == "queued" and progress is not None:
        raise ValueError("Queued progress must be unknown")
    if stage == "completed" and (progress is None or progress["done"] != progress["total"]):
        raise ValueError("Completion requires full progress")
    return frame


def encode(frame):
    return json.dumps(_validate(frame), separators=(",", ":"), sort_keys=True).encode("ascii")


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate receipt field")
        result[key] = value
    return result


def decode(payload):
    if not isinstance(payload, bytes) or len(payload) > MAX_BYTES:
        raise ValueError("Invalid receipt size")
    try:
        frame = json.loads(payload.decode("utf-8"), object_pairs_hook=_unique)
    except RecursionError as exc:
        raise ValueError("Invalid receipt nesting") from exc
    return _validate(frame)


def accepts(previous, incoming, expected_run_id):
    """A caller may reuse an unchanged receipt, but must never regress or cross runs."""
    _validate(incoming)
    if incoming["run_id"] != expected_run_id:
        return False
    if previous is None:
        return True
    _validate(previous)
    if previous["run_id"] != expected_run_id:
        return False
    if incoming["revision"] == previous["revision"]:
        return incoming == previous
    if incoming["revision"] < previous["revision"] or previous["stage"] in TERMINAL:
        return False
    if incoming["stage"] == "queued":
        return False
    old, new = previous["progress"], incoming["progress"]
    return old is None or (
        new is not None and new["total"] == old["total"] and new["done"] >= old["done"]
    )


def fixture(stage):
    revision, progress = {
        "queued": (1, None),
        "running": (2, {"done": 2, "total": 5}),
        "completed": (3, {"done": 5, "total": 5}),
        "failed": (3, {"done": 2, "total": 5}),
        "cancelled": (3, {"done": 2, "total": 5}),
    }[stage]
    return _validate({
        "version": VERSION, "synthetic": True, "run_id": "synthetic-receipt1",
        "revision": revision, "stage": stage, "progress": progress,
    })


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=STAGES)
    print(encode(fixture(parser.parse_args().stage)).decode("ascii"))
