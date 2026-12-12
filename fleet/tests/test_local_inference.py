"""LocalModel against a scripted loopback server. No real model or llama-server is involved."""
import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from victorfleet import local_inference as li  # noqa: E402


def event(text="", finish=None):
    return "data: %s\n\n" % json.dumps({"choices": [{"delta": {"content": text}, "finish_reason": finish}]})


class Fake(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        self.send_response(self.server.list_status)
        self.end_headers()
        self.wfile.write(json.dumps({"data": [{"id": "victor-local"}]}).encode())

    def do_POST(self):
        self.server.posted.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(self.server.chat_status)
        self.end_headers()
        try:
            for chunk in self.server.chunks:
                if chunk is None:           # stall until the client gives up
                    self.server.release.wait(10)
                    return
                self.wfile.write(chunk.encode())
                self.wfile.flush()
        except OSError:
            pass


class LocalInferenceTest(unittest.TestCase):
    def setUp(self):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Fake)
        self.server.seen, self.server.posted = [], []
        self.server.list_status = self.server.chat_status = 200
        self.server.chunks = [event("Hel"), ": keep-alive\n\n", event("lo"), event("", "stop"), "data: [DONE]\n\n"]
        self.server.release = threading.Event()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)
        self.model = li.LocalModel(self.server.server_port, "victor-local", "test-key")

    def code(self, call):
        with self.assertRaises(li.InferenceError) as caught:
            call()
        return caught.exception.code

    def test_streamed_answer_is_bounded_and_authenticated(self):
        result = self.model.complete("hi", max_tokens=8)
        self.assertEqual(("Hello", "stop", "victor-local"), (result.text, result.finish, result.model))
        self.assertEqual([("/v1/models", "Bearer test-key")], self.server.seen)
        self.assertEqual(8, self.server.posted[0]["max_tokens"])

    def test_only_the_approved_loaded_model_is_used(self):
        other = li.LocalModel(self.server.server_port, "other-model")
        self.assertEqual("unavailable", self.code(lambda: other.complete("hi")))
        self.assertEqual([], self.server.posted)

    def test_bad_arguments_never_reach_the_server(self):
        for call in (lambda: self.model.complete(""), lambda: self.model.complete("x" * (li.MAX_PROMPT + 1)),
                     lambda: self.model.complete("hi", max_tokens=li.MAX_TOKENS + 1),
                     lambda: self.model.complete("hi", max_tokens=True),
                     lambda: self.model.complete("hi", seconds=0),
                     lambda: li.LocalModel(80, "m"), lambda: li.LocalModel("8080", "m"),
                     lambda: li.LocalModel(8080, "../model"), lambda: li.LocalModel(8080, "m", "a\nb")):
            self.assertEqual("invalid_request", self.code(call))
        self.assertEqual([], self.server.seen)

    def test_server_refusals_are_typed(self):
        self.server.chat_status = 400
        self.assertEqual("rejected", self.code(lambda: self.model.complete("hi")))
        self.server.list_status = 401
        self.assertEqual("unauthorized", self.code(lambda: self.model.complete("hi")))

    def test_truncated_or_garbled_answers_are_errors(self):
        for chunks in ([event("Hel")], ["data: not-json\n\n"], ['data: {"choices": []}\n\n']):
            self.server.chunks = chunks
            self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))

    def test_deadline_and_cancel_stop_a_stalled_stream(self):
        self.server.chunks = [event("partial"), None]
        started = time.monotonic()
        result = self.model.complete("hi", seconds=0.5)
        self.assertEqual(("partial", "timeout"), (result.text, result.finish))
        flag = threading.Event()
        threading.Timer(0.3, flag.set).start()
        result = self.model.complete("hi", seconds=30, cancelled=flag.is_set)
        self.assertEqual(("partial", "cancelled"), (result.text, result.finish))
        self.assertLess(time.monotonic() - started, 8)

    def test_output_is_capped(self):
        self.server.chunks = [event("x" * 40_000), event("y" * 40_000), event("", "stop")]
        result = self.model.complete("hi")
        self.assertEqual(("output_limit", 40_000), (result.finish, len(result.text)))

    def test_nothing_listening_is_unavailable(self):
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual("unavailable", self.code(lambda: self.model.complete("hi")))


if __name__ == "__main__":
    unittest.main()
