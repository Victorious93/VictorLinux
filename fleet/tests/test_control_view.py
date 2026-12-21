"""Fleet Control Center view helpers used by both editions. No coordinator process."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from victorfleet import control_view as cv  # noqa: E402


class ControlViewTests(unittest.TestCase):
    def test_linux_prefix_without_platform_still_classifies(self):
        device = {"capabilities": {"operations": {"linux.hardware": {"available": True, "granted": True}}}}
        self.assertEqual(cv.classify_enrolled_device(device), cv.NODE_LINUX)

    def test_mesh_online_is_not_ready(self):
        peer = cv.mesh_peer_view({"name": "pc", "online": True, "os": "linux", "ips": ["100.64.0.8"]})
        self.assertFalse(peer["ready"])
        self.assertEqual(peer["node_type"], cv.NODE_MESH)

    def test_redact_pairing_secret(self):
        clean = cv.redact_secrets({"pairing_secret": "abc", "ok": True})
        self.assertNotIn("pairing_secret", clean)
        self.assertTrue(clean["ok"])

    def test_older_client_without_health_stays_safe(self):
        device = {
            "id": "dev-old", "name": "legacy", "state": "paired", "enabled": True,
            "paused": False, "connected": True, "active_jobs": [],
            "capabilities": {"operations": {"hash_files": {"available": True, "granted": True}}},
        }
        view = cv.device_view(device)
        health = view["health"]
        self.assertFalse(health["present"])
        self.assertFalse(health["opted_in"])
        self.assertIsNone(health["battery_pct"])
        self.assertIn("not reported", health["label"])
        dash = cv.build_dashboard({"running": True, "devices": [device]})
        self.assertFalse(dash["devices"][0]["health"]["present"])

    def test_health_summary_stale_overheating_and_pin(self):
        device = {
            "id": "dev-hot", "name": "hot-phone", "state": "paired", "enabled": True,
            "paused": False, "connected": True, "active_jobs": [],
            "capabilities": {"operations": {"hash_files": {"available": True, "granted": True}}},
        }
        health = {
            "ttl_s": 120, "pin": "dev-hot", "dispatch": False,
            "devices": [{
                "id": "dev-hot", "name": "hot-phone", "state": "paired", "online": True,
                "health_opt_in": True, "pinned": True, "stale": True, "fresh": False,
                "sample_age_seconds": 180.5,
                "summary": {
                    "schema": "victorlinux_fleet_health_v1", "version": 1,
                    "battery_pct": 12, "charging": False, "thermal_status": "overheating",
                    "available_memory_bytes": 256 * 1024 * 1024,
                    "models_available": ["victor-local"], "queued_work": 2,
                },
            }],
        }
        dash = cv.build_dashboard({"running": True, "devices": [device]}, health=health)
        row = dash["devices"][0]["health"]
        self.assertTrue(row["present"])
        self.assertEqual(row["battery_pct"], 12)
        self.assertFalse(row["charging"])
        self.assertEqual(row["thermal_status"], "overheating")
        self.assertTrue(row["overheating"])
        self.assertTrue(row["stale"])
        self.assertTrue(row["expired"])
        self.assertEqual(row["sample_age_seconds"], 180.5)
        self.assertEqual(row["models"], ["victor-local"])
        self.assertEqual(row["models_count"], 1)
        self.assertEqual(row["queued_work"], 2)
        self.assertTrue(row["pinned"])
        self.assertTrue(row["opted_in"])
        line = cv.debian_device_line(dash["devices"][0])
        self.assertIn("OVERHEATING", line)
        self.assertIn("STALE", line)
        self.assertIn("PINNED", line)

    def test_placement_recommendation_and_deferral_notice(self):
        rec = cv.normalize_recommendation({
            "workload": "local_inference",
            "chosen": "dev-ok",
            "chosen_name": "healthy",
            "explanation": "chose dev-ok (healthy) for local_inference",
            "ranked": ["dev-ok"],
            "devices": [
                {"id": "dev-ok", "name": "healthy", "eligible": True, "reasons": [], "pinned": False},
                {"id": "dev-hot", "name": "hot", "eligible": False,
                 "reasons": ["thermal status overheating"], "pinned": False},
            ],
            "pin": {"device_id": None, "satisfied": False, "reason": None},
            "deferred": False,
            "standalone_pc": cv.STANDALONE_PLACEMENT_NOTICE,
            "dispatch": True,
        })
        self.assertEqual(rec["chosen"], "dev-ok")
        self.assertFalse(rec["dispatch"])
        self.assertEqual(rec["exclusions"][0]["reasons"], ["thermal status overheating"])
        deferred = cv.normalize_recommendation({
            "workload": "automation",
            "chosen": None,
            "explanation": "No suitable phone for automation; work is deferred.",
            "devices": [{"id": "dev-off", "name": "offline", "eligible": False, "reasons": ["device offline"]}],
            "deferred": True,
            "dispatch": False,
        })
        self.assertTrue(deferred["deferred"])
        self.assertFalse(deferred["dispatch"])
        self.assertIn("Standalone PC operation is preserved", deferred["standalone_pc"])
        text = cv.debian_placement_text(deferred)
        self.assertIn("work deferred", text)
        self.assertIn("Standalone PC", text)
        self.assertIn("dispatch: false", text)

    def test_pin_unpin_helpers_call_existing_cli_and_never_dispatch(self):
        calls = []

        def fleet(args):
            calls.append(list(args))
            if args[0] == "pin":
                return {"ok": True, "pin": args[1]}
            if args[0] == "unpin":
                return {"ok": True, "pin": None}
            if args[:2] == ["health", "--json"]:
                return {"ttl_s": 120, "pin": None, "devices": [], "dispatch": False}
            if args[0] == "recommend":
                return {"workload": args[1], "chosen": None, "deferred": True, "devices": [],
                        "explanation": "No suitable phone", "dispatch": False}
            return {"error": "unexpected"}

        pinned = cv.owner_pin(fleet, "dev-phone01")
        self.assertEqual(pinned["pin"], "dev-phone01")
        self.assertFalse(pinned["dispatch"])
        unpinned = cv.owner_unpin(fleet)
        self.assertIsNone(unpinned["pin"])
        self.assertFalse(unpinned["dispatch"])
        rec = cv.fetch_placement_recommendation(fleet, "rest")
        self.assertFalse(rec["dispatch"])
        self.assertTrue(rec["deferred"])
        self.assertEqual(calls[0], ["pin", "dev-phone01"])
        self.assertEqual(calls[1], ["unpin"])
        self.assertEqual(calls[2], ["recommend", "rest", "--json"])
        bad = cv.owner_pin(fleet, "../etc/passwd")
        self.assertIn("error", bad)

    def test_local_worker_status_redacts_secrets_and_classifies_approval(self):
        view = cv.normalize_local_worker_health({
            "enrolled": True, "device_id": "device-local-1", "revoked": False,
            "coordinator_pin_present": True, "host_approval": "approved",
            "policy": {"workspace": None, "model_port": None, "model": None, "model_key_file": None,
                       "accept_inputs": False, "accept_outputs": False, "ai_budget_cap_mib": None},
            "credential": "must-not-leak", "token": "nope",
        }, service="inactive")
        self.assertEqual(view["host_approval"], "approved")
        self.assertTrue(view["policy_digest"])
        blob = str(view)
        self.assertNotIn("must-not-leak", blob)
        self.assertNotIn("nope", blob)
        self.assertFalse(view["auto_start"])

    def test_local_worker_confirm_and_systemd_absent(self):
        self.assertEqual(cv.classify_user_service(1, "", "Failed to connect to bus: No medium found"), "unavailable")
        refused = cv.owner_revoke_host(lambda args: {"message": "revoked"}, {})
        self.assertIn("confirmation", refused["error"])
        missing = cv.fetch_local_worker_status(
            lambda args: {"error": "victor-linux-worker is not installed", "missing": True},
            lambda: "unavailable",
        )
        self.assertTrue(missing["standalone"])
        self.assertIn("not installed", missing["message"])


if __name__ == "__main__":
    unittest.main()
