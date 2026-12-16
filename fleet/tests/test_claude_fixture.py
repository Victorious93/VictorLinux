import json
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from claude_fixture import MODEL, TOKEN, TOOLS, Script, call_claude, serve_script, stream_events


class FixtureTests(unittest.TestCase):
    def first(self):
        return {"model": MODEL, "tools": [{"name": "mcp__victor_fleet__" + x} for x in TOOLS]}

    def test_script_checks_catalog_and_correlates_result(self):
        script = Script("get_proposal_status", {"plan_id": "fiction"})
        use = script.reply(self.first())
        self.assertEqual(use["content"][0]["input"], {"plan_id": "fiction"})
        sent = {"type": "tool_result", "tool_use_id": "toolu_victor_fixture", "content": [{"type": "text", "text": "test"}]}
        self.assertEqual(script.reply({"model": MODEL, "messages": [{"role": "user", "content": [sent]}]})["stop_reason"], "end_turn")
        self.assertEqual(script.result, sent)

    def test_rejects_extra_tool_and_unmatched_reply(self):
        script = Script("submit_proposal", {})
        first = self.first()
        first["tools"].append({"name": "Bash"})
        with self.assertRaisesRegex(ValueError, "catalog"):
            script.reply(first)
        with self.assertRaisesRegex(ValueError, "correlated"):
            script.reply({"model": MODEL, "messages": [{"role": "user", "content": []}]})
        self.assertIsNone(script.result)

    def test_sse_contains_arguments_in_delta_only(self):
        script = Script("withdraw_proposal", {"plan_id": "fixture"})
        events = dict(stream_events(script.reply(self.first())))
        self.assertEqual(events["content_block_start"]["content_block"]["input"], {})
        self.assertEqual(json.loads(events["content_block_delta"]["delta"]["partial_json"]), {"plan_id": "fixture"})

    def test_rejects_missing_fixture_token_without_consuming_transcript(self):
        script = Script("submit_proposal", {})
        with serve_script(script) as url:
            with self.assertRaises(HTTPError) as error:
                urlopen(Request(url + "/v1/messages", data=b'{}'), timeout=3)
            self.assertEqual(error.exception.code, 401)
            req = Request(url + "/v1/messages", data=json.dumps({**self.first(), "stream": True}).encode(),
                          headers={"Authorization": "Bearer " + TOKEN})
            with urlopen(req, timeout=3) as response:
                self.assertEqual(response.headers.get_content_type(), "text/event-stream")
                self.assertIn(b"toolu_victor_fixture", response.read())
        self.assertEqual(script.calls, 1)

    def test_refuses_a_network_connected_namespace_before_process_start(self):
        with patch("claude_fixture.socket.if_nameindex", return_value=[(1, "lo"), (2, "eth0")]):
            with self.assertRaisesRegex(RuntimeError, "loopback-only"):
                call_claude(None, None, None, None, "submit_proposal", {})
