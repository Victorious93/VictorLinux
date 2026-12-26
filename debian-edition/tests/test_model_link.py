"""Debian gateway Model Link: named keys, contract v1, transport, drain. Simulated clients only.

unittest so debian-iso.yml discovery runs this file. validate.yml lists test_node_gateway.py, which
imports these cases so the same suite runs there without editing workflows.
"""
import hashlib
import http.client
import io
import json
import os
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

LIB = os.path.join(os.path.dirname(__file__), "..", "config", "includes.chroot_after_packages",
                   "usr", "local", "lib", "victorlinux")
ARCH = os.path.join(os.path.dirname(__file__), "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)
sys.path.insert(0, ARCH)

from victorlib import common, gateway, linkkeys, modellink, nodeinfo  # noqa: E402
from victorlib.common import VictorError  # noqa: E402
from victorlib.ctl_ext import link as link_cli  # noqa: E402
import nodestatus  # noqa: E402

LEGACY = "debian-legacy-key-1234567890"
UPSTREAM = "UPSTREAM-SECRET"
LOADED = "model.gguf"
OTHER = "other.gguf"


class Upstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    seen_auth = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _handle(self):
        Upstream.seen_auth.append(self.headers.get("Authorization"))
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            body = json.loads(raw or b"{}")
        except ValueError:
            body = {}
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        if self.headers.get("Authorization") != "Bearer " + UPSTREAM:
            return self._send(401, {"error": "bad upstream key"})
        if self.path == "/v1/chat/completions":
            last = (body.get("messages") or [{}])[-1].get("content", "")
            return self._send(200, {"choices": [{"message": {"content": "PC says: " + last}}]})
        if self.path == "/props":
            return self._send(200, {"model_path": "/secret/place/model.gguf"})
        if self.path in ("/v1/models", "/models"):
            return self._send(200, {"object": "list", "data": [{"id": "victor-local"}]})
        return self._send(404, {"error": "nope"})

    do_GET = do_POST = _handle


class Server(HTTPServer):
    allow_reuse_address = True


def serving(handler):
    server = Server(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


class AddrHandler(gateway.Handler):
    fake_ip = None

    def setup(self):
        super().setup()
        if AddrHandler.fake_ip:
            self.client_address = (AddrHandler.fake_ip, self.client_address[1])


class DebianModelLink(unittest.TestCase):
    tls = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        run = os.path.join(self.tmp.name, "run")
        data = os.path.join(run, "data")
        os.makedirs(os.path.join(data, "models"))
        os.makedirs(os.path.join(data, "secrets"))
        os.makedirs(os.path.join(data, "config"))
        for name in (LOADED, OTHER):
            with open(os.path.join(data, "models", name), "wb") as f:
                f.write(b"GGUF")
        with open(os.path.join(data, "secrets", "api.key"), "w") as f:
            f.write(LEGACY)
        root = os.path.join(run, "root")
        os.symlink(data, root)
        self._saved = {
            "RUN": common.RUN, "ROOT_LINK": common.ROOT_LINK, "DATA_MP": common.DATA_MP,
            "node_RUN": nodeinfo.RUN, "health_ok": nodestatus.health_ok, "cfg": gateway.Handler.cfg,
            "victor_run": os.environ.get("VICTOR_RUN"), "limiter": gateway.State.limiter,
            "cache": dict(gateway.State.store_cache), "modellink_run": modellink.RUN,
        }
        os.environ["VICTOR_RUN"] = run
        common.RUN = run
        common.ROOT_LINK = root
        common.DATA_MP = data
        nodeinfo.RUN = run
        modellink.RUN = run
        with open(os.path.join(run, "llama.runtime.json"), "w") as f:
            json.dump({"running": True, "model": LOADED,
                       "backend": {"backend": "cpu", "accelerated": False}}, f)
        nodestatus.health_ok = lambda port, timeout=2: True
        Upstream.seen_auth = []
        self.up, self.up_thread = serving(Upstream)
        gateway.State.limiter = linkkeys.RateLimiter()
        gateway.State.store_cache = {"mtime": None, "sec": None}
        AddrHandler.fake_ip = None
        AddrHandler.cfg = {
            "require_auth": True, "api_key": LEGACY, "upstream_port": self.up.server_port,
            "upstream_key": UPSTREAM, "max_body": 1 << 20, "tls": self.tls, "bind": "127.0.0.1",
            "model_path": LOADED,
        }
        gateway.Handler.cfg = AddrHandler.cfg
        self._tls_files = None
        handler = AddrHandler
        self.gw = Server(("127.0.0.1", 0), handler)
        if self.tls:
            self._enable_tls()
        self.gw_thread = threading.Thread(target=self.gw.serve_forever, daemon=True)
        self.gw_thread.start()
        self.port = self.gw.server_port
        self.legacy = {"Authorization": "Bearer " + LEGACY}
        self.log = io.StringIO()
        self._stderr = sys.stderr
        sys.stderr = self.log

    def _enable_tls(self):
        tls = os.path.join(self.tmp.name, "tls")
        os.makedirs(tls)
        cert, key = os.path.join(tls, "cert.pem"), os.path.join(tls, "key.pem")
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
                        "-nodes", "-keyout", key, "-out", cert, "-days", "2", "-subj", "/CN=victorlinux"],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        gateway.tls_per_connection(self.gw, ctx)
        with open(cert) as f:
            self.fp = hashlib.sha256(ssl.PEM_cert_to_DER_cert(f.read())).hexdigest()
        self._tls_files = (cert, key)

    def tearDown(self):
        sys.stderr = self._stderr
        self.gw.shutdown(); self.gw.server_close(); self.gw_thread.join()
        self.up.shutdown(); self.up.server_close(); self.up_thread.join()
        common.RUN = self._saved["RUN"]
        common.ROOT_LINK = self._saved["ROOT_LINK"]
        common.DATA_MP = self._saved["DATA_MP"]
        nodeinfo.RUN = self._saved["node_RUN"]
        nodestatus.health_ok = self._saved["health_ok"]
        gateway.Handler.cfg = self._saved["cfg"]
        gateway.State.limiter = self._saved["limiter"]
        gateway.State.store_cache = self._saved["cache"]
        modellink.RUN = self._saved["modellink_run"]
        AddrHandler.fake_ip = None
        if self._saved["victor_run"] is None:
            os.environ.pop("VICTOR_RUN", None)
        else:
            os.environ["VICTOR_RUN"] = self._saved["victor_run"]
        self.tmp.cleanup()

    def conn(self):
        if self.tls:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE
            c = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=5)
            c.connect()
            got = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
            self.assertEqual(got, self.fp)
            return c
        return http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)

    def call(self, method, path, body=None, headers=None, conn=None):
        own = conn is None
        c = conn or self.conn()
        try:
            payload = json.dumps(body) if body is not None else None
            h = dict(headers or {})
            if payload is not None:
                h.setdefault("Content-Type", "application/json")
            c.request(method, path, body=payload, headers=h)
            response = c.getresponse()
            raw = response.read()
            try:
                parsed = json.loads(raw) if raw else {}
            except ValueError:
                parsed = {"raw": raw.decode("utf-8", "replace")}
            return response.status, parsed, dict(response.getheaders())
        finally:
            if own:
                c.close()

    def mint(self, name="Phone: Pixel 8", models="*", scope="private", rpm=60, linked=True):
        sec = linkkeys.load_store()
        link = dict(modellink.LINK_DEFAULT) if linked else None
        key, pub = linkkeys.create(sec, name, rpm=rpm, link=link)
        if linked:
            modellink.set_policy(sec, pub["id"], models=models, scope=scope, rpm=rpm)
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        return key, pub

    def auth(self, key):
        return {"Authorization": "Bearer " + key}

    def chat_body(self, model="victor-local"):
        return {"model": model, "messages": [{"role": "user", "content": "hi"}]}

    def err(self, parsed):
        error = parsed.get("error") if isinstance(parsed, dict) else None
        return error.get("code") if isinstance(error, dict) else None

    def test_legacy_token_and_get_node_stay_compatible(self):
        self.assertEqual(self.call("GET", "/node")[0], 401)
        self.assertEqual(self.call("GET", "/node", headers={"Authorization": "Bearer wrong"})[0], 401)
        for method in ("POST", "PUT", "DELETE"):
            self.assertEqual(self.call(method, "/node", {}, self.legacy)[0], 405)
        status, body, _ = self.call("GET", "/node", headers=self.legacy)
        self.assertEqual(status, 200)
        self.assertEqual(body["contract"], "victorlinux_node_v1")
        self.assertEqual(body["protocol"], {"major": 1, "minor": 0})
        self.assertEqual(self.call("GET", "/props", headers=self.legacy)[0], 200)
        self.assertEqual(self.call("GET", "/health")[0], 200)
        dumped = json.dumps(body)
        self.assertNotIn(LEGACY, dumped)
        self.assertNotIn(UPSTREAM, dumped)

    def test_named_key_auth_and_victor_link_contract(self):
        key, pub = self.mint()
        self.assertEqual(self.call("GET", "/victor/link", headers=self.auth("victor-nope"))[0], 401)
        status, info, _ = self.call("GET", "/victor/link", headers=self.auth(key))
        self.assertEqual(status, 200)
        self.assertEqual(info["v"], 1)
        self.assertEqual(info["device"], {"key_id": pub["id"], "name": "Phone: Pixel 8"})
        self.assertEqual(info["policy"], {"models": "*", "scope": "private", "rpm": 60, "paused": False})
        self.assertEqual(info["loaded_model"], {"name": LOADED, "allowed": True, "id": "victor-local"})
        self.assertEqual(info["transport"], {"tls": self.tls, "from": "loopback"})
        self.assertIn("/victor/link", info["endpoints"])
        self.assertNotIn(key, json.dumps(info))
        status, chat, _ = self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(key))
        self.assertEqual(status, 200)
        self.assertEqual(chat["choices"][0]["message"]["content"], "PC says: hi")
        self.assertNotIn("Bearer " + key, Upstream.seen_auth)
        store = open(linkkeys.store_path()).read()
        self.assertNotIn(key, store)
        self.assertNotIn(key, self.log.getvalue())
        self.assertNotIn(LEGACY, self.log.getvalue())

    def test_model_allowlist_pause_resume_revoke_and_rate_limit(self):
        a, pa = self.mint("Phone: A", models=[OTHER])
        b, pb = self.mint("Phone: B")
        status, body, _ = self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(a))
        self.assertEqual((status, self.err(body)), (403, "model_not_allowed"))
        self.assertEqual(self.call("GET", "/v1/models", headers=self.auth(a))[1]["data"], [])
        status, body, _ = self.call("POST", "/v1/chat/completions", self.chat_body(OTHER), self.auth(a))
        self.assertEqual((status, self.err(body)), (409, "model_not_loaded"))
        self.assertEqual(self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(b))[0], 200)
        sec = linkkeys.load_store()
        modellink.set_policy(sec, pa["id"], paused=True)
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        status, body, _ = self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(a))
        self.assertEqual((status, self.err(body)), (403, "device_paused"))
        self.assertEqual(self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(b))[0], 200)
        modellink.set_policy(sec, pa["id"], paused=False, models="*")
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        self.assertEqual(self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(a))[0], 200)
        modellink.set_policy(sec, pb["id"], rpm=2)
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        gateway.State.limiter = linkkeys.RateLimiter()
        codes = [self.call("GET", "/victor/link", headers=self.auth(b))[0] for _ in range(3)]
        self.assertEqual(codes, [200, 200, 429])
        linkkeys.revoke(sec, pa["id"])
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        self.assertEqual(self.call("GET", "/victor/link", headers=self.auth(a))[0], 401)
        self.assertEqual(self.call("GET", "/node", headers=self.legacy)[0], 200)

    def test_linked_devices_are_inference_only_legacy_is_not(self):
        key, _ = self.mint()
        for path in ("/props", "/slots", "/metrics", "/tokenize"):
            status, body, _ = self.call("GET", path, headers=self.auth(key))
            self.assertEqual((status, self.err(body)), (404, "not_linked_path"), path)
        self.assertEqual(self.call("GET", "/props", headers=self.legacy)[0], 200)
        self.assertEqual(self.call("GET", "/node", headers=self.auth(key))[0], 200)

    def test_mesh_scope_and_transport_rules(self):
        key, pub = self.mint()
        pol = modellink.default_policy()
        denial = lambda ip, tls: (modellink.denial(pol, ip, tls, "POST", "/v1/chat/completions") or (0, None))[1]
        self.assertIsNone(denial("100.101.2.3", False))
        self.assertIsNone(denial("fd7a:115c:a1e0::5", False))
        self.assertEqual(denial("192.168.1.20", False), "encryption_required")
        self.assertIsNone(denial("192.168.1.20", True))
        self.assertIsNone(denial("127.0.0.1", False))
        for public in ("8.8.8.8", "2001:4860:4860::8888", "not-an-ip"):
            self.assertEqual(denial(public, True), "public_address", public)
        AddrHandler.fake_ip = "192.168.1.20"
        status, body, _ = self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(key))
        if self.tls:
            self.assertEqual(status, 200)
        else:
            self.assertEqual((status, self.err(body)), (403, "encryption_required"))
        self.assertEqual(self.call("GET", "/node", headers=self.legacy)[0], 200)
        AddrHandler.fake_ip = "8.8.8.8"
        status, body, _ = self.call("GET", "/victor/link", headers=self.auth(key))
        self.assertEqual((status, self.err(body)), (403, "public_address"))
        AddrHandler.fake_ip = "100.64.1.9"
        self.assertEqual(self.call("GET", "/victor/link", headers=self.auth(key))[0], 200)
        sec = linkkeys.load_store()
        modellink.set_policy(sec, pub["id"], scope="mesh")
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        AddrHandler.fake_ip = None
        status, body, _ = self.call("GET", "/victor/link", headers=self.auth(key))
        self.assertEqual((status, self.err(body)), (403, "mesh_only"))
        AddrHandler.fake_ip = "100.64.1.9"
        self.assertEqual(self.call("GET", "/victor/link", headers=self.auth(key))[0], 200)

    def test_early_refusal_drains_body_on_keepalive(self):
        key, pub = self.mint()
        sec = linkkeys.load_store()
        modellink.set_policy(sec, pub["id"], paused=True)
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        c = self.conn()
        try:
            body = json.dumps(self.chat_body())
            headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json"}
            c.request("POST", "/v1/chat/completions", body=body, headers=headers)
            r = c.getresponse()
            self.assertEqual((r.status, json.loads(r.read())["error"]["code"]), (403, "device_paused"))
            c.request("GET", "/victor/link", headers=headers)
            r = c.getresponse()
            self.assertEqual(r.status, 403)
            self.assertEqual(json.loads(r.read())["error"]["code"], "device_paused")
        finally:
            c.close()
        c = self.conn()
        try:
            body = json.dumps(self.chat_body())
            c.request("POST", "/v1/chat/completions", body=body, headers={"Content-Type": "application/json"})
            r = c.getresponse()
            self.assertEqual(r.status, 401)
            r.read()
            c.request("GET", "/node", headers=self.legacy)
            r = c.getresponse()
            self.assertEqual(r.status, 200)
            self.assertEqual(json.loads(r.read())["contract"], "victorlinux_node_v1")
        finally:
            c.close()

    def test_pairing_mints_a_linked_key_and_admin_stays_off_the_gateway(self):
        sec = linkkeys.load_store()
        token, _ = linkkeys.start_pairing(sec)
        linkkeys.save_store(sec)
        gateway.State.store_cache["mtime"] = None
        status, body, _ = self.call("POST", "/victor/pair", {"v": 1, "t": token, "device": "Pixel 8"})
        self.assertEqual(status, 200)
        key = body["api_key"]
        self.assertTrue(key.startswith("victor-"))
        status, info, _ = self.call("GET", "/victor/link", headers=self.auth(key))
        self.assertEqual(status, 200)
        self.assertEqual(info["device"]["name"], "Phone: Pixel 8")
        self.assertEqual(self.call("POST", "/victor/pair", {"v": 1, "t": token, "device": "Pixel 8"})[0], 403)
        self.assertNotIn(key, open(linkkeys.store_path()).read())
        self.assertNotIn(token, self.log.getvalue())
        self.assertNotIn(key, self.log.getvalue())
        status, _, _ = self.call("POST", "/victor/link", {"paused": True}, self.auth(key))
        self.assertEqual(status, 404)

    def test_default_off_loopback_needs_no_key(self):
        AddrHandler.cfg = dict(AddrHandler.cfg, require_auth=False, api_key="")
        gateway.Handler.cfg = AddrHandler.cfg
        self.assertEqual(self.call("GET", "/props")[0], 200)
        self.assertEqual(self.call("GET", "/health")[0], 200)


class DebianModelLinkTLS(DebianModelLink):
    tls = True

    def test_https_lan_is_accepted_for_linked_devices(self):
        key, _ = self.mint()
        AddrHandler.fake_ip = "192.168.1.20"
        status, info, _ = self.call("GET", "/victor/link", headers=self.auth(key))
        self.assertEqual(status, 200)
        self.assertEqual(info["transport"], {"tls": True, "from": "private"})
        self.assertEqual(self.call("POST", "/v1/chat/completions", self.chat_body(), self.auth(key))[0], 200)


class DebianModelLinkTransportUnit(unittest.TestCase):
    def test_classify_and_denial_match_arch_contract(self):
        self.assertEqual(modellink.classify("127.0.0.1"), "loopback")
        self.assertEqual(modellink.classify("100.64.0.9"), "mesh")
        self.assertEqual(modellink.classify("192.168.0.5"), "private")
        self.assertEqual(modellink.classify("1.1.1.1"), "public")
        mesh = dict(modellink.default_policy(), scope="mesh")
        self.assertEqual(modellink.denial(mesh, "192.168.1.20", True, "POST", "/v1/chat/completions")[1], "mesh_only")
        self.assertIsNone(modellink.denial(mesh, "100.70.0.1", False, "POST", "/v1/chat/completions"))


class DebianLinkedDevicesAdmin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        run = os.path.join(self.tmp.name, "run")
        data = os.path.join(run, "data")
        os.makedirs(os.path.join(data, "secrets"))
        root = os.path.join(run, "root")
        os.symlink(data, root)
        self._saved = {
            "RUN": common.RUN, "ROOT_LINK": common.ROOT_LINK, "DATA_MP": common.DATA_MP,
            "victor_run": os.environ.get("VICTOR_RUN"),
        }
        os.environ["VICTOR_RUN"] = run
        common.RUN = run
        common.ROOT_LINK = root
        common.DATA_MP = data
        self.data = data

    def tearDown(self):
        common.RUN = self._saved["RUN"]
        common.ROOT_LINK = self._saved["ROOT_LINK"]
        common.DATA_MP = self._saved["DATA_MP"]
        if self._saved["victor_run"] is None:
            os.environ.pop("VICTOR_RUN", None)
        else:
            os.environ["VICTOR_RUN"] = self._saved["victor_run"]
        self.tmp.cleanup()

    def ns(self, **kw):
        values = dict(cmd="list", name="", rpm=60, models="*", scope="private", unlinked=False, id="")
        values.update(kw)
        return types.SimpleNamespace(**values)

    def test_list_includes_policy_and_never_hashes_or_raw_keys(self):
        created = link_cli.handle(self.ns(cmd="create", name="Pixel", models="model.gguf", scope="mesh", rpm=30))
        key = created["api_key"]
        self.assertTrue(key.startswith("victor-"))
        listed = link_cli.handle(self.ns(cmd="list"))
        dumped = json.dumps(listed)
        self.assertNotIn(key, dumped)
        self.assertNotIn(linkkeys.sha(key), dumped)
        self.assertEqual(len(listed["devices"]), 1)
        row = listed["devices"][0]
        self.assertEqual(row["name"], "Pixel")
        self.assertEqual(row["id"], created["created"]["id"])
        self.assertEqual(row["models"], ["model.gguf"])
        self.assertEqual(row["scope"], "mesh")
        self.assertEqual(row["rpm"], 30)
        self.assertEqual(row["status"], "active")
        self.assertFalse(row["paused"])
        with open(linkkeys.store_path()) as fh:
            store = fh.read()
        self.assertNotIn(key, store)
        self.assertIn(linkkeys.sha(key), store)

    def test_set_pause_resume_revoke_and_invalid_policy(self):
        created = link_cli.handle(self.ns(cmd="create", name="Tablet", models="*", scope="private", rpm=60))
        kid = created["created"]["id"]
        link_cli.handle(self.ns(cmd="set", id=kid, models="other.gguf", scope="mesh", rpm=12))
        row = link_cli.handle(self.ns(cmd="list"))["devices"][0]
        self.assertEqual((row["models"], row["scope"], row["rpm"]), (["other.gguf"], "mesh", 12))
        link_cli.handle(self.ns(cmd="pause", id=kid))
        self.assertEqual(link_cli.handle(self.ns(cmd="list"))["devices"][0]["status"], "paused")
        link_cli.handle(self.ns(cmd="resume", id=kid))
        self.assertEqual(link_cli.handle(self.ns(cmd="list"))["devices"][0]["status"], "active")
        with self.assertRaises(VictorError):
            link_cli.handle(self.ns(cmd="set", id=kid, models="not-a-model", scope="private", rpm=12))
        with self.assertRaises(VictorError):
            link_cli.handle(self.ns(cmd="create", name="bad/name"))
        link_cli.handle(self.ns(cmd="revoke", id=kid))
        self.assertEqual(link_cli.handle(self.ns(cmd="list"))["devices"], [])
        with self.assertRaises(VictorError):
            link_cli.handle(self.ns(cmd="revoke", id=kid))

    def test_devices_helper_skips_unlinked_named_keys(self):
        sec = linkkeys.empty_store()
        key, pub = linkkeys.create(sec, "plain", rpm=0, link=None)
        self.assertEqual(modellink.devices(sec), [])
        linkkeys.create(sec, "Phone: A", rpm=60, link=dict(modellink.LINK_DEFAULT))
        rows = modellink.devices(sec)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["name"], "Phone: A")
        self.assertNotIn(key, json.dumps(rows))
        self.assertNotIn(pub["id"], [r["id"] for r in rows])
