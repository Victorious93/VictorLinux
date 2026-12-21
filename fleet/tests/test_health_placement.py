"""Optional fleet health summaries and read-only workload placement.

Three simulated phones talk to a real local coordinator (TLS + SQLite). This
does not boot VictorLinux or exercise physical Android hardware.
"""
import json
import os
import sys
import unittest
from datetime import datetime, timezone

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))

from test_fleet import Base
from victorfleet.cli import UnixConn
from victorfleet.health import ProtocolError, validate_health_fields, validate_health_summary
from victorfleet.health_placement import inspect_health, pin_device, recommend, unpin_device
from victorfleet.protocol import validate_envelope, validate_worker_payload


def summary(clock, **overrides):
    body = {
        "schema": "victorlinux_fleet_health_v1",
        "version": 1,
        "sampled_at": clock(),
        "battery_pct": 80,
        "charging": True,
        "thermal_status": "nominal",
        "available_memory_bytes": 2 * 1024 ** 3,
        "models_available": ["victor-local"],
        "queued_work": 0,
    }
    body.update(overrides)
    return body


class HealthPlacementTests(Base):
    def enroll_phone(self, name, health=None, **kw):
        worker = self.worker(name, **kw)
        if health is not None:
            self.send_health(worker, health)
        return worker

    def send_health(self, worker, health, opt_in=True):
        caps = worker.caps()
        caps["health_opt_in"] = opt_in
        caps["health_summary"] = health
        status, payload = worker.exchange([worker.msg("hello", {
            "capabilities": caps, "app_version": "health-sim", "running": [],
        })])
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["results"][0]["ok"], payload)
        status, payload = worker.exchange([worker.msg("heartbeat", {
            "device_state": worker.device_state,
            "health_opt_in": opt_in,
            "health_summary": health,
        })])
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["results"][0]["ok"], payload)
        return payload

    def heartbeat_plain(self, worker):
        status, payload = worker.exchange([worker.msg("heartbeat", {"device_state": worker.device_state})])
        self.assertEqual(status, 200, payload)
        self.assertTrue(payload["results"][0]["ok"], payload)

    def three_phones(self):
        healthy = self.enroll_phone("healthy", summary(self.clock, queued_work=1, battery_pct=70, charging=True))
        hot = self.enroll_phone("hot", summary(self.clock, thermal_status="overheating", queued_work=0,
                                               battery_pct=90, charging=True))
        offline = self.enroll_phone("offline", summary(self.clock, queued_work=0, battery_pct=95, charging=True))
        self.tick(advance=46)
        self.send_health(healthy, summary(self.clock, queued_work=1, battery_pct=70, charging=True))
        self.send_health(hot, summary(self.clock, thermal_status="overheating", queued_work=0,
                                      battery_pct=90, charging=True))
        return healthy, hot, offline

    def reasons_for(self, result, device_id):
        for entry in result["devices"]:
            if entry["id"] == device_id:
                return entry["reasons"]
        self.fail(f"missing device {device_id}")

    def test_compute_picks_healthy_phone_and_explains_exclusions(self):
        healthy, hot, offline = self.three_phones()
        for workload in ("local_inference", "automation"):
            result = recommend(self.coord, workload, model="victor-local" if workload == "local_inference" else None)
            self.assertEqual(result["chosen"], healthy.device_id, result)
            self.assertFalse(result["dispatch"])
            self.assertIn("device offline", self.reasons_for(result, offline.device_id))
            self.assertIn("thermal status overheating", self.reasons_for(result, hot.device_id))
            self.assertIn(healthy.device_id, result["explanation"])

    def test_rest_and_maintenance_identify_overheating_phone(self):
        healthy, hot, offline = self.three_phones()
        for workload in ("rest", "maintenance"):
            result = recommend(self.coord, workload)
            self.assertEqual(result["chosen"], hot.device_id, result)
            self.assertIn("overheating", result["explanation"])
            self.assertIn("device offline", self.reasons_for(result, offline.device_id))
            self.assertEqual(self.reasons_for(result, healthy.device_id), [])

    def test_no_suitable_phone_defers_and_preserves_standalone_pc(self):
        hot = self.enroll_phone("hot-only", summary(self.clock, thermal_status="overheating"))
        offline = self.enroll_phone("gone", summary(self.clock))
        missing = self.enroll_phone("nomodel", summary(self.clock, models_available=["other-model"]))
        self.tick(advance=46)
        self.send_health(hot, summary(self.clock, thermal_status="overheating"))
        self.send_health(missing, summary(self.clock, models_available=["other-model"]))
        result = recommend(self.coord, "local_inference", model="victor-local")
        self.assertIsNone(result["chosen"])
        self.assertTrue(result["deferred"])
        self.assertFalse(result["dispatch"])
        self.assertIn("deferred", result["explanation"].lower())
        self.assertIn("Standalone PC operation is preserved", result["explanation"])
        self.assertIn("Standalone PC operation is preserved", result["standalone_pc"])
        self.assertIn("thermal status overheating", self.reasons_for(result, hot.device_id))
        self.assertIn("device offline", self.reasons_for(result, offline.device_id))
        self.assertIn("model victor-local not available", self.reasons_for(result, missing.device_id))
        jobs_before = self.svc.store.one("SELECT COUNT(*) c FROM jobs")["c"]
        self.assertEqual(jobs_before, 0)

    def test_owner_pin_prefers_eligible_phone_and_refuses_unsafe_pin(self):
        healthy, hot, offline = self.three_phones()
        busy = self.enroll_phone("busy", summary(self.clock, queued_work=4, battery_pct=60, charging=False))
        pin_device(self.coord, busy.device_id)
        result = recommend(self.coord, "automation")
        self.assertEqual(result["chosen"], busy.device_id, result)
        self.assertTrue(result["pin"]["satisfied"])
        pin_device(self.coord, hot.device_id)
        result = recommend(self.coord, "local_inference")
        self.assertNotEqual(result["chosen"], hot.device_id)
        self.assertFalse(result["pin"]["satisfied"])
        self.assertIn("could not be used", result["pin"]["reason"])
        self.assertIn("overheating", result["pin"]["reason"])
        pin_device(self.coord, offline.device_id)
        result = recommend(self.coord, "automation")
        self.assertFalse(result["pin"]["satisfied"])
        self.assertIn("offline", result["pin"]["reason"])
        unpin_device(self.coord)
        self.assertIsNone(self.svc.store.placement_pin())
        self.assertEqual(healthy.device_id, recommend(self.coord, "automation")["chosen"])

    def test_health_ttl_expiry_marks_stale_and_blocks_ranking(self):
        healthy = self.enroll_phone("ttl", summary(self.clock, queued_work=0))
        view = inspect_health(self.coord, healthy.device_id)["devices"][0]
        self.assertTrue(view["fresh"])
        self.assertFalse(view["stale"])
        self.clock.off += 40
        self.heartbeat_plain(healthy)
        self.clock.off += 40
        self.heartbeat_plain(healthy)
        self.clock.off += 41
        self.heartbeat_plain(healthy)
        view = inspect_health(self.coord, healthy.device_id)["devices"][0]
        self.assertTrue(view["stale"])
        self.assertFalse(view["fresh"])
        self.assertGreater(view["sample_age_seconds"], 120)
        result = recommend(self.coord, "automation")
        self.assertIsNone(result["chosen"])
        self.assertIn("health summary stale", self.reasons_for(result, healthy.device_id))

    def test_revocation_and_opt_out_purge_cached_health(self):
        phone = self.enroll_phone("purge", summary(self.clock))
        row = self.svc.store.one("SELECT health_summary_json, health_opt_in FROM devices WHERE id=?", (phone.device_id,))
        self.assertTrue(row["health_summary_json"])
        self.assertEqual(row["health_opt_in"], 1)
        self.coord.revoke_device(phone.device_id)
        row = self.svc.store.one("SELECT health_summary_json, health_opt_in, health_cached_ms FROM devices WHERE id=?",
                                 (phone.device_id,))
        self.assertIsNone(row["health_summary_json"])
        self.assertIsNone(row["health_cached_ms"])
        self.assertEqual(row["health_opt_in"], 0)

        other = self.enroll_phone("optout", summary(self.clock))
        status, payload = other.exchange([other.msg("heartbeat", {
            "device_state": other.device_state, "health_opt_in": False,
        })])
        self.assertTrue(payload["results"][0]["ok"], payload)
        row = self.svc.store.one("SELECT health_summary_json, health_opt_in FROM devices WHERE id=?", (other.device_id,))
        self.assertIsNone(row["health_summary_json"])
        self.assertEqual(row["health_opt_in"], 0)

        third = self.enroll_phone("nullsum", summary(self.clock))
        status, payload = third.exchange([third.msg("heartbeat", {
            "device_state": third.device_state, "health_summary": None,
        })])
        self.assertTrue(payload["results"][0]["ok"], payload)
        row = self.svc.store.one("SELECT health_summary_json FROM devices WHERE id=?", (third.device_id,))
        self.assertIsNone(row["health_summary_json"])

    def test_older_clients_without_health_fields_still_work(self):
        worker = self.worker("legacy")
        self.heartbeat_plain(worker)
        pid = self.plan([{"key": "hash", "op": "hash_files"}])
        self.tick()
        self.assertEqual(self.job(pid, "hash")["state"], "assigned")
        row = self.svc.store.one("SELECT health_opt_in, health_summary_json FROM devices WHERE id=?", (worker.device_id,))
        self.assertEqual(row["health_opt_in"], 0)
        self.assertIsNone(row["health_summary_json"])
        result = recommend(self.coord, "automation")
        self.assertIsNone(result["chosen"])
        self.assertIn("health sharing not opted in", self.reasons_for(result, worker.device_id))
        fixture = os.path.join(os.path.dirname(__file__), "..", "fixtures", "v1", "heartbeat.json")
        with open(fixture) as fh:
            envelope = json.load(fh)
        validate_envelope(envelope)
        validate_worker_payload("heartbeat", envelope["payload"])
        with open(os.path.join(os.path.dirname(__file__), "..", "fixtures", "v1", "hello_unrooted.json")) as fh:
            hello = json.load(fh)
        validate_envelope(hello)
        validate_worker_payload("hello", hello["payload"])

    def test_rejects_raw_logs_app_history_and_unknown_fields(self):
        worker = self.worker("strict")
        bad_summaries = [
            dict(summary(self.clock), logs=["secret"]),
            dict(summary(self.clock), app_history=[{"app": "sms"}]),
            dict(summary(self.clock), processes=["init"]),
            dict(summary(self.clock), extra=True),
        ]
        for bad in bad_summaries:
            with self.assertRaises(ProtocolError):
                validate_health_summary(bad)
            status, payload = worker.exchange([worker.msg("heartbeat", {
                "device_state": worker.device_state,
                "health_opt_in": True,
                "health_summary": bad,
            })])
            self.assertEqual(status, 200)
            self.assertFalse(payload["results"][0]["ok"], payload)
            self.assertEqual(payload["results"][0]["error"]["code"], "bad_request")
        with self.assertRaises(ProtocolError):
            validate_health_fields({"health_opt_in": True, "health_summary": dict(summary(self.clock), raw_logs="x")})

    def test_iso_sampled_at_and_admin_cli_routes(self):
        iso = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        phone = self.enroll_phone("iso", summary(self.clock, sampled_at=iso))
        view = inspect_health(self.coord, phone.device_id)["devices"][0]
        self.assertIsNotNone(view["sample_age_seconds"])
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request("GET", "/health")
            response = conn.getresponse()
            body = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(body["devices"][0]["id"], phone.device_id)
        finally:
            conn.close()
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request("POST", "/recommend", json.dumps({"workload": "automation"}), {"Content-Type": "application/json"})
            response = conn.getresponse()
            rec = json.loads(response.read())
            self.assertEqual(response.status, 200)
            self.assertEqual(rec["chosen"], phone.device_id)
            self.assertFalse(rec["dispatch"])
        finally:
            conn.close()


if __name__ == "__main__":
    unittest.main()
