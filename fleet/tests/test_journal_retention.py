"""Coordinator and Linux worker journal hardening: retention, storage-full, lost or corrupt journal,
duplicate identities. Uses a real coordinator over TLS and real SQLite files. Nothing here is a phone."""
import http.client
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from victorfleet import linux_worker as lw
from victorfleet import store as store_mod
from victorfleet.server import FleetService
from simworker import SimWorker


def fill_to_limit(db):
    """Make the next non-trivial write fail with 'database or disk is full' (PRAGMA max_page_count)."""
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS filler(x)")
        for _ in range(200):
            db.execute("INSERT INTO filler VALUES(randomblob(3900))")
    db.commit()
    db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    pages = db.execute("PRAGMA page_count").fetchone()[0]
    db.execute(f"PRAGMA max_page_count={pages + 1}")
    for size in (3900, 1000, 200, 20, 1):
        while True:
            try:
                with db:
                    db.execute("INSERT INTO filler VALUES(randomblob(?))", (size,))
            except sqlite3.Error:
                break


def clear_limit(db):
    db.execute("PRAGMA max_page_count=4294967294")
    with db:
        db.execute("DROP TABLE IF EXISTS filler")


class RetentionTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.s = store_mod.Store(tmp.name)
        self.addCleanup(self.s.close)

    def test_prune_deletes_old_acked_outbox_keeps_unacked_and_caps_events(self):
        now = int(time.time() * 1000)
        old = now - store_mod.SEEN_RETENTION_MS - 1000
        rows = {"old-acked": (1, old), "old-unacked": (0, old), "new-acked": (1, now), "new-unacked": (0, now)}
        with self.s.tx() as db:
            for msg_id, (acked, created) in rows.items():
                db.execute("INSERT INTO outbox(device_id,msg_id,body,created_ms,acked) VALUES('dev-1',?,'{}',?,?)",
                           (msg_id, created, acked))
            db.execute("INSERT INTO seen VALUES('old','dev-1',?)", (old,))
            db.execute("INSERT INTO seen VALUES('new','dev-1',?)", (now,))
            for i in range(10):
                db.execute("INSERT INTO events(at_ms,level,kind) VALUES(?,'info',?)", (now, f"e{i}"))
        with patch.object(store_mod, "EVENT_RETENTION_ROWS", 4):
            self.s.prune_seen()
        left = {r["msg_id"] for r in self.s.q("SELECT msg_id FROM outbox")}
        self.assertEqual(left, {"old-unacked", "new-acked", "new-unacked"})
        self.assertEqual([r["msg_id"] for r in self.s.q("SELECT msg_id FROM seen")], ["new"])
        self.assertEqual([r["kind"] for r in self.s.q("SELECT kind FROM events ORDER BY id")], ["e6", "e7", "e8", "e9"])
        self.assertEqual(self.s.db.execute("PRAGMA journal_mode").fetchone()[0], "wal")
        self.assertEqual(self.s.db.execute("PRAGMA synchronous").fetchone()[0], 2)   # FULL

    def test_event_cap_below_limit_deletes_nothing(self):
        with self.s.tx() as db:
            for i in range(3):
                db.execute("INSERT INTO events(at_ms,level,kind) VALUES(0,'info',?)", (f"e{i}",))
        with patch.object(store_mod, "EVENT_RETENTION_ROWS", 4):
            self.s.prune_seen()
        self.assertEqual(self.s.one("SELECT COUNT(*) c FROM events")["c"], 3)

    def test_default_event_cap_is_100000(self):
        self.assertEqual(store_mod.EVENT_RETENTION_ROWS, 100000)
        self.assertEqual(store_mod.OUTBOX_ACKED_RETENTION_MS, 7 * 24 * 3600 * 1000)

    def test_prune_still_runs_when_the_database_is_full_and_frees_the_rows(self):
        # Deletes only free pages, so retention must not need new space: a full database can still shrink.
        now = int(time.time() * 1000)
        old = now - store_mod.SEEN_RETENTION_MS - 1000
        with self.s.tx() as db:
            db.execute("INSERT INTO outbox(device_id,msg_id,body,created_ms,acked) VALUES('dev-1','old-acked','{}',?,1)", (old,))
            db.execute("INSERT INTO outbox(device_id,msg_id,body,created_ms,acked) VALUES('dev-1','old-unacked','{}',?,0)", (old,))
            db.execute("INSERT INTO seen VALUES('old','dev-1',?)", (old,))
            for i in range(10):
                db.execute("INSERT INTO events(at_ms,level,kind) VALUES(?,'info',?)", (now, f"e{i}"))
        fill_to_limit(self.s.db)
        self.addCleanup(clear_limit, self.s.db)
        with self.assertRaisesRegex(sqlite3.OperationalError, "full"):
            with self.s.tx() as db:      # proves the database really is full for new rows
                db.execute("INSERT INTO filler VALUES(randomblob(3900))")
        with patch.object(store_mod, "EVENT_RETENTION_ROWS", 4):
            self.s.prune_seen()          # must not raise
        self.assertEqual([r["msg_id"] for r in self.s.q("SELECT msg_id FROM outbox")], ["old-unacked"])
        self.assertEqual(self.s.one("SELECT COUNT(*) c FROM seen")["c"], 0)
        self.assertEqual(self.s.one("SELECT COUNT(*) c FROM events")["c"], 4)

class CoordinatorStorageFullTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False}).start()
        self.addCleanup(lambda: self.svc.stop())

    def running_job(self):
        w = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, "w")
        self.assertEqual(w.enroll(self.svc.pairing_payload()["pairing_secret"])[0], 200)
        w.hello()
        pid = self.svc.coord.submit_plan({"jobs": [{"key": "a", "op": "hash_files", "device": w.device_id}]})
        self.svc.coord.tick()
        w.exchange()
        a = w.take("assignment")[0]["payload"]
        w.exchange([w.msg("ack", {"job_id": a["job_id"], "attempt": a["attempt"]})])
        self.assertEqual(self.svc.store.one("SELECT state FROM jobs WHERE id=?", (a["job_id"],))["state"], "running")
        m = w.msg("complete", {"job_id": a["job_id"], "attempt": a["attempt"], "result": {"blob": "q" * 200000}})
        return w, a["job_id"], m

    def job(self, jid):
        return dict(self.svc.store.one("SELECT state,attempts,result_json FROM jobs WHERE id=?", (jid,)))

    def test_storage_full_does_not_swallow_completion_and_retry_applies_it_once(self):
        w, jid, m = self.running_job()
        fill_to_limit(self.svc.store.db)
        with self.assertRaises((http.client.HTTPException, OSError)):
            w.exchange([m])                                   # no success response while storage is full
        self.assertEqual(self.job(jid)["state"], "running")
        self.assertIsNone(self.job(jid)["result_json"])
        self.assertEqual(self.svc.store.one("SELECT COUNT(*) c FROM seen WHERE msg_id=?", (m["msg_id"],))["c"], 0)
        clear_limit(self.svc.store.db)
        st, body = w.exchange([m])
        self.assertEqual(st, 200)
        self.assertTrue(body["results"][0]["ok"])
        self.assertFalse(body["results"][0].get("duplicate"))
        self.assertEqual(self.job(jid)["state"], "succeeded")
        self.assertEqual(json.loads(self.job(jid)["result_json"]), {"blob": "q" * 200000})
        st, body = w.exchange([m])                            # a further resend is a normal duplicate
        self.assertTrue(body["results"][0].get("duplicate"))
        self.assertEqual([(r["n"], r["state"]) for r in self.svc.store.q("SELECT n,state FROM attempts")], [(1, "done")])

    def test_storage_full_then_coordinator_restart_keeps_completion_retryable(self):
        w, jid, m = self.running_job()
        fill_to_limit(self.svc.store.db)
        with self.assertRaises((http.client.HTTPException, OSError)):
            w.exchange([m])
        self.svc.stop()
        self.svc = FleetService(self.dir, {"port": 0, "plan_approval": False}).start()
        w.port = self.svc.port
        self.assertEqual(self.svc.store.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(self.job(jid)["state"], "running")
        clear_limit(self.svc.store.db)
        st, body = w.exchange([m])
        self.assertEqual(st, 200)
        self.assertFalse(body["results"][0].get("duplicate"))
        self.assertEqual(self.job(jid)["state"], "succeeded")
        self.assertEqual(self.job(jid)["attempts"], 1)

    def test_transaction_reports_disk_full_not_rollback_error(self):
        fill_to_limit(self.svc.store.db)
        with self.assertRaisesRegex(sqlite3.OperationalError, "database or disk is full"):
            with self.svc.store.tx() as db:
                db.execute("INSERT INTO filler VALUES(randomblob(200000))")
        clear_limit(self.svc.store.db)


class LinuxWorkerJournalFailureTests(unittest.TestCase):
    def setUp(self):
        old = os.umask(0o077)
        self.addCleanup(os.umask, old)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.svc = FleetService(str(self.root / "server"), {"port": 0, "plan_approval": True}).start()
        self.addCleanup(self.svc.stop)
        self.url = f"https://127.0.0.1:{self.svc.port}"
        self.journals = []
        self.addCleanup(lambda: [j.close() for j in self.journals])

    def journal(self, path):
        j = lw.Journal(path)
        self.journals.append(j)
        return j

    def close(self, j):
        self.journals.remove(j)
        j.close()

    def enrolled(self, name="w"):
        j = self.journal(self.root / name)
        did = lw.enroll(j, self.url, self.svc.fingerprint, name, self.svc.pairing_payload()["pairing_secret"])
        return j, lw.Worker(j, lw.Transport(self.url, self.svc.fingerprint, j.identity()["credential"]), did)

    def plan(self, did):
        return self.svc.coord.submit_plan({"jobs": [{"key": "hash", "op": "linux.hash_text",
                                                     "args": {"text": "y" * 16000}, "device": did}]}, auto_approve=True)

    def job(self, pid):
        return dict(self.svc.store.one("SELECT state,attempts FROM jobs WHERE id=?", (pid + ".hash",)))

    def counter(self):
        calls, real = [], lw.execute

        def counting(p, ws=None):
            calls.append(p.get("job_id"))
            return real(p, ws)
        return calls, patch.object(lw, "execute", side_effect=counting)

    # ---- storage full ----
    def test_worker_storage_full_while_saving_result_fails_closed_and_only_repeats_a_read(self):
        j, w = self.enrolled()
        w.cycle()
        pid = self.plan(w.device)
        w.cycle()
        with j.db:   # coordinator accepted the ACK: attempt is ready to execute
            j.db.execute("UPDATE attempts SET status='ready'")
            j.db.execute("DELETE FROM outgoing")
        fill_to_limit(j.db)
        calls, p = self.counter()
        with p:
            with self.assertRaisesRegex(sqlite3.OperationalError, "database or disk is full"):
                w.cycle()
        self.assertEqual([tuple(r) for r in j.db.execute("SELECT status FROM attempts")], [("ready",)])
        self.assertEqual(j.db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0], 0)
        self.assertEqual(self.job(pid)["state"], "assigned")
        clear_limit(j.db)
        with p:
            for _ in range(3):
                w.cycle()
        self.assertEqual(self.job(pid), {"state": "succeeded", "attempts": 1})
        self.assertEqual([tuple(r) for r in j.db.execute("SELECT status FROM attempts")], [("done",)])
        # The read-only operation ran twice: once before the failed save, once after. Linux worker ops are read-only.
        self.assertEqual(len(calls), 2)

    # ---- lost or corrupt journal ----
    def test_corrupt_or_truncated_journal_is_refused(self):
        d = self.root / "garbage"; d.mkdir(mode=0o700)
        (d / "worker.db").write_bytes(b"not a sqlite database " * 20)
        with self.assertRaisesRegex(sqlite3.DatabaseError, "not a database"):
            lw.Journal(d)
        j, w = self.enrolled("trunc")
        with j.db:
            j.db.executemany("INSERT INTO attempts VALUES(?,?,?,?)", [(f"job{i}", 1, "done", "{}") for i in range(500)])
        j.db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        path = j.path
        self.close(j)
        data = (path / "worker.db").read_bytes()
        (path / "worker.db").write_bytes(data[:len(data) // 2])
        with self.assertRaisesRegex(sqlite3.DatabaseError, "malformed"):
            lw.Journal(path)

    def test_deleted_journal_starts_clean_without_identity_so_run_refuses(self):
        j, w = self.enrolled()
        w.cycle()
        pid = self.plan(w.device)
        calls, p = self.counter()
        with p:
            for _ in range(4):
                w.cycle()
        self.assertEqual(self.job(pid)["state"], "succeeded")
        path = j.path
        self.close(j)
        for n in ("worker.db", "worker.db-wal", "worker.db-shm"):
            if (path / n).exists():
                (path / n).unlink()
        fresh = self.journal(path)
        self.assertEqual(fresh.identity(), {})            # no credential: `run` exits with "Enroll a non-revoked worker first"
        self.assertEqual(fresh.db.execute("SELECT COUNT(*) FROM attempts").fetchone()[0], 0)
        # Re-enrolling the same key creates a NEW device id; the finished job stays finished and is not re-run.
        new_id = lw.enroll(fresh, self.url, self.svc.fingerprint, "again", self.svc.pairing_payload()["pairing_secret"])
        self.assertNotEqual(new_id, w.device)
        w2 = lw.Worker(fresh, lw.Transport(self.url, self.svc.fingerprint, fresh.identity()["credential"]), new_id)
        with p:
            for _ in range(3):
                w2.cycle()
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.job(pid), {"state": "succeeded", "attempts": 1})

    def test_linux_worker_operations_are_read_only(self):
        self.assertEqual(lw.OPS, ("linux.hardware", "linux.hash_text", "linux.hash_file"))
        for op in ("shell.oneshot", "terminal_open", "linux.write_file"):
            with self.assertRaises(lw.WorkerError):
                lw.execute({"op": op, "args": {}})

    # ---- duplicate identities ----
    def test_same_public_key_can_enroll_twice_and_revoking_one_id_leaves_the_other(self):
        a = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, "a")
        self.assertEqual(a.enroll(self.svc.pairing_payload()["pairing_secret"])[0], 200)
        b = SimWorker("127.0.0.1", self.svc.port, self.svc.fingerprint, "b")
        b.tmp, b.pub = a.tmp, a.pub                         # same device key, second owner pairing secret
        self.assertEqual(b.enroll(self.svc.pairing_payload()["pairing_secret"])[0], 200)
        self.assertNotEqual(a.device_id, b.device_id)
        fprs = [r["key_fpr"] for r in self.svc.store.q("SELECT key_fpr FROM devices ORDER BY created_ms")]
        self.assertEqual(len(fprs), 2)
        self.assertEqual(fprs[0], fprs[1])                  # actual behavior: no key_fpr uniqueness check
        self.svc.coord.revoke_device(a.device_id)
        self.assertEqual(a.exchange()[0], 401)
        self.assertEqual(b.exchange()[0], 200)

    def test_copied_identity_directory_runs_same_attempt_in_two_processes(self):
        j, w = self.enrolled()
        w.cycle()
        try:
            lw.Journal(j.path)
            self.fail("second open of the same directory should be refused by the lock")
        except BlockingIOError:
            pass
        shutil.copytree(j.path, self.root / "copy")
        k = self.journal(self.root / "copy")               # actual behavior: a copy is not locked out
        self.assertEqual(k.identity()["device_id"], w.device)
        w2 = lw.Worker(k, lw.Transport(self.url, self.svc.fingerprint, k.identity()["credential"]), w.device)
        pid = self.plan(w.device)
        calls, p = self.counter()
        with p:
            for _ in range(4):
                w.cycle()
                w2.cycle()
        self.assertEqual(len(calls), 2)                    # both copies executed the read-only attempt
        self.assertEqual(self.job(pid), {"state": "succeeded", "attempts": 1})


if __name__ == "__main__":
    unittest.main()
