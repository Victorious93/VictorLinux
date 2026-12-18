"""Coordinator side of DroidCommand's `victortasker_workflow` operation, with an in-process coordinator and
synthetic phones. The phone contract is DroidCommand-AI docs/VICTORTASKER.md ("VictorLinux workflow requests")."""
import json
import sys
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import cli, workflows
from victorfleet.protocol import ProtocolError, envelope
from victorfleet.scheduler import Coordinator
from victorfleet.store import Store

OP = workflows.TASKER_OP
PHONE, OTHER, OFF = "fixture-tasker-phone", "fixture-other-phone", "fixture-tasker-off"


def phone_caps(offered=True):
    """What DroidCommand reports: available only while the owner turned the route on and offered a workflow, and
    always `owner_interaction_required`, because the owner approves every run on the phone."""
    if offered:
        state = {"available": True, "granted": True, "owner_interaction_required": True}
    else:
        state = {"available": False, "granted": False, "status": "permission_needed",
                 "reason": "VictorLinux workflow requests are off on this phone"}
    return {"operations": {OP: state, "hash_files": {"available": True, "granted": True}},
            "root": {"available": False, "granted": False}, "max_concurrent": 1,
            "device_state": {"battery_percent": 90, "charging": True, "thermal": "none", "free_storage_bytes": 1 << 30}}


class TaskerPlanBuilder(unittest.TestCase):
    def test_one_pinned_job_with_only_the_workflow_id(self):
        spec = workflows.tasker_workflow_plan("morning-check-1", PHONE)
        job, = spec["jobs"]
        self.assertEqual(job["op"], OP)
        self.assertEqual(job["args"], {"workflow_id": "morning-check-1"})
        self.assertEqual(job["device"], PHONE)
        self.assertIs(job["idempotent"], False)
        self.assertEqual(job["max_attempts"], 1)
        self.assertNotIn("deadline_s", job)
        self.assertEqual(workflows.tasker_workflow_plan("a", PHONE, 600)["jobs"][0]["deadline_s"], 600)

    def test_refuses_ids_the_phone_would_refuse(self):
        for bad in ("", "x" * 129, "has space", "../etc", "dots.not.allowed", "under_score", "ünïcode", 7, None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                workflows.tasker_workflow_plan(bad, PHONE)
        workflows.tasker_workflow_plan("A-" + "z" * 126, PHONE)       # 128 characters is the limit

    def test_refuses_a_missing_or_malformed_device(self):
        for bad in ("", None, "bad device", "x" * 97):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                workflows.tasker_workflow_plan("wf-1", bad)


class TaskerRoute(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.store = Store(Path(root.name) / "state")
        self.addCleanup(self.store.close)
        self.t = [1_000_000.0]
        self.coord = Coordinator(self.store, {"plan_approval": False}, clock=lambda: self.t[0])
        workflows.register(self.coord)
        with self.store.tx() as db:
            for device in (PHONE, OTHER, OFF):
                db.execute("INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,created_ms) VALUES(?,?,?,?,?,?)",
                           (device, "Fixture", "fixture-key", device, device, self.coord.now()))
        for device, offered in ((PHONE, True), (OTHER, True), (OFF, False)):
            self.hello(device, offered)

    def hello(self, device, offered=True):
        self.coord.handle({"id": device}, envelope("hello", device, "coordinator", {
            "capabilities": phone_caps(offered), "app_version": "fixture-1", "running": []}))

    def submit(self, spec):
        plan = self.coord.submit_plan(spec, auto_approve=False)
        self.coord.approve_plan(plan)
        self.coord.tick()
        return plan

    def take(self, device):
        """Drain one assignment and acknowledge it, as the phone's transport does, so a later drain shows only new work."""
        offer, = self.coord.drain(device)
        self.coord.ack_outbox(device, [offer["msg_id"]])
        return offer

    def job(self):
        return self.store.one("SELECT * FROM jobs WHERE op=?", (OP,))

    def bad(self, job):
        with self.assertRaises(ProtocolError) as cm:
            self.coord.submit_plan({"jobs": [job]}, auto_approve=False)
        self.assertEqual(cm.exception.code, "bad_request")

    def test_assigned_to_the_named_phone_only_with_the_exact_args(self):
        self.submit(workflows.tasker_workflow_plan("wf-1", PHONE))
        self.assertEqual(self.coord.drain(OTHER), [])
        offer, = self.coord.drain(PHONE)
        self.assertEqual(offer["type"], "assignment")
        self.assertEqual(offer["payload"]["op"], OP)
        self.assertEqual(offer["payload"]["args"], {"workflow_id": "wf-1"})
        self.assertEqual(self.job()["state"], "assigned")

    def test_owner_interaction_flag_does_not_hold_this_operation_back(self):
        # DroidCommand always flags this operation, because the owner approves on the phone. Before this route the
        # coordinator treated the flag as "blocked" and the job stayed queued for ever.
        self.submit(workflows.tasker_workflow_plan("wf-1", PHONE))
        self.assertNotEqual(self.job()["state"], "queued")
        # Other operations keep the old rule.
        caps = phone_caps()
        caps["operations"]["hash_files"]["owner_interaction_required"] = True
        self.coord.handle({"id": OTHER}, envelope("hello", OTHER, "coordinator", {
            "capabilities": caps, "app_version": "fixture-1", "running": []}))
        self.submit({"jobs": [{"key": "h", "op": "hash_files", "args": {}, "device": OTHER}]})
        self.assertEqual(self.store.one("SELECT state FROM jobs WHERE op='hash_files'")["state"], "queued")

    def test_not_assigned_while_the_phone_has_the_route_off(self):
        self.submit(workflows.tasker_workflow_plan("wf-1", OFF))
        self.assertEqual(self.coord.drain(OFF), [])
        self.assertEqual(self.job()["state"], "queued")
        self.hello(OFF, offered=True)                  # owner turns it on and offers a workflow
        self.coord.tick()
        offer, = self.coord.drain(OFF)
        self.assertEqual(offer["payload"]["args"], {"workflow_id": "wf-1"})

    def test_plans_with_other_args_or_no_phone_are_refused_at_submission(self):
        base = {"key": "t", "op": OP, "device": PHONE}
        self.bad(dict(base, args={}))
        self.bad(dict(base, args={"workflow_id": "wf-1", "steps": ["rm -rf /"]}))
        self.bad(dict(base, args={"workflow_id": "wf-1", "command": "id"}))
        self.bad(dict(base, args={"workflow_id": 5}))
        self.bad(dict(base, args={"workflow_id": "bad id"}))
        self.bad({"key": "t", "op": OP, "args": {"workflow_id": "wf-1"}})      # no device: ids are per phone
        self.assertEqual(self.store.q("SELECT id FROM jobs"), [])

    def test_owner_wait_then_success_is_recorded(self):
        self.submit(workflows.tasker_workflow_plan("wf-1", PHONE))
        offer = self.take(PHONE)
        p = offer["payload"]
        ref = {"job_id": p["job_id"], "attempt": p["attempt"]}
        self.coord.handle({"id": PHONE}, envelope("ack", PHONE, "coordinator", ref))
        self.coord.handle({"id": PHONE}, envelope("approval_needed", PHONE, "coordinator",
                                                  dict(ref, reason="VictorLinux asks to run the VictorTasker workflow")))
        self.assertEqual(self.job()["state"], "awaiting_approval")
        result = {"workflow_id": "wf-1", "run_id": "fleet:" + p["job_id"], "succeeded": True, "summary": "1/1 steps"}
        self.coord.handle({"id": PHONE}, envelope("complete", PHONE, "coordinator", dict(ref, result=result)))
        job = self.job()
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]), result)

    def test_owner_decline_fails_without_a_retry(self):
        self.submit(workflows.tasker_workflow_plan("wf-1", PHONE))
        offer = self.take(PHONE)
        p = offer["payload"]
        self.coord.handle({"id": PHONE}, envelope("fail", PHONE, "coordinator", {
            "job_id": p["job_id"], "attempt": p["attempt"], "side_effects": "none",
            "error": {"code": "permission_denied", "message": "The owner declined"}}))
        self.assertEqual(self.job()["state"], "failed")
        self.coord.tick()
        self.assertEqual(self.coord.drain(PHONE), [])

    def test_a_lost_running_attempt_is_parked_for_review_not_replayed(self):
        self.submit(workflows.tasker_workflow_plan("wf-1", PHONE))
        offer = self.take(PHONE)
        p = offer["payload"]
        self.coord.handle({"id": PHONE}, envelope("ack", PHONE, "coordinator", {"job_id": p["job_id"], "attempt": p["attempt"]}))
        self.t[0] += self.coord.cfg["lease_s"] + 5       # phone goes silent mid-run
        self.coord.tick()
        self.assertEqual(self.job()["state"], "needs_review")
        self.assertEqual(self.coord.drain(PHONE), [])

    def test_cli_submits_an_unapproved_plan_and_refuses_bad_ids_locally(self):
        with patch.object(cli, "call", return_value={"plan": "fixture"}) as call, patch.object(cli, "show"):
            self.assertIsNone(cli.main(["workflow", "tasker", "--device", PHONE, "--workflow-id", "wf-1"]))
        method, route, body = call.call_args.args
        self.assertEqual((method, route), ("POST", "/plans"))
        self.assertIs(body["auto_approve"], False)
        self.assertEqual(body["spec"]["jobs"][0]["args"], {"workflow_id": "wf-1"})
        with patch.object(cli, "call") as call, patch("sys.stderr"):
            self.assertEqual(cli.main(["workflow", "tasker", "--device", PHONE, "--workflow-id", "bad id"]), 2)
        call.assert_not_called()


if __name__ == "__main__":
    unittest.main()
