"""Model Link: SIMULATED phones use this PC's local model through the real gateway over real, pinned TLS.

The phones pair with the real single-use token flow (POST /victor/pair), pin the gateway certificate fingerprint
from the pairing QR, and then speak the OpenAI-compatible and Ollama-compatible API. The upstream is a fake
llama-server on loopback. Covers: per-device model allowlist (including a hot swap), per-device rate limit,
pause, revocation (also after a gateway restart), restricted paths, mesh-only scope, the transport rules, optional
per-device concurrency and token budgets, and the Control Center listing. It proves the gateway contract only; it is
NOT Android and no phone app was run.
"""
import hashlib
import http.client
import http.server
import json
import os
import shutil
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest

LIB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, os.path.abspath(LIB))

import apikeys  # noqa: E402
import control_center  # noqa: E402
import gateway  # noqa: E402
import modellink  # noqa: E402
import victorcommon as tc  # noqa: E402
from cc_ext import link as cc_link  # noqa: E402

UPSTREAM_KEY = "UPSTREAM-PRIVATE-KEY"


class FakeLlama(http.server.BaseHTTPRequestHandler):
    """Stands in for llama-server on 127.0.0.1: needs the gateway's private upstream key, never a phone's key."""
    protocol_version = "HTTP/1.1"
    seen_auth = []
    hold = None
    entered = None
    fail_text = None

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _handle(self):
        FakeLlama.seen_auth.append(self.headers.get("Authorization"))
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        if self.headers.get("Authorization") != "Bearer " + UPSTREAM_KEY:
            return self._send(401, {"error": "bad upstream key"})
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}") if n else {}
        if self.path == "/v1/chat/completions":
            last = (body.get("messages") or [{}])[-1].get("content", "")
            if last == "hold-me":
                if FakeLlama.entered is not None:
                    FakeLlama.entered.set()
                if FakeLlama.hold is not None:
                    FakeLlama.hold.wait(8)
            if FakeLlama.fail_text and last == FakeLlama.fail_text:
                return self._send(500, {"error": "upstream failed"})
            if body.get("stream"):
                payload = (
                    b'data: {"choices":[{"delta":{"content":"PC says: ' + last.encode() + b'"}}]}\n\n'
                    b"data: [DONE]\n\n"
                )
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            return self._send(200, {"object": "chat.completion", "choices": [{"index": 0, "message": {"role": "assistant", "content": "PC says: " + last}}],
                                    "usage": {"prompt_tokens": 3, "completion_tokens": 3, "total_tokens": 6}})
        if self.path == "/props":
            return self._send(200, {"model_path": "/secret/models/qwen.gguf"})
        if self.path == "/v1/models":
            return self._send(200, {"object": "list", "data": [{"id": "victor-local"}]})
        return self._send(404, {"error": "nope"})

    do_GET = do_POST = _handle


class ThreadingServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class LinkPhone:
    """SIMULATED phone app (DroidCommand-AI / VictorSuite / Victorious Browser role). It refuses to send anything unless the
    server certificate matches the fingerprint it pinned from the pairing QR, exactly as the client contract requires."""

    def __init__(self, port, pinned_sha256_hex, name):
        self.port, self.pin, self.name, self.key = port, pinned_sha256_hex, name, None

    def _conn(self):
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE                 # trust comes from the pin below, never from a CA
        c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=10)
        c.connect()
        got = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
        if got != self.pin:
            c.close()
            raise ssl.SSLError("certificate does not match the pinned fingerprint; nothing was sent")
        return c

    def call(self, method, path, body=None, key=True):
        c = self._conn()
        try:
            if isinstance(body, dict) and (body.get("messages") or [{}])[-1].get("content") == "hold-me":
                c.sock.settimeout(20)
            h = {"Content-Type": "application/json"}
            if key and self.key:
                h["Authorization"] = "Bearer " + self.key
            c.request(method, path, body=None if body is None else json.dumps(body), headers=h)
            r = c.getresponse()
            raw = r.read()
            self.last_headers = {k.lower(): v for k, v in r.getheaders()}
            try:
                return r.status, json.loads(raw) if raw else {}
            except ValueError:
                return r.status, {"raw": raw.decode("utf-8", "replace")}
        finally:
            c.close()

    def pair(self, token):
        st, j = self.call("POST", "/victor/pair", {"v": 1, "t": token, "device": self.name}, key=False)
        assert st == 200, (st, j)
        self.key = j["api_key"]
        return j

    def chat(self, text="hi", model="victor-local"):
        return self.call("POST", "/v1/chat/completions", {"model": model, "messages": [{"role": "user", "content": text}]})

    def err(self, resp):
        return ((resp[1].get("error") or {}).get("code")) if isinstance(resp[1].get("error"), dict) else None


class StubApp:
    """The parts of control_center.App that the Linked devices screen reads."""

    def __init__(self, model):
        self.llm_info = {"model": model}
        self.llm = type("P", (), {"running": staticmethod(lambda: True)})()

    def usage_path(self):
        return tc.data_path("logs", "api-usage.jsonl")


class ModelLinkTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="modellink-")
        self.old_env = os.environ.get("VICTOR_DATA")
        os.environ["VICTOR_DATA"] = os.path.join(self.tmp, "data")
        self.old_run = tc.RUN_DIR
        tc.RUN_DIR = os.path.join(self.tmp, "run")
        os.makedirs(tc.RUN_DIR)
        tls = os.path.join(self.tmp, "data", "server", "tls")
        os.makedirs(tls)
        os.makedirs(os.path.join(self.tmp, "data", "models"))
        for m in ("qwen.gguf", "other.gguf"):
            with open(os.path.join(self.tmp, "data", "models", m), "wb") as f:
                f.write(b"GGUF")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-keyout", os.path.join(tls, "key.pem"), "-out", os.path.join(tls, "cert.pem"), "-days", "2",
                        "-subj", "/CN=victorlinux"], check=True, capture_output=True)
        self.cert, self.keyfile = os.path.join(tls, "cert.pem"), os.path.join(tls, "key.pem")
        with open(self.cert) as f:
            self.fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
        self.set_loaded("qwen.gguf")
        sec = {}
        self.laptop, _ = apikeys.create(sec, "Laptop")            # an ordinary key: behaviour must not change
        tc.save_secrets(sec)
        FakeLlama.seen_auth = []
        FakeLlama.hold = FakeLlama.entered = FakeLlama.fail_text = None
        self.up = ThreadingServer(("127.0.0.1", 0), FakeLlama)
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        gateway.State.limiter = apikeys.RateLimiter()
        gateway.State.concurrency = modellink.ConcurrencyGate()
        gateway.State.tokens = modellink.TokenBudget()
        gateway.State.usage = apikeys.UsageLog(os.path.join(self.tmp, "data", "logs", "api-usage.jsonl"))
        self.start_gateway()

    def tearDown(self):
        self.stop_gateway()
        self.up.shutdown()
        self.up.server_close()
        tc.RUN_DIR = self.old_run
        if self.old_env is None:
            os.environ.pop("VICTOR_DATA", None)
        else:
            os.environ["VICTOR_DATA"] = self.old_env
        shutil.rmtree(self.tmp, ignore_errors=True)

    # ----- helpers
    def start_gateway(self):
        gateway.State.sec_cache = {"mtime": None, "sec": {}}
        gateway.Handler.cfg = {"bind": "127.0.0.1", "port": 0, "tls": True, "require_auth": True, "keys": [],
                               "upstream_port": self.up.server_port, "upstream_key": UPSTREAM_KEY,
                               "model_path": None, "max_body": 1 << 20}
        self.gw = gateway.Server(("127.0.0.1", 0), gateway.Handler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(self.cert, self.keyfile)
        gateway.tls_per_connection(self.gw, ctx)
        self.gw_thread = threading.Thread(target=self.gw.serve_forever, daemon=True)
        self.gw_thread.start()
        self.port = self.gw.server_port

    def stop_gateway(self):
        self.gw.shutdown()
        self.gw.server_close()
        self.gw_thread.join(5)

    def set_loaded(self, name):
        tc.atomic_write(os.path.join(tc.RUN_DIR, "runtime.json"),
                        json.dumps({"running": True, "model": os.path.join(self.tmp, "data", "models", name)}), 0o644)

    def pair_phone(self, name):
        sec = tc.load_secrets()
        token, _exp = apikeys.start_pairing(sec)
        tc.save_secrets(sec)
        phone = LinkPhone(self.port, self.fp, name)
        phone.pair(token)
        phone.kid = [k for k in apikeys.listing(tc.load_secrets()) if k["name"] == "Phone: " + name][0]["id"]
        return phone

    def owner(self, **b):
        st, j = cc_link.action(StubApp(os.path.join(self.tmp, "data", "models", "qwen.gguf")), b)
        self.assertEqual(st, 200, j)
        return j

    def laptop_call(self, path):
        p = LinkPhone(self.port, self.fp, "laptop")
        p.key = self.laptop
        return p.call("GET", path)

    # ----- tests
    def test_two_phones_pair_and_use_the_pc_model_over_pinned_tls(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        self.assertNotEqual(a.key, b.key)
        st, info = a.call("GET", "/victor/link")
        self.assertEqual(st, 200)
        self.assertEqual(info["device"], {"key_id": a.kid, "name": "Phone: Pixel 8"})
        self.assertEqual(info["policy"], {"models": "*", "scope": "private", "rpm": modellink.DEFAULT_RPM, "paused": False})
        self.assertNotIn("max_concurrent", info["policy"])
        self.assertNotIn("max_tokens_per_minute", info["policy"])
        self.assertEqual(info["usage"], {"active": 0, "tokens_this_minute": 0})
        self.assertEqual(info["loaded_model"], {"name": "qwen.gguf", "allowed": True, "id": "victor-local"})
        self.assertEqual(info["transport"], {"tls": True, "from": "loopback"})
        self.assertNotIn(b.kid, json.dumps(info))                          # nothing about other devices
        st, out = a.chat("hello")
        self.assertEqual(st, 200)
        self.assertEqual(out["choices"][0]["message"]["content"], "PC says: hello")
        st, out = b.call("POST", "/api/chat", {"model": "victor-local", "stream": False, "messages": [{"role": "user", "content": "yo"}]})
        self.assertEqual((st, out["message"]["content"]), (200, "PC says: yo"))          # Ollama subset, body read once
        st, models = a.call("GET", "/v1/models")
        self.assertEqual([m["id"] for m in models["data"]], ["victor-local"])
        self.assertEqual(models["data"][0]["victor"], {"file": "qwen.gguf"})
        # phone keys never reach llama-server; only the gateway's private upstream key does
        self.assertNotIn("Bearer " + a.key, FakeLlama.seen_auth)
        self.assertNotIn("Bearer " + b.key, FakeLlama.seen_auth)
        # a phone pinned to another certificate refuses before sending its key
        wrong = LinkPhone(self.port, "00" * 32, "Imposter")
        wrong.key = a.key
        with self.assertRaises(ssl.SSLError):
            wrong.call("GET", "/victor/link")
        with open(os.path.join(self.tmp, "data", "logs", "api-usage.jsonl")) as f:
            log = f.read()
        self.assertNotIn(a.key, log)
        self.assertNotIn(b.key, log)
        self.assertNotIn("hello", log)
        with open(tc.secrets_path()) as f:
            secrets = f.read()
        self.assertNotIn(a.key, secrets)

    def test_per_device_model_allowlist_follows_hot_swap(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        self.owner(action="set", id=a.kid, models=["other.gguf"])
        self.assertEqual(a.err(a.chat()), "model_not_allowed")
        self.assertEqual(a.call("GET", "/v1/models")[1]["data"], [])
        self.assertEqual(a.call("GET", "/api/tags")[1], {"models": []})
        self.assertEqual(b.chat()[0], 200)                                 # the other phone is unaffected
        self.assertEqual(a.err(a.chat(model="secret.gguf")), "model_not_allowed")
        r = a.chat(model="other.gguf")
        self.assertEqual((r[0], a.err(r)), (409, "model_not_loaded"))    # allowed but phones cannot switch models
        self.set_loaded("other.gguf")                                       # owner hot-swaps; the gateway keeps running
        self.assertEqual(a.chat()[0], 200)
        self.assertEqual(a.call("GET", "/victor/link")[1]["loaded_model"]["allowed"], True)
        self.owner(action="set", id=b.kid, models=["qwen.gguf"])
        self.assertEqual(b.err(b.chat()), "model_not_allowed")
        self.owner(action="set", id=b.kid, models="*")
        self.assertEqual(b.chat()[0], 200)
        st, j = cc_link.action(StubApp(None), {"action": "set", "id": a.kid, "models": ["../etc/passwd"]})
        self.assertEqual(st, 400)

    def test_per_device_rate_limit(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        self.owner(action="set", id=a.kid, rpm=2)
        self.assertEqual([a.chat()[0] for _ in range(3)], [200, 200, 429])
        self.assertEqual(b.chat()[0], 200)

    def test_pause_resume_and_revoke_survive_restart(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        self.owner(action="pause", id=a.kid)
        self.assertEqual(a.err(a.chat()), "device_paused")
        self.assertEqual(b.chat()[0], 200)
        self.owner(action="resume", id=a.kid)
        self.assertEqual(a.chat()[0], 200)
        self.owner(action="revoke", id=a.kid)
        self.assertEqual(a.chat()[0], 401)
        self.assertEqual(b.chat()[0], 200)
        self.stop_gateway()
        self.start_gateway()
        a.port = b.port = self.port
        self.assertEqual(a.chat()[0], 401)                                 # revocation persists across a gateway restart
        self.assertEqual(b.chat()[0], 200)

    def test_refusal_with_unread_body_keeps_the_connection_in_sync(self):
        """A refused POST (paused, revoked) used to leave its body unread: on a kept-alive connection the gateway then
        parsed that body as the next request, and closing instead made the kernel reset the TLS socket before the phone
        read the refusal. The gateway now drains small bodies before replying."""
        a = self.pair_phone("Pixel 8")
        self.owner(action="pause", id=a.kid)
        c = a._conn()
        try:
            body = json.dumps({"model": "victor-local", "messages": [{"role": "user", "content": "hi"}]})
            h = {"Authorization": "Bearer " + a.key, "Content-Type": "application/json"}
            c.request("POST", "/v1/chat/completions", body=body, headers=h)
            r = c.getresponse()
            self.assertEqual((r.status, json.loads(r.read())["error"]["code"]), (403, "device_paused"))
            c.request("GET", "/victor/link", headers=h)                       # same connection, next request
            r = c.getresponse()
            self.assertEqual(r.status, 403)
            self.assertEqual(json.loads(r.read())["error"]["code"], "device_paused")
        finally:
            c.close()

    def test_linked_devices_reach_inference_paths_only(self):
        a = self.pair_phone("Pixel 8")
        for path in ("/props", "/slots", "/metrics", "/tokenize", "/"):
            r = a.call("GET", path)
            self.assertEqual((r[0], a.err(r)), (404, "not_linked_path"), path)
        self.assertEqual(a.err(a.call("GET", "/v1/chat/completions")), "not_linked_path")
        self.assertEqual(self.laptop_call("/props")[0], 200)               # an unlinked key keeps today's behaviour
        self.assertEqual(a.call("GET", "/victor/capabilities")[0], 200)

    def test_mesh_only_scope_refuses_other_networks(self):
        a = self.pair_phone("Pixel 8")
        self.owner(action="set", id=a.kid, scope="mesh")
        self.assertEqual(a.err(a.chat()), "mesh_only")                     # loopback is not the mesh
        self.owner(action="set", id=a.kid, scope="private")
        self.assertEqual(a.chat()[0], 200)

    def test_transport_rules(self):
        pol = modellink.default_policy()
        d = lambda ip, tls, path="/v1/chat/completions": (modellink.denial(pol, ip, tls, "POST", path) or (0, None))[1]  # noqa: E731
        self.assertIsNone(d("100.101.2.3", False))                          # Victorious Mesh: WireGuard-encrypted
        self.assertIsNone(d("fd7a:115c:a1e0::5", False))
        self.assertIsNone(d("::ffff:100.64.0.9", False))
        self.assertEqual(d("192.168.1.20", False), "encryption_required")  # plain HTTP on a LAN
        self.assertIsNone(d("192.168.1.20", True))
        self.assertIsNone(d("127.0.0.1", False))                            # explicit local tunnel (adb reverse)
        for public in ("8.8.8.8", "2001:4860:4860::8888", "100.128.0.1", "not-an-ip"):
            self.assertEqual(d(public, True), "public_address", public)
        mesh = dict(pol, scope="mesh")
        self.assertEqual(modellink.denial(mesh, "192.168.1.20", True, "POST", "/v1/chat/completions")[1], "mesh_only")
        self.assertIsNone(modellink.denial(mesh, "100.70.0.1", False, "POST", "/v1/chat/completions"))

    def test_control_center_lists_linked_and_older_phone_keys(self):
        a = self.pair_phone("Pixel 8")
        sec = tc.load_secrets()
        old_key, old = apikeys.create(sec, "Phone: Old tablet")             # paired before Model Link: no policy
        tc.save_secrets(sec)
        a.chat()
        st, j = cc_link.status(StubApp(os.path.join(self.tmp, "data", "models", "qwen.gguf")), {})
        self.assertEqual(st, 200)
        rows = {d["name"]: d for d in j["devices"]}
        self.assertEqual(set(rows), {"Phone: Pixel 8", "Phone: Old tablet"})  # the Laptop key is not a device
        self.assertTrue(rows["Phone: Pixel 8"]["linked"])
        self.assertEqual(rows["Phone: Pixel 8"]["usage"]["last_24h"], 2)        # the pairing request and one chat
        self.assertEqual(rows["Phone: Pixel 8"]["last_network"], "loopback")
        self.assertIs(rows["Phone: Pixel 8"]["loaded_allowed"], True)
        self.assertFalse(rows["Phone: Old tablet"]["linked"])
        self.assertEqual(j["loaded_model"], "qwen.gguf")
        self.assertEqual(sorted(j["models"]), ["other.gguf", "qwen.gguf"])
        dump = json.dumps(j)
        self.assertNotIn(a.key, dump)
        self.assertNotIn(old_key, dump)
        self.assertNotIn(self.tmp, dump)                                    # names only, no paths
        self.owner(action="link", id=old["id"])
        st, j = cc_link.status(StubApp(None), {})
        self.assertTrue({d["name"]: d for d in j["devices"]}["Phone: Old tablet"]["linked"])
        self.assertEqual(cc_link.action(StubApp(None), {"action": "set", "id": "nope", "rpm": 1})[0], 400)
        self.assertEqual(cc_link.action(StubApp(None), {"action": "set", "id": a.kid, "scope": "public"})[0], 400)

    def test_fleet_device_tag_and_revoke_drop_only_that_key(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        self.owner(action="set", id=a.kid, fleet_device="dev-aabbccddeeff")
        self.assertEqual(a.call("GET", "/victor/link")[1]["policy"]["fleet_device"], "dev-aabbccddeeff")
        self.assertNotIn("fleet_device", b.call("GET", "/victor/link")[1]["policy"])
        self.assertEqual(cc_link.action(StubApp(None), {"action": "set", "id": a.kid, "fleet_device": "phone-1"})[0], 400)
        self.assertEqual(a.call("GET", "/victor/link")[1]["policy"]["fleet_device"], "dev-aabbccddeeff")

        class Stub:
            FLEET_ACTIONS = control_center.App.FLEET_ACTIONS
            FLEET_ID = control_center.App.FLEET_ID

            def fleet(self, args, timeout=60):
                self.args = args
                return {"error": "coordinator down"}

        held = Stub()
        code, body = control_center.App.fleet_action(held, {"cmd": "revoke", "arg": "dev-aabbccddeeff", "confirm": True})
        self.assertEqual(code, 400)
        self.assertEqual(a.chat()[0], 200)

        class Ok(Stub):
            def fleet(self, args, timeout=60):
                self.args = args
                return {"ok": True}

        ok = Ok()
        code, body = control_center.App.fleet_action(ok, {"cmd": "revoke", "arg": "dev-aabbccddeeff", "confirm": True})
        self.assertEqual((code, ok.args, body.get("model_link_keys_revoked")), (200, ["revoke", "dev-aabbccddeeff"], 1))
        self.assertEqual(a.chat()[0], 401)
        self.assertEqual(b.chat()[0], 200)
        dumped = json.dumps(body)
        self.assertNotIn(a.key, dumped)
        self.assertNotIn(b.key, dumped)

    def test_linked_devices_screen_lists_fleet_rows_and_posts_the_cli(self):
        class Stub(StubApp):
            def fleet(self, args, timeout=60):
                self.args = args
                if args[:2] == ["model-link", "list"]:
                    return [{"id": "dev-aabbccddeeff", "name": "Pixel", "state": "paired", "model_link": None}]
                return {"ok": True}

        app = Stub(None)
        st, j = cc_link.status(app, {})
        self.assertEqual(st, 200)
        self.assertEqual(j["fleet"][0]["id"], "dev-aabbccddeeff")
        self.assertIsNone(j["fleet_error"])
        st, saved = cc_link.action(app, {"action": "fleet-set", "id": "dev-aabbccddeeff", "models": ["victor-local"], "rpm": 4})
        self.assertEqual(st, 200, saved)
        self.assertEqual(app.args, ["model-link", "set", "dev-aabbccddeeff", "--models", "victor-local", "--rpm", "4"])
        self.assertEqual(cc_link.action(app, {"action": "fleet-set", "id": "../x", "models": ["victor-local"]})[0], 400)

    def test_per_device_concurrency_limit_and_slot_release(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        self.owner(action="set", id=a.kid, max_concurrent=1)
        self.assertEqual(a.chat()[0], 200)                                 # slot released after a completed request
        FakeLlama.hold = threading.Event()
        FakeLlama.entered = threading.Event()
        first = {}

        def run_first():
            first["resp"] = a.chat("hold-me")

        t = threading.Thread(target=run_first)
        t.start()
        self.assertTrue(FakeLlama.entered.wait(5), "first request never reached the fake model")
        st, body = a.chat("second")
        self.assertEqual(st, 429)
        self.assertEqual(body["error"]["code"], "concurrency_limit")
        self.assertEqual(a.last_headers.get("retry-after"), "1")
        self.assertEqual(b.chat()[0], 200)                                 # the other phone is unaffected
        FakeLlama.hold.set()
        t.join(5)
        self.assertEqual(first["resp"][0], 200)
        FakeLlama.hold = FakeLlama.entered = None
        self.assertEqual(a.chat()[0], 200)

        FakeLlama.fail_text = "please-fail"
        self.assertEqual(a.chat("please-fail")[0], 500)
        FakeLlama.fail_text = None
        self.assertEqual(a.chat()[0], 200)                                 # slot released after an upstream error
        self.assertEqual(a.call("GET", "/victor/link")[1]["policy"]["max_concurrent"], 1)
        self.assertEqual(a.call("GET", "/victor/link")[1]["usage"]["active"], 0)

    def test_concurrency_refusal_drains_the_request_body(self):
        a = self.pair_phone("Pixel 8")
        self.owner(action="set", id=a.kid, max_concurrent=1)
        FakeLlama.hold = threading.Event()
        FakeLlama.entered = threading.Event()
        t = threading.Thread(target=lambda: a.chat("hold-me"))
        t.start()
        self.assertTrue(FakeLlama.entered.wait(5))
        c = a._conn()
        try:
            body = json.dumps({"model": "victor-local", "messages": [{"role": "user", "content": "hi"}]})
            h = {"Authorization": "Bearer " + a.key, "Content-Type": "application/json"}
            c.request("POST", "/v1/chat/completions", body=body, headers=h)
            r = c.getresponse()
            self.assertEqual((r.status, json.loads(r.read())["error"]["code"]), (429, "concurrency_limit"))
            c.request("GET", "/victor/link", headers=h)
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            json.loads(r.read())
        finally:
            c.close()
            FakeLlama.hold.set()
            t.join(5)
            FakeLlama.hold = FakeLlama.entered = None

    def test_per_device_token_budget_and_window_rollover(self):
        a, b = self.pair_phone("Pixel 8"), self.pair_phone("Galaxy S24")
        clock = {"t": 1_000.0}
        gateway.State.tokens = modellink.TokenBudget(clock=lambda: clock["t"])
        self.owner(action="set", id=a.kid, max_tokens_per_minute=10)
        self.assertEqual(a.chat()[0], 200)                                 # 6 tokens from usage.total_tokens
        self.assertEqual(a.chat()[0], 200)                                 # 12 >= 10 after this request finishes
        st, body = a.chat()
        self.assertEqual(st, 429)
        self.assertEqual(body["error"]["code"], "token_budget")
        self.assertTrue(a.last_headers.get("retry-after"))
        self.assertEqual(b.chat()[0], 200)
        info = a.call("GET", "/victor/link")[1]
        self.assertEqual(info["policy"]["max_tokens_per_minute"], 10)
        self.assertGreaterEqual(info["usage"]["tokens_this_minute"], 12)
        clock["t"] += 61
        self.assertEqual(a.chat()[0], 200)                                 # window rolled over
        self.owner(action="set", id=a.kid, max_tokens_per_minute=None)
        self.assertNotIn("max_tokens_per_minute", a.call("GET", "/victor/link")[1]["policy"])
        self.assertEqual(a.chat()[0], 200)

        self.owner(action="set", id=a.kid, max_tokens_per_minute=8)
        gateway.State.tokens = modellink.TokenBudget(clock=lambda: clock["t"])
        st, streamed = a.call("POST", "/v1/chat/completions",
                              {"model": "victor-local", "stream": True, "max_tokens": 8,
                               "messages": [{"role": "user", "content": "stream-me"}]})
        self.assertEqual(st, 200)
        self.assertIn("PC says: stream-me", streamed.get("raw", ""))
        self.assertEqual(a.chat()[0], 429)                                 # streaming fallback charged max_tokens

    def test_control_center_sets_and_clears_optional_limits(self):
        a = self.pair_phone("Pixel 8")
        self.owner(action="set", id=a.kid, max_concurrent=2, max_tokens_per_minute=100)
        st, j = cc_link.status(StubApp(os.path.join(self.tmp, "data", "models", "qwen.gguf")), {})
        row = {d["name"]: d for d in j["devices"]}["Phone: Pixel 8"]
        self.assertEqual(row["policy"]["max_concurrent"], 2)
        self.assertEqual(row["policy"]["max_tokens_per_minute"], 100)
        self.assertEqual(a.call("GET", "/victor/link")[1]["policy"]["max_concurrent"], 2)
        for bad in (0, -1, True, 1.5, "2"):
            self.assertEqual(cc_link.action(StubApp(None), {"action": "set", "id": a.kid, "max_concurrent": bad})[0], 400, bad)
            self.assertEqual(cc_link.action(StubApp(None), {"action": "set", "id": a.kid, "max_tokens_per_minute": bad})[0], 400, bad)
        self.assertEqual(a.call("GET", "/victor/link")[1]["policy"]["max_concurrent"], 2)
        self.owner(action="set", id=a.kid, max_concurrent=None, max_tokens_per_minute="")
        policy = a.call("GET", "/victor/link")[1]["policy"]
        self.assertNotIn("max_concurrent", policy)
        self.assertNotIn("max_tokens_per_minute", policy)
        with open(os.path.join(LIB, "web", "ext", "link.html")) as f:
            html = f.read()
        with open(os.path.join(LIB, "web", "ext", "link.js")) as f:
            js = f.read()
        self.assertIn('id="lkConc"', html)
        self.assertIn('id="lkTok"', html)
        self.assertIn("max_concurrent", js)
        self.assertIn("max_tokens_per_minute", js)
        self.assertNotIn("background:#fff", html.lower())
        self.assertNotIn("background:white", html.lower())


class ConcurrencyGateGraceTest(unittest.TestCase):
    """The gateway releases a slot after the response has been sent, so a phone's next request can arrive first."""

    def test_a_slot_released_within_the_grace_wait_is_taken(self):
        gate = modellink.ConcurrencyGate()
        self.assertTrue(gate.acquire("k", 1))
        timer = threading.Timer(0.1, gate.release, args=("k",))
        timer.start()
        try:
            self.assertTrue(gate.acquire("k", 1, wait=2.0))
        finally:
            timer.join()
        self.assertEqual(gate.count("k"), 1)

    def test_a_full_gate_still_refuses_and_never_exceeds_the_limit(self):
        gate = modellink.ConcurrencyGate()
        self.assertTrue(gate.acquire("k", 1))
        self.assertFalse(gate.acquire("k", 1))                  # no wait: refused at once, as before
        self.assertFalse(gate.acquire("k", 1, wait=0.2))        # nothing released within the wait
        self.assertTrue(gate.acquire("other", 1))               # other phones are unaffected
        self.assertEqual((gate.count("k"), gate.count("other")), (1, 1))


if __name__ == "__main__":
    unittest.main()
