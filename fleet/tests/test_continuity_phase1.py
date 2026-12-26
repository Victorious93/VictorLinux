"""Victorious Continuity Phase 1 (trust and pairing, Linux side).

Simulated phones enroll through the real pairing secret and call the real HTTPS worker API
over a pinned certificate. The owner manages grants through the private admin socket.
This is not Android, and no phone, PC boot or Victorious Mesh link was used.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from simworker import SimWorker  # noqa: E402
from victorfleet.cli import UnixConn  # noqa: E402
from victorfleet.server import FleetService  # noqa: E402

SECRET_SMS = "SMS-BODY-one-time-code-448812"
SECRET_FILE = "FILE-CONTENT-private-notes"
SECRET_TOKEN = "tok_should_never_be_logged"


class Clock:
    def __init__(self):
        import time
        self.t = time.time()

    def __call__(self):
        return self.t


class ContinuityPhase1Test(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fleet-continuity-")
        self.clock = Clock()
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False, "max_devices": 8},
                                clock=self.clock).start()
        self.hub = self.svc.coord.continuity

    def tearDown(self):
        self.svc.stop()

    # ------------------------------------------------------------- helpers
    def phone(self, name):
        w = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, name)
        status, body = w.enroll(self.svc.pairing_payload()["pairing_secret"])
        self.assertEqual(status, 200, body)
        return w

    def admin(self, method, path, body=None):
        conn = UnixConn(self.svc.sock_path)
        try:
            conn.request(method, path, json.dumps(body) if body is not None else None,
                         {"Content-Type": "application/json"})
            r = conn.getresponse()
            return r.status, json.loads(r.read() or b"{}")
        finally:
            conn.close()

    def ask(self, phone, direction, capability, **extra):
        body = {"direction": direction, "capability": capability, **extra}
        status, out, _ = phone.req("POST", "/v1/continuity/request", body)
        self.assertEqual(status, 200, out)
        return out

    def state(self, phone, rid):
        status, out, _ = phone.req("GET", "/v1/continuity/requests/" + rid)
        return status, out

    def grant(self, peer, direction, capability, ttl_s=3600):
        status, out = self.admin("POST", "/continuity/grants",
                                 {"peer_id": peer, "direction": direction, "capability": capability, "ttl_s": ttl_s})
        self.assertEqual(status, 200, out)
        return out

    def sharing(self, on):
        status, out = self.admin("POST", "/continuity/sharing", {"enabled": on})
        self.assertEqual(status, 200, out)
        return out

    def grants_of(self, peer):
        status, out = self.admin("GET", "/continuity?peer=" + peer)
        self.assertEqual(status, 200, out)
        return [g for g in out["grants"] if not g["expired"]]

    def decisions_text(self):
        status, out = self.admin("GET", "/continuity/decisions?n=2000")
        self.assertEqual(status, 200, out)
        return out, json.dumps(out)

    # --------------------------------------------------------------- tests
    def test_sharing_is_off_by_default_and_standalone_works(self):
        a = self.phone("Phone A")
        status, listing = self.admin("GET", "/continuity")
        self.assertEqual(status, 200)
        self.assertFalse(listing["continuity_sharing"])
        self.grant(a.device_id, "phone_to_pc", "files")
        out = self.ask(a, "phone_to_pc", "files")
        self.assertFalse(out["allowed"])
        self.assertEqual(out["reason"], "continuity sharing is off")
        # Standalone: the coordinator still answers status and accepts a local plan with sharing off.
        status, st = self.admin("GET", "/status")
        self.assertEqual(status, 200, st)
        status, plan = self.admin("POST", "/plans", {"spec": {"jobs": [{"id": "j1", "op": "hash_files", "args": {}}]}})
        self.assertIn(status, (200, 400), plan)   # plan validation is unchanged by Continuity
        self.assertEqual(self.svc.bind, "127.0.0.1")

    def test_pairing_alone_grants_no_data_access(self):
        a = self.phone("Phone A")
        b = self.phone("Phone B")
        self.sharing(True)
        self.assertEqual(self.grants_of(a.device_id), [])
        for phone in (a, b):
            for direction in ("phone_to_pc", "pc_to_phone"):
                for cap in ("files", "sms", "clipboard", "notifications", "tabs", "documents", "workspace"):
                    out = self.ask(phone, direction, cap)
                    self.assertFalse(out["allowed"], (direction, cap, out))
                    self.assertEqual(out["decision"], "deny")

    def test_two_phones_and_pc_directional_grants_are_independent(self):
        a = self.phone("Phone A")
        b = self.phone("Phone B")
        self.sharing(True)
        self.grant(a.device_id, "phone_to_pc", "files")

        ok = self.ask(a, "phone_to_pc", "files", payload=SECRET_FILE)
        self.assertTrue(ok["allowed"], ok)
        self.assertEqual(ok["state"], "pending")

        reverse = self.ask(a, "pc_to_phone", "files")
        self.assertFalse(reverse["allowed"])
        sms = self.ask(a, "phone_to_pc", "sms", payload=SECRET_SMS)
        self.assertFalse(sms["allowed"])
        self.assertEqual(sms["reason"], "no grant for this peer, direction and capability")

        # Phone B has no grant from Phone A's grant, in any direction.
        self.assertFalse(self.ask(b, "phone_to_pc", "files")["allowed"])
        # Phone B gets its own independent grant.
        self.grant(b.device_id, "pc_to_phone", "clipboard")
        self.assertTrue(self.ask(b, "pc_to_phone", "clipboard")["allowed"])
        self.assertFalse(self.ask(b, "phone_to_pc", "clipboard")["allowed"])
        self.assertFalse(self.ask(a, "pc_to_phone", "clipboard")["allowed"])
        # Phone A's own grant still works while B is active (concurrent sessions).
        self.assertTrue(self.ask(a, "phone_to_pc", "files")["allowed"])

        # phone_to_phone needs a paired target and the sender's own grant.
        self.assertFalse(self.ask(a, "phone_to_phone", "files", target_peer=b.device_id)["allowed"])
        self.grant(a.device_id, "phone_to_phone", "files")
        self.assertTrue(self.ask(a, "phone_to_phone", "files", target_peer=b.device_id)["allowed"])
        self.assertFalse(self.ask(a, "phone_to_phone", "files")["allowed"])
        self.assertFalse(self.ask(b, "phone_to_phone", "files", target_peer=a.device_id)["allowed"])

    def test_grant_requires_expiry_and_expired_grant_is_denied(self):
        a = self.phone("Phone A")
        self.sharing(True)
        status, out = self.admin("POST", "/continuity/grants",
                                 {"peer_id": a.device_id, "direction": "phone_to_pc", "capability": "files"})
        self.assertEqual(status, 400, out)
        status, out = self.admin("POST", "/continuity/grants",
                                 {"peer_id": a.device_id, "direction": "phone_to_pc", "capability": "files",
                                  "expires_at_ms": int(self.clock() * 1000) - 1})
        self.assertEqual(status, 400, out)
        self.grant(a.device_id, "phone_to_pc", "files", ttl_s=60)
        pending = self.ask(a, "phone_to_pc", "files")
        self.assertTrue(pending["allowed"])
        self.clock.t += 61
        late = self.ask(a, "phone_to_pc", "files")
        self.assertFalse(late["allowed"])
        self.assertEqual(late["decision"], "expire")
        status, view = self.state(a, pending["request_id"])
        self.assertEqual(status, 200, view)
        self.assertEqual(view["state"], "expired")
        decisions, _ = self.decisions_text()
        self.assertTrue(any(d["decision"] == "expire" for d in decisions))

    def test_privileges_are_never_inherited(self):
        a = self.phone("Phone A")
        self.sharing(True)
        for cap in ("files", "sms", "clipboard", "notifications", "tabs", "documents", "workspace"):
            for direction in ("phone_to_pc", "pc_to_phone", "phone_to_phone"):
                self.grant(a.device_id, direction, cap)
        b = self.phone("Phone B")
        for priv in ("root", "shell", "sending", "capture"):
            status, out = self.admin("POST", "/continuity/grants",
                                     {"peer_id": a.device_id, "direction": "phone_to_pc", "capability": priv, "ttl_s": 60})
            self.assertEqual(status, 400, out)
            asked = self.ask(a, "phone_to_pc", priv)
            self.assertFalse(asked["allowed"], asked)
            self.assertIn("never inherited", asked["reason"])
            for extra in ({"privilege": priv}, {"requires_root": True} if priv == "root" else {"privileges": [priv]}):
                out = self.ask(a, "phone_to_pc", "files", **extra)
                self.assertFalse(out["allowed"], (priv, extra, out))
        # Even with every capability granted, a plain request still works and carries no privilege.
        self.assertTrue(self.ask(a, "phone_to_pc", "files")["allowed"])
        self.assertFalse(self.ask(b, "phone_to_pc", "files")["allowed"])

    def test_revoke_one_peer_cancels_its_requests_and_keeps_the_other(self):
        a = self.phone("Phone A")
        b = self.phone("Phone B")
        self.sharing(True)
        self.grant(a.device_id, "phone_to_pc", "files")
        self.grant(b.device_id, "phone_to_pc", "files")
        ra = self.ask(a, "phone_to_pc", "files")
        rb = self.ask(b, "phone_to_pc", "files")
        self.assertTrue(ra["allowed"] and rb["allowed"])

        status, out = self.admin("POST", "/devices/%s/revoke" % a.device_id, {})
        self.assertEqual(status, 200, out)

        status, view = self.admin("GET", "/continuity/requests/" + ra["request_id"])
        self.assertEqual(status, 200, view)
        self.assertEqual(view["state"], "cancelled")
        self.assertEqual(self.grants_of(a.device_id), [])
        # The revoked phone can no longer reach the coordinator at all.
        status, _, _ = a.req("POST", "/v1/continuity/request", {"direction": "phone_to_pc", "capability": "files"})
        self.assertEqual(status, 401)

        self.assertEqual(len(self.grants_of(b.device_id)), 1)
        status, vb = self.state(b, rb["request_id"])
        self.assertEqual(status, 200, vb)
        self.assertEqual(vb["state"], "pending")
        self.assertTrue(self.ask(b, "phone_to_pc", "files")["allowed"])

        # Phone A pairs again: new identity, zero grants. Phone B keeps its grant.
        a2 = self.phone("Phone A")
        self.assertNotEqual(a2.device_id, a.device_id)
        self.assertEqual(self.grants_of(a2.device_id), [])
        again = self.ask(a2, "phone_to_pc", "files")
        self.assertFalse(again["allowed"])
        self.assertEqual(len(self.grants_of(b.device_id)), 1)
        self.assertTrue(self.ask(b, "phone_to_pc", "files")["allowed"])

    def test_continuity_peer_revoke_without_unpairing_and_reconnect(self):
        a = self.phone("Phone A")
        b = self.phone("Phone B")
        self.sharing(True)
        self.grant(a.device_id, "phone_to_pc", "documents")
        self.grant(b.device_id, "pc_to_phone", "tabs")
        ra = self.ask(a, "phone_to_pc", "documents")
        self.assertTrue(ra["allowed"])
        status, out = self.admin("POST", "/continuity/peers/%s/revoke" % a.device_id, {})
        self.assertEqual(status, 200, out)
        self.assertEqual(out["cancelled_requests"], 1)
        _, view = self.state(a, ra["request_id"])
        self.assertEqual(view["state"], "cancelled")
        # Still paired, reconnects (hello/exchange), and still has no grants.
        self.assertEqual(a.hello()[0], 200)
        self.assertEqual(self.hub.peer_connected(a.device_id)["active_grants"], 0)
        self.assertFalse(self.ask(a, "phone_to_pc", "documents")["allowed"])
        self.assertTrue(self.ask(b, "pc_to_phone", "tabs")["allowed"])

    def test_single_grant_revoke_and_sharing_off_cancel_outstanding(self):
        a = self.phone("Phone A")
        self.sharing(True)
        g = self.grant(a.device_id, "phone_to_pc", "files")
        r = self.ask(a, "phone_to_pc", "files")
        status, out = self.admin("POST", "/continuity/grants/%s/revoke" % g["grant_id"], {})
        self.assertEqual(status, 200, out)
        self.assertEqual(self.state(a, r["request_id"])[1]["state"], "cancelled")
        self.grant(a.device_id, "phone_to_pc", "files")
        r2 = self.ask(a, "phone_to_pc", "files")
        self.assertTrue(r2["allowed"])
        self.sharing(False)
        self.assertEqual(self.state(a, r2["request_id"])[1]["state"], "cancelled")

    def test_peer_cannot_read_another_peers_request(self):
        a = self.phone("Phone A")
        b = self.phone("Phone B")
        self.sharing(True)
        self.grant(a.device_id, "phone_to_pc", "files")
        r = self.ask(a, "phone_to_pc", "files")
        status, _ = self.state(b, r["request_id"])
        self.assertEqual(status, 404)
        status, _, _ = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, "nobody").req(
            "POST", "/v1/continuity/request", {"direction": "phone_to_pc", "capability": "files"})
        self.assertEqual(status, 401)

    def test_decision_log_is_redacted(self):
        a = self.phone("Phone A")
        secret = self.svc.pairing_payload()["pairing_secret"]
        self.sharing(True)
        self.grant(a.device_id, "phone_to_pc", "files", ttl_s=30)
        self.ask(a, "phone_to_pc", "files", payload=SECRET_FILE, token=SECRET_TOKEN)
        self.ask(a, "phone_to_pc", "sms", payload=SECRET_SMS)
        self.ask(a, "phone_to_pc", SECRET_SMS, direction_note=SECRET_FILE)
        self.ask(a, SECRET_FILE, "files")
        self.clock.t += 31
        self.ask(a, "phone_to_pc", "files")
        self.admin("POST", "/continuity/peers/%s/revoke" % a.device_id, {})
        decisions, text = self.decisions_text()
        kinds = {d["decision"] for d in decisions}
        self.assertTrue({"allow", "deny", "expire", "revoke"} <= kinds, kinds)
        for leak in (SECRET_SMS, SECRET_FILE, SECRET_TOKEN, secret, a.token):
            self.assertNotIn(leak, text)
        self.assertTrue(any(d["capability"] == "unrecognized" for d in decisions))
        self.assertTrue(any(d["direction"] == "unrecognized" for d in decisions))
        # Nothing from the payloads is stored in the request table either.
        rows = self.svc.store.q("SELECT * FROM continuity_requests")
        dump = json.dumps([dict(r) for r in rows])
        for leak in (SECRET_SMS, SECRET_FILE, SECRET_TOKEN):
            self.assertNotIn(leak, dump)
        events = json.dumps([dict(r) for r in self.svc.store.q("SELECT * FROM events")])
        for leak in (SECRET_SMS, SECRET_FILE, SECRET_TOKEN):
            self.assertNotIn(leak, events)

    def test_grants_survive_coordinator_restart(self):
        a = self.phone("Phone A")
        self.sharing(True)
        self.grant(a.device_id, "phone_to_pc", "files")
        self.svc.stop()
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False, "max_devices": 8},
                                clock=self.clock).start()
        self.hub = self.svc.coord.continuity
        self.assertTrue(self.hub.sharing_enabled())
        self.assertEqual(len(self.grants_of(a.device_id)), 1)


if __name__ == "__main__":
    unittest.main()
