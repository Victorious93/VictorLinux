"""Unit and HTTP integration tests for the Control Center Setup Buddy extension."""
import http.server
import json
import os
import sys
import threading
import urllib.error
import urllib.request

import pytest

LIB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "airootfs", "usr", "local", "lib", "victorlinux"))
if LIB not in sys.path:
    sys.path.insert(0, LIB)

import cc_ext  # noqa: E402
from cc_ext import setup_buddy as sb  # noqa: E402


class _FakeLLM:
    def __init__(self, running=False):
        self._running = running

    def running(self):
        return self._running


class _FakeApp:
    def __init__(self, running=False, key="test-upstream-key"):
        self.llm = _FakeLLM(running=running)
        self._key = key

    def ensure_upstream_key(self):
        return self._key


@pytest.fixture
def isolated_state(tmp_path, monkeypatch):
    state_file = tmp_path / "setup_buddy_state.json"
    monkeypatch.setenv("VICTOR_SETUP_BUDDY_STATE", str(state_file))
    monkeypatch.delenv("VICTOR_SETUP_BUDDY_MODEL_URL", raising=False)
    return state_file


def test_steps_contract_schema_and_fields():
    doc = sb.load_steps_contract()
    assert doc["schema_version"] == 2
    assert doc["gpu_backends"]["primary_gpu_backend"] == "vulkan"
    assert doc["gpu_backends"]["experimental_gpu_backend"] == "rocm"
    assert len(doc["steps"]) == 5
    ids = [s["id"] for s in doc["steps"]]
    assert ids == [
        "pc_checks",
        "gpu_vulkan_rocm",
        "llama_cpp",
        "local_model",
        "self_test",
    ]
    for s in doc["steps"]:
        assert s["plain_english"]
        assert s["what_you_should_see"]
        assert s["command_preview"]
        assert isinstance(s["requires_confirmation"], bool)
    # The model import/download step MUST require confirmation
    by_id = {s["id"]: s for s in doc["steps"]}
    assert by_id["local_model"]["requires_confirmation"] is True
    assert "clone_repos" not in by_id
    assert by_id["gpu_vulkan_rocm"]["requires_confirmation"] is False  # read-only check


def test_toggle_default_off_and_persists(isolated_state):
    app = _FakeApp(running=False)
    code, st = sb.get_state(app, {})
    assert code == 200
    assert st["enabled"] is False
    assert st["brain"]["cloud_fallback"] is False
    assert st["brain"]["telemetry"] is False

    # Turning on persists to disk
    code, res = sb.toggle(app, {"enabled": True})
    assert code == 200 and res["enabled"] is True
    assert isolated_state.is_file()
    assert sb.load_state()["enabled"] is True

    # Turning off persists
    code, res = sb.toggle(app, {"enabled": False})
    assert code == 200 and res["enabled"] is False
    assert sb.load_state()["enabled"] is False

    # Invalid payload refused
    code, err = sb.toggle(app, {"enabled": "yes"})
    assert code == 400 and "error" in err


def test_rocm_warning_rule_when_vulkan_and_model_pass():
    raw = [
        {"id": "os", "ok": True, "message": "Operating system detected"},
        {"id": "gpu", "ok": True, "message": "Graphics hardware detected"},
        {"id": "amdgpu", "ok": True, "message": "AMD graphics driver is loaded"},
        {"id": "vulkan", "ok": True, "message": "Vulkan sees an AMD graphics device"},
        {"id": "rocm", "ok": False, "message": "ROCm did not report a GPU"},
        {"id": "model-answer", "ok": True, "message": "Model answered"},
    ]
    rep = sb.classify_checks(raw)
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["rocm"]["status"] == "WARNING"
    assert "warning" in by_id["rocm"]["message"].lower()
    assert rep["summary"]["warnings"] == 1
    assert rep["summary"]["failed"] == 0
    assert rep["summary"]["overall"] == "PASS"
    assert rep["summary"]["rocm_warning_applied"] is True


def test_rocm_stays_fail_when_vulkan_fails():
    raw = [
        {"id": "vulkan", "ok": False, "message": "vulkaninfo failed"},
        {"id": "rocm", "ok": False, "message": "ROCm did not report a GPU"},
        {"id": "model-answer", "ok": True, "message": "Model answered"},
    ]
    rep = sb.classify_checks(raw)
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["rocm"]["status"] == "FAIL"
    assert rep["summary"]["overall"] == "FAIL"
    assert rep["summary"]["rocm_warning_applied"] is False


def test_rocm_stays_fail_when_model_answer_fails():
    raw = [
        {"id": "vulkan", "ok": True, "message": "Vulkan sees AMD"},
        {"id": "rocm", "ok": False, "message": "ROCm did not report a GPU"},
        {"id": "model-answer", "ok": False, "message": "Model did not answer"},
    ]
    rep = sb.classify_checks(raw)
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["rocm"]["status"] == "FAIL"
    assert rep["summary"]["overall"] == "FAIL"
    assert rep["summary"]["rocm_warning_applied"] is False


def test_rocm_passes_when_gpu_detected():
    raw = [
        {"id": "vulkan", "ok": True, "message": "Vulkan sees AMD"},
        {"id": "rocm", "ok": True, "message": "ROCm sees a GPU"},
        {"id": "model-answer", "ok": True, "message": "Model answered"},
    ]
    rep = sb.classify_checks(raw)
    by_id = {c["id"]: c for c in rep["checks"]}
    assert by_id["rocm"]["status"] == "PASS"
    assert rep["summary"]["warnings"] == 0
    assert rep["summary"]["failed"] == 0
    assert rep["summary"]["overall"] == "PASS"


def test_no_download_without_explicit_confirmation(isolated_state):
    app = _FakeApp(running=False)
    sb.toggle(app, {"enabled": True})

    # Missing confirm -> refused with command preview
    code, res = sb.run_action(app, {"step_id": "local_model"})
    assert code == 400
    assert res["requires_confirmation"] is True
    assert "victor-model-import" in res["command_preview"]

    # confirm=False -> refused
    code, res = sb.run_action(app, {"step_id": "local_model", "confirm": False})
    assert code == 400

    # confirm="true" (non-bool) -> refused
    code, res = sb.run_action(app, {"step_id": "local_model", "confirm": "true"})
    assert code == 400

    # confirm=True -> accepted and returns exact command without background download
    code, res = sb.run_action(app, {"step_id": "local_model", "confirm": True})
    assert code == 200
    assert res["confirmed"] is True
    assert "victor-model-import" in res["command_preview"]


def test_offline_deterministic_fallback_when_no_model_running(isolated_state):
    app = _FakeApp(running=False)
    sb.toggle(app, {"enabled": True})
    st = sb.load_state()
    st["last_checks"] = sb.classify_checks([
        {"id": "vulkan", "ok": True, "message": "Vulkan sees AMD"},
        {"id": "rocm", "ok": False, "message": "ROCm did not report a GPU"},
        {"id": "model-answer", "ok": True, "message": "Model answered"},
    ])
    sb.save_state(st)

    code, res = sb.ask(app, {"question": "Why is ROCm yellow?", "step_id": "gpu_vulkan_rocm"})
    assert code == 200
    assert res["source"] == "offline_fallback"
    assert res["model_running"] is False
    assert "not running" in res["notice"].lower()
    assert "WARNING" in res["answer"]
    assert "Vulkan" in res["answer"]


def test_local_loopback_model_brain_used_when_running(isolated_state, monkeypatch):
    received = {}

    class _Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received["path"] = self.path
            received["body"] = json.loads(self.rfile.read(length).decode("utf-8"))
            payload = json.dumps({
                "choices": [{"message": {"content": "Check vulkaninfo first, then restart once."}}]
            }).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, *args):
            pass

    srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        monkeypatch.setenv("VICTOR_SETUP_BUDDY_MODEL_URL", f"http://127.0.0.1:{port}/v1/chat/completions")
        app = _FakeApp(running=False)
        sb.toggle(app, {"enabled": True})
        code, res = sb.ask(app, {"question": "What should I check first?", "step_id": "gpu_vulkan_rocm"})
        assert code == 200
        assert res["model_running"] is True
        assert res["source"] == "standalone_llama"
        assert "vulkaninfo" in res["answer"]
        assert received["path"] == "/v1/chat/completions"
    finally:
        srv.shutdown()
        srv.server_close()


def test_refuses_non_loopback_model_url(isolated_state, monkeypatch):
    monkeypatch.setenv("VICTOR_SETUP_BUDDY_MODEL_URL", "https://example.com/v1/chat/completions")
    app = _FakeApp(running=False)
    sb.toggle(app, {"enabled": True})
    code, res = sb.ask(app, {"question": "Hello?", "step_id": "pc_checks"})
    assert code == 200
    assert res["source"] == "offline_fallback"
    assert res["model_running"] is False


def test_routes_registered_in_cc_ext():
    mods = cc_ext.load()
    assert "setup_buddy" in mods
    assert ("GET", "/api/setup-buddy/state") in cc_ext.ROUTES
    assert ("POST", "/api/setup-buddy/toggle") in cc_ext.ROUTES
    assert ("POST", "/api/setup-buddy/check") in cc_ext.ROUTES
    assert ("POST", "/api/setup-buddy/action") in cc_ext.ROUTES
    assert ("POST", "/api/setup-buddy/ask") in cc_ext.ROUTES


def test_no_kit_or_repo_clone_references():
    """Setup Buddy is generic VictorLinux setup guidance: no external kit, no repo cloning."""
    import glob
    root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    assert not os.path.exists(os.path.join(root, "tools", "part" + "ner-setup"))
    files = [
        os.path.join(LIB, "cc_ext", "setup_buddy.py"),
        os.path.join(LIB, "setup_buddy_steps.json"),
        os.path.join(LIB, "web", "ext", "setup_buddy.html"),
        os.path.join(LIB, "web", "ext", "setup_buddy.js"),
        os.path.join(root, "docs", "SETUP_BUDDY.md"),
    ]
    for f in files + glob.glob(os.path.join(root, "tools", "*")):
        if os.path.isdir(f):
            continue
    for f in files:
        text = open(f, encoding="utf-8").read().lower()
        for bad in ("part" + "ner", "repos.txt", "victorious-" + "part" + "ner", "phone guide", "clone_repos"):
            assert bad not in text, f"{bad!r} found in {f}"
    doc = sb.load_steps_contract()
    assert "target_hardware" not in doc
    for step in doc["steps"]:
        assert "git clone" not in step["command_preview"]


def test_probe_system_is_generic_and_read_only(isolated_state):
    raw = sb.probe_system(_FakeApp(running=False))
    ids = [c["id"] for c in raw]
    for need in ("os", "gpu", "gpu_driver", "vulkan", "rocm", "llama", "model-file", "model-answer", "model-local"):
        assert need in ids
    assert not any(i.startswith("repo-") for i in ids)
    assert "ubuntu" not in ids and "phone" not in ids
