"""Arch Control Center Continuity proxy: local /api/continuity routes against a real coordinator Unix admin socket.

Simulated phones enroll through the real pairing secret and submit Continuity requests over the pinned TLS worker
API. The Control Center is served on 127.0.0.1 only. No phone, PC boot or Victorious Mesh link is used.
"""
import http.client
import json
import sys
import threading
from pathlib import Path

import pytest

import cc_ext
import control_center as cc

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fleet"))
sys.path.insert(0, str(ROOT / "fleet" / "tests"))

from simworker import SimWorker  # noqa: E402
from victorfleet.server import FleetService  # noqa: E402

SMS_BODY = "SMS-BODY-one-time-code-991177"
FILE_BODY = "FILE-CONTENT-private-notes-xyz"


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
        r = conn.getresponse()
        return r.status, r.read()
    finally:
        conn.close()


class Env:
    def __init__(self, tmp, monkeypatch, start=True):
        self.fleet_dir = tmp / "fleet"
        monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp / "cache" / "cc.token"))
        monkeypatch.setenv("VICTOR_DATA", str(tmp / "data"))
        monkeypatch.setenv("VICTOR_FLEET_DIR", str(self.fleet_dir))
        monkeypatch.setenv("VICTOR_FLEET_LIB", str(ROOT / "fleet"))
        self.svc = None
        if start:
            self.start()
        cc_ext.load()
        monkeypatch.setattr(cc, "APP", cc.App(), raising=False)
        self.server = cc.Server(("127.0.0.1", 0), cc.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_port
        self.h = {"X-Victor-Token": cc.APP.token, "Content-Type": "application/json"}

    def start(self):
        self.fleet_dir.mkdir(parents=True, exist_ok=True)
        self.svc = FleetService(str(self.fleet_dir), {"port": 0, "plan_approval": False, "max_devices": 8}).start()

    def stop(self):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()
        if self.svc:
            self.svc.stop()

    def get(self, path="/api/continuity", headers=None):
        s, b = request(self.port, "GET", path, headers=self.h if headers is None else headers)
        return s, json.loads(b or b"{}")

    def post(self, path, body, headers=None):
        s, b = request(self.port, "POST", path, body, self.h if headers is None else headers)
        return s, json.loads(b or b"{}")

    def phone(self, name):
        w = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, name)
        status, body = w.enroll(self.svc.pairing_payload()["pairing_secret"])
        assert status == 200, body
        return w

    def ask(self, phone, direction, capability, **extra):
        status, out, _ = phone.req("POST", "/v1/continuity/request",
                                   {"direction": direction, "capability": capability, **extra})
        assert status == 200, out
        return out

    def req_state(self, phone, rid):
        status, out, _ = phone.req("GET", "/v1/continuity/requests/" + rid)
        assert status == 200, out
        return out


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    yield e
    e.stop()


@pytest.fixture
def env_offline(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, start=False)
    yield e
    e.stop()


def test_offline_status_is_clear_and_posts_fail_cleanly(env_offline):
    s, j = env_offline.get()
    assert s == 200 and j["coordinator_running"] is False and j["continuity_sharing"] is False
    assert "not running" in j["message"]
    assert j["grants"] == [] and j["decisions"] == [] and j["peers"] == []
    for path, body in (("/api/continuity/sharing", {"enabled": True}),
                       ("/api/continuity/grants", {"peer_id": "dev-x", "direction": "phone_to_pc",
                                                 "capability": "files", "ttl_s": 60}),
                       ("/api/continuity/grants/revoke", {"grant_id": "cg-x"}),
                       ("/api/continuity/peers/revoke", {"peer_id": "dev-x"})):
        s, j = env_offline.post(path, body)
        assert s == 503 and "not running" in j["error"], (path, s, j)


def test_routes_need_the_session_token_and_local_host(env):
    assert env.get(headers={})[0] == 401
    assert env.post("/api/continuity/sharing", {"enabled": True}, headers={})[0] == 401
    assert env.get(headers=dict(env.h, Host="evil.example"))[0] == 403
    assert env.server.server_address[0] == "127.0.0.1"


def test_online_defaults_sharing_off_and_pairing_grants_nothing(env):
    a = env.phone("phone-a")
    s, j = env.get()
    assert s == 200 and j["coordinator_running"] is True
    assert j["continuity_sharing"] is False
    assert j["grants"] == []
    assert [p["id"] for p in j["peers"]] == [a.device_id]
    assert j["directions"] == ["phone_to_pc", "pc_to_phone", "phone_to_phone"]
    assert "sms" in j["capabilities"]
    assert env.ask(a, "phone_to_pc", "files")["allowed"] is False


def test_sharing_toggle_validation(env):
    for bad in ({}, {"enabled": "yes"}, {"enabled": 1}):
        s, j = env.post("/api/continuity/sharing", bad)
        assert s == 400 and "error" in j
    s, j = env.post("/api/continuity/sharing", {"enabled": True})
    assert s == 200 and j["result"]["continuity_sharing"] is True
    assert env.get()[1]["continuity_sharing"] is True
    s, j = env.post("/api/continuity/sharing", {"enabled": False})
    assert s == 200 and env.get()[1]["continuity_sharing"] is False


def test_grant_validation_errors_are_surfaced(env):
    a = env.phone("phone-a")
    base = {"peer_id": a.device_id, "direction": "phone_to_pc", "capability": "files", "ttl_s": 600}
    s, j = env.post("/api/continuity/grants", {k: v for k, v in base.items() if k != "ttl_s"})
    assert s == 400 and "expiry" in j["error"]
    for priv in ("root", "shell", "sending", "capture", "ROOT"):
        s, j = env.post("/api/continuity/grants", dict(base, capability=priv))
        assert s == 403 and "never granted" in j["error"], (priv, s, j)
    s, j = env.post("/api/continuity/grants", dict(base, direction="sideways"))
    assert s == 400 and "Direction" in j["error"]
    s, j = env.post("/api/continuity/grants", dict(base, capability="camera"))
    assert s == 400 and "Capability" in j["error"]
    s, j = env.post("/api/continuity/grants", dict(base, ttl_s=-5))
    assert s == 400
    s, j = env.post("/api/continuity/grants", dict(base, peer_id="../etc"))
    assert s == 400
    s, j = env.post("/api/continuity/grants", dict(base, peer_id="dev-notpaired"))
    assert s == 404 and "paired peer" in j["error"]
    s, j = env.post("/api/continuity/grants", dict(base, expires_at_ms=1))
    assert s == 400 and "not both" in j["error"]
    assert env.get()[1]["grants"] == []


def test_directional_grant_allows_one_direction_and_denies_sms(env):
    a = env.phone("phone-a")
    env.post("/api/continuity/sharing", {"enabled": True})
    s, j = env.post("/api/continuity/grants", {"peer_id": a.device_id, "direction": "phone_to_pc",
                                             "capability": "files", "ttl_s": "3600"})
    assert s == 200, j
    gid = j["result"]["grant_id"]
    grants = env.get()[1]["grants"]
    assert len(grants) == 1 and grants[0]["id"] == gid and grants[0]["expired"] is False
    assert grants[0]["peer_name"] == "phone-a"
    assert env.ask(a, "phone_to_pc", "files", payload=FILE_BODY)["allowed"] is True
    assert env.ask(a, "pc_to_phone", "files")["allowed"] is False
    assert env.ask(a, "phone_to_pc", "sms", payload=SMS_BODY)["allowed"] is False
    decisions = env.get()[1]["decisions"]
    reasons = [d["reason"] for d in decisions]
    assert "grant matched" in reasons
    assert any(d["decision"] == "deny" and d["capability"] == "sms" for d in decisions)
    blob = json.dumps(env.get()[1])
    assert SMS_BODY not in blob and FILE_BODY not in blob
    assert a.token not in blob
    assert "pairing_secret" not in blob and "key_fingerprint" not in blob


def test_revoke_grant_cancels_its_outstanding_request(env):
    a = env.phone("phone-a")
    env.post("/api/continuity/sharing", {"enabled": True})
    gid = env.post("/api/continuity/grants", {"peer_id": a.device_id, "direction": "phone_to_pc",
                                            "capability": "files", "ttl_s": 3600})[1]["result"]["grant_id"]
    rid = env.ask(a, "phone_to_pc", "files")["request_id"]
    assert any(r["request_id"] == rid for r in env.get()[1]["requests"])
    s, j = env.post("/api/continuity/grants/revoke", {"grant_id": gid})
    assert s == 200 and j["result"]["cancelled_requests"] == 1
    assert env.req_state(a, rid)["state"] == "cancelled"
    assert env.get()[1]["grants"] == []
    s, j = env.post("/api/continuity/grants/revoke", {"grant_id": gid})
    assert s == 404
    assert env.post("/api/continuity/grants/revoke", {"grant_id": "../x"})[0] == 400


def test_revoke_peer_isolates_the_other_peer(env):
    a, b = env.phone("phone-a"), env.phone("phone-b")
    env.post("/api/continuity/sharing", {"enabled": True})
    for p in (a, b):
        s, _ = env.post("/api/continuity/grants", {"peer_id": p.device_id, "direction": "phone_to_pc",
                                                 "capability": "files", "ttl_s": 3600})
        assert s == 200
    ra = env.ask(a, "phone_to_pc", "files")["request_id"]
    rb = env.ask(b, "phone_to_pc", "files")["request_id"]
    s, j = env.post("/api/continuity/peers/revoke", {"peer_id": a.device_id})
    assert s == 200 and j["result"]["grants_removed"] == 1 and j["result"]["cancelled_requests"] == 1
    assert env.req_state(a, ra)["state"] == "cancelled"
    assert env.req_state(b, rb)["state"] in ("pending", "accepted")
    left = env.get()[1]["grants"]
    assert [g["peer_id"] for g in left] == [b.device_id]
    assert env.ask(a, "phone_to_pc", "files")["allowed"] is False
    assert env.ask(b, "phone_to_pc", "files")["allowed"] is True
    assert env.post("/api/continuity/peers/revoke", {})[0] == 400
    decisions = env.get()[1]["decisions"]
    assert any(d["decision"] == "revoke" and d["peer_id"] == a.device_id for d in decisions)


def test_coordinator_stopped_after_start_shows_offline(env):
    env.svc.stop()
    env.svc = None
    s, j = env.get()
    assert s == 200 and j["coordinator_running"] is False
