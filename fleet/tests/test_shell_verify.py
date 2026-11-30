"""Verifier contract tests; a physical Android test is still required."""
import io
import os
import sys
import unittest
from contextlib import redirect_stdout
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from victorfleet import cli, desktop, shell_verify


class ShellVerifyTests(unittest.TestCase):
    def test_exact_stdout_zero_exit_is_required(self):
        marker = "a" * 32
        stdout, stderr = shell_verify.BoundedCapture(), shell_verify.BoundedCapture()
        stdout.write(("VICTOR-FLEET-VERIFY:" + marker + "\n").encode())
        self.assertTrue(shell_verify.verify_output(marker, stdout, stderr, 0))
        self.assertFalse(shell_verify.verify_output(marker, stdout, stderr, 4))
        stderr.write(b"unexpected")
        self.assertFalse(shell_verify.verify_output(marker, stdout, stderr, 0))

    def test_output_capture_is_bounded_and_overflow_fails(self):
        stdout, stderr = shell_verify.BoundedCapture(limit=4), shell_verify.BoundedCapture()
        self.assertEqual(stdout.write(b"abcdefgh"), 8)
        self.assertEqual(stdout.getvalue(), b"abcd")
        self.assertTrue(stdout.overflow)
        self.assertFalse(shell_verify.verify_output("a", stdout, stderr, 0))

    def test_verify_shell_checks_live_phone_and_requires_no_root(self):
        device = "example-phone"
        status = {
            "devices": [{
                "id": device, "name": "Phone", "connected": True,
                "features": {"terminal": {"state": "ready"}, "shell_oneshot": {"state": "ready"}},
            }]
        }
        requests = []
        def fake_call(method, path, body=None):
            requests.append((method, path, body))
            if method == "GET" and path == "/status":
                return status
            if method == "POST" and path == "/terminal":
                return {"session_id": "session-1", "attach_token": "token-1"}
            raise AssertionError("unexpected coordinator call")
        relay = SimpleNamespace(state="open", exit_status=None, backlog=[], reason=None)
        def emit_output(_relay, out, err):
            out.write(b"VICTOR-FLEET-VERIFY:" + b"a" * 32 + b"\n")
            return 0
        with patch.object(cli, "call", side_effect=fake_call), \
             patch("secrets.token_hex", return_value="a" * 32), \
             patch("victorfleet.desktop.Relay", return_value=relay), \
             patch("victorfleet.desktop.wait_open", return_value="open"), \
             patch("victorfleet.desktop.run_oneshot", side_effect=emit_output):
            with redirect_stdout(io.StringIO()) as screen:
                code = cli.cmd_verify_shell(SimpleNamespace(device=device, privileged=False))
        self.assertEqual(code, 0)
        self.assertIn("PASS:", screen.getvalue())
        command = requests[1][2]
        self.assertEqual(command["privilege"], "user")
        self.assertEqual(command["mode"], "oneshot")
        self.assertIn("printf", command["command"])
        self.assertNotIn("su ", command["command"])

    def test_offline_phone_cannot_request_shell(self):
        device = "offline"
        calls = []
        def fake_call(method, path, body=None):
            calls.append((method, path))
            return {"devices": [{
                "id": device, "connected": False,
                "features": {"terminal": {"state": "ready"}, "shell_oneshot": {"state": "ready"}},
            }]}
        with patch.object(cli, "call", side_effect=fake_call), redirect_stdout(io.StringIO()):
            code = cli.cmd_verify_shell(SimpleNamespace(device=device, privileged=False))
        self.assertEqual(code, 3)
        self.assertEqual(calls, [("GET", "/status")])


if __name__ == "__main__":
    unittest.main()
