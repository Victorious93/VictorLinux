"""SQLite transaction recovery for the Fleet coordinator (no network)."""
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet.store import Store


class StoreTransactionTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = Store(temp.name)
        self.addCleanup(self.store.close)

    def test_failed_commit_does_not_leave_uncommitted_state_or_block_next_write(self):
        with self.store.tx() as db:
            db.execute("CREATE TEMP TABLE parent(id INTEGER PRIMARY KEY)")
            db.execute("CREATE TEMP TABLE child(parent_id INTEGER REFERENCES parent(id)"
                       " DEFERRABLE INITIALLY DEFERRED)")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "FOREIGN KEY"):
            with self.store.tx() as db:
                db.execute("INSERT INTO child VALUES(42)")
                db.execute("INSERT INTO meta(k,v) VALUES('pending','should roll back')")
                self.assertTrue(db.in_transaction)

        self.assertFalse(self.store.db.in_transaction)
        self.assertIsNone(self.store.meta("pending"))
        self.assertEqual(self.store.q("SELECT * FROM child"), [])
        self.store.set_meta("next", "committed")
        self.assertEqual(self.store.meta("next"), "committed")

    def test_sqlite_automatic_rollback_preserves_original_error(self):
        self.store.set_meta("existing", "original")
        with self.assertRaisesRegex(sqlite3.IntegrityError, "UNIQUE"):
            with self.store.tx() as db:
                db.execute("INSERT INTO meta(k,v) VALUES('pending','should roll back')")
                db.execute("INSERT OR ROLLBACK INTO meta(k,v) VALUES('existing','duplicate')")

        self.assertFalse(self.store.db.in_transaction)
        self.assertIsNone(self.store.meta("pending"))
        self.assertEqual(self.store.meta("existing"), "original")
        self.store.set_meta("next", "committed")
        self.assertEqual(self.store.meta("next"), "committed")


    def test_seen_deduplicates_only_same_sender_and_message(self):
        with self.store.tx() as db:
            self.assertTrue(self.store.mark_seen("phone-a", "receipt", db))
            self.assertFalse(self.store.mark_seen("phone-a", "receipt", db))
            self.assertTrue(self.store.mark_seen("phone-b", "receipt", db))
        self.assertEqual(self.store.one("SELECT COUNT(*) FROM seen")[0], 2)

    def test_seen_integrity_error_is_not_reported_as_a_duplicate(self):
        with self.assertRaisesRegex(sqlite3.IntegrityError, "NOT NULL"):
            with self.store.tx() as db:
                self.assertTrue(self.store.mark_seen("phone-a", "receipt", db))
                self.store.mark_seen("phone-a", None, db)
        self.assertEqual(self.store.one("SELECT COUNT(*) FROM seen")[0], 0)
        with self.store.tx() as db:
            self.assertTrue(self.store.mark_seen("phone-a", "receipt", db))


if __name__ == "__main__":
    unittest.main()
