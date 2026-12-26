"""Scoped VictorBots / DroidCommand-AI proposal lifecycle on one real local coordinator.

Real in this file:
- FleetService: pinned HTTPS/TLS listener, Unix-socket owner admin API, persistent SQLite
- Linux `Worker`: real enrollment, journal, pinned Transport, and `cycle()` execution
- Owner approve / decline through the coordinator (`approve_plan` / `cancel_plan`)
- Scoped proposal credential over the same pinned TLS port as workers

Synthetic / not claimed:
- Temporary directories for coordinator state and the worker journal
- In-memory `linux.hash_text` of a fixture string (no physical files, phones, or apps)
- HTTPS client helper is `SimWorker.req` used only as a pinned TLS caller, not as a phone
- Not VictorBots, not DroidCommand-AI, not a physical PC

Existing coverage this file does not repeat:
- `test_client_api.py`: TLS/SQLite proposal auth, isolation, replay, restart, quotas,
  withdraw, and client-vs-worker credentials, using SimWorker and `hash_files` only
- Agent-gateway tests: proposal tools only, no Linux worker execution after approval
"""
import hashlib
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet import Base
from victorfleet import linux_worker as lw
from victorfleet.cli import UnixConn
from simworker import SimWorker

TEXT = "scoped-proposal-e2e-fixture"
DIGEST = hashlib.sha256(TEXT.encode()).hexdigest()
HASH_RESULT = {"sha256": DIGEST, "bytes": len(TEXT.encode())}


class ScopedProposalE2E(Base):
    def setUp(self):
        super().setUp()
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        journal = lw.Journal(Path(self.dir) / "linux-worker")
        self.addCleanup(journal.close)
        device = lw.enroll(journal, self.url, self.svc.fingerprint, "linux-e2e",
                           self.svc.pairing_payload()["pairing_secret"])
        self.worker = lw.Worker(journal, lw.Transport(self.url, self.svc.fingerprint,
                                                      journal.identity()["credential"]), device)
        self.worker.cycle()  # real hello so the scheduler sees linux.hash_text

    def admin(self, method, path, body=None):
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json"})
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def issue(self, name="victorbots", project="project-a"):
        status, info = self.admin("POST", "/clients",
                                  {"name": name, "project": project, "operations": ["linux.hash_text"]})
        self.assertEqual(status, 200, info)
        return info

    def client(self, token):
        peer = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint)
        peer.token = token
        return peer

    def proposal(self, request_id="req-e2e"):
        return {"project": "project-a", "request_id": request_id,
                "spec": {"title": "Scoped hash proposal",
                         "jobs": [{"key": "hash", "op": "linux.hash_text", "args": {"text": TEXT}}]}}

    def submit(self, peer, request_id="req-e2e"):
        status, body, _ = peer.req("POST", "/v1/client/plans", self.proposal(request_id))
        return status, body

    def attempts(self, pid):
        return self.svc.store.q("SELECT * FROM attempts WHERE job_id=?", (f"{pid}.hash",))

    def worker_attempts(self):
        return self.worker.j.db.execute("SELECT job, status FROM attempts").fetchall()

    def run_worker(self, rounds=6):
        for _ in range(rounds):
            self.worker.cycle()
            self.svc.coord.tick()

    def assert_unexecuted(self, pid):
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "queued")
        self.assertIsNone(job["result_json"])
        self.assertEqual(self.attempts(pid), [])
        self.assertEqual(self.worker_attempts(), [])

    def test_proposal_does_not_run_until_owner_approves_then_linux_worker_returns_verified_hash(self):
        info = self.issue()
        peer = self.client(info["credential"])
        status, body = self.submit(peer)
        self.assertEqual(status, 200, body)
        pid = body["plan"]
        self.assertEqual(body["state"], "proposed")
        self.svc.coord.tick()
        self.run_worker()
        self.assert_unexecuted(pid)
        self.assertEqual(self.admin("GET", "/plans/" + pid + "/review")[1]["state"], "proposed")

        self.assertEqual(self.admin("POST", "/plans/" + pid + "/approve")[0], 200)
        self.svc.coord.tick()
        self.run_worker()
        job = self.job(pid, "hash")
        self.assertEqual(job["state"], "succeeded")
        self.assertEqual(json.loads(job["result_json"]), HASH_RESULT)
        rows = self.attempts(pid)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["device_id"], self.worker.device)
        status, plan = peer.req("GET", "/v1/client/plans/" + pid)[:2]
        self.assertEqual(status, 200, plan)
        self.assertEqual(plan["jobs"][0]["state"], "succeeded")
        self.assertNotIn("result", json.dumps(plan))

    def test_scoped_token_is_rejected_on_admin_and_worker_https_endpoints(self):
        info = self.issue()
        peer = self.client(info["credential"])
        status, body = self.submit(peer)
        self.assertEqual(status, 200, body)
        pid = body["plan"]
        device = self.worker.device

        # Worker HTTPS routes authenticate a device credential; a proposal token is 401.
        for method, path, payload in (
            ("POST", "/v1/exchange", {"messages": [], "acks": []}),
            ("POST", "/v1/rotate", {}),
            ("GET", "/v1/artifacts/anything", None),
            ("GET", "/plans", None),
            ("GET", "/status", None),
        ):
            got, _, _ = peer.req(method, path, payload)
            self.assertEqual(got, 401, (method, path, got))

        # Client routes do not proxy owner actions: unknown client path is 404.
        self.assertEqual(peer.req("POST", "/v1/client/plans/" + pid + "/approve", {})[0], 404)
        self.assertEqual(peer.req("POST", "/v1/client/plans/" + pid + "/cancel", {})[0], 404)

        # Owner admin lives on the Unix socket, not the TLS listener. HTTPS POSTs of
        # those paths are not admin routes; they return 404 and change nothing.
        for path, payload in (
            ("/plans/" + pid + "/approve", {}),
            ("/plans/" + pid + "/cancel", {}),
            ("/plans", {"spec": {"jobs": [{"key": "hash", "op": "linux.hash_text",
                                           "args": {"text": TEXT}}]}, "auto_approve": True}),
            ("/pair", {}),
            ("/clients", {"name": "other", "project": "project-a", "operations": ["linux.hash_text"]}),
            ("/devices/" + device + "/revoke", {"reason": "client must not revoke"}),
            ("/jobs/" + pid + ".hash/cancel", {}),
        ):
            got, _, _ = peer.req("POST", path, payload)
            self.assertIn(got, (401, 403, 404), (path, got))

        self.svc.coord.tick()
        self.run_worker()
        self.assert_unexecuted(pid)
        self.assertEqual(self.svc.store.one("SELECT state FROM devices WHERE id=?", (device,))["state"], "paired")
        self.assertEqual(self.admin("GET", "/plans/" + pid + "/review")[1]["state"], "proposed")

        # Direct owner submission stays on the Unix admin socket.
        self.assertEqual(self.admin("POST", "/plans/" + pid + "/approve")[0], 200)
        self.svc.coord.tick()
        self.run_worker()
        self.assertEqual(self.job(pid, "hash")["state"], "succeeded")
        self.assertEqual(json.loads(self.job(pid, "hash")["result_json"]), HASH_RESULT)

    def test_owner_decline_creates_no_executed_job_on_the_linux_worker(self):
        info = self.issue()
        peer = self.client(info["credential"])
        status, body = self.submit(peer, "req-decline")
        self.assertEqual(status, 200, body)
        pid = body["plan"]
        self.svc.coord.tick()
        self.run_worker()
        self.assert_unexecuted(pid)

        # Coordinator records queued job rows at proposal time; decline cancels them
        # before dispatch. The Linux worker must never receive or run the job.
        self.assertEqual(self.admin("POST", "/plans/" + pid + "/cancel")[0], 200)
        self.svc.coord.tick()
        self.run_worker()
        job = self.job(pid, "hash")
        self.assertEqual(self.svc.store.one("SELECT state FROM plans WHERE id=?", (pid,))["state"], "cancelled")
        self.assertEqual(job["state"], "cancelled")
        self.assertIsNone(job["result_json"])
        self.assertEqual(self.attempts(pid), [])
        self.assertEqual(self.worker_attempts(), [])
        status, plan = peer.req("GET", "/v1/client/plans/" + pid)[:2]
        self.assertEqual(status, 200, plan)
        self.assertEqual(plan["state"], "cancelled")
        self.assertEqual(plan["jobs"][0]["state"], "cancelled")


if __name__ == "__main__":
    unittest.main()
