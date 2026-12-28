"""Simulated phone for Phone Boost tests: a paired fleet phone (continuity_simphones) that also runs a small
OpenAI-compatible model server, like llama.cpp server on a phone. HTTPS with a self-signed certificate by default.

Not a phone: it proves the Control Center side, not Android, and says nothing about speed.

  phone_boost_simphone.py pair NAME [NAME...]          enroll simulated phones (see continuity_simphones.py)
  phone_boost_simphone.py serve [--http] [--port N] [--key K] [--model M]
        prints {"port", "pin_sha256", "model"} and serves until killed; SIGUSR1 toggles "unreachable" (refuses requests)
"""
import hashlib
import json
import os
import signal
import ssl
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

STATE = {"down": False, "key": None, "model": "sim-phone-small-q4", "requests": 0}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _auth_ok(self):
        return not STATE["key"] or self.headers.get("Authorization") == "Bearer " + STATE["key"]

    def do_GET(self):
        if STATE["down"]:
            self.close_connection = True
            return
        if not self._auth_ok():
            return self._send(401, {"error": "bad key"})
        if self.path == "/v1/models":
            return self._send(200, {"object": "list", "data": [{"id": STATE["model"], "object": "model"}]})
        if self.path == "/health":
            return self._send(200, {"status": "ok"})
        self._send(404, {"error": "not found"})

    def do_POST(self):
        if STATE["down"]:
            self.close_connection = True
            return
        if not self._auth_ok():
            return self._send(401, {"error": "bad key"})
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        if self.path != "/v1/chat/completions":
            return self._send(404, {"error": "not found"})
        if body.get("model") != STATE["model"]:
            return self._send(404, {"error": "model not found"})
        prompt = (body.get("messages") or [{}])[-1].get("content", "")
        STATE["requests"] += 1
        self._send(200, {"model": STATE["model"], "choices": [{"index": 0, "message": {
            "role": "assistant", "content": "sim-phone answer to: " + prompt}}]})


def serve(argv):
    use_tls = "--http" not in argv
    port = int(argv[argv.index("--port") + 1]) if "--port" in argv else 0
    STATE["key"] = argv[argv.index("--key") + 1] if "--key" in argv else None
    if "--model" in argv:
        STATE["model"] = argv[argv.index("--model") + 1]
    srv = ThreadingHTTPServer(("127.0.0.1", port), H)
    pin = None
    if use_tls:
        d = tempfile.mkdtemp()
        subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes",
                        "-keyout", d + "/k.pem", "-out", d + "/c.pem", "-days", "2", "-subj", "/CN=sim-phone"],
                       check=True, capture_output=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(d + "/c.pem", d + "/k.pem")
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        der = ssl.PEM_cert_to_DER_cert(Path(d + "/c.pem").read_text())
        pin = hashlib.sha256(der).hexdigest()

    def toggle(*_):
        STATE["down"] = not STATE["down"]
    signal.signal(signal.SIGUSR1, toggle)
    print(json.dumps({"port": srv.server_port, "pin_sha256": pin, "model": STATE["model"]}), flush=True)
    srv.serve_forever()


def main(argv):
    if argv and argv[0] == "serve":
        serve(argv[1:])
        return 0
    import continuity_simphones  # needs VICTOR_SIMPHONE_STATE
    return continuity_simphones.main(argv)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
