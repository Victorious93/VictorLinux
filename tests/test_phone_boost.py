"""Phone Boost (compute offload v1) in the Arch Control Center: unit checks plus HTTP checks against the real
Control Center on 127.0.0.1, a real fleet coordinator, simulated paired phones and a simulated phone model server.

Simulated only: no real phone, no Victorious Mesh, no hardware. Nothing here measures a speed benefit.
"""
import hashlib
import http.client
import json
import os
import socket
import ssl
import stat
import subprocess
import sys
import threading
from pathlib import Path

import pytest

import cc_ext
import control_center as cc
from cc_ext import phone_boost as pb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fleet"))
sys.path.insert(0, str(ROOT / "fleet" / "tests"))
sys.path.insert(0, str(ROOT / "tests"))

from simworker import SimWorker  # noqa: E402
from victorfleet.server import FleetService  # noqa: E402
import phone_boost_simphone as sim  # noqa: E402

SECRET = "phone-secret-key-778"


def request(port, method, path, body=None, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
    try:
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    finally:
        conn.close()


class PhoneServer:
    def __init__(self, tls=True, key=None, model=None):
        self.dir = Path(subprocess.check_output(["mktemp", "-d"]).decode().strip())
        self.srv = sim.ThreadingHTTPServer(("127.0.0.1", 0), sim.H)
        self.pin = None
        sim.STATE.update({"down": False, "key": key, "model": model or "sim-phone-small-q4", "requests": 0})
        if tls:
            subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                            "-keyout", str(self.dir / "k.pem"), "-out", str(self.dir / "c.pem"), "-days", "2",
                            "-subj", "/CN=sim-phone"], check=True, capture_output=True)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(self.dir / "c.pem"), str(self.dir / "k.pem"))
            self.srv.socket = ctx.wrap_socket(self.srv.socket, server_side=True)
            self.pin = hashlib.sha256(ssl.PEM_cert_to_DER_cert((self.dir / "c.pem").read_text())).hexdigest()
        self.port = self.srv.server_port
        self.scheme = "https" if tls else "http"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    @property
    def url(self):
        return "%s://127.0.0.1:%d" % (self.scheme, self.port)

    def stop(self):
        self.srv.shutdown()
        self.srv.server_close()


class Env:
    def __init__(self, tmp, monkeypatch, coordinator=True):
        self.tmp = tmp
        self.fleet_dir = tmp / "fleet"
        monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp / "cache" / "cc.token"))
        monkeypatch.setenv("VICTOR_DATA", str(tmp / "data"))
        monkeypatch.setenv("VICTOR_RUN_DIR", str(tmp / "run"))
        monkeypatch.setenv("VICTOR_FLEET_DIR", str(self.fleet_dir))
        monkeypatch.setenv("VICTOR_FLEET_LIB", str(ROOT / "fleet"))
        (tmp / "data").mkdir(parents=True, exist_ok=True)
        self.svc = None
        if coordinator:
            self.start_coordinator()
        cc_ext.load()
        monkeypatch.setattr(cc, "APP", cc.App(), raising=False)
        self.server = cc.Server(("127.0.0.1", 0), cc.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.port = self.server.server_port
        self.h = {"X-Victor-Token": cc.APP.token, "Content-Type": "application/json"}

    def start_coordinator(self):
        self.fleet_dir.mkdir(parents=True, exist_ok=True)
        self.svc = FleetService(str(self.fleet_dir), {"port": 0, "plan_approval": False, "max_devices": 8}).start()

    def admin(self, method, path, body=None):
        from victorfleet.cli import UnixConn
        c = UnixConn(str(self.fleet_dir / "admin.sock"))
        try:
            c.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        finally:
            c.close()

    def pair(self, name):
        _, st = self.admin("GET", "/status")
        host, port = st["bind"].rsplit(":", 1)
        _, p = self.admin("POST", "/pair", {"ttl_s": 600})
        w = SimWorker(host, int(port), st["fingerprint_sha256"], name)
        status, _ = w.enroll(p["pairing_secret"])
        assert status == 200
        return w

    def get(self, path="/api/phone-boost"):
        return request(self.port, "GET", path, headers=self.h)

    def post(self, path, body):
        return request(self.port, "POST", path, body, self.h)

    def close(self):
        self.server.shutdown()
        self.server.server_close()
        if self.svc:
            self.svc.stop()


@pytest.fixture
def env(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch)
    yield e
    e.close()


# ------------------------------------------------------------------- unit --
@pytest.mark.parametrize("url,pin,msg", [
    ("https://8.8.8.8:8080", "a" * 64, "public"),
    ("https://example.com:8080", "a" * 64, "numeric IP"),
    ("http://192.168.1.20:8080", "", "LAN"),
    ("https://192.168.1.20:8080", "", "pin"),
    ("https://100.64.0.9:8080", "xyz", "pin"),
    ("ftp://100.64.0.9:8080", "", "https://"),
    ("https://user:pw@100.64.0.9:8080", "a" * 64, "password"),
    ("https://100.64.0.9:8080/v1", "a" * 64, "base address"),
    ("http://100.64.0.9:8080", "a" * 64, "only applies"),
    ("https://[2001:4860:4860::8888]:8080", "a" * 64, "public"),
])
def test_endpoint_rules(url, pin, msg):
    with pytest.raises(pb.BoostError) as e:
        pb.parse_endpoint(url, pin)
    assert msg.lower() in str(e.value).lower()


def test_endpoint_accepts_mesh_lan_loopback():
    assert pb.parse_endpoint("http://100.100.1.2:8080", "")["kind"] == "mesh"
    assert pb.parse_endpoint("https://[fd7a:115c:a1e0::5]:8080", "A" * 64)["pin"] == "a" * 64
    assert pb.parse_endpoint("https://192.168.1.20", "b" * 64)["port"] == 443
    assert pb.parse_endpoint("http://127.0.0.1:9000", "")["kind"] == "loopback"


def test_corrupt_or_linked_config_reads_as_off(tmp_path, monkeypatch):
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path))
    p = Path(pb.cfg_path())
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    assert pb.load()["enabled"] is False
    p.unlink()
    other = tmp_path / "elsewhere.json"
    other.write_text(json.dumps({"schema": 1, "enabled": True, "devices": {}}))
    p.symlink_to(other)
    assert pb.load()["enabled"] is False
    with pytest.raises(pb.BoostError):
        pb.save({"schema": 1, "enabled": True, "selected": None, "devices": {}})


# ------------------------------------------------------------------- HTTP --
def test_requires_session_token(env):
    assert request(env.port, "GET", "/api/phone-boost")[0] == 401
    assert request(env.port, "POST", "/api/phone-boost/enable", {"enabled": True})[0] == 401
    assert env.server.server_address[0] == "127.0.0.1"


def test_off_by_default_and_pairing_lists_only(env):
    st, j = env.get()
    assert st == 200 and j["enabled"] is False and j["selected"] is None and j["active"] is False
    assert j["devices"] == []
    a = env.pair("Sim phone A")
    st, j = env.get()
    row = [d for d in j["devices"] if d["id"] == a.device_id][0]
    assert row["paired"] and row["opt_in"] is False and row["configured"] is False
    assert j["enabled"] is False  # pairing or plugging in never turns it on
    assert not Path(pb.cfg_path()).exists()


def test_opt_in_select_and_ask_over_pinned_https(env):
    phone = PhoneServer(tls=True, key=SECRET)
    try:
        a = env.pair("Sim phone A")
        b = env.pair("Sim phone B")
        assert env.post("/api/phone-boost/ask", {"prompt": "hi"})[0] == 409
        assert env.post("/api/phone-boost/enable", {"enabled": True})[0] == 200
        assert env.post("/api/phone-boost/select", {"id": a.device_id})[0] == 400  # not opted in
        st, j = env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": phone.url, "pin_sha256": phone.pin,
                                                     "model": phone_model(), "api_key": SECRET, "opt_in": True})
        assert st == 200, j
        st, j = env.post("/api/phone-boost/device", {"id": b.device_id, "endpoint": phone.url, "pin_sha256": phone.pin,
                                                     "model": phone_model()})
        assert st == 200, j
        st, j = env.get()
        rows = {d["id"]: d for d in j["devices"]}
        assert rows[a.device_id]["opt_in"] is True and rows[b.device_id]["opt_in"] is False
        assert rows[a.device_id]["has_api_key"] is True
        assert SECRET not in json.dumps(j)
        cfg = Path(pb.cfg_path())
        assert stat.S_IMODE(cfg.stat().st_mode) == 0o600
        assert env.post("/api/phone-boost/select", {"id": b.device_id})[0] == 400  # B not opted in
        assert env.post("/api/phone-boost/select", {"id": a.device_id})[0] == 200
        st, j = env.get("/api/phone-boost?check=1")
        assert j["active"] is True
        assert {d["id"]: d for d in j["devices"]}[a.device_id]["probe"]["reachable"] is True
        st, j = env.post("/api/phone-boost/check", {"id": a.device_id})
        assert st == 200 and j["reachable"] is True and j["model_listed"] is True
        st, j = env.post("/api/phone-boost/ask", {"prompt": "hello phone"})
        assert st == 200, j
        assert j["text"] == "sim-phone answer to: hello phone" and j["phone"] == a.device_id
        # opting out clears the selection
        assert env.post("/api/phone-boost/device", {"id": a.device_id, "opt_in": False})[0] == 200
        assert env.get()[1]["selected"] is None
        assert env.post("/api/phone-boost/ask", {"prompt": "x"})[0] == 409
    finally:
        phone.stop()


def phone_model():
    return sim.STATE["model"]


def test_wrong_pin_and_wrong_key_are_reported(env):
    phone = PhoneServer(tls=True, key=SECRET)
    try:
        a = env.pair("Sim phone A")
        env.post("/api/phone-boost/enable", {"enabled": True})
        bad = "0" * 64 if phone.pin != "0" * 64 else "1" * 64
        assert env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": phone.url, "pin_sha256": bad,
                                                    "model": phone_model(), "api_key": SECRET, "opt_in": True})[0] == 200
        env.post("/api/phone-boost/select", {"id": a.device_id})
        st, j = env.post("/api/phone-boost/check", {"id": a.device_id})
        assert j["reachable"] is False and "pinned key" in j["detail"]
        st, j = env.post("/api/phone-boost/ask", {"prompt": "x"})
        assert st == 503 and "pinned key" in j["error"]
        assert sim.STATE["requests"] == 0  # nothing sent before the pin matched
        env.post("/api/phone-boost/device", {"id": a.device_id, "pin_sha256": phone.pin, "api_key": "wrong"})
        st, j = env.post("/api/phone-boost/check", {"id": a.device_id})
        assert j["reachable"] is False and "API key" in j["detail"]
    finally:
        phone.stop()


def test_unreachable_phone_is_clear_and_no_fallback(env):
    phone = PhoneServer(tls=False)
    a = env.pair("Sim phone A")
    env.post("/api/phone-boost/enable", {"enabled": True})
    assert env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": phone.url, "model": phone_model(),
                                                "opt_in": True})[0] == 200
    env.post("/api/phone-boost/select", {"id": a.device_id})
    st, j = env.post("/api/phone-boost/ask", {"prompt": "before"})
    assert st == 200 and j["text"].endswith("before")
    phone.stop()
    st, j = env.get("/api/phone-boost?check=1")
    pr = {d["id"]: d for d in j["devices"]}[a.device_id]["probe"]
    assert pr["reachable"] is False and "unreachable" in pr["detail"]
    st, j = env.post("/api/phone-boost/ask", {"prompt": "after"})
    assert st == 503 and j["code"] == "phone_unreachable"
    assert "Nothing was sent anywhere else" in j["error"]
    assert "text" not in j


def test_public_and_lan_http_endpoints_refused_over_http_api(env):
    a = env.pair("Sim phone A")
    for url, pin in (("https://1.1.1.1:443", "a" * 64), ("http://10.0.0.5:8080", ""), ("http://phone.local:8080", "")):
        st, j = env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": url, "pin_sha256": pin, "model": "m"})
        assert st == 400, (url, j)


def test_unpaired_phone_cannot_be_configured_and_revoked_phone_stops(env):
    phone = PhoneServer(tls=False)
    try:
        assert env.post("/api/phone-boost/device", {"id": "dev-nope", "endpoint": phone.url, "model": "m"})[0] == 400
        a = env.pair("Sim phone A")
        env.post("/api/phone-boost/enable", {"enabled": True})
        env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": phone.url, "model": phone_model(), "opt_in": True})
        env.post("/api/phone-boost/select", {"id": a.device_id})
        assert env.post("/api/phone-boost/ask", {"prompt": "ok"})[0] == 200
        st, _ = env.admin("POST", "/devices/%s/revoke" % a.device_id, {})
        assert st == 200
        st, j = env.post("/api/phone-boost/ask", {"prompt": "ok"})
        assert st == 409 and j["code"] == "not_paired"
        assert env.get()[1]["active"] is False
    finally:
        phone.stop()


def test_remove_and_turn_off(env):
    phone = PhoneServer(tls=False)
    try:
        a = env.pair("Sim phone A")
        env.post("/api/phone-boost/enable", {"enabled": True})
        env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": phone.url, "model": phone_model(),
                                             "api_key": SECRET, "opt_in": True})
        env.post("/api/phone-boost/select", {"id": a.device_id})
        assert env.post("/api/phone-boost/enable", {"enabled": False})[0] == 200
        j = env.get()[1]
        assert j["enabled"] is False and j["selected"] is None
        assert env.post("/api/phone-boost/select", {"id": a.device_id})[0] == 400
        assert env.post("/api/phone-boost/remove", {"id": a.device_id})[0] == 200
        assert SECRET not in Path(pb.cfg_path()).read_text()
    finally:
        phone.stop()


def test_coordinator_off_is_reported(tmp_path, monkeypatch):
    e = Env(tmp_path, monkeypatch, coordinator=False)
    try:
        st, j = e.get()
        assert st == 200 and j["coordinator_running"] is False and "not running" in j["message"]
        assert e.post("/api/phone-boost/device", {"id": "dev-x", "endpoint": "http://127.0.0.1:1", "model": "m"})[0] == 503
    finally:
        e.close()


def test_redirect_is_not_followed(env):
    class R(sim.BaseHTTPRequestHandler):
        hits = []

        def log_message(self, *a):
            pass

        def do_GET(self):
            R.hits.append(self.path)
            self.send_response(302)
            self.send_header("Location", "https://8.8.8.8/")
            self.send_header("Content-Length", "0")
            self.end_headers()
    srv = sim.ThreadingHTTPServer(("127.0.0.1", 0), R)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        a = env.pair("Sim phone A")
        env.post("/api/phone-boost/device", {"id": a.device_id, "endpoint": "http://127.0.0.1:%d" % srv.server_port,
                                             "model": "m", "opt_in": True})
        st, j = env.post("/api/phone-boost/check", {"id": a.device_id})
        assert j["reachable"] is False and "redirect" in j["detail"]
        assert R.hits == ["/v1/models"]
    finally:
        srv.shutdown()
        srv.server_close()
