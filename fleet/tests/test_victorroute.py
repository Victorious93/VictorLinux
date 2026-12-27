"""VictorRoute preview constraints and synthetic placement comparison.

Uses an in-process coordinator and SQLite. No jobs are started, no prompts are
sent, and no paired hardware is measured.
"""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from victorfleet.protocol import envelope
from victorfleet.scheduler import Coordinator
from victorfleet.server import AdminHandler
from victorfleet.store import Store
from victorfleet.victorroute import baseline_placement, compare_scenarios, preview


class VictorRoutePreviewTest(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "state")
        self.addCleanup(self.store.close)
        self.coord = Coordinator(self.store, {"plan_approval": False})

    def call(self, method, path, body):
        handler = AdminHandler.__new__(AdminHandler)
        handler.service = SimpleNamespace(coord=self.coord, store=self.store)
        handler.path = path
        handler._body = lambda limit: json.dumps(body)
        with patch.object(handler, "_json") as send:
            handler._dispatch(method)
        return send.call_args.args

    def add_device(self, alias, passed=97, latency=100, advertise=True, vos=None,
                   device_state=None, health=None, hello=True, vram=None,
                   complexity=None, profile="balanced"):
        with self.store.tx() as db:
            db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) VALUES(?,?,?,?,?,?)",
                       (alias, "Fixture", "fixture-key", alias, alias, self.coord.now()))
        op = dict(available=True, granted=True)
        if advertise:
            op["model_id"] = alias
        resources = dict(schema=1, profile=profile, thermal="none", inference_ready=True,
                         ram_total_bytes=8192, ram_available_bytes=4096, ai_budget_bytes=4096)
        if vos:
            resources.update(vos)
        if vram is not None:
            resources["vram_available_bytes"] = vram
        if complexity is not None:
            resources["max_complexity"] = complexity
        caps = {"operations": {"inference.run": op},
                "device_state": dict(device_state or {}),
                "vos_resources": resources}
        if health is not None:
            caps["health_opt_in"] = True
            caps["health_summary"] = health
        if hello:
            self.coord.handle({"id": alias}, envelope("hello", alias, "coordinator", {
                "capabilities": caps, "app_version": "fixture-1", "running": []}))
        row = dict(device=alias, model_id=alias, passed=passed, total=100,
                   p95_ms=latency, estimated_bytes=1024)
        return row

    def spec(self, candidates, **extra):
        body = dict(app="VictorSMS", task="draft", candidates=candidates)
        body.update(extra)
        return body

    def reasons(self, result):
        return {row["device"]: row["reason"] for row in result["rejected"]}

    def test_legacy_preview_keeps_ranking_and_creates_no_jobs(self):
        slow = self.add_device("slow", 97, 200)
        fast = self.add_device("fast", 97, 100)
        weak = self.add_device("weak", 89, 1)
        result = preview(self.coord, self.spec([slow, weak, fast]))
        self.assertTrue(result["preview_only"])
        self.assertEqual(result["selected"], fast)
        self.assertEqual(result["eligible"], [fast, slow])
        self.assertEqual(result["rejected"][0]["reason"], "below 90% pass rate")
        self.assertFalse(result["dispatch"])
        self.assertEqual(result["activation"], "owner-controlled")
        self.assertFalse(result["cloud_fallback"])
        self.assertFalse(self.store.q("SELECT id FROM jobs"))

    def test_admin_socket_accepts_legacy_and_extended_fields(self):
        row = self.add_device("local", 96, 80)
        status, payload = self.call("POST", "/victorroute", self.spec([row]))
        self.assertEqual(status, 200)
        self.assertEqual(payload["selected"], row)
        extended = dict(row, sample_age_s=12, ttft_ms=40)
        status, payload = self.call("POST", "/victorroute", self.spec(
            [extended], max_sample_age_s=60, now_ms=self.coord.now()))
        self.assertEqual(status, 200)
        self.assertEqual(payload["selected"]["ttft_ms"], 40)
        self.assertEqual(payload["details"][0]["sample_age_s"], 12)
        self.assertEqual(payload["details"][0]["first_token_ms"], 40)
        self.assertTrue(payload["details"][0]["available"])

    def test_stale_benchmark_is_excluded_with_reason(self):
        fresh = dict(self.add_device("fresh", 95, 120), sample_age_s=30)
        stale = dict(self.add_device("stale", 99, 10), sample_age_s=90000)
        result = preview(self.coord, self.spec([stale, fresh], max_sample_age_s=3600))
        self.assertEqual(result["selected"], fresh)
        self.assertIn("stale", self.reasons(result)["stale"])
        self.assertEqual(result["details"][0]["sample_age_s"], 90000)

    def test_fast_failing_worker_stays_below_pass_floor(self):
        failing = self.add_device("flash", 40, 1, profile="dedicated_worker",
                                  vos=dict(ai_budget_bytes=8000))
        steady = self.add_device("steady", 96, 150, vos=dict(ai_budget_bytes=2048))
        result = preview(self.coord, self.spec([failing, steady]))
        self.assertEqual(result["selected"], steady)
        self.assertEqual(self.reasons(result)["flash"], "below 90% pass rate")
        baseline = baseline_placement(self.coord, self.spec([failing, steady]))
        self.assertEqual(baseline["selected"]["device"], "flash")

    def test_missing_memory_and_vram_fail_closed(self):
        missing_ram = self.add_device("noram")
        # vos validation requires ai_budget_bytes; simulate a later missing report.
        with self.store.tx() as db:
            caps = json.loads(self.store.one("SELECT caps_json FROM devices WHERE id=?", ("noram",))["caps_json"])
            caps["vos_resources"].pop("ai_budget_bytes", None)
            db.execute("UPDATE devices SET caps_json=? WHERE id=?", (json.dumps(caps), "noram"))
        missing_vram = dict(self.add_device("novram", 98, 50), estimated_vram_bytes=2048)
        ok = dict(self.add_device("gpu", 94, 90, vram=4096), estimated_vram_bytes=2048)
        ram_result = preview(self.coord, self.spec([missing_ram]))
        self.assertIsNone(ram_result["selected"])
        self.assertEqual(ram_result["rejected"][0]["reason"], "unknown AI memory budget")
        vram_result = preview(self.coord, self.spec([missing_vram, ok], require_vram=True))
        self.assertEqual(vram_result["selected"]["device"], "gpu")
        self.assertEqual(self.reasons(vram_result)["novram"], "unknown VRAM budget")

    def test_overheating_and_throttled_workers_are_rejected(self):
        hot = self.add_device("hot", 99, 10, device_state=dict(thermal="severe"))
        warm = self.add_device("warm", 98, 20, vos=dict(thermal="moderate"))
        cool = self.add_device("cool", 93, 80)
        result = preview(self.coord, self.spec([hot, warm, cool]))
        self.assertEqual(result["selected"], cool)
        self.assertIn("thermal", self.reasons(result)["hot"])
        self.assertEqual(self.reasons(result)["warm"], "worker is thermally throttled (moderate)")

    def test_low_battery_discharging_peer_is_rejected(self):
        phone = self.add_device("phone", 99, 10, device_state=dict(battery_percent=12, charging=False))
        laptop = self.add_device("laptop", 94, 70, device_state=dict(battery_percent=18, charging=False))
        desk = self.add_device("desk", 93, 90, device_state=dict(battery_percent=18, charging=True))
        result = preview(self.coord, self.spec([phone, laptop, desk]))
        self.assertEqual(result["selected"], desk)
        self.assertEqual(self.reasons(result)["phone"], "battery below policy")
        self.assertEqual(self.reasons(result)["laptop"], "low battery while discharging")

    def test_privacy_never_routes_private_tasks_to_disallowed_or_cloud_peers(self):
        local = self.add_device("local")
        remote = self.add_device("remote")
        cloud = dict(self.add_device("cloudpeer"), cloud=True)
        denied = preview(self.coord, self.spec([local, remote], privacy="private"))
        self.assertIsNone(denied["selected"])
        self.assertTrue(all("explicit local peer list" in row["reason"] for row in denied["rejected"]))
        allowed = preview(self.coord, self.spec(
            [local, remote, cloud], privacy="local-only", allowed_devices=["local"]))
        self.assertEqual(allowed["selected"]["device"], "local")
        self.assertEqual(self.reasons(allowed)["remote"], "privacy policy disallows this peer")
        self.assertEqual(self.reasons(allowed)["cloudpeer"], "cloud fallback is not allowed")
        self.assertFalse(allowed["cloud_fallback"])

    def test_task_complexity_is_checked_before_ranking(self):
        small = self.add_device("small", 99, 10, complexity=2)
        large = self.add_device("large", 94, 80, complexity=5)
        unknown = self.add_device("unknown", 98, 20)
        result = preview(self.coord, self.spec([small, large, unknown], complexity=4))
        self.assertEqual(result["selected"]["device"], "large")
        self.assertEqual(self.reasons(result)["small"], "task complexity exceeds worker capability")
        self.assertEqual(self.reasons(result)["unknown"], "unknown task complexity support")

    def test_disconnected_or_ineligible_pin_fails_closed(self):
        pinned = self.add_device("pinned", 99, 10)
        other = self.add_device("other", 94, 40)
        with self.store.tx() as db:
            db.execute("UPDATE devices SET last_seen_ms=? WHERE id=?", (0, "pinned"))
        result = preview(self.coord, self.spec([pinned, other], pin_device="pinned"))
        self.assertIsNone(result["selected"])
        self.assertFalse(result["pin"]["satisfied"])
        self.assertEqual(result["pin"]["reason"], "pinned worker is disconnected")
        self.assertEqual(self.reasons(result)["pinned"], "device offline")
        self.assertEqual(self.reasons(result)["other"], "pinned to another worker")
        self.assertEqual(result["eligible"], [])
        missing = preview(self.coord, self.spec([other], pin_model="pinned"))
        self.assertIsNone(missing["selected"])
        self.assertIn("missing from the candidate list", missing["pin"]["reason"])

    def test_malformed_optional_fields_are_rejected(self):
        row = self.add_device("test")
        for spec in (
            self.spec([dict(row, prompt="private")]),
            self.spec([dict(row, ttft_ms=True)]),
            self.spec([row], privacy="cloud"),
            self.spec([row], unexpected=True),
        ):
            self.assertEqual(self.call("POST", "/victorroute", spec)[0], 400)

    EVIDENCE = dict(model_revision="rev-2026-12-01", runtime="llama.cpp b5000", quantization="Q4_K_M",
                    context=4096, worker_class="phone-8gb", method="median of 5 warm runs")

    def test_evidence_is_validated_shown_and_never_changes_ranking(self):
        slow = self.add_device("slow", 97, 200)
        fast = self.add_device("fast", 97, 100)
        plain = preview(self.coord, self.spec([slow, fast]))
        with_ev = preview(self.coord, self.spec([dict(slow, evidence=self.EVIDENCE), fast]))
        self.assertEqual([r["device"] for r in with_ev["eligible"]], [r["device"] for r in plain["eligible"]])
        self.assertEqual(with_ev["selected"]["device"], "fast")
        by_device = {d["device"]: d for d in with_ev["details"]}
        self.assertEqual(by_device["slow"]["evidence"], self.EVIDENCE)
        self.assertIsNone(by_device["fast"]["evidence"])
        self.assertFalse(with_ev["dispatch"])
        self.assertFalse(self.store.q("SELECT id FROM jobs"))

    def test_incomplete_or_malformed_evidence_is_rejected_whole(self):
        row = self.add_device("test")
        missing = {k: v for k, v in self.EVIDENCE.items() if k != "quantization"}
        bad = (
            missing,
            dict(self.EVIDENCE, extra="x"),
            dict(self.EVIDENCE, context=0),
            dict(self.EVIDENCE, context=True),
            dict(self.EVIDENCE, context=10_000_001),
            dict(self.EVIDENCE, runtime=""),
            dict(self.EVIDENCE, runtime=" llama.cpp"),
            dict(self.EVIDENCE, method="x" * 81),
            dict(self.EVIDENCE, worker_class="/data/data/app/files"),
            dict(self.EVIDENCE, model_revision="a\nb"),
            dict(self.EVIDENCE, method=5),
            "not an object",
            None,
        )
        for evidence in bad:
            with self.subTest(evidence=evidence):
                self.assertEqual(self.call("POST", "/victorroute", self.spec([dict(row, evidence=evidence)]))[0], 400)
        self.assertEqual(self.call("POST", "/victorroute", self.spec([dict(row, evidence=self.EVIDENCE)]))[0], 200)

    def test_compare_scenarios_reports_quality_latency_and_failure_rate(self):
        stale_fast = dict(self.add_device("stale", 99, 8, profile="dedicated_worker"), sample_age_s=100000)
        stale_ok = dict(self.add_device("fresh", 94, 90), sample_age_s=20)
        failing = self.add_device("flash", 50, 5, profile="dedicated_worker", vos=dict(ai_budget_bytes=8000))
        steady = self.add_device("steady", 96, 140, vos=dict(ai_budget_bytes=2048))
        novram = dict(self.add_device("novram", 99, 9, profile="dedicated_worker"), estimated_vram_bytes=1024)
        gpu = dict(self.add_device("gpu", 95, 70, vram=4096), estimated_vram_bytes=1024)
        hot = self.add_device("hot", 99, 6, vos=dict(thermal="moderate", ai_budget_bytes=8000),
                              profile="dedicated_worker")
        cool = self.add_device("cool", 93, 110)
        low = self.add_device("low", 99, 7, profile="dedicated_worker",
                              device_state=dict(battery_percent=18, charging=False),
                              vos=dict(ai_budget_bytes=8000))
        charged = self.add_device("charged", 94, 100, device_state=dict(battery_percent=80, charging=True))
        pinned = self.add_device("pinme", 98, 15)
        fallback = self.add_device("fallback", 94, 50, profile="dedicated_worker",
                                   vos=dict(ai_budget_bytes=8000))
        with self.store.tx() as db:
            db.execute("UPDATE devices SET last_seen_ms=? WHERE id=?", (0, "pinme"))

        report = compare_scenarios(self.coord, [
            dict(name="stale benchmark scores", spec=self.spec([stale_fast, stale_ok], max_sample_age_s=3600)),
            dict(name="fast failing worker", spec=self.spec([failing, steady])),
            dict(name="missing memory or VRAM data", spec=self.spec([novram, gpu], require_vram=True)),
            dict(name="overheating or thermal-throttled worker", spec=self.spec([hot, cool])),
            dict(name="low-battery peer", spec=self.spec([low, charged])),
            dict(name="disconnected pinned model", spec=self.spec([pinned, fallback], pin_device="pinme")),
        ])
        self.assertTrue(report["preview_only"])
        self.assertFalse(report["dispatch"])
        names = [row["name"] for row in report["scenarios"]]
        self.assertEqual(names, [
            "stale benchmark scores",
            "fast failing worker",
            "missing memory or VRAM data",
            "overheating or thermal-throttled worker",
            "low-battery peer",
            "disconnected pinned model",
        ])
        by_name = {row["name"]: row for row in report["scenarios"]}

        stale = by_name["stale benchmark scores"]
        self.assertEqual(stale["baseline_selected"]["device"], "stale")
        self.assertEqual(stale["victorroute_selected"]["device"], "fresh")
        self.assertGreater(stale["baseline"]["quality"], stale["victorroute"]["quality"])
        self.assertLess(stale["baseline"]["latency_ms"], stale["victorroute"]["latency_ms"])

        failing_row = by_name["fast failing worker"]
        self.assertEqual(failing_row["baseline_selected"]["device"], "flash")
        self.assertEqual(failing_row["victorroute_selected"]["device"], "steady")
        self.assertGreater(failing_row["baseline"]["failure_rate"], failing_row["victorroute"]["failure_rate"])
        self.assertTrue(failing_row["baseline"]["below_pass_floor"])
        self.assertFalse(failing_row["victorroute"]["below_pass_floor"])

        memory = by_name["missing memory or VRAM data"]
        self.assertEqual(memory["victorroute_selected"]["device"], "gpu")
        self.assertEqual(memory["baseline_selected"]["device"], "novram")

        thermal = by_name["overheating or thermal-throttled worker"]
        self.assertEqual(thermal["baseline_selected"]["device"], "hot")
        self.assertEqual(thermal["victorroute_selected"]["device"], "cool")

        battery = by_name["low-battery peer"]
        self.assertEqual(battery["baseline_selected"]["device"], "low")
        self.assertEqual(battery["victorroute_selected"]["device"], "charged")

        pin = by_name["disconnected pinned model"]
        self.assertEqual(pin["baseline_selected"]["device"], "fallback")
        self.assertIsNone(pin["victorroute_selected"])
        self.assertEqual(pin["victorroute"]["failure_rate"], 1.0)
        self.assertFalse(pin["pin"]["satisfied"])
        self.assertFalse(self.store.q("SELECT id FROM jobs"))


if __name__ == "__main__":
    unittest.main()
