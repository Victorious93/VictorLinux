#!/usr/bin/env python3
"""Debian inference gateway: fronts llama-server and serves GET /node.

llama-server stays on 127.0.0.1 with a private key. This process owns the
owner-chosen bind address, optional TLS, the remote Bearer key, and the
read-only victorlinux_node_v1 report. Remote access stays off until the owner
enables it. There is no tool execution, file access or shell on this port.

Named Model Link keys sit beside the legacy single-token file. Linked devices
get the client contract v1 limits; the legacy key keeps the previous behaviour.
Admin create/pause/revoke stays local (victor-ctl / the key store), never on
this port. Logs never include a raw bearer secret.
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
import threading
import time

from . import llama
from . import linkkeys
from . import modellink
from . import nodeinfo
from . import vision
from .common import VictorError

HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "host", "content-length", "authorization"}
UPSTREAM_PORT = 18081
# Ollama-compatible subset, translated here because llama-server has no /api/* routes.
# Same behaviour as the Arch gateway: no pull, push, create, delete or tools.
OLLAMA_ROUTES = ("/api/version", "/api/tags", "/api/generate", "/api/chat")
NO_MODEL = "No model is loaded. Start the inference server from the VictorLinux Control Center."


class State:
    lock = threading.Lock()
    store_cache = {"mtime": None, "sec": None}
    limiter = linkkeys.RateLimiter()


def current_store():
    """Re-read gateway-keys.json when it changes so pause, revoke and new keys apply immediately."""
    try:
        path = linkkeys.store_path()
        m = os.stat(path).st_mtime_ns
    except (OSError, VictorError):
        path, m = None, None
    with State.lock:
        if State.store_cache["sec"] is None or m != State.store_cache["mtime"]:
            State.store_cache = {"mtime": m, "sec": linkkeys.load_store(path) if path else linkkeys.empty_store()}
        return State.store_cache["sec"]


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
        # Request line only: never the Authorization header or a bearer secret.
        sys.stderr.write("%s %s\n" % (self.client_address[0], fmt % a))

    def _unread_body(self):
        if getattr(self, "_body_read", True):
            return False
        raw = (self.headers.get("Content-Length") or "0").strip() if self.headers else "0"
        return raw != "0" or bool(self.headers and self.headers.get("Transfer-Encoding"))

    def _discard_body(self, limit=1 << 20):
        """Drain a small unread body so a kept-alive connection stays in sync after an early refusal."""
        try:
            n = content_length(self.headers, limit)
            if self.headers.get("Transfer-Encoding"):
                return False
            while n > 0:
                chunk = self.rfile.read(min(n, 65536))
                if not chunk:
                    return False
                n -= len(chunk)
            self._body_read = True
            return True
        except (ValueError, OSError):
            return False

    def _json(self, code, obj, extra=None):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        if self._unread_body() and not self._discard_body():
            self.send_header("Connection", "close")
            self.close_connection = True
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _presented_key(self):
        header = self.headers.get("Authorization", "")
        return header[7:].strip() if header.lower().startswith("bearer ") else ""

    def _legacy_ok(self, presented):
        expected = (self.cfg or {}).get("api_key") or ""
        if not expected or not presented:
            return False
        return hmac.compare_digest(presented, expected)

    def _authed(self):
        """-> None when allowed, else a reason: missing | invalid | expired | rate.

        Legacy api.key keeps unrestricted access. Named keys are checked next.
        """
        self._key, self._meta, self._legacy = None, None, False
        cfg = self.cfg
        if not cfg.get("require_auth"):
            return None
        presented = self._presented_key()
        if self._legacy_ok(presented):
            self._legacy = True
            return None
        kh, meta, why = linkkeys.check(current_store(), presented)
        if why:
            return why
        self._key = (linkkeys.key_id(kh), meta.get("name"))
        self._meta = meta
        if not State.limiter.allow(self._key[0], meta.get("rpm") or 0):
            return "rate"
        return None

    def _auth_fail(self, why):
        if why == "rate":
            return self._json(429, {"error": {"message": "This key's request limit was reached. Try again in a minute.",
                                              "type": "rate_limit_error"}}, {"Retry-After": "60"})
        if why == "expired":
            return self._json(401, {"error": {"message": "This API key has expired. Create a new one on this PC.",
                                              "type": "authentication_error"}},
                              {"WWW-Authenticate": 'Bearer realm="victor"'})
        return self._json(401, {"error": {"message": "Missing or invalid API key. Send 'Authorization: Bearer <key>'.",
                                          "type": "authentication_error"}},
                          {"WWW-Authenticate": 'Bearer realm="victor"'})

    def _link_err(self, denied):
        status, code, msg = denied
        return self._json(status, {"error": {"message": msg, "type": code, "code": code}})

    def _pair(self):
        """Redeem a single-use pairing token for a named linked key. Off until the owner opens a window."""
        if self.command != "POST":
            return self._json(405, {"v": 1, "ok": False, "err": "bad_request"}, {"Allow": "POST"})
        bind = (self.cfg or {}).get("bind") or "127.0.0.1"
        if not self.cfg.get("tls") and bind not in ("127.0.0.1", "::1", "localhost"):
            return self._json(403, {"v": 1, "ok": False, "err": "tls_required"})
        try:
            n = content_length(self.headers, 4096)
        except ValueError:
            n = 0
        if not 0 < n <= 4096:
            return self._json(400, {"v": 1, "ok": False, "err": "bad_request"})
        try:
            self._body_read = True
            body = json.loads(self.rfile.read(n))
            assert isinstance(body, dict) and body.get("v") == 1
        except (ValueError, AssertionError):
            return self._json(400, {"v": 1, "ok": False, "err": "bad_request"})
        with State.lock:
            try:
                path = linkkeys.store_path()
            except (OSError, VictorError):
                return self._json(403, {"v": 1, "ok": False, "err": "none"})
            sec = linkkeys.load_store(path)
            try:
                key, pub = linkkeys.redeem(sec, body.get("t"), body.get("device"))
                ok = True
            except linkkeys.PairError as exc:
                ok, err, key, pub = False, str(exc), None, None
            linkkeys.save_store(sec, path)
            State.store_cache["mtime"] = None
        if not ok:
            return self._json(403, {"v": 1, "ok": False, "err": err})
        return self._json(200, {"v": 1, "ok": True, "api_key": key, "key_id": pub["id"], "name": pub["name"],
                                "note": "Store this key in the phone's keystore. It is not shown again."})

    def _read_body(self):
        if self._body is not None:
            return self._body
        n = content_length(self.headers, self.cfg.get("max_body", 64 << 20))
        self._body_read = True
        self._body = self.rfile.read(n) if n else b""
        return self._body

    def _model_link(self, pol, path):
        """Apply a linked device's transport, path and model rules. True = a response was sent."""
        denied = modellink.denial(pol, self.client_address[0], bool(self.cfg.get("tls")), self.command, path)
        if denied:
            self._link_err(denied)
            return True
        wanted = ""
        if self.command == "POST":
            try:
                raw = self._read_body()
            except ValueError as exc:
                self._json(413 if "large" in str(exc) else 400, {"error": {"message": str(exc)}})
                return True
            try:
                wanted = modellink.requested_model(json.loads(raw) if raw else {})
            except ValueError:
                self._json(400, {"error": {"message": "invalid JSON body", "type": "invalid_request_error"}})
                return True
        loaded = modellink.loaded_model(cfg_model_path=self.cfg.get("model_path"))
        if path == "/victor/link":
            self._json(200, modellink.link_info(self._key[0], self._meta, loaded, self.cfg.get("tls"),
                                                self.client_address[0]))
            return True
        if path in modellink.MODEL_LIST_PATHS:
            self._json(200, modellink.models_list(pol, loaded, int(time.time())))
            return True
        if path == "/api/tags" and not modellink.model_allowed(pol, loaded):
            self._json(200, {"models": []})
            return True
        if path == "/victor/capabilities":
            self._json(200, {"openai_compatible": True, "tool_execution_on_pc": False, "edition": "debian"})
            return True
        if path == "/victor/companion":
            self._json(200, {"edition": "debian", "tool_execution_on_pc": False})
            return True
        if self.command == "POST":
            denied = modellink.model_denial(pol, loaded, wanted)
            if denied:
                self._link_err(denied)
                return True
        return False

    def _route(self):
        self._key, self._meta, self._legacy, self._body = None, None, False, None
        self._body_read = False
        path = self.path.split("?", 1)[0]
        if path == "/health" and self.command == "GET":
            return self._proxy()
        if path == "/victor/pair":
            return self._pair()
        why = self._authed()
        if why:
            return self._auth_fail(why)
        pol = modellink.policy(self._meta) if self._meta else None
        if path == "/node":
            if pol is not None:
                denied = modellink.denial(pol, self.client_address[0], bool(self.cfg.get("tls")), self.command, path)
                if denied:
                    return self._link_err(denied)
            if self.command != "GET":
                return self._json(405, {"error": {"message": "read-only endpoint"}}, {"Allow": "GET"})
            return self._json(200, nodeinfo.report(self.cfg["upstream_port"]))
        if pol is not None:
            done = self._model_link(pol, path)
            if done:
                return
        if path == "/victor/link" and pol is None:
            # Named unlinked keys and the legacy token keep proxying unknown paths, as before.
            pass
        if path in OLLAMA_ROUTES:
            return self._ollama(path)
        return self._proxy()

    def _up(self, method, path, body):
        headers = {"Content-Type": "application/json"}
        if self.cfg.get("upstream_key"):
            headers["Authorization"] = "Bearer " + self.cfg["upstream_key"]
        conn = http.client.HTTPConnection("127.0.0.1", self.cfg["upstream_port"], timeout=600)
        conn.request(method, path, body=json.dumps(body).encode(), headers=headers)
        return conn, conn.getresponse()

    def _ndjson_start(self):
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.send_header("Connection", "close")
        self.end_headers()
        self.close_connection = True

    def _ndjson(self, obj):
        data = (json.dumps(obj) + "\n").encode()
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    @staticmethod
    def _sse_events(resp):
        buf = b""
        while True:
            chunk = resp.read1(8192) if hasattr(resp, "read1") else resp.read(8192)
            if not chunk:
                break
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                line = line.strip()
                if line.startswith(b"data:"):
                    data = line[5:].strip()
                    if data and data != b"[DONE]":
                        try:
                            yield json.loads(data)
                        except ValueError:
                            pass

    def _ollama(self, path):
        """Ollama-compatible subset on top of llama-server (OpenAI routes). Text only."""
        model = self.cfg.get("model_path")
        if path == "/api/version":
            return self._json(200, {"version": "victor-compat (not Ollama)"})
        if path == "/api/tags":
            size = os.path.getsize(model) if model and os.path.isfile(model) else 0
            name = os.path.basename(model) if model else ""
            return self._json(200, {"models": [{"name": "victor-local", "model": "victor-local", "size": size,
                                                "details": {"family": "llama.cpp", "format": "gguf", "file": name}}]})
        if self.command != "POST":
            return self._json(405, {"error": "use POST"}, {"Allow": "POST"})
        try:
            body = json.loads(self._read_body() or b"{}")
            if not isinstance(body, dict):
                raise ValueError("invalid JSON body")
        except ValueError as exc:
            msg = str(exc) if "large" in str(exc) or "Content-Length" in str(exc) else "invalid JSON body"
            return self._json(413 if "large" in msg else 400, {"error": msg})
        if path == "/api/chat" and vision.ollama_has_images(body):
            return self._json(400, {"error": {"message": vision.OLLAMA_IMAGES, "type": "invalid_request"}})
        stream = bool(body.get("stream", True))  # Ollama streams unless told not to
        opts = body.get("options") if isinstance(body.get("options"), dict) else {}
        name = body.get("model") if isinstance(body.get("model"), str) and body.get("model") else "victor-local"
        gen = path == "/api/generate"
        try:
            if gen:
                up = {"prompt": str(body.get("prompt", "")), "stream": stream}
                if "num_predict" in opts:
                    up["n_predict"] = int(opts["num_predict"])
                for key in ("temperature", "top_p", "top_k", "seed"):
                    if key in opts:
                        up[key] = opts[key]
                conn, resp = self._up("POST", "/completion", up)
            else:
                messages = body.get("messages")
                if not isinstance(messages, list):
                    return self._json(400, {"error": "messages must be a list"})
                up = {"messages": messages, "stream": stream}  # 'tools' intentionally dropped
                if "num_predict" in opts:
                    up["max_tokens"] = int(opts["num_predict"])
                if "temperature" in opts:
                    up["temperature"] = opts["temperature"]
                conn, resp = self._up("POST", "/v1/chat/completions", up)
        except (TypeError, ValueError):
            return self._json(400, {"error": "invalid options"})
        except OSError:
            return self._json(503, {"error": NO_MODEL})
        stamp = lambda: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())  # noqa: E731
        try:
            if resp.status != 200:
                err = resp.read()[:500].decode("utf-8", "replace")
                return self._json(resp.status if resp.status < 500 else 502, {"error": "upstream %d: %s" % (resp.status, err)})
            if not stream:
                try:
                    d = json.loads(resp.read())
                    if gen:
                        out = {"model": name, "created_at": stamp(), "response": d.get("content", ""), "done": True,
                               "done_reason": "stop", "prompt_eval_count": d.get("tokens_evaluated"),
                               "eval_count": d.get("tokens_predicted")}
                    else:
                        usage = d.get("usage") or {}
                        text = d["choices"][0]["message"].get("content") or ""
                        out = {"model": name, "created_at": stamp(), "done": True, "done_reason": "stop",
                               "message": {"role": "assistant", "content": text},
                               "prompt_eval_count": usage.get("prompt_tokens"),
                               "eval_count": usage.get("completion_tokens")}
                except (ValueError, KeyError, IndexError, TypeError, AttributeError):
                    return self._json(502, {"error": "upstream sent an unreadable reply"})
                return self._json(200, out)
            self._ndjson_start()
            last = {}
            try:
                for ev in self._sse_events(resp):
                    if gen:
                        last = ev
                        self._ndjson({"model": name, "created_at": stamp(), "response": ev.get("content", ""),
                                      "done": False})
                        continue
                    choice = (ev.get("choices") or [{}])[0]
                    text = (choice.get("delta") or {}).get("content") or ""
                    if ev.get("usage"):
                        last = ev["usage"]
                    if text:
                        self._ndjson({"model": name, "created_at": stamp(),
                                      "message": {"role": "assistant", "content": text}, "done": False})
                fin = {"model": name, "created_at": stamp(), "done": True, "done_reason": "stop"}
                if gen:
                    fin.update(response="", prompt_eval_count=last.get("tokens_evaluated"),
                               eval_count=last.get("tokens_predicted"))
                else:
                    fin.update(message={"role": "assistant", "content": ""},
                               prompt_eval_count=last.get("prompt_tokens"), eval_count=last.get("completion_tokens"))
                self._ndjson(fin)
                self.wfile.write(b"0\r\n\r\n")
            except (BrokenPipeError, ConnectionResetError):
                pass
        finally:
            conn.close()

    def _proxy(self):
        try:
            if self._body is not None:
                body = self._body or None
            else:
                n = content_length(self.headers, self.cfg.get("max_body", 64 << 20))
                self._body_read = True
                body = self.rfile.read(n) if n else None
        except ValueError as e:
            return self._json(413 if "large" in str(e) else 400, {"error": {"message": str(e)}})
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
        "model_path": c.get("model") or None,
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
