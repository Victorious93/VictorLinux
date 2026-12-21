"""Control Center fleet dashboard: classify nodes, summarize live worker state, redact secrets.

This module does not start a coordinator, open a listener, or talk to the network.
Callers pass the existing `victor-fleet status/jobs/plans` payloads (and optional
Mesh discovery rows). Hardware estimates are labelled as estimates, never as
verified inference capacity.

Local Linux worker host-approval helpers never auto-approve or auto-start a
worker. Callers supply the `victor-linux-worker` and `systemctl --user` results.
"""
from __future__ import annotations

import copy
import re

from . import linux_host

NODE_LINUX = "linux_worker"
NODE_ANDROID = "android_device"
NODE_UNKNOWN = "enrolled_unknown"
NODE_MESH = "mesh_peer"

NODE_LABELS = {
    NODE_LINUX: "Linux compute worker",
    NODE_ANDROID: "Android device",
    NODE_UNKNOWN: "Enrolled device (type unknown until first capability report)",
    NODE_MESH: "Network-only mesh peer",
}

ACTIVE_JOB_STATES = ("queued", "assigned", "running", "awaiting_approval", "cancelling")
CANCELLABLE_JOB_STATES = ("queued", "assigned", "running", "awaiting_approval")
RECENT_JOB_LIMIT = 20
SECRET_KEY_RE = re.compile(
    r"(secret|token|credential|password|passwd|pairing_proof|private_key|api_key|auth_key|bearer)",
    re.I,
)
# Public fingerprints and pairing UI fields that are not credentials.
SECRET_KEY_ALLOW = frozenset({
    "fingerprint_sha256", "coordinator_fingerprint_sha256", "coordinator_spki_sha256",
    "spki_sha256", "key_fingerprint",
})
FLEET_OFF_MESSAGE = (
    "Fleet off. Coordinator is stopped. This PC is a standalone workstation. "
    "No workers, jobs, or approvals are shown."
)
FLEET_UNAVAILABLE_MESSAGE = (
    "Fleet off. Coordinator is stopped. The fleet coordinator interface is unavailable on this session. "
    "Local AI and files still work without it."
)
MESH_NOTE = (
    "Network visibility is not enrollment. A mesh peer is never a ready compute worker "
    "until it enrolls with the coordinator."
)
BUDGET_ESTIMATE_LABEL = "hardware estimate, not verified inference capacity"
WORKLOADS = ("local_inference", "automation", "rest", "maintenance")
HEALTH_ABSENT_LABEL = "Health not reported (older client or sharing not opted in)"
STANDALONE_PLACEMENT_NOTICE = (
    "Standalone PC operation is preserved. Recommendations are read-only advice; "
    "no job was dispatched and the PC workstation continues to run locally."
)
PLACEMENT_ADVICE_NOTE = (
    "Recommendations are read-only advice. They never dispatch a job; "
    "assignment stays with the coordinator and owner job approvals."
)
DEVICE_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")


def redact_secrets(value):
    """Return a copy with secret-like keys removed. Pairing secrets must never appear here."""
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            name = str(key)
            if name not in SECRET_KEY_ALLOW and SECRET_KEY_RE.search(name):
                continue
            out[key] = redact_secrets(item)
        return out
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    return value


def _ops(device):
    caps = device.get("capabilities") if isinstance(device, dict) else None
    if not isinstance(caps, dict):
        return {}
    ops = caps.get("operations")
    return ops if isinstance(ops, dict) else {}


def classify_enrolled_device(device):
    """Classify a coordinator device record. Mesh peers are never passed here."""
    if not isinstance(device, dict):
        return NODE_UNKNOWN
    caps = device.get("capabilities") if isinstance(device.get("capabilities"), dict) else {}
    platform = caps.get("platform")
    ops = _ops(device)
    if platform == "linux" or any(isinstance(name, str) and name.startswith("linux.") for name in ops):
        return NODE_LINUX
    if ops or platform in ("android", "droidcommand"):
        return NODE_ANDROID
    return NODE_UNKNOWN


def _op_summary(name, spec):
    spec = spec if isinstance(spec, dict) else {}
    available = spec.get("available") is True
    granted = spec.get("granted") is True
    model_id = spec.get("model_id") if isinstance(spec.get("model_id"), str) else None
    ready = available and granted
    return {
        "name": name,
        "available": available,
        "granted": granted,
        "ready": ready,
        "model_id": model_id,
        "reason": spec.get("reason") if isinstance(spec.get("reason"), str) else None,
    }


def summarize_capabilities(device):
    ops = [_op_summary(name, spec) for name, spec in sorted(_ops(device).items())]
    models = []
    for op in ops:
        if op["model_id"] and op["model_id"] not in models:
            models.append(op["model_id"])
    caps = device.get("capabilities") if isinstance(device.get("capabilities"), dict) else {}
    vos = caps.get("vos_resources") if isinstance(caps.get("vos_resources"), dict) else None
    if vos:
        for model in vos.get("models") or []:
            mid = model.get("id") if isinstance(model, dict) else None
            if isinstance(mid, str) and mid not in models:
                models.append(mid)
    max_concurrent = caps.get("max_concurrent")
    if not isinstance(max_concurrent, int) or isinstance(max_concurrent, bool) or max_concurrent < 0:
        max_concurrent = None
    active = device.get("active_jobs") if isinstance(device.get("active_jobs"), list) else []
    return {
        "operations": ops,
        "models": models,
        "max_concurrent": max_concurrent,
        "active_job_count": len(active),
        "queue_slots_free": None if max_concurrent is None else max(0, max_concurrent - len(active)),
    }


def summarize_vos_resources(device):
    caps = device.get("capabilities") if isinstance(device.get("capabilities"), dict) else {}
    vos = caps.get("vos_resources")
    if not isinstance(vos, dict):
        return {
            "present": False,
            "label": "No vos_resources report. AI budget and memory capacity are unknown.",
            "estimate": True,
            "verified_capacity": False,
        }
    budget = vos.get("ai_budget_bytes")
    ram_avail = vos.get("ram_available_bytes")
    ram_total = vos.get("ram_total_bytes")
    models = []
    for model in vos.get("models") or []:
        if isinstance(model, dict) and isinstance(model.get("id"), str):
            models.append(model["id"])
    return {
        "present": True,
        "schema": vos.get("schema"),
        "inference_ready": vos.get("inference_ready") is True,
        "ai_budget_bytes": budget if isinstance(budget, int) and not isinstance(budget, bool) else None,
        "ram_available_bytes": ram_avail if isinstance(ram_avail, int) and not isinstance(ram_avail, bool) else None,
        "ram_total_bytes": ram_total if isinstance(ram_total, int) and not isinstance(ram_total, bool) else None,
        "headroom_bytes": vos.get("headroom_bytes") if isinstance(vos.get("headroom_bytes"), int) else None,
        "profile": vos.get("profile") if isinstance(vos.get("profile"), str) else None,
        "thermal": vos.get("thermal") if isinstance(vos.get("thermal"), str) else None,
        "models": models,
        "label": BUDGET_ESTIMATE_LABEL,
        "estimate": True,
        "verified_capacity": False,
    }


def enrolled_ready(device, node_type):
    """True only for a live enrolled worker with at least one available granted operation.

    Mesh peers never reach this helper. Offline, disabled, paused, revoked, or
    capability-empty devices are not ready.
    """
    if node_type == NODE_MESH or not isinstance(device, dict):
        return False
    if device.get("state") != "paired" or device.get("enabled") is False or device.get("paused") is True:
        return False
    if device.get("connected") is not True:
        return False
    return any(op["ready"] for op in summarize_capabilities(device)["operations"])


def _bytes_label(n):
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        return "unknown"
    if n >= 2**30:
        return "%.1f GiB" % (n / 2**30)
    if n >= 2**20:
        return "%.0f MiB" % (n / 2**20)
    return "%d B" % n


def device_view(device):
    node_type = classify_enrolled_device(device)
    caps = summarize_capabilities(device)
    vos = summarize_vos_resources(device)
    ready = enrolled_ready(device, node_type)
    features = device.get("features") if isinstance(device.get("features"), dict) else {}
    return {
        "id": device.get("id"),
        "name": device.get("name") or device.get("id") or "unnamed",
        "node_type": node_type,
        "node_label": NODE_LABELS[node_type],
        "state": device.get("state"),
        "enabled": device.get("enabled") is not False,
        "paused": device.get("paused") is True,
        "connected": device.get("connected") is True,
        "ready": ready,
        "ready_label": "ready for advertised operations" if ready else "not ready",
        "active_jobs": list(device.get("active_jobs") or []),
        "capabilities": caps,
        "vos_resources": vos,
        "features": features if node_type == NODE_ANDROID else {},
        "phone_controls": node_type == NODE_ANDROID,
        "device_state": device.get("device_state") if isinstance(device.get("device_state"), dict) else {},
        "root_granted": bool(((device.get("capabilities") or {}).get("root") or {}).get("granted")),
        "health": summarize_health(device),
    }


def mesh_peer_view(peer):
    peer = peer if isinstance(peer, dict) else {}
    online = peer.get("online") is True
    return {
        "name": peer.get("name") or "Unnamed peer",
        "os": peer.get("os") or "unknown",
        "ips": list(peer.get("ips") or []),
        "target": peer.get("target"),
        "online": online,
        "node_type": NODE_MESH,
        "node_label": NODE_LABELS[NODE_MESH],
        "ready": False,
        "ready_label": "not an enrolled worker",
        "enrolled": False,
        "capability": "unverified_mesh_peer",
        "note": MESH_NOTE,
        "network_label": "online on mesh" if online else "offline on mesh",
    }


def _job_device_map(devices):
    mapping = {}
    for device in devices:
        for job_id in device.get("active_jobs") or []:
            mapping[job_id] = device.get("id")
    return mapping


def job_view(job, device_ids):
    job = job if isinstance(job, dict) else {}
    state = job.get("state")
    job_id = job.get("id")
    return {
        "id": job_id,
        "plan_id": job.get("plan_id"),
        "op": job.get("op"),
        "state": state,
        "attempts": job.get("attempts"),
        "note": job.get("note"),
        "device_id": device_ids.get(job_id),
        "active": state in ACTIVE_JOB_STATES,
        "cancellable": state in CANCELLABLE_JOB_STATES,
        "awaiting_approval": state == "awaiting_approval",
    }


def pending_approvals(plans, jobs):
    items = []
    for plan in plans or []:
        if isinstance(plan, dict) and plan.get("state") == "proposed":
            items.append({
                "kind": "plan",
                "id": plan.get("id"),
                "title": plan.get("title") or plan.get("id"),
                "state": "proposed",
            })
    for job in jobs or []:
        if isinstance(job, dict) and job.get("awaiting_approval"):
            items.append({
                "kind": "job",
                "id": job.get("id"),
                "title": job.get("op") or job.get("id"),
                "state": "awaiting_approval",
            })
    return items


def fleet_off_dashboard(status=None, unavailable=False, mesh_peers=None):
    status = status if isinstance(status, dict) else {}
    persistence = status.get("persistence") if isinstance(status.get("persistence"), dict) else {}
    peers = [mesh_peer_view(p) for p in (mesh_peers or [])]
    message = FLEET_UNAVAILABLE_MESSAGE if unavailable else FLEET_OFF_MESSAGE
    if persistence and persistence.get("durable") is False and persistence.get("reason"):
        message += " State would not be durable: " + str(persistence["reason"])
    return redact_secrets({
        "running": False,
        "fleet_off": True,
        "standalone": True,
        "unavailable": bool(unavailable),
        "message": message,
        "linux_workers": [],
        "android_devices": [],
        "unknown_devices": [],
        "mesh_peers": peers,
        "mesh_note": MESH_NOTE,
        "jobs_active": [],
        "jobs_recent": [],
        "pending_approvals": [],
        "pending_approval_count": 0,
        "plans": [],
        "devices": [],
        "job_counts": {},
        "persistence": persistence,
        "network_enabled": False,
        "bind": None,
        "fingerprint_sha256": None,
        "durability_warning": None,
        "health": empty_health_snapshot(fleet_off=True),
        "placement": placement_unavailable(fleet_off=True, unavailable=unavailable),
        "placement_pin": None,
    })


def build_dashboard(status, jobs=None, plans=None, mesh_peers=None, health=None):
    """Build the Control Center view from existing coordinator CLI payloads."""
    status = status if isinstance(status, dict) else {}
    if status.get("error") and not status.get("running"):
        return fleet_off_dashboard(status, unavailable=True, mesh_peers=mesh_peers)
    if not status.get("running"):
        return fleet_off_dashboard(status, unavailable=False, mesh_peers=mesh_peers)

    if health is not None:
        status = merge_health_snapshot(status, health)
    devices = [d for d in (status.get("devices") or []) if isinstance(d, dict)]
    views = [device_view(d) for d in devices]
    linux = [v for v in views if v["node_type"] == NODE_LINUX]
    android = [v for v in views if v["node_type"] == NODE_ANDROID]
    unknown = [v for v in views if v["node_type"] == NODE_UNKNOWN]
    device_ids = _job_device_map(devices)
    job_rows = [job_view(j, device_ids) for j in (jobs or []) if isinstance(j, dict)]
    active = [j for j in job_rows if j["active"]]
    recent = [j for j in job_rows if not j["active"]][:RECENT_JOB_LIMIT]
    plan_rows = [p for p in (plans or []) if isinstance(p, dict)]
    approvals = pending_approvals(plan_rows, job_rows)
    peers = [mesh_peer_view(p) for p in (mesh_peers or [])]
    dashboard = {
        "running": True,
        "fleet_off": False,
        "standalone": False,
        "unavailable": False,
        "message": None,
        "bind": status.get("bind"),
        "network_enabled": bool(status.get("network_enabled")),
        "fingerprint_sha256": status.get("fingerprint_sha256"),
        "persistence": status.get("persistence") if isinstance(status.get("persistence"), dict) else {},
        "durability_warning": status.get("durability_warning"),
        "job_counts": status.get("job_counts") if isinstance(status.get("job_counts"), dict) else {},
        "plan_approval_required": status.get("plan_approval_required"),
        "linux_workers": linux,
        "android_devices": android,
        "unknown_devices": unknown,
        "mesh_peers": peers,
        "mesh_note": MESH_NOTE,
        "jobs_active": active,
        "jobs_recent": recent,
        "pending_approvals": approvals,
        "pending_approval_count": len(approvals),
        "plans": plan_rows,
        "devices": views,
        "health": normalize_health_snapshot(health if health is not None else status.get("health")),
        "placement_pin": status.get("placement_pin"),
        "placement": None,
    }
    return redact_secrets(dashboard)


def _finite_number(value):
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return value
    return None


def _nonneg_int(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        return None
    return value


def _health_summary_from(container):
    if not isinstance(container, dict):
        return None
    for key in ("summary", "health_summary"):
        item = container.get(key)
        if isinstance(item, dict):
            return item
    nested = container.get("health")
    if isinstance(nested, dict):
        return _health_summary_from(nested)
    return None


def summarize_health(device, health_row=None):
    """Optional per-device health fields. Safe when older clients send nothing."""
    device = device if isinstance(device, dict) else {}
    row = health_row if isinstance(health_row, dict) else {}
    nested = device.get("health") if isinstance(device.get("health"), dict) else {}
    summary = _health_summary_from(row) or _health_summary_from(device) or _health_summary_from(nested)
    opted_in = False
    pinned = False
    stale = False
    age = None
    for src in (row, device, nested):
        if not isinstance(src, dict):
            continue
        if src.get("health_opt_in") is True or src.get("opted_in") is True:
            opted_in = True
        if src.get("pinned") is True:
            pinned = True
        if src.get("stale") is True or src.get("expired") is True:
            stale = True
        if age is None:
            age = _finite_number(src.get("sample_age_seconds"))
    present = isinstance(summary, dict)
    models = []
    if present:
        for name in summary.get("models_available") or summary.get("models") or []:
            if isinstance(name, str) and name and name not in models:
                models.append(name)
        if summary.get("schema") or summary.get("battery_pct") is not None:
            opted_in = True if not any(
                isinstance(src, dict) and src.get("health_opt_in") is False for src in (row, device, nested)
            ) else opted_in
    thermal = summary.get("thermal_status") if present and isinstance(summary.get("thermal_status"), str) else None
    battery = _finite_number(summary.get("battery_pct")) if present else None
    charging = summary.get("charging") if present and isinstance(summary.get("charging"), bool) else None
    memory = _nonneg_int(summary.get("available_memory_bytes")) if present else None
    queued = _nonneg_int(summary.get("queued_work")) if present else None
    overheating = thermal == "overheating"
    if not present and not opted_in and not pinned and age is None and not stale:
        return {
            "present": False,
            "opted_in": False,
            "pinned": False,
            "stale": False,
            "expired": False,
            "battery_pct": None,
            "charging": None,
            "thermal_status": None,
            "available_memory_bytes": None,
            "models": [],
            "models_count": 0,
            "queued_work": None,
            "sample_age_seconds": None,
            "overheating": False,
            "label": HEALTH_ABSENT_LABEL,
        }
    label_bits = []
    if battery is not None:
        label_bits.append("battery %s%%%s" % (battery, " charging" if charging else ""))
    if thermal:
        label_bits.append("OVERHEATING" if overheating else "thermal " + thermal)
    if age is not None:
        label_bits.append("sample age %ss" % age)
    if stale:
        label_bits.append("stale/expired")
    if pinned:
        label_bits.append("pinned")
    if opted_in and not present:
        label_bits.append("opted in, no cached summary")
    if not label_bits:
        label_bits.append(HEALTH_ABSENT_LABEL if not present else "health summary present")
    return {
        "present": present,
        "opted_in": bool(opted_in),
        "pinned": bool(pinned),
        "stale": bool(stale),
        "expired": bool(stale),
        "battery_pct": battery,
        "charging": charging,
        "thermal_status": thermal,
        "available_memory_bytes": memory,
        "models": models,
        "models_count": len(models),
        "queued_work": queued,
        "sample_age_seconds": age,
        "overheating": overheating,
        "label": "; ".join(label_bits),
    }


def empty_health_snapshot(fleet_off=False):
    return {
        "ttl_s": None,
        "pin": None,
        "devices": [],
        "dispatch": False,
        "fleet_off": bool(fleet_off),
    }


def normalize_health_snapshot(payload):
    """Normalize a `victor-fleet health --json` payload. Errors become an empty snapshot."""
    if not isinstance(payload, dict) or payload.get("error") or payload.get("message") and "devices" not in payload:
        snap = empty_health_snapshot()
        if isinstance(payload, dict) and payload.get("error"):
            snap["error"] = str(payload["error"])
        return snap
    devices = []
    pin_id = payload.get("pin")
    for row in payload.get("devices") or []:
        if not isinstance(row, dict):
            continue
        health = summarize_health(row, health_row=row)
        devices.append({
            "id": row.get("id"),
            "name": row.get("name") or row.get("id"),
            "state": row.get("state"),
            "online": row.get("online") is True,
            "health_opt_in": health["opted_in"],
            "pinned": health["pinned"] or (pin_id is not None and row.get("id") == pin_id),
            "summary": row.get("summary") if isinstance(row.get("summary"), dict) else None,
            "sample_age_seconds": health["sample_age_seconds"],
            "stale": health["stale"],
            "fresh": row.get("fresh") is True and not health["stale"],
            "health": health,
        })
    return redact_secrets({
        "ttl_s": payload.get("ttl_s"),
        "pin": pin_id,
        "devices": devices,
        "dispatch": False,
        "fleet_off": False,
    })


def merge_health_snapshot(status, health):
    """Attach optional health rows onto status devices. Missing health leaves devices unchanged."""
    status = copy.deepcopy(status) if isinstance(status, dict) else {}
    snap = normalize_health_snapshot(health) if isinstance(health, dict) else empty_health_snapshot()
    by_id = {row.get("id"): row for row in snap.get("devices") or [] if row.get("id")}
    devices = []
    for device in status.get("devices") or []:
        if not isinstance(device, dict):
            continue
        item = dict(device)
        row = by_id.get(item.get("id"))
        if row:
            item["health_opt_in"] = row.get("health_opt_in")
            item["health_summary"] = row.get("summary")
            item["sample_age_seconds"] = row.get("sample_age_seconds")
            item["stale"] = row.get("stale")
            item["fresh"] = row.get("fresh")
            item["pinned"] = row.get("pinned")
            item["health"] = row
        devices.append(item)
    status["devices"] = devices
    status["placement_pin"] = snap.get("pin")
    status["health"] = snap
    return status


def placement_unavailable(fleet_off=True, unavailable=False, workload=None):
    message = FLEET_UNAVAILABLE_MESSAGE if unavailable else FLEET_OFF_MESSAGE
    explanation = message + " " + STANDALONE_PLACEMENT_NOTICE
    return {
        "workload": workload if workload in WORKLOADS else None,
        "model": None,
        "min_memory_bytes": None,
        "chosen": None,
        "chosen_name": None,
        "explanation": explanation,
        "ranked": [],
        "devices": [],
        "exclusions": [],
        "pin": {"device_id": None, "satisfied": False, "reason": None},
        "deferred": True,
        "standalone_pc": STANDALONE_PLACEMENT_NOTICE,
        "dispatch": False,
        "fleet_off": bool(fleet_off),
        "unavailable": bool(unavailable),
        "advice_note": PLACEMENT_ADVICE_NOTE,
    }


def normalize_recommendation(payload, workload=None):
    """Normalize a `victor-fleet recommend --json` payload. Always forces dispatch false."""
    if not isinstance(payload, dict) or payload.get("error"):
        out = placement_unavailable(fleet_off=True, unavailable=True, workload=workload)
        if isinstance(payload, dict) and payload.get("error"):
            out["error"] = str(payload["error"])
            out["explanation"] = str(payload["error"]) + " " + STANDALONE_PLACEMENT_NOTICE
        return out
    if payload.get("fleet_off") or payload.get("deferred") and payload.get("chosen") is None and not payload.get("devices") and payload.get("standalone_pc"):
        if payload.get("fleet_off"):
            return placement_unavailable(
                fleet_off=True,
                unavailable=bool(payload.get("unavailable")),
                workload=payload.get("workload") or workload,
            )
    devices = []
    exclusions = []
    for entry in payload.get("devices") or []:
        if not isinstance(entry, dict):
            continue
        reasons = [str(r) for r in (entry.get("reasons") or []) if r]
        row = {
            "id": entry.get("id"),
            "name": entry.get("name") or entry.get("id"),
            "eligible": entry.get("eligible") is True and not reasons,
            "reasons": reasons,
            "pinned": entry.get("pinned") is True,
            "online": entry.get("online") is True,
            "health_opt_in": entry.get("health_opt_in") is True,
            "stale": entry.get("stale") is True,
            "sample_age_seconds": _finite_number(entry.get("sample_age_seconds")),
            "thermal_status": entry.get("thermal_status") if isinstance(entry.get("thermal_status"), str) else None,
            "queued_work": _nonneg_int(entry.get("queued_work")),
            "battery_pct": _finite_number(entry.get("battery_pct")),
            "charging": entry.get("charging") if isinstance(entry.get("charging"), bool) else None,
            "available_memory_bytes": _nonneg_int(entry.get("available_memory_bytes")),
            "models_available": [m for m in (entry.get("models_available") or []) if isinstance(m, str)],
        }
        devices.append(row)
        if reasons:
            exclusions.append({"id": row["id"], "name": row["name"], "reasons": reasons})
    deferred = payload.get("deferred") is True or not payload.get("chosen")
    standalone = payload.get("standalone_pc") if isinstance(payload.get("standalone_pc"), str) else None
    if deferred and not standalone:
        standalone = STANDALONE_PLACEMENT_NOTICE
    pin = payload.get("pin") if isinstance(payload.get("pin"), dict) else {}
    explanation = payload.get("explanation") if isinstance(payload.get("explanation"), str) else ""
    if deferred and STANDALONE_PLACEMENT_NOTICE not in explanation:
        explanation = (explanation + " " + STANDALONE_PLACEMENT_NOTICE).strip()
    chosen_workload = payload.get("workload") if payload.get("workload") in WORKLOADS else workload
    return redact_secrets({
        "workload": chosen_workload,
        "model": payload.get("model") if isinstance(payload.get("model"), str) else None,
        "min_memory_bytes": _nonneg_int(payload.get("min_memory_bytes")),
        "chosen": payload.get("chosen"),
        "chosen_name": payload.get("chosen_name"),
        "explanation": explanation,
        "ranked": [x for x in (payload.get("ranked") or []) if isinstance(x, str)],
        "devices": devices,
        "exclusions": exclusions,
        "pin": {
            "device_id": pin.get("device_id"),
            "satisfied": pin.get("satisfied") is True,
            "reason": pin.get("reason") if isinstance(pin.get("reason"), str) else None,
        },
        "deferred": deferred,
        "standalone_pc": standalone if deferred else (standalone or STANDALONE_PLACEMENT_NOTICE),
        "dispatch": False,
        "ttl_s": payload.get("ttl_s"),
        "fleet_off": False,
        "unavailable": False,
        "advice_note": PLACEMENT_ADVICE_NOTE,
    })


def health_cli_args(device_id=None):
    args = ["health", "--json"]
    if device_id:
        args.extend(["--device", device_id])
    return args


def recommend_cli_args(workload, model=None, min_memory_mb=None):
    if workload not in WORKLOADS:
        raise ValueError("workload must be local_inference, automation, rest or maintenance")
    args = ["recommend", workload, "--json"]
    if model:
        args.extend(["--model", model])
    if min_memory_mb is not None:
        args.extend(["--min-memory-mb", str(int(min_memory_mb))])
    return args


def pin_cli_args(device_id):
    if not (isinstance(device_id, str) and DEVICE_ID_RE.match(device_id)):
        raise ValueError("a valid device id is required")
    return ["pin", device_id]


def unpin_cli_args():
    return ["unpin"]


def fetch_health_snapshot(fleet_call, device_id=None):
    """Read cached health through the existing coordinator CLI. Never starts a second coordinator."""
    if device_id is not None and not (isinstance(device_id, str) and DEVICE_ID_RE.match(device_id)):
        return {"error": "a valid device id is required", "dispatch": False, "devices": []}
    payload = fleet_call(health_cli_args(device_id))
    if isinstance(payload, dict) and payload.get("error"):
        snap = empty_health_snapshot()
        snap["error"] = str(payload["error"])
        return snap
    return normalize_health_snapshot(payload)


def fetch_placement_recommendation(fleet_call, workload, model=None, min_memory_mb=None):
    """Read-only placement advice. Never dispatches a job."""
    try:
        args = recommend_cli_args(workload, model=model, min_memory_mb=min_memory_mb)
    except (TypeError, ValueError) as exc:
        out = placement_unavailable(fleet_off=False, workload=None)
        out["error"] = str(exc)
        out["explanation"] = str(exc)
        out["deferred"] = True
        return out
    payload = fleet_call(args)
    rec = normalize_recommendation(payload, workload=workload)
    rec["dispatch"] = False
    return rec


def owner_pin(fleet_call, device_id):
    """Explicit owner pin via the existing coordinator admin route. Does not dispatch work."""
    try:
        args = pin_cli_args(device_id)
    except ValueError as exc:
        return {"error": str(exc), "ok": False}
    payload = fleet_call(args)
    if isinstance(payload, dict):
        payload = dict(payload)
        payload.setdefault("dispatch", False)
        return redact_secrets(payload)
    return {"error": "pin failed", "ok": False, "dispatch": False}


def owner_unpin(fleet_call):
    """Explicit owner unpin via the existing coordinator admin route. Does not dispatch work."""
    payload = fleet_call(unpin_cli_args())
    if isinstance(payload, dict):
        payload = dict(payload)
        payload.setdefault("dispatch", False)
        return redact_secrets(payload)
    return {"error": "unpin failed", "ok": False, "dispatch": False}


def debian_health_line(view):
    view = view if isinstance(view, dict) else {}
    health = view.get("health") if isinstance(view.get("health"), dict) else summarize_health(view)
    if not health.get("present") and not health.get("opted_in") and not health.get("pinned"):
        return "health not reported"
    bits = []
    if health.get("battery_pct") is not None:
        bits.append("battery %s%%%s" % (health["battery_pct"], " charging" if health.get("charging") else ""))
    thermal = health.get("thermal_status")
    if thermal:
        bits.append("OVERHEATING" if health.get("overheating") or thermal == "overheating" else "thermal " + thermal)
    if health.get("available_memory_bytes") is not None:
        bits.append("mem " + _bytes_label(health.get("available_memory_bytes")))
    if health.get("models_count"):
        bits.append("models %d" % health["models_count"])
    if health.get("queued_work") is not None:
        bits.append("queued %s" % health["queued_work"])
    if health.get("sample_age_seconds") is not None:
        bits.append("age %ss" % health["sample_age_seconds"])
    if health.get("stale") or health.get("expired"):
        bits.append("STALE")
    if health.get("opted_in"):
        bits.append("opted-in")
    if health.get("pinned"):
        bits.append("PINNED")
    if not health.get("present"):
        bits.append("health not reported")
    return "  ".join(str(x) for x in bits) if bits else "health not reported"


def debian_placement_text(recommendation):
    rec = recommendation if isinstance(recommendation, dict) else placement_unavailable()
    lines = [
        "Placement recommendation (%s)" % (rec.get("workload") or "none"),
        rec.get("explanation") or "No recommendation.",
        PLACEMENT_ADVICE_NOTE,
    ]
    if rec.get("chosen"):
        lines.append("Chosen: %s (%s)" % (rec.get("chosen"), rec.get("chosen_name") or rec.get("chosen")))
    else:
        lines.append("Chosen: none (work deferred)")
    if rec.get("deferred") or rec.get("standalone_pc"):
        lines.append(rec.get("standalone_pc") or STANDALONE_PLACEMENT_NOTICE)
    pin = rec.get("pin") if isinstance(rec.get("pin"), dict) else {}
    if pin.get("device_id"):
        lines.append("Pin: %s  satisfied=%s%s" % (
            pin.get("device_id"),
            pin.get("satisfied"),
            ("  " + pin["reason"]) if pin.get("reason") else "",
        ))
    for item in rec.get("exclusions") or []:
        lines.append("Excluded %s: %s" % (item.get("id") or "?", "; ".join(item.get("reasons") or [])))
    lines.append("dispatch: false")
    return "\n".join(lines)


def debian_device_line(view):
    view = view if isinstance(view, dict) else {}
    bits = [
        view.get("node_label") or NODE_LABELS[NODE_UNKNOWN],
        view.get("name") or "unnamed",
        view.get("state") or "?",
        "connected" if view.get("connected") else "offline",
        view.get("ready_label") or "not ready",
    ]
    if view.get("paused"):
        bits.append("paused")
    if view.get("enabled") is False:
        bits.append("disabled")
    caps = view.get("capabilities") or {}
    ops = [op["name"] for op in caps.get("operations") or [] if op.get("ready")]
    if ops:
        bits.append("ops " + ",".join(ops[:6]))
    models = caps.get("models") or []
    if models:
        bits.append("models " + ",".join(models[:4]))
    vos = view.get("vos_resources") or {}
    if vos.get("present"):
        bits.append("AI budget %s (%s)" % (_bytes_label(vos.get("ai_budget_bytes")), BUDGET_ESTIMATE_LABEL))
    elif view.get("node_type") == NODE_LINUX:
        bits.append("AI budget unknown")
    if caps.get("max_concurrent") is not None:
        bits.append("queue %s/%s" % (caps.get("active_job_count") or 0, caps["max_concurrent"]))
    bits.append("jobs %d" % len(view.get("active_jobs") or []))
    health_bits = debian_health_line(view)
    if health_bits:
        bits.append(health_bits)
    return "  ".join(str(x) for x in bits)


def debian_mesh_line(view):
    view = view if isinstance(view, dict) else mesh_peer_view(view)
    return "%s  %s  %s  %s  %s" % (
        view.get("node_label") or NODE_LABELS[NODE_MESH],
        view.get("name") or "unnamed",
        view.get("network_label") or "offline on mesh",
        view.get("os") or "unknown",
        ", ".join(view.get("ips") or []) or "no mesh address",
    )


def debian_job_line(job):
    job = job if isinstance(job, dict) else {}
    device = job.get("device_id") or "unassigned"
    return "%s  %s  %s  %s  %s" % (
        job.get("id") or "?",
        job.get("state") or "?",
        job.get("op") or "?",
        device,
        job.get("note") or "",
    )


def debian_approval_line(item):
    item = item if isinstance(item, dict) else {}
    return "%s  %s  %s" % (item.get("kind") or "?", item.get("id") or "?", item.get("title") or "")


def debian_status_text(dashboard):
    dashboard = dashboard if isinstance(dashboard, dict) else fleet_off_dashboard()
    if dashboard.get("fleet_off") or not dashboard.get("running"):
        extra = ""
        peers = dashboard.get("mesh_peers") or []
        if peers:
            extra = "\nMesh peers listed separately are network-only; they are not enrolled workers."
        return (dashboard.get("message") or FLEET_OFF_MESSAGE) + extra
    lines = [
        "Coordinator running on %s%s" % (
            dashboard.get("bind") or "local socket",
            "" if dashboard.get("network_enabled") else " (local-only)",
        ),
        "Linux workers: %d" % len(dashboard.get("linux_workers") or []),
        "Android devices: %d" % len(dashboard.get("android_devices") or []),
        "Pending approvals: %d" % int(dashboard.get("pending_approval_count") or 0),
        "Active jobs: %d" % len(dashboard.get("jobs_active") or []),
    ]
    if dashboard.get("durability_warning"):
        lines.append("WARNING: " + str(dashboard["durability_warning"]))
    if dashboard.get("fingerprint_sha256"):
        lines.append("fingerprint sha256: " + str(dashboard["fingerprint_sha256"]))
    return "\n".join(lines)


def attach_dashboard(status, jobs=None, plans=None, mesh_peers=None, health=None):
    """Keep legacy status fields and add the classified dashboard."""
    payload = copy.deepcopy(status) if isinstance(status, dict) else {}
    payload["dashboard"] = build_dashboard(payload, jobs=jobs, plans=plans, mesh_peers=mesh_peers, health=health)
    if payload["dashboard"].get("fleet_off"):
        payload["running"] = False
        payload.setdefault("devices", [])
        payload.setdefault("plans", [])
        payload["jobs"] = []
        payload["message"] = payload["dashboard"]["message"]
    else:
        payload["plans"] = list(plans or [])
        payload["jobs"] = list(jobs or [])
    return redact_secrets(payload)


LOCAL_WORKER_SERVICE = "victor-linux-worker.service"
HOST_APPROVAL_STATES = ("approved", "unapproved", "mismatch", "unenrolled", "missing")
SERVICE_STATES = ("active", "inactive", "unavailable")
MACHINE_ID_RE = re.compile(r"\b[0-9a-f]{32}\b", re.I)
SYSTEMD_ABSENT_MARKERS = (
    "failed to connect to bus",
    "no medium found",
    "system has not been booted with systemd",
    "failed to get d-bus connection",
    "dbus_session_bus_address",
    "xdg_runtime_dir",
)
LOCAL_WORKER_NOT_INSTALLED = (
    "Local Linux worker is not installed. This PC is a standalone workstation."
)
LOCAL_WORKER_NOT_ENROLLED = (
    "Local Linux worker is installed but not enrolled. This PC can stay a standalone workstation."
)
LOCAL_WORKER_NO_STORAGE = (
    "Local Linux worker needs persistent writable storage. This session can stay a standalone workstation."
)
LOCAL_WORKER_SYSTEMD_UNAVAILABLE = (
    "The systemd user manager is unavailable on this session. "
    "The local worker service cannot be queried or stopped here."
)
APPROVE_HOST_CONFIRM = (
    "Approve this host for the local Linux worker? This records owner approval for this machine. "
    "It does not start or enable the worker service."
)
REVOKE_HOST_CONFIRM = (
    "Revoke this host's Linux worker approval? The opt-in user service will refuse to start "
    "until this machine is approved again. This does not start the worker."
)
STOP_WORKER_CONFIRM = (
    "Stop the local victor-linux-worker user service? This does not enable or start the worker."
)


def sanitize_local_worker_text(text):
    """Drop secret-like values and raw machine-id strings from owner-facing text."""
    if not isinstance(text, str):
        return ""
    cleaned = MACHINE_ID_RE.sub("[redacted]", text)
    cleaned = re.sub(
        r"(?i)(pairing[_-]?secret|credential|token|password|private[_-]?key)\s*[:=]\s*\S+",
        r"\1=[redacted]",
        cleaned,
    )
    return cleaned.strip()


def policy_digest_for(policy):
    if not isinstance(policy, dict):
        return None
    try:
        return linux_host.policy_digest(policy)
    except (TypeError, ValueError):
        return None


def policy_summary(policy):
    """Owner-facing policy summary. Paths only; never key-file contents."""
    if not isinstance(policy, dict):
        return None
    summary = {
        "workspace": policy.get("workspace"),
        "model_port": policy.get("model_port"),
        "model": policy.get("model"),
        "model_key_file": policy.get("model_key_file"),
        "accept_inputs": bool(policy.get("accept_inputs")),
        "accept_outputs": bool(policy.get("accept_outputs")),
        "ai_budget_cap_mib": policy.get("ai_budget_cap_mib"),
    }
    if policy.get("ai_budget_mb") is not None:
        summary["ai_budget_mb"] = policy.get("ai_budget_mb")
    if policy.get("require_inference_approval"):
        summary["require_inference_approval"] = True
    if policy.get("allow_dev_jobs"):
        summary["allow_dev_jobs"] = True
        summary["dev_workspace"] = policy.get("dev_workspace")
        summary["allow_unsandboxed_local"] = bool(policy.get("allow_unsandboxed_local"))
    return redact_secrets(summary)


def classify_user_service(returncode, stdout="", stderr=""):
    """Map `systemctl --user is-active` to active, inactive, or unavailable."""
    text = ("%s\n%s" % (stdout or "", stderr or "")).strip().lower()
    if any(marker in text for marker in SYSTEMD_ABSENT_MARKERS):
        return "unavailable"
    state = (stdout or "").strip().lower()
    if state == "active":
        return "active"
    if state in ("inactive", "failed", "activating", "deactivating", "reloading", "unknown"):
        return "inactive"
    if returncode in (0, 3, 4):
        return "inactive"
    return "unavailable"


def local_worker_standalone(*, installed=False, enrolled=False, reason=None, service="unavailable"):
    message = reason or (LOCAL_WORKER_NOT_INSTALLED if not installed else LOCAL_WORKER_NOT_ENROLLED)
    service = service if service in SERVICE_STATES else "unavailable"
    return redact_secrets({
        "standalone": True,
        "installed": bool(installed),
        "enrolled": bool(enrolled),
        "revoked": False,
        "host_approval": "unenrolled" if installed else "missing",
        "host_approval_file": "missing",
        "service": service,
        "service_unit": LOCAL_WORKER_SERVICE,
        "policy": None,
        "policy_digest": None,
        "policy_summary": None,
        "coordinator_pin_present": False,
        "device_id": None,
        "message": message,
        "can_approve": False,
        "can_revoke": False,
        "can_stop": service == "active",
        "auto_start": False,
        "auto_approve": False,
    })


def normalize_local_worker_health(health, service="unavailable", installed=True):
    """Build the Control Center local-worker view from `health --json` plus service state."""
    service = service if service in SERVICE_STATES else "unavailable"
    if not installed:
        return local_worker_standalone(installed=False, service=service)
    if not isinstance(health, dict) or health.get("error"):
        err = sanitize_local_worker_text(str((health or {}).get("error") or "health unavailable"))
        lowered = err.lower()
        if "not installed" in lowered or "no such file" in lowered or "unavailable" in lowered:
            return local_worker_standalone(installed=False, service=service, reason=LOCAL_WORKER_NOT_INSTALLED)
        if "persistent" in lowered or "storage" in lowered:
            return local_worker_standalone(installed=True, service=service, reason=LOCAL_WORKER_NO_STORAGE)
        return local_worker_standalone(installed=True, service=service, reason=err or LOCAL_WORKER_NOT_ENROLLED)
    enrolled = health.get("enrolled") is True
    revoked = health.get("revoked") is True
    approval = health.get("host_approval") if health.get("host_approval") in HOST_APPROVAL_STATES else (
        "unenrolled" if not enrolled else "unapproved"
    )
    if approval == "unapproved":
        file_state = "missing"
    elif approval in ("approved", "mismatch"):
        file_state = "present"
    else:
        file_state = "missing"
    policy = health.get("policy") if isinstance(health.get("policy"), dict) else None
    digest = policy_digest_for(policy)
    standalone = (not enrolled) or revoked
    if standalone:
        message = LOCAL_WORKER_NOT_ENROLLED if not revoked else (
            "Local Linux worker enrollment is revoked. This PC can stay a standalone workstation."
        )
    elif approval == "approved":
        message = "Local Linux worker is enrolled and this machine is approved."
    elif approval == "mismatch":
        message = "Host approval does not match this machine or the owner-approved policy."
    elif approval == "unapproved":
        message = "Local Linux worker is enrolled. Host approval is missing for this machine."
    else:
        message = LOCAL_WORKER_NOT_ENROLLED
    view = {
        "standalone": standalone,
        "installed": True,
        "enrolled": enrolled,
        "revoked": revoked,
        "host_approval": approval,
        "host_approval_file": file_state,
        "service": service,
        "service_unit": LOCAL_WORKER_SERVICE,
        "policy": policy_summary(policy),
        "policy_digest": digest,
        "policy_summary": policy_summary(policy),
        "coordinator_pin_present": health.get("coordinator_pin_present") is True,
        "device_id": health.get("device_id") if enrolled else None,
        "message": message,
        "can_approve": enrolled and not revoked,
        "can_revoke": bool(installed),
        "can_stop": service == "active",
        "auto_start": False,
        "auto_approve": False,
    }
    if service == "unavailable":
        view["service_message"] = LOCAL_WORKER_SYSTEMD_UNAVAILABLE
    return redact_secrets(view)


def fetch_local_worker_status(worker_call, service_query):
    """Read local worker health and user-service state. Never starts or approves."""
    service = "unavailable"
    try:
        service = service_query()
    except Exception:
        service = "unavailable"
    if service not in SERVICE_STATES:
        service = "unavailable"
    try:
        health = worker_call(["health", "--json"])
    except FileNotFoundError:
        return local_worker_standalone(installed=False, service=service)
    except Exception as exc:
        return local_worker_standalone(
            installed=True, service=service,
            reason=sanitize_local_worker_text(str(exc)) or LOCAL_WORKER_NOT_ENROLLED,
        )
    if isinstance(health, dict) and health.get("missing"):
        return local_worker_standalone(installed=False, service=service)
    return normalize_local_worker_health(health, service=service, installed=True)


def require_owner_confirm(body, action):
    body = body if isinstance(body, dict) else {}
    if body.get("confirm") is True:
        return None
    return {"error": "%s requires explicit confirmation" % action, "ok": False, "auto_start": False}


def owner_approve_host(worker_call, body=None):
    """Record host approval only after explicit owner confirmation. Never starts the worker."""
    refused = require_owner_confirm(body, "approve-host")
    if refused:
        return refused
    try:
        result = worker_call(["approve-host"])
    except FileNotFoundError:
        return {"error": LOCAL_WORKER_NOT_INSTALLED, "ok": False, "standalone": True, "auto_start": False}
    except Exception as exc:
        return {"error": sanitize_local_worker_text(str(exc)) or "approve-host failed", "ok": False, "auto_start": False}
    if isinstance(result, dict) and result.get("error"):
        out = dict(result)
        out["error"] = sanitize_local_worker_text(str(out["error"]))
        out["ok"] = False
        out["auto_start"] = False
        return redact_secrets(out)
    message = "Host approved for this machine. The worker service was not started."
    if isinstance(result, dict) and result.get("message"):
        message = sanitize_local_worker_text(str(result["message"])) or message
    elif isinstance(result, str) and result.strip():
        message = sanitize_local_worker_text(result)
    return {"ok": True, "message": message, "auto_start": False, "auto_approve": False}


def owner_revoke_host(worker_call, body=None):
    """Remove host approval only after explicit owner confirmation. Never starts the worker."""
    refused = require_owner_confirm(body, "revoke-host")
    if refused:
        return refused
    try:
        result = worker_call(["revoke-host"])
    except FileNotFoundError:
        return {"error": LOCAL_WORKER_NOT_INSTALLED, "ok": False, "standalone": True, "auto_start": False}
    except Exception as exc:
        return {"error": sanitize_local_worker_text(str(exc)) or "revoke-host failed", "ok": False, "auto_start": False}
    if isinstance(result, dict) and result.get("error"):
        out = dict(result)
        out["error"] = sanitize_local_worker_text(str(out["error"]))
        out["ok"] = False
        out["auto_start"] = False
        return redact_secrets(out)
    message = "Host approval revoked. The worker service was not started."
    if isinstance(result, dict) and result.get("message"):
        message = sanitize_local_worker_text(str(result["message"])) or message
    elif isinstance(result, str) and result.strip():
        message = sanitize_local_worker_text(result)
    return {"ok": True, "message": message, "auto_start": False}


def owner_stop_local_worker(stop_call, body=None):
    """Stop the opt-in user service after confirmation. Never enables or starts it."""
    refused = require_owner_confirm(body, "stop")
    if refused:
        return refused
    try:
        result = stop_call()
    except Exception as exc:
        text = sanitize_local_worker_text(str(exc))
        if any(marker in text.lower() for marker in SYSTEMD_ABSENT_MARKERS):
            return {"error": LOCAL_WORKER_SYSTEMD_UNAVAILABLE, "ok": False, "service": "unavailable", "auto_start": False}
        return {"error": text or LOCAL_WORKER_SYSTEMD_UNAVAILABLE, "ok": False, "auto_start": False}
    if isinstance(result, dict):
        if result.get("service") == "unavailable" or result.get("unavailable"):
            return {
                "error": LOCAL_WORKER_SYSTEMD_UNAVAILABLE, "ok": False,
                "service": "unavailable", "auto_start": False,
            }
        if result.get("error"):
            err = sanitize_local_worker_text(str(result["error"]))
            if any(marker in err.lower() for marker in SYSTEMD_ABSENT_MARKERS):
                err = LOCAL_WORKER_SYSTEMD_UNAVAILABLE
            return {"error": err, "ok": False, "service": result.get("service") or "unavailable", "auto_start": False}
        return {
            "ok": True,
            "message": result.get("message") or "Local Linux worker service stopped. It was not enabled or started.",
            "service": result.get("service") or "inactive",
            "auto_start": False,
        }
    return {"ok": True, "message": "Local Linux worker service stopped. It was not enabled or started.",
            "service": "inactive", "auto_start": False}


def debian_local_worker_text(status):
    status = status if isinstance(status, dict) else local_worker_standalone()
    lines = [
        "Local Linux worker",
        status.get("message") or LOCAL_WORKER_NOT_INSTALLED,
        "enrolled: %s" % ("yes" if status.get("enrolled") else "no"),
        "host approval: %s" % (status.get("host_approval") or "missing"),
        "host-approval.json: %s" % (status.get("host_approval_file") or "missing"),
        "user service: %s" % (status.get("service") or "unavailable"),
    ]
    if status.get("policy_digest"):
        lines.append("policy digest: %s" % status["policy_digest"])
    summary = status.get("policy_summary") or status.get("policy")
    if isinstance(summary, dict):
        bits = []
        if summary.get("workspace"):
            bits.append("workspace " + str(summary["workspace"]))
        if summary.get("model"):
            bits.append("model " + str(summary["model"]))
        if summary.get("accept_inputs"):
            bits.append("accept-inputs")
        if summary.get("accept_outputs"):
            bits.append("accept-outputs")
        lines.append("policy: " + (", ".join(bits) if bits else "default read-only"))
    elif status.get("enrolled"):
        lines.append("policy: none recorded")
    if status.get("service_message"):
        lines.append(status["service_message"])
    lines.append("Approve, revoke and stop need explicit owner confirmation. Nothing starts automatically.")
    return "\n".join(lines)
