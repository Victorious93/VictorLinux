#!/usr/bin/env python3
"""Debian inference gateway: fronts llama-server and serves GET /node.

llama-server stays on 127.0.0.1 with a private key. This process owns the
owner-chosen bind address, optional TLS, the remote Bearer key, and the
read-only victorlinux_node_v1 report. Remote access stays off until the owner
enables it. There is no tool execution, file access or shell on this port.
"""
import argparse
import hmac
import http.client
import http.server
import json
import os
import socketserver
import ssl
import sys

from . import llama
from . import nodeinfo

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length", "authorization"}
UPSTREAM_PORT = 18081


def tls_per_connection(server, ctx, handshake_timeout=15):
    def get_request():
        conn, addr = server.socket.accept()
        conn.settimeout(handshake_timeout)
        return conn, addr

    orig_finish = server.finish_request

    def finish_request(request, client_address):
        try:
            tls = ctx.wrap_socket(request, server_side=True)
        except (OSError, ValueError):
            return
        try:
            tls.settimeout(None)
            orig_finish(tls, client_address)
        finally:
            try:
                tls.close()
            except OSError:
                pass

    orig_error = server.handle_error

    def handle_error(request, client_address):
        if isinstance(sys.exc_info()[1], OSError):
            return
        orig_error(request, client_address)

    server.get_request = get_request
    server.finish_request = finish_request
    server.handle_error = handle_error
    return server


def content_length(headers, limit=None):
    raw = (headers.get("Content-Length") or "0").strip()
    if not raw.isascii() or not raw.isdigit():
        raise ValueError("bad Content-Length")
    n = int(raw)
    if limit is not None and n > limit:
        raise ValueError("request body too large")
    return n


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "VictorGateway"
    timeout = 120
    cfg = None

    def log_message(self, fmt, *a):
        sys.stderr.write("%s %s\n" % (self.client_address[0], fmt % a))

    def _json(self, code, obj, extra=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _presented_key(self):
        header = self.headers.get("Authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def _authed(self):
        cfg = self.cfg
        if not cfg.get("require_auth"):
            return True
        expected = cfg.get("api_key") or ""
        presented = self._presented_key()
        if not expected or not presented:
            return False
        return hmac.compare_digest(presented, expected)

    def _route(self):
        path = self.path.split("?", 1)[0]
        if path == "/health" and self.command == "GET":
            return self._proxy()
        if path == "/node":
            if not self._authed():
                return self._json(401, {"error": {"message": "Missing or invalid API key. Send 'Authorization: Bearer <key>'.",
                                                  "type": "authentication_error"}},
                                  {"WWW-Authenticate": 'Bearer realm="victor"'})
            if self.command != "GET":
                return self._json(405, {"error": {"message": "read-only endpoint"}}, {"Allow": "GET"})
            return self._json(200, nodeinfo.report(self.cfg["upstream_port"]))
        if not self._authed():
            return self._json(401, {"error": {"message": "Missing or invalid API key. Send 'Authorization: Bearer <key>'.",
                                              "type": "authentication_error"}},
                              {"WWW-Authenticate": 'Bearer realm="victor"'})
        return self._proxy()

    def _proxy(self):
        try:
            n = content_length(self.headers, self.cfg.get("max_body", 64 << 20))
        except ValueError as e:
            return self._json(413 if "large" in str(e) else 400, {"error": {"message": str(e)}})
        body = self.rfile.read(n) if n else None
        headers = {k: v for k, v in self.headers.items() if k.lower() not in HOP}
        if self.cfg.get("upstream_key"):
            headers["Authorization"] = "Bearer " + self.cfg["upstream_key"]
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.cfg["upstream_port"], timeout=600)
            conn.request(self.command, self.path, body=body, headers=headers)
            resp = conn.getresponse()
        except OSError:
            return self._json(503, {"error": {"message": "No model is loaded. Start the inference server from the "
                                                         "VictorLinux Control Center.",
                                              "type": "server_unavailable"}})
        self.send_response(resp.status)
        for k, v in resp.getheaders():
            if k.lower() not in HOP:
                self.send_header(k, v)
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True
        try:
            while True:
                chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
                if not chunk:
                    break
                self.wfile.write(b"%x\r\n%s\r\n" % (len(chunk), chunk))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            conn.close()

    do_GET = do_POST = do_OPTIONS = do_DELETE = do_PUT = do_PATCH = _route


class Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def build_config(args):
    c = llama.load_config()
    bind = args.bind or c["bind"]
    port = args.port or int(c["port"])
    remote = bool(c["remote"]["enabled"]) or bind not in ("127.0.0.1", "::1", "localhost")
    api_key = ""
    if remote:
        try:
            with open(llama.key_path()) as f:
                api_key = f.read().strip()
        except OSError:
            api_key = ""
        if not api_key:
            raise SystemExit("Refusing to start: remote access needs an API key.")
    upstream_key = ""
    try:
        with open(llama.upstream_key_path()) as f:
            upstream_key = f.read().strip()
    except (OSError, AttributeError):
        upstream_key = ""
    tls = bool(c["remote"]["enabled"] and c["remote"]["tls"])
    return {
        "bind": bind, "port": port, "tls": tls, "require_auth": remote, "api_key": api_key,
        "upstream_port": args.upstream_port, "upstream_key": upstream_key, "max_body": 64 << 20,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--bind")
    ap.add_argument("--port", type=int)
    ap.add_argument("--upstream-port", type=int, default=UPSTREAM_PORT)
    args = ap.parse_args()
    cfg = build_config(args)
    Handler.cfg = cfg
    srv = Server((cfg["bind"], cfg["port"]), Handler)
    if cfg["tls"]:
        cert, key = llama.tls_paths()
        if not (os.path.exists(cert) and os.path.exists(key)):
            raise SystemExit("TLS enabled but certificate missing.")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        ctx.load_cert_chain(cert, key)
        tls_per_connection(srv, ctx)
    sys.stderr.write("gateway listening on %s:%s tls=%s auth=%s\n" % (
        cfg["bind"], cfg["port"], cfg["tls"], "required" if cfg["require_auth"] else "off (loopback only)"))
    sys.stderr.flush()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
