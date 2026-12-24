"""Opt-in owner-approved Linux worker development jobs.

Uses a real local coordinator (TLS + SQLite) and a synthetic Stage 2A workspace.
These are software tests only: no ISO boot and no physical PC.
"""
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import linux_worker as lw
from victorfleet.dev_jobs import probe_sandbox
from victorfleet.dev_workspace import prepare
from victorfleet.server import FleetService


def git(path, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "-C", str(path), *args],
        stderr=subprocess.DEVNULL, text=True,
    ).strip()


def sandbox_ready():
    return probe_sandbox()["network_isolation_available"]


class WorkspaceFixture:
    def prepare_workspace(self, base):
        self.repo = Path(base) / "source"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        (self.repo / "app.txt").write_text("original\n")
        (self.repo / "ok.py").write_text("VALUE = 1\n")
        git(self.repo, "add", "app.txt", "ok.py")
        git(self.repo, "commit", "-qm", "initial")
        commit = git(self.repo, "rev-parse", "HEAD")
        record = prepare(Path(base) / "workspaces", self.repo, commit, "worker-dev")
        self.workspace = Path(record["checkout"]).parent
        self.checkout = Path(record["checkout"])
        return self.workspace


class DevJobPolicyTests(unittest.TestCase, WorkspaceFixture):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.prepare_workspace(self.base)

    def test_default_session_does_not_offer_or_run_dev_jobs(self):
        self.assertNotIn(lw.DEV_OP, lw.capabilities()["operations"])
        self.assertNotIn(lw.DEV_OP, lw.capabilities(workspace=self.base)["operations"])
        with self.assertRaisesRegex(lw.WorkerError, "owner opt-in"):
            lw.execute({"op": lw.DEV_OP, "args": {"profile": "git-status"}})

    def test_opt_in_capabilities_advertise_dev_run(self):
        ops = lw.capabilities(dev_workspace=self.workspace)["operations"]
        self.assertEqual(ops[lw.DEV_OP], {"available": True, "granted": True})

    def test_cli_flag_combinations_fail_closed(self):
        persist = patch.object(lw.persistence, "resolve",
                               return_value={"durable": True, "path": str(self.base), "writable": True, "reason": "test"})
        cases = (
            (["run", "--allow-dev-jobs"], "--allow-dev-jobs needs --dev-workspace"),
            (["run", "--dev-workspace", str(self.workspace)], "--dev-workspace needs --allow-dev-jobs"),
            (["run", "--allow-unsandboxed-local"], "--allow-unsandboxed-local needs --allow-dev-jobs"),
        )
        for argv, message in cases:
            err = io.StringIO()
            with persist, patch.object(lw.os, "geteuid", return_value=1000), \
                    patch.object(lw, "Transport") as transport, patch("sys.stderr", err), \
                    patch("sys.stdout", io.StringIO()):
                self.assertEqual(lw.main(argv), 2, argv)
            self.assertIn(message, err.getvalue())
            transport.assert_not_called()

    def enroll_cli_fixture(self):
        journal = lw.Journal(self.base / "linux-worker")
        try:
            journal.put({
                "url": "https://127.0.0.1:9",
                "fingerprint": "c" * 64,
                "device_id": "device-dev-cli",
                "credential": "synthetic-worker-credential-not-a-real-token",
            })
        finally:
            journal.close()

    def test_cli_refuses_an_unprepared_or_missing_workspace(self):
        persist = patch.object(lw.persistence, "resolve",
                               return_value={"durable": True, "path": str(self.base), "writable": True, "reason": "test"})
        self.enroll_cli_fixture()
        missing = self.base / "missing-workspace"
        err = io.StringIO()
        with persist, patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport") as transport, patch("sys.stderr", err), \
                patch("sys.stdout", io.StringIO()):
            self.assertEqual(lw.main(["run", "--allow-dev-jobs", "--dev-workspace", str(missing)]), 2)
        self.assertTrue(err.getvalue().startswith("ERROR:"))
        transport.assert_not_called()
        bare = self.base / "not-a-workspace"
        bare.mkdir(mode=0o700)
        err = io.StringIO()
        with persist, patch.object(lw.os, "geteuid", return_value=1000), \
                patch.object(lw, "Transport") as transport, patch("sys.stderr", err), \
                patch("sys.stdout", io.StringIO()):
            self.assertEqual(lw.main(["run", "--allow-dev-jobs", "--dev-workspace", str(bare)]), 2)
        transport.assert_not_called()

    def test_parse_rejects_unknown_profiles_commands_and_extra_keys(self):
        for args in (
            {"profile": "bash"},
            {"profile": "git-status", "command": "id"},
            {"profile": "python-compile", "args": ["../ok.py"]},
            {"profile": "python-compile", "args": ["/etc/passwd"]},
            {"profile": "unittest", "args": ["-c", "print(1)"]},
            {"profile": "git-status", "args": "status"},
            {"profile": "git-status", "timeout": 0},
            {"command": "git status"},
        ):
            with self.subTest(args=args):
                with self.assertRaises(lw.Refused):
                    lw.preflight_dev_job(self.workspace, args)

    def test_approval_reason_omits_workspace_paths(self):
        reason = lw.dev_approval_reason({"profile": "git-status", "args": [], "timeout": 30})
        self.assertIn("profile=git-status", reason)
        self.assertIn("timeout=30", reason)
        self.assertNotIn(str(self.workspace), reason)


class DevJobIntegration(unittest.TestCase, WorkspaceFixture):
    def setUp(self):
        self.old_umask = os.umask(0o077)
        self.addCleanup(os.umask, self.old_umask)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.prepare_workspace(self.root)
        self.svc = FleetService(str(self.root / "server"), {"port": 0, "plan_approval": True}).start()
        self.addCleanup(lambda: self.svc.stop())
        self.url = f"https://127.0.0.1:{self.svc.port}"
        self.journals = []
        self.addCleanup(self.close_journals)

    def close_journals(self):
        for journal in self.journals:
            journal.close()

    def worker(self, name, dev=True):
        journal = lw.Journal(self.root / name)
        self.journals.append(journal)
        device = lw.enroll(journal, self.url, self.svc.fingerprint, name, self.svc.pairing_payload()["pairing_secret"])
        kwargs = {}
        if dev:
            kwargs["dev_workspace"] = self.workspace
            if not sandbox_ready():
                kwargs["allow_unsandboxed_local"] = True
        return lw.Worker(journal, lw.Transport(self.url, self.svc.fingerprint, journal.identity()["credential"]),
                         device, **kwargs)

    def job(self, pid, key="run"):
        return self.svc.store.one("SELECT * FROM jobs WHERE id=?", (f"{pid}.{key}",))

    def submit(self, worker, args, key="run"):
        worker.cycle()
        return self.svc.coord.submit_plan({"jobs": [{
            "key": key, "op": lw.DEV_OP, "device": worker.device, "args": args, "idempotent": True,
        }]}, auto_approve=True)

    def wait_state(self, worker, pid, wanted, cycles=10, key="run"):
        for _ in range(cycles):
            worker.cycle()
            if self.job(pid, key)["state"] in wanted:
                return self.job(pid, key)
        return self.job(pid, key)

    def wait_for_approval(self, worker, pid):
        job = self.wait_state(worker, pid, {"awaiting_approval", "failed", "succeeded", "queued"}, cycles=8)
        self.assertEqual(job["state"], "awaiting_approval", job["state"] + " " + (job["note"] or ""))
        return job

    def test_default_off_worker_is_not_assigned_dev_run(self):
        worker = self.worker("plain", dev=False)
        pid = self.submit(worker, {"profile": "git-status"})
        self.svc.coord.tick()
        self.assertEqual(self.job(pid)["state"], "queued")
        self.assertIsNone(self.job(pid)["result_json"])
        for _ in range(3):
            worker.cycle()
        self.assertEqual(self.job(pid)["state"], "queued")

    def test_owner_approval_is_required_before_git_status_runs(self):
        worker = self.worker("approve")
        pid = self.submit(worker, {"profile": "git-status"})
        job = self.wait_for_approval(worker, pid)
        note = job["note"] or ""
        self.assertIn("profile=git-status", note)
        self.assertNotIn(str(self.workspace), note)
        self.assertIsNone(job["result_json"])
        worker.decide_dev(f"{pid}.run", 1, True)
        done = self.wait_state(worker, pid, {"succeeded", "failed"}, cycles=8)
        self.assertEqual(done["state"], "succeeded", done["error_json"])
        result = json.loads(done["result_json"])
        self.assertEqual(result["profile"], "git-status")
        self.assertEqual(result["exit_code"], 0)
        self.assertFalse(result["cancelled"])
        self.assertFalse(result["timed_out"])
        self.assertLessEqual(len(result["stdout"].encode("utf-8")), 64 * 1024)
        self.assertIn("sandbox", result)
        self.assertIn("network_isolated", result)
        if sandbox_ready():
            self.assertTrue(result["network_isolated"])
        self.assertNotIn(str(self.workspace), json.dumps(result))

    def test_python_compile_and_unittest_profiles_return_bounded_output(self):
        (self.checkout / "test_ok.py").write_text(
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        print('token ghp_' + 'A'*24)\n"
            "        self.assertEqual(1, 1)\n"
        )
        worker = self.worker("profiles")
        compiled = self.submit(worker, {"profile": "python-compile", "args": ["ok.py"]}, key="compile")
        self.wait_for_approval_key(worker, compiled, "compile")
        worker.decide_dev(f"{compiled}.compile", 1, True)
        done = self.wait_state(worker, compiled, {"succeeded", "failed"}, key="compile")
        self.assertEqual(done["state"], "succeeded", done["error_json"])
        self.assertEqual(json.loads(done["result_json"])["exit_code"], 0)

        tested = self.submit(worker, {"profile": "unittest", "args": ["-v", "test_ok"]}, key="unit")
        self.wait_for_approval_key(worker, tested, "unit")
        worker.decide_dev(f"{tested}.unit", 1, True)
        done = self.wait_state(worker, tested, {"succeeded", "failed"}, key="unit")
        self.assertEqual(done["state"], "succeeded", done["error_json"])
        result = json.loads(done["result_json"])
        combined = result["stdout"] + result["stderr"]
        self.assertEqual(result["exit_code"], 0, combined)
        self.assertNotIn("ghp_", combined)
        self.assertIn("[REDACTED TOKEN]", combined)

    def wait_for_approval_key(self, worker, pid, key):
        job = self.wait_state(worker, pid, {"awaiting_approval", "failed", "succeeded"}, cycles=8, key=key)
        self.assertEqual(job["state"], "awaiting_approval", job["state"] + " " + (job["note"] or ""))

    def test_denied_and_expired_approval_fail_closed(self):
        worker = self.worker("deny")
        pid = self.submit(worker, {"profile": "git-status"})
        self.wait_for_approval(worker, pid)
        worker.decide_dev(f"{pid}.run", 1, False)
        done = self.wait_state(worker, pid, {"failed", "succeeded"})
        self.assertEqual(done["state"], "failed")
        self.assertIsNone(done["result_json"])
        err = json.loads(done["error_json"] or "{}")
        self.assertEqual(err.get("code"), "permission_denied")
        self.assertIn("denied", (err.get("message") or "").lower())

        timed = self.worker("expire")
        with patch.object(lw, "DEV_APPROVAL_SECONDS", 1):
            pid = self.submit(timed, {"profile": "git-diff-stat"})
            self.wait_for_approval(timed, pid)
            time.sleep(1.2)
            done = self.wait_state(timed, pid, {"failed", "succeeded"})
        self.assertEqual(done["state"], "failed")
        err = json.loads(done["error_json"] or "{}")
        self.assertEqual(err.get("code"), "permission_denied")
        self.assertIn("timed out", (err.get("message") or "").lower())

    def test_unknown_profile_command_and_path_escape_are_refused_before_approval(self):
        worker = self.worker("reject")
        cases = {
            "bash": {"profile": "bash"},
            "shell": {"profile": "git-status", "command": "id"},
            "escape": {"profile": "python-compile", "args": ["../ok.py"]},
            "absolute": {"profile": "python-compile", "args": ["/etc/passwd"]},
            "meta": {"profile": "python-compile", "args": ["ok.py;id"]},
        }
        for key, args in cases.items():
            pid = self.submit(worker, args, key=key)
            done = self.wait_state(worker, pid, {"failed", "succeeded", "awaiting_approval"}, key=key)
            self.assertEqual(done["state"], "failed", key)
            self.assertIsNone(done["result_json"])
            err = json.loads(done["error_json"] or "{}")
            self.assertEqual(err.get("code"), "bad_request", key)

    def test_missing_workspace_fails_closed_after_opt_in(self):
        worker = self.worker("gone")
        pid = self.submit(worker, {"profile": "git-status"})
        worker.cycle()  # assignment journaled
        # Remove the prepared workspace before the owner can approve or the job can run.
        for path in sorted(self.workspace.rglob("*"), reverse=True):
            if path.is_file() or path.is_symlink():
                path.unlink()
            elif path.is_dir():
                path.rmdir()
        self.workspace.rmdir()
        done = self.wait_state(worker, pid, {"failed", "succeeded", "awaiting_approval"})
        self.assertEqual(done["state"], "failed")
        self.assertIsNone(done["result_json"])

    def _write_hang_test(self):
        (self.checkout / "test_hang.py").write_text(
            "import os, subprocess, time, unittest\n"
            "from pathlib import Path\n"
            "class T(unittest.TestCase):\n"
            "    def test_hang(self):\n"
            "        child = subprocess.Popen(['/bin/sleep', '120'])\n"
            "        Path('child.pid').write_text(str(child.pid))\n"
            "        Path('parent.pid').write_text(str(os.getpid()))\n"
            "        time.sleep(120)\n"
        )

    def _assert_dead(self, pid_file):
        path = self.checkout / pid_file
        deadline = time.monotonic() + 8
        pid = None
        while time.monotonic() < deadline:
            if path.exists():
                pid = int(path.read_text().strip())
                break
            time.sleep(0.05)
        self.assertIsNotNone(pid, pid_file + " was not written")
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                return
            time.sleep(0.05)
        self.fail("process " + str(pid) + " from " + pid_file + " is still alive")

    def test_timeout_kills_the_process_group(self):
        self._write_hang_test()
        worker = self.worker("timeout")
        pid = self.submit(worker, {"profile": "unittest", "args": ["test_hang"], "timeout": 2})
        self.wait_for_approval(worker, pid)
        worker.decide_dev(f"{pid}.run", 1, True)
        started = time.monotonic()
        done = self.wait_state(worker, pid, {"failed", "succeeded"}, cycles=20)
        self.assertLess(time.monotonic() - started, 25)
        self.assertEqual(done["state"], "failed")
        err = json.loads(done["error_json"] or "{}")
        self.assertEqual(err.get("code"), "deadline_exceeded")
        self._assert_dead("child.pid")
        self._assert_dead("parent.pid")

    def test_coordinator_cancel_kills_the_process_group(self):
        self._write_hang_test()
        worker = self.worker("cancel")
        pid = self.submit(worker, {"profile": "unittest", "args": ["test_hang"], "timeout": 30})
        self.wait_for_approval(worker, pid)
        worker.decide_dev(f"{pid}.run", 1, True)
        started = False
        for _ in range(20):
            worker.cycle()
            if (self.checkout / "child.pid").exists():
                started = True
                break
        self.assertTrue(started, "hanging job never started")
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.run"), "cancelling")
        done = self.wait_state(worker, pid, {"cancelled", "failed", "succeeded"}, cycles=12)
        self.assertEqual(done["state"], "cancelled")
        self.assertIsNone(done["result_json"])
        self._assert_dead("child.pid")
        self._assert_dead("parent.pid")

    def test_cancelled_approval_never_starts_the_job(self):
        worker = self.worker("cancel-gate")
        pid = self.submit(worker, {"profile": "git-status"})
        self.wait_for_approval(worker, pid)
        self.assertEqual(self.svc.coord.cancel_job(f"{pid}.run"), "cancelling")
        done = self.wait_state(worker, pid, {"cancelled", "failed", "succeeded"})
        self.assertEqual(done["state"], "cancelled")
        self.assertIsNone(done["result_json"])
        self.assertFalse((self.workspace / "jobs").exists())

    class _Crash(BaseException):
        """Stands in for a kill -9 after approval, while the job runs (the worker does not catch it)."""

    def test_worker_crash_after_approval_does_not_rerun_dev_run_on_the_stale_approval(self):
        worker = self.worker("crash-dev")
        pid = self.submit(worker, {"profile": "git-status"})
        self.wait_for_approval(worker, pid)
        worker.decide_dev(f"{pid}.run", 1, True)
        started = []

        def die(*a, **k):
            started.append(1)
            raise self._Crash()

        with patch.object(lw.Worker, "run_dev", side_effect=die):
            with self.assertRaises(self._Crash):
                for _ in range(8):
                    worker.cycle()
        self.assertEqual(len(started), 1)
        path, did, transport = worker.j.path, worker.device, worker.transport
        self.journals.remove(worker.j)
        worker.j.close()
        journal = lw.Journal(path)
        self.journals.append(journal)
        kwargs = {"dev_workspace": self.workspace}
        if not sandbox_ready():
            kwargs["allow_unsandboxed_local"] = True
        restarted = lw.Worker(journal, transport, did, **kwargs)
        runs = []
        with patch.object(lw.Worker, "run_dev", side_effect=lambda *a, **k: runs.append(1) or {"profile": "git-status"}):
            for _ in range(8):
                restarted.cycle()
        self.assertEqual(runs, [], "dev.run was started again after a crash without a fresh owner approval")
        self.assertIsNone(self.job(pid)["result_json"])
        # A fresh owner approval after the restart still lets the job run, once.
        restarted.decide_dev(f"{pid}.run", 1, True)
        done = self.wait_state(restarted, pid, {"succeeded", "failed"}, cycles=10)
        self.assertEqual(done["state"], "succeeded", done["error_json"])
        self.assertEqual(json.loads(done["result_json"])["profile"], "git-status")


if __name__ == "__main__":
    unittest.main()
