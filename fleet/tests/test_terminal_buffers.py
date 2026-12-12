"""Relay buffer limits: a side that stops reading ends the session, acknowledged chunks free their budget, and nothing a
sender adds outside the protocol's own fields is held in memory. The phone is SIMULATED and paused, so its messages are
made by hand here."""
import base64, unittest

import test_terminal_expiry as expiry          # imported as a module so its tests are not collected twice
from test_terminal_messaging import TermBase

CHUNK = base64.b64encode(b"x" * 4096).decode()


class TestBufferLimits(TermBase):
    request = expiry.TestExpiryWithoutTick.request
    status = expiry.TestExpiryWithoutTick.status
    approve = expiry.TestExpiryWithoutTick.approve

    def opened(self, limit=20000):
        dev, sid, token = self.request()
        self.approve(dev, sid)
        self.T.cfg["max_unacked_bytes"] = limit
        return dev, sid, token

    def phone_send(self, dev, sid, seq, chunk, ack=0):
        return self.T.phone_exchange(dev, sid, {"ack": ack, "chunks": [dict(chunk, seq=seq)]})

    def test_desktop_not_reading_output_ends_the_session(self):
        dev, sid, _ = self.opened()
        for seq in range(1, 20):
            out = self.phone_send(dev, sid, seq, {"kind": "data", "data": CHUNK})
            if out["state"] != "open":
                break
        self.assertEqual(out["state"], "failed")
        self.assertIn("buffer limit", out["reason"])
        self.assertEqual(seq, 4)                          # 3 chunks of about 5.5 KB fit under 20000, the 4th does not

    def test_phone_not_reading_input_ends_the_session(self):
        _, sid, token = self.opened()
        for seq in range(1, 20):
            out = self.desk(sid, token, [{"seq": seq, "kind": "data", "data": CHUNK}])
            if out["state"] != "open":
                break
        self.assertEqual(out["state"], "failed")
        self.assertIn("phone is not reading input", out["reason"])
        self.assertEqual(seq, 4)
        self.assertEqual([c["kind"] for _, c in self.T.sessions[sid].to_phone.chunks], ["close"])

    def test_acknowledged_chunks_free_their_budget(self):
        dev, sid, token = self.opened()
        ack = 0
        for seq in range(1, 30):                          # far more than the limit in total
            self.phone_send(dev, sid, seq, {"kind": "data", "data": CHUNK})
            got = self.desk(sid, token, ack=ack)
            ack = got["chunks"][-1]["seq"]
            self.assertEqual(got["state"], "open")
        self.desk(sid, token, ack=ack)
        self.assertEqual(self.T.sessions[sid].to_desktop.bytes, 0)

    def test_extra_fields_from_the_phone_are_not_kept(self):
        dev, sid, token = self.opened()
        junk = "j" * 100000
        sent = [{"kind": "data", "data": CHUNK, "channel": "stdout"}, {"kind": "resize", "cols": 80, "rows": 24},
                {"kind": "signal", "name": "INT"}, {"kind": "eof"}, {"kind": "exit", "status": 3},
                {"kind": "close", "reason": "done"}]
        for seq, chunk in enumerate(sent, 1):
            self.phone_send(dev, sid, seq, dict(chunk, junk=junk, status=chunk.get("status", junk)))
        got = self.desk(sid, token)["chunks"]
        self.assertEqual(got, [dict(c, seq=i) for i, c in enumerate(sent, 1)])

    def test_extra_fields_from_the_desktop_are_not_kept(self):
        dev, sid, token = self.opened()
        self.desk(sid, token, [{"seq": 1, "kind": "data", "data": CHUNK, "junk": "j" * 100000}])
        out = self.T.phone_exchange(dev, sid, {"ack": 0, "chunks": []})
        self.assertEqual(out["chunks"], [{"seq": 1, "kind": "data", "data": CHUNK}])


if __name__ == "__main__":
    unittest.main()
