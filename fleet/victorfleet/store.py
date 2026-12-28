"""The single authoritative persistent store (SQLite, WAL, synchronous=FULL).

Only the coordinator process opens it for writing. All mutations happen in transactions so that
restart at any point leaves a consistent state; leases, attempts and fences are persisted.
"""
import hashlib, json, os, secrets, sqlite3, threading, time
from contextlib import contextmanager

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS devices(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, pubkey_pem TEXT NOT NULL, key_fpr TEXT NOT NULL,
  token_hash TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'paired',      -- paired | revoked
  enabled INTEGER NOT NULL DEFAULT 1, paused INTEGER NOT NULL DEFAULT 0,
  created_ms INTEGER NOT NULL, last_seen_ms INTEGER, caps_json TEXT, caps_ms INTEGER,
  device_state_json TEXT, cred_version INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS pairings(secret_hash TEXT PRIMARY KEY, expires_ms INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0, label TEXT);
CREATE TABLE IF NOT EXISTS plans(id TEXT PRIMARY KEY, title TEXT, state TEXT NOT NULL, created_ms INTEGER NOT NULL, approved_ms INTEGER, spec_json TEXT);
CREATE TABLE IF NOT EXISTS jobs(
  id TEXT PRIMARY KEY, plan_id TEXT, op TEXT NOT NULL, args_json TEXT NOT NULL, priority INTEGER NOT NULL DEFAULT 5,
  deadline_ms INTEGER, state TEXT NOT NULL, deps_json TEXT NOT NULL DEFAULT '[]', inputs_json TEXT NOT NULL DEFAULT '[]',
  device_pin TEXT, requires_root INTEGER NOT NULL DEFAULT 0, ui_exclusive INTEGER NOT NULL DEFAULT 0,
  idempotent INTEGER NOT NULL DEFAULT 0, max_attempts INTEGER NOT NULL DEFAULT 1, attempts INTEGER NOT NULL DEFAULT 0,
  min_battery INTEGER NOT NULL DEFAULT 0, min_free_bytes INTEGER NOT NULL DEFAULT 0,
  result_json TEXT, error_json TEXT, note TEXT, cancel_requested INTEGER NOT NULL DEFAULT 0,
  coordinator_local INTEGER NOT NULL DEFAULT 0, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS jobs_state ON jobs(state);
CREATE TABLE IF NOT EXISTS proposal_clients(
  id TEXT PRIMARY KEY, name TEXT NOT NULL, project TEXT NOT NULL, ops_json TEXT NOT NULL,
  token_hash TEXT NOT NULL UNIQUE, created_ms INTEGER NOT NULL, revoked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS client_submissions(
  client_id TEXT NOT NULL REFERENCES proposal_clients(id), request_id TEXT NOT NULL,
  request_hash TEXT NOT NULL, plan_id TEXT NOT NULL UNIQUE REFERENCES plans(id),
  PRIMARY KEY(client_id, request_id));
CREATE TABLE IF NOT EXISTS attempts(
  job_id TEXT NOT NULL, n INTEGER NOT NULL, device_id TEXT NOT NULL, state TEXT NOT NULL,
  lease_expires_ms INTEGER, started_ms INTEGER NOT NULL, finished_ms INTEGER, progress REAL, note TEXT,
  PRIMARY KEY(job_id, n));
CREATE TABLE IF NOT EXISTS artifacts(
  id TEXT PRIMARY KEY, job_id TEXT NOT NULL, attempt INTEGER NOT NULL, device_id TEXT, name TEXT NOT NULL,
  size INTEGER NOT NULL, sha256 TEXT NOT NULL, rel_path TEXT NOT NULL, created_ms INTEGER NOT NULL, owner_job_final INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS outbox(seq INTEGER PRIMARY KEY AUTOINCREMENT, device_id TEXT NOT NULL, msg_id TEXT NOT NULL UNIQUE,
  body TEXT NOT NULL, created_ms INTEGER NOT NULL, delivered_ms INTEGER, acked INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS seen(msg_id TEXT NOT NULL, sender TEXT NOT NULL, at_ms INTEGER NOT NULL, PRIMARY KEY(sender, msg_id));
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL, level TEXT NOT NULL, kind TEXT NOT NULL, job_id TEXT, device_id TEXT, detail TEXT);
"""
SEEN_RETENTION_MS = 7 * 24 * 3600 * 1000
# Acknowledged coordinator outbox rows are kept as long as the dedup records, then deleted.
OUTBOX_ACKED_RETENTION_MS = SEEN_RETENTION_MS
# The admin UI only reads the latest 200 events; keep a bounded history.
EVENT_RETENTION_ROWS = 100000


def sha256_hex(s):
    return hashlib.sha256(s.encode() if isinstance(s, str) else s).hexdigest()


class Store:
    def __init__(self, directory):
        self.dir = directory
        os.makedirs(directory, mode=0o700, exist_ok=True)
        os.makedirs(os.path.join(directory, "artifacts"), mode=0o700, exist_ok=True)
        self.path = os.path.join(directory, "fleet.db")
        self._lock = threading.RLock()
        self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None, timeout=30)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=FULL")
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(SCHEMA)
        self._add_column("devices", "model_link_json", "TEXT")
        self._add_column("devices", "health_opt_in", "INTEGER NOT NULL DEFAULT 0")
        self._add_column("devices", "health_summary_json", "TEXT")
        self._add_column("devices", "health_cached_ms", "INTEGER")
        os.chmod(self.path, 0o600)

    @contextmanager
    def tx(self):
        with self._lock:
            self.db.execute("BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.execute("COMMIT")
            except BaseException:
                # A failed COMMIT may leave the transaction open; some
                # statement errors instead roll it back inside SQLite.
                if self.db.in_transaction:
                    self.db.execute("ROLLBACK")
                raise

    def q(self, sql, args=()):
        with self._lock:
            return self.db.execute(sql, args).fetchall()

    def one(self, sql, args=()):
        with self._lock:
            return self.db.execute(sql, args).fetchone()

    def latest_attempt(self, job_id):
        """The most recent durable fence; jobs.attempts is a retry-budget counter."""
        return self.one("SELECT * FROM attempts WHERE job_id=? ORDER BY n DESC LIMIT 1", (job_id,))

    def close(self):
        with self._lock:
            self.db.close()

    def _add_column(self, table, name, decl):
        have = {row["name"] for row in self.db.execute("PRAGMA table_info(%s)" % table)}
        if name not in have:
            self.db.execute("ALTER TABLE %s ADD COLUMN %s %s" % (table, name, decl))

    # --- meta / events ---
    def meta(self, k, default=None):
        r = self.one("SELECT v FROM meta WHERE k=?", (k,))
        return r["v"] if r else default

    def set_meta(self, k, v):
        with self.tx() as db:
            db.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v", (k, str(v)))

    def event(self, kind, level="info", job_id=None, device_id=None, detail=None, db=None):
        d = db or self.db
        d.execute("INSERT INTO events(at_ms,level,kind,job_id,device_id,detail) VALUES(?,?,?,?,?,?)",
                  (int(time.time() * 1000), level, kind, job_id, device_id, detail))

    # --- pairing / devices ---
    def create_pairing(self, ttl_s=600, label=None):
        secret = secrets.token_urlsafe(24)
        with self.tx() as db:
            db.execute("INSERT INTO pairings(secret_hash,expires_ms,label) VALUES(?,?,?)",
                       (sha256_hex(secret), int((time.time() + ttl_s) * 1000), label))
            self.event("pairing_created", db=db)
        return secret

    def consume_pairing(self, secret, db):
        """Single-use: atomically mark used if present, unexpired and unused."""
        h = sha256_hex(secret)
        cur = db.execute("UPDATE pairings SET used=1 WHERE secret_hash=? AND used=0 AND expires_ms>?",
                         (h, int(time.time() * 1000)))
        return cur.rowcount == 1

    def new_credential(self):
        tok = secrets.token_urlsafe(32)
        return tok, sha256_hex(tok)

    def device_by_token(self, token):
        return self.one("SELECT * FROM devices WHERE token_hash=?", (sha256_hex(token),))

    def prune_seen(self):
        """Hourly retention. Never deletes an outbox row that has not been acknowledged."""
        now = int(time.time() * 1000)
        with self.tx() as db:
            db.execute("DELETE FROM seen WHERE at_ms<?", (now - SEEN_RETENTION_MS,))
            db.execute("DELETE FROM outbox WHERE acked=1 AND created_ms<?", (now - OUTBOX_ACKED_RETENTION_MS,))
            # Keep the newest EVENT_RETENTION_ROWS events by id. If fewer exist, the cutoff is the
            # smallest id and nothing is deleted. Uses the rowid index, so no full scan.
            cutoff = db.execute("SELECT id FROM events ORDER BY id DESC LIMIT 1 OFFSET ?",
                                (EVENT_RETENTION_ROWS - 1,)).fetchone()
            if cutoff is not None:
                db.execute("DELETE FROM events WHERE id<?", (cutoff["id"],))

    def mark_seen(self, sender, msg_id, db):
        """Return False only if this sender/message pair is already recorded."""
        cur = db.execute(
            "INSERT INTO seen(msg_id,sender,at_ms) VALUES(?,?,?) "
            "ON CONFLICT(sender,msg_id) DO NOTHING",
            (msg_id, sender, int(time.time() * 1000)),
        )
        return cur.rowcount == 1

    # --- optional fleet health cache / owner placement pin ---
    def cache_device_health(self, device_id, summary, now_ms, opt_in=True):
        with self.tx() as db:
            db.execute(
                "UPDATE devices SET health_opt_in=?, health_summary_json=?, health_cached_ms=? WHERE id=?",
                (1 if opt_in else 0, json.dumps(summary), int(now_ms), device_id),
            )

    def set_device_health_opt_in(self, device_id, opt_in):
        with self.tx() as db:
            db.execute("UPDATE devices SET health_opt_in=? WHERE id=?", (1 if opt_in else 0, device_id))

    def purge_device_health(self, device_id, opt_in=False):
        with self.tx() as db:
            db.execute(
                "UPDATE devices SET health_opt_in=?, health_summary_json=NULL, health_cached_ms=NULL WHERE id=?",
                (1 if opt_in else 0, device_id),
            )

    def placement_pin(self):
        value = self.meta("placement_pin")
        return value or None

    def set_placement_pin(self, device_id):
        if device_id:
            self.set_meta("placement_pin", device_id)
        else:
            with self.tx() as db:
                db.execute("DELETE FROM meta WHERE k=?", ("placement_pin",))
