"""Output still queued when a session ends must all reach the desktop, and the final state must stay readable long enough for
that. A relay response carries at most 64 chunks, so a command that prints many small pieces and exits needs several reads.
The phone is SIMULATED and paused, so its messages are made by hand here; time comes from an injected clock."""
import base64, io, unittest

import test_terminal_expiry as expiry          # imported as a module so its tests are not collected twice
from test_terminal_messaging import TermBase
from victorfleet import desktop

PIECES = [f"line {i}\n".encode() for i in range(200)]
EXPECTED = b"".join(PIECES)


class TestDrainAfterEnd(TermBase):
    status = expiry.TestExpiryWithoutTick.status
    approve = expiry.TestExpiryWithoutTick.approve

    def finished(self, **kw):
        """An approved session whose phone sent 200 output chunks and an exit status, then closed, before the desktop read."""
        w = self.phone(start_polling=False)
        r = self.open(w, **kw)
        sid, token = r["session_id"], r["attach_token"]
        dev = self.svc.store.one("SELECT * FROM devices WHERE id=?", (w.device_id,))
        self.approve(dev, sid)
        chunks = [{"kind": "data", "data": base64.b64encode(p).decode()} for p in PIECES] + [{"kind": "exit", "status": 3}]
        for i in range(0, len(chunks), 64):
            batch = [dict(c, seq=i + n + 1) for n, c in enumerate(chunks[i:i + 64])]
            self.T.phone_exchange(dev, sid, {"ack": 0, "chunks": batch})
        self.status(dev, sid, "closed", exit_status=3)
        rel = desktop.Relay(lambda m, p, body: self.T.desktop_exchange(sid, body["token"], body), sid, token)
        return rel

    def test_oneshot_output_is_complete_when_it_ended_between_polls(self):
        rel = self.finished(mode="oneshot", command="seq 200")
        out, err = io.BytesIO(), io.BytesIO()
        self.assertEqual(desktop.wait_open(rel), "closed")          # first batch is already held in the backlog
        self.assertEqual(desktop.run_oneshot(rel, out, err), 3)
        self.assertEqual(out.getvalue(), EXPECTED)
        self.assertEqual(err.getvalue(), b"")

    def test_drain_returns_everything_in_order_once(self):
        rel = self.finished()
        got = list(desktop.drain(rel))
        self.assertEqual([c["seq"] for c in got], list(range(1, len(PIECES) + 3)))       # output, exit, close
        self.assertEqual(list(desktop.drain(rel)), [])


class TestFinalStateStaysReadable(TermBase):
    request = expiry.TestExpiryWithoutTick.request
    status = expiry.TestExpiryWithoutTick.status
    approve = expiry.TestExpiryWithoutTick.approve

    def test_idle_closed_session_is_kept_for_the_client_then_dropped(self):
        now = [1000.0]
        dev, sid, token = self.request()
        self.T.clock = lambda: now[0]
        self.approve(dev, sid)
        self.T.cfg["phone_grace_s"] = 10 ** 6                      # only the idle limit ends it here
        now[0] += self.T.cfg["idle_close_s"] + 1
        self.T.tick()                                              # ends the session as idle
        now[0] += 1
        self.T.tick()                                              # the next tick must not forget it yet
        got = self.desk(sid, token)
        self.assertEqual((got["state"], got["reason"]), ("closed", "idle"))
        now[0] += 121
        self.T.tick()
        self.assertNotIn(sid, self.T.sessions)


if __name__ == "__main__":
    unittest.main()
