"""Opt-in local inference on the Linux worker.

A fake llama.cpp-compatible server (chunked SSE streaming, like llama-server) stands in for the model; the
coordinator, TLS and SQLite journals are real. This proves the worker's policy, limits, cancellation and
recovery, not the quality or speed of any real model.
"""
import hashlib
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import linux_inference as li
from victorfleet import linux_worker as lw
from victorfleet.server import FleetService

MODEL = "qwen-test.gguf"


class FakeLlama(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def handle(self):
        try:
            super().handle()
        except (ConnectionResetError, BrokenPipeError):
            pass

    def _json(self, code, obj):
        raw = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _chunk(self, data):
        self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
        self.wfile.flush()

    def do_GET(self):
        srv = self.server
        if srv.key and self.headers.get("Authorization") != "Bearer " + srv.key:
            return self._json(401, {"error": "unauthorized"})
        if self.path == "/v1/models" and not srv.down:
            return self._json(200, {"object": "list", "data": [{"id": m} for m in srv.models]})
        self._json(503, {"error": "loading"})

    def do_POST(self):
        srv = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        srv.requests.append({"body": body, "auth": self.headers.get("Authorization")})
        if srv.mode == "error":
            return self._json(500, {"error": "boom " + body["messages"][0]["content"]})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            if srv.mode == "stall":
                srv.stalled.set()
                time.sleep(5)
                return
            n = {"ok": 3, "slow": 400, "flood": 10_000}[srv.mode]
            for i in range(n):
                piece = "x" * 100 if srv.mode == "flood" else f"tok{i} "
                self._chunk(b"data: " + json.dumps({"choices": [{"index": 0, "delta": {"content": piece},
                                                                  "finish_reason": None}]}).encode() + b"\n\n")
                srv.sent = i + 1
                if srv.mode == "slow":
                    time.sleep(0.02)
            self._chunk(b"data: " + json.dumps({"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 7, "completion_tokens": n, "total_tokens": 7 + n}}).encode() + b"\n\n")
            self._chunk(b"data: [DONE]\n\n")
            self._chunk(b"")
        except (BrokenPipeError, ConnectionResetError):
            srv.client_closed = True


def fake_server(test, mode="ok", key=None):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLlama)
    srv.daemon_threads = True
    srv.mode, srv.key, srv.down, srv.models = mode, key, False, [MODEL, "other.gguf"]
    srv.requests, srv.sent, srv.client_closed, srv.stalled = [], 0, False, threading.Event()
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    test.addCleanup(srv.server_close)
    test.addCleanup(srv.shutdown)
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


def chat(text="hello", **extra):
    return dict({"messages": [{"role": "user", "content": text}]}, **extra)


class PolicyTests(unittest.TestCase):
    def test_endpoint_is_loopback_http_only(self):
        self.assertEqual(li.parse_endpoint("http://127.0.0.1:18081"), ("127.0.0.1", 18081))
        self.assertEqual(li.parse_endpoint("http://[::1]:8080/"), ("::1", 8080))
        for url in ("http://192.168.1.5:8080", "http://100.64.0.1:8080", "https://127.0.0.1:8080", "http://localhost:8080",
                    "http://127.0.0.1", "http://u:p@127.0.0.1:1", "http://127.0.0.1:1/v1", "http://127.0.0.1:1/?x=1",
                    "http://example.com:80", ""):
            with self.assertRaises(li.InferenceError, msg=url):
                li.parse_endpoint(url)

    def test_policy_limits(self):
        for kw in ({"max_tokens": 0}, {"max_tokens": li.HARD_MAX_TOKENS + 1}, {"timeout_s": 4},
                   {"timeout_s": li.HARD_TIMEOUT_S + 1}, {"max_tokens": True}):
            with self.assertRaises(li.InferenceError):
                li.Policy("http://127.0.0.1:1", MODEL, **kw)
        for model in ("", "x" * 257, "a\nb"):
            with self.assertRaises(li.InferenceError):
                li.Policy("http://127.0.0.1:1", model)

    def test_arguments_are_a_strict_allow_list(self):
        p = li.Policy("http://127.0.0.1:1", MODEL, max_tokens=100)
        body = li.validate_args(chat(max_tokens=50, temperature=0, seed=4, model=MODEL, estimated_bytes=10**9), p)
        self.assertEqual(body, {"model": MODEL, "messages": [{"role": "user", "content": "hello"}],
                                "max_tokens": 50, "stream": True, "temperature": 0.0, "seed": 4})
        self.assertEqual(li.validate_args(chat(), p)["max_tokens"], 100)         # default clipped to the owner cap
        bad = [
            {}, chat(tools=[{"type": "function"}]), chat(grammar="root ::= x"), chat(url="http://evil"),
            chat(model="other.gguf"), chat(max_tokens=101), chat(max_tokens=0), chat(max_tokens=1.5),
            chat(temperature=3), chat(temperature=float("nan")), chat(temperature=True), chat(seed=-1),
            {"messages": []}, {"messages": "hi"}, {"messages": [{"role": "tool", "content": "x"}]},
            {"messages": [{"role": "user", "content": "x", "name": "n"}]}, {"messages": [{"role": "user", "content": 5}]},
            {"messages": [{"role": "system", "content": "only system"}]}, {"messages": [{"role": "user", "content": "  "}]},
            chat("x" * (li.MAX_PROMPT_BYTES + 1)), {"messages": [{"role": "user", "content": "x"}] * (li.MAX_MESSAGES + 1)},
        ]
        for args in bad:
            with self.assertRaises(li.InferenceError, msg=str(args)[:80]):
                li.validate_args(args, p)

    def test_key_file_must_be_private(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "key"
            f.write_text("secret-key\n")
            f.chmod(0o644)
            with self.assertRaises(li.InferenceError):
                li.load_key(f)
            f.chmod(0o600)
            self.assertEqual(li.load_key(f), "secret-key")
            (Path(d) / "link").symlink_to(f)
            with self.assertRaises(OSError):
                li.load_key(Path(d) / "link")


class ResourceTests(unittest.TestCase):
    def files(self, d, meminfo, psi=None):
        m = Path(d) / "meminfo"
        m.write_text(meminfo)
        p = Path(d) / "pressure"
        if psi is not None:
            p.write_text(psi)
        return str(m), str(p)

    def test_budget_from_meminfo_minus_reserve(self):
        with tempfile.TemporaryDirectory() as d:
            m, p = self.files(d, "MemTotal:  16000000 kB\nMemFree: 1 kB\nMemAvailable:  8000000 kB\n"
                                 "SwapTotal: 2000000 kB\nSwapFree: 1500000 kB\n",
                              "some avg10=12.50 avg60=0 avg300=0 total=1\nfull avg10=1.25 avg60=0 avg300=0 total=1\n")
            policy = li.Policy("http://127.0.0.1:1", MODEL, reserve_bytes=1024 * 1024 * 1024)
            v = li.resources(policy, True, 1, m, p)
            self.assertEqual(v["ram_total_bytes"], 16000000 * 1024)
            self.assertEqual(v["ram_available_bytes"], 8000000 * 1024)
            self.assertEqual(v["ai_budget_bytes"], 8000000 * 1024 - 1024 ** 3)
            self.assertEqual((v["swap_total_bytes"], v["swap_used_bytes"]), (2000000 * 1024, 500000 * 1024))
            self.assertEqual((v["psi_some_avg10"], v["psi_full_avg10"]), (12.5, 1.25))
            self.assertEqual((v["thermal"], v["inference_ready"], v["tasks_running"]), ("unknown", True, 1))
            self.assertEqual(v["models"], [{"id": MODEL}])
            huge = li.Policy("http://127.0.0.1:1", "m" * 200, reserve_bytes=1 << 50)
            v = li.resources(huge, False, 0, m, str(Path(d) / "missing"))
            self.assertEqual(v["ai_budget_bytes"], 0)                  # never negative
            self.assertNotIn("models", v)                               # id too long for the v1 schema
            self.assertNotIn("psi_some_avg10", v)

    def test_unmeasurable_memory_reports_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            m, p = self.files(d, "MemTotal: 100 kB\n")
            policy = li.Policy("http://127.0.0.1:1", MODEL)
            self.assertIsNone(li.resources(policy, True, 0, m, p))
            self.assertIsNone(li.resources(policy, True, 0, str(Path(d) / "nope"), p))
        self.assertRaises(li.InferenceError, li.Policy, "http://127.0.0.1:1", MODEL, reserve_bytes=-1)


class RunTests(unittest.TestCase):
    def run_once(self, url, args=None, timeout=10, key=None, max_tokens=64):
        p = li.Policy(url, MODEL, key=key, max_tokens=max_tokens)
        return li.Run(p, li.validate_args(args or chat(), p), time.monotonic() + timeout).run()

    def test_streamed_result_and_exact_request(self):
        srv, url = fake_server(self, key="k123")
        p = li.Policy(url, MODEL, key="k123")
        self.assertEqual(li.list_models(p), [MODEL, "other.gguf"])
        r = self.run_once(url, chat(max_tokens=5), key="k123")
        self.assertEqual(r["text"], "tok0 tok1 tok2 ")
        self.assertEqual((r["finish_reason"], r["truncated"], r["model"]), ("stop", False, MODEL))
        self.assertEqual(r["usage"], {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10})
        self.assertEqual(r["output_sha256"], hashlib.sha256(r["text"].encode()).hexdigest())
        sent = srv.requests[-1]
        self.assertEqual(sent["auth"], "Bearer k123")
        self.assertEqual(set(sent["body"]), {"model", "messages", "max_tokens", "stream"})

    def test_output_cap_stops_reading(self):
        srv, url = fake_server(self, "flood")
        r = self.run_once(url)
        self.assertEqual(len(r["text"]), li.MAX_OUTPUT_CHARS)
        self.assertEqual((r["truncated"], r["finish_reason"]), (True, "output_cap"))

    def test_stalled_server_hits_deadline(self):
        srv, url = fake_server(self, "stall")
        t = time.monotonic()
        with self.assertRaises(li.InferenceDeadline):
            self.run_once(url, timeout=1)
        self.assertLess(time.monotonic() - t, 4)

    def test_abort_from_another_thread_stops_generation(self):
        srv, url = fake_server(self, "slow")
        p = li.Policy(url, MODEL)
        run = li.Run(p, li.validate_args(chat(), p), time.monotonic() + 30).start()
        stop = time.monotonic() + 10
        while srv.sent < 5 and time.monotonic() < stop:
            time.sleep(0.01)
        run.abort()
        run.thread.join(5)
        self.assertEqual(run.outcome[0], "error")
        self.assertIsInstance(run.outcome[1], li.InferenceCancelled)
        time.sleep(0.3)
        self.assertLess(srv.sent, 400)          # the server stopped streaming once the client went away

    def test_server_errors_do_not_echo_prompt(self):
        srv, url = fake_server(self, "error")
        with self.assertRaises(li.InferenceUnavailable) as e:
            self.run_once(url, chat("private prompt"))
        self.assertNotIn("private", str(e.exception))
        srv.down = True
        self.assertFalse(li.model_available(li.Policy(url, MODEL)))
        self.assertFalse(li.model_available(li.Policy("http://127.0.0.1:9", MODEL)))


class WorkerInferenceTests(unittest.TestCase):
    def setUp(self):
        self.old_umask = os.umask(0o077)
        self.addCleanup(os.umask, self.old_umask)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.svc = FleetService(str(self.root / "server"), {"port": 0, "plan_approval": True}).start()
        self.addCleanup(self.svc.stop)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        self.journals = []
        self.addCleanup(lambda: [j.close() for j in self.journals])

    def worker(self, name, policy=None):
        j = lw.Journal(self.root / name)
        self.journals.append(j)
        did = lw.enroll(j, self.url, self.svc.fingerprint, name, self.svc.pairing_payload()["pairing_secret"])
        return lw.Worker(j, lw.Transport(self.url, self.svc.fingerprint, j.identity()["credential"]), did, None, policy)

    def job(self, pid, key="ask"):
        return self.svc.store.one("SELECT * FROM jobs WHERE id=?", (f"{pid}.{key}",))

    def caps(self, w):
        d = self.svc.store.one("SELECT caps_json FROM devices WHERE id=?", (w.device,))
        return json.loads(d["caps_json"])["operations"]

    def until(self, w, pred, n=60):
        for _ in range(n):
            w.cycle()
            if pred():
                return True
            time.sleep(0.05)
        return False

    def submit(self, w, args, **job):
        return self.svc.coord.submit_plan({"jobs": [dict({"key": "ask", "op": li.OP, "args": args, "device": w.device}, **job)]},
                                          auto_approve=True)

    def test_inference_job_end_to_end(self):
        srv, url = fake_server(self)
        w = self.worker("pc", li.Policy(url, MODEL))
        w.cycle()
        self.assertTrue(self.caps(w)[li.OP]["available"])
        pid = self.submit(w, chat("2+2?", max_tokens=8, estimated_bytes=1000))
        self.assertTrue(self.until(w, lambda: self.job(pid)["state"] == "succeeded"))
        result = json.loads(self.job(pid)["result_json"])
        self.assertEqual(result["text"], "tok0 tok1 tok2 ")
        self.assertNotIn("estimated_bytes", srv.requests[-1]["body"])   # scheduler hint never reaches the model

    def vos(self, w):
        d = self.svc.store.one("SELECT caps_json FROM devices WHERE id=?", (w.device,))
        return json.loads(d["caps_json"]).get("vos_resources")

    def test_memory_telemetry_drives_placement(self):
        srv, url = fake_server(self)
        plain = self.worker("plain")
        plain.cycle()
        self.assertIsNone(self.vos(plain))                       # no inference, no AI telemetry
        tight = self.worker("tight", li.Policy(url, MODEL, reserve_bytes=1 << 50))
        roomy = self.worker("roomy", li.Policy(url, MODEL, reserve_bytes=0))
        tight.cycle(); roomy.cycle()
        self.assertEqual(self.vos(tight)["ai_budget_bytes"], 0)
        self.assertTrue(self.vos(roomy)["inference_ready"])
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "ask", "op": li.OP, "args": chat(estimated_bytes=4096)}]},
                                         auto_approve=True)
        self.assertTrue(self.until(roomy, lambda: (tight.cycle(), self.job(pid)["state"] == "succeeded")[1]))
        attempt = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.ask",))
        self.assertEqual(attempt["device_id"], roomy.device)     # the worker with no budget was never chosen
        pinned = self.submit(tight, chat(estimated_bytes=4096))
        for _ in range(3):
            tight.cycle()
        self.assertEqual(self.job(pinned)["state"], "queued")    # pinned to a worker whose budget is too small
        w = self.svc.store.one("SELECT caps_json FROM devices WHERE id=?", (tight.device,))
        self.assertIn("vos_resources", json.loads(w["caps_json"]))

    def test_not_advertised_without_opt_in_or_live_model(self):
        plain = self.worker("plain")
        plain.cycle()
        self.assertNotIn(li.OP, self.caps(plain))
        srv, url = fake_server(self)
        w = self.worker("flaky", li.Policy(url, MODEL))
        srv.down = True
        w.cycle()
        self.assertNotIn(li.OP, self.caps(w))
        srv.down = False
        w.next_probe = 0
        w.cycle()
        self.assertIn(li.OP, self.caps(w))          # a fresh hello reports the model once it is listed

    def test_policy_refusal_fails_without_calling_model(self):
        srv, url = fake_server(self)
        w = self.worker("pc", li.Policy(url, MODEL, max_tokens=16))
        w.cycle()
        pid = self.submit(w, chat(max_tokens=17))
        self.assertTrue(self.until(w, lambda: self.job(pid)["state"] == "failed"))
        self.assertEqual(json.loads(self.job(pid)["error_json"])["code"], "permission_denied")
        self.assertEqual(srv.requests, [])

    def test_cancel_stops_running_generation(self):
        srv, url = fake_server(self, "slow")
        w = self.worker("pc", li.Policy(url, MODEL))
        w.cycle()
        pid = self.submit(w, chat())
        self.assertTrue(self.until(w, lambda: srv.sent >= 3))
        self.assertIsNotNone(w.active)
        self.svc.coord.cancel_job(f"{pid}.ask")
        self.assertTrue(self.until(w, lambda: self.job(pid)["state"] == "cancelled"))
        self.assertIsNone(self.job(pid)["result_json"])
        self.assertLess(srv.sent, 400)
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()[0], "cancelled")

    def test_deadline_reported_as_deadline_exceeded(self):
        srv, url = fake_server(self, "stall")
        w = self.worker("pc", li.Policy(url, MODEL, timeout_s=5))
        w.cycle()
        pid = self.submit(w, chat(), max_attempts=1)
        self.assertTrue(self.until(w, lambda: self.job(pid)["state"] == "failed", n=200))
        self.assertEqual(json.loads(self.job(pid)["error_json"])["code"], "deadline_exceeded")

    def test_restart_during_inference_reports_failure_and_never_reruns(self):
        srv, url = fake_server(self, "stall")
        policy = li.Policy(url, MODEL)
        w = self.worker("pc", policy)
        w.cycle()
        pid = self.submit(w, chat(), max_attempts=1)
        self.assertTrue(self.until(w, lambda: srv.stalled.is_set()))
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()[0], "running")
        # simulate a crash: drop the worker object without finishing the run
        path, did, transport = w.j.path, w.device, w.transport
        self.journals.remove(w.j); w.j.close()
        j = lw.Journal(path); self.journals.append(j)
        srv.mode = "ok"
        again = lw.Worker(j, transport, did, None, policy)
        self.assertTrue(self.until(again, lambda: self.job(pid)["state"] == "failed"))
        err = json.loads(self.job(pid)["error_json"])
        self.assertEqual(err["code"], "internal")
        self.assertEqual(len(srv.requests), 1)       # the interrupted generation was not replayed

    def test_revocation_aborts_running_generation(self):
        srv, url = fake_server(self, "slow")
        w = self.worker("pc", li.Policy(url, MODEL))
        w.cycle()
        self.submit(w, chat())
        self.assertTrue(self.until(w, lambda: srv.sent >= 3))
        run = w.active["run"]
        self.svc.coord.revoke_device(w.device)
        with self.assertRaises(lw.WorkerError):
            for _ in range(5):
                w.cycle()
        self.assertTrue(run.cancelled())



@unittest.skipUnless(os.environ.get("VICTOR_LLAMA_SERVER") and os.environ.get("VICTOR_LLAMA_MODEL"),
                     "set VICTOR_LLAMA_SERVER=/path/llama-server and VICTOR_LLAMA_MODEL=/path/model.gguf")
class RealLlamaServerTests(unittest.TestCase):
    """Optional: the same client against a real llama-server (e.g. tests/fetch_vm_model.sh's tiny model)."""

    @classmethod
    def setUpClass(cls):
        import socket
        import subprocess
        import urllib.request
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        cls.proc = subprocess.Popen([os.environ["VICTOR_LLAMA_SERVER"], "-m", os.environ["VICTOR_LLAMA_MODEL"],
                                     "--host", "127.0.0.1", "--port", str(cls.port), "-c", "4096", "-np", "1",
                                     "--no-warmup", "--device", "none", "-ngl", "0"],
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        cls.url = f"http://127.0.0.1:{cls.port}"
        for _ in range(300):
            try:
                with urllib.request.urlopen(cls.url + "/health", timeout=1) as r:
                    if r.status == 200:
                        break
            except OSError:
                time.sleep(0.1)
        else:
            cls.proc.kill()
            raise RuntimeError("llama-server did not become healthy")
        cls.model = li.list_models(li.Policy(cls.url, "probe"))[0]

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(10)

    def test_real_stream(self):
        p = li.Policy(self.url, self.model, max_tokens=64)
        self.assertTrue(li.model_available(p))
        r = li.Run(p, li.validate_args(chat("Once upon a time", max_tokens=24, seed=1, temperature=0), p),
                   time.monotonic() + 60).run()
        self.assertTrue(r["text"])
        self.assertEqual(r["finish_reason"], "length")
        self.assertFalse(r["truncated"])

    def test_real_abort_frees_the_slot(self):
        import urllib.request
        p = li.Policy(self.url, self.model, max_tokens=4000)
        run = li.Run(p, li.validate_args(chat("Once upon a time", max_tokens=4000), p), time.monotonic() + 120).start()
        time.sleep(0.3)
        if run.done():      # e.g. the 15M fixture hits its 256-token context in ~0.15 s
            self.skipTest("model finished before it could be aborted; use a larger model to exercise this")
        run.abort()
        run.thread.join(10)
        self.assertIsInstance(run.outcome[1], li.InferenceCancelled)
        busy = True
        for _ in range(50):
            with urllib.request.urlopen(self.url + "/slots", timeout=2) as r:
                busy = any(slot.get("is_processing") for slot in json.loads(r.read()))
            if not busy:
                break
            time.sleep(0.1)
        self.assertFalse(busy, "llama-server kept generating after the client disconnected")


if __name__ == "__main__":
    unittest.main()
