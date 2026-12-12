"""Draft retry buffers: real coordinator/SQLite, synthetic device rows, no network."""
from pathlib import Path
import json
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet.protocol import envelope
from victorfleet.scheduler import Coordinator
from victorfleet.store import Store


class DraftOfferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = Store(tmp.name)
        self.addCleanup(self.store.close)
        self.now = 1000.0
        self.coord = Coordinator(self.store, clock=lambda: self.now)
        self.drafts = self.coord.drafts
        caps = json.dumps({"operations": {"message.draft.sms": {"status": "ready"}}})
        for device in ("phone-a", "phone-b"):
            self.store.db.execute(
                "INSERT INTO devices(id,name,pubkey_pem,key_fpr,token_hash,"
                "created_ms,last_seen_ms,caps_json) VALUES(?,?,?,?,?,?,?,?)",
                (device, device, "test", "test", "test", 1000000, 1000000, caps),
            )

    def make_draft(self, device):
        return self.drafts.create(device, "sms", {"to": ["+12025550142"], "body": "fixture"},
                                  "victorlinux:test")

    def test_retry_keeps_one_waiting_offer_at_the_original_deadline(self):
        first = self.make_draft("phone-a")
        draft_id = first["id"]
        original = self.coord.ephemeral["phone-a"][0]
        self.now += 1
        for _ in range(3):
            retry = self.drafts.retry(draft_id)
        self.assertEqual(self.coord.ephemeral["phone-a"], [original])
        self.assertEqual(retry["deliveries"], 1)
        self.assertEqual(list(self.coord.drain("phone-a")), [original[1]])
        self.assertEqual(self.coord.drain("phone-a"), [])

        later = self.drafts.retry(draft_id)
        offered = self.coord.drain("phone-a")
        self.assertEqual(len(offered), 1)
        self.assertEqual(offered[0]["payload"], original[1]["payload"])
        self.assertEqual(later["deliveries"], 2)

    def test_expired_transport_offer_does_not_block_a_valid_retry(self):
        first = self.make_draft("phone-a")
        old_expiry, original = self.coord.ephemeral["phone-a"][0]
        self.now = old_expiry
        self.store.db.execute("UPDATE devices SET last_seen_ms=? WHERE id=?",
                              (self.coord.now(), "phone-a"))
        self.assertEqual(self.drafts.retry(first["id"])["deliveries"], 2)
        offers = self.coord.drain("phone-a")
        self.assertEqual(len(offers), 1)
        self.assertNotEqual(offers[0]["msg_id"], original["msg_id"])
        self.assertEqual(offers[0]["payload"], original["payload"])

    def test_offer_that_expires_during_readiness_check_is_not_handed_off(self):
        self.make_draft("phone-a")
        deadline = self.coord.ephemeral["phone-a"][0][0]
        self.now += 1
        independent = self.make_draft("phone-b")
        original_features = self.coord.features

        def wait_for_readiness(device):
            states = original_features(device)
            self.now = deadline
            return states

        with patch.object(self.coord, "features", side_effect=wait_for_readiness):
            self.assertEqual(self.coord.drain("phone-a"), [])
        self.assertEqual(self.coord.drain("phone-a"), [])
        self.store.db.execute("UPDATE devices SET last_seen_ms=? WHERE id=?",
                              (self.coord.now(), "phone-b"))
        self.assertEqual([m["payload"]["draft_id"] for m in self.coord.drain("phone-b")],
                         [independent["id"]])

    def test_disabled_phone_does_not_receive_its_buffered_offer(self):
        blocked = self.make_draft("phone-a")
        independent = self.make_draft("phone-b")
        self.store.db.execute("UPDATE devices SET enabled=0 WHERE id=?", ("phone-a",))
        self.assertEqual(self.coord.drain("phone-a"), [])
        self.assertEqual([m["payload"]["draft_id"] for m in self.coord.drain("phone-b")],
                         [independent["id"]])
        self.store.db.execute("UPDATE devices SET enabled=1 WHERE id=?", ("phone-a",))
        self.assertEqual(self.coord.drain("phone-a"), [])
        self.assertEqual(self.drafts.get(blocked["id"])["state"], "pending")

    def test_current_channel_grant_is_checked_independently_at_handoff(self):
        def capabilities(sms_status):
            return json.dumps({"operations": {"message.draft.sms": {"status": sms_status},
                                              "message.draft.email": {"status": "ready"}}})
        self.store.db.execute("UPDATE devices SET caps_json=? WHERE id=?",
                              (capabilities("ready"), "phone-a"))
        self.make_draft("phone-a")
        mail = self.drafts.create("phone-a", "email", {"to": ["fixture@example.test"], "body": "fixture"},
                                  "victorlinux:test")
        self.store.db.execute("UPDATE devices SET caps_json=? WHERE id=?",
                              (capabilities("permission_needed"), "phone-a"))
        self.assertEqual([m["payload"]["draft_id"] for m in self.coord.drain("phone-a")],
                         [mail["id"]])

    def test_buffered_retry_is_dropped_after_phone_acknowledges_or_declines(self):
        for status in ("received", "declined"):
            with self.subTest(status=status):
                first = self.make_draft("phone-a")
                [original] = self.coord.drain("phone-a")
                self.drafts.retry(first["id"])
                independent = self.make_draft("phone-a")
                dev = self.store.one("SELECT * FROM devices WHERE id=?", ("phone-a",))
                # Keep a copy that queue cleanup could not remove (e.g. a detached batch).
                with patch.object(self.coord, "discard_ephemeral_draft"):
                    self.drafts.on_status(dev, {
                        "draft_id": first["id"],
                        "state": status,
                        "content_hash": original["payload"]["content_hash"],
                    })
                self.assertEqual(self.drafts.get(first["id"])["state"], status)
                self.assertEqual([m["payload"]["draft_id"] for m in self.coord.drain("phone-a")],
                                 [independent["id"]])
                self.assertEqual(self.coord.drain("phone-a"), [])

    def test_status_removes_only_its_buffered_retry_without_another_poll(self):
        for device, status in (("phone-a", "received"), ("phone-b", "declined")):
            with self.subTest(status=status):
                first = self.make_draft(device)
                [original] = self.coord.drain(device)
                self.drafts.retry(first["id"])
                independent = self.make_draft(device)
                dev = self.store.one("SELECT * FROM devices WHERE id=?", (device,))
                self.drafts.on_status(dev, {
                    "draft_id": first["id"],
                    "state": status,
                    "content_hash": original["payload"]["content_hash"],
                })
                self.assertEqual(
                    [m["payload"]["draft_id"] for _, m in self.coord.ephemeral[device]],
                    [independent["id"]],
                )

    def test_decline_and_dedup_commit_together_after_storage_failure(self):
        first = self.make_draft("phone-a")
        dev = self.store.one("SELECT * FROM devices WHERE id=?", ("phone-a",))
        _, offer = self.coord.ephemeral["phone-a"][0]
        receipt = envelope("draft_status", "phone-a", "coordinator", {
            "draft_id": first["id"], "state": "declined",
            "content_hash": offer["payload"]["content_hash"],
        })
        with sqlite3.connect(self.store.path) as reader:
            self.addCleanup(reader.close)

            def check_not_partly_committed(*args, **kwargs):
                self.assertIsNone(reader.execute(
                    "SELECT 1 FROM seen WHERE sender=? AND msg_id=?",
                    ("phone-a", receipt["msg_id"]),
                ).fetchone(), "another connection can see a dedup marker before the decision")
                self.assertEqual(reader.execute(
                    "SELECT state FROM drafts WHERE id=?", (first["id"],)
                ).fetchone(), ("pending",))
                raise sqlite3.OperationalError("synthetic journal failure")

            with patch.object(self.store, "event", side_effect=check_not_partly_committed):
                with self.assertRaisesRegex(sqlite3.OperationalError, "synthetic journal failure"):
                    self.coord.handle(dev, receipt)
            self.assertEqual(self.drafts.get(first["id"])["state"], "pending")
            self.assertEqual(len(self.coord.ephemeral["phone-a"]), 1)
            self.assertEqual(self.coord.handle(dev, receipt), {})
            self.assertEqual(self.drafts.get(first["id"])["state"], "declined")
            self.assertEqual(reader.execute(
                "SELECT 1 FROM seen WHERE sender=? AND msg_id=?",
                ("phone-a", receipt["msg_id"]),
            ).fetchone(), (1,))

        self.assertEqual(self.coord.handle(dev, receipt), {"duplicate": True})
        self.assertEqual(self.coord.drain("phone-a"), [])
        self.assertEqual(len(self.store.q("SELECT id FROM events WHERE kind='draft_declined'")), 1)

    def test_retry_does_not_remove_other_drafts_or_devices(self):
        first = self.make_draft("phone-a")
        second = self.make_draft("phone-a")
        other = self.make_draft("phone-b")
        self.drafts.retry(first["id"])
        ids = lambda device: [m["payload"]["draft_id"] for m in self.coord.drain(device)]
        self.assertEqual(ids("phone-a"), [first["id"], second["id"]])
        self.assertEqual(ids("phone-b"), [other["id"]])


if __name__ == "__main__":
    unittest.main()
