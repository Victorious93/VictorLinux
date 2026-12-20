"""GET /node (victorlinux_node_v1) on the Arch inference gateway."""
import hashlib
import json
from http.server import BaseHTTPRequestHandler

import pytest

import apikeys
import gateway
import nodestatus
from test_control_api import control, request, serving  # noqa: F401


SECRET_PATH = "/secret/place/model.gguf"
KEY = "victor-test-key-1234567890"
OTHER = "other-model.gguf"


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    healthy = True

    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/health" and Upstream.healthy:
            body = b'{"status":"ok"}'
            self.send_response(200)
        else:
            body = b'{"error":"down"}'
            self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def _secrets(tmp_path, key=KEY, extra_meta=None):
    digest = hashlib.sha256(key.encode()).hexdigest()
    sec = {"api_keys": [digest], "api_key_meta": {digest: {"name": "Laptop"}}}
    if extra_meta:
        sec["api_key_meta"][digest].update(extra_meta)
    gateway.tc.save_secrets(sec)
    return digest


@pytest.fixture
def node_env(tmp_path, monkeypatch):
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    models = tmp_path / "data" / "models"
    models.mkdir(parents=True)
    (models / "model.gguf").write_bytes(b"GGUF")
    (models / OTHER).write_bytes(b"GGUF")
    run = tmp_path / "run"
    run.mkdir()
    monkeypatch.setattr(gateway.tc, "RUN_DIR", str(run))
    monkeypatch.setattr(nodestatus, "health_ok", lambda port, timeout=2: bool(getattr(Upstream, "healthy", True)) and port != 1)
    (run / "host.json").write_text(json.dumps({"backend": "cpu", "device": {"kind": "system"}}))
    (run / "runtime.json").write_text(json.dumps({
        "running": True, "model": SECRET_PATH, "backend": "cpu", "ctx": 4096, "ngl": 0,
    }))
    digest = _secrets(tmp_path)
    Upstream.healthy = True
    with serving(Upstream) as upstream:
        monkeypatch.setattr(gateway.Handler, "cfg", {
            "require_auth": True, "keys": [digest], "upstream_port": upstream,
            "upstream_key": "UPSTREAM-SECRET", "max_body": 1024, "tls": False,
            "model_path": SECRET_PATH,
        })
        with serving(gateway.Handler) as port:
            yield port, {"Authorization": "Bearer " + KEY}, tmp_path


def _assert_schema(body):
    assert body["contract"] == "victorlinux_node_v1"
    assert body["protocol"] == {"major": 1, "minor": 0}
    assert body["node"]["role"] == "victorlinux-pc"
    assert isinstance(body["node"]["name"], str) and body["node"]["name"]
    llm = body["services"]["llm"]
    assert set(llm) == {"reachable", "ready", "default_model", "default_model_present", "approved_models", "approved_count"}
    assert isinstance(llm["reachable"], bool) and isinstance(llm["ready"], bool)
    assert llm["default_model"] is None or isinstance(llm["default_model"], str)
    assert isinstance(llm["default_model_present"], bool)
    assert isinstance(llm["approved_models"], list) and all(isinstance(x, str) for x in llm["approved_models"])
    assert llm["approved_count"] == len(llm["approved_models"])
    tts = body["services"]["tts"]
    assert set(tts) == {"installed", "loaded", "device", "ready", "consented_voices"}
    assert isinstance(tts["installed"], bool) and isinstance(tts["loaded"], bool) and isinstance(tts["ready"], bool)
    assert tts["device"] is None or isinstance(tts["device"], str)
    assert isinstance(tts["consented_voices"], int)
    emb = body["services"]["embeddings"]
    assert set(emb) == {"enabled", "model", "model_installed", "ready"}
    assert isinstance(emb["enabled"], bool) and isinstance(emb["model_installed"], bool) and isinstance(emb["ready"], bool)
    assert emb["model"] is None or isinstance(emb["model"], str)
    gpu = body["gpu"]
    assert set(gpu) == {"checked", "available", "backend"}
    assert isinstance(gpu["checked"], bool) and isinstance(gpu["available"], bool)
    assert gpu["backend"] is None or isinstance(gpu["backend"], str)


def _assert_private(raw, key=KEY):
    text = raw.decode() if isinstance(raw, (bytes, bytearray)) else raw
    for leak in (SECRET_PATH, "/secret/place", "UPSTREAM-SECRET", key, "voice-id", "chat text"):
        assert leak not in text
    assert "\\" not in text
    body = json.loads(text)
    dumped = json.dumps(body)
    assert "/" not in dumped.replace("victorlinux_node_v1", "")


def test_node_requires_bearer_token(node_env):
    port, ok, _ = node_env
    assert request(port, "GET", "/node")[0] == 401
    assert request(port, "GET", "/node", headers={"Authorization": "Bearer wrong"})[0] == 401
    status, raw = request(port, "GET", "/node", headers=ok)
    assert status == 200
    _assert_schema(json.loads(raw))


def test_node_rejects_revoked_token(node_env):
    port, ok, tmp_path = node_env
    digest = hashlib.sha256(KEY.encode()).hexdigest()
    sec = gateway.tc.load_secrets()
    apikeys.revoke(sec, apikeys.key_id(digest))
    gateway.tc.save_secrets(sec)
    gateway.State.sec_cache["mtime"] = None
    assert request(port, "GET", "/node", headers=ok)[0] == 401


def test_node_rejects_other_methods(node_env):
    port, ok, _ = node_env
    for method in ("POST", "PUT", "DELETE"):
        assert request(port, method, "/node", {}, ok)[0] == 405


def test_node_schema_and_privacy(node_env):
    port, ok, _ = node_env
    status, raw = request(port, "GET", "/node", headers=ok)
    assert status == 200
    body = json.loads(raw)
    _assert_schema(body)
    assert body["services"]["llm"]["default_model"] == "model.gguf"
    assert body["services"]["llm"]["reachable"] is True
    assert body["services"]["llm"]["ready"] is True
    assert "model.gguf" in body["services"]["llm"]["approved_models"]
    _assert_private(raw)


def test_node_scoped_linked_device_respects_allowlist(node_env):
    port, ok, tmp_path = node_env
    digest = hashlib.sha256(KEY.encode()).hexdigest()
    sec = gateway.tc.load_secrets()
    sec["api_key_meta"][digest]["link"] = {"models": ["model.gguf"], "scope": "private", "paused": False}
    gateway.tc.save_secrets(sec)
    gateway.State.sec_cache["mtime"] = None
    status, raw = request(port, "GET", "/node", headers=ok)
    assert status == 200
    llm = json.loads(raw)["services"]["llm"]
    assert llm["approved_models"] == ["model.gguf"]
    assert llm["approved_count"] == 1
    assert OTHER not in llm["approved_models"]
    _assert_private(raw)


def test_node_when_llama_server_is_down(node_env, monkeypatch):
    port, ok, _ = node_env
    Upstream.healthy = False
    monkeypatch.setattr(nodestatus, "health_ok", lambda port, timeout=2: False)
    status, raw = request(port, "GET", "/node", headers=ok)
    assert status == 200
    llm = json.loads(raw)["services"]["llm"]
    assert llm["reachable"] is False and llm["ready"] is False
    _assert_schema(json.loads(raw))
    _assert_private(raw)


def test_node_name_prefers_vsms_env(monkeypatch):
    monkeypatch.setenv("VSMS_NODE_NAME", "lab-pc_1")
    assert nodestatus.node_name() == "lab-pc_1"
    monkeypatch.setenv("VSMS_NODE_NAME", "bad name!")
    assert nodestatus.node_name() == "badname"


def test_control_center_does_not_serve_node(control):
    port, headers = control
    assert request(port, "GET", "/node")[0] in (401, 403, 404)
    status, raw = request(port, "GET", "/node", headers=headers)
    assert status != 200 or b"victorlinux_node_v1" not in raw


def test_basename_strips_directories():
    assert nodestatus.basename_only("/secret/place/model.gguf") == "model.gguf"
    assert nodestatus.basename_only("..") is None
    assert nodestatus.filter_models(["/a/model.gguf", "other-model.gguf"], ["model.gguf"]) == ["model.gguf"]
