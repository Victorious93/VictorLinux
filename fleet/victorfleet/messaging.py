"""Desktop-prepared SMS / email drafts handed to VictorSMS on a paired phone for owner review.

Rules (protocol 1.1):

* The coordinator *hands over a draft*. It never sends anything and holds no mail or SMS credentials: the phone chooses the
  sending identity, shows recipients, identity and body, and only the owner's Send action there can submit it.
* Delivery is ephemeral (`Coordinator.enqueue_ephemeral`): at most one delivery attempt per `deliver`, never redelivered from a
  durable queue. A retry re-offers the SAME draft_id and content hash; the phone de-duplicates by draft_id, so a retry can
  only ever re-show a draft, never submit it or create a second one. If the original offer is still queued for that phone,
  retry leaves it untouched rather than adding another offer. Handoff rechecks the device and channel's reported readiness; a blocked
  offer is dropped, not replayed automatically if permission later returns. The phone still checks its own permission and review.
* Message bodies, subjects, recipients and attachments live in memory only (until a final state or the original expiry) and are never
  written to the database, events or logs. The database keeps metadata: id, device, channel, recipient count, hash, state.
* States: pending (created, not yet confirmed received) -> received -> declined | submitted | failed. `unknown` means the
  coordinator cannot tell (never acknowledged, or no outcome in the allowed time); the owner checks the phone.
"""
import hmac, threading, time
from .protocol import (ProtocolError, envelope, new_id, validate_draft, draft_content_hash, DRAFT_FINAL)

DEFAULTS = {"ack_timeout_s": 90, "decision_ttl_s": 24 * 3600, "max_open": 20}

PHONE_FAILURE_DETAIL = "the phone reported a draft failure"
LOCAL_DETAILS = frozenset((
    "coordinator restarted; check the phone",
    "re-offered",
    "the phone never confirmed receipt",
    "no decision reported within the allowed time",
))

SCHEMA = """
CREATE TABLE IF NOT EXISTS drafts(
  id TEXT PRIMARY KEY, device_id TEXT NOT NULL, channel TEXT NOT NULL, content_hash TEXT NOT NULL, recipients INTEGER NOT NULL,
  state TEXT NOT NULL, detail TEXT, created_ms INTEGER NOT NULL, delivered_ms INTEGER, updated_ms INTEGER NOT NULL, deliveries INTEGER NOT NULL DEFAULT 0);
"""


class DraftHub:
    def __init__(self, coord, store, clock=time.time, cfg=None):
        self.coord, self.store, self.clock = coord, store, clock
        self.cfg = dict(DEFAULTS, **(cfg or {}))
        self.content = {}             # draft_id -> (channel, fields)   (memory only)
        self.lock = threading.RLock()
        store.db.executescript(SCHEMA)
        # after a coordinator restart nothing in memory remains: drafts that were not final cannot be retried and are 'unknown'
        with store.tx() as db:
            db.execute("UPDATE drafts SET state='unknown', detail='coordinator restarted; check the phone', updated_ms=? "
                       "WHERE state IN ('pending','received')", (int(clock() * 1000),))

    def _ms(self):
        return int(self.clock() * 1000)

    def _expires_ms(self, row):
        return row["created_ms"] + self.cfg["decision_ttl_s"] * 1000

    def _require_unexpired(self, row):
        expires_ms = self._expires_ms(row)
        if self._ms() >= expires_ms:
            with self.lock:
                self.content.pop(row["id"], None)
            raise ProtocolError("bad_request", "draft content expired; create a new draft")
        return expires_ms

    def _row(self, did):
        r = self.store.one("SELECT * FROM drafts WHERE id=?", (did,))
        if not r:
            raise ProtocolError("unknown_job", "no such draft")
        return r

    def public(self, r):
        d = dict(r)
        # The phone protocol binds offers and receipts with this digest.
        # Desktop status does not need it.
        d.pop("content_hash", None)
        # Historical rows may contain phone-provided text. Do not expose it.
        if d["state"] == "failed":
            d["detail"] = PHONE_FAILURE_DETAIL
        elif d["detail"] not in LOCAL_DETAILS:
            d["detail"] = None
        d["can_retry"] = d["state"] in ("pending", "unknown") and d["id"] in self.content
        return d

    def create(self, device_id, channel, fields, origin):
        validate_draft(channel, fields)
        did = "draft-" + new_id()[:16]
        h = draft_content_hash(channel, fields)
        recipients = len(fields.get("to", [])) + len(fields.get("cc", [])) + len(fields.get("bcc", []))
        # Serialize creation with pairing cleanup so revocation cannot
        # miss a cached payload whose metadata is still being inserted.
        with self.lock:
            dev = self.store.one("SELECT * FROM devices WHERE id=?", (device_id,))
            if not dev or dev["state"] != "paired":
                raise ProtocolError("unknown_job", "target is not a paired device")
            feat = self.coord.features(dev)["messaging_" + channel]
            if feat["state"] != "ready":
                raise ProtocolError("capability_missing", f"{feat['state']}: {feat['detail']}")
            if sum(1 for r in self.store.q("SELECT id FROM drafts WHERE state IN ('pending','received')")) >= self.cfg["max_open"]:
                raise ProtocolError("quota_exceeded", "too many drafts awaiting review on phones")
            with self.store.tx() as db:
                db.execute("INSERT INTO drafts(id,device_id,channel,content_hash,recipients,state,created_ms,updated_ms) VALUES(?,?,?,?,?,?,?,?)",
                           (did, device_id, channel, h, recipients, "pending", self._ms(), self._ms()))
                self.store.event("draft_created", device_id=device_id, detail=f"{did} {channel} recipients={recipients}", db=db)
            self.content[did] = (channel, fields, origin)
            self._deliver(did)
            return self.public(self._row(did))

    def discard_for_device(self, device_id):
        """Forget cached draft bodies for a revoked pairing without altering receipts."""
        with self.lock:
            for row in self.store.q("SELECT id FROM drafts WHERE device_id=?", (device_id,)):
                self.content.pop(row["id"], None)

    def _deliver(self, did):
        r = self._row(did)
        with self.lock:
            ch = self.content.get(did)
        if not ch:
            raise ProtocolError("bad_request", "draft content is no longer held; create a new draft")
        expires_ms = self._require_unexpired(r)
        channel, fields, origin = ch
        env = envelope("draft_deliver", "coordinator", r["device_id"], {
            "draft_id": did, "channel": channel, "draft": fields, "content_hash": r["content_hash"], "origin": origin,
            "expires_ms": expires_ms})
        if not self.coord.enqueue_ephemeral(r["device_id"], env, ttl_s=self.cfg["ack_timeout_s"]):
            return  # Already queued for this phone, so this isn't another delivery.
        with self.store.tx() as db:
            db.execute("UPDATE drafts SET delivered_ms=?, deliveries=deliveries+1, updated_ms=? WHERE id=?", (self._ms(), self._ms(), did))
            self.store.event("draft_delivery_offered", device_id=r["device_id"], detail=did, db=db)

    def retry(self, did):
        """Re-offer the same id and hash only while payload and current phone permission still exist."""
        with self.lock:
            r = self._row(did)
            if r["state"] not in ("pending", "unknown"):
                raise ProtocolError("bad_request", f"draft is {r['state']}; nothing to retry")
            if did not in self.content:
                raise ProtocolError("bad_request", "draft content is no longer held; create a new draft")
            self._require_unexpired(r)
            dev = self.store.one("SELECT * FROM devices WHERE id=?", (r["device_id"],))
            if not dev or dev["state"] != "paired":
                raise ProtocolError("unknown_job", "target is not a paired device")
            feat = self.coord.features(dev)["messaging_" + r["channel"]]
            if feat["state"] != "ready":
                raise ProtocolError("capability_missing", f"{feat['state']}: {feat['detail']}")
            with self.store.tx() as db:
                changed = db.execute("UPDATE drafts SET state='pending', detail='re-offered', updated_ms=? "
                                     "WHERE id=? AND state IN ('pending','unknown')", (self._ms(), did))
                if changed.rowcount != 1:
                    raise ProtocolError("bad_request", "draft state changed; nothing to retry")
            self._deliver(did)
            return self.public(self._row(did))

    def awaiting_receipt(self, draft_id, device_id):
        """A buffered offer is useful only until the phone reports receipt or a decision."""
        return self.store.one(
            "SELECT 1 FROM drafts WHERE id=? AND device_id=? AND state='pending'",
            (draft_id, device_id),
        ) is not None

    def on_status(self, dev, p, *, message_id=None):
        new = p["state"]
        # Read the current state and record the transition in the same
        # transaction so a competing receipt cannot overwrite a final decision.
        with self.store.tx() as db:
            # Network receipts may only be marked seen with their committed decision.
            if message_id is not None and not self.store.mark_seen(dev["id"], message_id, db):
                return {"duplicate": True}
            r = db.execute("SELECT * FROM drafts WHERE id=?", (p["draft_id"],)).fetchone()
            if not r:
                raise ProtocolError("unknown_job", "no such draft")
            if r["device_id"] != dev["id"]:
                raise ProtocolError("unauthorized", "that draft belongs to another device")
            if p.get("content_hash") and not hmac.compare_digest(str(p["content_hash"]).encode(), str(r["content_hash"]).encode()):
                raise ProtocolError("bad_request", "content hash mismatch: the phone is reporting on different content")
            cur = r["state"]
            if cur in DRAFT_FINAL:
                if new != cur:
                    self.store.event("draft_conflicting_status_ignored", "warn", device_id=dev["id"],
                                     detail=f"{r['id']} {cur}->{new}", db=db)
                return
            # Wire detail remains accepted for compatibility but may contain
            # private phone content. Keep only a coordinator diagnostic.
            detail = PHONE_FAILURE_DETAIL if new == "failed" else None
            db.execute("UPDATE drafts SET state=?, detail=?, updated_ms=? WHERE id=?", (new, detail, self._ms(), r["id"]))
            self.store.event("draft_" + new, device_id=dev["id"], detail=r["id"], db=db)
        if new == "received" or new in DRAFT_FINAL:
            # Run after the receipt commits and serialize with an in-flight retry.
            with self.lock:
                if self.coord is not None:  # A store-only DraftHub has no delivery buffer.
                    self.coord.discard_ephemeral_draft(dev["id"], r["id"])
                if new in DRAFT_FINAL:
                    self.content.pop(r["id"], None)

    def tick(self):
        now = self._ms()
        with self.store.tx() as db:
            db.execute("UPDATE drafts SET state='unknown', detail='the phone never confirmed receipt', updated_ms=? "
                       "WHERE state='pending' AND delivered_ms IS NOT NULL AND delivered_ms<?", (now, now - self.cfg["ack_timeout_s"] * 1000))
            db.execute("UPDATE drafts SET state='unknown', detail='no decision reported within the allowed time', updated_ms=? "
                       "WHERE state IN ('pending','received') AND created_ms<=?",
                       (now, now - self.cfg["decision_ttl_s"] * 1000))
        with self.lock:
            live = {r["id"] for r in self.store.q(
                "SELECT id FROM drafts WHERE state IN ('pending','received','unknown') AND created_ms>?",
                (now - self.cfg["decision_ttl_s"] * 1000,),
            )}
            for k in [k for k in self.content if k not in live]:
                self.content.pop(k, None)

    def list(self, limit=50):
        self.tick()
        return [self.public(r) for r in self.store.q("SELECT * FROM drafts ORDER BY created_ms DESC LIMIT ?", (limit,))]

    def get(self, did):
        self.tick()
        return self.public(self._row(did))
