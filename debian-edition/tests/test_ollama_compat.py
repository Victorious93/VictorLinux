"""Debian gateway: Ollama-compatible subset (/api/version, /api/tags, /api/generate, /api/chat).

llama-server has no /api/* routes, so the gateway translates them to its OpenAI routes, like the Arch
gateway does. Simulated llama-server only; no real model. unittest so debian-iso.yml discovery runs it.
"""
import http.client
import json
import os
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer

LIB = os.path.join(os.path.dirname(__file__), "..", "config", "includes.chroot_after_packages",
                   "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)

from victorlib import gateway  # noqa: E402

UPSTREAM = "UPSTREAM-SECRET"


class FakeLlama(BaseHTTPRequestHandler):
    """Speaks the llama-server routes the gateway uses: /v1/chat/completions and /completion."""
    protocol_version = "HTTP/1.1"
    seen = []

    def log_message(self, *a):
        pass

    def _send(self, code, obj):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _sse(self, events):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Connection", "close")
        self.end_headers()
        for ev in events:
            self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
        self.wfile.write(b"data: [DONE]\n\n")
        self.close_connection = True

    def do_POST(self):
        n = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(n) or b"{}")
        FakeLlama.seen.append((self.path, self.headers.get("Authorization"), body))
        if self.headers.get("Authorization") != "Bearer " + UPSTREAM:
            return self._send(401, {"error": "bad upstream key"})
        if self.path == "/v1/chat/completions":
            last = body["messages"][-1]["content"]
            if body.get("stream"):
                return self._sse([{"choices": [{"delta": {"role": "assistant"}}]},
                                  {"choices": [{"delta": {"content": "PC "}}]},
                                  {"choices": [{"delta": {"content": "says: " + last}}]},
                                  {"choices": [{"delta": {}, "finish_reason": "stop"}],
                                   "usage": {"prompt_tokens": 7, "completion_tokens": 3}}])
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": "PC says: " + last}}],
                                    "usage": {"prompt_tokens": 7, "completion_tokens": 3}})
        if self.path == "/completion":
            if body.get("stream"):
                return self._sse([{"content": "once "}, {"content": "upon", "tokens_evaluated": 4,
                                                          "tokens_predicted": 2}])
            return self._send(200, {"content": "once upon", "tokens_evaluated": 4, "tokens_predicted": 2})
        return self._send(404, {"error": "nope"})


class Server(HTTPServer):
    allow_reuse_address = True


def serving(server):
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


class OllamaCompat(unittest.TestCase):
    remote = False

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.model = os.path.join(self.tmp.name, "tiny.gguf")
        with open(self.model, "wb") as f:
            f.write(b"GGUF" + b"\0" * 60)
        FakeLlama.seen = []
        self.up = serving(Server(("127.0.0.1", 0), FakeLlama))
        self._cfg = gateway.Handler.cfg
        gateway.Handler.cfg = {
            "bind": "127.0.0.1", "port": 0, "tls": False, "require_auth": self.remote,
            "api_key": "legacy-key-123" if self.remote else "", "upstream_port": self.up.server_address[1],
            "upstream_key": UPSTREAM, "max_body": 1 << 20, "model_path": self.model,
        }
        self.gw = serving(gateway.Server(("127.0.0.1", 0), gateway.Handler))

    def tearDown(self):
        for s in (self.gw, self.up):
            s.shutdown()
            s.server_close()
        gateway.Handler.cfg = self._cfg
        self.tmp.cleanup()

    def call(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.gw.server_address[1], timeout=10)
        raw = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        h = {"Content-Type": "application/json"}
        h.update(headers or {})
        c.request(method, path, body=raw, headers=h)
        r = c.getresponse()
        data = r.read()
        c.close()
        return r.status, r.getheader("Content-Type") or "", data


class LoopbackOllamaCompat(OllamaCompat):
    def test_version_says_it_is_not_ollama(self):
        code, _, data = self.call("GET", "/api/version")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)["version"], "victor-compat (not Ollama)")

    def test_tags_lists_the_loaded_model_as_local(self):
        code, _, data = self.call("GET", "/api/tags")
        self.assertEqual(code, 200)
        models = json.loads(data)["models"]
        self.assertEqual(len(models), 1)
        m = models[0]
        self.assertEqual(m["name"], "victor-local")
        self.assertEqual(m["details"]["file"], "tiny.gguf")
        self.assertEqual(m["size"], 64)
        self.assertNotIn("remote_host", m)
        self.assertNotIn("remote_model", m)
        self.assertNotIn(self.tmp.name, data.decode(), "no directory path is shown")

    def test_chat_stream_is_ollama_ndjson(self):
        code, ctype, data = self.call("POST", "/api/chat", {"model": "victor-local", "stream": True,
                                                             "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(code, 200)
        self.assertIn("application/x-ndjson", ctype)
        frames = [json.loads(line) for line in data.splitlines() if line.strip()]
        self.assertGreaterEqual(len(frames), 2)
        self.assertTrue(all(f["message"]["role"] == "assistant" for f in frames))
        self.assertEqual([f["done"] for f in frames], [False] * (len(frames) - 1) + [True])
        self.assertEqual("".join(f["message"]["content"] for f in frames), "PC says: hi")
        self.assertEqual(frames[-1]["prompt_eval_count"], 7)
        self.assertEqual(frames[-1]["eval_count"], 3)
        path, auth, up = FakeLlama.seen[-1]
        self.assertEqual(path, "/v1/chat/completions")
        self.assertEqual(auth, "Bearer " + UPSTREAM)
        self.assertTrue(up["stream"])

    def test_chat_defaults_to_streaming_like_ollama(self):
        code, ctype, _ = self.call("POST", "/api/chat", {"messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(code, 200)
        self.assertIn("ndjson", ctype)

    def test_chat_without_stream_is_one_ollama_object(self):
        code, _, data = self.call("POST", "/api/chat", {"model": "victor-local", "stream": False,
                                                         "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(code, 200)
        d = json.loads(data)
        self.assertTrue(d["done"])
        self.assertEqual(d["message"], {"role": "assistant", "content": "PC says: hi"})
        self.assertEqual(d["model"], "victor-local")

    def test_tools_and_options_are_mapped_or_dropped(self):
        self.call("POST", "/api/chat", {"stream": False, "messages": [{"role": "user", "content": "x"}],
                                        "tools": [{"type": "function"}],
                                        "options": {"num_predict": 5, "temperature": 0.1}})
        _, _, up = FakeLlama.seen[-1]
        self.assertNotIn("tools", up)
        self.assertEqual(up["max_tokens"], 5)
        self.assertEqual(up["temperature"], 0.1)

    def test_generate_stream_and_plain(self):
        code, _, data = self.call("POST", "/api/generate", {"prompt": "tell", "stream": True,
                                                             "options": {"num_predict": 2, "seed": 1}})
        self.assertEqual(code, 200)
        frames = [json.loads(line) for line in data.splitlines() if line.strip()]
        self.assertEqual("".join(f["response"] for f in frames), "once upon")
        self.assertTrue(frames[-1]["done"])
        self.assertEqual(frames[-1]["eval_count"], 2)
        _, _, up = FakeLlama.seen[-1]
        self.assertEqual(up["n_predict"], 2)
        self.assertEqual(up["seed"], 1)
        code, _, data = self.call("POST", "/api/generate", {"prompt": "tell", "stream": False})
        self.assertEqual(json.loads(data)["response"], "once upon")

    def test_pictures_and_bad_bodies_are_refused(self):
        code, _, data = self.call("POST", "/api/chat", {"messages": [{"role": "user", "content": "x",
                                                                       "images": ["aGk="]}]})
        self.assertEqual(code, 400)
        self.assertIn("Pictures", data.decode())
        self.assertEqual(self.call("POST", "/api/chat", b"{not json")[0], 400)
        self.assertEqual(self.call("POST", "/api/chat", {"messages": "x"})[0], 400)
        self.assertEqual(self.call("POST", "/api/chat", b"[]")[0], 400)
        self.assertEqual(self.call("POST", "/api/chat", {"messages": [], "options": {"num_predict": "x"}})[0], 400)
        self.assertEqual(self.call("GET", "/api/chat")[0], 405)
        self.assertEqual(FakeLlama.seen, [], "nothing reached llama-server")

    def test_no_model_running_is_a_clear_503(self):
        self.up.shutdown()
        self.up.server_close()
        code, _, data = self.call("POST", "/api/chat", {"stream": False, "messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(code, 503)
        self.assertIn("No model is loaded", data.decode())
        self.up = serving(Server(("127.0.0.1", 0), FakeLlama))  # so tearDown has something to stop

    def test_other_ollama_admin_routes_are_not_added(self):
        for path in ("/api/pull", "/api/delete", "/api/create", "/api/push"):
            code, _, _ = self.call("POST", path, {"name": "x"})
            self.assertEqual(code, 404, path)  # proxied to llama-server, which has no such route


class RemoteOllamaCompat(OllamaCompat):
    remote = True

    def test_remote_mode_still_needs_the_key(self):
        code, _, _ = self.call("POST", "/api/chat", {"stream": False, "messages": [{"role": "user", "content": "x"}]})
        self.assertEqual(code, 401)
        self.assertEqual(self.call("GET", "/api/tags")[0], 401)
        self.assertEqual(FakeLlama.seen, [])
        code, _, data = self.call("POST", "/api/chat", {"stream": False, "messages": [{"role": "user", "content": "x"}]},
                                  {"Authorization": "Bearer legacy-key-123"})
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(data)["message"]["content"], "PC says: x")


if __name__ == "__main__":
    unittest.main()
