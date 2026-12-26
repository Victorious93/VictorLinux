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
        answer = self.server.props if self.path == "/props" else {"data": [{"id": "victor-local"}]}
        self.wfile.write(json.dumps(answer).encode())

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path in ("/apply-template", "/tokenize"):
            self.server.budget.append((self.path, body))
            self.send_response(200)
            self.end_headers()
            answer = self.server.templated if self.path == "/apply-template" else self.server.tokenized
            self.wfile.write(json.dumps(answer).encode())
            return
        self.server.posted.append(body)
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
        self.server.seen, self.server.posted, self.server.budget = [], [], []
        self.server.props = {"default_generation_settings": {"n_ctx": 4096}}
        self.server.templated = {"prompt": "<user>hi</user>"}
        self.server.tokenized = {"tokens": [1, 2, 3, 4]}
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
        self.assertEqual([("/v1/models", "Bearer test-key"), ("/props", "Bearer test-key")], self.server.seen)
        self.assertEqual(8, self.server.posted[0]["max_tokens"])

    def test_context_is_counted_with_the_servers_template_and_tokenizer(self):
        self.server.props["default_generation_settings"]["n_ctx"] = 13
        self.assertEqual("stop", self.model.complete("hi", max_tokens=8).finish)     # 4 + 8 < 13
        self.assertEqual([("/apply-template", {"model": "victor-local",
                                               "messages": [{"role": "user", "content": "hi"}]}),
                          ("/tokenize", {"content": "<user>hi</user>", "add_special": True,
                                         "parse_special": True})], self.server.budget)

    def test_a_prompt_that_does_not_fit_is_never_sent(self):
        self.server.props["default_generation_settings"]["n_ctx"] = 12             # 4 + 8 fills it
        self.assertEqual("rejected", self.code(lambda: self.model.complete("hi", max_tokens=8)))
        self.assertEqual([], self.server.posted)

    def test_context_boundary_is_exact_and_odd_types_are_refused(self):
        # 4 prompt tokens + 8 new tokens: one token of room left is accepted, none is refused.
        self.server.props["default_generation_settings"]["n_ctx"] = 13
        self.assertEqual("stop", self.model.complete("hi", max_tokens=8).finish)
        self.server.props["default_generation_settings"]["n_ctx"] = 12
        self.assertEqual("rejected", self.code(lambda: self.model.complete("hi", max_tokens=8)))
        # True is an int in Python; a boolean context size and a non-text template are not real answers.
        for props, templated in (({"default_generation_settings": {"n_ctx": True}}, {"prompt": "x"}),
                                 ({"default_generation_settings": {"n_ctx": 4096}}, {"prompt": 5}),
                                 ({"default_generation_settings": {"n_ctx": 4096}}, {"prompt": None})):
            self.server.props, self.server.templated = props, templated
            self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))
        self.assertEqual(1, len(self.server.posted))

    def test_unknown_context_is_refused_not_guessed(self):
        good = (self.server.props, self.server.templated, self.server.tokenized)
        for props, templated, tokenized in (({}, good[1], good[2]),
                                            ({"default_generation_settings": {"n_ctx": 0}}, good[1], good[2]),
                                            ({"default_generation_settings": {"n_ctx": "4096"}}, good[1], good[2]),
                                            (good[0], {}, good[2]),
                                            (good[0], good[1], {"tokens": []}),
                                            (good[0], good[1], [])):
            self.server.props, self.server.templated, self.server.tokenized = props, templated, tokenized
            self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))
        self.assertEqual([], self.server.posted)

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

    def test_redirects_and_oversized_or_odd_answers_are_refused(self):
        # A redirect is just a non-200 answer: nothing is followed, nothing is posted.
        for status in (301, 302, 307):
            self.server.list_status = status
            self.assertEqual("unavailable", self.code(lambda: self.model.complete("hi")))
        self.server.list_status = 200
        self.assertEqual([], self.server.posted)
        # A listing over MAX_LISTING is refused instead of read without bound.
        self.server.props = {"default_generation_settings": {"n_ctx": 4096}, "pad": "x" * (li.MAX_LISTING + 1)}
        self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))
        # A boolean is not a context size, even though True is an int in Python.
        self.server.props = {"default_generation_settings": {"n_ctx": True}}
        self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))
        self.assertEqual([], self.server.posted)
        self.server.props = {"default_generation_settings": {"n_ctx": 4096}}
        # One event line over MAX_LINE ends the stream as unreadable, not as a finished answer.
        self.server.chunks = [event("x" * (li.MAX_LINE + 1))]
        self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))

    def test_odd_model_listings_and_unknown_finish_reasons_are_errors(self):
        # A /v1/models answer that is not {"data": [{"id": ...}]} is unreadable, never a match.
        class Odd(Fake):
            answer = None

            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(self.answer).encode())

        for answer in ({}, {"data": None}, {"data": [{}]}, {"data": ["victor-local"]}, [], None):
            Odd.answer = answer
            odd = ThreadingHTTPServer(("127.0.0.1", 0), Odd)
            odd.posted = []
            threading.Thread(target=odd.serve_forever, daemon=True).start()
            try:
                model = li.LocalModel(odd.server_port, "victor-local")
                self.assertEqual("bad_response", self.code(model.available), answer)
            finally:
                odd.shutdown()
                odd.server_close()
        # A finish reason this client does not know is an unfinished answer, not partial text returned as done.
        for reason in ("tool_calls", "content_filter"):
            self.server.chunks = [event("part"), event("", reason), "data: [DONE]\n\n"]
            self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")))
        # "length" is a real finish and is passed through.
        self.server.chunks = [event("cut"), event("", "length")]
        self.assertEqual(("cut", "length"), tuple(getattr(self.model.complete("hi"), f) for f in ("text", "finish")))

    def test_chat_server_errors_and_early_cancel_are_typed(self):
        for status, code in ((500, "unavailable"), (503, "unavailable"), (401, "unauthorized"), (413, "rejected")):
            self.server.chat_status = status
            self.assertEqual(code, self.code(lambda: self.model.complete("hi")), status)
        # Cancelled before the first request: the server is never contacted.
        self.server.chat_status = 200
        self.server.seen.clear()
        result = self.model.complete("hi", cancelled=lambda: True)
        self.assertEqual(("", "cancelled"), (result.text, result.finish))
        self.assertEqual([], self.server.seen)

    def test_odd_stream_events_are_bad_responses(self):
        for odd in ('{"choices": [null]}', '{"choices": [{"delta": null}]}',
                    '{"choices": [{"delta": {"content": 5}}]}', '{"choices": {}}', '[]'):
            self.server.chunks = ["data: %s\n\n" % odd, event("", "stop")]
            self.assertEqual("bad_response", self.code(lambda: self.model.complete("hi")), odd)

    def test_output_cap_counts_utf8_bytes_not_characters(self):
        # 15,000 euro signs are 45,000 bytes; two events are 90,000 bytes but only 30,000 characters.
        self.server.chunks = [event("\u20ac" * 15_000), event("\u20ac" * 15_000), event("", "stop")]
        result = self.model.complete("hi")
        self.assertEqual(("output_limit", 15_000), (result.finish, len(result.text)))

    def test_cancel_after_the_context_check_never_starts_the_chat(self):
        answers = iter([False, True])
        result = self.model.complete("hi", cancelled=lambda: next(answers, True))
        self.assertEqual(("", "cancelled"), (result.text, result.finish))
        self.assertEqual(["/apply-template", "/tokenize"], [path for path, _ in self.server.budget])
        self.assertEqual([], self.server.posted)

    def test_nothing_listening_is_unavailable(self):
        self.server.shutdown()
        self.server.server_close()
        self.assertEqual("unavailable", self.code(lambda: self.model.complete("hi")))


if __name__ == "__main__":
    unittest.main()
