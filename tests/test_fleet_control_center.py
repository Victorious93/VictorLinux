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
        return {"error": "unexpected " + args[0]}

    a.calls = []
    a.state = state
    monkeypatch.setattr(a, "fleet", fleet)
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
