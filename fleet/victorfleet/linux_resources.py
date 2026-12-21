"""Memory report for a Linux worker, in the optional `vos_resources` v1 shape (see vos_resources.py).

Reads /proc/meminfo only: no GPU, VRAM, thermal or backend probing, and no network. The Linux worker
includes this block in hello and heartbeat when it offers inference. The scheduler's existing
`inference_eligible` check uses `ai_budget_bytes`.

The budget is a conservative figure, not a measurement of what a model needs:
    ai_budget = min(owner cap, MemAvailable - headroom), never below 0.
The owner cap is optional. `--ai-budget-mb N` on the worker is N MiB (N << 20 bytes) and must be
positive; a missing cap means free RAM minus headroom only.
Swap is reported but never counted. Thermal is "unknown" because nothing is read for it, and `profile` is
"balanced" because a Linux worker has no owner-chosen profile yet.
"""
from __future__ import annotations

from .vos_resources import validate_vos_resources

MEMINFO = "/proc/meminfo"
MAX_MEMINFO_BYTES = 64 * 1024
DEFAULT_HEADROOM_BYTES = 1 << 30  # always leave 1 GiB for the OS and the Control Center
MIB = 1 << 20


class ResourceError(Exception):
    """/proc/meminfo is missing, unreadable or does not contain the fields needed. Never guessed around."""


def owner_cap_bytes(ai_budget_mb):
    """Convert an owner `--ai-budget-mb` value to bytes. Non-positive values are refused."""
    if not isinstance(ai_budget_mb, int) or isinstance(ai_budget_mb, bool) or ai_budget_mb <= 0:
        raise ResourceError("ai_budget_mb must be a positive integer")
    return ai_budget_mb * MIB


def parse_meminfo(text: str) -> dict:
    """Return {field: bytes} for the kB fields in /proc/meminfo; lines that are not 'Name: N kB' are ignored."""
    out = {}
    for line in text.splitlines():
        name, sep, rest = line.partition(":")
        parts = rest.split()
        if not sep or len(parts) != 2 or parts[1] != "kB" or not parts[0].isdigit():
            continue
        out[name.strip()] = int(parts[0]) * 1024
    return out


def read_meminfo(path: str = MEMINFO) -> dict:
    try:
        with open(path, "rb") as f:
            raw = f.read(MAX_MEMINFO_BYTES + 1)
    except OSError as e:
        raise ResourceError("cannot read memory information") from e
    if len(raw) > MAX_MEMINFO_BYTES:
        raise ResourceError("memory information is too large")
    return parse_meminfo(raw.decode("ascii", "replace"))


def build_report(meminfo: dict, *, inference_ready: bool, cap_bytes: int | None = None,
                 headroom_bytes: int = DEFAULT_HEADROOM_BYTES, tasks_running: int | None = None) -> dict:
    """Build and validate a vos_resources block. Raises ResourceError if MemTotal or MemAvailable is missing.

    `inference_ready` must come from the caller (the worker only knows it after its own model check); this module
    never decides it. `cap_bytes` is an owner-set ceiling on the AI budget; None means no cap beyond free RAM.
    The reported budget is min(owner cap, MemAvailable - headroom), never below 0.
    """
    for name, v in (("cap_bytes", cap_bytes), ("headroom_bytes", headroom_bytes), ("tasks_running", tasks_running)):
        if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v < 0):
            raise ResourceError(f"{name} must be a non-negative integer")
    if not isinstance(inference_ready, bool):
        raise ResourceError("inference_ready must be a boolean")
    try:
        total, avail = meminfo["MemTotal"], meminfo["MemAvailable"]
    except KeyError as e:
        raise ResourceError("memory information lacks " + str(e.args[0])) from None
    if total < 1:
        raise ResourceError("MemTotal is zero")
    avail = min(avail, total)  # the kernel can briefly report more available than total in containers
    budget = max(0, avail - headroom_bytes)
    if cap_bytes is not None:
        budget = min(budget, cap_bytes)
    report = {
        "schema": 1,
        "profile": "balanced",
        "thermal": "unknown",
        "inference_ready": inference_ready,
        "ram_total_bytes": total,
        "ram_available_bytes": avail,
        "ai_budget_bytes": budget,
        "headroom_bytes": headroom_bytes,
    }
    if "SwapTotal" in meminfo and "SwapFree" in meminfo and meminfo["SwapFree"] <= meminfo["SwapTotal"]:
        report["swap_total_bytes"] = meminfo["SwapTotal"]
        report["swap_used_bytes"] = meminfo["SwapTotal"] - meminfo["SwapFree"]
    if tasks_running is not None:
        report["tasks_running"] = tasks_running
    return validate_vos_resources(report)
