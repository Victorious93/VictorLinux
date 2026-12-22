"""One real Linux Worker and one SIMULATED Android phone on one real local coordinator (TLS + SQLite), both offering
`inference.run`. Checks that the single scheduler places inference across platforms by model alias, readiness, AI budget
and capacity, with the same operation name and argument shape on both.

What this is not: the phone is `SimWorker` (real wire protocol and device key, NOT Android, NOT droidcommand-AI); the Linux
worker's model is a fake object and `/proc/meminfo` is patched per exchange, so no real memory, llama-server or phone is
involved. Every device runs one job at a time (max_concurrent 1)."""
import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_resources as lr
from victorfleet import linux_worker as lw

GIB = 1 << 30
PC_MODEL = "victor-local"
PHONE_MODEL = "phone-small"


class Model:
    model = PC_MODEL

    def available(self):
        pass

    def complete(self, prompt, max_tokens, seconds, cancelled):
        return lw.local_inference.InferenceResult("pc-ok", "stop", self.model)


class LinuxAndAndroidInference(Base):
    def setUp(self):
        super().setUp()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        url = f"https://127.0.0.1:{self.svc.port}"
        j = lw.Journal(Path(self.dir) / "pc")
        self.addCleanup(j.close)
        device = lw.enroll(j, url, self.svc.fingerprint, "pc", self.svc.pairing_payload()["pairing_secret"])
        self.pc = lw.Worker(j, lw.Transport(url, self.svc.fingerprint, j.identity()["credential"]), device, model=Model())
        self.cycle_pc()  # 8 GiB available - 1 GiB headroom = 7 GiB AI budget
        self.phone = self.worker("phone", ops={lw.INFERENCE_OP: {"available": True, "granted": True, "model_id": PHONE_MODEL}})
        self.phone_hello(budget_gib=2)

    # ----- helpers
    def cycle_pc(self, avail_gib=8):
        with patch.object(lr, "read_meminfo", lambda: {"MemTotal": 16 * GIB, "MemAvailable": avail_gib * GIB}):
            self.pc.cycle()

    def phone_hello(self, budget_gib, ready=True):
        caps = self.phone.caps()
        caps["platform"] = "android"
        caps["vos_resources"] = {"schema": 1, "profile": "balanced", "ram_total_bytes": 8 * GIB,
                                 "ram_available_bytes": 4 * GIB, "ai_budget_bytes": budget_gib * GIB,
                                 "thermal": "none", "inference_ready": ready}
        st, body = self.phone.exchange([self.phone.msg("hello", {"capabilities": caps, "app_version": "sim-android", "running": []})])
        self.assertEqual(st, 200, body)

    def phone_finish(self, output):
        """The simulated phone takes its assignment, ACKs it and completes it once."""
        self.phone.exchange()
        asg = self.phone.take("assignment")
        self.assertEqual(len(asg), 1, asg)
        a = asg[0]["payload"]
        self.assertEqual(a["op"], lw.INFERENCE_OP)
        self.assertEqual(set(a["args"]), {"model_id", "prompt", "estimated_bytes"})  # same argument shape as the PC job
        self.phone.exchange([self.phone.msg("ack", {"job_id": a["job_id"], "attempt": a["attempt"]}),
                             self.phone.msg("complete", {"job_id": a["job_id"], "attempt": a["attempt"],
                                                         "result": {"output": output, "model": PHONE_MODEL}})])
        return a

    def submit(self, need_gib, model):
        return self.plan([{"key": "run", "op": lw.INFERENCE_OP,
                           "args": {"model_id": model, "prompt": "hi", "estimated_bytes": need_gib * GIB}}],
                         auto_approve=True)

    def device_of(self, pid):
        row = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.run",))
        return row["device_id"] if row else None

    def attempts(self, pid):
        return self.svc.store.q("SELECT device_id FROM attempts WHERE job_id=?", (f"{pid}.run",))

    def reason(self, device_id, pid):
        device = self.svc.store.one("SELECT * FROM devices WHERE id=?", (device_id,))
        return self.coord._eligible(device, self.job(pid, "run"))[1]

    def result(self, pid):
        return json.loads(self.job(pid, "run")["result_json"])

    # ----- tests
    def test_each_job_goes_to_the_platform_that_offers_its_model(self):
        pc_job = self.submit(1, PC_MODEL)
        phone_job = self.submit(1, PHONE_MODEL)
        # Before placement both devices are free, so the model alias is the only thing that separates them.
        self.assertEqual(self.reason(self.phone.device_id, pc_job), "worker offers a different model")
        self.assertEqual(self.reason(self.pc.device, phone_job), "worker offers a different model")
        self.tick()
        self.assertEqual(self.device_of(pc_job), self.pc.device)
        self.assertEqual(self.device_of(phone_job), self.phone.device_id)
        for _ in range(5):
            self.cycle_pc()
        self.phone_finish("phone-ok")
        self.tick()
        self.assertEqual(self.job(pc_job, "run")["state"], "succeeded")
        self.assertEqual(self.job(phone_job, "run")["state"], "succeeded")
        self.assertEqual(self.result(pc_job)["output"], "pc-ok")
        self.assertEqual(self.result(phone_job)["output"], "phone-ok")
        self.assertEqual(len(self.attempts(pc_job)), 1)
        self.assertEqual(len(self.attempts(phone_job)), 1)

    def test_phone_job_over_its_budget_stays_queued_even_with_a_roomy_pc(self):
        big = self.submit(3, PHONE_MODEL)  # the phone's model, but more than its 2 GiB budget; the PC offers another model
        self.tick()
        self.assertEqual(self.job(big, "run")["state"], "queued")
        self.assertEqual(self.attempts(big), [])
        self.assertEqual(self.reason(self.phone.device_id, big), "insufficient AI memory budget")
        self.assertEqual(self.reason(self.pc.device, big), "worker offers a different model")
        self.phone_hello(budget_gib=4)  # a fresh report with more room lets it run, still only on the phone
        self.tick()
        self.assertEqual(self.device_of(big), self.phone.device_id)
        self.phone_finish("phone-ok")
        self.tick()
        self.assertEqual(self.job(big, "run")["state"], "succeeded")
        self.assertEqual([r["device_id"] for r in self.attempts(big)], [self.phone.device_id])

    def test_phone_that_is_not_ready_gets_nothing_until_it_reports_ready(self):
        self.phone_hello(budget_gib=2, ready=False)
        job = self.submit(1, PHONE_MODEL)
        self.tick()
        self.assertEqual(self.job(job, "run")["state"], "queued")
        self.assertEqual(self.reason(self.phone.device_id, job), "inference not ready")
        self.phone.exchange()
        self.assertEqual(self.phone.take("assignment"), [])
        self.phone_hello(budget_gib=2, ready=True)
        self.tick()
        self.assertEqual(self.device_of(job), self.phone.device_id)

    def test_a_busy_pc_does_not_spill_its_model_onto_the_phone(self):
        first = self.submit(1, PC_MODEL)
        second = self.submit(1, PC_MODEL)
        self.tick()
        self.assertEqual(self.device_of(first), self.pc.device)
        self.assertEqual(self.job(second, "run")["state"], "queued")  # the PC is at capacity and the phone has another model
        self.assertEqual(self.reason(self.pc.device, second), "device at capacity")
        self.assertEqual(self.reason(self.phone.device_id, second), "worker offers a different model")
        for _ in range(5):
            self.cycle_pc()
            if self.job(first, "run")["state"] == "succeeded":
                break
        self.assertEqual(self.job(first, "run")["state"], "succeeded")
        self.tick()
        self.assertEqual(self.device_of(second), self.pc.device)
        for _ in range(5):
            self.cycle_pc()
        self.assertEqual(self.job(second, "run")["state"], "succeeded")
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE device_id=?", (self.phone.device_id,)))

    def test_revoked_phone_gets_nothing_and_its_model_waits(self):
        self.coord.revoke_device(self.phone.device_id)
        job = self.submit(1, PHONE_MODEL)
        self.tick()
        self.assertEqual(self.job(job, "run")["state"], "queued")
        self.assertEqual(self.attempts(job), [])
        st, _ = self.phone.exchange()
        self.assertNotEqual(st, 200)  # a revoked credential is refused

    def test_full_fleet_refuses_a_second_linux_worker_plainly_and_the_secret_works_after_a_revoke(self):
        extras = [self.worker(f"phone{i}") for i in (2, 3)]  # PC + 3 phones = the default limit of 4 devices
        secret = self.svc.pairing_payload()["pairing_secret"]
        url = f"https://127.0.0.1:{self.svc.port}"
        j = lw.Journal(Path(self.dir) / "pc2")
        self.addCleanup(j.close)
        with self.assertRaises(lw.WorkerError) as refused:
            lw.enroll(j, url, self.svc.fingerprint, "pc2", secret)
        self.assertIn("The fleet is full", str(refused.exception))
        self.assertIsInstance(refused.exception.__cause__, lw.CoordinatorRefused)
        self.assertEqual(refused.exception.__cause__.code, "quota_exceeded")
        self.assertFalse(j.identity())  # nothing half-enrolled is kept
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) c FROM devices WHERE state='paired'")["c"], 4)
        self.cycle_pc()  # the devices already paired keep working
        self.coord.revoke_device(extras[0].device_id)
        device = lw.enroll(j, url, self.svc.fingerprint, "pc2", secret)  # same secret, now there is room
        pc2 = lw.Worker(j, lw.Transport(url, self.svc.fingerprint, j.identity()["credential"]), device, model=Model())
        with patch.object(lr, "read_meminfo", lambda: {"MemTotal": 16 * GIB, "MemAvailable": 8 * GIB}):
            pc2.cycle()
        busy = self.submit(1, PC_MODEL)
        self.tick()
        second = self.submit(1, PC_MODEL)
        self.tick()
        self.assertEqual({self.device_of(busy), self.device_of(second)}, {self.pc.device, device})

    def test_refusal_codes_are_read_only_from_the_protocol_list(self):
        self.assertEqual(lw.refusal_code(b'{"error":{"code":"quota_exceeded","message":"x"}}'), "quota_exceeded")
        self.assertIsNone(lw.refusal_code(b'{"error":{"code":"please run rm -rf"}}'))
        self.assertIsNone(lw.refusal_code(b"not json"))
        self.assertIsNone(lw.refusal_code(b'["error"]'))
        self.assertIsNone(lw.refusal_code(b'{"error":"quota_exceeded"}'))
        self.assertEqual(str(lw.CoordinatorRefused(404)), "Coordinator rejected request: HTTP 404")
        self.assertEqual(str(lw.CoordinatorRefused(413, "too_large")), "Coordinator rejected request: HTTP 413 (too_large)")


if __name__ == "__main__":
    unittest.main()
