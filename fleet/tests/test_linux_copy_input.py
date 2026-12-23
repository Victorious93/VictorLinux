"""linux.copy_input: a real Linux Worker downloads an input a simulated producer uploaded and uploads it back as its own
result file, against a real local coordinator (TLS + SQLite). Network faults are simulated, not real."""
import hashlib
import http.client
import json
import os
from tempfile import TemporaryDirectory
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_inputs as inputs
from victorfleet import linux_outputs as outputs
from victorfleet import linux_worker as lw
from victorfleet import workflows

DATA = b"PHONE-A-RESULT" * 20000


class CopyInputTests(Base):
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
        self.linux = lw.Worker(self.j, transport, device, inputs=True, outputs=True)
        self.linux.exchange()

    def submit(self, args):
        pid = self.plan(workflows.handoff_plan("produce", {}, lw.COPY_OP, args)["jobs"], auto_approve=True)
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
        self.linux.exchange()
        return pid

    def finish(self, pid):
        self.linux.cycle()
        self.linux.exchange()
        self.tick()
        return self.job(pid, "consume")

    def stored(self, job_id):
        return self.svc.store.q("SELECT * FROM artifacts WHERE job_id=? AND name=?", (job_id, lw.COPY_NAME))

    def test_input_comes_back_as_the_result_file(self):
        pid = self.submit({})
        sha = hashlib.sha256(DATA).hexdigest()
        self.linux.cycle()
        sent = [json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing")]
        complete = [m["payload"] for m in sent if m["type"] == "complete"]
        self.assertEqual(len(complete), 1)
        self.assertEqual(complete[0]["artifacts"], [{"name": lw.COPY_NAME, "size": len(DATA), "sha256": sha}])
        self.linux.exchange()
        self.tick()
        job = self.job(pid, "consume")
        self.assertEqual(job["state"], "succeeded")
        row = self.svc.store.one("SELECT result_json FROM jobs WHERE id=?", (job["id"],))
        self.assertEqual(json.loads(row["result_json"]), {"sha256": sha, "bytes": len(DATA)})
        rows = self.stored(job["id"])
        self.assertEqual([(r["size"], r["sha256"], r["owner_job_final"]) for r in rows], [(len(DATA), sha, 1)])
        self.assertFalse((self.j.path / "input-staging").exists())

    def test_lost_upload_is_retried_and_the_job_still_succeeds(self):
        pid = self.submit({})
        real = outputs.upload_output
        calls = []

        def flaky(*args, **kwargs):
            calls.append(1)
            if len(calls) == 1:
                raise lw.ConnectionLost("cut")
            return real(*args, **kwargs)

        with patch.object(outputs, "upload_output", side_effect=flaky):
            with self.assertRaises(lw.ConnectionLost):
                self.linux.cycle()
            self.assertEqual([r["status"] for r in self.j.db.execute("SELECT status FROM attempts")], ["ready"])
            self.assertFalse((self.j.path / "input-staging").exists())
            job = self.finish(pid)
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(len(self.stored(job["id"])), 1)

    def test_an_upload_that_keeps_failing_fails_the_job_instead_of_looping(self):
        pid = self.submit({})
        with patch.object(outputs, "upload_output", side_effect=lw.ConnectionLost("cut")) as up:
            for _ in range(lw.MAX_UPLOAD_TRIES - 1):
                with self.assertRaises(lw.ConnectionLost):
                    self.linux.cycle()
            self.linux.cycle()  # the last try is turned into a failure
            self.assertEqual(up.call_count, lw.MAX_UPLOAD_TRIES)
        queued = [json.loads(r["body"])["type"] for r in self.j.db.execute("SELECT body FROM outgoing")]
        self.assertIn("fail", queued)
        self.assertNotIn("complete", queued)
        self.assertFalse((self.j.path / "input-staging").exists())
        self.linux.exchange()
        self.tick()
        self.assertEqual(self.job(pid, "consume")["state"], "failed")

    def test_a_full_artifact_store_fails_the_job_after_bounded_tries_and_stores_no_copy(self):
        pid = self.submit({})
        # The producer's file already fills the store; there is room for 10 more bytes only.
        self.svc.cfg["artifact_quota_bytes"] = len(DATA) + 10
        with patch.object(outputs, "upload_output", wraps=outputs.upload_output) as up:
            for _ in range(lw.MAX_UPLOAD_TRIES * 2):
                try:
                    self.linux.cycle()
                except lw.ConnectionLost:
                    continue
                break
            self.assertLessEqual(up.call_count, lw.MAX_UPLOAD_TRIES)
        queued = [json.loads(r["body"])["type"] for r in self.j.db.execute("SELECT body FROM outgoing")]
        self.assertIn("fail", queued)
        self.assertNotIn("complete", queued)
        self.assertFalse((self.j.path / "input-staging").exists())
        self.linux.exchange()
        self.tick()
        job = self.job(pid, "consume")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.stored(job["id"]), [])

    def test_an_input_that_fails_its_checksum_fails_the_job_without_an_upload_or_retry(self):
        pid = self.submit({})
        real = inputs.fetch_input

        def tampered(transport, ref, directory, *a, **k):
            return real(transport, dict(ref, sha256="0" * 64), directory, *a, **k)

        with patch.object(inputs, "fetch_input", side_effect=tampered) as fetch, \
                patch.object(outputs, "upload_output") as up:
            self.linux.cycle()  # a non-retryable WorkerError becomes a failed attempt, not an exception
            self.assertEqual(fetch.call_count, 1)
            up.assert_not_called()
        queued = [json.loads(r["body"])["type"] for r in self.j.db.execute("SELECT body FROM outgoing")]
        self.assertIn("fail", queued)
        self.assertNotIn("complete", queued)
        self.assertFalse((self.j.path / "input-staging").exists())
        self.linux.exchange()
        self.tick()
        job = self.job(pid, "consume")
        self.assertEqual(job["state"], "failed")
        self.assertEqual(self.stored(job["id"]), [])

    def test_cancel_after_download_stops_upload_and_clears_staging(self):
        pid = self.submit({})
        job_id = self.job(pid, "consume")["id"]
        real = inputs.fetch_input

        def download_then_cancel(*args, **kwargs):
            path = real(*args, **kwargs)
            self.svc.coord.cancel_job(job_id)
            return path

        with patch.object(inputs, "fetch_input", side_effect=download_then_cancel), \
             patch.object(outputs, "upload_output") as upload:
            self.linux.cycle()
        upload.assert_not_called()
        queued = [json.loads(r["body"])["type"] for r in self.j.db.execute("SELECT body FROM outgoing")]
        self.assertEqual(queued.count("cancel_ack"), 1)
        self.assertNotIn("complete", queued)
        self.assertNotIn("fail", queued)
        self.assertFalse((self.j.path / "input-staging").exists())
        self.linux.exchange()
        self.tick()
        self.assertEqual(self.job(pid, "consume")["state"], "cancelled")
        self.assertEqual(self.stored(job_id), [])

    def test_cancel_after_a_partial_download_is_not_retried(self):
        pid = self.submit({})
        job_id = self.job(pid, "consume")["id"]
        real_read = http.client.HTTPResponse.read
        reads = []

        def interrupted_read(response, amount=None):
            if amount != 65536:
                return real_read(response, amount)
            reads.append(amount)
            if len(reads) == 1:
                chunk = real_read(response, amount)
                self.assertEqual(chunk, DATA[:amount])
                return chunk
            self.assertEqual(len(list((self.j.path / "input-staging").glob(".partial-*"))), 1)
            self.svc.coord.cancel_job(job_id)
            raise ConnectionResetError("synthetic read interruption")

        with patch.object(http.client.HTTPResponse, "read", interrupted_read), \
             patch.object(outputs, "upload_output") as upload:
            with self.assertRaises(lw.ConnectionLost):
                self.linux.cycle()
            self.assertFalse((self.j.path / "input-staging").exists())
            self.linux.cycle()  # consumes the cancel before retrying any download
            upload.assert_not_called()
        self.assertEqual(len(reads), 2)
        messages = [json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing")]
        self.assertEqual([m["type"] for m in messages], ["cancel_ack"])
        self.assertEqual(self.j.copy_upload_tries(job_id, 1), 0)
        self.linux.exchange()
        self.tick()
        self.assertEqual(self.job(pid, "consume")["state"], "cancelled")
        self.assertEqual(self.stored(job_id), [])

    def test_cancel_arriving_after_the_upload_loses_the_race_and_is_answered_honestly(self):
        """A cancel the coordinator accepts right after the bytes were uploaded is only seen at the next exchange.
        The worker has no check between the upload and the result commit, so the result is sent; it then answers
        the cancel with completed_before_cancel (not a false "stopped"), and the stored copy is kept."""
        pid = self.submit({})
        job_id = self.job(pid, "consume")["id"]
        real = outputs.upload_output

        def upload_then_cancel(*args, **kwargs):
            out = real(*args, **kwargs)
            self.svc.coord.cancel_job(job_id)
            return out

        def queued():
            return [(m["type"], m["payload"].get("state")) for m in
                    (json.loads(r["body"]) for r in self.j.db.execute("SELECT body FROM outgoing"))]

        with patch.object(outputs, "upload_output", side_effect=upload_then_cancel) as up:
            self.linux.cycle()
            self.assertEqual(queued(), [("complete", None)])
            self.linux.cycle()  # delivers the result, receives the cancel, answers it; no second upload
            self.assertEqual(up.call_count, 1)
        self.assertEqual(queued(), [("cancel_ack", "completed_before_cancel")])
        self.assertEqual([r["status"] for r in self.j.db.execute("SELECT status FROM attempts")], ["done"])
        self.assertFalse((self.j.path / "input-staging").exists())
        self.linux.exchange()
        self.tick()
        self.assertEqual(self.job(pid, "consume")["state"], "succeeded")
        self.assertEqual(len(self.stored(job_id)), 1)

    def test_arguments_are_refused_without_downloading(self):
        pid = self.submit({"path": "x"})
        with patch.object(inputs, "fetch_input") as fetch:
            job = self.finish(pid)
        fetch.assert_not_called()
        self.assertNotEqual(job["state"], "succeeded")

    def test_not_offered_without_the_opt_in(self):
        self.assertNotIn(lw.COPY_OP, lw.capabilities(inputs=True)["operations"])
        self.assertIn(lw.COPY_OP, lw.capabilities(outputs=True)["operations"])

    def test_not_run_when_the_worker_did_not_opt_in(self):
        pid = self.submit({})
        self.linux.outputs = False
        with patch.object(outputs, "upload_output") as up:
            self.finish(pid)
        up.assert_not_called()
        self.assertNotEqual(self.job(pid, "consume")["state"], "succeeded")


class PreUploadDecisionTests(unittest.TestCase):
    def test_upload_budget_survives_restart_and_expires_with_attempt(self):
        self.addCleanup(os.umask, os.umask(0o077))
        with TemporaryDirectory() as directory:
            state = Path(directory) / "worker"
            now = int(time.time() * 1000)
            assignment = {"inputs": [{}], "args": {}, "op": lw.COPY_OP,
                          "fence": 1, "lease_expires_ms": now + 60_000}

            def stage(_transport, _ref, directory):
                directory.mkdir()
                file = directory / "synthetic"
                file.write_bytes(b"fixture")
                return file

            with patch.object(inputs, "fetch_input", side_effect=stage) as fetch, \
                 patch.object(outputs, "upload_output", side_effect=lw.ConnectionLost("cut")) as send:
                for index in range(lw.MAX_UPLOAD_TRIES):
                    journal = lw.Journal(state)
                    try:
                        worker = lw.Worker(journal, None, "fixture-device", outputs=True)
                        if index == 0:
                            with journal.db:
                                journal.db.execute("INSERT INTO attempts VALUES (?,?,?,?)",
                                                   ("fixture-job", 1, "ready", json.dumps(assignment)))
                        with patch.object(worker, "exchange"):
                            if index + 1 < lw.MAX_UPLOAD_TRIES:
                                with self.assertRaises(lw.ConnectionLost):
                                    worker.cycle()
                            else:
                                worker.cycle()
                    finally:
                        journal.close()
                journal = lw.Journal(state)
                try:
                    worker = lw.Worker(journal, None, "fixture-device", outputs=True)
                    with patch.object(worker, "exchange"):
                        worker.cycle()
                    self.assertEqual(send.call_count, lw.MAX_UPLOAD_TRIES)
                    self.assertEqual(fetch.call_count, lw.MAX_UPLOAD_TRIES)
                    queued = [json.loads(r["body"]) for r in journal.db.execute("SELECT body FROM outgoing")]
                    self.assertEqual(len(queued), 1)
                    self.assertEqual(queued[0]["type"], "fail")
                    self.assertEqual(queued[0]["payload"]["side_effects"], "possible")
                    self.assertEqual(journal.copy_upload_tries("fixture-job", 1), lw.MAX_UPLOAD_TRIES)
                    with journal.db:
                        journal.db.execute("UPDATE attempts SET status='done'")
                    self.assertEqual(journal.prune(now + 60_001 + lw.RETAIN_MS), 1)
                    self.assertEqual(journal.copy_upload_tries("fixture-job", 1), 0)
                finally:
                    journal.close()

    def test_cancel_expiry_and_lost_exchange_stop_before_upload(self):
        for outcome in ("cancelled", "expired", "offline"):
            with self.subTest(outcome=outcome), TemporaryDirectory() as directory:
                journal = lw.Journal(Path(directory) / "worker")
                try:
                    worker = lw.Worker(journal, None, "fixture-device", outputs=True)
                    now = int(time.time() * 1000)
                    assignment = {"inputs": [{}], "args": {}, "lease_expires_ms": now + 10_000}
                    if outcome == "expired":
                        assignment["deadline_ms"] = now - 1
                    with journal.db:
                        journal.db.execute("INSERT INTO attempts VALUES (?,?,?,?)",
                                           ("fixture-job", 1, "ready", json.dumps(assignment)))

                    def stage(_transport, _ref, directory):
                        directory.mkdir()
                        file = directory / "synthetic"
                        file.write_bytes(b"fixture")
                        return file

                    def exchange():
                        if outcome == "offline":
                            raise lw.ConnectionLost("fixture connection lost")
                        if outcome == "cancelled":
                            with journal.db:
                                journal.db.execute("UPDATE attempts SET status='cancelled'")

                    with patch.object(inputs, "fetch_input", side_effect=stage), \
                         patch.object(worker, "exchange", side_effect=exchange) as refresh, \
                         patch.object(outputs, "upload_output") as send:
                        with self.assertRaises(lw.WorkerError):
                            worker.copy_input(assignment, "fixture-job", 1)
                    refresh.assert_called_once()
                    send.assert_not_called()
                    self.assertFalse((journal.path / "input-staging").exists())
                finally:
                    journal.close()


if __name__ == "__main__":
    unittest.main()
