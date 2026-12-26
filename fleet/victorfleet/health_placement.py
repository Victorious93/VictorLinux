"""Read-only workload placement recommendations from cached fleet health.

This module never dispatches jobs. The existing coordinator, controller and
owner job approvals remain the only assignment path. When no phone is suitable,
work is deferred and standalone PC operation is preserved.
"""
from __future__ import annotations

import json

from .health import HEALTH_TTL_S_DEFAULT, health_freshness
from .model_link import UNSET_DENY, allow as model_link_allow, default_deny_enabled, parse as parse_model_link
from .protocol import ProtocolError

WORKLOADS = ("local_inference", "automation", "rest", "maintenance")
COMPUTE_WORKLOADS = frozenset({"local_inference", "automation"})
THERMAL_COOL_RANK = {"nominal": 0, "warm": 1, "hot": 2, "unknown": 3, "overheating": 4}
THERMAL_REST_RANK = {"overheating": 0, "hot": 1, "warm": 2, "unknown": 3, "nominal": 4}
STANDALONE_NOTICE = (
    "Standalone PC operation is preserved. Recommendations are read-only advice; "
    "no job was dispatched and the PC workstation continues to run locally."
)


def _ttl_s(coord):
    return int(coord.cfg.get("health_ttl_s", HEALTH_TTL_S_DEFAULT))


def _device_health_view(coord, device, now_ms, ttl_s, pin_id):
    summary = None
    raw = device["health_summary_json"] if "health_summary_json" in device.keys() else None
    if raw:
        try:
            summary = json.loads(raw)
        except (TypeError, ValueError):
            summary = None
    cached_ms = device["health_cached_ms"] if "health_cached_ms" in device.keys() else None
    opt_in = bool(device["health_opt_in"]) if "health_opt_in" in device.keys() else False
    age, stale = (None, True)
    if summary is not None:
        age, stale = health_freshness(summary, cached_ms, now_ms, ttl_s)
    online = coord.online(device) if device["state"] == "paired" else False
    return {
        "id": device["id"],
        "name": device["name"],
        "state": device["state"],
        "paired": device["state"] == "paired",
        "revoked": device["state"] == "revoked",
        "online": online,
        "health_opt_in": opt_in,
        "pinned": pin_id == device["id"],
        "summary": summary,
        "sample_age_seconds": None if age is None else round(age, 3),
        "stale": bool(summary is not None and stale),
        "fresh": bool(summary is not None and not stale),
        "ttl_s": ttl_s,
        "cached_ms": cached_ms,
    }


def inspect_health(coord, device_id=None):
    """Owner-facing cached health snapshot. Expired summaries are marked stale, never fresh."""
    now_ms = coord.now()
    ttl_s = _ttl_s(coord)
    pin_id = coord.s.placement_pin()
    rows = coord.s.q("SELECT * FROM devices ORDER BY created_ms")
    devices = []
    for row in rows:
        if device_id is not None and row["id"] != device_id:
            continue
        devices.append(_device_health_view(coord, row, now_ms, ttl_s, pin_id))
    if device_id is not None and not devices:
        raise ProtocolError("unknown_job", "no such device")
    return {"ttl_s": ttl_s, "pin": pin_id, "devices": devices, "dispatch": False}


def _exclusion_reasons(view, workload, model, min_memory_bytes):
    reasons = []
    if view["revoked"] or not view["paired"]:
        reasons.append("device revoked")
        return reasons
    if not view["online"]:
        reasons.append("device offline")
    if not view["health_opt_in"]:
        reasons.append("health sharing not opted in")
    if view["summary"] is None:
        reasons.append("health summary missing")
    elif view["stale"] or not view["fresh"]:
        reasons.append("health summary stale")
    thermal = (view["summary"] or {}).get("thermal_status")
    if workload in COMPUTE_WORKLOADS and thermal == "overheating":
        reasons.append("thermal status overheating")
    if workload == "local_inference" and view["summary"] is not None and view["fresh"]:
        models = view["summary"].get("models_available") or []
        if model and model not in models:
            reasons.append(f"model {model} not available")
        memory = view["summary"].get("available_memory_bytes")
        if min_memory_bytes is not None and (not isinstance(memory, int) or memory < min_memory_bytes):
            reasons.append("insufficient available memory")
    return reasons


def _rank_key(view, workload):
    summary = view["summary"] or {}
    queued = summary.get("queued_work", 1 << 30)
    charging = 0 if summary.get("charging") else 1
    battery = summary.get("battery_pct", 0)
    thermal = summary.get("thermal_status", "unknown")
    memory = summary.get("available_memory_bytes", 0)
    if workload in COMPUTE_WORKLOADS:
        return (queued, charging, -float(battery), THERMAL_COOL_RANK.get(thermal, 3), -int(memory), view["id"])
    # rest / maintenance: surface phones that need attention first
    return (THERMAL_REST_RANK.get(thermal, 3), float(battery), charging, queued, -int(memory), view["id"])


def _default_deny_reasons(coord, device, model):
    """When fleet default-deny is off, recommend keeps its existing health-only filter."""
    if not default_deny_enabled(coord.s):
        return []
    if model:
        ok, why = model_link_allow(device, {"model_id": model}, coord.now(), coord.s)
        return [] if ok else [why]
    raw = device["model_link_json"] if "model_link_json" in device.keys() else None
    pol = parse_model_link(raw)
    if pol is None:
        return [UNSET_DENY]
    if pol.get("invalid"):
        return ["model link policy on this device is unreadable"]
    if pol["paused"]:
        return ["model link paused on this device"]
    return []


def recommend(coord, workload, model=None, min_memory_bytes=None):
    """Filter, then rank. Never assigns work."""
    if workload not in WORKLOADS:
        raise ProtocolError("bad_request", "workload must be local_inference|automation|rest|maintenance")
    if model is not None and (not isinstance(model, str) or not 1 <= len(model) <= 128):
        raise ProtocolError("bad_request", "model must be a name of 1..128 chars")
    if min_memory_bytes is not None:
        if not isinstance(min_memory_bytes, int) or isinstance(min_memory_bytes, bool) or min_memory_bytes < 0:
            raise ProtocolError("bad_request", "min_memory_bytes must be a non-negative integer")
    now_ms = coord.now()
    ttl_s = _ttl_s(coord)
    pin_id = coord.s.placement_pin()
    device_rows = list(coord.s.q("SELECT * FROM devices ORDER BY created_ms"))
    by_id = {row["id"]: row for row in device_rows}
    views = [_device_health_view(coord, row, now_ms, ttl_s, pin_id) for row in device_rows]
    reports = []
    eligible = []
    for view in views:
        reasons = _exclusion_reasons(view, workload, model, min_memory_bytes)
        if workload == "local_inference":
            reasons.extend(_default_deny_reasons(coord, by_id[view["id"]], model))
        entry = {
            "id": view["id"],
            "name": view["name"],
            "eligible": not reasons,
            "reasons": reasons,
            "pinned": view["pinned"],
            "online": view["online"],
            "health_opt_in": view["health_opt_in"],
            "stale": view["stale"],
            "sample_age_seconds": view["sample_age_seconds"],
            "thermal_status": (view["summary"] or {}).get("thermal_status"),
            "queued_work": (view["summary"] or {}).get("queued_work"),
            "battery_pct": (view["summary"] or {}).get("battery_pct"),
            "charging": (view["summary"] or {}).get("charging"),
            "available_memory_bytes": (view["summary"] or {}).get("available_memory_bytes"),
            "models_available": (view["summary"] or {}).get("models_available"),
        }
        reports.append(entry)
        if not reasons:
            eligible.append(view)

    pin_report = {"device_id": pin_id, "satisfied": False, "reason": None}
    chosen = None
    explanation = None

    if pin_id:
        pinned_view = next((v for v in views if v["id"] == pin_id), None)
        pinned_entry = next((e for e in reports if e["id"] == pin_id), None)
        if pinned_view is None:
            pin_report["reason"] = f"pinned device {pin_id} is not enrolled"
        elif pinned_entry and pinned_entry["eligible"]:
            chosen = pinned_view
            pin_report["satisfied"] = True
            pin_report["reason"] = "pinned device is eligible and preferred"
        else:
            why = "; ".join(pinned_entry["reasons"]) if pinned_entry else "pinned device is not eligible"
            pin_report["reason"] = f"pinned device {pin_id} could not be used: {why}"

    ranked = sorted(eligible, key=lambda v: _rank_key(v, workload))
    if chosen is None and ranked:
        chosen = ranked[0]

    if chosen is not None:
        summary = chosen["summary"]
        bits = [
            f"chose {chosen['id']} ({chosen['name']}) for {workload}",
            f"queued_work={summary.get('queued_work')}",
            f"charging={summary.get('charging')}",
            f"battery_pct={summary.get('battery_pct')}",
            f"thermal_status={summary.get('thermal_status')}",
            f"available_memory_bytes={summary.get('available_memory_bytes')}",
        ]
        if pin_report["satisfied"]:
            bits.append("owner pin satisfied")
        elif pin_id:
            bits.append(pin_report["reason"])
        if workload in ("rest", "maintenance") and summary.get("thermal_status") == "overheating":
            bits.append("overheating phone identified for rest/maintenance")
        explanation = "; ".join(bits)
        deferred = False
        standalone = None
    else:
        deferred = True
        detail = []
        if not views:
            detail.append("no paired devices")
        for entry in reports:
            if entry["reasons"]:
                detail.append(f"{entry['id']}: {', '.join(entry['reasons'])}")
        if pin_id and pin_report["reason"] and not pin_report["satisfied"]:
            detail.append(pin_report["reason"])
        explanation = (
            f"No suitable phone for {workload}; work is deferred. "
            + ("; ".join(detail) if detail else "no eligible opted-in phone with a fresh health summary")
            + ". "
            + STANDALONE_NOTICE
        )
        standalone = STANDALONE_NOTICE

    ranked_ids = [v["id"] for v in ranked]
    if chosen is not None and chosen["id"] in ranked_ids:
        ranked_ids.remove(chosen["id"])
        ranked_ids.insert(0, chosen["id"])

    return {
        "workload": workload,
        "model": model,
        "min_memory_bytes": min_memory_bytes,
        "chosen": None if chosen is None else chosen["id"],
        "chosen_name": None if chosen is None else chosen["name"],
        "explanation": explanation,
        "ranked": ranked_ids,
        "devices": reports,
        "pin": pin_report,
        "deferred": deferred,
        "standalone_pc": standalone if deferred else STANDALONE_NOTICE,
        "dispatch": False,
        "ttl_s": ttl_s,
    }


def pin_device(coord, device_id):
    row = coord.s.one("SELECT * FROM devices WHERE id=?", (device_id,))
    if not row:
        raise ProtocolError("unknown_job", "no such device")
    if row["state"] != "paired":
        raise ProtocolError("bad_request", "cannot pin a revoked device")
    coord.s.set_placement_pin(device_id)
    return {"ok": True, "pin": device_id}


def unpin_device(coord):
    coord.s.set_placement_pin(None)
    return {"ok": True, "pin": None}
