"""Optional `vos_resources` block for Fleet protocol 1.x (VictoriousOS M5).

This is an additive, optional capability object on hello (`capabilities.vos_resources`)
and heartbeat (`payload.vos_resources`). Protocol 1.0/1.1 peers that only read
`operations` and `device_state` stay valid. Unknown keys are ignored. Missing or
null values are never treated as zero.

Copy this file into VictorLinux/fleet/victorfleet/ (see the patches in this folder).
It has no imports from the rest of VictorLinux so VictoriousOS CI can test it alone.
"""
from __future__ import annotations
import math

PROFILES = ("balanced", "ai_priority", "dedicated_worker")
THERMAL = ("none", "light", "moderate", "severe", "critical", "emergency", "shutdown", "unknown")
GPU_MEMORY = ("unified", "dedicated", "none", "unknown")
PRIORITIES = ("background", "fleet_assigned", "interactive")
INFERENCE_OP_PREFIX = "inference."
PROFILE_RANK = {"dedicated_worker": 2, "ai_priority": 1, "balanced": 0}
THERMAL_RANK = {
    "none": 0, "light": 1, "moderate": 2, "unknown": 2,
    "severe": 3, "critical": 4, "emergency": 5, "shutdown": 6,
}

# Standalone ProtocolError: protocol.py re-raises this as victorfleet.protocol.ProtocolError
# so this module never imports protocol (avoids a cycle).
class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message


def validate_vos_resources(v):
    """Raise ProtocolError if `v` is present but not a valid vos_resources v1 object."""
    if not isinstance(v, dict):
        raise ProtocolError("bad_request", "vos_resources must be an object")
    if v.get("schema") != 1:
        raise ProtocolError("bad_request", "vos_resources.schema must be 1")
    if v.get("profile") not in PROFILES:
        raise ProtocolError("bad_request", "vos_resources.profile invalid")
    if v.get("thermal") not in THERMAL:
        raise ProtocolError("bad_request", "vos_resources.thermal invalid")
    if not isinstance(v.get("inference_ready"), bool):
        raise ProtocolError("bad_request", "vos_resources.inference_ready must be boolean")
    _req_int(v, "ram_total_bytes", minimum=1)
    for k in ("ram_available_bytes", "ai_budget_bytes"):
        _req_int(v, k, minimum=0)
    if v["ram_available_bytes"] > v["ram_total_bytes"] or v["ai_budget_bytes"] > v["ram_total_bytes"]:
        raise ProtocolError("bad_request", "vos_resources memory exceeds physical RAM")
    for k in ("protected_bytes", "headroom_bytes", "swap_total_bytes", "swap_used_bytes"):
        if k in v and v[k] is not None:
            _int(v, k, minimum=0)
    if "battery_percent" in v and v["battery_percent"] is not None:
        n = _int(v, "battery_percent", minimum=0)
        if n > 100:
            raise ProtocolError("bad_request", "vos_resources.battery_percent > 100")
    if "charging" in v and v["charging"] is not None and not isinstance(v["charging"], bool):
        raise ProtocolError("bad_request", "vos_resources.charging must be boolean or null")
    if "gpu_memory" in v and v["gpu_memory"] is not None and v["gpu_memory"] not in GPU_MEMORY:
        raise ProtocolError("bad_request", "vos_resources.gpu_memory invalid")
    if "backends" in v:
        b = v["backends"]
        if not isinstance(b, list) or len(b) > 8 or not all(isinstance(x, str) and 1 <= len(x) <= 32 for x in b):
            raise ProtocolError("bad_request", "vos_resources.backends invalid")
    if "models" in v:
        models = v["models"]
        if not isinstance(models, list) or len(models) > 16:
            raise ProtocolError("too_large", "vos_resources.models too long")
        for m in models:
            if not isinstance(m, dict) or not isinstance(m.get("id"), str) or not 1 <= len(m["id"]) <= 128:
                raise ProtocolError("bad_request", "vos_resources.models entry needs an id")
            if "resident_bytes" in m and m["resident_bytes"] is not None:
                if not isinstance(m["resident_bytes"], int) or isinstance(m["resident_bytes"], bool) or m["resident_bytes"] < 0:
                    raise ProtocolError("bad_request", "vos_resources.models.resident_bytes invalid")
    for k in ("psi_some_avg10", "psi_full_avg10", "cpu_celsius", "gpu_celsius", "battery_celsius", "tokens_per_second"):
        if k in v and v[k] is not None:
            n = v[k]
            if isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n):
                raise ProtocolError("bad_request", f"vos_resources.{k} invalid")
            if k.startswith("psi_") and not 0 <= n <= 100:
                raise ProtocolError("bad_request", f"vos_resources.{k} outside 0..100")
    if "tasks_running" in v and v["tasks_running"] is not None:
        _int(v, "tasks_running", minimum=0)
    return v


def _req_int(d, k, minimum=0):
    if k not in d:
        raise ProtocolError("bad_request", f"vos_resources.{k} missing")
    return _int(d, k, minimum)


def _int(d, k, minimum=0):
    n = d[k]
    if not isinstance(n, int) or isinstance(n, bool) or n < minimum:
        raise ProtocolError("bad_request", f"vos_resources.{k} invalid")
    return n


def is_inference_op(op: str) -> bool:
    return isinstance(op, str) and op.startswith(INFERENCE_OP_PREFIX)


def estimated_bytes(job_args: dict | None) -> int | None:
    """Memory the job says it needs, from args only (no new job-table column). None = unspecified."""
    if not isinstance(job_args, dict):
        return None
    v = job_args.get("estimated_bytes", job_args.get("min_ai_budget_bytes"))
    if v is None:
        return None
    if not isinstance(v, int) or isinstance(v, bool) or v < 0:
        return None
    return v


def inference_eligible(op: str, job_args: dict | None, vos: dict | None, blocked_thermal=()) -> tuple[bool, str]:
    """Extra eligibility for inference.* jobs when a device has reported vos_resources.

    If vos is None the device is a 1.0/1.1 peer without the extension: still eligible
    (existing thermal/battery/storage checks in the coordinator remain in charge).
    The coordinator keeps assignment authority; this only filters.
    """
    if not is_inference_op(op):
        return True, ""
    if vos is None:
        return True, ""
    if vos.get("inference_ready") is False:
        return False, "inference not ready"
    thermal = vos.get("thermal")
    if thermal in blocked_thermal:
        return False, f"thermal pressure ({thermal})"
    need = estimated_bytes(job_args)
    budget = vos.get("ai_budget_bytes")
    if isinstance(job_args, dict) and any(k in job_args and job_args[k] is not None and estimated_bytes({k: job_args[k]}) is None
                                          for k in ("estimated_bytes", "min_ai_budget_bytes")):
        return False, "invalid inference memory requirement"
    if need is not None and isinstance(budget, int) and budget < need:
        return False, "insufficient AI memory budget"
    return True, ""


def placement_key(vos: dict | None, active_attempts: int) -> tuple:
    """Sort key for inference assignment: fewer running jobs first, then more AI RAM, then a more dedicated profile, then cooler.

    Non-inference assignment must keep using active_attempts only, so existing Fleet tests stay stable.
    Devices without vos_resources sort after those that reported a budget (unknown last within the same load).
    """
    if not vos:
        return (active_attempts, 1, 0, 0, 0)
    budget = vos.get("ai_budget_bytes") if isinstance(vos.get("ai_budget_bytes"), int) else -1
    profile = PROFILE_RANK.get(vos.get("profile"), 0)
    thermal = THERMAL_RANK.get(vos.get("thermal"), 2)
    return (active_attempts, 0, -budget, -profile, thermal)


def merge_caps_vos_resources(caps_json: str | None, vos: dict | None) -> str:
    """Update the stored capabilities JSON with a freshly reported vos_resources block (heartbeat)."""
    import json
    caps = json.loads(caps_json or "{}")
    if vos is None:
        caps.pop("vos_resources", None)
    else:
        caps["vos_resources"] = vos
    return json.dumps(caps)
