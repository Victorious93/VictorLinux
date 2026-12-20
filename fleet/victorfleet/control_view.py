"""Control Center fleet dashboard: classify nodes, summarize live worker state, redact secrets.

This module does not start a coordinator, open a listener, or talk to the network.
Callers pass the existing `victor-fleet status/jobs/plans` payloads (and optional
Mesh discovery rows). Hardware estimates are labelled as estimates, never as
verified inference capacity.
"""
from __future__ import annotations

import copy
import re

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
    })


def build_dashboard(status, jobs=None, plans=None, mesh_peers=None):
    """Build the Control Center view from existing coordinator CLI payloads."""
    status = status if isinstance(status, dict) else {}
    if status.get("error") and not status.get("running"):
        return fleet_off_dashboard(status, unavailable=True, mesh_peers=mesh_peers)
    if not status.get("running"):
        return fleet_off_dashboard(status, unavailable=False, mesh_peers=mesh_peers)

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
    }
    return redact_secrets(dashboard)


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


def attach_dashboard(status, jobs=None, plans=None, mesh_peers=None):
    """Keep legacy status fields and add the classified dashboard."""
    payload = copy.deepcopy(status) if isinstance(status, dict) else {}
    payload["dashboard"] = build_dashboard(payload, jobs=jobs, plans=plans, mesh_peers=mesh_peers)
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
