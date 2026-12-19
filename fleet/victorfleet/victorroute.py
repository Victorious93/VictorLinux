"""VictorRoute owner preview. Only metadata crosses the local admin socket."""
import json
from fractions import Fraction

from .model_link import ALIAS_RE
from .protocol import ID_RE, ProtocolError
from .vos_resources import placement_key


def _require(ok, message):
    if not ok:
        raise ProtocolError("bad_request", message)


def _name(value, pattern=ID_RE):
    return isinstance(value, str) and pattern.fullmatch(value)


def preview(coord, spec):
    """Rank owner-supplied benchmarks for one app/task without creating jobs."""
    _require(isinstance(spec, dict) and set(spec) == {"app", "task", "candidates"},
             "expected app, task and candidates")
    _require(_name(spec["app"]) and _name(spec["task"]), "invalid app or task")
    rows = spec["candidates"]
    _require(isinstance(rows, list) and 1 <= len(rows) <= 64, "expected 1-64 candidates")
    devices = {d["id"]: d for d in coord._devices()}
    seen, ranked, rejected = set(), [], []
    for row in rows:
        _require(isinstance(row, dict) and set(row) == {
            "device", "model_id", "passed", "total", "p95_ms", "estimated_bytes"
        }, "invalid candidate fields")
        device, model = row["device"], row["model_id"]
        _require(_name(device) and _name(model, ALIAS_RE), "invalid device or model")
        _require((device, model) not in seen, "duplicate candidate")
        seen.add((device, model))
        _require(all(type(row[k]) is int and 0 < row[k] <= 2**63 - 1
                     for k in ("total", "p95_ms", "estimated_bytes")), "invalid benchmark")
        passed, total = row["passed"], row["total"]
        _require(type(passed) is int and 0 <= passed <= total, "invalid pass count")
        d = devices.get(device)
        args = {"model_id": model, "estimated_bytes": row["estimated_bytes"]}
        job = dict(op="inference.run", args_json=json.dumps(args), device_pin=device,
                   requires_root=False, min_battery=0, min_free_bytes=0, ui_exclusive=False)
        reason = "device not paired"
        if d is not None:
            caps = json.loads(d["caps_json"] or "{}")
            op = caps.get("operations", {}).get("inference.run", {})
            vos = caps.get("vos_resources") or {}
            ok, reason = coord._eligible(d, job)
            if ok and op.get("model_id") != model:
                reason = "worker has not advertised this model"
            elif ok and vos.get("ai_budget_bytes") is None:
                reason = "unknown AI memory budget"
            elif ok and passed * 10 < total * 9:
                reason = "below 90% pass rate"
        if reason:
            rejected.append(dict(device=device, model_id=model, reason=reason))
            continue
        load = placement_key(vos, len(coord._active_attempts(device)))
        ranked.append(((-Fraction(passed, total), row["p95_ms"], load, device, model), row))
    ordered = [row for _, row in sorted(ranked)]
    return dict(preview_only=True, app=spec["app"], task=spec["task"],
                selected=ordered[0] if ordered else None, eligible=ordered, rejected=rejected)
