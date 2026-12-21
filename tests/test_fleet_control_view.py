"""Shared Control Center fleet dashboard: node types, capacity labels, jobs, approvals, secrets, fleet-off."""
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fleet"))

from victorfleet import control_view as cv  # noqa: E402


LINUX = {
    "id": "dev-linux01",
    "name": "pc-01",
    "state": "paired",
    "enabled": True,
    "paused": False,
    "connected": True,
    "active_jobs": ["plan-a.inv"],
    "capabilities": {
        "platform": "linux",
        "max_concurrent": 1,
        "operations": {
            "linux.hardware": {"available": True, "granted": True},
            "inference.run": {"available": True, "granted": True, "model_id": "victor-local"},
        },
        "vos_resources": {
            "schema": 1,
            "profile": "balanced",
            "thermal": "unknown",
            "inference_ready": True,
            "ram_total_bytes": 8 << 30,
            "ram_available_bytes": 4 << 30,
            "ai_budget_bytes": 3 << 30,
            "headroom_bytes": 1 << 30,
            "models": [{"id": "victor-local"}],
        },
        "root": {"available": False, "granted": False},
    },
    "device_state": {},
    "features": {},
}

ANDROID = {
    "id": "dev-phone01",
    "name": "pixel",
    "state": "paired",
    "enabled": True,
    "paused": False,
    "connected": True,
    "active_jobs": [],
    "capabilities": {
        "max_concurrent": 2,
        "operations": {
            "hash_files": {"available": True, "granted": True},
            "terminal.session": {"available": True, "granted": True, "status": "ready"},
        },
        "root": {"available": False, "granted": False},
    },
    "device_state": {"battery_percent": 80, "thermal": "none"},
    "features": {"terminal": {"state": "ready"}, "messaging_sms": {"state": "ready"}},
}

MESH = {"name": "USB test PC", "os": "linux", "online": True, "ips": ["100.64.0.2"], "target": "100.64.0.2"}


def test_classifies_linux_android_and_unknown():
    assert cv.classify_enrolled_device(LINUX) == cv.NODE_LINUX
    assert cv.classify_enrolled_device(ANDROID) == cv.NODE_ANDROID
    assert cv.classify_enrolled_device({"id": "dev-new", "capabilities": {}}) == cv.NODE_UNKNOWN


def test_mesh_peer_is_never_ready_or_enrolled():
    view = cv.mesh_peer_view(MESH)
    assert view["node_type"] == cv.NODE_MESH
    assert view["ready"] is False
    assert view["enrolled"] is False
    assert "not an enrolled worker" in view["ready_label"]
    assert cv.enrolled_ready(MESH, cv.NODE_MESH) is False


def test_linux_capabilities_models_budget_and_queue():
    view = cv.device_view(LINUX)
    assert view["node_label"] == "Linux compute worker"
    assert view["ready"] is True
    assert view["phone_controls"] is False
    names = [op["name"] for op in view["capabilities"]["operations"]]
    assert "linux.hardware" in names and "inference.run" in names
    assert "victor-local" in view["capabilities"]["models"]
    assert view["capabilities"]["max_concurrent"] == 1
    assert view["capabilities"]["queue_slots_free"] == 0
    vos = view["vos_resources"]
    assert vos["present"] is True
    assert vos["ai_budget_bytes"] == 3 << 30
    assert vos["estimate"] is True
    assert vos["verified_capacity"] is False
    assert "hardware estimate" in vos["label"]
    assert "not verified" in vos["label"]


def test_offline_or_disabled_worker_is_not_ready():
    offline = dict(LINUX, connected=False)
    disabled = dict(LINUX, enabled=False)
    assert cv.device_view(offline)["ready"] is False
    assert cv.device_view(disabled)["ready"] is False


def test_dashboard_jobs_and_pending_approvals():
    status = {"running": True, "bind": "127.0.0.1:19970", "devices": [LINUX, ANDROID], "job_counts": {"queued": 1}}
    jobs = [
        {"id": "plan-a.inv", "plan_id": "plan-a", "op": "linux.hardware", "state": "running", "attempts": 1, "note": None},
        {"id": "plan-b.hash", "plan_id": "plan-b", "op": "hash_files", "state": "awaiting_approval", "attempts": 1, "note": "owner"},
        {"id": "plan-c.old", "plan_id": "plan-c", "op": "linux.hash_text", "state": "succeeded", "attempts": 1, "note": None},
    ]
    plans = [{"id": "plan-b", "title": "Hash batch", "state": "proposed"}, {"id": "plan-a", "title": "Inventory", "state": "approved"}]
    dash = cv.build_dashboard(status, jobs=jobs, plans=plans, mesh_peers=[MESH])
    assert [d["id"] for d in dash["linux_workers"]] == ["dev-linux01"]
    assert [d["id"] for d in dash["android_devices"]] == ["dev-phone01"]
    assert dash["mesh_peers"][0]["ready"] is False
    assert {j["id"] for j in dash["jobs_active"]} == {"plan-a.inv", "plan-b.hash"}
    assert dash["jobs_active"][0]["cancellable"] is True
    assert dash["jobs_recent"][0]["id"] == "plan-c.old"
    assert dash["jobs_recent"][0]["cancellable"] is False
    kinds = {(a["kind"], a["id"]) for a in dash["pending_approvals"]}
    assert ("plan", "plan-b") in kinds
    assert ("job", "plan-b.hash") in kinds
    assert dash["pending_approval_count"] == 2


def test_fleet_off_is_standalone_without_fake_workers():
    dash = cv.build_dashboard({"running": False, "persistence": {"durable": True}}, mesh_peers=[MESH])
    assert dash["fleet_off"] is True
    assert dash["standalone"] is True
    assert dash["linux_workers"] == []
    assert dash["android_devices"] == []
    assert dash["jobs_active"] == []
    assert dash["pending_approval_count"] == 0
    assert "Fleet off" in dash["message"]
    assert dash["mesh_peers"][0]["ready"] is False
    text = cv.debian_status_text(dash)
    assert "Fleet off" in text
    assert "standalone" in text


def test_unavailable_cli_is_honest_fleet_off():
    dash = cv.build_dashboard({"error": "fleet CLI unavailable: missing"})
    assert dash["fleet_off"] is True
    assert dash["unavailable"] is True
    assert "unavailable" in dash["message"]


def test_secret_redaction_strips_credentials_and_pairing_keys():
    dirty = {
        "running": True,
        "devices": [dict(LINUX, token="device-secret", pairing_secret="pair-me", credential="abc")],
        "token_hash": "nope",
        "fingerprint_sha256": "ab" * 32,
        "nested": {"api_key": "k", "name": "ok"},
    }
    clean = cv.redact_secrets(dirty)
    blob = json.dumps(clean)
    assert "device-secret" not in blob
    assert "pair-me" not in blob
    assert "token_hash" not in clean
    assert "api_key" not in clean["nested"]
    assert clean["fingerprint_sha256"] == "ab" * 32
    assert clean["nested"]["name"] == "ok"
    attached = cv.attach_dashboard(dirty, jobs=[], plans=[])
    dumped = json.dumps(attached)
    assert "device-secret" not in dumped
    assert "pair-me" not in dumped


def test_debian_lines_distinguish_node_types_and_label_estimates():
    linux = cv.debian_device_line(cv.device_view(LINUX))
    android = cv.debian_device_line(cv.device_view(ANDROID))
    mesh = cv.debian_mesh_line(cv.mesh_peer_view(MESH))
    assert linux.startswith("Linux compute worker")
    assert "hardware estimate" in linux
    assert android.startswith("Android device")
    assert mesh.startswith("Network-only mesh peer")
    assert "not an enrolled worker" in cv.mesh_peer_view(MESH)["ready_label"]
    assert "ready" not in mesh.lower() or "not" in mesh.lower()


HEALTH = {
    "ttl_s": 120,
    "pin": "dev-phone01",
    "dispatch": False,
    "devices": [
        {
            "id": "dev-linux01", "name": "pc-01", "state": "paired", "online": True,
            "health_opt_in": False, "pinned": False, "stale": False, "fresh": False,
            "sample_age_seconds": None, "summary": None,
        },
        {
            "id": "dev-phone01", "name": "pixel", "state": "paired", "online": True,
            "health_opt_in": True, "pinned": True, "stale": False, "fresh": True,
            "sample_age_seconds": 12.0,
            "summary": {
                "schema": "victorlinux_fleet_health_v1", "version": 1,
                "battery_pct": 64, "charging": True, "thermal_status": "warm",
                "available_memory_bytes": 2 << 30, "models_available": ["victor-local", "tiny"],
                "queued_work": 0,
            },
        },
    ],
}


def test_health_fields_optional_for_older_clients():
    view = cv.device_view(ANDROID)
    assert view["health"]["present"] is False
    assert view["health"]["battery_pct"] is None
    dash = cv.build_dashboard({"running": True, "devices": [LINUX, ANDROID]})
    assert dash["android_devices"][0]["health"]["present"] is False


def test_dashboard_merges_health_summary_fields():
    dash = cv.build_dashboard({"running": True, "devices": [LINUX, ANDROID]}, health=HEALTH)
    phone = dash["android_devices"][0]["health"]
    assert phone["present"] is True
    assert phone["battery_pct"] == 64
    assert phone["charging"] is True
    assert phone["thermal_status"] == "warm"
    assert phone["available_memory_bytes"] == 2 << 30
    assert phone["models"] == ["victor-local", "tiny"]
    assert phone["models_count"] == 2
    assert phone["queued_work"] == 0
    assert phone["sample_age_seconds"] == 12.0
    assert phone["stale"] is False
    assert phone["opted_in"] is True
    assert phone["pinned"] is True
    linux = dash["linux_workers"][0]["health"]
    assert linux["present"] is False
    line = cv.debian_device_line(dash["android_devices"][0])
    assert "battery 64%" in line
    assert "charging" in line
    assert "thermal warm" in line
    assert "PINNED" in line


def test_stale_and_overheating_health_are_flagged():
    stale = {
        "ttl_s": 120, "pin": None, "dispatch": False,
        "devices": [{
            "id": "dev-phone01", "name": "pixel", "online": True, "health_opt_in": True,
            "pinned": False, "stale": True, "fresh": False, "sample_age_seconds": 240,
            "summary": {"battery_pct": 9, "charging": False, "thermal_status": "overheating",
                        "available_memory_bytes": 128 << 20, "models_available": [], "queued_work": 3},
        }],
    }
    dash = cv.build_dashboard({"running": True, "devices": [ANDROID]}, health=stale)
    health = dash["devices"][0]["health"]
    assert health["stale"] is True and health["expired"] is True
    assert health["overheating"] is True
    line = cv.debian_health_line(dash["devices"][0])
    assert "OVERHEATING" in line
    assert "STALE" in line


def test_placement_helpers_keep_dispatch_false_and_explain_deferral():
    rec = cv.normalize_recommendation({
        "workload": "maintenance",
        "chosen": None,
        "deferred": True,
        "explanation": "No suitable phone for maintenance; work is deferred.",
        "devices": [{"id": "dev-phone01", "name": "pixel", "eligible": False,
                     "reasons": ["device offline"]}],
        "dispatch": True,
    }, workload="maintenance")
    assert rec["dispatch"] is False
    assert rec["deferred"] is True
    assert rec["exclusions"][0]["id"] == "dev-phone01"
    assert "Standalone PC operation is preserved" in rec["standalone_pc"]
    text = cv.debian_placement_text(rec)
    assert "Chosen: none" in text
    assert "Standalone PC" in text
    off = cv.build_dashboard({"running": False})
    assert off["placement"]["dispatch"] is False
    assert off["placement"]["deferred"] is True
    assert "standalone" in off["placement"]["standalone_pc"].lower()


def test_pin_unpin_cli_helpers_validate_device_ids():
    assert cv.pin_cli_args("dev-phone01") == ["pin", "dev-phone01"]
    assert cv.unpin_cli_args() == ["unpin"]
    assert cv.health_cli_args() == ["health", "--json"]
    assert cv.recommend_cli_args("rest") == ["recommend", "rest", "--json"]
    try:
        cv.pin_cli_args("bad id")
        raise AssertionError("expected invalid id to fail")
    except ValueError:
        pass


POLICY = {
    "workspace": None, "model_port": None, "model": None, "model_key_file": None,
    "accept_inputs": False, "accept_outputs": False, "ai_budget_cap_mib": None,
}


def test_local_worker_health_states_and_secret_redaction():
    unapproved = cv.normalize_local_worker_health({
        "enrolled": True, "device_id": "device-local-1", "revoked": False,
        "coordinator_pin_present": True, "host_approval": "unapproved", "policy": None,
        "credential": "nope", "token": "zzz",
    }, service="inactive")
    assert unapproved["host_approval"] == "unapproved"
    assert unapproved["host_approval_file"] == "missing"
    assert unapproved["service"] == "inactive"
    blob = json.dumps(unapproved)
    assert "nope" not in blob and "zzz" not in blob
    mismatch = cv.normalize_local_worker_health({
        "enrolled": True, "device_id": "device-local-1", "revoked": False,
        "coordinator_pin_present": True, "host_approval": "mismatch", "policy": POLICY,
    }, service="active")
    assert mismatch["host_approval"] == "mismatch"
    assert mismatch["policy_digest"]
    missing = cv.normalize_local_worker_health({
        "enrolled": False, "revoked": False, "host_approval": "unenrolled",
    }, service="unavailable")
    assert missing["standalone"] is True
    assert "standalone" in missing["message"].lower()
    absent = cv.normalize_local_worker_health({"error": "victor-linux-worker is not installed", "missing": True})
    assert absent["installed"] is False
    assert "not installed" in absent["message"]


def test_systemd_absent_is_unavailable_not_an_error_dump():
    assert cv.classify_user_service(1, "", "Failed to connect to bus: No medium found") == "unavailable"
    assert cv.classify_user_service(3, "inactive\n", "") == "inactive"
    assert cv.classify_user_service(0, "active\n", "") == "active"


def test_local_worker_actions_require_confirmation_and_never_autostart():
    calls = []

    def worker(args):
        calls.append(list(args))
        return {"message": "ok"}

    refused = cv.owner_approve_host(worker, {})
    assert "confirmation" in refused["error"]
    assert calls == []
    approved = cv.owner_approve_host(worker, {"confirm": True})
    assert approved["ok"] is True and approved["auto_start"] is False
    revoked = cv.owner_revoke_host(worker, {"confirm": True})
    assert revoked["ok"] is True
    stop_refused = cv.owner_stop_local_worker(lambda: {"ok": True}, {})
    assert "confirmation" in stop_refused["error"]
    stopped = cv.owner_stop_local_worker(
        lambda: {"error": "Failed to connect to bus: No medium found", "unavailable": True},
        {"confirm": True},
    )
    assert stopped["ok"] is False
    assert "systemd user manager is unavailable" in stopped["error"]
    assert calls == [["approve-host"], ["revoke-host"]]


def test_machine_id_is_redacted_from_local_worker_text():
    text = cv.sanitize_local_worker_text("machine aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa token=secret-value")
    assert "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa" not in text
    assert "secret-value" not in text
