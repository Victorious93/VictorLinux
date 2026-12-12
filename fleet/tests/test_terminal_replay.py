"""Retries, gaps and stale acknowledgements from the phone side, and a coordinator restart with a live session: nothing is
delivered twice and nothing from before the restart can be used or comes back. The phone is SIMULATED and paused, so its
messages are made by hand here."""
import base64, unittest

import test_terminal_expiry as expiry          # imported as a module so its tests are not collected twice
from test_terminal_messaging import TermBase
from victorfleet.protocol import ProtocolError
from victorfleet.server import FleetService


def data(seq, text):
    return {"seq": seq, "kind": "data", "data": base64.b64encode(text.encode()).decode()}


def texts(out):
    return [base64.b64decode(c["data"]).decode() for c in out["chunks"] if c["kind"] == "data"]


class TestReplayAndRestart(TermBase):
    request = expiry.TestExpiryWithoutTick.request
    status = expiry.TestExpiryWithoutTick.status
    approve = expiry.TestExpiryWithoutTick.approve

    def opened(self):
        dev, sid, token = self.request()
        self.approve(dev, sid)
        return dev, sid, token

    def from_phone(self, dev, sid, *chunks, ack=0):
        return self.T.phone_exchange(dev, sid, {"ack": ack, "chunks": list(chunks)})

    def test_resent_phone_output_is_delivered_once(self):
        dev, sid, token = self.opened()
        self.from_phone(dev, sid, data(1, "one"), data(2, "two"))
        out = self.from_phone(dev, sid, data(1, "one"), data(2, "two"), data(3, "three"))   # lost reply, resent with more
        self.assertEqual((out["state"], out["ack"]), ("open", 3))
        self.assertEqual(texts(self.desk(sid, token)), ["one", "two", "three"])

    def test_phone_sequence_gap_fails_the_session_and_forwards_nothing_after_it(self):
        dev, sid, token = self.opened()
        self.from_phone(dev, sid, data(1, "one"))
        out = self.from_phone(dev, sid, data(3, "after-gap"), data(2, "too-late"))
        self.assertEqual((out["state"], out["reason"], out["ack"]), ("failed", "phone chunk sequence gap", 1))
        self.assertEqual(texts(self.desk(sid, token)), ["one"])

    def test_stale_acknowledgement_does_not_bring_back_delivered_input(self):
        dev, sid, token = self.opened()
        self.desk(sid, token, [data(1, "first"), data(2, "second")])
        self.assertEqual(texts(self.from_phone(dev, sid)), ["first", "second"])
        self.assertEqual(texts(self.from_phone(dev, sid, ack=2)), [])
        self.assertEqual(texts(self.from_phone(dev, sid, ack=1)), [])                       # an old request arriving late
        self.desk(sid, token, [data(3, "third")])
        self.assertEqual(texts(self.from_phone(dev, sid, ack=0)), ["third"])

    def test_restart_drops_the_session_and_a_new_one_needs_fresh_approval(self):
        dev, sid, token = self.opened()
        old = self.T.sessions[sid]
        old_binding = old.binding
        self.desk(sid, token, [data(1, "typed before restart")])
        self.svc.stop()
        svc2 = FleetService(self.dir, {"port": 0, "plan_approval": False}, clock=self.clock).start()
        self.addCleanup(svc2.stop)
        hub = svc2.coord.terminals
        self.assertEqual(hub.list(), [])
        for call in (lambda: hub.desktop_exchange(sid, token, {"chunks": []}),
                     lambda: hub.phone_exchange(dev, sid, {"chunks": [data(1, "old output")]}),
                     lambda: hub.on_status(dev, {"session_id": sid, "state": "open", "binding": old_binding})):
            with self.assertRaises(ProtocolError) as cm:
                call()
            self.assertEqual(cm.exception.code, "unknown_job")
        queued = svc2.store.one("SELECT COUNT(*) c FROM outbox WHERE body LIKE '%terminal_%'")
        self.assertEqual(queued["c"], 0)                        # no terminal message survived to be redelivered

        r = hub.open(dev["id"], "victorlinux:owner@test")
        fresh = hub.sessions[r["session_id"]]
        self.assertEqual(fresh.state, "requested")
        self.assertNotEqual((r["session_id"], fresh.binding), (sid, old_binding))
        hub.on_status(dev, {"session_id": r["session_id"], "state": "open", "binding": old_binding})
        self.assertEqual(hub.info(r["session_id"])["state"], "failed")      # the old approval does not open it
        self.assertEqual([c["kind"] for _, c in fresh.to_phone.chunks], ["close"])


if __name__ == "__main__":
    unittest.main()
