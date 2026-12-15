"""Local vision chat: sibling mmproj selection, data-URL checks, gateway and Control Center chat.

llama-server is never started. Image bytes stay in the test process.
"""
import base64
import hashlib
import http.server
import json
import os
import threading

import pytest

import cc_ext
import chatvault
import control_center as cc
import gateway
import victorcommon as tc
import vision
from test_control_api import NO_BODY, request, serving

ROOT = os.path.join(os.path.dirname(__file__), "..")
ARCH = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux")
DEB = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages",
                   "usr", "local", "lib", "victorlinux", "victorlib")
PW = "correct horse battery"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==")
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode("ascii")


def _touch(directory, name):
    path = os.path.join(directory, name)
    open(path, "wb").write(b"GGUF")
    return path


class Capture(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(n)
        self.server.bodies.append(body)
        payload = b'{"choices":[{"message":{"content":"seen"}}]}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, fmt, *args):
        return


@pytest.fixture
def upstream():
    server = http.server.HTTPServer(("127.0.0.1", 0), Capture)
    server.bodies = []
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_editions_share_vision_and_chatvault():
    assert open(os.path.join(ARCH, "vision.py")).read() == open(os.path.join(DEB, "vision.py")).read()
    assert open(os.path.join(ARCH, "chatvault.py")).read() == open(os.path.join(DEB, "chatvault.py")).read()


def test_llama_cpp_pins_already_support_mmproj_and_were_not_bumped():
    ini = open(os.path.join(ROOT, ".ci", "options.ini")).read()
    env = open(os.path.join(ROOT, "debian-edition", "versions.env")).read()
    assert "llamacpp = b12374" in ini
    assert "llamacpp_commit = 9183a552e5fdcbdb5243f187f3a63204eca7dba9" in ini
    assert "LLAMACPP_TAG=b12375" in env
    assert "LLAMACPP_COMMIT=9d25e0014c4b4b316873c01f4938c0e3c687287d" in env
    assert "urllib" not in open(os.path.join(ARCH, "vision.py")).read()
    assert "--mmproj-url" not in open(os.path.join(ARCH, "control_center.py")).read()


def test_sibling_detection_does_not_guess_or_download(tmp_path):
    model = _touch(tmp_path, "gemma-2-9b-it-Q4_K_M.gguf")
    only = _touch(tmp_path, "mmproj-other-f16.gguf")
    got = vision.resolve_mmproj(model, "")
    assert got["source"] == "auto" and got["path"] == only and got["vision"] is True

    _touch(tmp_path, "mmproj-gemma-2-9b-it-f16.gguf")
    got = vision.resolve_mmproj(model, "auto")
    assert os.path.basename(got["path"]) == "mmproj-gemma-2-9b-it-f16.gguf"

    plain = _touch(tmp_path, "model.gguf")
    _touch(os.path.dirname(plain), "mmproj-a.gguf")
    _touch(os.path.dirname(plain), "mmproj-b.gguf")
    # plain's directory is tmp_path, which now has several projectors
    ambiguous = vision.resolve_mmproj(_touch(tmp_path, "notes.gguf"), "")
    assert ambiguous["source"] == "ambiguous" and ambiguous["path"] is None and ambiguous["vision"] is False

    off = vision.resolve_mmproj(model, "off")
    assert off["source"] == "off" and off["vision"] is False
    assert vision.resolve_mmproj(model, "")["path"]  # auto still works after off is not stored


def test_explicit_mmproj_must_be_a_local_file_the_owner_named(tmp_path):
    model = _touch(tmp_path, "chat-Q4_K_M.gguf")
    proj = _touch(tmp_path, "mmproj-chat-f16.gguf")
    got = vision.resolve_mmproj(model, proj)
    assert got["source"] == "file" and got["path"] == os.path.realpath(proj)
    for bad in ("mmproj-chat-f16.gguf", str(tmp_path / "missing-mmproj.gguf"), str(model), "https://example.com/mmproj.gguf"):
        with pytest.raises(vision.VisionError):
            vision.resolve_mmproj(model, bad)
    with pytest.raises(vision.VisionError, match="--mmproj"):
        vision.llama_mmproj_args({"path": proj, "source": "file", "note": "chosen"}, "")
    args, enabled, _note = vision.llama_mmproj_args(
        {"path": proj, "source": "auto", "note": "beside"}, "")
    assert args == [] and enabled is False
    args, enabled, _note = vision.llama_mmproj_args(
        {"path": proj, "source": "file", "note": "chosen"}, "--mmproj\n--no-mmproj\n")
    assert args == ["--mmproj", proj] and enabled is True
    args, enabled, _note = vision.llama_mmproj_args(
        {"path": None, "source": "none", "note": ""}, "--mmproj\n--no-mmproj\n")
    assert args == ["--no-mmproj"] and enabled is False


def test_data_urls_reject_remote_addresses_and_oversized_pictures(monkeypatch):
    mime, canon = vision.parse_data_url(PNG_URL)
    assert mime == "image/png" and canon == PNG_URL
    jpg = "data:image/jpg;base64," + base64.b64encode(PNG).decode("ascii")
    assert vision.parse_data_url(jpg)[0] == "image/jpeg"
    for bad in ("https://example.com/a.png", "http://127.0.0.1/a.png", "file:///tmp/a.png", "/tmp/a.png",
                "data:image/bmp;base64,QQ==", "data:audio/wav;base64,QQ=="):
        with pytest.raises(vision.VisionError):
            vision.parse_data_url(bad)
    monkeypatch.setattr(vision, "MAX_IMAGE_BYTES", 8)
    with pytest.raises(vision.VisionError, match="8 MiB|at most"):
        vision.parse_data_url(PNG_URL)


def test_prepare_chat_body_leaves_text_and_refuses_images_until_vision_is_recorded(tmp_path):
    runtime = str(tmp_path / "runtime.json")
    text = b'{"messages":[{"role":"user","content":"hello"}]}'
    assert vision.prepare_chat_body("POST", "/v1/chat/completions", text, runtime) == text
    assert vision.prepare_chat_body("POST", "/v1/completions", b"not-json", runtime) == b"not-json"
    body = {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "what is this"},
        {"type": "image_url", "image_url": {"url": "https://cdn.example/pic.png"}},
    ]}]}
    raw = json.dumps(body).encode()
    with pytest.raises(vision.VisionError, match="Remote"):
        vision.prepare_chat_body("POST", "/v1/chat/completions", raw, runtime)
    body["messages"][0]["content"][1]["image_url"]["url"] = PNG_URL
    with pytest.raises(vision.VisionError, match="no vision") as exc:
        vision.prepare_chat_body("POST", "/chat/completions", json.dumps(body).encode(), runtime)
    assert exc.value.code == "vision_unsupported"
    (tmp_path / "runtime.json").write_text(json.dumps({"running": True, "vision": True, "mmproj": "/m/mmproj.gguf"}))
    out = json.loads(vision.prepare_chat_body("POST", "/v1/chat/completions", json.dumps(body).encode(), runtime))
    url = out["messages"][0]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,") and "https://" not in json.dumps(out)
    audio = {"messages": [{"role": "user", "content": [{"type": "input_audio", "input_audio": {"data": "QQ=="}}]}]}
    with pytest.raises(vision.VisionError, match="image_url"):
        vision.prepare_chat_body("POST", "/v1/chat/completions", json.dumps(audio).encode(), runtime)


def _gateway(monkeypatch, run, port, require_auth=False):
    monkeypatch.setattr(gateway.tc, "RUN_DIR", str(run))
    monkeypatch.setattr(gateway.Handler, "cfg", {
        "require_auth": require_auth, "upstream_port": port, "upstream_key": "UPSTREAM-SECRET",
        "max_body": 4 << 20, "tls": False, "bind": "127.0.0.1",
    })


def test_gateway_refuses_images_without_vision_and_forwards_canonical_ones(tmp_path, monkeypatch, upstream):
    _gateway(monkeypatch, tmp_path, upstream.server_port)
    picture = {"messages": [{"role": "user", "content": [
        {"type": "text", "text": "describe"},
        {"type": "image_url", "image_url": {"url": "data:image/jpg;base64," + base64.b64encode(PNG).decode("ascii")}},
    ]}]}
    with serving(gateway.Handler) as port:
        status, raw = request(port, "POST", "/v1/chat/completions", picture)
        assert status == 400 and b"vision_unsupported" in raw
        assert upstream.bodies == []
        text = {"messages": [{"role": "user", "content": "just text"}]}
        assert request(port, "POST", "/v1/chat/completions", text)[0] == 200
        assert json.loads(upstream.bodies[-1])["messages"][0]["content"] == "just text"
        (tmp_path / "runtime.json").write_text(json.dumps({"running": True, "vision": True}))
        assert request(port, "POST", "/v1/chat/completions", picture)[0] == 200
        forwarded = json.loads(upstream.bodies[-1])
        url = forwarded["messages"][0]["content"][1]["image_url"]["url"]
        assert url.startswith("data:image/jpeg;base64,") and "http" not in url
        remote = {"messages": [{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "https://example.com/a.png"}}]}]}
        before = len(upstream.bodies)
        status, raw = request(port, "POST", "/v1/chat/completions", remote)
        assert status == 400 and b"Remote" in raw and len(upstream.bodies) == before
        ollama = {"messages": [{"role": "user", "content": "hi", "images": [PNG_URL]}]}
        status, raw = request(port, "POST", "/api/chat", ollama)
        assert status == 400 and b"/v1/chat/completions" in raw
        caps = json.loads(request(port, "GET", "/victor/capabilities")[1])
        assert caps["vision"] == "enabled"


def test_linked_device_image_uses_the_body_model_link_already_read(tmp_path, monkeypatch, upstream):
    """Model Link reads a POST body before the proxy. Vision must check that same body, not read the socket again."""
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(gateway.tc, "RUN_DIR", str(tmp_path))
    key = "victor-link-vision-key"
    digest = hashlib.sha256(key.encode()).hexdigest()
    tc.save_secrets({"api_keys": [digest], "api_key_meta": {digest: {
        "name": "Phone", "created": 1, "expires": None, "rpm": 0,
        "link": {"models": "*", "scope": "private", "paused": False},
    }}})
    gateway.State.sec_cache = {"mtime": None, "sec": {}}
    _gateway(monkeypatch, tmp_path, upstream.server_port, require_auth=True)
    auth = {"Authorization": "Bearer " + key}
    picture = {"model": "victor-local", "messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": PNG_URL}}]}]}
    text = {"model": "victor-local", "messages": [{"role": "user", "content": "hello from a linked phone"}]}
    with serving(gateway.Handler) as port:
        status, raw = request(port, "POST", "/v1/chat/completions", picture, auth)
        assert status == 400 and b"vision_unsupported" in raw and upstream.bodies == []
        (tmp_path / "runtime.json").write_text(json.dumps({"running": True, "vision": True, "model": "chat.gguf"}))
        assert request(port, "POST", "/v1/chat/completions", picture, auth)[0] == 200
        forwarded = json.loads(upstream.bodies[-1])
        assert forwarded["messages"][0]["content"][0]["image_url"]["url"].startswith("data:image/png;base64,")
        assert request(port, "POST", "/v1/chat/completions", text, auth)[0] == 200
        assert json.loads(upstream.bodies[-1])["messages"][0]["content"] == "hello from a linked phone"


def test_gateway_image_request_still_requires_the_api_key(tmp_path, monkeypatch, upstream):
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    _gateway(monkeypatch, tmp_path, upstream.server_port, require_auth=True)
    (tmp_path / "runtime.json").write_text(json.dumps({"running": True, "vision": True}))
    picture = {"messages": [{"role": "user", "content": [
        {"type": "image_url", "image_url": {"url": PNG_URL}}]}]}
    with serving(gateway.Handler) as port:
        assert request(port, "POST", "/v1/chat/completions", picture)[0] == 401
        assert upstream.bodies == []
        key = "victor-vision-test-key"
        tc.save_secrets({"api_keys": [hashlib.sha256(key.encode()).hexdigest()]})
        ok = request(port, "POST", "/v1/chat/completions", picture, {"Authorization": "Bearer " + key})
        assert ok[0] == 200 and upstream.bodies


@pytest.fixture
def chat_api(tmp_path, monkeypatch):
    monkeypatch.setattr(chatvault, "SCRYPT", {"n": 2 ** 10, "r": 8, "p": 1})
    monkeypatch.setattr(cc, "TOKEN_FILE", str(tmp_path / "cc.token"))
    monkeypatch.setenv("VICTOR_DATA", str(tmp_path / "data"))
    monkeypatch.setattr(cc, "APP", cc.App(), raising=False)
    cc_ext.load()
    chats = cc_ext.MODULES["chats"]
    monkeypatch.setattr(chats, "_VAULT", {"v": None, "dir": None})
    seen = []
    monkeypatch.setattr(chats, "ask_model", lambda app, msgs, s: seen.append(msgs) or "a small red square")
    monkeypatch.setattr(cc.APP.llm, "running", lambda: True)
    cc.APP.llm_info = {}
    with serving(cc.Handler) as port:
        yield port, {"X-Victor-Token": cc.APP.token}, tmp_path, seen
    cc_ext.MODULES.clear()
    cc_ext.ROUTES.clear()


def _call(port, headers, method, path, body=None):
    status, data = request(port, method, path, body if method == "POST" else NO_BODY, headers)
    return status, json.loads(data)


def test_chat_api_refuses_images_until_the_model_was_started_with_vision(chat_api):
    port, headers, tmp, seen = chat_api
    assert _call(port, headers, "POST", "/api/chats/setup", {"passphrase": PW, "confirm": PW})[0] == 200
    status, err = _call(port, headers, "POST", "/api/chats/send", {"message": "", "images": [PNG_URL]})
    assert status == 400 and "no vision support" in err["error"] and seen == []
    cc.APP.llm_info = {"vision": True, "vision_note": "Using the mmproj file next to the model."}
    status, chat = _call(port, headers, "POST", "/api/chats/send", {"message": "what is it", "images": [PNG_URL]})
    assert status == 200
    assert chat["title"].startswith("what is it")
    assert chat["messages"][0]["images"] == [PNG_URL]
    assert seen[-1][-1]["content"][0] == {"type": "text", "text": "what is it"}
    assert seen[-1][-1]["content"][1]["image_url"]["url"] == PNG_URL
    vault = tmp / "data" / "chats" / "vault"
    blob = b"".join((vault / name).read_bytes() for name in os.listdir(vault))
    assert PNG_URL.encode() not in blob and b"iVBORw0KGgo" not in blob and PNG[:8] not in blob
    status, exported = _call(port, headers, "GET", "/api/chats/export?fmt=md")
    assert status == 200 and "1 image not included" in exported["text"] and PNG_URL not in exported["text"]
    status, exported = _call(port, headers, "GET", "/api/chats/export?fmt=json")
    assert status == 200 and PNG_URL not in exported["text"] and "images_omitted" in exported["text"]
    status, state = _call(port, headers, "GET", "/api/chats/state")
    assert state["vision"] is True and "mmproj" in state["vision_note"]
    status, image_only = _call(port, headers, "POST", "/api/chats/send", {"message": "", "images": [PNG_URL]})
    assert status == 200 and image_only["messages"][0]["content"] == ""


def test_web_and_tk_expose_attach_and_document_the_paste_gap():
    html = open(os.path.join(ARCH, "web", "ext", "chats.html")).read()
    js = open(os.path.join(ARCH, "web", "ext", "chats.js")).read()
    models = open(os.path.join(ARCH, "web", "index.html")).read()
    tk = open(os.path.join(DEB, "tk_ext", "chats.py")).read()
    cli = open(os.path.join(DEB, "ctl_ext", "chats.py")).read()
    assert "Attach image" in html and "paste" in js and 'id="mProj"' in models
    assert "#0b0f1a" in html and "background:#fff" not in html.lower()
    assert "clipboard" in tk and "--image" in cli
    assert "Pasting a picture from the clipboard is not available" in tk
