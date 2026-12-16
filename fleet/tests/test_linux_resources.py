"""linux_resources: pure parsing and arithmetic, plus the scheduler's own eligibility check. No network, no worker."""
import os
import tempfile
import unittest

import test_fleet  # noqa: F401  (puts fleet/ on sys.path, as the other tests do)
from victorfleet import linux_resources as lr
from victorfleet.vos_resources import ProtocolError, inference_eligible, validate_vos_resources

GIB = 1 << 30
SAMPLE = """MemTotal:       16384000 kB
MemFree:         1000000 kB
MemAvailable:    8192000 kB
SwapTotal:       2097152 kB
SwapFree:        2000000 kB
HugePages_Total:       0
Garbage line without colon
Bogus:           12 MB
"""


class ParseTests(unittest.TestCase):
    def test_kb_fields_become_bytes_and_other_lines_are_ignored(self):
        m = lr.parse_meminfo(SAMPLE)
        self.assertEqual(m["MemTotal"], 16384000 * 1024)
        self.assertNotIn("HugePages_Total", m)  # no kB unit
        self.assertNotIn("Bogus", m)            # wrong unit
        self.assertEqual(len(m), 5)

    def test_read_meminfo_errors_are_resource_errors(self):
        with self.assertRaises(lr.ResourceError):
            lr.read_meminfo("/nonexistent/meminfo")
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"x" * (lr.MAX_MEMINFO_BYTES + 1))
            f.flush()
            with self.assertRaises(lr.ResourceError):
                lr.read_meminfo(f.name)

    @unittest.skipUnless(os.path.exists(lr.MEMINFO), "no /proc/meminfo")
    def test_real_meminfo_builds_a_valid_report(self):
        r = lr.build_report(lr.read_meminfo(), inference_ready=False)
        validate_vos_resources(r)
        self.assertLessEqual(r["ai_budget_bytes"], r["ram_available_bytes"])


class BudgetTests(unittest.TestCase):
    def report(self, **kw):
        kw.setdefault("inference_ready", True)
        return lr.build_report(lr.parse_meminfo(SAMPLE), **kw)

    def test_budget_is_available_minus_headroom(self):
        r = self.report()
        self.assertEqual(r["ram_available_bytes"], 8192000 * 1024)
        self.assertEqual(r["ai_budget_bytes"], 8192000 * 1024 - GIB)
        self.assertEqual(r["swap_used_bytes"], (2097152 - 2000000) * 1024)
        self.assertEqual((r["profile"], r["thermal"]), ("balanced", "unknown"))

    def test_owner_cap_lowers_but_never_raises_the_budget(self):
        self.assertEqual(self.report(cap_bytes=2 * GIB)["ai_budget_bytes"], 2 * GIB)
        self.assertEqual(self.report(cap_bytes=1000 * GIB)["ai_budget_bytes"], 8192000 * 1024 - GIB)

    def test_headroom_larger_than_available_gives_zero_not_negative(self):
        self.assertEqual(self.report(headroom_bytes=64 * GIB)["ai_budget_bytes"], 0)

    def test_available_above_total_is_clamped(self):
        m = {"MemTotal": 4 * GIB, "MemAvailable": 5 * GIB}
        r = lr.build_report(m, inference_ready=False, headroom_bytes=0)
        self.assertEqual(r["ram_available_bytes"], 4 * GIB)
        self.assertNotIn("swap_total_bytes", r)

    def test_missing_fields_and_bad_arguments_are_refused(self):
        for m in ({}, {"MemTotal": GIB}, {"MemAvailable": GIB}, {"MemTotal": 0, "MemAvailable": 0}):
            with self.assertRaises(lr.ResourceError):
                lr.build_report(m, inference_ready=True)
        base = {"MemTotal": 8 * GIB, "MemAvailable": 4 * GIB}
        for kw in ({"cap_bytes": -1}, {"headroom_bytes": True}, {"tasks_running": -1}, {"inference_ready": 1}):
            kw.setdefault("inference_ready", True)
            with self.assertRaises(lr.ResourceError, msg=str(kw)):
                lr.build_report(base, **kw)

    def test_swap_is_reported_but_not_added_to_the_budget(self):
        r = self.report()
        self.assertGreater(r["swap_total_bytes"], 0)
        self.assertLessEqual(r["ai_budget_bytes"], r["ram_available_bytes"])


class SchedulerCheckTests(unittest.TestCase):
    """The report feeds the scheduler's existing check; nothing here changes that check."""

    def test_job_larger_than_budget_is_refused_with_a_reason(self):
        r = lr.build_report(lr.parse_meminfo(SAMPLE), inference_ready=True, cap_bytes=2 * GIB)
        self.assertEqual(inference_eligible("inference.run", {"estimated_bytes": 3 * GIB}, r),
                         (False, "insufficient AI memory budget"))
        self.assertEqual(inference_eligible("inference.run", {"estimated_bytes": 2 * GIB}, r), (True, ""))

    def test_not_ready_worker_is_refused(self):
        r = lr.build_report(lr.parse_meminfo(SAMPLE), inference_ready=False)
        self.assertEqual(inference_eligible("inference.run", {}, r), (False, "inference not ready"))

    def test_invalid_block_is_rejected_by_the_validator(self):
        r = lr.build_report(lr.parse_meminfo(SAMPLE), inference_ready=True)
        r["ai_budget_bytes"] = r["ram_total_bytes"] + 1
        with self.assertRaises(ProtocolError):
            validate_vos_resources(r)


if __name__ == "__main__":
    unittest.main()
