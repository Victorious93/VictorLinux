"""Scoped proposal clients. Never exposes the Unix administration API."""
import hashlib
import json
import re
import secrets
from .protocol import ProtocolError, OP_RE
from .store import sha256_hex

IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
TOKEN = re.compile(r"[A-Za-z0-9_-]{43}")
MAX_BODY = 128 << 10
MAX_PENDING = 4

class RequestConflict(Exception):
    """Client-only error; not a worker protocol envelope code."""


def fail(message):
    raise ProtocolError("bad_request", message)

def identifier(value):
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        fail("invalid project, client or request identifier")
    return value

def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            fail("duplicate JSON key")
        result[key] = value
    return result

def parse_body(raw):
    def invalid_constant(_):
        fail("non-finite JSON number")
    return json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=invalid_constant)

def token_hash(header):
    if not isinstance(header, str) or not header.startswith("Bearer ") or not TOKEN.fullmatch(header[7:]):
        raise ProtocolError("unauthorized", "client credential required")
    return sha256_hex(header[7:])

def authenticate(db, digest):
    row = db.execute("SELECT * FROM proposal_clients WHERE token_hash=? AND revoked=0", (digest,)).fetchone()
    if not row:
        raise ProtocolError("unauthorized", "unknown or revoked client credential")
    return row

def authorize_submission(db, request, jobs):
    """Called inside the SAME transaction as plan creation, including idempotent replay."""
    digest, project, request_id, fingerprint = request
    client = authenticate(db, digest)
    if project != client["project"]:
        raise ProtocolError("unauthorized", "credential is not authorized for this project")
    existing = db.execute("SELECT plan_id, request_hash FROM client_submissions WHERE client_id=? AND request_id=?",
                          (client["id"], request_id)).fetchone()
    if existing:
        if existing["request_hash"] != fingerprint:
            raise RequestConflict("request id already used for different content")
        return client, existing["plan_id"]
    allowed = set(json.loads(client["ops_json"]))
    if any(j["op"] not in allowed or j["requires_root"] or j["op"].startswith("coordinator.") for j in jobs):
        raise ProtocolError("permission_denied", "operation outside client grant")
    count = db.execute("""SELECT COUNT(*) AS n FROM client_submissions c JOIN plans p ON p.id=c.plan_id
                           WHERE c.client_id=? AND p.state='proposed'""", (client["id"],)).fetchone()["n"]
    if count >= MAX_PENDING:
        raise ProtocolError("quota_exceeded", "too many pending proposals for this client")
    return client, None

class ClientAPI:
    def __init__(self, store, coordinator):
        self.store, self.coord = store, coordinator

    def create(self, body):
        if not isinstance(body, dict) or set(body) != {"name", "project", "operations"}:
            fail("expected name, project and operations")
        name, project = identifier(body["name"]), identifier(body["project"])
        ops = body["operations"]
        if not isinstance(ops, list) or not 1 <= len(ops) <= 16 or any(
            not isinstance(op, str) or not OP_RE.fullmatch(op) or op.startswith("coordinator.") for op in ops
        ) or len(set(ops)) != len(ops):
            fail("explicit, unique phone-operation allowlist required; no coordinator-local jobs")
        token = secrets.token_urlsafe(32)
        cid = "client-" + secrets.token_hex(12)
        with self.store.tx() as db:
            count = db.execute("SELECT COUNT(*) AS n FROM proposal_clients WHERE revoked=0").fetchone()["n"]
            if count >= 32:
                raise ProtocolError("quota_exceeded", "too many active clients")
            db.execute("INSERT INTO proposal_clients(id,name,project,ops_json,token_hash,created_ms) VALUES(?,?,?,?,?,?)",
                       (cid, name, project, json.dumps(ops), sha256_hex(token), self.coord.now()))
            self.store.event("proposal_client_created", detail=cid, db=db)
        return {"client_id": cid, "name": name, "project": project, "operations": ops, "credential": token}

    def list(self):
        return [dict(row) | {"operations": json.loads(row["ops_json"])} for row in
                self.store.q("SELECT id,name,project,ops_json,created_ms,revoked FROM proposal_clients ORDER BY created_ms")]

    def revoke(self, cid):
        with self.store.tx() as db:
            row = db.execute("SELECT id FROM proposal_clients WHERE id=?", (cid,)).fetchone()
            if not row:
                raise ProtocolError("unknown_job", "no such client")
            db.execute("UPDATE proposal_clients SET revoked=1 WHERE id=?", (cid,))
            pending = db.execute("""SELECT p.id FROM plans p JOIN client_submissions c ON c.plan_id=p.id
                                  WHERE c.client_id=? AND p.state='proposed'""", (cid,)).fetchall()
            for p in pending:
                self._withdraw(db, p["id"])
            self.store.event("proposal_client_revoked", detail=cid, db=db)
        return {"ok": True}

    def submit(self, digest, body):
        if not isinstance(body, dict) or set(body) != {"project", "request_id", "spec"}:
            fail("expected project, request_id and spec")
        project, rid = identifier(body["project"]), identifier(body["request_id"])
        spec = body["spec"]
        if not isinstance(spec, dict) or set(spec) - {"title", "jobs"}:
            fail("spec may contain title and jobs only")
        title = spec.get("title", "Client proposal")
        if not isinstance(title, str) or not title.strip() or len(title) > 120 or any(ord(ch) < 32 for ch in title):
            fail("invalid title")
        jobs = spec.get("jobs")
        if not isinstance(jobs, list) or not 1 <= len(jobs) <= 16:
            fail("expected 1 to 16 jobs")
        for j in jobs:
            if not isinstance(j, dict) or set(j) - {"key", "op", "args", "deps", "inputs", "deadline_s"}:
                fail("unsupported client job fields")
            # No root, priority, pinned device, auto-retry or privileged flags controlled by clients.
            if "deadline_s" in j and (type(j["deadline_s"]) is not int or not 1 <= j["deadline_s"] <= 86400):
                fail("deadline_s must be an integer in 1..86400")
            if "inputs" in j and not isinstance(j["inputs"], list):
                fail("inputs must be a list")
        try:
            canonical = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
        except (TypeError, ValueError, RecursionError):
            fail("invalid JSON")
        fingerprint = hashlib.sha256(canonical.encode()).hexdigest()
        pid = self.coord.submit_plan(spec, title=title, auto_approve=False,
                                     client_request=(digest, project, rid, fingerprint))
        return self.status(digest, pid)

    def _owned(self, db, digest, pid):
        client = authenticate(db, digest)
        p = db.execute("""SELECT p.id,p.state,p.title,c.request_id FROM plans p JOIN client_submissions c ON c.plan_id=p.id
                          WHERE p.id=? AND c.client_id=?""", (pid, client["id"])).fetchone()
        if not p:
            raise ProtocolError("unknown_job", "no such plan")
        return client, p

    def status(self, digest, pid):
        with self.store.tx() as db:
            client, p = self._owned(db, digest, pid)
            jobs = [dict(j) for j in db.execute("SELECT id,op,state,attempts FROM jobs WHERE plan_id=? ORDER BY id", (pid,))]
            return {"plan": p["id"], "project": client["project"], "request_id": p["request_id"],
                    "state": p["state"], "title": p["title"], "jobs": jobs}

    def _withdraw(self, db, pid):
        # Only proposals can be withdrawn here. No competing cancellation of active attempts.
        db.execute("UPDATE plans SET state='cancelled' WHERE id=? AND state='proposed'", (pid,))
        db.execute("UPDATE jobs SET state='cancelled',updated_ms=? WHERE plan_id=? AND state='queued'",
                   (self.coord.now(), pid))
        self.store.event("client_proposal_withdrawn", detail=pid, db=db)

    def withdraw(self, digest, pid):
        with self.store.tx() as db:
            _, p = self._owned(db, digest, pid)
            if p["state"] == "cancelled":
                return {"plan": pid, "state": "cancelled"}
            if p["state"] != "proposed":
                raise ProtocolError("permission_denied", "approved plans require owner cancellation")
            self._withdraw(db, pid)
            return {"plan": pid, "state": "cancelled"}
