"""Real TLS and persistent SQLite coverage for the restricted proposal interface."""
import concurrent.futures
import json
import tempfile
import unittest
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from victorfleet.server import FleetService
from victorfleet.cli import UnixConn
from simworker import SimWorker

class ClientAPIIntegration(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.start()

    def start(self):
        self.svc = FleetService(self.tmp.name, {"port": 0, "plan_approval": False}).start()
        self.addCleanup(self.stop)

    def stop(self):
        if self.svc:
            service, self.svc = self.svc, None
            service.stop()

    def admin(self, method, path, body=None):
        c = UnixConn(self.svc.sock_path)
        try:
            c.request(method, path, json.dumps(body) if body is not None else None,
                      {"Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.loads(r.read())
        finally:
            c.close()

    def issue(self, name="bots", project="p1"):
        status, info = self.admin("POST", "/clients", {"name": name, "project": project, "operations": ["hash_files"]})
        self.assertEqual(status, 200, info)
        return info

    def peer(self, token):
        peer = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint)
        peer.token = token
        return peer

    def request(self, rid="req1", project="p1", **job):
        return {"project": project, "request_id": rid, "spec": {"title": "Test proposal",
                "jobs": [dict({"key": "a", "op": "hash_files"}, **job)]}}

    def submit(self, peer, request=None):
        return peer.req("POST", "/v1/client/plans", self.request() if request is None else request)[:2]

    def test_auth_review_and_scope(self):
        info = self.issue()
        peer = self.peer(info["credential"])
        other = self.peer(self.issue("other", "p2")["credential"])
        same = self.peer(self.issue("sameproject")["credential"])
        self.assertEqual(self.submit(self.peer(None))[0], 401)
        self.assertEqual(self.submit(other)[0], 401)
        status, p = self.submit(peer)
        self.assertEqual(status, 200, p)
        pid = p["plan"]
        self.assertEqual(p["state"], "proposed")
        self.svc.coord.tick()
        self.assertEqual(self.svc.store.one("SELECT state FROM jobs WHERE plan_id=?", (pid,))["state"], "queued")
        self.assertEqual(other.req("GET", "/v1/client/plans/" + pid)[0], 404)
        self.assertEqual(same.req("GET", "/v1/client/plans/" + pid)[0], 404)
        self.assertEqual(peer.req("POST", "/v1/client/plans/" + pid + "/approve", {})[0], 404)
        self.assertEqual(peer.req("GET", "/v1/artifacts/anything")[0], 401)
        status, review = self.admin("GET", "/plans/" + pid + "/review")
        self.assertEqual(status, 200)
        self.assertEqual(review["client_submission"]["project"], "p1")
        self.assertEqual(review["spec"]["jobs"][0]["op"], "hash_files")
        self.assertEqual(self.admin("POST", "/plans/" + pid + "/approve")[0], 200)
        self.assertEqual(peer.req("POST", "/v1/client/plans/" + pid + "/withdraw", {})[0], 400)
        self.assertNotIn(info["credential"], json.dumps(self.admin("GET", "/clients")[1]))

    def test_replay_concurrency_restart_and_conflict(self):
        info = self.issue()
        peer = self.peer(info["credential"])
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            responses = list(pool.map(lambda _: self.submit(peer), range(4)))
        self.assertTrue(all(s == 200 for s, _ in responses), responses)
        pid = responses[0][1]["plan"]
        self.assertEqual({p["plan"] for _, p in responses}, {pid})
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) n FROM plans")["n"], 1)
        self.assertEqual(self.submit(peer, self.request(args={"different": True}))[0], 409)
        self.stop()
        self.start()
        peer = self.peer(info["credential"])
        self.assertEqual(self.submit(peer)[1]["plan"], pid)
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) n FROM plans")["n"], 1)

    def test_validation_revoke_and_withdraw(self):
        info = self.issue()
        peer = self.peer(info["credential"])
        for spec in (self.request(op="coordinator.stage_files"), self.request(requires_root=True),
                     self.request(op="not_allowed"), self.request(idempotent=True), self.request(inputs=None)):
            self.assertEqual(self.submit(peer, spec)[0], 400, spec)
        invalid = self.request()
        invalid["auto_approve"] = True
        self.assertEqual(self.submit(peer, invalid)[0], 400)
        self.assertEqual(peer.req("POST", "/v1/client/plans", raw=b'{"project":"p1","project":"p2"}')[0], 400)
        self.assertEqual(peer.req("POST", "/v1/client/plans", raw=b" " * (129 << 10))[0], 413)
        _, p = self.submit(peer)
        pid = p["plan"]
        self.assertEqual(peer.req("POST", "/v1/client/plans/" + pid + "/withdraw", {})[0], 200)
        self.assertEqual(self.submit(peer)[1]["state"], "cancelled")
        _, p2 = self.submit(peer, self.request("req2"))
        self.assertEqual(self.admin("POST", "/clients/" + info["client_id"] + "/revoke")[0], 200)
        self.assertEqual(self.submit(peer)[0], 401)
        self.assertEqual(self.svc.store.one("SELECT state FROM plans WHERE id=?", (p2["plan"],))["state"], "cancelled")
        self.assertEqual(self.admin("POST", "/plans/" + p2["plan"] + "/approve")[0], 404)

    def test_worker_and_client_credentials_not_interchangeable(self):
        worker = self.peer(None)
        status, _ = worker.enroll(self.svc.pairing_payload()["pairing_secret"])
        self.assertEqual(status, 200)
        self.assertEqual(self.submit(worker)[0], 401)
        peer = self.peer(self.issue()["credential"])
        self.assertEqual(peer.req("POST", "/v1/exchange", {})[0], 401)

if __name__ == "__main__":
    unittest.main()
