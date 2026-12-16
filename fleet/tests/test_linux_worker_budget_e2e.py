"""A real Linux Worker reports its vos_resources budget to a real local coordinator (TLS + SQLite); the scheduler
then places inference.run jobs against that budget. /proc/meminfo is patched and the model object is fake: this checks
the wire and the placement, not real memory or a real llama-server."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_fleet import Base
from victorfleet import linux_resources as lr
from victorfleet import linux_worker as lw

GIB = 1 << 30


class Model:
    model = "victor-local"

    def available(self):
        pass


class WorkerBudgetPlacement(Base):
    def setUp(self):
        super().setUp()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        p = patch.object(lr, "read_meminfo", lambda: {"MemTotal": 16 * GIB, "MemAvailable": 4 * GIB})
        p.start()
        self.addCleanup(p.stop)
        self.j = lw.Journal(Path(self.dir) / "linux-worker")
        self.addCleanup(self.j.close)
        url = f"https://127.0.0.1:{self.svc.port}"
        device = lw.enroll(self.j, url, self.svc.fingerprint, "linux", self.svc.pairing_payload()["pairing_secret"])
        self.device = device
        transport = lw.Transport(url, self.svc.fingerprint, self.j.identity()["credential"])
        self.linux = lw.Worker(self.j, transport, device, model=Model())
        self.linux.exchange()

    def caps(self):
        row = self.svc.store.one("SELECT caps_json FROM devices WHERE id=?", (self.device,))
        return json.loads(row["caps_json"])

    def test_coordinator_stores_the_reported_budget(self):
        block = self.caps()["vos_resources"]
        self.assertTrue(block["inference_ready"])
        self.assertEqual(block["ai_budget_bytes"], 3 * GIB)  # 4 GiB available minus 1 GiB headroom

    def test_job_over_the_budget_stays_queued_and_a_fitting_job_is_assigned(self):
        big = self.plan([{"key": "run", "op": lw.INFERENCE_OP, "args": {"estimated_bytes": 8 * GIB}}])
        self.tick()
        self.assertEqual(self.job(big, "run")["state"], "queued")
        self.assertIsNone(self.svc.store.one("SELECT 1 FROM attempts WHERE job_id=?", (f"{big}.run",)))
        small = self.plan([{"key": "run", "op": lw.INFERENCE_OP, "args": {"estimated_bytes": 1 * GIB}}])
        self.tick()
        row = self.svc.store.one("SELECT device_id FROM attempts WHERE job_id=?", (f"{small}.run",))
        self.assertEqual(row["device_id"], self.device)


if __name__ == "__main__":
    unittest.main()
