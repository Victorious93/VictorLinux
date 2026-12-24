"""linux_inputs against a real local coordinator (TLS + SQLite); the producing and consuming workers are simulated."""
import hashlib
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_inputs as inputs
from victorfleet import linux_worker as lw
from victorfleet import workflows
from victorfleet.protocol import envelope
from victorfleet.scheduler import Coordinator
from victorfleet.store import Store

DATA = b"PHONE-A-RESULT" * 20000  # several read chunks


class InputFetchTests(Base):
    def setUp(self):
        super().setUp()
        a = self.worker("a", ops={"produce": {"available": True}})
        self.b = self.worker("b", ops={"consume": {"available": True}})
        self.plan(workflows.handoff_plan("produce", {}, "consume", {})["jobs"], auto_approve=True)
        self.tick()
        a.exchange()
        asg = a.take("assignment")[0]["payload"]
        ids = {"job_id": asg["job_id"], "attempt": asg["attempt"]}
        a.exchange([a.msg("ack", ids)])
        st, body, sha = a.upload(asg["job_id"], asg["attempt"], "output", DATA)
        self.assertEqual(st, 200, body)
        a.exchange([a.msg("complete", dict(ids, result={}, artifacts=[
            {"name": "output", "size": len(DATA), "sha256": sha}]))])
        self.tick()
        self.b.exchange()
        self.ref = self.b.take("assignment")[0]["payload"]["inputs"][0]
        self.staging = Path(self.dir) / "staging"

    def transport(self, worker=None, pin=None):
        return lw.Transport(f"https://127.0.0.1:{self.svc.port}", pin or self.svc.fingerprint,
                            (worker or self.b).token)

    def assert_nothing_staged(self):
        self.assertEqual(os.listdir(self.staging) if self.staging.exists() else [], [])

    def test_assigned_input_is_staged_privately_and_verified(self):
        path = inputs.fetch_input(self.transport(), self.ref, self.staging)
        self.assertEqual(path, self.staging / "output")
        self.assertEqual(path.read_bytes(), DATA)
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(os.listdir(self.staging), ["output"])
        with self.assertRaisesRegex(lw.WorkerError, "already staged"):
            inputs.fetch_input(self.transport(), self.ref, self.staging)

    def test_device_without_a_grant_is_refused(self):
        other = self.worker("c", ops={"x": {"available": True}})
        with self.assertRaisesRegex(lw.WorkerError, "refused the input") as raised:
            inputs.fetch_input(self.transport(other), self.ref, self.staging)
        self.assertNotIsInstance(raised.exception, lw.ConnectionLost)
        self.assert_nothing_staged()

    def test_wrong_pin_sends_no_request(self):
        with patch("http.client.HTTPSConnection.request") as request:
            with self.assertRaisesRegex(lw.WorkerError, "fingerprint"):
                inputs.fetch_input(self.transport(pin="0" * 64), self.ref, self.staging)
        request.assert_not_called()
        self.assert_nothing_staged()

    def test_content_that_does_not_match_the_assignment_is_discarded(self):
        for change, error, message in (
                ({"sha256": "0" * 64}, lw.WorkerError, "SHA-256"),
                ({"size": len(DATA) - 1}, lw.WorkerError, "longer"),
                ({"size": len(DATA) + 1}, lw.ConnectionLost, "cut short")):
            with self.subTest(change):
                with self.assertRaisesRegex(error, message):
                    inputs.fetch_input(self.transport(), dict(self.ref, **change), self.staging)
                self.assert_nothing_staged()

    def test_connection_reset_mid_body_is_retryable_and_leaves_nothing(self):
        real = lw.Transport.connection

        def cut(transport):
            c = real(transport)
            original = c.getresponse

            def getresponse():
                response = original()
                reads = []
                read = response.read

                def limited(n=-1):
                    if reads:
                        raise ConnectionResetError("reset mid-body")
                    reads.append(1)
                    return read(n)
                response.read = limited
                return response
            c.getresponse = getresponse
            return c
        with patch.object(lw.Transport, "connection", cut):
            with self.assertRaises(lw.ConnectionLost):
                inputs.fetch_input(self.transport(), self.ref, self.staging)
        self.assert_nothing_staged()
        self.assertEqual(inputs.fetch_input(self.transport(), self.ref, self.staging).read_bytes(), DATA)

    def test_storage_full_while_staging_leaves_nothing(self):
        import errno
        real_write = os.fdopen

        class Full:
            def __init__(self, f):
                self.f = f

            def __enter__(self):
                return self

            def __exit__(self, *a):
                self.f.close()

            def write(self, data):
                raise OSError(errno.ENOSPC, "No space left on device")
        with patch("os.fdopen", lambda fd, mode: Full(real_write(fd, mode))):
            with self.assertRaises(OSError) as raised:
                inputs.fetch_input(self.transport(), self.ref, self.staging)
        self.assertEqual(raised.exception.errno, errno.ENOSPC)
        self.assert_nothing_staged()

    def test_coordinator_errors_are_classified_and_leave_nothing(self):
        """5xx is retryable; any other non-200 answer means the input must not be used. Nothing is staged either way."""
        real = lw.Transport.connection
        for status, error, message in ((500, lw.ConnectionLost, "unavailable"), (503, lw.ConnectionLost, "unavailable"),
                                       (404, lw.WorkerError, "HTTP 404"), (302, lw.WorkerError, "HTTP 302")):
            def forced(transport, status=status):
                c = real(transport)
                original = c.getresponse

                def getresponse():
                    response = original()
                    response.status = status
                    return response
                c.getresponse = getresponse
                return c
            with self.subTest(status), patch.object(lw.Transport, "connection", forced):
                with self.assertRaisesRegex(error, message):
                    inputs.fetch_input(self.transport(), self.ref, self.staging)
                self.assert_nothing_staged()

    def test_unknown_artifact_id_is_refused_by_the_coordinator(self):
        with self.assertRaises(lw.WorkerError):
            inputs.fetch_input(self.transport(), dict(self.ref, artifact_id="a" * 32), self.staging)
        self.assert_nothing_staged()

    def test_an_already_staged_name_is_refused_and_left_untouched(self):
        self.staging.mkdir(mode=0o700)
        existing = self.staging / self.ref["name"]
        existing.write_bytes(b"older copy")
        with self.assertRaisesRegex(lw.WorkerError, "already staged"):
            inputs.fetch_input(self.transport(), self.ref, self.staging)
        self.assertEqual(existing.read_bytes(), b"older copy")
        self.assertEqual(os.listdir(self.staging), [self.ref["name"]])

    def test_unsafe_references_are_refused_before_any_connection(self):
        with patch.object(lw.Transport, "connection") as connection:
            for change in ({"name": "../x"}, {"name": ".."}, {"name": "a/b"}, {"artifact_id": "../status"},
                           {"artifact_id": None}, {"size": -1}, {"size": True}, {"size": inputs.MAX_INPUT + 1}):
                with self.subTest(change), self.assertRaises(lw.WorkerError):
                    inputs.fetch_input(self.transport(), dict(self.ref, **change), self.staging)
        connection.assert_not_called()

    def test_body_longer_or_shorter_than_declared_is_never_kept(self):
        # The assignment's size is enforced both ways: extra bytes are refused for good (WorkerError),
        # missing bytes are a cut-short download the worker may retry (ConnectionLost).
        with self.assertRaisesRegex(lw.WorkerError, "longer than the assignment declared"):
            inputs.fetch_input(self.transport(), dict(self.ref, size=len(DATA) - 1), self.staging)
        self.assert_nothing_staged()
        with self.assertRaisesRegex(lw.ConnectionLost, "cut short"):
            inputs.fetch_input(self.transport(), dict(self.ref, size=len(DATA) + 1), self.staging)
        self.assert_nothing_staged()
        # The honest reference still works afterwards: a refusal leaves no marker behind.
        self.assertEqual(inputs.fetch_input(self.transport(), self.ref, self.staging).read_bytes(), DATA)

    def test_symlinked_staging_directory_is_refused(self):
        real = Path(self.dir) / "real"
        real.mkdir(mode=0o700)
        self.staging.symlink_to(real)
        with self.assertRaises(lw.WorkerError):
            inputs.fetch_input(self.transport(), self.ref, self.staging)
        self.assertEqual(os.listdir(real), [])


class HashInputTests(Base):
    """A real Worker consumes an input that a simulated producer uploaded."""

    def setUp(self):
        super().setUp()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.a = self.worker("a", ops={"produce": {"available": True}})
        self.j = lw.Journal(Path(self.dir) / "linux-worker")
        self.addCleanup(self.j.close)
        url = f"https://127.0.0.1:{self.svc.port}"
        device = lw.enroll(self.j, url, self.svc.fingerprint, "linux",
                           self.svc.pairing_payload()["pairing_secret"])
        transport = lw.Transport(url, self.svc.fingerprint, self.j.identity()["credential"])
        self.linux = lw.Worker(self.j, transport, device, inputs=True)
        self.linux.exchange()

    def submit(self, args):
        pid = self.plan(workflows.handoff_plan("produce", {}, lw.INPUT_OP, args)["jobs"], auto_approve=True)
        pid = pid["plan_id"] if isinstance(pid, dict) else pid
        self.tick()
        self.a.exchange()
        asg = self.a.take("assignment")[0]["payload"]
        ids = {"job_id": asg["job_id"], "attempt": asg["attempt"]}
        self.a.exchange([self.a.msg("ack", ids)])
        st, body, sha = self.a.upload(asg["job_id"], asg["attempt"], "output", DATA)
        self.assertEqual(st, 200, body)
        self.a.exchange([self.a.msg("complete", dict(ids, result={}, artifacts=[
            {"name": "output", "size": len(DATA), "sha256": sha}]))])
        self.tick()
        self.linux.exchange()  # receives the assignment; the next cycle acknowledges and runs it
        return pid

    def finish(self, pid):
        self.linux.cycle()
        self.linux.exchange()
        self.tick()
        return self.job(pid, "consume")

    def test_input_is_hashed_and_the_copy_is_deleted(self):
        pid = self.submit({})
        stale = self.j.path / "input-staging"  # as left by a process killed mid-download
        stale.mkdir(mode=0o700)
        (stale / "output").write_bytes(b"stale")
        job = self.finish(pid)
        self.assertEqual(job["state"], "succeeded")
        row = self.svc.store.one("SELECT result_json FROM jobs WHERE id=?", (job["id"],))
        self.assertEqual(json.loads(row["result_json"]),
                         {"sha256": hashlib.sha256(DATA).hexdigest(), "bytes": len(DATA)})
        self.assertFalse(stale.exists())

    def test_interrupted_download_keeps_the_attempt_for_a_retry(self):
        pid = self.submit({})
        with patch.object(inputs, "fetch_input", side_effect=lw.ConnectionLost("cut")):
            with self.assertRaises(lw.ConnectionLost):
                self.linux.cycle()
        self.assertEqual([r["status"] for r in self.j.db.execute("SELECT status FROM attempts")], ["ready"])
        self.assertEqual(self.finish(pid)["state"], "succeeded")

    def test_cancel_during_download_discards_the_result_and_the_copy(self):
        pid = self.submit({})
        real_fetch = inputs.fetch_input
        job_id = self.job(pid, "consume")["id"]

        def fetch_then_cancel(*args, **kwargs):
            path = real_fetch(*args, **kwargs)  # the download finishes, then the owner cancels
            self.assertEqual(self.coord.cancel_job(job_id), "cancelling")
            self.linux.exchange()  # the worker receives the cancel while its attempt is still running
            return path

        with patch.object(inputs, "fetch_input", side_effect=fetch_then_cancel):
            self.linux.cycle()
        self.assertEqual([r["status"] for r in self.j.db.execute("SELECT status FROM attempts")], ["cancelled"])
        queued = [json.loads(r["body"])["type"] for r in self.j.db.execute("SELECT body FROM outgoing")]
        self.assertIn("cancel_ack", queued)
        self.assertNotIn("complete", queued)
        self.assertNotIn("fail", queued)
        self.assertFalse((self.j.path / "input-staging").exists())
        self.linux.exchange()
        self.tick()
        self.assertEqual(self.job(pid, "consume")["state"], "cancelled")

    def test_arguments_are_refused_without_downloading(self):
        pid = self.submit({"path": "x"})
        with patch.object(inputs, "fetch_input") as fetch:
            job = self.finish(pid)
        fetch.assert_not_called()
        self.assertNotEqual(job["state"], "succeeded")

    def test_not_offered_without_the_opt_in(self):
        self.assertNotIn(lw.INPUT_OP, lw.capabilities()["operations"])
        self.assertIn(lw.INPUT_OP, lw.capabilities(inputs=True)["operations"])


class ChecksumReceiptTests(unittest.TestCase):
    def test_coordinator_matches_report_to_approved_artifact(self):
        sha = hashlib.sha256(DATA).hexdigest()
        for result, missing, expected in (
            ({"sha256": sha, "bytes": len(DATA)}, False, "succeeded"),
            ({"sha256": "0" * 64, "bytes": len(DATA)}, False, "failed"),
            ({"sha256": sha, "bytes": len(DATA) + 1}, False, "failed"),
            ({"sha256": sha, "bytes": len(DATA), "extra": "private fixture"}, False, "failed"),
            ({"sha256": sha, "bytes": len(DATA)}, True, "failed"),
        ):
            with self.subTest(result=result, missing=missing), tempfile.TemporaryDirectory() as tmp:
                store = Store(tmp)
                try:
                    coord = Coordinator(store, {"plan_approval": True})
                    worker = {"id": "fixture-worker"}

                    def receive(kind, payload):
                        return coord.handle(worker, envelope(kind, worker["id"], "coordinator", payload))

                    with store.tx() as db:
                        db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) "
                                   "VALUES(?,?,?,?,?,?)",
                                   (worker["id"], "Fixture", "fixture-key", "fixture-pin", "fixture-token",
                                    coord.now()))
                    receive("hello", {"capabilities": lw.capabilities(inputs=True),
                                      "app_version": "fixture-1", "running": []})

                    def stage(owner_coord, job):
                        workflows._put_artifact(owner_coord, job["id"], "output", DATA)
                        return {}

                    coord.local_handlers["coordinator.fixture"] = stage
                    spec = workflows.handoff_plan("coordinator.fixture", {}, lw.INPUT_OP, {})
                    plan = coord.submit_plan(spec, auto_approve=False)
                    coord.tick()
                    self.assertEqual(coord.drain(worker["id"]), [])
                    coord.approve_plan(plan)
                    coord.tick()
                    messages = coord.drain(worker["id"])
                    assignments = [m["payload"] for m in messages if m["type"] == "assignment"]
                    self.assertEqual(len(assignments), 1)
                    assigned = assignments[0]
                    self.assertEqual(assigned["inputs"][0]["sha256"], sha)
                    self.assertEqual(assigned["inputs"][0]["size"], len(DATA))
                    ids = {"job_id": assigned["job_id"], "attempt": assigned["attempt"]}
                    receive("ack", ids)
                    if missing:
                        with store.tx() as db:
                            db.execute("DELETE FROM artifacts WHERE id=?", (assigned["inputs"][0]["artifact_id"],))
                    receive("complete", dict(ids, result=result))
                    row = store.one("SELECT state,result_json,error_json FROM jobs WHERE id=?", (ids["job_id"],))
                    self.assertEqual(row["state"], expected)
                    if expected == "succeeded":
                        self.assertEqual(json.loads(row["result_json"]), result)
                    else:
                        self.assertIsNone(row["result_json"])
                        self.assertEqual(json.loads(row["error_json"])["message"],
                                         "Checksum receipt did not match the assigned artifact")
                        self.assertNotIn("private fixture", row["error_json"])
                    attempt = store.one("SELECT n,state FROM attempts WHERE job_id=?", (ids["job_id"],))
                    self.assertEqual(dict(attempt), {"n": 1, "state": "done"})
                finally:
                    store.close()


if __name__ == "__main__":
    unittest.main()
