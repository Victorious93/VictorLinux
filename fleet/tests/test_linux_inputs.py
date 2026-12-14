"""linux_inputs against a real local coordinator (TLS + SQLite); the producing and consuming workers are simulated."""
import os
import stat
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_inputs as inputs
from victorfleet import linux_worker as lw
from victorfleet import workflows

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

    def test_unsafe_references_are_refused_before_any_connection(self):
        with patch.object(lw.Transport, "connection") as connection:
            for change in ({"name": "../x"}, {"name": ".."}, {"name": "a/b"}, {"artifact_id": "../status"},
                           {"artifact_id": None}, {"size": -1}, {"size": True}, {"size": inputs.MAX_INPUT + 1}):
                with self.subTest(change), self.assertRaises(lw.WorkerError):
                    inputs.fetch_input(self.transport(), dict(self.ref, **change), self.staging)
        connection.assert_not_called()

    def test_symlinked_staging_directory_is_refused(self):
        real = Path(self.dir) / "real"
        real.mkdir(mode=0o700)
        self.staging.symlink_to(real)
        with self.assertRaises(lw.WorkerError):
            inputs.fetch_input(self.transport(), self.ref, self.staging)
        self.assertEqual(os.listdir(real), [])


if __name__ == "__main__":
    unittest.main()
