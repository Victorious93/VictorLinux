"""Signed remote wipe of a lost phone's Island work profile (protocol 1.3). Work by Victorious.

The owner asks for it on the coordinator, through the local admin socket only (`victor-fleet wipe island DEVICE --confirm DEVICE`).
The scoped client API and the agent gateway cannot reach it.

* The `wipe_request` is signed with the coordinator's own TLS key (SHA256withECDSA over `protocol.wipe_signing_message`) and carries
  that key's DER SPKI. The phone checks the SPKI against the pin it stored at pairing, then the signature, its own device id and the
  expiry, before it does anything.
* It travels through the DURABLE outbox, unlike terminal, draft and microphone messages: a lost phone may be offline for days, and the
  request holds no secret. It is redelivered until the phone acknowledges it, and the phone de-duplicates by `wipe_id`.
* DroidCommand on the phone passes it to VictorLaunch's `island.wipe`, which erases Island only if the owner turned the remote wipe on
  there (with Allow on the phone). Nothing here can erase the personal profile or the whole phone.
* Limits: one open wipe per phone, at most `daily_limit` per phone in 24 hours, a lifetime of 1 hour to 30 days (7 days by default).
  A wipe the phone has not picked up yet can be cancelled; one it already holds cannot.
* States: queued -> received -> wiping -> done, or refused | failed (the phone says why), expired, cancelled. A phone that reports
  wiping/done/refused/failed for a wipe the coordinator already expired is believed: its state replaces "expired".
"""
import base64, threading, time
from . import tlsutil
from .protocol import (ProtocolError, envelope, new_id, validate_wipe_request, wipe_signing_message, WIPE_FINAL, WIPE_MAX_LIFETIME_MS,
                       WIPE_SCOPES)

DEFAULTS = {"daily_limit": 3, "default_lifetime_s": 7 * 24 * 3600, "min_lifetime_s": 3600}

SCHEMA = """
CREATE TABLE IF NOT EXISTS wipe_requests(
  id TEXT PRIMARY KEY, device_id TEXT NOT NULL, scope TEXT NOT NULL, msg_id TEXT NOT NULL, state TEXT NOT NULL, detail TEXT,
  created_ms INTEGER NOT NULL, expires_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL);
"""
OPEN = ("queued", "received")
ORDER = {"queued": 0, "received": 1, "wiping": 2}


class WipeHub:
    def __init__(self, coord, store, clock=time.time, cfg=None):
        self.coord, self.store, self.clock = coord, store, clock
        self.cfg = dict(DEFAULTS, **(cfg or {}))
        self.lock = threading.RLock()
        self.signer = None              # (key_path, spki_der), set by FleetService; no signer, no wipe
        store.db.executescript(SCHEMA)

    def _ms(self):
        return int(self.clock() * 1000)

    def _row(self, wid):
        r = self.store.one("SELECT * FROM wipe_requests WHERE id=?", (wid,))
        if not r:
            raise ProtocolError("unknown_job", "no such wipe request")
        return r

    def request(self, device_id, scope, confirm, lifetime_s=None, erase_everything=False):
        """Queue one signed wipe for a paired phone. `confirm` must repeat the device id exactly. A whole-phone wipe
        (`scope` phone, rooted phones whose owner turned it on) must also say `erase_everything`."""
        if scope not in WIPE_SCOPES:
            raise ProtocolError("bad_request", "scope must be island or phone")
        if scope == "phone" and erase_everything is not True:
            raise ProtocolError("approval_required", "a whole-phone wipe erases everything on the phone: say erase_everything to confirm")
        if confirm != device_id:
            raise ProtocolError("approval_required", "retype the device id to confirm the wipe")
        if not self.signer:
            raise ProtocolError("executor_unavailable", "the coordinator has no signing key")
        lifetime_s = int(lifetime_s or self.cfg["default_lifetime_s"])
        if not self.cfg["min_lifetime_s"] <= lifetime_s <= WIPE_MAX_LIFETIME_MS // 1000:
            raise ProtocolError("bad_request", "a wipe request lasts from 1 hour to 30 days")
        dev = self.store.one("SELECT * FROM devices WHERE id=?", (device_id,))
        if not dev or dev["state"] != "paired":
            raise ProtocolError("unknown_job", "target is not a paired device")
        with self.lock:
            self.tick()
            now = self._ms()
            if self.store.one("SELECT id FROM wipe_requests WHERE device_id=? AND state IN ('queued','received')", (device_id,)):
                raise ProtocolError("device_busy", "a wipe for this phone is already waiting")
            n = self.store.one("SELECT COUNT(*) AS n FROM wipe_requests WHERE device_id=? AND created_ms>?", (device_id, now - 86_400_000))["n"]
            if n >= self.cfg["daily_limit"]:
                raise ProtocolError("quota_exceeded", f"at most {self.cfg['daily_limit']} wipe requests per phone in 24 hours")
            key_path, spki = self.signer
            wid = "wipe-" + new_id()[:20]
            expires = now + lifetime_s * 1000
            payload = {"wipe_id": wid, "scope": scope, "issued_ms": now, "expires_ms": expires,
                       "coordinator_key": base64.b64encode(spki).decode(),
                       "signature": tlsutil.sign_ecdsa(
                           key_path, wipe_signing_message(wid, device_id, scope, now, expires))}
            validate_wipe_request(payload)
            msg = envelope("wipe_request", "coordinator", device_id, payload)
            with self.store.tx() as db:
                db.execute("INSERT INTO wipe_requests(id,device_id,scope,msg_id,state,created_ms,expires_ms,updated_ms) VALUES(?,?,?,?,?,?,?,?)",
                           (wid, device_id, scope, msg["msg_id"], "queued", now, expires, now))
                self.coord.enqueue(device_id, msg, db)
                self.store.event("wipe_requested", "warn", device_id=device_id, detail=f"{wid} {scope}", db=db)
        return self.get(wid)

    def cancel(self, wid):
        with self.lock:
            r = self._row(wid)
            if r["state"] != "queued":
                raise ProtocolError("bad_request", f"the wipe is {r['state']}; it can be cancelled only before the phone picks it up")
            o = self.store.one("SELECT delivered_ms FROM outbox WHERE msg_id=?", (r["msg_id"],))
            if o and o["delivered_ms"]:
                raise ProtocolError("bad_request", "the phone may already have this wipe; it can't be cancelled now")
            with self.store.tx() as db:
                db.execute("UPDATE outbox SET acked=1 WHERE msg_id=?", (r["msg_id"],))
                db.execute("UPDATE wipe_requests SET state='cancelled', updated_ms=? WHERE id=?", (self._ms(), wid))
                self.store.event("wipe_cancelled", device_id=r["device_id"], detail=wid, db=db)
        return self.get(wid)

    def on_status(self, dev, p):
        with self.lock:
            r = self._row(p["wipe_id"])
            if r["device_id"] != dev["id"]:
                raise ProtocolError("unauthorized", "that wipe belongs to another device")
            st = p["state"]
            # The coordinator may have expired a wipe the phone had already been handed (it was delivered but not yet acked, or
            # acked as received) or accepted just before its own clock said expired. What the phone reports it did then is the
            # truth, so a later wiping/done/refused/failed replaces "expired" instead of being dropped. A late "received" says
            # nothing new and would only be expired again, so it stays an event.
            if r["state"] == "expired" and st != "received":
                with self.store.tx() as db:
                    db.execute("UPDATE wipe_requests SET state=?, detail=?, updated_ms=? WHERE id=?",
                               (st, (p.get("detail") or "")[:200] or None, self._ms(), r["id"]))
                    self.store.event("wipe_" + st + "_after_expiry", "warn", device_id=dev["id"], detail=r["id"], db=db)
                return
            if r["state"] in WIPE_FINAL or ORDER.get(st, 9) < ORDER.get(r["state"], 0):
                if st != r["state"]:
                    self.store.event("wipe_conflicting_status_ignored", "warn", device_id=dev["id"], detail=f"{r['id']} {r['state']}->{st}")
                return
            with self.store.tx() as db:
                db.execute("UPDATE wipe_requests SET state=?, detail=?, updated_ms=? WHERE id=?",
                           (st, (p.get("detail") or "")[:200] or None, self._ms(), r["id"]))
                self.store.event("wipe_" + st, "warn", device_id=dev["id"], detail=r["id"], db=db)

    def tick(self):
        """A wipe the phone never picked up stops being delivered once it expires."""
        now = self._ms()
        with self.lock, self.store.tx() as db:
            for r in db.execute("SELECT id, msg_id FROM wipe_requests WHERE state IN ('queued','received') AND expires_ms<?", (now,)).fetchall():
                db.execute("UPDATE outbox SET acked=1 WHERE msg_id=?", (r["msg_id"],))
                db.execute("UPDATE wipe_requests SET state='expired', updated_ms=? WHERE id=?", (now, r["id"]))

    def list(self, limit=50):
        self.tick()
        return [dict(r) for r in self.store.q("SELECT * FROM wipe_requests ORDER BY created_ms DESC LIMIT ?", (limit,))]

    def get(self, wid):
        self.tick()
        return dict(self._row(wid))
