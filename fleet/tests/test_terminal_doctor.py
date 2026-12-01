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


    def test_four_workers_mixed_readiness_is_isolated(self):
        rows = [
            dict(phone(), id="dev-example0001", name="Worker 1"),
            dict(phone(connected=False), id="dev-example0002", name="Worker 2"),
            dict(phone(terminal="permission_needed"), id="dev-example0003", name="Worker 3"),
            dict(phone(oneshot="version_outdated"), id="dev-example0004", name="Worker 4"),
        ]
        messages = []
        self.assertEqual(3, terminal_doctor(rows, output=messages.append))
        self.assertEqual(1, sum(x.startswith("  Next:") for x in messages))
        self.assertIn("dev-example0001 (Worker 1): READY", messages)
        for i in range(2, 5):
            self.assertIn(f"dev-example000{i} (Worker {i}): NOT READY", messages)
        for i in range(1, 5):
            selected = []
            self.assertEqual(0 if i == 1 else 3, terminal_doctor(
                rows, device=f"dev-example000{i}", output=selected.append))
            self.assertFalse(any(f"Worker {j}" in x for x in selected
                                 for j in range(1, 5) if j != i))

    def test_reconnect_requires_current_capabilities(self):
        row = phone(connected=False)
        self.assertEqual(3, terminal_doctor([row], output=lambda _: None))
        row["connected"] = True
        row["features"] = {}
        self.assertEqual(3, terminal_doctor([row], output=lambda _: None))
        row["features"] = phone()["features"]
        self.assertEqual(0, terminal_doctor([row], output=lambda _: None))
        row["features"]["terminal"]["state"] = "permission_needed"
        self.assertEqual(3, terminal_doctor([row], output=lambda _: None))


if __name__ == "__main__":
    unittest.main()
