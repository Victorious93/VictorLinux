"""Protocol 1.3: signed remote wipe of a lost phone's Island work profile. Simulated phone (tests/simphone.py), real HTTPS,
real openssl signatures. Work by Victorious."""
import base64, hashlib, json, os, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from victorfleet.protocol import ProtocolError, validate_envelope, wipe_signing_message
from victorfleet import protocol as P, tlsutil
from victorfleet.server import FleetService
from test_terminal_messaging import TermBase


class TestRemoteWipe(TermBase):
    @property
    def W(self): return self.coord.wipes

    def pinned(self, name="p", **kw):
        w = self.phone(name, **kw)
        w.spki_pin = self.svc.spki
        return w

    def ask(self, w, **kw):
        return self.W.request(w.device_id, "island", w.device_id, **kw)

    def test_a_signed_wipe_reaches_the_phone_and_island_is_erased_once(self):
        w = self.pinned()
        r = self.ask(w)
        self.assertEqual(r["state"], "queued")
        self.wait(lambda: self.W.get(r["id"])["state"] == "wiping", "wiping")
        self.assertEqual(w.wiped, [r["id"]])
        # The request is signed by the coordinator's own key, and the key it carries is the one phones pin.
        msg = json.loads(self.svc.store.one("SELECT body FROM outbox WHERE msg_id=?", (r["msg_id"],))["body"])
        p = msg["payload"]
        key = base64.b64decode(p["coordinator_key"])
        self.assertEqual(hashlib.sha256(key).hexdigest(), self.svc.spki)
        signed = wipe_signing_message(p["wipe_id"], w.device_id, "island", p["issued_ms"], p["expires_ms"])
        self.assertTrue(tlsutil.verify_ecdsa(tlsutil.spki_der_to_pem(key), signed, p["signature"]))
        # Bound to this phone: the same signature does not verify for another device id.
        other = wipe_signing_message(p["wipe_id"], "dev-someone-else", "island", p["issued_ms"], p["expires_ms"])
        self.assertFalse(tlsutil.verify_ecdsa(tlsutil.spki_der_to_pem(key), other, p["signature"]))

    def test_the_phone_refuses_when_its_remote_wipe_is_off_or_the_key_isnt_pinned(self):
        off = self.pinned("off"); off.remote_wipe_on = False
        r = self.ask(off)
        self.wait(lambda: self.W.get(r["id"])["state"] == "refused", "refused")
        self.assertIn("off", self.W.get(r["id"])["detail"])
        stranger = self.phone("stranger"); stranger.spki_pin = "0" * 64
        r2 = self.ask(stranger)
        self.wait(lambda: self.W.get(r2["id"])["state"] == "refused", "refused")
        self.assertEqual(off.wiped + stranger.wiped, [])

    def test_the_device_id_must_be_retyped_and_only_island_can_be_asked(self):
        w = self.pinned()
        with self.assertRaises(ProtocolError) as cm:
            self.W.request(w.device_id, "island", "yes")
        self.assertEqual(cm.exception.code, "approval_required")
        with self.assertRaises(ProtocolError) as cm:
            self.W.request(w.device_id, "device", w.device_id)
        self.assertEqual(cm.exception.code, "bad_request")
        with self.assertRaises(ProtocolError):
            self.W.request("dev-nope", "island", "dev-nope")
        self.assertEqual(self.W.list(), [])

    def test_one_open_wipe_per_phone_and_a_daily_limit(self):
        w = self.pinned(start_polling=False)
        self.ask(w)
        with self.assertRaises(ProtocolError) as cm:
            self.ask(w)
        self.assertEqual(cm.exception.code, "device_busy")
        self.W.cancel(self.W.list()[0]["id"])
        self.W.cfg["daily_limit"] = 2
        self.W.cancel(self.ask(w)["id"])
        with self.assertRaises(ProtocolError) as cm:
            self.ask(w)
        self.assertEqual(cm.exception.code, "quota_exceeded")

    def test_cancel_before_pickup_means_the_phone_never_sees_it(self):
        w = self.pinned(start_polling=False)
        r = self.ask(w)
        self.assertEqual(self.W.cancel(r["id"])["state"], "cancelled")
        st, body = w.exchange([], wait_s=0)
        self.assertEqual(st, 200)
        self.assertFalse(any(m["type"] == "wipe_request" for m in body["messages"]))

    def test_a_wipe_the_phone_already_holds_cant_be_cancelled(self):
        w = self.pinned(start_polling=False)
        r = self.ask(w)
        w.exchange([], wait_s=0)                       # handed over, not yet acknowledged
        with self.assertRaises(ProtocolError):
            self.W.cancel(r["id"])

    def test_an_offline_phone_gets_it_after_a_coordinator_restart(self):
        w = self.pinned(start_polling=False)
        r = self.ask(w)
        self.svc.stop()
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False}, clock=self.clock).start()
        self.coord = self.svc.coord
        w.port = self.svc.port
        w.start()
        self.wait(lambda: self.W.get(r["id"])["state"] == "wiping", "wiping after restart")
        self.assertEqual(w.wiped, [r["id"]])

    def test_a_wipe_never_picked_up_expires_and_stops_being_sent(self):
        w = self.pinned(start_polling=False)
        r = self.ask(w, lifetime_s=3600)
        self.tick(advance=3601)
        self.assertEqual(self.W.get(r["id"])["state"], "expired")
        st, body = w.exchange([], wait_s=0)
        self.assertFalse(any(m["type"] == "wipe_request" for m in body["messages"]))
        with self.assertRaises(ProtocolError):
            self.ask(w, lifetime_s=60)                 # under an hour
        with self.assertRaises(ProtocolError):
            self.ask(w, lifetime_s=31 * 86400)         # over 30 days

    def test_a_phone_that_acts_on_a_wipe_the_coordinator_expired_is_believed(self):
        # The phone was handed the wipe, then the coordinator's clock passed the expiry before the phone's report arrived.
        # Recording "expired" for an Island that was really erased would tell the owner nothing happened.
        w = self.pinned(start_polling=False)
        r = self.ask(w, lifetime_s=3600)
        w.exchange([], wait_s=0)                       # handed over, not yet acknowledged
        self.tick(advance=3601)
        self.assertEqual(self.W.get(r["id"])["state"], "expired")
        dev = self.svc.store.one("SELECT * FROM devices WHERE id=?", (w.device_id,))
        self.W.on_status(dev, {"wipe_id": r["id"], "state": "received"})
        self.assertEqual(self.W.get(r["id"])["state"], "expired")       # a late "received" changes nothing
        self.W.on_status(dev, {"wipe_id": r["id"], "state": "wiping"})
        self.assertEqual(self.W.get(r["id"])["state"], "wiping")
        self.W.on_status(dev, {"wipe_id": r["id"], "state": "done"})
        self.assertEqual(self.W.get(r["id"])["state"], "done")
        kinds = [e["kind"] for e in self.svc.store.q("SELECT kind FROM events WHERE device_id=?", (w.device_id,))]
        self.assertIn("wipe_wiping_after_expiry", kinds)
        # A cancelled wipe was never handed to the phone, so a report for it is still ignored.
        r2 = self.ask(w)
        self.W.cancel(r2["id"])
        self.W.on_status(dev, {"wipe_id": r2["id"], "state": "done"})
        self.assertEqual(self.W.get(r2["id"])["state"], "cancelled")

    def test_a_status_from_another_phone_is_rejected_and_a_final_state_stays(self):
        a, b = self.pinned("a", start_polling=False), self.pinned("b", start_polling=False)
        r = self.ask(a)
        devb = self.svc.store.one("SELECT * FROM devices WHERE id=?", (b.device_id,))
        with self.assertRaises(ProtocolError) as cm:
            self.W.on_status(devb, {"wipe_id": r["id"], "state": "done"})
        self.assertEqual(cm.exception.code, "unauthorized")
        deva = self.svc.store.one("SELECT * FROM devices WHERE id=?", (a.device_id,))
        self.W.on_status(deva, {"wipe_id": r["id"], "state": "refused", "detail": "off"})
        self.W.on_status(deva, {"wipe_id": r["id"], "state": "wiping"})
        self.assertEqual(self.W.get(r["id"])["state"], "refused")

    def test_the_phone_reports_remote_wipe_readiness(self):
        w = self.pinned()
        dev = self.svc.store.one("SELECT * FROM devices WHERE id=?", (w.device_id,))
        self.assertEqual(self.coord.features(dev)["remote_wipe"]["state"], "ready")

    def test_fixtures_validate_and_the_fixture_signature_is_real(self):
        fx = os.path.join(os.path.dirname(__file__), "..", "fixtures", "v1")
        for n in ("wipe_request_island", "wipe_request_phone", "wipe_status_wiping", "wipe_status_refused"):
            e = json.load(open(os.path.join(fx, n + ".json")))
            validate_envelope(e); P.validate_any_payload(e["type"], e["payload"])
            self.assertEqual(e["protocol"]["minor"], 3)
        p = json.load(open(os.path.join(fx, "wipe_request_island.json")))
        q = p["payload"]
        msg = wipe_signing_message(q["wipe_id"], p["target"], q["scope"], q["issued_ms"], q["expires_ms"])
        self.assertTrue(tlsutil.verify_ecdsa(tlsutil.spki_der_to_pem(base64.b64decode(q["coordinator_key"])), msg, q["signature"]))

    def test_a_whole_phone_wipe_needs_erase_everything_and_the_phones_own_switch(self):
        w = self.pinned("rooted")
        with self.assertRaises(ProtocolError) as cm:
            self.W.request(w.device_id, "phone", w.device_id)
        self.assertEqual(cm.exception.code, "approval_required")
        # Off on the phone (the default): refused, nothing erased, and the Island switch doesn't count for it.
        r = self.W.request(w.device_id, "phone", w.device_id, erase_everything=True)
        self.wait(lambda: self.W.get(r["id"])["state"] == "refused", "refused")
        self.assertIn("whole-phone", self.W.get(r["id"])["detail"])
        self.assertEqual(w.wiped, [])

    def test_a_whole_phone_wipe_is_signed_over_scope_phone_and_runs_when_on(self):
        w = self.pinned("rooted2")
        w.phone_wipe_on = True
        r = self.W.request(w.device_id, "phone", w.device_id, erase_everything=True)
        self.wait(lambda: self.W.get(r["id"])["state"] == "wiping", "wiping")
        self.assertEqual(w.wiped, [r["id"]])
        p = json.loads(self.svc.store.one("SELECT body FROM outbox WHERE msg_id=?", (r["msg_id"],))["body"])["payload"]
        self.assertEqual(p["scope"], "phone")
        key = tlsutil.spki_der_to_pem(base64.b64decode(p["coordinator_key"]))
        self.assertTrue(tlsutil.verify_ecdsa(key, wipe_signing_message(p["wipe_id"], w.device_id, "phone", p["issued_ms"], p["expires_ms"]), p["signature"]))
        # The same signature can't be replayed as an Island wipe, or the other way round.
        self.assertFalse(tlsutil.verify_ecdsa(key, wipe_signing_message(p["wipe_id"], w.device_id, "island", p["issued_ms"], p["expires_ms"]), p["signature"]))


if __name__ == "__main__":
    unittest.main()
