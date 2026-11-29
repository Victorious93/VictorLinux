"""Unit tests for the optional Fleet vos_resources extension (VictoriousOS M5)."""
from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from victorfleet.vos_resources import (  # noqa: E402
    ProtocolError,
    estimated_bytes,
    inference_eligible,
    is_inference_op,
    merge_caps_vos_resources,
    placement_key,
    validate_vos_resources,
)

BLOCKED = ("severe", "critical", "emergency", "shutdown")


def ok(**overrides):
    base = {
        "schema": 1,
        "profile": "balanced",
        "ram_total_bytes": 8 * 1024**3,
        "ram_available_bytes": 4 * 1024**3,
        "ai_budget_bytes": 2 * 1024**3,
        "thermal": "none",
        "inference_ready": True,
    }
    base.update(overrides)
    return base


class ValidateTests(unittest.TestCase):
    def test_minimal_valid(self):
        validate_vos_resources(ok())

    def test_unknown_fields_ignored(self):
        validate_vos_resources(ok(future_flag=True, extra={"x": 1}))

    def test_schema_must_be_one(self):
        with self.assertRaises(ProtocolError) as cm:
            validate_vos_resources(ok(schema=2))
        self.assertEqual(cm.exception.code, "bad_request")

    def test_not_an_object(self):
        with self.assertRaises(ProtocolError):
            validate_vos_resources([ok()])

    def test_missing_required(self):
        for k in ("schema", "profile", "ram_total_bytes", "ram_available_bytes", "ai_budget_bytes", "thermal", "inference_ready"):
            v = ok()
            del v[k]
            with self.assertRaises(ProtocolError, msg=k):
                validate_vos_resources(v)

    def test_invalid_profile_and_thermal(self):
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(profile="turbo"))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(thermal="toasty"))

    def test_zero_total_ram_rejected(self):
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(ram_total_bytes=0))

    def test_bool_is_not_int(self):
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(ai_budget_bytes=True))

    def test_rejects_unbounded_or_nonfinite_numbers(self):
        for value in (float("nan"), float("inf"), float("-inf"), True):
            with self.subTest(value=value), self.assertRaises(ProtocolError):
                validate_vos_resources(ok(psi_full_avg10=value))
        for value in (-1, 101):
            with self.subTest(value=value), self.assertRaises(ProtocolError):
                validate_vos_resources(ok(psi_some_avg10=value))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(ai_budget_bytes=9 * 1024**3))

    def test_null_optional_ok_null_required_not(self):
        validate_vos_resources(ok(battery_percent=None, charging=None, gpu_memory=None, protected_bytes=None))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(ai_budget_bytes=None))

    def test_battery_and_backends_and_models(self):
        validate_vos_resources(ok(
            battery_percent=80, charging=True, gpu_memory="unified",
            backends=["cpu", "gpu"],
            models=[{"id": "phi-3", "resident_bytes": 1024}],
        ))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(battery_percent=101))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(backends=["x" * 64]))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(models=[{"resident_bytes": 1}]))
        with self.assertRaises(ProtocolError):
            validate_vos_resources(ok(models=[{"id": "a"} for _ in range(17)]))


class PlacementTests(unittest.TestCase):
    def test_non_inference_always_eligible(self):
        ok_flag, _ = inference_eligible("hash_files", {"estimated_bytes": 10**12}, ok(inference_ready=False, ai_budget_bytes=0), BLOCKED)
        self.assertTrue(ok_flag)

    def test_missing_vos_is_compatible(self):
        ok_flag, _ = inference_eligible("inference.run", {"estimated_bytes": 10**12}, None, BLOCKED)
        self.assertTrue(ok_flag)

    def test_not_ready_and_thermal(self):
        ok_flag, reason = inference_eligible("inference.run", {}, ok(inference_ready=False), BLOCKED)
        self.assertFalse(ok_flag)
        self.assertIn("not ready", reason)
        ok_flag, reason = inference_eligible("inference.run", {}, ok(thermal="critical"), BLOCKED)
        self.assertFalse(ok_flag)
        self.assertIn("thermal", reason)

    def test_budget_gate_only_when_need_is_known(self):
        vos = ok(ai_budget_bytes=100)
        self.assertTrue(inference_eligible("inference.run", {}, vos, BLOCKED)[0])
        self.assertTrue(inference_eligible("inference.run", {"estimated_bytes": 100}, vos, BLOCKED)[0])
        ok_flag, reason = inference_eligible("inference.run", {"estimated_bytes": 101}, vos, BLOCKED)
        self.assertFalse(ok_flag)
        self.assertIn("budget", reason)

    def test_null_need_is_not_zero(self):
        # estimated_bytes missing or invalid is treated as unspecified, not 0
        self.assertIsNone(estimated_bytes({}))
        self.assertIsNone(estimated_bytes({"estimated_bytes": None}))
        self.assertIsNone(estimated_bytes({"estimated_bytes": True}))
        self.assertEqual(estimated_bytes({"estimated_bytes": 8}), 8)
        self.assertEqual(estimated_bytes({"min_ai_budget_bytes": 4}), 4)

    def test_invalid_memory_requirement_does_not_bypass_gate(self):
        valid, reason = inference_eligible("inference.run", {"estimated_bytes": "unlimited"}, ok(), BLOCKED)
        self.assertFalse(valid)
        self.assertIn("invalid", reason)

    def test_is_inference_op(self):
        self.assertTrue(is_inference_op("inference.run"))
        self.assertTrue(is_inference_op("inference.load"))
        self.assertFalse(is_inference_op("hash_files"))
        self.assertFalse(is_inference_op("coordinator.merge_manifests"))

    def test_placement_prefers_budget_then_profile_then_cooler(self):
        a = placement_key(ok(ai_budget_bytes=200, profile="balanced", thermal="moderate"), 0)
        b = placement_key(ok(ai_budget_bytes=400, profile="balanced", thermal="moderate"), 0)
        c = placement_key(ok(ai_budget_bytes=400, profile="dedicated_worker", thermal="moderate"), 0)
        d = placement_key(ok(ai_budget_bytes=400, profile="dedicated_worker", thermal="none"), 0)
        # fewer running jobs still wins over a huge budget
        e = placement_key(ok(ai_budget_bytes=10**12, profile="dedicated_worker", thermal="none"), 1)
        f = placement_key(None, 0)
        self.assertLess(b, a)
        self.assertLess(c, b)
        self.assertLess(d, c)
        self.assertLess(d, e)
        self.assertLess(a, f)  # known resources before unknown, same load

    def test_heartbeat_merges_into_caps_without_dropping_ops(self):
        caps = {"operations": {"hash_files": {"available": True}}, "device_state": {"battery": 90}}
        merged = json.loads(merge_caps_vos_resources(json.dumps(caps), ok(ai_budget_bytes=7)))
        self.assertEqual(merged["operations"]["hash_files"]["available"], True)
        self.assertEqual(merged["vos_resources"]["ai_budget_bytes"], 7)
        dropped = json.loads(merge_caps_vos_resources(json.dumps(merged), None))
        self.assertNotIn("vos_resources", dropped)
        self.assertIn("operations", dropped)


if __name__ == "__main__":
    unittest.main()
