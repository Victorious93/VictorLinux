"""Terminal deadlines hold without a periodic tick: a late approval or a returning silent phone is judged by the clock at
the moment it arrives, not by whether the coordinator's tick loop has run yet. The phone is SIMULATED and paused, so its
messages are made by hand here; the clock is moved and `tick()` is deliberately never called."""
import base64, unittest

from test_terminal_messaging import TermBase


class TestExpiryWithoutTick(TermBase):
    def request(self):
        """An unanswered terminal request on a paired phone that never polls by itself."""
        w = self.phone(start_polling=False)
        r = self.open(w)
        dev = self.svc.store.one("SELECT * FROM devices WHERE id=?", (w.device_id,))
        return dev, r["session_id"], r["attach_token"]

    def status(self, dev, sid, state, **extra):
        self.T.on_status(dev, {"session_id": sid, "state": state, **extra})

    def approve(self, dev, sid):
        self.status(dev, sid, "open", binding=self.T.sessions[sid].binding)

    def test_approval_in_time_still_opens(self):
        dev, sid, _ = self.request()
        self.status(dev, sid, "awaiting_approval")
        self.clock.off += self.T.cfg["approval_timeout_s"] - 5
        self.approve(dev, sid)
        self.assertEqual(self.T.info(sid)["state"], "open")

    def test_late_approval_is_rejected(self):
        dev, sid, _ = self.request()
        self.status(dev, sid, "awaiting_approval")
        self.clock.off += self.T.cfg["approval_timeout_s"] + 5
        self.approve(dev, sid)
        self.assertEqual(self.T.info(sid)["state"], "expired")

    def test_approval_of_a_never_acknowledged_request_is_rejected_after_the_ack_deadline(self):
        dev, sid, _ = self.request()
        self.clock.off += self.T.cfg["ack_timeout_s"] + 5
        self.approve(dev, sid)
        self.assertEqual(self.T.info(sid)["state"], "expired")

    def test_silent_phone_returning_does_not_revive_session_or_receive_queued_input(self):
        dev, sid, token = self.request()
        self.approve(dev, sid)
        self.desk(sid, token, [{"seq": 1, "kind": "data", "data": base64.b64encode(b"echo queued\n").decode()}])
        self.clock.off += self.T.cfg["phone_grace_s"] + 5
        out = self.T.phone_exchange(dev, sid, {"ack": 0, "chunks": []})
        self.assertEqual(out["state"], "disconnected")
        self.assertEqual([c["kind"] for c in out["chunks"]], ["close"])


if __name__ == "__main__":
    unittest.main()
