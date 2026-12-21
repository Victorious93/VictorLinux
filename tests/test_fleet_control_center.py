"""Control Center (Arch web) fleet terminal / draft actions: strict input mapping to CLI arguments, no shell, no credentials."""
import json

import pytest

import control_center as cc


@pytest.fixture
def app(monkeypatch, tmp_path):
    monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp_path / "cache" / "cc.token"))
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    a = cc.App()
    calls = []
    monkeypatch.setattr(a, "fleet", lambda args, timeout=30: calls.append(list(args)) or {"id": "draft-1", "state": "pending"})
    a.calls = calls
    return a


def test_sms_draft_maps_fields_to_cli_args_without_a_shell(app):
    code, r = app.fleet_draft({"device": "dev-abc123", "channel": "sms", "to": ["+15550100"], "body": "hi there"})
    assert code == 200 and r["state"] == "pending"
    assert app.calls == [["message", "draft-sms", "dev-abc123", "--to", "+15550100", "--body", "hi there"]]


def test_email_draft_includes_cc_bcc_subject(app):
    code, _ = app.fleet_draft({"device": "dev-1", "channel": "email", "to": ["a@example.test"], "cc": ["b@example.test"], "bcc": ["c@example.test"],
                               "subject": "Hello", "body": "text"})
    assert code == 200
    assert app.calls[0] == ["message", "draft-email", "dev-1", "--to", "a@example.test", "--cc", "b@example.test", "--bcc", "c@example.test",
                            "--body", "text", "--subject", "Hello"]


@pytest.mark.parametrize("bad", [
    {"device": "../x", "channel": "sms", "to": ["+1"], "body": "x"},
    {"device": "dev-1", "channel": "fax", "to": ["+1"], "body": "x"},
    {"device": "dev-1", "channel": "sms", "to": [], "body": "x"},
    {"device": "dev-1", "channel": "sms", "to": ["--body"], "body": "x"},              # option injection
    {"device": "dev-1", "channel": "sms", "to": ["+1"], "cc": ["a@b.c"], "body": "x"},
    {"device": "dev-1", "channel": "email", "to": ["a@b.c"], "subject": "x\nBcc: e@x", "body": "x"},
    {"device": "dev-1", "channel": "email", "to": ["a@b.c"], "body": 5},
])
def test_invalid_drafts_are_refused_before_reaching_the_cli(app, bad):
    code, r = app.fleet_draft(bad)
    assert code == 400 and "error" in r
    assert app.calls == []


def test_terminal_requires_a_valid_device_id(app):
    assert app.fleet_terminal({"device": "x y; rm -rf /"})[0] == 400
    assert app.fleet_terminal({})[0] == 400


LINUX = {
    "id": "dev-linux01", "name": "pc-01", "state": "paired", "enabled": True, "paused": False, "connected": True,
    "active_jobs": ["plan-a.inv"],
    "capabilities": {"platform": "linux", "max_concurrent": 1,
                     "operations": {"linux.hardware": {"available": True, "granted": True},
                                    "inference.run": {"available": True, "granted": True, "model_id": "local"}},
                     "vos_resources": {"schema": 1, "profile": "balanced", "thermal": "unknown", "inference_ready": True,
                                       "ram_total_bytes": 8 << 30, "ram_available_bytes": 4 << 30, "ai_budget_bytes": 3 << 30}},
    "device_state": {}, "features": {},
}
ANDROID = {
    "id": "dev-phone01", "name": "pixel", "state": "paired", "enabled": True, "paused": False, "connected": True,
    "active_jobs": [],
    "capabilities": {"operations": {"hash_files": {"available": True, "granted": True},
                                    "terminal.session": {"available": True, "granted": True}},
                     "max_concurrent": 2, "root": {"granted": False}},
    "device_state": {"battery_percent": 77}, "features": {"terminal": {"state": "ready"}},
}


@pytest.fixture
def dash_app(monkeypatch, tmp_path):
    monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp_path / "cache" / "cc.token"))
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    monkeypatch.setenv("VICTOR_FLEET_LIB", str(__import__("pathlib").Path(__file__).resolve().parents[1] / "fleet"))
    a = cc.App()
    state = {"running": True}

    def fleet(args, timeout=30):
        a.calls.append(list(args))
        if args[0] == "status":
            if not state["running"]:
                return {"running": False, "persistence": {"durable": True, "reason": "test"}}
            return {"running": True, "bind": "127.0.0.1:19970", "network_enabled": False,
                    "fingerprint_sha256": "cd" * 32, "devices": [LINUX, ANDROID],
                    "job_counts": {"running": 1}, "token": "must-not-leak"}
        if args[0] == "jobs":
            return [{"id": "plan-a.inv", "plan_id": "plan-a", "op": "linux.hardware", "state": "running", "attempts": 1, "note": None},
                    {"id": "plan-b.hash", "plan_id": "plan-b", "op": "hash_files", "state": "queued", "attempts": 0, "note": None}]
        if args[0] == "plans":
            return [{"id": "plan-b", "title": "Hashes", "state": "proposed"}]
        if args[0] in ("cancel", "disable", "enable", "revoke", "pause", "resume"):
            return {"ok": True}
        if args[:2] == ["health", "--json"]:
            return {
                "ttl_s": 120, "pin": "dev-phone01", "dispatch": False,
                "devices": [
                    {"id": "dev-linux01", "name": "pc-01", "state": "paired", "online": True,
                     "health_opt_in": False, "pinned": False, "stale": False, "fresh": False,
                     "sample_age_seconds": None, "summary": None},
                    {"id": "dev-phone01", "name": "pixel", "state": "paired", "online": True,
                     "health_opt_in": True, "pinned": True, "stale": True, "fresh": False,
                     "sample_age_seconds": 200,
                     "summary": {"schema": "victorlinux_fleet_health_v1", "version": 1,
                                 "battery_pct": 18, "charging": False, "thermal_status": "overheating",
                                 "available_memory_bytes": 512 << 20, "models_available": ["victor-local"],
                                 "queued_work": 1}},
                ],
            }
        if args[0] == "recommend":
            return {
                "workload": args[1], "chosen": None, "chosen_name": None, "deferred": True,
                "explanation": "No suitable phone for %s; work is deferred." % args[1],
                "devices": [{"id": "dev-phone01", "name": "pixel", "eligible": False,
                             "reasons": ["thermal status overheating", "health summary stale"]}],
                "pin": {"device_id": "dev-phone01", "satisfied": False,
                        "reason": "pinned device dev-phone01 could not be used: thermal status overheating"},
                "standalone_pc": "Standalone PC operation is preserved. Recommendations are read-only advice; no job was dispatched and the PC workstation continues to run locally.",
                "dispatch": False,
            }
        if args[0] == "pin":
            return {"ok": True, "pin": args[1]}
        if args[0] == "unpin":
            return {"ok": True, "pin": None}
        return {"error": "unexpected " + args[0]}

    a.calls = []
    a.worker_calls = []
    a.systemctl_calls = []
    a.state = state
    a.worker_health = {
        "enrolled": True, "device_id": "device-local-1", "revoked": False,
        "coordinator_pin_present": True, "host_approval": "unapproved", "policy": None,
        "credential": "must-not-leak-worker", "token": "worker-token",
    }

    def linux_worker(args, timeout=30):
        a.worker_calls.append(list(args))
        if args[:2] == ["health", "--json"]:
            return dict(a.worker_health)
        if args == ["approve-host"]:
            a.worker_health = dict(a.worker_health, host_approval="approved", policy={
                "workspace": None, "model_port": None, "model": None, "model_key_file": None,
                "accept_inputs": False, "accept_outputs": False, "ai_budget_cap_mib": None,
            })
            return {"message": "Host approved for this machine and the enrolled worker state."}
        if args == ["revoke-host"]:
            a.worker_health = dict(a.worker_health, host_approval="unapproved", policy=None)
            return {"message": "Host approval revoked."}
        return {"error": "unexpected worker " + " ".join(args)}

    def systemctl_user(args, timeout=15):
        a.systemctl_calls.append(list(args))
        if args[:2] == ["--user", "is-active"]:
            return 1, "", "Failed to connect to bus: No medium found"
        if args[:2] == ["--user", "stop"]:
            return 1, "", "Failed to connect to bus: No medium found"
        return 2, "", "refusing to enable or start the local worker service"

    monkeypatch.setattr(a, "fleet", fleet)
    monkeypatch.setattr(a, "linux_worker", linux_worker)
    monkeypatch.setattr(a, "systemctl_user", systemctl_user)
    monkeypatch.setattr(a, "pc_node_api", lambda action, ip=None: (200, {"connected": True, "nodes": [
        {"name": "mesh-only", "os": "linux", "online": True, "ips": ["100.64.0.9"], "target": "100.64.0.9"}]}))
    return a


def test_arch_dashboard_classifies_nodes_jobs_budget_and_approvals(dash_app):
    payload = dash_app.fleet_dashboard()
    dash = payload["dashboard"]
    assert payload["running"] is True
    assert [d["node_type"] for d in dash["linux_workers"]] == ["linux_worker"]
    assert [d["node_type"] for d in dash["android_devices"]] == ["android_device"]
    assert dash["linux_workers"][0]["vos_resources"]["ai_budget_bytes"] == 3 << 30
    assert dash["linux_workers"][0]["vos_resources"]["verified_capacity"] is False
    assert dash["mesh_peers"][0]["ready"] is False
    assert dash["mesh_peers"][0]["node_type"] == "mesh_peer"
    assert dash["pending_approval_count"] == 1
    assert any(j["id"] == "plan-a.inv" and j["cancellable"] for j in dash["jobs_active"])
    blob = json.dumps(payload)
    assert "must-not-leak" not in blob
    assert "token" not in payload


def test_arch_dashboard_fleet_off_does_not_query_jobs(dash_app):
    dash_app.state["running"] = False
    payload = dash_app.fleet_dashboard()
    assert payload["running"] is False
    assert payload["dashboard"]["fleet_off"] is True
    assert "Fleet off" in payload["dashboard"]["message"]
    assert dash_app.calls == [["status"]]
    assert payload["dashboard"]["linux_workers"] == []


def test_arch_cancel_disable_enable_map_to_existing_cli(dash_app):
    assert dash_app.fleet_action({"cmd": "cancel", "arg": "plan-a.inv"})[0] == 200
    assert dash_app.fleet_action({"cmd": "disable", "arg": "dev-linux01"})[0] == 200
    assert dash_app.fleet_action({"cmd": "enable", "arg": "dev-linux01"})[0] == 200
    assert ["cancel", "plan-a.inv"] in dash_app.calls
    assert ["disable", "dev-linux01"] in dash_app.calls
    assert ["enable", "dev-linux01"] in dash_app.calls


def test_arch_revoke_requires_explicit_confirmation(dash_app):
    code, body = dash_app.fleet_action({"cmd": "revoke", "arg": "dev-phone01"})
    assert code == 400 and "confirmation" in body["error"]
    assert dash_app.calls == []
    code, body = dash_app.fleet_action({"cmd": "revoke", "arg": "dev-phone01", "confirm": True})
    assert code == 200
    assert ["revoke", "dev-phone01"] in dash_app.calls


def test_arch_dashboard_missing_fleet_helper_is_fleet_off(dash_app, monkeypatch):
    def boom():
        raise ImportError("victorfleet.control_view missing")
    monkeypatch.setattr(dash_app, "fleet_view", boom)
    payload = dash_app.fleet_dashboard()
    assert payload["fleet_off"] is True
    assert payload["running"] is False
    assert "Fleet off" in payload["message"]
    assert "stopped" in payload["message"]
    assert payload["dashboard"]["linux_workers"] == []


def test_arch_dashboard_includes_health_badges_and_stale_overheating(dash_app):
    payload = dash_app.fleet_dashboard()
    phone = payload["dashboard"]["android_devices"][0]["health"]
    linux = payload["dashboard"]["linux_workers"][0]["health"]
    assert linux["present"] is False
    assert phone["present"] is True
    assert phone["battery_pct"] == 18
    assert phone["charging"] is False
    assert phone["thermal_status"] == "overheating"
    assert phone["overheating"] is True
    assert phone["stale"] is True
    assert phone["expired"] is True
    assert phone["pinned"] is True
    assert phone["opted_in"] is True
    assert ["health", "--json"] in dash_app.calls


def test_arch_health_and_recommend_endpoints_are_read_only(dash_app):
    code, snap = dash_app.fleet_health()
    assert code == 200
    assert snap["dispatch"] is False
    assert snap["devices"][1]["health"]["overheating"] is True
    code, rec = dash_app.fleet_recommend({"workload": "local_inference"})
    assert code == 200
    assert rec["dispatch"] is False
    assert rec["deferred"] is True
    assert "Standalone PC" in (rec["standalone_pc"] or rec["explanation"])
    assert rec["exclusions"][0]["reasons"][0] == "thermal status overheating"
    code, bad = dash_app.fleet_recommend({"workload": "dispatch-now"})
    assert code == 400
    assert bad["dispatch"] is False


def test_arch_pin_unpin_are_explicit_and_never_dispatch(dash_app):
    code, bad = dash_app.fleet_pin({"device": "../x"})
    assert code == 400
    code, pinned = dash_app.fleet_pin({"device": "dev-phone01"})
    assert code == 200
    assert pinned["pin"] == "dev-phone01"
    assert pinned["dispatch"] is False
    code, cleared = dash_app.fleet_unpin({})
    assert code == 200
    assert cleared["pin"] is None
    assert cleared["dispatch"] is False
    assert ["pin", "dev-phone01"] in dash_app.calls
    assert ["unpin"] in dash_app.calls


def test_arch_web_ui_shows_health_placement_and_pin_controls():
    html = (__import__("pathlib").Path(__file__).resolve().parents[1]
            / "airootfs/usr/local/lib/victorlinux/web/index.html").read_text()
    for needle in ("Placement recommendation", "local_inference", "automation", "rest", "maintenance",
                   "OVERHEATING", "stale / expired", "data-pin", "Unpin", "healthBadges",
                   "never dispatches a job", "#0b0f1a", "#00e5ff", "#ff2bd6"):
        assert needle in html, needle
    assert "background:white" not in html.lower()
    assert "background:#ffffff;" not in html.lower()


def test_arch_local_worker_status_unapproved_and_systemd_absent(dash_app):
    payload = dash_app.fleet_dashboard()
    local = payload["local_worker"]
    assert local["enrolled"] is True
    assert local["host_approval"] == "unapproved"
    assert local["host_approval_file"] == "missing"
    assert local["service"] == "unavailable"
    assert local["auto_start"] is False
    assert local["auto_approve"] is False
    blob = json.dumps(payload)
    assert "must-not-leak-worker" not in blob
    assert "worker-token" not in blob
    assert ["health", "--json"] in dash_app.worker_calls
    code_status = dash_app.local_worker_status()
    assert code_status["service"] == "unavailable"
    assert "systemd user manager is unavailable" in (code_status.get("service_message") or "")


def test_arch_local_worker_mismatch_and_approved_policy_digest(dash_app):
    dash_app.worker_health["host_approval"] = "mismatch"
    dash_app.worker_health["policy"] = {
        "workspace": None, "model_port": None, "model": None, "model_key_file": None,
        "accept_inputs": False, "accept_outputs": False, "ai_budget_cap_mib": None,
    }
    mismatched = dash_app.local_worker_status()
    assert mismatched["host_approval"] == "mismatch"
    assert mismatched["host_approval_file"] == "present"
    assert mismatched["policy_digest"]
    dash_app.worker_health["host_approval"] = "approved"
    approved = dash_app.local_worker_status()
    assert approved["host_approval"] == "approved"
    assert approved["policy_digest"] == mismatched["policy_digest"]
    assert approved["standalone"] is False


def test_arch_local_worker_not_enrolled_is_standalone(dash_app):
    dash_app.worker_health = {
        "enrolled": False, "device_id": None, "revoked": False,
        "coordinator_pin_present": False, "host_approval": "unenrolled", "policy": None,
    }
    local = dash_app.local_worker_status()
    assert local["standalone"] is True
    assert local["enrolled"] is False
    assert "standalone" in local["message"].lower()
    assert "error dump" not in local["message"].lower()


def test_arch_approve_revoke_stop_require_confirmation(dash_app):
    code, body = dash_app.local_worker_approve({})
    assert code == 400 and "confirmation" in body["error"]
    code, body = dash_app.local_worker_revoke({"confirm": False})
    assert code == 400 and "confirmation" in body["error"]
    code, body = dash_app.local_worker_stop({})
    assert code == 400 and "confirmation" in body["error"]
    assert dash_app.worker_calls == []
    assert dash_app.systemctl_calls == []


def test_arch_approve_and_revoke_are_explicit_and_never_start(dash_app):
    code, approved = dash_app.local_worker_approve({"confirm": True})
    assert code == 200 and approved["ok"] is True
    assert approved["auto_start"] is False
    assert ["approve-host"] in dash_app.worker_calls
    assert approved["status"]["host_approval"] == "approved"
    code, revoked = dash_app.local_worker_revoke({"confirm": True})
    assert code == 200 and revoked["ok"] is True
    assert ["revoke-host"] in dash_app.worker_calls
    assert ["start"] not in [c[1] if len(c) > 1 else c[0] for c in dash_app.systemctl_calls]
    assert not any("enable" in c or "start" in c for c in dash_app.systemctl_calls)


def test_arch_stop_reports_systemd_unavailable_without_starting(dash_app):
    code, body = dash_app.local_worker_stop({"confirm": True})
    assert code == 400
    assert "systemd user manager is unavailable" in body["error"]
    assert ["--user", "stop", "victor-linux-worker.service"] in dash_app.systemctl_calls
    assert not any(item in ("enable", "start", "restart") for call in dash_app.systemctl_calls for item in call)


def test_arch_web_ui_has_local_worker_host_controls():
    html = (__import__("pathlib").Path(__file__).resolve().parents[1]
            / "airootfs/usr/local/lib/victorlinux/web/index.html").read_text()
    for needle in ("Local Linux worker", "Approve this host", "Revoke this host",
                   "Stop local worker service", "/api/fleet/local-worker",
                   "does not start or enable the worker service", "confirm(",
                   "#0b0f1a", "#00e5ff", "#ff2bd6"):
        assert needle in html, needle
    assert "background:white" not in html.lower()
