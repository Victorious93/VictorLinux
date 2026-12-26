"""Victorious Continuity Phase 1: trust and pairing grants on the Linux coordinator.

Pairing a phone never grants Continuity data access. Every Continuity request is checked here,
at the source, against grants scoped by peer, direction, capability and expiry. Grants are
default-deny: with no matching, unexpired grant the request is refused.

Continuity sharing is off until the owner turns it on. While it is off, every Continuity
request is refused and nothing else on the PC changes: boot, local AI and the existing fleet
jobs do not depend on Continuity.

Grants never carry root, shell, sending or capture privileges. Those names are refused as
capabilities, and a request that asks for any privilege is refused.

Every allow, deny, expire and revoke decision is written to continuity_decisions with metadata
only. Request payloads, pairing secrets, tokens, SMS bodies and file contents are never stored
or logged by this module.

Revoking a peer (owner action, or the existing device revoke) removes that peer's grants and
cancels its outstanding Continuity requests in the same step. Other peers are not touched.
A revoked peer that pairs again gets a new device id and starts with zero grants.

This is coordinator policy only. It opens no port, uses no relay and needs no wireless
debugging. Phone-side enforcement and the Victorious Mesh transport are separate work.
"""
import re

from .protocol import ID_RE, ProtocolError, new_id

DIRECTIONS = ("phone_to_pc", "pc_to_phone", "phone_to_phone")
CAPABILITIES = ("files", "sms", "clipboard", "notifications", "tabs", "documents", "workspace")
# Privileges that pairing or any Continuity grant must never confer.
FORBIDDEN_PRIVILEGES = ("root", "shell", "sending", "capture")
SHARING_META = "continuity_sharing"
MAX_GRANT_LIFETIME_MS = 366 * 24 * 3600 * 1000
DECISION_RETENTION_ROWS = 20000
REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")

SCHEMA = """
CREATE TABLE IF NOT EXISTS continuity_grants(
  id TEXT PRIMARY KEY, peer_id TEXT NOT NULL, direction TEXT NOT NULL, capability TEXT NOT NULL,
  expires_ms INTEGER NOT NULL, created_ms INTEGER NOT NULL, revoked_ms INTEGER);
CREATE INDEX IF NOT EXISTS continuity_grants_peer ON continuity_grants(peer_id);
CREATE TABLE IF NOT EXISTS continuity_requests(
  id TEXT PRIMARY KEY, peer_id TEXT NOT NULL, direction TEXT NOT NULL, capability TEXT NOT NULL,
  grant_id TEXT, state TEXT NOT NULL, reason TEXT, created_ms INTEGER NOT NULL, updated_ms INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS continuity_requests_peer ON continuity_requests(peer_id, state);
CREATE TABLE IF NOT EXISTS continuity_decisions(
  id INTEGER PRIMARY KEY AUTOINCREMENT, at_ms INTEGER NOT NULL, decision TEXT NOT NULL,
  peer_id TEXT, direction TEXT, capability TEXT, request_id TEXT, reason TEXT NOT NULL);
"""

OPEN_STATES = ("pending", "accepted")


def ensure_schema(store):
    with store._lock:
        store.db.executescript(SCHEMA)


def _safe_label(value, allowed):
    """Log a known label, or 'unrecognized'. Free text from a request is never logged."""
    if value is None:
        return None
    return value if isinstance(value, str) and value in allowed else "unrecognized"


def _safe_peer(value):
    if isinstance(value, str) and ID_RE.fullmatch(value):
        return value
    return "unrecognized" if value is not None else None


def _asks_privilege(body):
    """True when a request asks for root, shell, sending or capture in any common field."""
    for key in ("privilege", "privileges", "requires_root", "root", "shell", "sending", "capture"):
        if key in body and body[key] not in (None, False, [], ""):
            return True
    privs = body.get("privileges")
    if isinstance(privs, list) and any(isinstance(x, str) and x.lower() in FORBIDDEN_PRIVILEGES for x in privs):
        return True
    return False


class ContinuityHub:
    def __init__(self, coord):
        self.coord = coord
        self.s = coord.s
        ensure_schema(self.s)

    def now(self):
        return int(self.coord.clock() * 1000)

    # ------------------------------------------------------------------ log
    def _log(self, db, decision, peer_id, direction, capability, reason, request_id=None):
        db.execute(
            "INSERT INTO continuity_decisions(at_ms,decision,peer_id,direction,capability,request_id,reason) "
            "VALUES(?,?,?,?,?,?,?)",
            (self.now(), decision, _safe_peer(peer_id),
             _safe_label(direction, DIRECTIONS),
             _safe_label(capability, CAPABILITIES + FORBIDDEN_PRIVILEGES),
             request_id if isinstance(request_id, str) and REQUEST_ID_RE.fullmatch(request_id) else None,
             reason))
        cutoff = db.execute("SELECT id FROM continuity_decisions ORDER BY id DESC LIMIT 1 OFFSET ?",
                            (DECISION_RETENTION_ROWS - 1,)).fetchone()
        if cutoff is not None:
            db.execute("DELETE FROM continuity_decisions WHERE id<?", (cutoff["id"],))

    def decisions(self, limit=200, peer_id=None):
        limit = max(1, min(int(limit), 2000))
        if peer_id is None:
            rows = self.s.q("SELECT * FROM continuity_decisions ORDER BY id DESC LIMIT ?", (limit,))
        else:
            rows = self.s.q("SELECT * FROM continuity_decisions WHERE peer_id=? ORDER BY id DESC LIMIT ?",
                            (peer_id, limit))
        return [dict(r) for r in rows]

    # -------------------------------------------------------------- sharing
    def sharing_enabled(self):
        return self.s.meta(SHARING_META, "0") == "1"

    def set_sharing(self, enabled):
        if type(enabled) is not bool:
            raise ProtocolError("bad_request", "enabled must be true or false")
        with self.s.tx() as db:
            db.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                       (SHARING_META, "1" if enabled else "0"))
            self._log(db, "allow" if enabled else "deny", None, None, None,
                      "continuity sharing turned on by the owner" if enabled
                      else "continuity sharing turned off by the owner")
            cancelled = 0
            if not enabled:
                cancelled = self._cancel_open(db, None, "continuity sharing turned off")
        return {"continuity_sharing": enabled, "cancelled_requests": cancelled}

    # --------------------------------------------------------------- peers
    def _peer(self, peer_id):
        if not isinstance(peer_id, str) or not ID_RE.fullmatch(peer_id):
            raise ProtocolError("bad_request", "bad peer id")
        return self.s.one("SELECT id,state FROM devices WHERE id=?", (peer_id,))

    def _paired(self, peer_id):
        row = self._peer(peer_id)
        return bool(row) and row["state"] == "paired"

    # -------------------------------------------------------------- grants
    @staticmethod
    def _check_scope(direction, capability):
        if capability in FORBIDDEN_PRIVILEGES or (
                isinstance(capability, str) and capability.lower() in FORBIDDEN_PRIVILEGES):
            raise ProtocolError("permission_denied",
                                "root, shell, sending and capture privileges are never granted by Continuity")
        if direction not in DIRECTIONS:
            raise ProtocolError("bad_request", "direction must be one of " + ", ".join(DIRECTIONS))
        if capability not in CAPABILITIES:
            raise ProtocolError("bad_request", "capability must be one of " + ", ".join(CAPABILITIES))

    def _expires_ms(self, body):
        now = self.now()
        if "expires_at_ms" in body and "ttl_s" in body:
            raise ProtocolError("bad_request", "give expires_at_ms or ttl_s, not both")
        if "ttl_s" in body:
            ttl = body["ttl_s"]
            if type(ttl) is not int or ttl <= 0:
                raise ProtocolError("bad_request", "ttl_s must be a positive integer")
            expires = now + ttl * 1000
        elif "expires_at_ms" in body:
            expires = body["expires_at_ms"]
            if type(expires) is not int:
                raise ProtocolError("bad_request", "expires_at_ms must be an integer (Unix ms)")
        else:
            raise ProtocolError("bad_request", "a grant needs an expiry: expires_at_ms or ttl_s")
        if expires <= now:
            raise ProtocolError("bad_request", "grant expiry must be in the future")
        if expires - now > MAX_GRANT_LIFETIME_MS:
            raise ProtocolError("bad_request", "grant expiry is too far in the future")
        return expires

    def grant(self, body):
        """Owner action. Body: peer_id, direction, capability, expires_at_ms or ttl_s."""
        if not isinstance(body, dict) or set(body) - {"peer_id", "direction", "capability", "expires_at_ms", "ttl_s"}:
            raise ProtocolError("bad_request", "grant accepts peer_id, direction, capability, expires_at_ms, ttl_s")
        peer_id, direction, capability = body.get("peer_id"), body.get("direction"), body.get("capability")
        try:
            self._check_scope(direction, capability)
            expires = self._expires_ms(body)
        except ProtocolError as e:
            with self.s.tx() as db:
                self._log(db, "deny", peer_id, direction, capability, "grant refused: " + e.message)
            raise
        if not self._paired(peer_id):
            with self.s.tx() as db:
                self._log(db, "deny", peer_id, direction, capability, "grant refused: peer is not paired")
            raise ProtocolError("unknown_job", "no such paired peer")
        gid = "cg-" + new_id()[:12]
        now = self.now()
        with self.s.tx() as db:
            # One live grant per peer, direction and capability: a new one replaces the old one.
            db.execute("UPDATE continuity_grants SET revoked_ms=? WHERE peer_id=? AND direction=? AND capability=? "
                       "AND revoked_ms IS NULL", (now, peer_id, direction, capability))
            db.execute("INSERT INTO continuity_grants(id,peer_id,direction,capability,expires_ms,created_ms) "
                       "VALUES(?,?,?,?,?,?)", (gid, peer_id, direction, capability, expires, now))
            self._log(db, "allow", peer_id, direction, capability, "grant recorded by the owner")
        return {"grant_id": gid, "peer_id": peer_id, "direction": direction, "capability": capability,
                "expires_at_ms": expires}

    def list_grants(self, peer_id=None):
        now = self.now()
        sql = ("SELECT id,peer_id,direction,capability,expires_ms,created_ms FROM continuity_grants "
               "WHERE revoked_ms IS NULL")
        args = ()
        if peer_id is not None:
            sql += " AND peer_id=?"
            args = (peer_id,)
        out = []
        for r in self.s.q(sql + " ORDER BY created_ms, id", args):
            d = dict(r)
            d["expires_at_ms"] = d.pop("expires_ms")
            d["expired"] = d["expires_at_ms"] <= now
            out.append(d)
        return {"continuity_sharing": self.sharing_enabled(), "grants": out}

    def revoke_grant(self, grant_id):
        if not isinstance(grant_id, str) or not REQUEST_ID_RE.fullmatch(grant_id):
            raise ProtocolError("bad_request", "bad grant id")
        row = self.s.one("SELECT * FROM continuity_grants WHERE id=? AND revoked_ms IS NULL", (grant_id,))
        if not row:
            raise ProtocolError("unknown_job", "no such active grant")
        now = self.now()
        with self.s.tx() as db:
            db.execute("UPDATE continuity_grants SET revoked_ms=? WHERE id=?", (now, grant_id))
            cancelled = self._cancel_where(db, "grant_id=?", (grant_id,), "grant revoked")
            self._log(db, "revoke", row["peer_id"], row["direction"], row["capability"],
                      "grant revoked by the owner; %d outstanding request(s) cancelled" % cancelled)
        return {"grant_id": grant_id, "revoked": True, "cancelled_requests": cancelled}

    # ------------------------------------------------------------ requests
    def _cancel_where(self, db, where, args, reason):
        now = self.now()
        rows = db.execute("SELECT id,peer_id,direction,capability FROM continuity_requests WHERE state IN ('pending','accepted') AND "
                          + where, args).fetchall()
        for r in rows:
            db.execute("UPDATE continuity_requests SET state='cancelled', reason=?, updated_ms=? WHERE id=?",
                       (reason, now, r["id"]))
        return len(rows)

    def _cancel_open(self, db, peer_id, reason):
        if peer_id is None:
            return self._cancel_where(db, "1=1", (), reason)
        return self._cancel_where(db, "peer_id=?", (peer_id,), reason)

    def _expire_due(self, db):
        """Mark outstanding requests whose grant has expired or gone, and log each expiry once."""
        now = self.now()
        rows = db.execute(
            "SELECT r.id, r.peer_id, r.direction, r.capability FROM continuity_requests r "
            "LEFT JOIN continuity_grants g ON g.id=r.grant_id "
            "WHERE r.state IN ('pending','accepted') AND (g.id IS NULL OR g.revoked_ms IS NOT NULL OR g.expires_ms<=?)",
            (now,)).fetchall()
        for r in rows:
            db.execute("UPDATE continuity_requests SET state='expired', reason='grant expired', updated_ms=? WHERE id=?",
                       (now, r["id"]))
            self._log(db, "expire", r["peer_id"], r["direction"], r["capability"],
                      "outstanding request expired with its grant", r["id"])
        return len(rows)

    def submit(self, peer_id, body):
        """A Continuity request from an authenticated peer. Checked at the source before acceptance.

        The body may carry direction, capability, request_id, target_peer, privilege and payload.
        The payload is ignored and never stored or logged.
        """
        if not isinstance(body, dict):
            raise ProtocolError("bad_request", "request body must be an object")
        direction, capability = body.get("direction"), body.get("capability")
        rid = body.get("request_id")
        if rid is not None and (not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid)):
            raise ProtocolError("bad_request", "bad request_id")
        if rid is None:
            rid = "cr-" + new_id()[:12]
        now = self.now()

        def deny(db, decision, reason):
            db.execute("INSERT OR REPLACE INTO continuity_requests(id,peer_id,direction,capability,grant_id,state,reason,"
                       "created_ms,updated_ms) VALUES(?,?,?,?,NULL,'denied',?,?,?)",
                       (rid, peer_id, _safe_label(direction, DIRECTIONS) or "unrecognized",
                        _safe_label(capability, CAPABILITIES + FORBIDDEN_PRIVILEGES) or "unrecognized",
                        reason, now, now))
            self._log(db, decision, peer_id, direction, capability, reason, rid)
            return {"request_id": rid, "allowed": False, "decision": decision, "reason": reason, "state": "denied"}

        with self.s.tx() as db:
            self._expire_due(db)
            existing = db.execute("SELECT peer_id FROM continuity_requests WHERE id=?", (rid,)).fetchone()
            if existing is not None:
                if existing["peer_id"] != peer_id:
                    raise ProtocolError("bad_request", "request_id already used")
                return self._request_view(db, rid)
            if not self._paired(peer_id):
                return deny(db, "deny", "peer is not paired")
            if not self.sharing_enabled():
                return deny(db, "deny", "continuity sharing is off")
            if _asks_privilege(body) or capability in FORBIDDEN_PRIVILEGES or \
                    (isinstance(capability, str) and capability.lower() in FORBIDDEN_PRIVILEGES):
                return deny(db, "deny", "root, shell, sending and capture privileges are never inherited")
            if direction not in DIRECTIONS:
                return deny(db, "deny", "unknown direction")
            if capability not in CAPABILITIES:
                return deny(db, "deny", "unknown capability")
            if direction == "phone_to_phone":
                target = body.get("target_peer")
                if not isinstance(target, str) or target == peer_id or not self._paired(target):
                    return deny(db, "deny", "phone_to_phone needs a different paired target peer")
            rows = db.execute("SELECT id,expires_ms FROM continuity_grants WHERE peer_id=? AND direction=? AND capability=? "
                              "AND revoked_ms IS NULL ORDER BY created_ms DESC", (peer_id, direction, capability)).fetchall()
            live = [g for g in rows if g["expires_ms"] > now]
            if not live:
                if rows:
                    return deny(db, "expire", "grant expired")
                return deny(db, "deny", "no grant for this peer, direction and capability")
            gid = live[0]["id"]
            db.execute("INSERT INTO continuity_requests(id,peer_id,direction,capability,grant_id,state,reason,created_ms,updated_ms) "
                       "VALUES(?,?,?,?,?,'pending',NULL,?,?)", (rid, peer_id, direction, capability, gid, now, now))
            self._log(db, "allow", peer_id, direction, capability, "grant matched", rid)
            return {"request_id": rid, "allowed": True, "decision": "allow", "reason": "grant matched", "state": "pending"}

    def _request_view(self, db, rid):
        r = db.execute("SELECT * FROM continuity_requests WHERE id=?", (rid,)).fetchone()
        if r is None:
            return None
        return {"request_id": r["id"], "peer_id": r["peer_id"], "direction": r["direction"],
                "capability": r["capability"], "state": r["state"], "reason": r["reason"],
                "allowed": r["state"] in OPEN_STATES}

    def request_status(self, rid, peer_id=None):
        if not isinstance(rid, str) or not REQUEST_ID_RE.fullmatch(rid):
            raise ProtocolError("bad_request", "bad request id")
        with self.s.tx() as db:
            self._expire_due(db)
            view = self._request_view(db, rid)
        if view is None or (peer_id is not None and view["peer_id"] != peer_id):
            raise ProtocolError("unknown_job", "no such request")
        return view

    def list_requests(self, peer_id=None):
        with self.s.tx() as db:
            self._expire_due(db)
            if peer_id is None:
                rows = db.execute("SELECT id FROM continuity_requests ORDER BY created_ms, id").fetchall()
            else:
                rows = db.execute("SELECT id FROM continuity_requests WHERE peer_id=? ORDER BY created_ms, id",
                                  (peer_id,)).fetchall()
            return [self._request_view(db, r["id"]) for r in rows]

    def finish(self, rid, peer_id=None):
        """Mark an outstanding request delivered. Re-checks the grant first."""
        view = self.request_status(rid, peer_id)
        if view["state"] not in OPEN_STATES:
            return view
        with self.s.tx() as db:
            db.execute("UPDATE continuity_requests SET state='delivered', updated_ms=? WHERE id=? AND state IN ('pending','accepted')",
                       (self.now(), rid))
            return self._request_view(db, rid)

    # ---------------------------------------------------------- revocation
    def revoke_peer(self, peer_id, reason="peer revoked", db=None):
        """Remove a peer's Continuity grants and cancel its outstanding requests. Other peers untouched."""
        if not isinstance(peer_id, str) or not ID_RE.fullmatch(peer_id):
            raise ProtocolError("bad_request", "bad peer id")
        if db is None:
            with self.s.tx() as own:
                return self._revoke_peer(own, peer_id, reason)
        return self._revoke_peer(db, peer_id, reason)

    def _revoke_peer(self, db, peer_id, reason):
        now = self.now()
        grants = db.execute("UPDATE continuity_grants SET revoked_ms=? WHERE peer_id=? AND revoked_ms IS NULL",
                            (now, peer_id)).rowcount
        cancelled = self._cancel_open(db, peer_id, "peer revoked")
        self._log(db, "revoke", peer_id, None, None,
                  "%s: %d grant(s) removed, %d outstanding request(s) cancelled" % (
                      "device revoked" if "device" in reason or "unpaired" in reason else "peer revoked",
                      grants, cancelled))
        return {"peer_id": peer_id, "grants_removed": grants, "cancelled_requests": cancelled}

    def on_device_revoked(self, peer_id):
        """Called by Coordinator.revoke_device. Never raises into the device revoke path."""
        try:
            return self.revoke_peer(peer_id, "device revoked")
        except Exception:
            return None

    def peer_connected(self, peer_id):
        """A peer (re)connected. Reconnecting never restores or creates grants."""
        with self.s.tx() as db:
            n = db.execute("SELECT COUNT(*) c FROM continuity_grants WHERE peer_id=? AND revoked_ms IS NULL AND expires_ms>?",
                           (peer_id, self.now())).fetchone()["c"]
        return {"peer_id": peer_id, "active_grants": n}
