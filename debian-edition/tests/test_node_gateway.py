"""GET /node (victorlinux_node_v1) on the Debian inference gateway.

Uses unittest only: the Debian ISO workflow runs `python3 -I -m unittest discover`.
"""
import http.client
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

LIB = os.path.join(os.path.dirname(__file__), "..", "config", "includes.chroot_after_packages",
                   "usr", "local", "lib", "victorlinux")
ARCH = os.path.join(os.path.dirname(__file__), "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)
sys.path.insert(0, ARCH)

from victorlib import common, gateway, nodeinfo  # noqa: E402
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
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
    try:
        conn.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers or {})
        response = conn.getresponse()
        return response.status, response.read()
    finally:
        conn.close()


class DebianNodeGateway(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        run = os.path.join(self.tmp.name, "run")
        data = os.path.join(run, "data")
        os.makedirs(os.path.join(data, "models"))
        os.makedirs(os.path.join(data, "secrets"))
        os.makedirs(os.path.join(data, "config"))
        with open(os.path.join(data, "models", "model.gguf"), "wb") as f:
            f.write(b"GGUF")
        with open(os.path.join(data, "secrets", "api.key"), "w") as f:
            f.write(KEY)
        root = os.path.join(run, "root")
        os.symlink(data, root)
        self._saved = {
            "RUN": common.RUN, "ROOT_LINK": common.ROOT_LINK, "DATA_MP": common.DATA_MP,
            "node_RUN": nodeinfo.RUN, "health_ok": nodestatus.health_ok, "cfg": gateway.Handler.cfg,
            "victor_run": os.environ.get("VICTOR_RUN"),
        }
        os.environ["VICTOR_RUN"] = run
        common.RUN = run
        common.ROOT_LINK = root
        common.DATA_MP = data
        nodeinfo.RUN = run
        with open(os.path.join(run, "llama.runtime.json"), "w") as f:
            json.dump({"running": True, "model": "model.gguf",
                       "backend": {"backend": "cpu", "accelerated": False}}, f)
        Upstream.healthy = True
        nodestatus.health_ok = lambda port, timeout=2: Upstream.healthy and port != 1
        self.up, self.up_thread = serving(Upstream)
        gateway.Handler.cfg = {
            "require_auth": True, "api_key": KEY, "upstream_port": self.up.server_port,
            "upstream_key": "UPSTREAM-SECRET", "max_body": 1024, "tls": False,
        }
        self.gw, self.gw_thread = serving(gateway.Handler)
        self.port = self.gw.server_port
        self.ok = {"Authorization": "Bearer " + KEY}

    def tearDown(self):
        self.gw.shutdown(); self.gw.server_close(); self.gw_thread.join()
        self.up.shutdown(); self.up.server_close(); self.up_thread.join()
        common.RUN = self._saved["RUN"]
        common.ROOT_LINK = self._saved["ROOT_LINK"]
        common.DATA_MP = self._saved["DATA_MP"]
        nodeinfo.RUN = self._saved["node_RUN"]
        nodestatus.health_ok = self._saved["health_ok"]
        gateway.Handler.cfg = self._saved["cfg"]
        if self._saved["victor_run"] is None:
            os.environ.pop("VICTOR_RUN", None)
        else:
            os.environ["VICTOR_RUN"] = self._saved["victor_run"]
        self.tmp.cleanup()

    def _assert_schema(self, body):
        self.assertEqual(body["contract"], "victorlinux_node_v1")
        self.assertEqual(body["protocol"], {"major": 1, "minor": 0})
        self.assertEqual(set(body["services"]), {"llm", "tts", "embeddings"})
        self.assertEqual(body["services"]["llm"]["approved_count"], len(body["services"]["llm"]["approved_models"]))
        self.assertEqual(body["services"]["tts"]["consented_voices"], 0)
        self.assertIs(body["services"]["embeddings"]["enabled"], False)

    def test_auth_methods_schema_privacy(self):
        self.assertEqual(request(self.port, "GET", "/node")[0], 401)
        self.assertEqual(request(self.port, "GET", "/node", headers={"Authorization": "Bearer wrong"})[0], 401)
        for method in ("POST", "PUT", "DELETE"):
            self.assertEqual(request(self.port, method, "/node", {}, self.ok)[0], 405)
        status, raw = request(self.port, "GET", "/node", headers=self.ok)
        self.assertEqual(status, 200)
        body = json.loads(raw)
        self._assert_schema(body)
        text = raw.decode()
        for leak in (SECRET_PATH, "/secret/place", "UPSTREAM-SECRET", KEY, os.sep + "secret"):
            self.assertNotIn(leak, text)
        self.assertEqual(body["services"]["llm"]["default_model"], "model.gguf")
        self.assertNotIn("/", json.dumps(body).replace("victorlinux_node_v1", ""))

    def test_llama_server_down(self):
        Upstream.healthy = False
        nodestatus.health_ok = lambda port, timeout=2: False
        status, raw = request(self.port, "GET", "/node", headers=self.ok)
        self.assertEqual(status, 200)
        llm = json.loads(raw)["services"]["llm"]
        self.assertIs(llm["reachable"], False)
        self.assertIs(llm["ready"], False)


class DebianIsoImport(unittest.TestCase):
    def test_gateway_imports_without_arch_modules(self):
        """The live ISO ships nodestatus.py beside victorlib, without Arch companion/modellink/voice."""
        with tempfile.TemporaryDirectory() as tmp:
            lib = os.path.join(tmp, "victorlinux")
            os.makedirs(lib)
            shutil.copytree(os.path.join(LIB, "victorlib"), os.path.join(lib, "victorlib"))
            shutil.copy(os.path.join(ARCH, "nodestatus.py"), os.path.join(lib, "nodestatus.py"))
            proc = subprocess.run(
                [sys.executable, "-c",
                 "import sys; sys.path.insert(0, %r); "
                 "import nodestatus, victorlib.gateway, victorlib.nodeinfo; "
                 "assert nodestatus.CONTRACT == 'victorlinux_node_v1'" % lib],
                capture_output=True, text=True, timeout=10)
            self.assertEqual(proc.returncode, 0, proc.stderr)
            self.assertFalse(os.path.exists(os.path.join(lib, "companion.py")))
            self.assertFalse(os.path.exists(os.path.join(lib, "modellink.py")))
            self.assertFalse(os.path.exists(os.path.join(lib, "voice.py")))
            self.assertTrue(os.path.exists(os.path.join(lib, "victorlib", "modellink.py")))
            self.assertTrue(os.path.exists(os.path.join(lib, "victorlib", "linkkeys.py")))


# validate.yml lists this file explicitly; import Model Link cases so they run without workflow edits.
import test_model_link as _model_link  # noqa: E402,F401
DebianModelLink = _model_link.DebianModelLink
DebianModelLinkTLS = _model_link.DebianModelLinkTLS
DebianModelLinkTransportUnit = _model_link.DebianModelLinkTransportUnit
