"""Single-owner synthetic CPU exercise. Driven only by the coordinator tick."""
import json
import os
import re
import sqlite3
import threading
from contextlib import closing

from .protocol import ProtocolError


def unique(items):
    if len(dict(items)) != len(items):
        raise ValueError("duplicate key")
    return dict(items)


class TrainingDemo:
    STEPS = 30

    def __init__(self, directory, owner, clock):
        if not re.fullmatch(r"dev-[0-9a-f]{12}", owner):
            raise ValueError("expected a paired device ID")
        self.owner = owner
        self.clock = clock
        self.lock = threading.Lock()
        self.path = os.path.join(directory, "training-demo.sqlite3")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS runs (
                id TEXT PRIMARY KEY, owner TEXT, stage TEXT, rev INTEGER,
                done INTEGER, weight REAL, updated INTEGER)""")
            db.execute("UPDATE runs SET stage='failed', rev=rev+1, updated=? WHERE stage IN ('queued','running')",
                       (clock(),))
        self.busy = False

    def _reply(self, row):
        now = self.clock()
        out = dict(version=1, configured=True, receipt=None, read_ms=now)
        if not row:
            return dict(out, reason="no_receipt_yet")
        run, owner, stage, rev, done, _, updated = row
        progress = None if stage == "queued" else dict(done=done, total=self.STEPS)
        return dict(out, updated_ms=updated, receipt=dict(version=1, synthetic=True, run_id=run,
                    revision=rev, stage=stage, progress=progress))

    def request(self, device, raw=None):
        if device != self.owner:
            raise ProtocolError("unauthorized", "demo unavailable")
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            current = db.execute("SELECT * FROM runs WHERE owner=? ORDER BY rowid DESC LIMIT 1",
                                 (device,)).fetchone()
            if raw is None:
                return self._reply(current)
            body = json.loads(raw.decode("utf-8"), object_pairs_hook=unique)
            if (type(body) is not dict or set(body) != {"action", "run_id"}
                    or body["action"] not in ("start", "cancel") or type(body["run_id"]) is not str
                    or not re.fullmatch(r"synthetic-demo[a-f0-9]{28}", body["run_id"])):
                raise ProtocolError("bad_request", "invalid demo command")
            run = body["run_id"]
            if current and current[0] == run:
                if body["action"] == "cancel" and current[2] in ("queued", "running"):
                    db.execute("UPDATE runs SET stage='cancelled', rev=rev+1, updated=? WHERE id=?",
                               (self.clock(), run))
                    db.commit()
                    self.busy = False
            elif (body["action"] != "start" or self.busy
                  or db.execute("SELECT 1 FROM runs WHERE id=?", (run,)).fetchone()):
                raise ProtocolError("stale_attempt", "check current run")
            else:
                if db.execute("SELECT count(*) FROM runs").fetchone()[0] >= 1000:
                    raise ProtocolError("quota_exceeded", "demo registry full")
                db.execute("INSERT INTO runs VALUES (?,?,'queued',1,0,0,?)", (run, device, self.clock()))
                db.commit()
                self.busy = True
            return self._reply(db.execute("SELECT * FROM runs WHERE id=?", (run,)).fetchone())

    def tick(self):
        if not self.busy:
            return
        with self.lock, closing(sqlite3.connect(self.path)) as db, db:
            row = db.execute("SELECT id, done, weight FROM runs WHERE owner=? AND stage IN ('queued','running')",
                             (self.owner,)).fetchone()
            if not row:
                self.busy = False
                return
            run, done, weight = row
            # Fit y = 2x on a fixed synthetic batch. No dataset, network or shell inputs.
            for i in range(1, 33):
                x = i / 32
                weight -= 0.02 * (weight * x - 2 * x) * x
            done += 1
            stage = "completed" if done == self.STEPS else "running"
            db.execute("UPDATE runs SET stage=?, done=?, weight=?, rev=rev+1, updated=? WHERE id=?",
                       (stage, done, weight, self.clock(), run))
            db.commit()
            self.busy = stage == "running"
