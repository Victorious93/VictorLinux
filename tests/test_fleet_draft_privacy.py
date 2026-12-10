"""Phone review status exposes only coordinator-authored diagnostics."""
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fleet"))
from victorfleet.messaging import DraftHub
from victorfleet.store import Store


class DraftStatusPrivacyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = Store(temporary.name)
        self.addCleanup(self.store.close)
        self.hub = DraftHub(None, self.store, clock=lambda: 100)
        self.store.db.execute(
            "INSERT INTO drafts (id,device_id,channel,content_hash,recipients,state,created_ms,updated_ms) "
            "VALUES (?,?,?,?,?,?,?,?)",
            ("draft-fixture", "phone-fixture", "sms", "0" * 64, 1, "pending", 100000, 100000),
        )

    def test_decline_retains_state_without_phone_supplied_text(self):
        marker = "SYNTHETIC-SENSITIVE-DETAIL"
        self.hub.on_status({"id": "phone-fixture"}, {
            "draft_id": "draft-fixture", "state": "declined", "detail": marker,
        })
        stored = self.store.one("SELECT state, detail FROM drafts WHERE id=?", ("draft-fixture",))
        self.assertEqual((stored["state"], stored["detail"]), ("declined", None))
        self.assertIsNone(self.hub.get("draft-fixture")["detail"])
        self.assertNotIn(marker, str([dict(row) for row in self.store.q("SELECT * FROM events")]))

    def test_historical_phone_text_is_not_returned_by_list_or_detail(self):
        self.store.db.execute("UPDATE drafts SET state='failed', detail=? WHERE id=?",
                              ("SYNTHETIC-HISTORIC-DETAIL", "draft-fixture"))
        self.assertEqual(self.hub.get("draft-fixture")["detail"], "the phone reported a draft failure")
        self.assertEqual(self.hub.list()[0]["detail"], "the phone reported a draft failure")

    def test_coordinator_diagnostic_remains_visible(self):
        self.store.db.execute(
            "UPDATE drafts SET state='unknown', detail='coordinator restarted; check the phone' WHERE id=?",
            ("draft-fixture",),
        )
        self.assertEqual(self.hub.get("draft-fixture")["detail"], "coordinator restarted; check the phone")
