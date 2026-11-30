"""HTTPS coordinator integration tests for VictoriousOS resource placement.

These simulate phones; they verify protocol, storage, and dispatch but not Android hardware.
"""
import json
import unittest
from test_fleet import Base


def resources(budget, ready=True, thermal="none", profile="balanced"):
    return {
        "schema": 1, "profile": profile, "ram_total_bytes": 8 * 1024**3,
        "ram_available_bytes": 4 * 1024**3, "ai_budget_bytes": budget,
        "thermal": thermal, "inference_ready": ready,
    }


def hello_with_resources(worker, report):
    caps = worker.caps()
    caps["vos_resources"] = report
    return worker.exchange([worker.msg("hello", {
        "capabilities": caps, "app_version": "vos-integration-test", "running": [],
    })])


class VictoriousOSCoordinatorIntegration(Base):
    def test_inference_uses_live_ram_budget(self):
        op = {"inference.run": {"available": True, "granted": True}}
        small = self.worker("small", ops=op)
        large = self.worker("large", ops=op)
        self.assertEqual(hello_with_resources(small, resources(100))[0], 200)
        self.assertEqual(hello_with_resources(large, resources(500))[0], 200)
        pid = self.plan([{"key": "run", "op": "inference.run", "args": {"estimated_bytes": 150}}])
        self.tick()
        row = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.run",))
        self.assertEqual(row["device_id"], large.device_id)

    def test_heartbeat_updates_budget_without_discarding_capabilities(self):
        op = {"inference.run": {"available": True, "granted": True}}
        worker = self.worker("dynamic", ops=op)
        self.assertEqual(hello_with_resources(worker, resources(500))[0], 200)
        status, payload = worker.exchange([worker.msg("heartbeat", {
            "device_state": worker.device_state,
            "vos_resources": resources(40, ready=False),
        })])
        self.assertEqual(status, 200)
        self.assertTrue(payload["results"][0]["ok"])
        caps = json.loads(self.svc.store.one("SELECT caps_json FROM devices WHERE id=?", (worker.device_id,))["caps_json"])
        self.assertEqual(caps["vos_resources"]["ai_budget_bytes"], 40)
        self.assertTrue(caps["operations"]["inference.run"]["available"])
        pid = self.plan([{"key": "run", "op": "inference.run", "args": {"estimated_bytes": 10}}])
        self.tick()
        self.assertEqual(self.job(pid, "run")["state"], "queued")

    def test_missing_rom_resources_blocks_inference_until_restored(self):
        op = {"inference.run": {"available": True, "granted": True}}
        worker = self.worker("intermittent", ops=op)
        self.assertEqual(hello_with_resources(worker, resources(500))[0], 200)

        # A phone loses Binder permission: heartbeat remains valid but has no ROM report.
        status, response = worker.exchange([worker.msg("heartbeat", {
            "device_state": worker.device_state,
        })])
        self.assertEqual(status, 200)
        self.assertTrue(response["results"][0]["ok"])
        caps = json.loads(self.svc.store.one("SELECT caps_json FROM devices WHERE id=?",
                                            (worker.device_id,))["caps_json"])
        self.assertTrue(caps["_vos_resources_missing"])
        self.assertNotIn("vos_resources", caps)
        self.assertTrue(caps["operations"]["inference.run"]["available"])

        pid = self.plan([{"key": "infer", "op": "inference.run", "args": {"estimated_bytes": 200}}])
        self.tick()
        self.assertEqual(self.job(pid, "infer")["state"], "queued")

        # A fresh report restores eligibility without pairing again.
        status, response = worker.exchange([worker.msg("heartbeat", {
            "device_state": worker.device_state,
            "vos_resources": resources(500),
        })])
        self.assertEqual(status, 200)
        self.assertTrue(response["results"][0]["ok"])
        self.tick()
        self.assertEqual(self.job(pid, "infer")["state"], "assigned")

    def test_hello_without_rom_resources_keeps_previous_device_safety_marker(self):
        op = {"inference.run": {"available": True, "granted": True}}
        worker = self.worker("downgraded", ops=op)
        self.assertEqual(hello_with_resources(worker, resources(500))[0], 200)
        status, response = worker.exchange([worker.msg("hello", {
            "capabilities": worker.caps(), "app_version": "downgraded", "running": [],
        })])
        self.assertEqual(status, 200)
        self.assertTrue(response["results"][0]["ok"])
        caps = json.loads(self.svc.store.one("SELECT caps_json FROM devices WHERE id=?",
                                            (worker.device_id,))["caps_json"])
        self.assertTrue(caps["_vos_resources_missing"])
        pid = self.plan([{"key": "infer", "op": "inference.run", "args": {}}])
        self.tick()
        self.assertEqual(self.job(pid, "infer")["state"], "queued")

    def test_invalid_telemetry_rejected_and_legacy_worker_still_eligible(self):
        op = {"inference.run": {"available": True, "granted": True}}
        bad = self.worker("bad", ops=op)
        legacy = self.worker("legacy", ops=op)
        response = bad.exchange([bad.msg("heartbeat", {
            "device_state": bad.device_state,
            "vos_resources": resources(-1),
        })])[1]
        self.assertEqual(response["results"][0]["error"]["code"], "bad_request")
        pid = self.plan([{"key": "run", "op": "inference.run", "args": {"estimated_bytes": 123}}])
        self.tick()
        row = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.run",))
        self.assertIn(row["device_id"], {bad.device_id, legacy.device_id})


if __name__ == "__main__":
    unittest.main()
