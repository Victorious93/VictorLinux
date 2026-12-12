"""Phone review status exposes only coordinator-authored diagnostics."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "fleet"))
from victorfleet.messaging import DraftHub
from victorfleet.protocol import ProtocolError
from victorfleet.scheduler import Coordinator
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

    def test_unknown_draft_payload_is_dropped_at_the_original_deadline(self):
        did = "draft-fixture"
        self.hub.cfg["decision_ttl_s"] = 10
        self.hub.content[did] = ("sms", {"body": "Synthetic payload"}, "fixture")
        self.store.db.execute("UPDATE drafts SET state='unknown', updated_ms=109000 WHERE id=?", (did,))
        self.hub.clock = lambda: 109.999
        self.assertTrue(self.hub.get(did)["can_retry"])
        self.hub.clock = lambda: 110
        self.assertFalse(self.hub.get(did)["can_retry"])
        self.assertNotIn(did, self.hub.content)
        self.assertEqual(self.hub.get(did)["state"], "unknown")

    def test_retry_at_deadline_drops_payload_without_contacting_phone(self):
        did = "draft-fixture"
        self.hub.cfg["decision_ttl_s"] = 10
        self.hub.content[did] = ("sms", {"body": "Synthetic payload"}, "fixture")
        self.hub.clock = lambda: 110
        with self.assertRaisesRegex(ProtocolError, "draft content expired"):
            self.hub.retry(did)
        self.assertNotIn(did, self.hub.content)
        self.assertEqual(self.hub.get(did)["deliveries"], 0)


    def test_offer_of_same_draft_keeps_original_phone_deadline(self):
        did = "draft-fixture"
        self.hub.cfg["decision_ttl_s"] = 10
        self.hub.content[did] = ("sms", {"body": "Synthetic payload"}, "fixture")

        class Wire:
            def __init__(self):
                self.offers = []

            def enqueue_ephemeral(self, device_id, envelope, *, ttl_s):
                self.offers.append(envelope)

        wire = self.hub.coord = Wire()
        self.hub._deliver(did)
        self.hub.clock = lambda: 105
        self.hub._deliver(did)
        first, second = (offer["payload"] for offer in wire.offers)
        self.assertEqual(first["draft_id"], second["draft_id"])
        self.assertEqual(first["content_hash"], second["content_hash"])
        self.assertEqual([first["expires_ms"], second["expires_ms"]], [110000, 110000])

    def test_status_omits_digest_without_removing_it_from_internal_storage(self):
        did = "draft-fixture"
        stored = self.store.one("SELECT content_hash FROM drafts WHERE id=?", (did,))
        self.assertEqual(stored["content_hash"], "0" * 64)
        for status in (self.hub.get(did), self.hub.list()[0]):
            self.assertNotIn("content_hash", status)
            self.assertEqual(status["state"], "pending")

    def test_committed_decline_survives_a_competing_receipt(self):
        did = "draft-fixture"
        phone = {"id": "phone-fixture"}
        begin = self.store.tx
        declined = False

        @contextmanager
        def decline_before_transaction_starts():
            nonlocal declined
            if not declined:
                declined = True
                self.hub.on_status(phone, {"draft_id": did, "state": "declined"})
            with begin() as db:
                yield db

        # Force the owner decline to commit before the delayed receipt's
        # write transaction; no threads, network or carrier are involved.
        with patch.object(self.store, "tx", decline_before_transaction_starts):
            self.hub.on_status(phone, {"draft_id": did, "state": "received"})

        self.assertEqual(self.hub.get(did)["state"], "declined")
        kinds = [row["kind"] for row in self.store.q("SELECT kind FROM events")]
        self.assertEqual(kinds.count("draft_declined"), 1)
        self.assertNotIn("draft_received", kinds)
        self.assertIn("draft_conflicting_status_ignored", kinds)

    def test_buffered_offer_cannot_outlive_original_draft_deadline(self):
        did = "draft-fixture"
        now = [109.5]
        coord = Coordinator(self.store, clock=lambda: now[0])
        hub = coord.drafts
        hub.cfg["decision_ttl_s"] = 10
        hub.content[did] = ("sms", {"body": "Synthetic payload"}, "fixture")
        hub._deliver(did)
        self.assertIn("phone-fixture", coord.ephemeral)
        now[0] = 110
        self.assertEqual(coord.drain("phone-fixture"), [])

    def test_tick_releases_expired_buffer_without_phone_poll(self):
        did = "draft-fixture"
        now = [109.5]
        coord = Coordinator(self.store, clock=lambda: now[0])
        hub = coord.drafts
        hub.cfg["decision_ttl_s"] = 10
        hub.content[did] = ("sms", {"body": "Synthetic payload"}, "fixture")
        hub._deliver(did)
        now[0] = 109.999
        coord.tick()
        self.assertIn("phone-fixture", coord.ephemeral)
        now[0] = 110
        coord.tick()
        self.assertNotIn("phone-fixture", coord.ephemeral)
        self.assertNotIn(did, hub.content)

    def test_revoking_one_phone_discards_its_buffered_draft_only(self):
        coord = Coordinator(self.store, clock=lambda: 100)
        hub = coord.drafts
        # Both synthetic phones start online with independent SMS draft access.
        caps = json.dumps({"operations": {"message.draft.sms": {"status": "ready"}}})
        for device in ("phone-fixture", "other-fixture"):
            self.store.db.execute(
                "INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,"
                "created_ms,last_seen_ms,caps_json) VALUES(?,?,?,?,?,?,?,?)",
                (device, device, "fixture-key", device, device, 100000, 100000, caps),
            )
            row = self.store.one("SELECT * FROM devices WHERE id=?", (device,))
            self.assertEqual(coord.features(row)["messaging_sms"]["state"], "ready")
        self.store.db.execute(
            "INSERT INTO drafts(id,device_id,channel,content_hash,recipients,state,created_ms,updated_ms) "
            "VALUES(?,?,?,?,?,?,?,?)",
            ("other-draft", "other-fixture", "sms", "1" * 64, 1, "pending", 100000, 100000),
        )
        for did in ("draft-fixture", "other-draft"):
            hub.content[did] = ("sms", {"body": "Synthetic payload"}, "fixture")
            hub._deliver(did)

        coord.revoke_device("phone-fixture")

        self.assertFalse(hub.get("draft-fixture")["can_retry"])
        self.assertNotIn("draft-fixture", hub.content)
        self.assertEqual(coord.drain("phone-fixture"), [])
        self.assertTrue(hub.get("other-draft")["can_retry"])
        self.assertEqual(len(coord.drain("other-fixture")), 1)
