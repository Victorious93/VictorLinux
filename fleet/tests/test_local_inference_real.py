"""LocalModel and the Linux worker against a real llama-server. Skipped unless one is named.

Start a server yourself (see fleet/docs/LINUX_WORKER.md), then set VICTOR_LLAMA_TEST_PORT and, if its
alias is not "tiny", VICTOR_LLAMA_TEST_MODEL. These tests start and download nothing. They check the
protocol between the client and the server, not answer quality or speed.
"""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import test_linux_worker as worker_tests  # noqa: E402
from victorfleet import local_inference as li  # noqa: E402

PORT = os.environ.get("VICTOR_LLAMA_TEST_PORT")
MODEL = os.environ.get("VICTOR_LLAMA_TEST_MODEL", "tiny")


@unittest.skipUnless(PORT, "set VICTOR_LLAMA_TEST_PORT to run against a real llama-server")
class RealServerTest(unittest.TestCase):
    def setUp(self):
        self.model = li.LocalModel(int(PORT), MODEL)

    def assertCode(self, code, call, *args, **kwargs):
        with self.assertRaises(li.InferenceError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.code, code, str(caught.exception))

    def test_only_the_approved_alias_is_accepted(self):
        self.model.available()
        self.assertCode("unavailable", li.LocalModel(int(PORT), MODEL + "-other").available)

    def test_context_budget_uses_the_servers_own_count(self):
        self.model.check_context([{"role": "user", "content": "hello"}], 16)
        # Longer than any slot this test server should be started with (-c 512).
        self.assertCode("rejected", self.model.complete, "hello " * 600, max_tokens=16)

    def test_completion_streams_to_the_token_limit(self):
        done = self.model.complete("héllo 世界", max_tokens=16)
        self.assertIn(done.finish, ("stop", "length"))

    def test_cancel_returns_early(self):
        polls = []
        done = self.model.complete("hello", max_tokens=400,
                                   cancelled=lambda: polls.append(1) or len(polls) > 3)
        self.assertEqual(done.finish, "cancelled")
        self.model.complete("hello", max_tokens=4)     # the server still answers afterwards

    def test_deadline_returns_early(self):
        self.assertEqual(self.model.complete("hello", max_tokens=400, seconds=0.2).finish, "timeout")

    def test_worker_runs_an_inference_job_from_the_coordinator(self):
        fleet = worker_tests.LinuxIntegration("test_pin_refusal")    # only its coordinator fixture
        fleet.setUp()
        self.addCleanup(fleet.doCleanups)
        worker = fleet.worker("real-infer")
        worker.model = self.model
        worker.cycle()
        plan = fleet.svc.coord.submit_plan({"jobs": [{"key": "run", "op": "inference.run", "device": worker.device,
            "args": {"model_id": MODEL, "prompt": "hi", "max_tokens": 16}, "idempotent": True}]},
            auto_approve=True)
        for _ in range(10):
            worker.cycle()
            if fleet.job(plan, "run")["state"] == "succeeded":
                break
        self.assertEqual(fleet.job(plan, "run")["state"], "succeeded")
        result = json.loads(fleet.job(plan, "run")["result_json"])
        self.assertEqual(set(result), {"output", "truncated"})


if __name__ == "__main__":
    unittest.main()
