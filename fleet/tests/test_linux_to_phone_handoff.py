"""A result file made by the real Linux worker is handed to a simulated Android phone as that phone's job input.

Chain on one real local coordinator (TLS + SQLite): simulated phone A produces `output`, the real Linux `Worker`
(`linux.copy_input`, opt-ins on) uploads it back as its own `copy` file, and simulated phone B is assigned a job that
depends on `copy`. B downloads the artifact through the coordinator's attempt-scoped grant, and a third simulated phone
that holds no grant is refused.

What this is not: the phones are `SimWorker` (real wire protocol and device key, NOT Android, NOT droidcommand-AI), no
real network fault is involved, and nothing ran on a physical device."""
import hashlib
import os
import unittest
from pathlib import Path

from test_fleet import Base
from victorfleet import linux_worker as lw

DATA = b"PHONE-A-RESULT" * 20000  # several read chunks
SHA = hashlib.sha256(DATA).hexdigest()


class LinuxResultToPhoneTests(Base):
    def setUp(self):
        super().setUp()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.a = self.worker("a", ops={"produce": {"available": True}})
        self.b = self.worker("b", ops={"consume": {"available": True}})
        self.stranger = self.worker("stranger", ops={"other": {"available": True}})
        self.j = lw.Journal(Path(self.dir) / "linux-worker")
        self.addCleanup(self.j.close)
        url = f"https://127.0.0.1:{self.svc.port}"
        device = lw.enroll(self.j, url, self.svc.fingerprint, "linux", self.svc.pairing_payload()["pairing_secret"])
        transport = lw.Transport(url, self.svc.fingerprint, self.j.identity()["credential"])
        self.linux = lw.Worker(self.j, transport, device, inputs=True, outputs=True)
        self.linux.exchange()

    def run_chain(self):
        """Phone A -> Linux copy -> phone B. Returns the plan id once B has its assignment."""
        jobs = [
            {"key": "produce", "op": "produce", "args": {}, "idempotent": False},
            {"key": "copy", "op": lw.COPY_OP, "args": {}, "deps": ["produce"],
             "inputs": [{"job": "produce", "name": "output"}]},
            {"key": "consume", "op": "consume", "args": {}, "deps": ["copy"],
             "inputs": [{"job": "copy", "name": lw.COPY_NAME}]},
        ]
        pid = self.plan(jobs, auto_approve=True)
        pid = pid["plan_id"] if isinstance(pid, dict) else pid
        self.tick()
        self.a.exchange()
        asg = self.a.take("assignment")[0]["payload"]
        ids = {"job_id": asg["job_id"], "attempt": asg["attempt"]}
        self.a.exchange([self.a.msg("ack", ids)])
        st, body, sha = self.a.upload(asg["job_id"], asg["attempt"], "output", DATA)
        self.assertEqual(st, 200, body)
        self.a.exchange([self.a.msg("complete", dict(ids, result={}, artifacts=[
            {"name": "output", "size": len(DATA), "sha256": sha}]))])
        self.tick()
        self.linux.exchange()
        self.linux.cycle()
        self.linux.exchange()
        self.tick()
        self.b.exchange()
        return pid

    def test_phone_downloads_the_exact_bytes_the_linux_worker_produced(self):
        pid = self.run_chain()
        self.assertEqual(self.job(pid, "copy")["state"], "succeeded")
        asg = self.b.take("assignment")
        self.assertEqual(len(asg), 1)
        ref = asg[0]["payload"]["inputs"][0]
        self.assertEqual((ref["name"], ref["size"], ref["sha256"]), (lw.COPY_NAME, len(DATA), SHA))
        st, body = self.b.download(ref["artifact_id"])
        self.assertEqual(st, 200)
        self.assertEqual(hashlib.sha256(body).hexdigest(), SHA)
        self.assertEqual(body, DATA)

    def test_a_phone_without_a_grant_cannot_download_the_linux_result(self):
        pid = self.run_chain()
        ref = self.b.take("assignment")[0]["payload"]["inputs"][0]
        self.assertEqual(self.job(pid, "copy")["state"], "succeeded")
        st, body = self.stranger.download(ref["artifact_id"])
        self.assertNotEqual(st, 200)
        self.assertNotIn(DATA[:32], body if isinstance(body, bytes) else str(body).encode())


if __name__ == "__main__":
    unittest.main()
