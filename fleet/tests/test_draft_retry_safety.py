"""Draft retries never bypass a fresh permission check or invent missing content."""
import os, sys, unittest

sys.path.insert(0, os.path.dirname(__file__))
from test_terminal_messaging import TermBase
from victorfleet.protocol import ProtocolError


class TestDraftRetrySafety(TermBase):
    def pending_draft(self, worker):
        return self.coord.drafts.create(worker.device_id, "sms",
                                        {"to": ["+15550100"], "body": "simulation only"}, "victorlinux:test")

    def test_retry_without_payload_preserves_unknown_metadata(self):
        w = self.phone(start_polling=False)
        r = self.pending_draft(w)
        self.clock.off += 200
        self.coord.tick()
        hub = self.coord.drafts
        before = hub.get(r["id"])
        self.assertEqual(before["state"], "unknown")
        with hub.lock:
            hub.content.pop(r["id"])
        with self.assertRaisesRegex(ProtocolError, "content is no longer held"):
            hub.retry(r["id"])
        self.assertEqual(hub.get(r["id"]), dict(before, can_retry=False))
        self.assertEqual(w.submitted, [])

    def test_retry_does_not_reoffer_to_disabled_or_revoked_phone(self):
        w = self.phone(start_polling=False)
        r = self.pending_draft(w)
        hub = self.coord.drafts
        before = hub.get(r["id"])
        # No background exchange can drain this offer while refusal is checked.
        pending = len(self.coord.ephemeral.get(w.device_id, []))
        self.assertEqual(pending, 1)
        self.svc.store.db.execute("UPDATE devices SET enabled=0 WHERE id=?", (w.device_id,))
        with self.assertRaisesRegex(ProtocolError, "disabled"):
            hub.retry(r["id"])
        self.assertEqual(hub.get(r["id"]), before)
        self.assertEqual(len(self.coord.ephemeral.get(w.device_id, [])), pending)
        self.svc.store.db.execute("UPDATE devices SET state='revoked' WHERE id=?", (w.device_id,))
        with self.assertRaisesRegex(ProtocolError, "not a paired device"):
            hub.retry(r["id"])
        self.assertEqual(hub.get(r["id"]), before)
        self.assertEqual(len(self.coord.ephemeral.get(w.device_id, [])), pending)
        self.assertEqual(w.submitted, [])


if __name__ == "__main__":
    unittest.main()
