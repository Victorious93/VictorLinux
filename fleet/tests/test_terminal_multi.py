"""Four phones with a live terminal at once: output, tokens and bindings stay separate, a fifth phone cannot pair, and revoking
or closing one leaves the others working. The phones are SIMULATED (tests/simphone.py) on this machine; this is coordinator and
relay behaviour only, not Android or VictorSuite."""
import unittest

from test_terminal_messaging import TermBase, Desk           # TermBase has no tests of its own, so nothing is collected twice
from simphone import SimPhone
from victorfleet.protocol import ProtocolError


class TestFourConcurrentTerminals(TermBase):
    NAMES = ("a", "b", "c", "d")

    def open_four(self):
        phones = {n: self.phone(n, marker=f"ONLY-ON-{n.upper()}") for n in self.NAMES}
        sessions = {n: self.open(w) for n, w in phones.items()}
        desks = {n: Desk(self.T, r["session_id"], r["attach_token"]) for n, r in sessions.items()}
        for n, d in desks.items():
            self.assertTrue(d.until(lambda x: x.rel.state == "open"), (n, d.rel.state))
        return phones, sessions, desks

    def device(self, w):
        return self.svc.store.one("SELECT * FROM devices WHERE id=?", (w.device_id,))

    def refused(self, code, fn):
        with self.assertRaises(ProtocolError) as cm:
            fn()
        self.assertEqual(cm.exception.code, code)

    def ran_on(self, desk, name):
        """Run a command and check the reply comes from that phone's directory and no other."""
        desk.text = b""
        desk.send(f"ls; echo DONE-{name}-$((6*7))\n")
        self.assertTrue(desk.until(lambda x: f"DONE-{name}-42".encode() in x.text), desk.text)
        for n in self.NAMES:
            check = self.assertIn if n == name else self.assertNotIn
            check(f"ONLY-ON-{n.upper()}.txt".encode(), desk.text)

    def test_sessions_tokens_and_bindings_do_not_cross(self):
        phones, sessions, desks = self.open_four()
        for key in ("session_id", "attach_token"):
            self.assertEqual(len({r[key] for r in sessions.values()}), 4, key)
        self.assertEqual(len({self.T.sessions[r["session_id"]].binding for r in sessions.values()}), 4)
        for n, d in desks.items():
            self.ran_on(d, n)
        for n, r in sessions.items():
            for other in self.NAMES:
                if other == n:
                    continue
                sid = r["session_id"]
                self.refused("unauthorized", lambda: self.desk(sid, sessions[other]["attach_token"]))
                dev = self.device(phones[other])
                self.refused("unauthorized", lambda: self.T.phone_exchange(dev, sid, {"chunks": []}))
                self.refused("unauthorized", lambda: self.T.on_status(dev, {"session_id": sid, "state": "closed"}))
                st, _, _ = phones[other].req("POST", f"/v1/terminal/{sid}/exchange", {"ack": 0, "chunks": []})
                self.assertGreaterEqual(st, 400, (n, other))
        for n, d in desks.items():                       # none of the refused calls disturbed a session
            self.ran_on(d, n)

    def test_capacity_and_per_device_revocation_and_close(self):
        phones, sessions, desks = self.open_four()
        fifth = SimPhone("127.0.0.1", self.svc.port, self.svc.fingerprint, "e", marker="ONLY-ON-E")
        self.addCleanup(fifth.stop)
        st, body = fifth.enroll(self.svc.pairing_payload()["pairing_secret"])
        self.assertEqual(body["error"]["code"], "quota_exceeded", st)           # four paired phones is the fleet limit

        self.coord.revoke_device(phones["a"].device_id)
        self.assertTrue(desks["a"].until(lambda x: x.rel.state == "revoked"), desks["a"].rel.state)
        for n in ("b", "c", "d"):
            self.ran_on(desks[n], n)
            self.assertEqual(desks[n].rel.state, "open")

        fifth = self.phone("e", marker="ONLY-ON-E")       # the revoked phone's place is free again
        self.open(fifth)
        self.T.close(sessions["b"]["session_id"])
        self.assertTrue(desks["b"].until(lambda x: x.rel.state == "closed"), desks["b"].rel.state)
        for n in ("c", "d"):
            self.ran_on(desks[n], n)
        self.refused("device_busy", lambda: self.open(phones["c"]))

    def test_session_limit_counts_live_sessions_only(self):
        self.T.cfg["max_sessions"] = 2                   # below the four-phone fleet limit, so it can be reached
        a, b, c = (self.phone(n) for n in ("a", "b", "c"))
        first = self.open(a)
        self.open(b)
        self.refused("quota_exceeded", lambda: self.open(c))
        self.T.close(first["session_id"])
        self.open(c)


if __name__ == "__main__":
    unittest.main()
