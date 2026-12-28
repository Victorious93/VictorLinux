"""Linux worker tests use a real coordinator, TLS, and persistent SQLite journals."""
import hashlib
import json
import os
import select
import signal
import subprocess
import sys
import time
import threading
import tempfile
import unittest
from unittest.mock import Mock, patch
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import linux_worker as lw
from victorfleet.server import FleetService
from victorfleet.protocol import envelope

class LinuxPolicyTests(unittest.TestCase):
    def test_endpoint(self):
        self.assertEqual(lw.endpoint("https://100.64.0.1:19970"), ("100.64.0.1", 19970))
        for url in ("http://127.0.0.1:80", "https://8.8.8.8:443", "https://example.com:443",
                    "https://127.0.0.1", "https://user@127.0.0.1:80", "https://127.0.0.1:80/path"):
            with self.assertRaises(lw.WorkerError):
                lw.endpoint(url)

    def test_only_fixed_read_only_operations(self):
        payload = {"op": "linux.hash_text", "args": {"text": "hello"}}
        self.assertEqual(lw.execute(payload), {"sha256": hashlib.sha256(b"hello").hexdigest(), "bytes": 5})
        for p in (dict(payload, requires_root=True), dict(payload, ui_exclusive=True),
                  dict(payload, inputs=[{}]), dict(payload, op="shell.oneshot"),
                  dict(payload, args={"text": "x", "command": "whoami"}),
                  dict(payload, args={"text": "x" * 16385})):
            with self.assertRaises(lw.WorkerError):
                lw.execute(p)
        self.assertNotIn("linux.hash_file", lw.capabilities()["operations"])

    def test_workspace_boundaries(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "a.txt").write_bytes(b"abc")
            (p / "link").symlink_to("/etc/passwd")
            (p / "dirlink").symlink_to("/etc", target_is_directory=True)
            os.mkfifo(p / "fifo")
            os.link(p / "a.txt", p / "hardlink")
            for path in ("../etc/passwd", "/etc/passwd", "link", "dirlink/passwd", "fifo", "hardlink"):
                with self.assertRaises((lw.WorkerError, OSError)):
                    lw.hash_workspace(p, path)
            (p / "hardlink").unlink()
            self.assertEqual(lw.hash_workspace(p, "a.txt"), {"sha256": hashlib.sha256(b"abc").hexdigest(), "bytes": 3})
            with (p / "big").open("wb") as f:
                f.truncate(lw.MAX_FILE + 1)
            with self.assertRaises(lw.WorkerError):
                lw.hash_workspace(p, "big")

class LinuxJournalTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.j = lw.Journal(Path(tmp.name) / "journal")
        self.addCleanup(lambda: self.j.close())

    def add(self, job, status, lease):
        body = None if lease is None else json.dumps({"lease_expires_ms": lease})
        with self.j.db:
            self.j.db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (job, 1, status, body))

    def test_prune_removes_only_old_finished_attempts(self):
        now = 10 * lw.RETAIN_MS
        for status in ("done", "abandoned", "cancelled"):
            self.add("old-" + status, status, 1)
        for status in ("pending", "ready", "result"):
            self.add("open-" + status, status, 1)
        self.add("recent", "done", now - lw.RETAIN_MS)
        self.add("marker", "cancelled", None)
        self.assertEqual(self.j.prune(now), 3)
        left = {r["job"] for r in self.j.db.execute("SELECT job FROM attempts")}
        self.assertEqual(left, {"open-pending", "open-ready", "open-result", "recent", "marker"})

    def test_prune_keeps_a_damaged_assignment_row_and_still_prunes_the_rest(self):
        now = 10 * lw.RETAIN_MS
        self.add("old", "done", 1)
        for job, body in (("bad-json", "{not json"), ("bad-list", "[]"), ("bad-null", "null")):
            with self.j.db:
                self.j.db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (job, 1, "done", body))
        self.assertEqual(self.j.prune(now), 1)
        left = {r["job"] for r in self.j.db.execute("SELECT job FROM attempts")}
        self.assertEqual(left, {"bad-json", "bad-list", "bad-null"})

    def test_prune_drops_the_upload_budget_of_a_pruned_attempt_and_keeps_the_open_one(self):
        now = 10 * lw.RETAIN_MS
        self.add("old", "ready", 1)
        self.add("open", "ready", 1)
        self.assertEqual(self.j.reserve_copy_upload("old", 1), 1)
        self.assertEqual(self.j.reserve_copy_upload("open", 1), 1)
        with self.j.db:
            self.j.db.execute("UPDATE attempts SET status='done' WHERE job='old'")
        self.assertEqual(self.j.prune(now), 1)
        self.assertEqual(self.j.copy_upload_tries("old", 1), 0)
        self.assertEqual(self.j.copy_upload_tries("open", 1), 1)
        left = self.j.db.execute("SELECT job FROM copy_upload_budget").fetchall()
        self.assertEqual([r["job"] for r in left], ["open"])

    def test_missing_workspace_records_one_redacted_failure_without_replay(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        workspace = Path(tmp.name) / "synthetic-media"
        workspace.mkdir()
        fixture = workspace / "synthetic-private-name.txt"
        fixture.write_bytes(b"synthetic")
        j = lw.Journal(Path(tmp.name) / "journal")
        self.addCleanup(j.close)
        transport = Mock()
        w = lw.Worker(j, transport, "dev-media", workspace=workspace)
        assignment = envelope("assignment", "coordinator", w.device, {
            "job_id": "media-hash", "attempt": 1, "fence": 1, "lease_expires_ms": 10000,
            "op": "linux.hash_file", "args": {"path": fixture.name},
        })
        terminal = []
        replies = [[assignment], [], [assignment], []]

        def exchange(path, body):
            self.assertEqual(path, "/v1/exchange")
            terminal.extend(m for m in body["messages"] if m["type"] in ("complete", "fail"))
            return {"results": [{"msg_id": m["msg_id"], "ok": True} for m in body["messages"]],
                    "messages": replies.pop(0)}

        transport.request.side_effect = exchange
        with patch.object(lw, "capabilities", return_value={"device_state": {}}), (
            patch.object(lw.time, "time", return_value=1)
        ):
            w.cycle()  # The fixture exists when the assignment is staged.
            self.assertEqual(j.db.execute("SELECT status FROM attempts").fetchone()[0], "pending")
            fixture.unlink()
            workspace.rmdir()  # Simulate the approved location disappearing before execution.
            w.cycle()  # The coordinator's ACK permits the read, which must fail.
            self.assertEqual(j.db.execute("SELECT status FROM attempts").fetchone()[0], "result")
            workspace.mkdir()
            fixture.write_bytes(b"restored synthetic input")
            w.cycle()  # Replaying the same assignment must not run it after restoration.
            w.cycle()
        self.assertEqual(j.db.execute("SELECT status FROM attempts").fetchone()[0], "done")
        self.assertEqual([m["type"] for m in terminal], ["fail"])
        self.assertEqual(terminal[0]["payload"], {
            "job_id": "media-hash", "attempt": 1, "side_effects": "none",
            "error": {"code": "permission_denied",
                      "message": "Read-only worker refused or could not complete operation"},
        })

    def test_cancel_of_finished_without_result_is_answered(self):
        worker = lw.Worker(self.j, None, "dev-1")
        for status in ("cancelled", "abandoned"):
            self.add("job-" + status, status, 1)
            with self.j.db:
                worker.receive(envelope("cancel", "coordinator", "dev-1",
                                        {"job_id": "job-" + status, "attempt": 1, "reason": "test"}))
        sent = [json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing ORDER BY rowid")]
        self.assertEqual([(m["type"], m["payload"]["state"]) for m in sent], [("cancel_ack", "not_running")] * 2)

    def test_stale_or_misfenced_assignment_fails_without_executing(self):
        now_ms = 5_000_000
        base = {"attempt": 1, "fence": 1, "lease_expires_ms": now_ms + 60_000,
                "op": "linux.hash_text", "args": {"text": "x"}}
        cases = {"job-deadline": dict(base, deadline_ms=now_ms - 1),
                 "job-lease": dict(base, lease_expires_ms=now_ms),
                 "job-fence": dict(base, fence=2)}
        transport = Mock()
        w = lw.Worker(self.j, transport, "dev-stale")
        pending = [envelope("assignment", "coordinator", w.device, dict(a, job_id=job)) for job, a in cases.items()]
        sent = []

        def exchange(path, body):
            sent.extend(body["messages"])
            return {"results": [{"msg_id": m["msg_id"], "ok": True} for m in body["messages"]],
                    "messages": [pending.pop(0)] if pending else []}

        transport.request.side_effect = exchange
        with patch.object(lw, "capabilities", return_value={"device_state": {}}), \
                patch.object(lw.time, "time", return_value=now_ms / 1000), \
                patch.object(lw, "execute") as run:
            for _ in range(12):
                w.cycle()
        run.assert_not_called()
        failed = {m["payload"]["job_id"]: m["payload"] for m in sent if m["type"] == "fail"}
        self.assertEqual(set(failed), set(cases))
        for payload in failed.values():
            self.assertEqual(payload["side_effects"], "none")
            self.assertNotIn("result", payload)
        self.assertEqual([m for m in sent if m["type"] == "complete"], [])

    def test_conflicting_replay_of_an_attempt_is_refused_and_not_stored(self):
        w = lw.Worker(self.j, None, "dev-replay")
        first = {"job_id": "job-r", "attempt": 1, "fence": 1, "lease_expires_ms": 10**13,
                 "op": "linux.hash_text", "args": {"text": "original"}}
        with self.j.db:
            w.receive(envelope("assignment", "coordinator", w.device, first))
        changed = dict(first, args={"text": "different"})
        with self.assertRaisesRegex(lw.WorkerError, "Conflicting assignment replay"):
            with self.j.db:
                w.receive(envelope("assignment", "coordinator", w.device, changed))
        stored = self.j.db.execute("SELECT assignment FROM attempts WHERE job='job-r'").fetchall()
        self.assertEqual([json.loads(r["assignment"]) for r in stored], [first])

    def test_cancel_before_assignment_then_late_assignment_never_runs(self):
        w = lw.Worker(self.j, None, "dev-early")
        base = {"job_id": "job-early", "attempt": 1}
        with self.j.db:
            w.receive(envelope("cancel", "coordinator", "dev-early", dict(base, reason="test")))
        late = dict(base, fence=1, lease_expires_ms=10**13, op="linux.hash_text", args={"text": "x"})
        with self.j.db:
            w.receive(envelope("assignment", "coordinator", "dev-early", late))
        rows = self.j.db.execute("SELECT status,assignment FROM attempts WHERE job='job-early'").fetchall()
        self.assertEqual([(r["status"], r["assignment"]) for r in rows], [("cancelled", None)])
        sent = [json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing ORDER BY rowid")]
        self.assertEqual([(m["type"], m["payload"].get("state")) for m in sent], [("cancel_ack", "not_running")])
        self.assertEqual(w.running(), [])
        self.assertIsNone(self.j.db.execute("SELECT 1 FROM attempts WHERE status IN ('pending','ready')").fetchone())

    def test_cancel_states_are_answered_truthfully(self):
        w = lw.Worker(self.j, None, "dev-states")
        expected = {"pending": ("cancelled", "stopped"), "ready": ("cancelled", "stopped"),
                    "result": ("result", "completed_before_cancel"), "done": ("done", "completed_before_cancel")}
        for status in expected:
            self.add("job-" + status, status, 10**13)
            with self.j.db:
                w.receive(envelope("cancel", "coordinator", "dev-states",
                                   {"job_id": "job-" + status, "attempt": 1, "reason": "test"}))
        for status, (after, state) in expected.items():
            row = self.j.db.execute("SELECT status FROM attempts WHERE job=?", ("job-" + status,)).fetchone()
            self.assertEqual(row["status"], after, status)
        sent = [json.loads(r["body"])["payload"] for r in self.j.db.execute("SELECT body FROM outgoing ORDER BY rowid")]
        self.assertEqual([(p["job_id"], p["state"]) for p in sent],
                         [("job-" + k, v[1]) for k, v in expected.items()])

    def test_repeated_message_id_is_applied_once(self):
        w = lw.Worker(self.j, None, "dev-dup")
        msg = envelope("cancel", "coordinator", "dev-dup", {"job_id": "job-dup", "attempt": 1, "reason": "test"})
        for _ in range(3):
            with self.j.db:
                w.receive(msg)
        self.assertEqual(self.j.db.execute("SELECT COUNT(*) c FROM outgoing").fetchone()["c"], 1)

    def test_revocation_is_persisted_and_blocks_a_restarted_worker(self):
        w = lw.Worker(self.j, Mock(), "dev-revoked")
        self.add("job-ready", "ready", 10**13)
        with self.j.db:
            w.receive(envelope("revoke", "coordinator", "dev-revoked", {"reason": "test"}))
        self.assertTrue(w.revoked)
        path = self.j.path
        self.j.close()
        self.j = lw.Journal(path)
        restarted = lw.Worker(self.j, Mock(), "dev-revoked")
        with patch.object(lw, "execute") as execute:
            with self.assertRaisesRegex(lw.WorkerError, "revoked"):
                restarted.cycle()
            execute.assert_not_called()
        restarted.transport.request.assert_not_called()
        self.assertEqual(self.j.db.execute("SELECT status FROM attempts WHERE job='job-ready'").fetchone()["status"], "ready")

# Runs a real Worker in its own process and stops at a chosen point so the parent can SIGKILL it.
KILLABLE_WORKER = """
import sys, time
sys.path.insert(0, sys.argv[1])
from victorfleet import linux_worker as lw

def pause(*args, **kwargs):
    print("PAUSED", flush=True)
    time.sleep(600)

j = lw.Journal(sys.argv[2])
i = j.identity()
transport = lw.Transport(i["url"], i["fingerprint"], i["credential"])
if sys.argv[3] == "executing":
    lw.execute = pause
else:  # "undelivered": stop before the request that would carry the committed result
    real = transport.request
    def request(path, body):
        if any(m["type"] == "complete" for m in body["messages"]):
            pause()
        return real(path, body)
    transport.request = request
w = lw.Worker(j, transport, i["device_id"])
for _ in range(20):
    w.cycle()
"""

class FakeModel:
    """Stands in for LocalModel; no server or model is involved."""
    model = "victor-local"

    def __init__(self, text="hello", finish="stop", error=None, block=False):
        self.text, self.finish, self.error, self.block = text, finish, error, block
        self.calls, self.stopped = 0, False
        self.started = threading.Event()

    def available(self):
        if isinstance(self.error, lw.local_inference.InferenceError):
            raise self.error

    def complete(self, prompt, max_tokens, seconds, cancelled):
        self.calls += 1
        self.started.set()
        if self.block:
            limit = time.monotonic() + 30
            while not cancelled() and time.monotonic() < limit:
                time.sleep(0.01)
            self.stopped = cancelled()
            return lw.local_inference.InferenceResult("partial", "cancelled", self.model)
        if self.error:
            raise self.error
        return lw.local_inference.InferenceResult(self.text, self.finish, self.model)

class LinuxInferencePolicyTests(unittest.TestCase):
    def job(self, **args):
        return {"op": "inference.run", "args": dict({"model_id": "victor-local", "prompt": "hi"}, **args)}

    def test_not_offered_or_run_without_an_owner_named_model(self):
        self.assertNotIn("inference.run", lw.capabilities()["operations"])
        with self.assertRaises(lw.WorkerError):
            lw.execute(self.job())

    def test_availability_is_reported_from_the_server(self):
        down = FakeModel(error=lw.local_inference.InferenceError("unavailable", "not loaded"))
        self.assertFalse(lw.capabilities(model=down)["operations"]["inference.run"]["available"])
        self.assertTrue(lw.capabilities(model=FakeModel())["operations"]["inference.run"]["available"])
        self.assertEqual(lw.capabilities(model=FakeModel())["operations"]["inference.run"]["model_id"], "victor-local")

    def test_only_the_approved_model_and_bounded_arguments(self):
        model = FakeModel()
        for args in ({"model_id": "other"}, {"prompt": " "}, {"prompt": "x" * 8193}, {"url": "http://example"}):
            with self.assertRaises(lw.WorkerError):
                lw.execute(self.job(**args), model=model)
        self.assertEqual(model.calls, 0)

    def test_result_shape_and_truncation(self):
        run = lambda model: lw.execute(self.job(estimated_bytes=1), model=model)
        self.assertEqual(run(FakeModel()), {"output": "hello", "truncated": False})
        self.assertEqual(run(FakeModel("x" * 2001)), {"output": "x" * 2000, "truncated": True})
        self.assertTrue(run(FakeModel(finish="length"))["truncated"])

    def test_partial_or_failed_generation_is_not_success(self):
        for model, code in ((FakeModel(finish="timeout"), "deadline_exceeded"),
                            (FakeModel(error=lw.local_inference.InferenceError("rejected", "too long")), "too_large")):
            with self.assertRaises(lw.Refused) as caught:
                lw.execute(self.job(), model=model)
            self.assertEqual(caught.exception.code, code)

class LinuxIntegration(unittest.TestCase):
    def setUp(self):
        self.old_umask = os.umask(0o077)
        self.addCleanup(os.umask, self.old_umask)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.svc = FleetService(str(self.root / "server"), {"port": 0, "plan_approval": True}).start()
        self.addCleanup(lambda: self.svc.stop())  # whichever coordinator is current
        self.url = f"https://127.0.0.1:{self.svc.port}"
        self.journals = []
        self.addCleanup(self.close_journals)

    def close_journals(self):
        for j in self.journals:
            j.close()

    def worker(self, name):
        j = lw.Journal(self.root / name)
        self.journals.append(j)
        did = lw.enroll(j, self.url, self.svc.fingerprint, name, self.svc.pairing_payload()["pairing_secret"])
        return lw.Worker(j, lw.Transport(self.url, self.svc.fingerprint, j.identity()["credential"]), did)

    def job(self, pid, key):
        return self.svc.store.one("SELECT * FROM jobs WHERE id=?", (f"{pid}.{key}",))

    def submit_inference(self, w):
        w.cycle()
        return self.svc.coord.submit_plan({"jobs": [{"key": "run", "op": "inference.run", "device": w.device,
            "args": {"model_id": "victor-local", "prompt": "hi"}, "idempotent": True}]}, auto_approve=True)

    def test_inference_job_runs_and_returns_the_answer(self):
        w = self.worker("infer")
        w.model = FakeModel("an answer")
        pid = self.submit_inference(w)
        for _ in range(5):
            w.cycle()
            if self.job(pid, "run")["state"] == "succeeded":
                break
        self.assertEqual(json.loads(self.job(pid, "run")["result_json"]), {"output": "an answer", "truncated": False})
        self.assertEqual(w.model.calls, 1)

    def _gated_worker(self, name):
        w = self.worker(name)
        w.model = FakeModel("an answer")
        w.require_inference_approval = True
        return w

    def _wait_for_inference_approval(self, w, pid):
        for _ in range(8):
            w.cycle()
            if self.job(pid, "run")["state"] == "awaiting_approval":
                return
        self.fail("inference.run never asked for owner approval")

    def test_require_inference_approval_runs_only_after_owner_approval(self):
        w = self._gated_worker("approve-infer")
        pid = self.submit_inference(w)
        self._wait_for_inference_approval(w, pid)
        self.assertEqual(w.model.calls, 0)
        note = self.job(pid, "run")["note"] or ""
        self.assertIn("model=victor-local", note)
        self.assertIn("prompt_chars=2", note)
        self.assertIn("max_tokens=256", note)
        self.assertNotIn("prompt=hi", note)
        w.decide_inference(f"{pid}.run", 1, True)
        for _ in range(6):
            w.cycle()
            if self.job(pid, "run")["state"] == "succeeded":
                break
        self.assertEqual(json.loads(self.job(pid, "run")["result_json"]), {"output": "an answer", "truncated": False})
        self.assertEqual(w.model.calls, 1)

    def test_denied_inference_approval_never_calls_the_local_model(self):
        w = self._gated_worker("deny-infer")
        pid = self.submit_inference(w)
        self._wait_for_inference_approval(w, pid)
        w.decide_inference(f"{pid}.run", 1, False)
        for _ in range(4):
            w.cycle()
            if self.job(pid, "run")["state"] in ("failed", "succeeded"):
                break
        job = self.job(pid, "run")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(w.model.calls, 0)
        self.assertIsNone(job["result_json"])
        err = json.loads(job["error_json"] or "{}")
        self.assertEqual(err.get("code"), "permission_denied")
        self.assertIn("denied", (err.get("message") or "").lower())

    def test_cancelled_inference_approval_never_calls_the_local_model(self):
        w = self._gated_worker("cancel-infer-gate")
        pid = self.submit_inference(w)
        self._wait_for_inference_approval(w, pid)
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.run"), "cancelling")
        for _ in range(4):
            w.cycle()
            if self.job(pid, "run")["state"] == "cancelled":
                break
        self.assertEqual(self.job(pid, "run")["state"], "cancelled")
        self.assertEqual(w.model.calls, 0)
        self.assertIsNone(self.job(pid, "run")["result_json"])

    def test_coordinator_cancel_stops_a_running_generation(self):
        w = self.worker("cancel-infer")
        w.model = FakeModel(block=True)
        pid = self.submit_inference(w)
        cancel = threading.Thread(target=lambda: (w.model.started.wait(20), self.svc.coord.cancel_job(f"{pid}.run")))
        cancel.start()
        for _ in range(5):
            w.cycle()
            if self.job(pid, "run")["state"] == "cancelled":
                break
        cancel.join()
        self.assertTrue(w.model.stopped)
        self.assertEqual(self.job(pid, "run")["state"], "cancelled")
        self.assertIsNone(self.job(pid, "run")["result_json"])

    def test_revocation_stops_a_running_generation_and_the_worker(self):
        w = self.worker("revoke-infer")
        w.model = FakeModel(block=True)
        self.submit_inference(w)
        revoke = threading.Thread(target=lambda: (w.model.started.wait(20), self.svc.coord.revoke_device(w.device)))
        revoke.start()
        with self.assertRaises(lw.WorkerError):
            for _ in range(5):
                w.cycle()
        revoke.join()
        self.assertTrue(w.model.stopped)

    def test_pin_refusal(self):
        with self.assertRaisesRegex(lw.WorkerError, "fingerprint changed"):
            lw.Transport(self.url, "0" * 64).request("/v1/enroll", {})

    def test_two_workers_approval_execution_and_revocation(self):
        a, b = self.worker("pc1"), self.worker("pc2")
        a.cycle(); b.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "a", "op": "linux.hash_text", "args": {"text": "alpha"}, "device": a.device, "idempotent": True},
            {"key": "b", "op": "linux.hash_text", "args": {"text": "beta"}, "device": b.device, "idempotent": True}]})
        self.svc.coord.tick()
        self.assertEqual(self.job(pid, "a")["state"], "queued")
        self.svc.coord.approve_plan(pid)
        for _ in range(5):
            a.cycle(); b.cycle()
            if all(self.job(pid,k)["state"] == "succeeded" for k in ("a","b")):
                break
        for key, value in (("a", b"alpha"), ("b", b"beta")):
            job = self.job(pid, key)
            self.assertEqual(job["state"], "succeeded")
            self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(value).hexdigest())
        self.svc.coord.revoke_device(a.device)
        with self.assertRaises(lw.WorkerError):
            a.cycle()

    def test_restart_preserves_completed_result_without_reexecution(self):
        w = self.worker("restart")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": "abc"}}]}, auto_approve=True)
        for _ in range(5):
            w.cycle()
            if w.j.db.execute("SELECT 1 FROM attempts WHERE status='result'").fetchone():
                break
        self.assertIsNotNone(w.j.db.execute("SELECT 1 FROM attempts WHERE status='result'").fetchone())
        path, did, transport = w.j.path, w.device, w.transport
        self.journals.remove(w.j); w.j.close()
        j = lw.Journal(path); self.journals.append(j)
        restarted = lw.Worker(j, transport, did)
        restarted.cycle()
        self.assertEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertEqual(j.db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_lost_completion_receipt_reconnects_without_reexecuting(self):
        w = self.worker("lost-receipt")
        w.cycle()
        text = "synthetic link-recovery fixture"
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True},
        ]})
        self.svc.coord.approve_plan(pid)
        for _ in range(6):
            w.cycle()
            if w.j.db.execute("SELECT 1 FROM attempts WHERE status='result'").fetchone():
                break
        self.assertEqual(self.job(pid, "hash")["state"], "running")
        transport = w.transport
        delivered = []

        def lose_receipt(path, body):
            completion = [m for m in body["messages"] if m["type"] == "complete"]
            self.assertEqual(len(completion), 1)
            reply = transport.request(path, body)  # Real TLS coordinator commits the result.
            self.assertTrue(any(r.get("ok") and r.get("msg_id") == completion[0]["msg_id"]
                                for r in reply["results"]))
            delivered.extend(completion)
            raise lw.ConnectionLost("synthetic response lost after coordinator commit")

        with patch.object(w, "transport") as broken, patch.object(lw, "execute") as execute:
            broken.request.side_effect = lose_receipt
            with self.assertRaises(lw.ConnectionLost):
                w.cycle()
            execute.assert_not_called()
        job = self.job(pid, "hash")
        expected = {"sha256": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text)}
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]), expected)
        row = w.j.db.execute("SELECT body FROM outgoing WHERE id=?", (delivered[0]["msg_id"],)).fetchone()
        self.assertEqual(json.loads(row["body"]), delivered[0])

        journal_path, device = w.j.path, w.device
        self.journals.remove(w.j)
        w.j.close()
        reopened = lw.Journal(journal_path)
        self.journals.append(reopened)
        recovered = lw.Worker(reopened, transport, device)
        out = []
        real_request = transport.request

        def record_replay(path, body):
            out.extend(m for m in body["messages"] if m["type"] == "complete")
            reply = real_request(path, body)
            self.assertTrue(any(r.get("ok") and r.get("duplicate") and r.get("msg_id") == delivered[0]["msg_id"]
                                for r in reply["results"]))
            return reply

        with patch.object(transport, "request", side_effect=record_replay), patch.object(lw, "execute") as execute:
            recovered.cycle()
            execute.assert_not_called()
        self.assertEqual(out, delivered)
        self.assertEqual(reopened.db.execute("SELECT status FROM attempts").fetchone()["status"], "done")
        self.assertIsNone(reopened.db.execute("SELECT 1 FROM outgoing WHERE id=?",
                                              (delivered[0]["msg_id"],)).fetchone())
        self.assertEqual(json.loads(self.job(pid, "hash")["result_json"]), expected)

    def test_storage_full_while_recording_result_rolls_back_then_recovers(self):
        import sqlite3
        w = self.worker("full")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": "abc"}}]}, auto_approve=True)
        for _ in range(5):
            w.cycle()
            if w.j.db.execute("SELECT 1 FROM attempts WHERE status='pending'").fetchone():
                break
        db = w.j.db
        self.assertIsNotNone(db.execute("SELECT 1 FROM attempts WHERE status='pending'").fetchone())
        # Simulate a full disk at the moment the result is recorded (the queue insert precedes it).
        db.execute("CREATE TEMP TRIGGER full BEFORE UPDATE ON attempts WHEN NEW.status='result' "
                   "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
        with self.assertRaises(sqlite3.Error):
            w.cycle()
        # The failed transaction left no half-recorded result: the ack receipt moved it to ready,
        # but no result row or complete/fail message exists.
        self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()[0], "ready")
        queued = [json.loads(r["body"])["type"] for r in db.execute("SELECT body FROM outgoing")]
        self.assertNotIn("complete", queued)
        self.assertNotIn("fail", queued)
        db.execute("DROP TRIGGER full")
        for _ in range(5):
            w.cycle()
            if self.job(pid, "hash")["state"] == "succeeded":
                break
        self.assertEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_storage_full_while_closing_a_delivered_result_resends_it_without_running_again(self):
        import sqlite3
        w = self.worker("fulldone")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": "abc"}}]}, auto_approve=True)
        db = w.j.db
        # Full disk at the moment the worker would mark the delivered result as done.
        db.execute("CREATE TEMP TRIGGER fulldone BEFORE UPDATE ON attempts WHEN NEW.status='done' "
                   "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
        runs = []
        real_execute = lw.execute
        def counting(*a, **k):
            runs.append(1)
            return real_execute(*a, **k)
        failed = False
        with patch.object(lw, "execute", counting):
            for _ in range(10):
                try:
                    w.cycle()
                except sqlite3.Error:
                    failed = True
                    break
            self.assertTrue(failed, "the full-disk fault never fired")
            # The coordinator already accepted the result; the worker could not record that.
            self.assertEqual(self.job(pid, "hash")["state"], "succeeded")
            self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()[0], "result")
            queued = [json.loads(r["body"])["type"] for r in db.execute("SELECT body FROM outgoing")]
            self.assertIn("complete", queued)
            db.execute("DROP TRIGGER fulldone")
            for _ in range(5):
                w.cycle()
                if db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0]:
                    break
        # The same stored result was sent again and closed; the job did not run a second time.
        self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM outgoing WHERE body LIKE '%\"complete\"%'").fetchone()[0], 0)
        self.assertEqual(sum(runs), 1)
        self.assertEqual(self.job(pid, "hash")["state"], "succeeded")

    def test_storage_full_while_recording_a_cancel_acks_nothing_then_cancels_once_after_recovery(self):
        import sqlite3
        w = self.worker("fullcancel")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": "abc"},
                                                    "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        w.cycle()  # assignment journaled (attempt pending), ACK queued
        db = w.j.db
        self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()[0], "pending")
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.hash"), "cancelling")
        # Full disk at the moment the cancel would be recorded against the attempt.
        db.execute("CREATE TEMP TRIGGER fullcancel BEFORE UPDATE ON attempts WHEN NEW.status='cancelled' "
                   "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
        failed = False
        with patch.object(lw, "execute") as execute:
            for _ in range(5):
                try:
                    w.cycle()
                except sqlite3.Error:
                    failed = True
                    break
            self.assertTrue(failed, "the full-disk fault never fired")
            # Rolled back whole: attempt untouched, no cancel_ack queued, job not yet cancelled.
            self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()[0], "pending")
            queued = [json.loads(r["body"])["type"] for r in db.execute("SELECT body FROM outgoing")]
            self.assertNotIn("cancel_ack", queued)
            self.assertEqual(self.job(pid, "hash")["state"], "cancelling")
            db.execute("DROP TRIGGER fullcancel")
            for _ in range(8):
                w.cycle()
                if self.job(pid, "hash")["state"] == "cancelled":
                    break
            execute.assert_not_called()
        self.assertEqual(self.job(pid, "hash")["state"], "cancelled")
        self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()[0], "cancelled")
        cancelled = self.svc.store.q("SELECT id FROM events WHERE job_id=? AND kind='cancelled'", (f"{pid}.hash",))
        self.assertEqual(len(cancelled), 1)

    def test_storage_full_while_recording_an_assignment_acks_nothing_then_runs_once_after_recovery(self):
        import sqlite3
        w = self.worker("fullrecv")
        w.cycle()
        db = w.j.db
        # A full disk at the moment the assignment would be stored in the journal.
        db.execute("CREATE TEMP TRIGGER fullrecv BEFORE INSERT ON attempts "
                   "BEGIN SELECT RAISE(ABORT, 'database or disk is full'); END")
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": "abc"}}]}, auto_approve=True)
        with self.assertRaises(sqlite3.Error):
            for _ in range(5):
                w.cycle()
        # Nothing was half-recorded: no attempt, no inbox entry (so the coordinator is not told it
        # was received) and no ack or result queued, and the job did not run.
        self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM incoming").fetchone()[0], 0)
        queued = [json.loads(r["body"])["type"] for r in db.execute("SELECT body FROM outgoing")]
        self.assertFalse({"ack", "complete", "fail"} & set(queued))
        self.assertNotEqual(self.job(pid, "hash")["state"], "succeeded")
        db.execute("DROP TRIGGER fullrecv")
        for _ in range(8):
            w.cycle()
            if self.job(pid, "hash")["state"] == "succeeded":
                break
        self.assertEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 1)
        self.assertEqual(db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_impostor_coordinator_gets_neither_credential_nor_result(self):
        w = self.worker("pinned")
        w.cycle()
        text = "synthetic impostor fixture"
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        real_request = w.transport.request
        # Run the job but lose the link before the completion is delivered.
        def drop_complete(path, body):
            if any(m["type"] == "complete" for m in body["messages"]):
                raise lw.ConnectionLost("synthetic outage before delivery")
            return real_request(path, body)
        with patch.object(w.transport, "request", side_effect=drop_complete):
            for _ in range(6):
                try:
                    w.cycle()
                except lw.ConnectionLost:
                    break
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()["status"], "result")
        queued = [r["id"] for r in w.j.db.execute("SELECT id FROM outgoing ORDER BY rowid")]
        self.assertNotEqual(self.job(pid, "hash")["state"], "succeeded")

        # A different coordinator (different certificate) now answers at the worker's address.
        other = FleetService(str(self.root / "impostor"), {"port": 0, "plan_approval": True}).start()
        self.addCleanup(other.stop)
        self.assertNotEqual(other.fingerprint, self.svc.fingerprint)
        w.transport.port = other.port
        with patch("http.client.HTTPSConnection.request", side_effect=AssertionError("payload sent")), \
                patch.object(lw, "execute") as execute:
            with self.assertRaisesRegex(lw.WorkerError, "fingerprint changed") as caught:
                w.cycle()
            execute.assert_not_called()
        # The mismatch is not a retryable outage, and nothing was lost or consumed.
        self.assertNotIsInstance(caught.exception, lw.ConnectionLost)
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()["status"], "result")
        self.assertEqual([r["id"] for r in w.j.db.execute("SELECT id FROM outgoing ORDER BY rowid")][:len(queued)], queued)
        self.assertEqual(other.store.one("SELECT COUNT(*) AS n FROM devices")["n"], 0)

        # Back at the genuine coordinator, the same completion is delivered once, without re-execution.
        w.transport.port = self.svc.port
        with patch.object(lw, "execute") as execute:
            w.cycle()
            execute.assert_not_called()
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(text.encode()).hexdigest())
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()["status"], "done")

    def test_duplicate_identity_is_refused(self):
        w = self.worker("dup")
        before = dict(w.j.identity())
        devices = self.svc.store.one("SELECT COUNT(*) AS n FROM devices")["n"]
        # A second process on the same state directory cannot run beside the first.
        with self.assertRaises(OSError):
            lw.Journal(w.j.path)
        # Re-enrolling over an existing identity is refused locally, before any request is sent.
        with patch.object(lw, "Transport") as transport:
            with self.assertRaisesRegex(lw.WorkerError, "already has an identity"):
                lw.enroll(w.j, self.url, self.svc.fingerprint, "dup2", self.svc.pairing_payload()["pairing_secret"])
            transport.assert_not_called()
        self.assertEqual(w.j.identity(), before)
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) AS n FROM devices")["n"], devices)

    def devices(self):
        return self.svc.store.one("SELECT COUNT(*) AS n FROM devices")["n"]

    def test_enrollment_interrupted_before_reaching_coordinator_can_be_retried(self):
        j = lw.Journal(self.root / "enroll-before")
        self.journals.append(j)
        secret = self.svc.pairing_payload()["pairing_secret"]
        with patch.object(lw.Transport, "request", side_effect=lw.ConnectionLost("down")):
            with self.assertRaises(lw.ConnectionLost):
                lw.enroll(j, self.url, self.svc.fingerprint, "before", secret)
        self.assertEqual(j.identity(), {})
        self.assertEqual(self.devices(), 0)
        # Nothing reached the coordinator, so the same pairing secret still works.
        did = lw.enroll(j, self.url, self.svc.fingerprint, "before", secret)
        self.assertEqual(j.identity()["device_id"], did)
        self.assertEqual(self.devices(), 1)

    def test_enrollment_reply_lost_leaves_no_local_identity_and_secret_is_single_use(self):
        j = lw.Journal(self.root / "enroll-after")
        self.journals.append(j)
        secret = self.svc.pairing_payload()["pairing_secret"]
        real = lw.Transport.request

        def reply_lost(transport, path, body):
            real(transport, path, body)  # the coordinator processed it
            raise lw.ConnectionLost("reply lost")
        with patch.object(lw.Transport, "request", reply_lost):
            with self.assertRaises(lw.ConnectionLost):
                lw.enroll(j, self.url, self.svc.fingerprint, "after", secret)
        # The worker stored no half identity or credential; the coordinator holds one orphan device.
        self.assertEqual(j.identity(), {})
        self.assertEqual(self.devices(), 1)
        # Retrying with the consumed secret is refused and creates no second device.
        with self.assertRaisesRegex(lw.WorkerError, "rejected enrollment"):
            lw.enroll(j, self.url, self.svc.fingerprint, "after", secret)
        self.assertEqual(j.identity(), {})
        self.assertEqual(self.devices(), 1)
        # A fresh pairing secret enrolls; the orphan stays for the owner to revoke.
        did = lw.enroll(j, self.url, self.svc.fingerprint, "after", self.svc.pairing_payload()["pairing_secret"])
        self.assertEqual(j.identity()["device_id"], did)
        self.assertEqual(self.devices(), 2)

    def _restart_coordinator(self):
        """Stop the coordinator and start a new one on the same state directory (new port, same TLS identity)."""
        old_fp = self.svc.fingerprint
        self.svc.stop()
        self.svc = FleetService(str(self.root / "server"), {"port": 0, "plan_approval": True}).start()
        self.assertEqual(self.svc.fingerprint, old_fp)
        self.url = f"https://127.0.0.1:{self.svc.port}"

    def test_coordinator_restart_mid_lease_runs_the_job_once(self):
        w = self.worker("coord-restart")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": "restart me"},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        w.cycle()  # assignment received and journaled; the job is leased to this worker
        self.assertIn(self.job(pid, "hash")["state"], ("assigned", "running"))
        self.assertIsNotNone(w.j.db.execute("SELECT 1 FROM attempts").fetchone())
        self._restart_coordinator()
        w.transport.port = self.svc.port  # the worker reconnects to the same pinned identity
        self.assertIn(self.job(pid, "hash")["state"], ("assigned", "running"))
        runs = []
        real_execute = lw.execute

        def counting(*a, **k):
            runs.append(1)
            return real_execute(*a, **k)

        with patch.object(lw, "execute", side_effect=counting):
            for _ in range(8):
                w.cycle()
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(b"restart me").hexdigest())
        self.assertEqual(len(runs), 1)
        self.assertEqual(w.j.db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_coordinator_restart_after_result_recorded_delivers_it_without_reexecution(self):
        w = self.worker("coord-restart-result")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": "kept"},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        for _ in range(6):
            w.cycle()
            if w.j.db.execute("SELECT 1 FROM attempts WHERE status='result'").fetchone():
                break
        self.assertIsNotNone(w.j.db.execute("SELECT 1 FROM attempts WHERE status='result'").fetchone())
        self.assertEqual(self.job(pid, "hash")["state"], "running")
        self._restart_coordinator()
        w.transport.port = self.svc.port
        with patch.object(lw, "execute") as execute:
            for _ in range(4):
                w.cycle()
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
            execute.assert_not_called()
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(b"kept").hexdigest())

    class _Crash(BaseException):
        """Stands in for a kill -9 between the attempt ACK and the result commit (not caught by the worker)."""

    def _crash_worker_mid_execution(self, name, text):
        w = self.worker(name)
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        crashed = []

        def die(*a, **k):
            crashed.append(1)
            raise self._Crash()

        with patch.object(lw, "execute", side_effect=die):
            with self.assertRaises(self._Crash):
                for _ in range(8):
                    w.cycle()
        self.assertEqual(len(crashed), 1)
        # Nothing was committed for the crashed run: the attempt is still ready, no result was queued.
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()[0], "ready")
        queued = [json.loads(r["body"])["type"] for r in w.j.db.execute("SELECT body FROM outgoing")]
        self.assertNotIn("complete", queued)
        self.assertNotIn("fail", queued)
        path, did, transport = w.j.path, w.device, w.transport
        self.journals.remove(w.j); w.j.close()
        j = lw.Journal(path); self.journals.append(j)
        return pid, j, lw.Worker(j, transport, did)

    def test_worker_crash_mid_execution_repeats_only_the_read_only_job_and_completes_once(self):
        pid, j, restarted = self._crash_worker_mid_execution("crash-mid", "crash me")
        runs = []
        real_execute = lw.execute

        def counting(*a, **k):
            runs.append(1)
            return real_execute(*a, **k)

        with patch.object(lw, "execute", side_effect=counting):
            for _ in range(8):
                restarted.cycle()
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(b"crash me").hexdigest())
        # The documented trade-off: a crash before the result is committed may repeat a bounded read.
        self.assertEqual(len(runs), 1)
        self.assertEqual(j.db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_worker_crash_mid_execution_with_lease_expired_while_down_does_not_execute(self):
        pid, j, restarted = self._crash_worker_mid_execution("crash-expired", "too late")
        row = j.db.execute("SELECT job,n,assignment FROM attempts").fetchone()
        a = json.loads(row["assignment"]); a["lease_expires_ms"] = 1
        with j.db:
            j.db.execute("UPDATE attempts SET assignment=? WHERE job=? AND n=?", (json.dumps(a), row["job"], row["n"]))
        with patch.object(lw, "execute") as execute:
            for _ in range(6):
                restarted.cycle()
            execute.assert_not_called()
        self.assertNotEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertIsNone(self.job(pid, "hash")["result_json"])
        self.assertEqual(j.db.execute("SELECT COUNT(*) FROM attempts WHERE status IN ('result','done')").fetchone()[0], 1)

    def _crash_worker_mid_inference(self, name):
        """Like _crash_worker_mid_execution, but the attempt is an inference.run job."""
        w = self.worker(name)
        w.model = FakeModel("before crash")
        pid = self.submit_inference(w)
        crashed = []

        def die(*a, **k):
            crashed.append(1)
            raise self._Crash()

        with patch.object(lw.Worker, "infer", side_effect=die):
            with self.assertRaises(self._Crash):
                for _ in range(8):
                    w.cycle()
        self.assertEqual(len(crashed), 1)
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()[0], "ready")
        queued = [json.loads(r["body"])["type"] for r in w.j.db.execute("SELECT body FROM outgoing")]
        self.assertNotIn("complete", queued)
        self.assertNotIn("fail", queued)
        path, did, transport = w.j.path, w.device, w.transport
        self.journals.remove(w.j); w.j.close()
        j = lw.Journal(path); self.journals.append(j)
        return pid, j, lw.Worker(j, transport, did, model=FakeModel("after restart"))

    def test_worker_crash_mid_inference_generates_again_once_and_completes_once(self):
        # Same documented trade-off as the read-only jobs: generation has no side effects, so a crash
        # before the result is committed repeats it once while the lease is still valid.
        pid, j, restarted = self._crash_worker_mid_inference("crash-infer")
        for _ in range(8):
            restarted.cycle()
            if self.job(pid, "run")["state"] == "succeeded":
                break
        job = self.job(pid, "run")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]), {"output": "after restart", "truncated": False})
        self.assertEqual(restarted.model.calls, 1)
        self.assertEqual(j.db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_worker_crash_mid_inference_with_lease_expired_while_down_does_not_generate(self):
        pid, j, restarted = self._crash_worker_mid_inference("crash-infer-expired")
        row = j.db.execute("SELECT job,n,assignment FROM attempts").fetchone()
        a = json.loads(row["assignment"]); a["lease_expires_ms"] = 1
        with j.db:
            j.db.execute("UPDATE attempts SET assignment=? WHERE job=? AND n=?", (json.dumps(a), row["job"], row["n"]))
        for _ in range(6):
            restarted.cycle()
        self.assertEqual(restarted.model.calls, 0)
        self.assertNotEqual(self.job(pid, "run")["state"], "succeeded")
        self.assertIsNone(self.job(pid, "run")["result_json"])

    def _sigkill_worker(self, name, text, point):
        """Lease a job to an enrolled worker, run it in a child process and SIGKILL the child at `point`."""
        w = self.worker(name)
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        path, did, transport = w.j.path, w.device, w.transport
        self.journals.remove(w.j); w.j.close()
        child = subprocess.Popen(
            [sys.executable, "-c", KILLABLE_WORKER, str(Path(__file__).resolve().parents[1]), str(path), point],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        try:
            self.assertTrue(select.select([child.stdout], [], [], 60)[0], "worker never reached " + point)
            line = child.stdout.readline()
            if line != b"PAUSED\n":
                child.kill()
                self.fail("worker stopped early: " + child.communicate()[1].decode(errors="replace"))
            with self.assertRaises(BlockingIOError):  # the live process really holds the journal lock
                lw.Journal(path)
        finally:
            child.kill()
            child.communicate()
        self.assertEqual(child.returncode, -signal.SIGKILL)
        j = lw.Journal(path); self.journals.append(j)  # the kernel released the dead worker's lock
        self.assertEqual(j.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        return pid, j, lw.Worker(j, transport, did)

    def test_sigkill_during_execution_reruns_the_read_only_job_and_completes_once(self):
        pid, j, restarted = self._sigkill_worker("kill-exec", "killed mid run", "executing")
        self.assertEqual(j.db.execute("SELECT status FROM attempts").fetchone()[0], "ready")
        queued = [json.loads(r["body"])["type"] for r in j.db.execute("SELECT body FROM outgoing")]
        self.assertNotIn("complete", queued)
        self.assertNotIn("fail", queued)
        runs = []
        real_execute = lw.execute

        def counting(*a, **k):
            runs.append(1)
            return real_execute(*a, **k)

        with patch.object(lw, "execute", side_effect=counting):
            for _ in range(8):
                restarted.cycle()
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(b"killed mid run").hexdigest())
        self.assertEqual(len(runs), 1)
        self.assertEqual([r["status"] for r in j.db.execute("SELECT status FROM attempts")], ["done"])

    def test_sigkill_after_result_commit_delivers_the_stored_result_without_rerunning(self):
        pid, j, restarted = self._sigkill_worker("kill-result", "committed", "undelivered")
        self.assertEqual(j.db.execute("SELECT status FROM attempts").fetchone()[0], "result")
        self.assertEqual(self.job(pid, "hash")["state"], "running")
        with patch.object(lw, "execute") as execute:
            for _ in range(8):
                restarted.cycle()
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
            execute.assert_not_called()
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"])["sha256"], hashlib.sha256(b"committed").hexdigest())
        self.assertEqual([r["status"] for r in j.db.execute("SELECT status FROM attempts")], ["done"])

    def test_assignment_reply_lost_in_transit_is_redelivered_and_runs_once(self):
        """The coordinator sends the assignment, the reply never reaches the worker: nothing is
        journaled, nothing runs, and a later exchange redelivers it so the job runs exactly once."""
        w = self.worker("assign-reply-lost")
        w.cycle()
        text = "synthetic lost-assignment fixture"
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        real_request = w.transport.request
        lost = []

        def lose_assignment_reply(path, body):
            reply = real_request(path, body)  # real TLS coordinator answers
            if not lost and any(m["type"] == "assignment" for m in reply["messages"]):
                lost.append(1)
                raise lw.ConnectionLost("synthetic reply lost after the coordinator sent the assignment")
            return reply

        runs = []
        real_execute = lw.execute

        def counting(*a, **k):
            runs.append(1)
            return real_execute(*a, **k)

        with patch.object(w.transport, "request", side_effect=lose_assignment_reply), \
                patch.object(lw, "execute", side_effect=counting):
            for _ in range(8):
                try:
                    w.cycle()
                except lw.ConnectionLost:
                    # Nothing from the lost reply may exist locally, and nothing ran.
                    self.assertEqual(w.j.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
                    self.assertEqual(w.j.db.execute("SELECT COUNT(*) FROM incoming").fetchone()[0], 0)
                    self.assertEqual(runs, [])
                    continue
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
        self.assertEqual(len(lost), 1)
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]),
                         {"sha256": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text)})
        self.assertEqual(len(runs), 1)
        self.assertEqual(w.j.db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def _ack_loss_fixture(self, name, text):
        w = self.worker(name)
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        return w, pid

    def _run_with_lost_ack(self, w, pid, text, deliver_first):
        """Lose the first exchange that carries the attempt ACK. deliver_first=True: the real
        coordinator processes it and only the reply is lost; False: the request never arrives."""
        real_request = w.transport.request
        lost, acks_seen, runs = [], [], []
        real_execute = lw.execute

        def counting(*a, **k):
            runs.append(1)
            return real_execute(*a, **k)

        def flaky(path, body):
            ack = [m for m in body["messages"] if m["type"] == "ack"]
            acks_seen.extend(ack)
            if ack and not lost:
                lost.append(ack[0])
                if deliver_first:
                    reply = real_request(path, body)
                    self.assertTrue(any(r.get("ok") and r.get("msg_id") == ack[0]["msg_id"]
                                        for r in reply["results"]))
                raise lw.ConnectionLost("synthetic network loss on the attempt ACK exchange")
            return real_request(path, body)

        with patch.object(w.transport, "request", side_effect=flaky), \
                patch.object(lw, "execute", side_effect=counting):
            for _ in range(10):
                try:
                    w.cycle()
                except lw.ConnectionLost:
                    # The ACK stays queued and the read-only job must not run before it is accepted.
                    self.assertEqual(runs, [])
                    self.assertEqual(w.j.db.execute(
                        "SELECT status FROM attempts").fetchone()["status"], "pending")
                    self.assertIsNotNone(w.j.db.execute(
                        "SELECT 1 FROM outgoing WHERE id=?", (lost[0]["msg_id"],)).fetchone())
                    continue
                if self.job(pid, "hash")["state"] == "succeeded":
                    break
        self.assertEqual(len(lost), 1)
        # The same ACK (same msg_id) was retried, not a new one.
        self.assertGreaterEqual(len(acks_seen), 2)
        self.assertEqual({m["msg_id"] for m in acks_seen}, {lost[0]["msg_id"]})
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]),
                         {"sha256": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text)})
        self.assertEqual(len(runs), 1)
        self.assertEqual(w.j.db.execute("SELECT COUNT(*) FROM attempts WHERE status='done'").fetchone()[0], 1)

    def test_attempt_ack_reply_lost_after_coordinator_accepted_runs_once(self):
        text = "synthetic ack-reply-lost fixture"
        w, pid = self._ack_loss_fixture("ack-reply-lost", text)
        self._run_with_lost_ack(w, pid, text, deliver_first=True)

    def test_attempt_ack_request_never_delivered_is_retried_and_runs_once(self):
        text = "synthetic ack-request-lost fixture"
        w, pid = self._ack_loss_fixture("ack-request-lost", text)
        self._run_with_lost_ack(w, pid, text, deliver_first=False)

    def test_message_for_another_device_creates_no_attempt(self):
        a, b = self.worker("target-a"), self.worker("target-b")
        msg = envelope("assignment", "coordinator", b.device,
                       {"job_id": "job-x", "attempt": 1, "lease_expires_ms": 1, "fence": 1,
                        "op": "linux.hash_text", "args": {"text": "x"}})
        with self.assertRaisesRegex(lw.WorkerError, "target mismatch"):
            a.receive(msg)
        self.assertIsNone(a.j.db.execute("SELECT 1 FROM attempts").fetchone())
        self.assertIsNone(a.j.db.execute("SELECT 1 FROM incoming").fetchone())

    def test_cancelled_attempt_never_executes(self):
        w = self.worker("cancel")
        w.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": "abc"}}]}, auto_approve=True)
        w.cycle()
        self.assertIsNotNone(w.j.db.execute("SELECT 1 FROM attempts WHERE status='pending'").fetchone())
        self.svc.coord.cancel_job(f"{pid}.hash")
        for _ in range(4):
            w.cycle()
            if self.job(pid, "hash")["state"] == "cancelled":
                break
        self.assertEqual(self.job(pid, "hash")["state"], "cancelled")
        self.assertIsNone(self.job(pid, "hash")["result_json"])

    def test_lost_cancel_receipt_retries_same_ack_without_running_or_cancelling_twice(self):
        worker = self.worker("cancel-receipt-lost")
        worker.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{
            "key": "hash", "op": "linux.hash_text", "args": {"text": "synthetic"},
            "device": worker.device, "idempotent": True,
        }]})
        self.svc.coord.approve_plan(pid)
        worker.cycle()
        self.assertIsNotNone(worker.j.db.execute(
            "SELECT 1 FROM attempts WHERE status='pending'").fetchone())
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.hash"), "cancelling")
        request = worker.transport.request
        sent_acks = []

        def lose_first_cancel_receipt(path, body):
            reply = request(path, body)
            for msg in body["messages"]:
                if msg["type"] == "cancel_ack":
                    sent_acks.append(msg["msg_id"])
                    if len(sent_acks) == 1:
                        raise lw.ConnectionLost("synthetic reply lost after cancel acknowledgement")
            return reply

        with patch.object(worker.transport, "request", side_effect=lose_first_cancel_receipt), \
                patch.object(lw, "execute") as execute:
            worker.cycle()  # receive cancel and journal cancel_ack
            with self.assertRaises(lw.ConnectionLost):
                worker.cycle()  # coordinator processed the ack; worker missed its receipt
            self.assertEqual(self.job(pid, "hash")["state"], "cancelled")
            self.assertIsNotNone(worker.j.db.execute(
                "SELECT 1 FROM outgoing WHERE id=?", (sent_acks[0],)).fetchone())
            worker.cycle()  # exact same ack is accepted without applying cancellation again
            execute.assert_not_called()

        self.assertEqual(sent_acks, [sent_acks[0]] * 2)
        self.assertIsNone(worker.j.db.execute(
            "SELECT 1 FROM outgoing WHERE id=?", (sent_acks[0],)).fetchone())
        self.assertEqual(worker.j.db.execute("SELECT status FROM attempts").fetchone()[0], "cancelled")
        self.assertIsNone(self.job(pid, "hash")["result_json"])
        cancelled = self.svc.store.q("SELECT id FROM events WHERE job_id=? AND kind='cancelled'", (f"{pid}.hash",))
        self.assertEqual(len(cancelled), 1)

    def test_completion_request_never_delivered_is_retried_without_reexecution(self):
        """The result is journaled, but the request carrying it never reaches the coordinator
        (unlike the lost-receipt case, the coordinator has not seen it). The same message is
        retried and delivered once; the read-only job is not executed again."""
        w = self.worker("completion-request-lost")
        w.cycle()
        text = "synthetic completion-request-lost fixture"
        pid = self.svc.coord.submit_plan({"jobs": [
            {"key": "hash", "op": "linux.hash_text", "args": {"text": text},
             "device": w.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        for _ in range(6):
            w.cycle()
            if w.j.db.execute("SELECT 1 FROM attempts WHERE status='result'").fetchone():
                break
        self.assertEqual(self.job(pid, "hash")["state"], "running")
        real_request = w.transport.request
        sent = []

        def drop_first_completion(path, body):
            completion = [m for m in body["messages"] if m["type"] == "complete"]
            sent.extend(completion)
            if completion and len(sent) == 1:
                raise lw.ConnectionLost("synthetic loss before the coordinator saw the completion")
            return real_request(path, body)

        with patch.object(w.transport, "request", side_effect=drop_first_completion), \
                patch.object(lw, "execute") as execute:
            with self.assertRaises(lw.ConnectionLost):
                w.cycle()
            # The coordinator never saw it, so the job is still running; the journal keeps it.
            self.assertEqual(self.job(pid, "hash")["state"], "running")
            self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()["status"], "result")
            self.assertIsNotNone(w.j.db.execute(
                "SELECT 1 FROM outgoing WHERE id=?", (sent[0]["msg_id"],)).fetchone())
            w.cycle()
            execute.assert_not_called()
        self.assertEqual({m["msg_id"] for m in sent}, {sent[0]["msg_id"]})
        self.assertEqual(len(sent), 2)
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]),
                         {"sha256": hashlib.sha256(text.encode()).hexdigest(), "bytes": len(text)})
        self.assertEqual(w.j.db.execute("SELECT status FROM attempts").fetchone()["status"], "done")
        self.assertIsNone(w.j.db.execute(
            "SELECT 1 FROM outgoing WHERE id=?", (sent[0]["msg_id"],)).fetchone())

    def test_cancel_ack_request_never_delivered_is_retried_and_cancels_once(self):
        worker = self.worker("cancel-request-lost")
        worker.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{
            "key": "hash", "op": "linux.hash_text", "args": {"text": "synthetic"},
            "device": worker.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        worker.cycle()
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.hash"), "cancelling")
        real_request = worker.transport.request
        sent = []

        def drop_first_cancel_ack(path, body):
            acks = [m for m in body["messages"] if m["type"] == "cancel_ack"]
            sent.extend(acks)
            if acks and len(sent) == 1:
                raise lw.ConnectionLost("synthetic loss before the coordinator saw the cancel ack")
            return real_request(path, body)

        with patch.object(worker.transport, "request", side_effect=drop_first_cancel_ack), \
                patch.object(lw, "execute") as execute:
            for _ in range(6):
                try:
                    worker.cycle()
                except lw.ConnectionLost:
                    # The coordinator has not seen the ack: still cancelling, ack stays queued.
                    self.assertEqual(self.job(pid, "hash")["state"], "cancelling")
                    self.assertIsNotNone(worker.j.db.execute(
                        "SELECT 1 FROM outgoing WHERE id=?", (sent[0]["msg_id"],)).fetchone())
                    continue
                if self.job(pid, "hash")["state"] == "cancelled":
                    break
            execute.assert_not_called()
        self.assertEqual(self.job(pid, "hash")["state"], "cancelled")
        self.assertGreaterEqual(len(sent), 2)
        self.assertEqual({m["msg_id"] for m in sent}, {sent[0]["msg_id"]})
        self.assertIsNone(self.job(pid, "hash")["result_json"])
        self.assertEqual(worker.j.db.execute("SELECT status FROM attempts").fetchone()[0], "cancelled")
        cancelled = self.svc.store.q("SELECT id FROM events WHERE job_id=? AND kind='cancelled'", (f"{pid}.hash",))
        self.assertEqual(len(cancelled), 1)

    def test_cancel_reply_lost_in_transit_is_redelivered_and_never_runs(self):
        """The coordinator sends the cancel, but the reply carrying it never reaches the worker.
        Nothing from that reply is journaled and nothing runs; the next exchange redelivers the
        cancel, the attempt is cancelled once and the job never executes."""
        worker = self.worker("cancel-reply-lost")
        worker.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{
            "key": "hash", "op": "linux.hash_text", "args": {"text": "synthetic"},
            "device": worker.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        worker.cycle()  # assignment journaled, ACK queued
        self.assertIsNotNone(worker.j.db.execute(
            "SELECT 1 FROM attempts WHERE status='pending'").fetchone())
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.hash"), "cancelling")
        real_request = worker.transport.request
        lost, cancels_seen = [], []

        def lose_cancel_reply(path, body):
            reply = real_request(path, body)  # real TLS coordinator answers
            cancels = [m for m in reply["messages"] if m["type"] == "cancel"]
            cancels_seen.extend(cancels)
            if cancels and not lost:
                lost.append(cancels[0]["msg_id"])
                raise lw.ConnectionLost("synthetic reply lost after the coordinator sent the cancel")
            return reply

        with patch.object(worker.transport, "request", side_effect=lose_cancel_reply), \
                patch.object(lw, "execute") as execute:
            for _ in range(8):
                try:
                    worker.cycle()
                except lw.ConnectionLost:
                    # Nothing from the lost reply exists locally: no cancel recorded, no cancel_ack queued.
                    self.assertEqual(worker.j.db.execute("SELECT status FROM attempts").fetchone()[0], "pending")
                    self.assertIsNone(worker.j.db.execute("SELECT 1 FROM incoming WHERE id=?", (lost[0],)).fetchone())
                    self.assertFalse(any(json.loads(r["body"])["type"] == "cancel_ack"
                                         for r in worker.j.db.execute("SELECT body FROM outgoing")))
                    self.assertEqual(self.job(pid, "hash")["state"], "cancelling")
                    continue
                if self.job(pid, "hash")["state"] == "cancelled":
                    break
            execute.assert_not_called()
        self.assertEqual(len(lost), 1)
        self.assertGreaterEqual(len(cancels_seen), 2, "the coordinator must redeliver the cancel")
        self.assertEqual(self.job(pid, "hash")["state"], "cancelled")
        self.assertIsNone(self.job(pid, "hash")["result_json"])
        self.assertEqual(worker.j.db.execute("SELECT status FROM attempts").fetchone()[0], "cancelled")
        cancelled = self.svc.store.q("SELECT id FROM events WHERE job_id=? AND kind='cancelled'", (f"{pid}.hash",))
        self.assertEqual(len(cancelled), 1)

    def test_result_delivered_after_the_lease_was_lost_is_rejected_and_not_retried(self):
        """The worker ran the job, but the request carrying the result never reached the coordinator.
        Meanwhile the lease expired and the coordinator gave up on the attempt. When the link returns the
        coordinator rejects the stale result (`stale_attempt`): it is not stored, the worker closes the
        attempt instead of resending forever, and nothing is executed again."""
        worker = self.worker("stale-result")
        worker.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{
            "key": "hash", "op": "linux.hash_text", "args": {"text": "synthetic"},
            "device": worker.device, "idempotent": False}]})
        self.svc.coord.approve_plan(pid)
        real_request = worker.transport.request

        def drop_complete(path, body):
            if any(m["type"] == "complete" for m in body["messages"]):
                raise lw.ConnectionLost("synthetic outage before delivery")
            return real_request(path, body)

        with patch.object(worker.transport, "request", side_effect=drop_complete):
            for _ in range(6):
                try:
                    worker.cycle()
                except lw.ConnectionLost:
                    break
        db = worker.j.db
        self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()["status"], "result")
        # The coordinator loses the attempt: lease expired while the worker was cut off.
        with self.svc.store.tx() as sdb:
            sdb.execute("UPDATE attempts SET lease_expires_ms=1")
        self.svc.coord.tick()
        self.assertNotEqual(self.job(pid, "hash")["state"], "succeeded")
        with patch.object(lw, "execute") as execute:
            for _ in range(4):
                worker.cycle()
            execute.assert_not_called()
        # Stale result refused: no stored result, no success, and the worker stopped resending it.
        self.assertIsNone(self.job(pid, "hash")["result_json"])
        self.assertNotEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertEqual(db.execute("SELECT status FROM attempts").fetchone()["status"], "done")
        types = [json.loads(r["body"])["type"] for r in db.execute("SELECT body FROM outgoing")]
        self.assertNotIn("complete", types)
        self.assertTrue(self.svc.store.one("SELECT 1 FROM events WHERE kind='stale_result_rejected'"))

    def test_revocation_after_assignment_is_journaled_never_runs_the_job(self):
        """The owner revokes the device after the worker journaled an assignment but before it ran.
        The coordinator rejects the credential on the next cycle, the job never executes and no result exists."""
        worker = self.worker("revoke-before-run")
        worker.cycle()
        pid = self.svc.coord.submit_plan({"jobs": [{
            "key": "hash", "op": "linux.hash_text", "args": {"text": "synthetic"},
            "device": worker.device, "idempotent": True}]})
        self.svc.coord.approve_plan(pid)
        worker.cycle()  # assignment journaled, ACK queued; the job has not run yet
        self.assertEqual(worker.j.db.execute("SELECT status FROM attempts").fetchone()[0], "pending")
        self.svc.coord.revoke_device(worker.device)
        with patch.object(lw, "execute") as execute:
            with self.assertRaisesRegex(lw.WorkerError, "rejected enrollment or device credential"):
                worker.cycle()
            execute.assert_not_called()
        self.assertIsNone(self.job(pid, "hash")["result_json"])
        self.assertNotEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertIsNone(worker.j.db.execute(
            "SELECT 1 FROM attempts WHERE status IN ('result','done')").fetchone())

class FakeConnection:
    """Stands in for HTTPSConnection: a fixed peer certificate and one scripted response."""
    def __init__(self, cert=b"cert", status=200, body=b"{}", fail=None):
        self.cert, self.status, self.body, self.fail = cert, status, body, fail
        self.sent = []
        self.closed = False
        self.sock = Mock()
        self.sock.getpeercert.return_value = cert

    def connect(self):
        if self.fail:
            raise self.fail

    def request(self, method, path, data, headers):
        self.sent.append((method, path, data, headers))

    def getresponse(self):
        response = Mock()
        response.status = self.status
        response.read.side_effect = lambda n=-1: self.body if n < 0 else self.body[:n]
        return response

    def close(self):
        self.closed = True

class LinuxTransportTests(unittest.TestCase):
    """Transport.request: the pin is checked before anything is sent, and each HTTP outcome maps to one error type."""
    URL = "https://192.168.1.5:8443"

    def transport(self, conn, credential="secret-credential", pin=None):
        pin = pin or hashlib.sha256(b"cert").hexdigest()
        t = lw.Transport(self.URL, pin, credential)
        patcher = patch.object(lw.http.client, "HTTPSConnection", return_value=conn)
        patcher.start()
        self.addCleanup(patcher.stop)
        return t

    def test_success_sends_credential_after_pin_check_and_closes(self):
        conn = FakeConnection(body=b'{"ok": true}')
        self.assertEqual(self.transport(conn).request("/x", {"a": 1}), {"ok": True})
        method, path, data, headers = conn.sent[0]
        self.assertEqual((method, path, json.loads(data)), ("POST", "/x", {"a": 1}))
        self.assertEqual(headers["Authorization"], "Bearer secret-credential")
        self.assertTrue(conn.closed)

    def test_no_credential_sends_no_authorization_header(self):
        conn = FakeConnection()
        self.transport(conn, credential=None).request("/x", {})
        self.assertNotIn("Authorization", conn.sent[0][3])

    def test_pin_mismatch_sends_nothing_and_closes(self):
        conn = FakeConnection(cert=b"other")
        with self.assertRaises(lw.WorkerError) as cm:
            self.transport(conn).request("/x", {"secret": "payload"})
        self.assertNotIsInstance(cm.exception, lw.ConnectionLost)
        self.assertEqual(conn.sent, [])
        self.assertTrue(conn.closed)

    def test_pin_is_case_insensitive(self):
        conn = FakeConnection(body=b"{}")
        t = self.transport(conn, pin=hashlib.sha256(b"cert").hexdigest().upper())
        self.assertEqual(t.request("/x", {}), {})

    def test_rejected_credential_is_fatal_not_retryable(self):
        for status in (401, 403):
            with self.subTest(status=status):
                with self.assertRaises(lw.WorkerError) as cm:
                    self.transport(FakeConnection(status=status)).request("/x", {})
                self.assertNotIsInstance(cm.exception, lw.ConnectionLost)

    def test_server_errors_are_retryable(self):
        for status in (500, 503):
            with self.subTest(status=status):
                with self.assertRaises(lw.ConnectionLost):
                    self.transport(FakeConnection(status=status)).request("/x", {})

    def test_other_non_200_is_fatal_and_names_the_status(self):
        for status in (204, 301, 400, 404, 429):
            with self.subTest(status=status):
                with self.assertRaises(lw.WorkerError) as cm:
                    self.transport(FakeConnection(status=status)).request("/x", {})
                self.assertNotIsInstance(cm.exception, lw.ConnectionLost)
                self.assertIn(str(status), str(cm.exception))

    def test_response_size_limit_is_exact(self):
        pad = b" " * (lw.MAX_RESPONSE - 2)
        self.assertEqual(self.transport(FakeConnection(body=b"{" + pad + b"}")).request("/x", {}), {})
        with self.assertRaises(lw.WorkerError) as cm:
            self.transport(FakeConnection(body=b"{" + pad + b" }")).request("/x", {})
        self.assertIn("too large", str(cm.exception))

    def test_non_object_json_is_refused(self):
        for body in (b"[]", b'"x"', b"1", b"null"):
            with self.subTest(body=body):
                with self.assertRaises(lw.WorkerError):
                    self.transport(FakeConnection(body=body)).request("/x", {})

    def test_network_failures_become_connection_lost(self):
        for fail in (ConnectionRefusedError("no"), TimeoutError("slow"), lw.http.client.RemoteDisconnected("gone")):
            with self.subTest(fail=type(fail).__name__):
                conn = FakeConnection(fail=fail)
                with self.assertRaises(lw.ConnectionLost):
                    self.transport(conn).request("/x", {})
                self.assertTrue(conn.closed)

    def test_non_finite_numbers_are_never_sent(self):
        conn = FakeConnection()
        with self.assertRaises(ValueError):
            self.transport(conn).request("/x", {"n": float("nan")})
        self.assertEqual(conn.sent, [])

    def test_bad_fingerprint_is_refused_at_construction(self):
        for pin in ("", "abc", "g" * 64, "a" * 63, None, 5):
            with self.subTest(pin=pin):
                with self.assertRaises(lw.WorkerError):
                    lw.Transport(self.URL, pin)

class LinuxJournalSafetyTests(unittest.TestCase):
    """The journal refuses a state directory or file another user could read, replace or redirect."""
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_second_journal_on_the_same_directory_is_refused_until_closed(self):
        first = lw.Journal(self.root / "j")
        with self.assertRaises(OSError):
            lw.Journal(self.root / "j")
        first.close()
        lw.Journal(self.root / "j").close()

    def test_group_or_world_accessible_directory_is_refused(self):
        d = self.root / "open"
        d.mkdir(mode=0o700)
        os.chmod(d, 0o755)
        with self.assertRaises(lw.WorkerError):
            lw.Journal(d)

    def test_symlinked_state_directory_is_refused(self):
        real = self.root / "real"
        real.mkdir(mode=0o700)
        (self.root / "link").symlink_to(real, target_is_directory=True)
        with self.assertRaises(lw.WorkerError):
            lw.Journal(self.root / "link")

    def test_readable_database_file_is_refused_and_lock_released(self):
        lw.Journal(self.root / "j").close()
        os.chmod(self.root / "j" / "worker.db", 0o644)
        with self.assertRaises(lw.WorkerError):
            lw.Journal(self.root / "j")
        os.chmod(self.root / "j" / "worker.db", 0o600)
        lw.Journal(self.root / "j").close()

    def test_symlinked_database_file_is_refused(self):
        lw.Journal(self.root / "j").close()
        db = self.root / "j" / "worker.db"
        elsewhere = self.root / "elsewhere.db"
        db.rename(elsewhere)
        db.symlink_to(elsewhere)
        with self.assertRaises(lw.WorkerError):
            lw.Journal(self.root / "j")

    def test_corrupt_database_is_preserved_and_failed_open_closes_connection(self):
        import sqlite3
        state = self.root / "j"
        lw.Journal(state).close()
        db = state / "worker.db"
        corrupt = b"not a SQLite worker journal" * 64
        db.write_bytes(corrupt)
        opened = []
        real_connect = sqlite3.connect

        def open_database(*args, **kwargs):
            conn = real_connect(*args, **kwargs)
            opened.append(conn)
            self.addCleanup(conn.close)
            return conn

        with patch.object(lw.sqlite3, "connect", side_effect=open_database):
            with self.assertRaises(sqlite3.DatabaseError):
                lw.Journal(state)

        self.assertEqual(db.read_bytes(), corrupt)
        self.assertEqual(len(opened), 1)
        with self.assertRaisesRegex(sqlite3.ProgrammingError, "closed"):
            opened[0].execute("SELECT 1")

        # Refuse the same journal again, rather than retaining the process lock or resetting it.
        with self.assertRaises(sqlite3.DatabaseError):
            lw.Journal(state)

    def test_run_with_lost_journal_requires_enrollment_without_contacting_coordinator(self):
        import contextlib
        import io

        state = self.root / "linux-worker"
        original = lw.Journal(state)
        try:
            original.put({"device_id": "fixture-device", "credential": "synthetic-not-a-token"})
            with original.db:
                original.queue("fixture-device", "complete", {"job_id": "fixture-hash", "attempt": 1,
                    "result": {"bytes": 3, "sha256": hashlib.sha256(b"abc").hexdigest()}})
        finally:
            original.close()
        # Simulate missing media; retain the old fixture so this test does not destroy evidence.
        saved = state.rename(self.root / "saved-fixture")
        error = io.StringIO()
        with patch.object(lw.persistence, "resolve", return_value={"durable": True, "path": str(self.root)}), \
                patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw.os, "umask"), patch.object(lw, "Transport") as transport, \
                patch.object(lw, "enroll") as enroll, contextlib.redirect_stderr(error):
            self.assertEqual(lw.main(["run"]), 2)
        self.assertIn("Enroll a non-revoked worker first", error.getvalue())
        transport.assert_not_called()
        enroll.assert_not_called()

        fresh = lw.Journal(state)
        try:
            self.assertEqual(fresh.identity(), {})
            self.assertEqual(fresh.db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0], 0)
        finally:
            fresh.close()
        parked = lw.Journal(saved)
        try:
            self.assertEqual(parked.db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0], 1)
        finally:
            parked.close()

    def test_identity_survives_close_and_reopen(self):
        j = lw.Journal(self.root / "j")
        j.put({"device_id": "dev-1", "k2": "v2"})
        j.close()
        j = lw.Journal(self.root / "j")
        self.addCleanup(j.close)
        self.assertEqual(j.identity(), {"device_id": "dev-1", "k2": "v2"})

if __name__ == "__main__":
    unittest.main()
