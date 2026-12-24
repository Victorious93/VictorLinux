"""linux_outputs against a real local coordinator (TLS + SQLite); the producing worker is the code under test,
the consumer is simulated. Network faults are simulated, not real."""
import hashlib
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_outputs as outputs
from victorfleet import linux_worker as lw
from victorfleet import workflows

DATA = b"LINUX-RESULT" * 30000


class OutputUploadTests(Base):
    def setUp(self):
        super().setUp()
        self.a = self.worker("a", ops={"produce": {"available": True}})
        self.b = self.worker("b", ops={"consume": {"available": True}})
        self.plan(workflows.handoff_plan("produce", {}, "consume", {})["jobs"], auto_approve=True)
        self.tick()
        self.a.exchange()
        asg = self.a.take("assignment")[0]["payload"]
        self.ids = {"job_id": asg["job_id"], "attempt": asg["attempt"]}
        self.a.exchange([self.a.msg("ack", self.ids)])
        self.src = Path(self.dir) / "output"
        self.src.write_bytes(DATA)

    def transport(self, worker=None, pin=None):
        return lw.Transport(f"https://127.0.0.1:{self.svc.port}", pin or self.svc.fingerprint,
                            (worker or self.a).token)

    def upload(self, **kw):
        return outputs.upload_output(self.transport(kw.pop("worker", None), kw.pop("pin", None)),
                                     kw.pop("job_id", self.ids["job_id"]), kw.pop("attempt", self.ids["attempt"]),
                                     kw.pop("path", self.src), **kw)

    def artifacts(self):
        return self.svc.store.q("SELECT * FROM artifacts WHERE job_id=?", (self.ids["job_id"],))

    def test_upload_is_stored_with_matching_size_and_sha(self):
        aid = self.upload()
        rows = self.artifacts()
        self.assertEqual([(r["id"], r["name"], r["size"], r["sha256"]) for r in rows],
                         [(aid, "output", len(DATA), hashlib.sha256(DATA).hexdigest())])

    def test_resend_replaces_the_same_attempt_and_name(self):
        self.upload()
        self.src.write_bytes(b"second")
        aid = self.upload()
        rows = self.artifacts()
        self.assertEqual([(r["id"], r["size"]) for r in rows], [(aid, 6)])

    def test_another_device_cannot_upload_for_this_attempt(self):
        # The coordinator may answer 4xx or reset the socket before reading the body (see upload_output);
        # either way the upload fails and nothing is stored.
        with self.assertRaises(lw.WorkerError):
            self.upload(worker=self.b)
        self.assertEqual(self.artifacts(), [])

    def test_stale_attempt_number_is_refused(self):
        with self.assertRaises(lw.WorkerError):
            self.upload(attempt=self.ids["attempt"] + 1)
        self.assertEqual(self.artifacts(), [])

    def test_unsafe_inputs_are_refused_before_any_connection(self):
        link = Path(self.dir) / "link"
        link.symlink_to(self.src)
        big = Path(self.dir) / "big"
        big.write_bytes(b"x" * 11)
        fifo = Path(self.dir) / "fifo"
        os.mkfifo(fifo)
        with patch.object(lw.Transport, "connection") as connection:
            cases = [
                dict(path=link), dict(path=fifo), dict(path=Path(self.dir)), dict(path=Path(self.dir) / "missing"),
                dict(path=big, max_bytes=10), dict(name="../x"), dict(name=".."), dict(name="a/b"), dict(name=""),
                dict(job_id="../jobs"), dict(job_id=None), dict(attempt=0), dict(attempt=True), dict(attempt="1")]
            for case in cases:
                with self.subTest(case), self.assertRaises(lw.WorkerError):
                    self.upload(**case)
        connection.assert_not_called()

    def test_wrong_pin_sends_no_request(self):
        with patch("http.client.HTTPSConnection.request") as request:
            with self.assertRaisesRegex(lw.WorkerError, "fingerprint"):
                self.upload(pin="0" * 64)
        request.assert_not_called()
        self.assertEqual(self.artifacts(), [])

    def test_connection_reset_is_retryable_and_the_retry_succeeds(self):
        real = lw.Transport.connection

        def reset(transport):
            c = real(transport)

            def getresponse():
                raise ConnectionResetError("reset")
            c.getresponse = getresponse
            return c
        with patch.object(lw.Transport, "connection", reset):
            with self.assertRaises(lw.ConnectionLost):
                self.upload()
        self.upload()
        self.assertEqual(len(self.artifacts()), 1)

    def test_coordinator_status_codes_are_typed_by_whether_a_retry_can_help(self):
        # Status codes are forced on the response object after the real coordinator answered; not a real coordinator fault.
        real = lw.Transport.connection

        def forced(status):
            def connection(transport):
                c = real(transport)
                original = c.getresponse

                def getresponse():
                    r = original()
                    r.status = status
                    return r
                c.getresponse = getresponse
                return c
            return connection
        for status, error in ((500, lw.ConnectionLost), (503, lw.ConnectionLost),
                              (403, lw.WorkerError), (404, lw.WorkerError), (413, lw.WorkerError)):
            with self.subTest(status=status), patch.object(lw.Transport, "connection", forced(status)):
                with self.assertRaises(error) as caught:
                    self.upload()
                # ConnectionLost is a WorkerError subclass or sibling; a refusal must not be the retryable kind.
                self.assertEqual(status >= 500, isinstance(caught.exception, lw.ConnectionLost))
        self.upload()
        self.assertEqual(len(self.artifacts()), 1)

    def test_answer_that_disagrees_with_what_was_sent_is_not_trusted(self):
        real = lw.Transport.connection

        def liar(transport):
            c = real(transport)
            original = c.getresponse

            def getresponse():
                r = original()
                r.read = lambda n=-1: b'{"artifact_id":"art-1","sha256":"%s","size":%d}' % (b"0" * 64, len(DATA))
                return r
            c.getresponse = getresponse
            return c
        with patch.object(lw.Transport, "connection", liar):
            with self.assertRaisesRegex(lw.WorkerError, "does not match"):
                self.upload()

    def test_consumer_downloads_what_the_linux_worker_uploaded(self):
        self.upload()
        sha = hashlib.sha256(DATA).hexdigest()
        self.a.exchange([self.a.msg("complete", dict(self.ids, result={}, artifacts=[
            {"name": "output", "size": len(DATA), "sha256": sha}]))])
        self.tick()
        self.b.exchange()
        ref = self.b.take("assignment")[0]["payload"]["inputs"][0]
        st, body = self.b.download(ref["artifact_id"])
        self.assertEqual((st, body), (200, DATA))


class OutputLimitTests(unittest.TestCase):
    def test_invalid_output_limits_are_rejected_before_opening_a_file(self):
        with (
            patch.object(outputs.os, "open", side_effect=AssertionError("unexpected file access")) as open_output,
            patch.object(lw.Transport, "connection") as connection,
        ):
            for limit in (-1, outputs.MAX_OUTPUT + 1, True, None):
                with self.subTest(limit=limit), self.assertRaisesRegex(lw.WorkerError, "size limit"):
                    outputs.upload_output(None, "synthetic-job", 1, "unused", max_bytes=limit)
        open_output.assert_not_called()
        connection.assert_not_called()


if __name__ == "__main__":
    unittest.main()
