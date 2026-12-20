"""Per-machine host approval for the Linux worker. No coordinator is contacted when approval fails."""
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import linux_host, linux_worker as lw

MACHINE_A = "aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
MACHINE_B = "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
PIN = "c" * 64
CREDENTIAL = "synthetic-worker-credential-not-a-real-token"
DEVICE = "device-host-bind-1"


class HostFixture(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.state = self.root / "linux-worker"
        self.env = {linux_host.MACHINE_ID_ENV: MACHINE_A}
        self.env_patch = patch.dict(os.environ, self.env, clear=False)
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)

    def persist(self):
        return patch.object(lw.persistence, "resolve",
                            return_value={"durable": True, "path": str(self.root), "writable": True, "reason": "test"})

    def enroll_fixture(self, path=None):
        journal = lw.Journal(path or self.state)
        try:
            journal.put({
                "url": "https://127.0.0.1:9",
                "fingerprint": PIN,
                "device_id": DEVICE,
                "credential": CREDENTIAL,
            })
        finally:
            journal.close()

    def cli(self, argv, machine=MACHINE_A):
        env = {linux_host.MACHINE_ID_ENV: machine}
        stdout, stderr = io.StringIO(), io.StringIO()
        with self.persist(), patch.dict(os.environ, env, clear=False), \
                patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport") as transport, \
                patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = lw.main(argv)
        return code, stdout.getvalue(), stderr.getvalue(), transport


class MachineIdTests(HostFixture):
    def test_reads_etc_machine_id_and_never_uses_hostname(self):
        path = self.root / "machine-id"
        path.write_text(MACHINE_A + "\n")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(linux_host.MACHINE_ID_ENV, None)
            self.assertEqual(linux_host.read_machine_id(env={}, paths=(path,)), MACHINE_A)
        fingerprint = linux_host.machine_fingerprint(machine_id=MACHINE_A)
        self.assertRegex(fingerprint, r"^[0-9a-f]{64}$")
        self.assertNotEqual(fingerprint, MACHINE_A)

    def test_missing_empty_and_unreadable_machine_id_fail_closed(self):
        missing = self.root / "missing-id"
        empty = self.root / "empty-id"
        empty.write_text("\n")
        unreadable = self.root / "unreadable-id"
        unreadable.write_text(MACHINE_A + "\n")
        os.chmod(unreadable, 0)
        self.addCleanup(lambda: os.chmod(unreadable, 0o600) if unreadable.exists() else None)
        with self.assertRaises(linux_host.HostError):
            linux_host.read_machine_id(env={}, paths=(missing,))
        with self.assertRaises(linux_host.HostError):
            linux_host.read_machine_id(env={}, paths=(empty,))
        with self.assertRaises(linux_host.HostError):
            linux_host.read_machine_id(env={linux_host.MACHINE_ID_ENV: ""})
        with self.assertRaises(linux_host.HostError):
            linux_host.read_machine_id(env={linux_host.MACHINE_ID_ENV: "not-a-machine-id"})
        if os.geteuid() != 0:
            with self.assertRaises(linux_host.HostError):
                linux_host.read_machine_id(env={}, paths=(unreadable,))

    def test_hostname_is_not_a_fallback(self):
        with patch("socket.gethostname", return_value="copied-usb-host"):
            with self.assertRaises(linux_host.HostError):
                linux_host.read_machine_id(env={}, paths=(self.root / "no-such-machine-id",))


class ApprovalFileSafetyTests(HostFixture):
    def test_symlink_and_group_or_world_accessible_approval_are_rejected(self):
        self.enroll_fixture()
        policy = linux_host.policy_from_values()
        linux_host.write_approval(self.state, DEVICE, policy,
                                  fingerprint=linux_host.machine_fingerprint(machine_id=MACHINE_A))
        approval = self.state / linux_host.APPROVAL_NAME
        os.chmod(approval, 0o644)
        with self.assertRaises(lw.WorkerError):
            lw.Journal(self.state)
        os.chmod(approval, 0o600)
        elsewhere = self.root / "copied-approval.json"
        approval.rename(elsewhere)
        approval.symlink_to(elsewhere)
        with self.assertRaises((lw.WorkerError, linux_host.HostError)):
            lw.Journal(self.state)
        approval.unlink()
        elsewhere.rename(approval)
        os.chmod(approval, 0o660)
        with self.assertRaises(linux_host.HostError):
            linux_host.load_approval(self.state)


class HostCliTests(HostFixture):
    def test_unapproved_host_refuses_service_start_with_zero_coordinator_contact(self):
        self.enroll_fixture()
        code, _, err, transport = self.cli(["run", "--require-host-approval"])
        self.assertEqual(code, 2)
        self.assertIn("not approved", err)
        transport.assert_not_called()

    def test_copied_state_on_a_different_machine_id_fails_closed(self):
        self.enroll_fixture()
        code, _, _, transport = self.cli(["approve-host"])
        self.assertEqual(code, 0)
        transport.assert_not_called()
        copied_root = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: shutil.rmtree(copied_root, ignore_errors=True))
        shutil.copytree(self.state, copied_root / "linux-worker")
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch.object(lw.persistence, "resolve",
                          return_value={"durable": True, "path": str(copied_root), "writable": True, "reason": "test"}), \
                patch.dict(os.environ, {linux_host.MACHINE_ID_ENV: MACHINE_B}, clear=False), \
                patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport") as copied_transport, \
                patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = lw.main(["run", "--require-host-approval"])
        self.assertEqual(code, 2)
        self.assertIn("does not match", stderr.getvalue())
        copied_transport.assert_not_called()

    def test_same_state_on_an_unfamiliar_usb_host_fails_closed(self):
        self.enroll_fixture()
        self.assertEqual(self.cli(["approve-host"])[0], 0)
        code, _, err, transport = self.cli(["run", "--require-host-approval"], machine=MACHINE_B)
        self.assertEqual(code, 2)
        self.assertIn("does not match", err)
        transport.assert_not_called()

    def test_missing_machine_id_fails_closed_before_coordinator_contact(self):
        self.enroll_fixture()
        self.cli(["approve-host"])
        stdout, stderr = io.StringIO(), io.StringIO()
        with self.persist(), patch.dict(os.environ, {linux_host.MACHINE_ID_ENV: ""}, clear=False), \
                patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport") as transport, \
                patch("sys.stdout", stdout), patch("sys.stderr", stderr):
            code = lw.main(["run", "--require-host-approval"])
        self.assertEqual(code, 2)
        self.assertIn("Machine identity", stderr.getvalue())
        transport.assert_not_called()

    def test_approve_host_allows_start_and_revoke_host_blocks_again(self):
        self.enroll_fixture()
        code, out, _, transport = self.cli(["approve-host"])
        self.assertEqual(code, 0)
        self.assertIn("Host approved", out)
        transport.assert_not_called()
        approval = self.state / linux_host.APPROVAL_NAME
        self.assertTrue(approval.is_file())
        self.assertEqual(stat.S_IMODE(approval.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.state.stat().st_mode), 0o700)

        started = []

        def stop_immediately(worker, sleep=None, backoff=None, keep_going=None):
            started.append(worker.device)

        with self.persist(), patch.dict(os.environ, {linux_host.MACHINE_ID_ENV: MACHINE_A}, clear=False), \
                patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport") as transport, \
                patch.object(lw, "run_forever", side_effect=stop_immediately), \
                patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
            self.assertEqual(lw.main(["run", "--require-host-approval"]), 0)
        self.assertEqual(started, [DEVICE])
        transport.assert_called()

        code, out, _, transport = self.cli(["revoke-host"])
        self.assertEqual(code, 0)
        self.assertIn("revoked", out)
        self.assertFalse(approval.exists())
        transport.assert_not_called()

        code, _, err, transport = self.cli(["run", "--require-host-approval"])
        self.assertEqual(code, 2)
        self.assertIn("not approved", err)
        transport.assert_not_called()

    def test_flag_aliases_approve_revoke_and_health(self):
        self.enroll_fixture()
        code, out, _, _ = self.cli(["--approve-host"])
        self.assertEqual(code, 0)
        self.assertIn("Host approved", out)
        code, out, _, transport = self.cli(["--health", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["host_approval"], "approved")
        transport.assert_not_called()
        code, out, _, _ = self.cli(["--revoke-host"])
        self.assertEqual(code, 0)
        self.assertIn("revoked", out)

    def test_health_reports_unenrolled_unapproved_mismatch_and_approved_without_secrets(self):
        code, out, _, transport = self.cli(["health", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["host_approval"], "unenrolled")
        self.assertFalse(report["enrolled"])
        transport.assert_not_called()

        self.enroll_fixture()
        code, out, err, transport = self.cli(["health", "--json"])
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["host_approval"], "unapproved")
        self.assertTrue(report["enrolled"])
        self.assertTrue(report["coordinator_pin_present"])
        blob = out + err
        self.assertNotIn(CREDENTIAL, blob)
        self.assertNotIn(PIN, blob)
        self.assertNotIn("BEGIN", blob)
        transport.assert_not_called()

        self.cli(["approve-host"])
        code, out, err, _ = self.cli(["health"])
        self.assertEqual(code, 0)
        self.assertIn("host_approval: approved", out)
        self.assertNotIn(CREDENTIAL, out + err)
        self.assertNotIn(PIN, out + err)

        code, out, _, transport = self.cli(["health", "--json"], machine=MACHINE_B)
        self.assertEqual(code, 0)
        report = json.loads(out)
        self.assertEqual(report["host_approval"], "mismatch")
        self.assertNotIn(CREDENTIAL, out)
        transport.assert_not_called()

    def test_foreground_run_without_the_flag_does_not_require_host_approval(self):
        self.enroll_fixture()
        started = []

        def stop_immediately(worker, sleep=None, backoff=None, keep_going=None):
            started.append(True)

        with self.persist(), patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport"), \
                patch.object(lw, "run_forever", side_effect=stop_immediately), \
                patch("sys.stdout", io.StringIO()), patch("sys.stderr", io.StringIO()):
            self.assertEqual(lw.main(["run"]), 0)
        self.assertEqual(started, [True])

    def test_policy_mismatch_refuses_service_start(self):
        self.enroll_fixture()
        self.cli(["approve-host"])
        workspace = self.root / "workspace"
        workspace.mkdir()
        code, _, err, transport = self.cli(["run", "--require-host-approval", "--workspace", str(workspace)])
        self.assertEqual(code, 2)
        self.assertIn("does not match", err)
        transport.assert_not_called()


if __name__ == "__main__":
    unittest.main()
