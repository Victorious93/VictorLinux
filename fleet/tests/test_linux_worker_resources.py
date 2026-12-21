"""The worker's hello and heartbeat carry a vos_resources block only when it offers inference, and an idle worker
re-checks its model now and then. No network, no model."""
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_fleet  # noqa: F401  (puts fleet/ on sys.path, as the other tests do)
from victorfleet import linux_resources as lr
from victorfleet import linux_worker as lw
from victorfleet.vos_resources import validate_vos_resources

MEMINFO = {"MemTotal": 16 << 30, "MemAvailable": 8 << 30}


class Model:
    model = "victor-local"

    def __init__(self, error=None):
        self.error = error

    def available(self):
        if self.error:
            raise self.error


class Dropped:
    """Transport that never answers: the worker has queued its messages and nothing else happens."""
    def request(self, path, body):
        raise lw.ConnectionLost("test")


class WorkerResourcesTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j = lw.Journal(Path(tmp.name) / "journal")
        self.addCleanup(lambda: self.j.close())
        p = patch.object(lr, "read_meminfo", lambda: dict(MEMINFO))
        p.start()
        self.addCleanup(p.stop)

    def sent(self, model, cap=None, ai_budget_mb=None):
        w = lw.Worker(self.j, Dropped(), "dev1", model=model, ai_cap_bytes=cap, ai_budget_mb=ai_budget_mb)
        with self.assertRaises(lw.ConnectionLost):
            w.exchange()
        return [json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing ORDER BY rowid")]

    def test_no_model_means_no_block_anywhere(self):
        self.assertNotIn("vos_resources", lw.capabilities())
        for m in self.sent(None):
            self.assertNotIn("vos_resources", m["payload"].get("capabilities", m["payload"]))

    def test_hello_and_heartbeat_carry_a_valid_ready_block(self):
        hello, beat = self.sent(Model())
        self.assertEqual((hello["type"], beat["type"]), ("hello", "heartbeat"))
        for block in (hello["payload"]["capabilities"]["vos_resources"], beat["payload"]["vos_resources"]):
            validate_vos_resources(block)
            self.assertTrue(block["inference_ready"])
            self.assertEqual(block["ai_budget_bytes"], 7 << 30)  # 8 GiB available minus 1 GiB headroom

    def test_unavailable_model_is_reported_not_ready_in_both_messages(self):
        hello, beat = self.sent(Model(lw.local_inference.InferenceError("unavailable", "no server")))
        self.assertFalse(hello["payload"]["capabilities"]["vos_resources"]["inference_ready"])
        self.assertFalse(beat["payload"]["vos_resources"]["inference_ready"])

    def test_owner_cap_lowers_the_budget_in_hello_and_heartbeat_but_never_raises_it(self):
        hello, beat = self.sent(Model(), cap=2 << 30)
        for block in (hello["payload"]["capabilities"]["vos_resources"], beat["payload"]["vos_resources"]):
            self.assertEqual(block["ai_budget_bytes"], 2 << 30)
        self.j.db.execute("DELETE FROM outgoing")
        hello, _ = self.sent(Model(), cap=64 << 30)  # above free RAM minus headroom: no effect
        self.assertEqual(hello["payload"]["capabilities"]["vos_resources"]["ai_budget_bytes"], 7 << 30)

    def test_cap_flag_needs_local_inference_and_a_sane_value(self):
        for argv in (["run", "--ai-budget-cap-mib", "512"],
                     ["run", "--model-port", "1", "--model", "m", "--ai-budget-cap-mib", "-1"]):
            with patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(lw.main(argv), 2)
            self.assertIn("--ai-budget-cap-mib needs", err.getvalue())

    def test_ai_budget_mb_caps_reported_budget_below_available_minus_headroom(self):
        hello, beat = self.sent(Model(), ai_budget_mb=2048)
        headroom_budget = MEMINFO["MemAvailable"] - (1 << 30)
        for block in (hello["payload"]["capabilities"]["vos_resources"], beat["payload"]["vos_resources"]):
            validate_vos_resources(block)
            self.assertEqual(block["ai_budget_bytes"], 2048 << 20)
            self.assertLess(block["ai_budget_bytes"], headroom_budget)
        self.j.db.execute("DELETE FROM outgoing")
        hello, _ = self.sent(Model(), ai_budget_mb=64 * 1024)  # above free RAM minus headroom: no effect
        self.assertEqual(hello["payload"]["capabilities"]["vos_resources"]["ai_budget_bytes"], headroom_budget)

    def test_ai_budget_mb_rejects_non_positive_values_before_coordinator_contact(self):
        for argv in (["run", "--ai-budget-mb", "0"],
                     ["run", "--ai-budget-mb", "-1"],
                     ["run", "--model-port", "1", "--model", "m", "--ai-budget-mb", "0"]):
            with patch("sys.stderr", new_callable=io.StringIO) as err:
                self.assertEqual(lw.main(argv), 2)
            self.assertIn("--ai-budget-mb must be a positive integer", err.getvalue())
        with self.assertRaises(lw.WorkerError):
            lw.Worker(self.j, Dropped(), "dev1", model=Model(), ai_budget_mb=0)

    def test_unreadable_meminfo_sends_no_block_so_the_budget_is_not_trusted(self):
        with patch.object(lr, "read_meminfo", side_effect=lr.ResourceError("x")):
            hello, beat = self.sent(Model())
        self.assertNotIn("vos_resources", hello["payload"]["capabilities"])
        self.assertNotIn("vos_resources", beat["payload"])



class CountingModel(Model):
    def __init__(self, error=None):
        super().__init__(error)
        self.checks = 0

    def available(self):
        self.checks += 1
        super().available()


class Accepting:
    """Transport that accepts every message and sends nothing back; keeps what it was sent."""
    def __init__(self):
        self.sent = []

    def request(self, path, body):
        self.sent.extend(body["messages"])
        return {"results": [{"msg_id": m["msg_id"], "ok": True} for m in body["messages"]], "messages": []}


class ModelRecheckTests(unittest.TestCase):
    """An idle worker asks its model server again every MODEL_RECHECK_SECONDS and re-announces a change."""

    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j = lw.Journal(Path(tmp.name) / "journal")
        self.addCleanup(lambda: self.j.close())
        p = patch.object(lr, "read_meminfo", lambda: dict(MEMINFO))
        p.start()
        self.addCleanup(p.stop)
        self.now = 1000.0
        p = patch.object(lw.time, "monotonic", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)
        self.model = CountingModel()
        self.transport = Accepting()
        self.w = lw.Worker(self.j, self.transport, "dev1", model=self.model)

    def exchange(self):
        """One round trip; returns the messages sent in it."""
        self.transport.sent.clear()
        self.w.exchange()
        return {m["type"]: m["payload"] for m in self.transport.sent}

    def test_the_model_is_not_asked_again_before_the_interval(self):
        self.exchange()
        self.now += lw.MODEL_RECHECK_SECONDS - 1
        sent = self.exchange()
        self.assertEqual(self.model.checks, 1)
        self.assertNotIn("hello", sent)

    def test_unchanged_answer_sends_no_new_hello(self):
        self.exchange()
        self.now += lw.MODEL_RECHECK_SECONDS
        sent = self.exchange()
        self.assertEqual(self.model.checks, 2)
        self.assertNotIn("hello", sent)

    def test_unloaded_model_is_announced_and_heartbeats_follow(self):
        first = self.exchange()
        self.assertTrue(first["hello"]["capabilities"]["operations"]["inference.run"]["available"])
        self.model.error = lw.local_inference.InferenceError("unavailable", "The approved model is not loaded")
        self.now += lw.MODEL_RECHECK_SECONDS
        sent = self.exchange()
        caps = sent["hello"]["capabilities"]
        self.assertFalse(caps["operations"]["inference.run"]["available"])
        self.assertFalse(caps["vos_resources"]["inference_ready"])
        self.assertFalse(sent["heartbeat"]["vos_resources"]["inference_ready"])
        self.assertFalse(self.w.inference_ready)

    def test_model_coming_back_is_announced(self):
        self.model.error = lw.local_inference.InferenceError("unavailable", "no server")
        self.assertFalse(self.exchange()["hello"]["capabilities"]["operations"]["inference.run"]["available"])
        self.model.error = None
        self.now += lw.MODEL_RECHECK_SECONDS
        sent = self.exchange()
        self.assertTrue(sent["hello"]["capabilities"]["operations"]["inference.run"]["available"])
        self.assertTrue(sent["heartbeat"]["vos_resources"]["inference_ready"])

    def test_not_asked_while_a_generation_runs(self):
        self.exchange()
        self.w.generating = True
        self.now += 10 * lw.MODEL_RECHECK_SECONDS
        self.assertNotIn("hello", self.exchange())
        self.assertEqual(self.model.checks, 1)

    def test_worker_without_a_model_sends_one_hello(self):
        w = lw.Worker(self.j, self.transport, "dev1")
        types = []
        for _ in range(3):
            self.transport.sent.clear(); w.exchange()
            types += [m["type"] for m in self.transport.sent]
            self.now += lw.MODEL_RECHECK_SECONDS
        self.assertEqual(types.count("hello"), 1)


if __name__ == "__main__":
    unittest.main()
