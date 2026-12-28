"""VictorRoute replay on the real coordinator (TLS + SQLite) with two SIMULATED workers, a phone and a PC.

Replays four cases from the Mobile AI roadmap item: a phone-only request, a pinned PC that disconnects, a denied cloud
route and a duplicate completion. Eligibility is enforced before ranking, pins are kept, and no work is duplicated.
A prompt, a path or a device id never lands in a job receipt (result, note, error).

Test only. No source change. Both workers are `SimWorker` (real wire protocol and device key; not Android, not a Linux
worker, no model, no prompt is sent anywhere). Nothing here was run on paired hardware."""
import json
import unittest

from test_fleet import Base
from victorfleet.victorroute import preview

GIB = 1 << 30
OP = "inference.run"
PROMPT = "ZZ-PRIVATE-PROMPT-7731 /home/owner/secret/notes.txt"


class VictorRouteReplay(Base):
    def setUp(self):
        super().setUp()
        self.phone = self.worker("phone", ops={OP: {"available": True, "granted": True, "model_id": "phone-small"}})
        self.pc = self.worker("pc", ops={OP: {"available": True, "granted": True, "model_id": "pc-big"}})
        self.hello(self.phone)
        self.hello(self.pc)

    def hello(self, w):
        caps = w.caps()
        caps["vos_resources"] = {"schema": 1, "profile": "balanced", "ram_total_bytes": 16 * GIB,
                                 "ram_available_bytes": 8 * GIB, "ai_budget_bytes": 7 * GIB,
                                 "thermal": "none", "inference_ready": True}
        st, body = w.exchange([w.msg("hello", {"capabilities": caps, "app_version": "sim", "running": []})])
        self.assertEqual(st, 200, body)

    def row(self, w, model, passed=97, p95=100, **extra):
        return dict(dict(device=w.device_id, model_id=model, passed=passed, total=100, p95_ms=p95,
                         estimated_bytes=GIB), **extra)

    def spec(self, rows, **extra):
        return dict(dict(app="VictorSMS", task="draft", candidates=rows), **extra)

    def submit(self, w, model, assign=True):
        pid = self.plan([{"key": "run", "op": OP, "device": w.device_id,
                           "args": {"model_id": model, "prompt": PROMPT, "estimated_bytes": GIB}}],
                         auto_approve=True)
        if assign:
            self.tick()  # one scheduler pass; the job is assigned only if its pinned worker is eligible
        return pid

    def jobs(self):
        return self.svc.store.q("SELECT id FROM jobs")

    def attempts(self, pid):
        return [r["device_id"] for r in self.svc.store.q("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.run",))]

    def receipt(self, pid):
        """Everything the job keeps about its outcome."""
        j = self.job(pid, "run")
        return " ".join(str(j[k] or "") for k in ("result_json", "note", "error_json"))

    def assert_clean(self, text):
        for secret in ("ZZ-PRIVATE-PROMPT-7731", "/home/owner", self.phone.device_id, self.pc.device_id):
            self.assertNotIn(secret, text)

    def test_phone_only_request_never_reaches_the_faster_pc(self):
        phone, pc = self.row(self.phone, "phone-small", 95, 400), self.row(self.pc, "pc-big", 99, 50)
        before = len(self.jobs())
        result = preview(self.coord, self.spec([pc, phone], privacy="local-only",
                                               allowed_devices=[self.phone.device_id]))
        self.assertEqual(result["selected"]["device"], self.phone.device_id)
        self.assertEqual([r["device"] for r in result["eligible"]], [self.phone.device_id])
        self.assertEqual(result["rejected"][0]["reason"], "privacy policy disallows this peer")
        self.assertEqual(len(self.jobs()), before)  # a preview starts nothing
        pid = self.submit(self.phone, "phone-small")
        self.phone.exchange()
        self.assertEqual(self.attempts(pid), [self.phone.device_id])
        self.pc.exchange()
        self.assertEqual(self.pc.take("assignment"), [])
        self.assertEqual(self.job(pid, "run")["device_pin"], self.phone.device_id)

    def test_pinned_pc_that_disconnects_blocks_the_job_and_nothing_moves_to_the_phone(self):
        pid = self.submit(self.pc, "pc-big", assign=False)
        self.tick(advance=self.coord.cfg["offline_after_s"] + 30)  # the PC stops polling; the phone also goes quiet
        self.phone.exchange()  # the phone is alive again and idle
        self.tick()
        result = preview(self.coord, self.spec(
            [self.row(self.pc, "pc-big", 99, 10), self.row(self.phone, "phone-small", 95, 400)],
            pin_device=self.pc.device_id))
        self.assertIsNone(result["selected"])
        self.assertFalse(result["pin"]["satisfied"])
        self.assertEqual({r["device"]: r["reason"] for r in result["rejected"]}[self.phone.device_id],
                         "pinned to another worker")
        self.assertFalse(result["cloud_fallback"])
        self.assertFalse(result["dispatch"])
        self.assertEqual(self.job(pid, "run")["state"], "queued")
        self.assertEqual(self.attempts(pid), [])
        self.phone.exchange()
        self.assertEqual(self.phone.take("assignment"), [])  # the pinned job was not moved to the phone

    def test_denied_cloud_route_selects_nothing_and_creates_no_job(self):
        cloud = self.row(self.pc, "pc-big", 99, 10, cloud=True)
        before = len(self.jobs())
        result = preview(self.coord, self.spec([cloud], privacy="local-only",
                                               allowed_devices=[self.pc.device_id]))
        self.assertIsNone(result["selected"])
        self.assertEqual(result["eligible"], [])
        self.assertEqual(result["rejected"][0]["reason"], "cloud fallback is not allowed")
        self.assertFalse(result["cloud_fallback"])
        self.assertEqual(len(self.jobs()), before)
        # A local row for the same device is not affected by the denial of the cloud row.
        local = preview(self.coord, self.spec([dict(cloud, cloud=False)], privacy="local-only",
                                              allowed_devices=[self.pc.device_id]))
        self.assertEqual(local["selected"]["device"], self.pc.device_id)

    def test_duplicate_completion_is_refused_and_the_receipt_stays_clean(self):
        pid = self.submit(self.phone, "phone-small")
        self.phone.exchange()
        asg = self.phone.take("assignment")
        self.assertEqual(len(asg), 1, asg)
        a = asg[0]["payload"]
        complete = lambda output: self.phone.msg("complete", {  # noqa: E731
            "job_id": a["job_id"], "attempt": a["attempt"], "result": {"output": output, "model": "phone-small"}})
        ack = self.phone.msg("ack", {"job_id": a["job_id"], "attempt": a["attempt"]})
        self.assertEqual(self.phone.exchange([ack, complete("first")])[0], 200)
        first = self.job(pid, "run")
        self.assertEqual(first["state"], "succeeded")
        self.assertEqual(json.loads(first["result_json"])["output"], "first")
        self.phone.exchange([complete("second, different answer")])  # the same attempt reports again; it must be refused
        self.assertEqual(json.loads(self.job(pid, "run")["result_json"])["output"], "first")
        self.assertEqual(self.job(pid, "run")["state"], "succeeded")
        self.assertEqual(self.attempts(pid), [self.phone.device_id])  # no second attempt, no duplicate work
        succeeded = self.svc.store.q("SELECT id FROM events WHERE kind='job_succeeded' AND job_id=?", (a["job_id"],))
        self.assertEqual(len(succeeded), 1)
        rejected = self.svc.store.q("SELECT id FROM events WHERE kind='stale_result_rejected' AND job_id=?", (a["job_id"],))
        self.assertEqual(len(rejected), 1)
        self.assert_clean(self.receipt(pid))


if __name__ == "__main__":
    unittest.main()
