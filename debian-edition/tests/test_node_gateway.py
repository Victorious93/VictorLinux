"""GET /node (victorlinux_node_v1) on the Debian inference gateway."""
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

LIB = os.path.join(os.path.dirname(__file__), "..", "config", "includes.chroot_after_packages",
                   "usr", "local", "lib", "victorlinux")
ARCH = os.path.join(os.path.dirname(__file__), "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)
sys.path.insert(0, ARCH)

from victorlib import gateway  # noqa: E402
import nodestatus  # noqa: E402

KEY = "debian-test-key-1234567890"
SECRET_PATH = "/secret/place/model.gguf"


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    healthy = True

    def log_message(self, *a):
        pass

    def do_GET(self):
        body = b'{"status":"ok"}' if self.path == "/health" and Upstream.healthy else b"{}"
        self.send_response(200 if self.path == "/health" and Upstream.healthy else 503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(HTTPServer):
    allow_reuse_address = True


def serving(handler):
    server = Server(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def request(port, method, path, body=None, headers=None):
    import http.client
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


@pytest.fixture
def debian_node(tmp_path, monkeypatch):
    run = tmp_path / "run"
    data = run / "data"
    (data / "models").mkdir(parents=True)
    (data / "models" / "model.gguf").write_bytes(b"GGUF")
    (data / "secrets").mkdir()
    (data / "secrets" / "api.key").write_text(KEY)
    (data / "config").mkdir()
    root = run / "root"
    os.symlink(data, root)
    monkeypatch.setenv("VICTOR_RUN", str(run))
    from victorlib import common
    monkeypatch.setattr(common, "RUN", str(run))
    monkeypatch.setattr(common, "ROOT_LINK", str(root))
    monkeypatch.setattr(common, "DATA_MP", str(data))
    from victorlib import nodeinfo
    monkeypatch.setattr(nodeinfo, "RUN", str(run))
    (run / "llama.runtime.json").write_text(json.dumps({
        "running": True, "model": "model.gguf", "backend": {"backend": "cpu", "accelerated": False},
    }))
    Upstream.healthy = True
    up, up_thread = serving(Upstream)
    monkeypatch.setattr(nodestatus, "health_ok", lambda port, timeout=2: Upstream.healthy and port != 1)
    gateway.Handler.cfg = {
        "require_auth": True, "api_key": KEY, "upstream_port": up.server_port,
        "upstream_key": "UPSTREAM-SECRET", "max_body": 1024, "tls": False,
    }
    gw, gw_thread = serving(gateway.Handler)
    try:
        yield gw.server_port, {"Authorization": "Bearer " + KEY}
    finally:
        gw.shutdown(); gw.server_close(); gw_thread.join()
        up.shutdown(); up.server_close(); up_thread.join()


def _assert_schema(body):
    assert body["contract"] == "victorlinux_node_v1"
    assert body["protocol"] == {"major": 1, "minor": 0}
    assert set(body["services"]) == {"llm", "tts", "embeddings"}
    assert body["services"]["llm"]["approved_count"] == len(body["services"]["llm"]["approved_models"])
    assert body["services"]["tts"]["consented_voices"] == 0
    assert body["services"]["embeddings"]["enabled"] is False


def test_debian_node_auth_methods_schema_privacy(debian_node):
    port, ok = debian_node
    assert request(port, "GET", "/node")[0] == 401
    assert request(port, "GET", "/node", headers={"Authorization": "Bearer wrong"})[0] == 401
    for method in ("POST", "PUT", "DELETE"):
        assert request(port, method, "/node", {}, ok)[0] == 405
    status, raw = request(port, "GET", "/node", headers=ok)
    assert status == 200
    body = json.loads(raw)
    _assert_schema(body)
    text = raw.decode()
    for leak in (SECRET_PATH, "/secret/place", "UPSTREAM-SECRET", KEY, str(os.sep) + "secret"):
        assert leak not in text
    assert body["services"]["llm"]["default_model"] == "model.gguf"
    assert "/" not in json.dumps(body).replace("victorlinux_node_v1", "")


def test_debian_node_when_llama_is_down(debian_node, monkeypatch):
    port, ok = debian_node
    Upstream.healthy = False
    monkeypatch.setattr(nodestatus, "health_ok", lambda port, timeout=2: False)
    status, raw = request(port, "GET", "/node", headers=ok)
    assert status == 200
    llm = json.loads(raw)["services"]["llm"]
    assert llm["reachable"] is False and llm["ready"] is False
