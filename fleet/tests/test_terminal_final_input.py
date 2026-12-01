"""Regression tests for final terminal relay state."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from victorfleet.terminal import Session, TerminalHub


class Store:
    def event(self, *args, **kwargs):
        pass


class FinalInputTests(unittest.TestCase):
    def test_final_sessions_never_return_queued_input(self):
        for state in ("disconnected", "revoked", "closed", "failed", "expired"):
            with self.subTest(state=state):
                hub = TerminalHub(None, Store(), clock=lambda: 100)
                s = Session("term-test", "phone-a", "desktop", "interactive",
                            "user", None, 80, 24, 100)
                hub.sessions[s.sid] = s
                s.state = "open"
                s.to_phone.push({"kind": "data", "data": "aGVsbG8="})
                s.to_desktop.push({"kind": "data", "data": "b3V0"})
                hub._finish(s, state)
                result = hub.phone_exchange({"id": "phone-a"}, s.sid,
                                            {"ack": 0, "chunks": []})
                self.assertEqual(state, result["state"])
                self.assertEqual(["close"], [c["kind"] for c in result["chunks"]])
                self.assertEqual(2, result["chunks"][0]["seq"])
                self.assertEqual("b3V0", s.to_desktop.pending()[0]["data"])


if __name__ == "__main__":
    unittest.main()
