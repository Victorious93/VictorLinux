"""Owner-local allowlisted development job tests (no network fetch, no root)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet.dev_jobs import (
    JobError,
    JobHandle,
    build_argv,
    list_profiles,
    probe_sandbox,
    run_job,
    sanitize_output,
    validate_workspace,
)
from victorfleet.dev_workspace import prepare


def git(path, *args):
    return subprocess.check_output(
        ["/usr/bin/git", "-C", str(path), *args],
        stderr=subprocess.DEVNULL, text=True,
    ).strip()


def sandbox_ready():
    return probe_sandbox()["network_isolation_available"]


class DevelopmentJobTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "source"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        (self.repo / "app.txt").write_text("original\n")
        (self.repo / "ok.py").write_text("VALUE = 1\n")
        git(self.repo, "add", "app.txt", "ok.py")
        git(self.repo, "commit", "-qm", "initial")
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.root = self.base / "workspaces"
        self.record = prepare(self.root, self.repo, self.commit, "job-task")
        self.workspace = Path(self.record["checkout"]).parent
        self.checkout = Path(self.record["checkout"])

    def run_local(self, profile, extra=None, **kwargs):
        kwargs.setdefault("timeout", 30)
        if not sandbox_ready():
            kwargs.setdefault("allow_unsandboxed_local", True)
        return run_job(self.workspace, profile, extra, **kwargs)

    def test_list_profiles_and_valid_git_status(self):
        profiles = list_profiles()
        self.assertEqual(
            set(profiles),
            {"git-status", "git-diff-stat", "pytest", "unittest", "python-compile"},
        )
        receipt = self.run_local("git-status")
        self.assertEqual(receipt["exit_code"], 0)
        self.assertEqual(receipt["profile"], "git-status")
        self.assertFalse(receipt["truncated"])
        self.assertIn("network_isolated", receipt)
        if sandbox_ready():
            self.assertTrue(receipt["network_isolated"])
        self.assertTrue(Path(receipt["receipt"]).is_file())
        self.assertEqual(stat_mode(Path(receipt["receipt"])), 0o600)

    def test_python_compile_and_unittest_profiles(self):
        (self.checkout / "test_ok.py").write_text(
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_ok(self):\n"
            "        self.assertEqual(1, 1)\n"
        )
        compiled = self.run_local("python-compile", ["ok.py"])
        self.assertEqual(compiled["exit_code"], 0, compiled["stderr"])
        result = self.run_local("unittest", ["-v", "test_ok"])
        self.assertEqual(result["exit_code"], 0, result["stderr"] + result["stdout"])

    def test_pytest_profile_when_available(self):
        probe = subprocess.run(
            ["/usr/bin/python3", "-c", "import pytest"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            env={"PATH": "/usr/bin:/bin", "PYTHONNOUSERSITE": "1", "HOME": str(self.base)},
        )
        if probe.returncode != 0:
            self.skipTest("pytest is not importable by /usr/bin/python3 without user site packages")
        (self.checkout / "test_ok.py").write_text("def test_ok():\n    assert True\n")
        receipt = self.run_local("pytest", ["-q", "test_ok.py"])
        self.assertEqual(receipt["exit_code"], 0, receipt["stderr"] + receipt["stdout"])

    def test_allowlist_rejects_unknown_command_traversal_and_eval(self):
        with self.assertRaisesRegex(JobError, "Unknown job profile"):
            build_argv("bash", [], self.checkout)
        with self.assertRaisesRegex(JobError, "Unknown job profile"):
            run_job(self.workspace, "rm -rf /", allow_unsandboxed_local=True)
        with self.assertRaises(JobError):
            build_argv("python-compile", ["../ok.py"], self.checkout)
        with self.assertRaises(JobError):
            build_argv("python-compile", ["/etc/passwd"], self.checkout)
        with self.assertRaisesRegex(JobError, "eval|interpreter"):
            build_argv("unittest", ["-c", "print(1)"], self.checkout)
        with self.assertRaises(JobError):
            build_argv("pytest", ["--eval", "1"], self.checkout)
        with self.assertRaises(JobError):
            build_argv("git-status", ["--", "app.txt;id"], self.checkout)
        with self.assertRaises(JobError):
            build_argv("python-compile", ["ok.py;id"], self.checkout)

    def test_argument_limits_flag_allowlist_and_outside_symlink_are_refused(self):
        # Test only, no source change: pins build_argv limits that the broader
        # allowlist test above does not reach.
        with self.assertRaisesRegex(JobError, "Too many"):
            build_argv("python-compile", ["ok.py"] * 33, self.checkout)
        self.assertEqual(
            build_argv("python-compile", ["ok.py"] * 32, self.checkout)[-1], "ok.py")
        with self.assertRaisesRegex(JobError, "empty or too long"):
            build_argv("python-compile", ["a" * 257 + ".py"], self.checkout)
        with self.assertRaisesRegex(JobError, "empty or too long"):
            build_argv("python-compile", [""], self.checkout)
        # Flags outside the allowlist never reach the interpreter.
        for flag in ("-p", "--rootdir=/tmp", "--pyargs", "--confcutdir=x", "-o"):
            with self.assertRaises(JobError, msg=flag):
                build_argv("pytest", [flag], self.checkout)
        for flag in ("-m", "--locals", "-s"):
            with self.assertRaises(JobError, msg=flag):
                build_argv("unittest", [flag], self.checkout)
        # -k takes only a simple keyword expression and must have a value.
        for keyword in ("x;id", "a or b", "$(id)"):
            with self.assertRaisesRegex(JobError, "simple keyword", msg=keyword):
                build_argv("pytest", ["-k", keyword], self.checkout)
        with self.assertRaisesRegex(JobError, "simple keyword"):
            build_argv("pytest", ["-k"], self.checkout)
        # A file type outside the profile's suffix list is refused.
        with self.assertRaisesRegex(JobError, "disallowed file type"):
            build_argv("python-compile", ["app.txt"], self.checkout)
        # A symlink inside the checkout that points outside is refused.
        outside = self.base / "outside.py"
        outside.write_text("X = 1\n")
        (self.checkout / "link.py").symlink_to(outside)
        with self.assertRaisesRegex(JobError, "outside the workspace"):
            build_argv("python-compile", ["link.py"], self.checkout)

    def test_refuse_root(self):
        with patch("victorfleet.dev_jobs.os.geteuid", return_value=0):
            with self.assertRaisesRegex(JobError, "root"):
                validate_workspace(self.workspace)
            with self.assertRaisesRegex(JobError, "root"):
                run_job(self.workspace, "git-status", allow_unsandboxed_local=True)

    def test_probe_and_fail_closed_without_sandbox(self):
        report = probe_sandbox()
        self.assertIn("bwrap", report)
        self.assertIn("unshare_Urn", report)
        self.assertIn("network_isolation_available", report)
        self.assertIsInstance(report["bwrap"]["reason"], str)
        self.assertTrue(report["bwrap"]["reason"])
        fake = {
            "bwrap": {"path": None, "present": False, "works": False, "reason": "bwrap missing"},
            "unshare_rn": {"path": None, "present": False, "works": False, "reason": "unshare missing"},
            "unshare_Urn": {"path": None, "present": False, "works": False, "reason": "unshare missing"},
            "network_isolation_available": False,
            "preferred": None,
            "notes": ["none"],
        }
        with patch("victorfleet.dev_jobs.probe_sandbox", return_value=fake):
            with self.assertRaisesRegex(JobError, "Network-isolated sandbox is required"):
                run_job(self.workspace, "git-status")
            receipt = run_job(
                self.workspace, "git-status", allow_unsandboxed_local=True, timeout=30
            )
        self.assertEqual(receipt["exit_code"], 0)
        self.assertFalse(receipt["network_isolated"])
        self.assertEqual(receipt["sandbox"], "none")
        self.assertTrue(receipt["allow_unsandboxed_local"])

    def test_real_network_isolated_execution(self):
        report = probe_sandbox()
        if not report["network_isolation_available"]:
            self.skipTest(
                "SKIP network-isolated execution: no working bwrap/unshare on this host ("
                + report["bwrap"]["reason"] + "; " + report["unshare_Urn"]["reason"] + ")"
            )
        (self.checkout / "test_net.py").write_text(
            "import socket, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_offline(self):\n"
            "        sock = socket.socket()\n"
            "        sock.settimeout(2)\n"
            "        try:\n"
            "            sock.connect(('1.1.1.1', 53))\n"
            "        except OSError:\n"
            "            return\n"
            "        raise AssertionError('network was reachable inside the sandbox')\n"
        )
        receipt = run_job(self.workspace, "unittest", ["test_net"], timeout=30)
        self.assertTrue(receipt["network_isolated"])
        self.assertNotEqual(receipt["sandbox"], "none")
        self.assertEqual(receipt["exit_code"], 0, receipt["stderr"] + receipt["stdout"])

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
        deadline = time.monotonic() + 5
        pid = None
        while time.monotonic() < deadline:
            if path.exists():
                pid = int(path.read_text().strip())
                break
            time.sleep(0.05)
        self.assertIsNotNone(pid, pid_file + " was not written")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return
            except PermissionError:
                return
            time.sleep(0.05)
        self.fail("process " + str(pid) + " from " + pid_file + " is still alive")

    def test_timeout_kills_process_group(self):
        self._write_hang_test()
        started = time.monotonic()
        receipt = self.run_local("unittest", ["test_hang"], timeout=2)
        elapsed = time.monotonic() - started
        self.assertTrue(receipt["timed_out"])
        self.assertLess(elapsed, 20, "timeout did not stop the job promptly")
        self._assert_dead("child.pid")
        self._assert_dead("parent.pid")

    def test_cancel_kills_process_group(self):
        self._write_hang_test()
        handle = JobHandle()
        result = {}

        def worker():
            result["receipt"] = self.run_local(
                "unittest", ["test_hang"], timeout=30, handle=handle
            )

        thread = threading.Thread(target=worker)
        thread.start()
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not (self.checkout / "child.pid").exists():
            time.sleep(0.05)
        handle.cancel()
        thread.join(timeout=10)
        self.assertFalse(thread.is_alive())
        self.assertIn("receipt", result)
        self.assertTrue(result["receipt"]["cancelled"])
        self._assert_dead("child.pid")
        self._assert_dead("parent.pid")

    def test_output_limit_redaction_and_control_stripping(self):
        (self.checkout / "test_output.py").write_text(
            "import unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_output(self):\n"
            "        print('token ghp_' + 'A'*24)\n"
            "        print('token gho_' + 'B'*24)\n"
            "        print('token ghu_' + 'C'*24)\n"
            "        print('token ghs_' + 'D'*24)\n"
            "        print('token ghr_' + 'E'*24)\n"
            "        print('token sk-' + 'F'*24)\n"
            "        print('Authorization: Bearer abc.def-ghi')\n"
            "        print('-----BEGIN RSA PRIVATE KEY-----\\nsecret\\n-----END RSA PRIVATE KEY-----')\n"
            "        print('\\x1b[31mred\\x1b[0m\\x07keep\\n\\tok')\n"
            "        print('A' * 70000)\n"
        )
        receipt = self.run_local("unittest", ["-v", "test_output"])
        combined = receipt["stdout"] + receipt["stderr"]
        self.assertTrue(receipt["truncated"])
        self.assertTrue(receipt["stdout_truncated"] or receipt["stderr_truncated"])
        self.assertLessEqual(len(receipt["stdout"].encode("utf-8")), 64 * 1024)
        self.assertNotIn("ghp_", combined)
        self.assertNotIn("sk-", combined)
        self.assertNotIn("Bearer abc.def-ghi", combined)
        self.assertNotIn("BEGIN RSA PRIVATE KEY", combined)
        self.assertNotIn("\x1b", combined)
        self.assertNotIn("\x07", combined)
        cleaned = sanitize_output("\x1b[31mred\x1b[0m\x07\n\tok ghp_" + "Z" * 20)
        self.assertEqual(cleaned, "red\n\tok [REDACTED TOKEN]")

    def test_secrets_cut_off_by_the_output_cap_are_still_redacted(self):
        # The cap is applied to raw bytes before sanitizing, so the end marker or the rest of a token may be missing.
        cut_key = sanitize_output("ok\n-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXk")
        self.assertEqual(cut_key, "ok\n[REDACTED PRIVATE KEY]")
        self.assertNotIn("b3BlbnNz", cut_key)
        self.assertEqual(sanitize_output("x ghp_AB"), "x [REDACTED TOKEN]")
        self.assertEqual(sanitize_output("x sk-"), "x [REDACTED TOKEN]")
        # A complete key block followed by normal text keeps the text.
        self.assertEqual(
            sanitize_output("-----BEGIN RSA PRIVATE KEY-----\nzz\n-----END RSA PRIVATE KEY-----\nafter"),
            "[REDACTED PRIVATE KEY]\nafter",
        )
        # Ordinary text that merely contains the letters is untouched.
        self.assertEqual(sanitize_output("ask-me and ghp is fine"), "ask-me and ghp is fine")
        # Through the real byte cap: a key that starts just before the cap leaves no key material.
        raw = b"A" * 40 + b"\n-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA"
        sink = {}
        from victorfleet.dev_jobs import _read_capped
        import io
        _read_capped(io.BytesIO(raw), 80, sink)
        self.assertTrue(sink["truncated"])
        self.assertNotIn("MIIE", sanitize_output(sink["data"]))

    def test_url_credentials_fine_grained_tokens_and_cloud_key_ids_are_redacted(self):
        self.assertEqual(sanitize_output("fetch https://user:hunter2pass@example.com/r.git ok"),
                         "fetch https://[REDACTED]@example.com/r.git ok")
        self.assertEqual(sanitize_output("ssh://deploy:p%40ss@host:22/x"), "ssh://[REDACTED]@host:22/x")
        self.assertEqual(sanitize_output("pat github_pat_11ABCDEFG0abcdefgh_zzzz"), "pat [REDACTED TOKEN]")
        self.assertEqual(sanitize_output("id AKIAABCDEFGHIJKLMNOP end"), "id [REDACTED TOKEN] end")
        # Ordinary URLs, host:port text and plain words stay as they are.
        for plain in ("https://example.com/a:b@c", "http://localhost:8080/path", "mail me at a@b.org",
                      "AKIA-short", "github_pat is a prefix"):
            self.assertEqual(sanitize_output(plain), plain)

    def test_slack_gitlab_npm_google_jwt_tokens_and_basic_auth_are_redacted(self):
        # Fixtures are assembled at run time so no token-shaped literal sits in the source (push protection).
        slack = "xo" + "xb-" + "1" * 12 + "-" + "aB" * 8
        gitlab = "gl" + "pat-" + "q" * 20
        npm = "np" + "m_" + "a1B2" * 9
        google = "AI" + "za" + "S" * 35
        jwt = ".".join(["ey" + "J" + "h" * 10, "ey" + "J" + "s" * 10, "sig" + "A1_-" * 3])
        basic = "dXNl" + "cjpw" + "YXNz" + "d29y" + "ZA=="
        cases = {
            "t " + slack + " e": "t [REDACTED TOKEN] e",
            "t " + gitlab + " e": "t [REDACTED TOKEN] e",
            "t " + npm + " e": "t [REDACTED TOKEN] e",
            "t " + google + " e": "t [REDACTED TOKEN] e",
            "t " + jwt + " e": "t [REDACTED TOKEN] e",
            "Authorization: Basic " + basic: "Authorization: Basic [REDACTED]",
            "authorization:basic " + basic: "authorization:basic [REDACTED]",
        }
        for raw, want in cases.items():
            self.assertEqual(sanitize_output(raw), want)
        # Cut off by the output cap: the prefix at the very end goes too.
        self.assertEqual(sanitize_output("x " + "xo" + "xb-12"), "x [REDACTED TOKEN]")
        self.assertEqual(sanitize_output("x " + "gl" + "pat-ab"), "x [REDACTED TOKEN]")
        # Plain text and look-alikes stay as they are.
        for plain in ("Basic usage of the tool", "see npm_config_cache", "AIza is a prefix", "xox is fine",
                      "eyJ.eyJ.x", "glpat is a prefix", "Basic authentication failed"):
            self.assertEqual(sanitize_output(plain), plain)

    def test_generic_secret_assignments_are_redacted(self):
        cases = {
            "DB_PASSWORD=hunter2": "DB_PASSWORD=[REDACTED]",
            "export API_KEY = abc123 done": "export API_KEY = [REDACTED] done",
            "client_secret='two words' x": "client_secret=[REDACTED] x",
            'auth.token="a b c"': "auth.token=[REDACTED]",
            "AWS_SECRET_ACCESS_KEY=wJalr/XUtn+K7": "AWS_SECRET_ACCESS_KEY=[REDACTED]",
            "token=ghp_ABCDEFGH12345": "token=[REDACTED TOKEN]",
        }
        for raw, want in cases.items():
            self.assertEqual(sanitize_output(raw), want, raw)
        # Idempotent, and unrelated text stays as it is.
        self.assertEqual(sanitize_output("password=[REDACTED]"), "password=[REDACTED]")
        for plain in ("token: expected", "tokens counted = 5 words", "x = 1", "passwordless login ok",
                      "secret santa"):
            self.assertEqual(sanitize_output(plain), plain)

    def test_secret_assignments_with_an_unclosed_quote_or_stray_quote_are_redacted_whole(self):
        cases = {
            'DB_PASSWORD="hunter2 (cut off': "DB_PASSWORD=[REDACTED]",
            "api_key='sk live\nnext line": "api_key=[REDACTED]\nnext line",
            'password=abc"def tail': "password=[REDACTED] tail",
        }
        for raw, want in cases.items():
            self.assertEqual(sanitize_output(raw), want, raw)
        # Running it again changes nothing.
        for want in cases.values():
            self.assertEqual(sanitize_output(want), want)

    def test_invalid_symlink_and_unprepared_workspace_refusal(self):
        missing = self.base / "not-a-workspace"
        missing.mkdir(mode=0o700)
        with self.assertRaises(JobError):
            validate_workspace(missing)
        link = self.base / "workspace-link"
        link.symlink_to(self.workspace)
        with self.assertRaisesRegex(JobError, "symlink"):
            validate_workspace(link)
        self.workspace.chmod(0o755)
        with self.assertRaisesRegex(JobError, "0700"):
            validate_workspace(self.workspace)
        self.workspace.chmod(0o700)
        metadata = json.loads((self.workspace / "workspace.json").read_text())
        metadata["checkout"] = str(self.base / "elsewhere")
        (self.workspace / "workspace.json").write_text(json.dumps(metadata) + "\n")
        os.chmod(self.workspace / "workspace.json", 0o600)
        with self.assertRaisesRegex(JobError, "checkout path"):
            validate_workspace(self.workspace)

    def test_cli_probe_list_and_reject_arbitrary_command(self):
        env = os.environ.copy()
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[1])
        listed = subprocess.check_output(
            [sys.executable, "-m", "victorfleet.dev_jobs", "--list-profiles"],
            env=env, text=True,
        )
        self.assertIn("git-status", listed)
        probed = subprocess.check_output(
            [sys.executable, "-m", "victorfleet.dev_jobs", "--probe-sandbox"],
            env=env, text=True,
        )
        self.assertIn("network_isolation_available", probed)
        rejected = subprocess.run(
            [sys.executable, "-m", "victorfleet.dev_jobs",
             "--workspace", str(self.workspace), "--profile", "bash",
             "--allow-unsandboxed-local", "--json"],
            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.assertEqual(rejected.returncode, 2)
        self.assertIn("Unknown job profile", rejected.stderr)


def stat_mode(path):
    return path.stat().st_mode & 0o777


if __name__ == "__main__":
    unittest.main()
