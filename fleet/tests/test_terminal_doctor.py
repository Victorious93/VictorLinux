"""Read-only terminal readiness diagnostics for the VictorLinux owner CLI."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from victorfleet.cli import terminal_doctor


def phone(connected=True, terminal="ready", oneshot="ready"):
    return {
        "id": "dev-example0001",
        "name": "Worker 1",
        "connected": connected,
        "features": {
            "terminal": {"state": terminal, "action": "Trust DroidCommand and enable the broker"},
            "shell_oneshot": {"state": oneshot, "action": "Update VictorSuite or grant one-shot scope"},
        },
    }


class TerminalDoctorTests(unittest.TestCase):
    def test_ready_phone_shows_safe_command_but_does_not_execute(self):
        messages = []
        self.assertEqual(0, terminal_doctor([phone()], output=messages.append))
        self.assertTrue(any("READY" in x for x in messages))
        self.assertTrue(any("victor-fleet exec dev-example0001" in x for x in messages))
        self.assertTrue(any("must approve" in x for x in messages))

    def test_untrusted_scope_is_never_reported_ready(self):
        messages = []
        self.assertEqual(3, terminal_doctor([phone(oneshot="permission_needed")], output=messages.append))
        self.assertTrue(any("NOT READY" in x for x in messages))
        self.assertTrue(any("grant one-shot scope" in x for x in messages))

    def test_offline_phone_blocks_readiness_even_with_stale_ready_features(self):
        messages = []
        self.assertEqual(3, terminal_doctor([phone(connected=False)], output=messages.append))
        self.assertTrue(any("Phone offline" in x for x in messages))

    def test_missing_device_and_empty_fleet_are_explicit(self):
        messages = []
        self.assertEqual(2, terminal_doctor([], output=messages.append))
        self.assertTrue(any("No paired phones" in x for x in messages))
        self.assertEqual(2, terminal_doctor([phone()], device="unknown", output=messages.append))

    def test_device_filter_is_strict(self):
        other = dict(phone(), id="dev-example0002", name="Worker 2", connected=False)
        messages = []
        self.assertEqual(0, terminal_doctor([other, phone()], device="dev-example0001", output=messages.append))
        self.assertEqual(1, sum("READY" in x and "NOT READY" not in x for x in messages))


if __name__ == "__main__":
    unittest.main()
