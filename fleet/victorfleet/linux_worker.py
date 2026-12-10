"""Unprivileged Linux fleet worker: fixed, opt-in read-only operations and optional local-model inference."""
import argparse
import base64
import fcntl
import getpass
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
import time
import urllib.parse
import uuid
from pathlib import Path
from . import node, persistence
from . import linux_inference as li
from . import linux_artifacts as la
from .protocol import envelope, validate_envelope, ID_RE, ProtocolError

OPS = ("linux.hardware", "linux.hash_text", "linux.hash_file")
HASH_INPUT = "linux.hash_input"                 # re-verifies an input artifact delivered through the coordinator
INPUT_OPS = (HASH_INPUT, li.OP)                 # the only operations that accept input artifacts
OUTPUT_ARTIFACT = "output"
MAX_FILE = 16 * 1024 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
# Finished attempts are kept this long past their lease; a replay after that is refused by the lease check.
RETAIN_MS = 7 * 24 * 60 * 60 * 1000
PRIVATE = tuple(ipaddress.ip_network(x) for x in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "fc00::/7", "::1/128"))

class WorkerError(RuntimeError):
    pass

class ConnectionLost(WorkerError):
    pass

def endpoint(url):
    p = urllib.parse.urlsplit(url)
    try:
        ip = ipaddress.ip_address(p.hostname or "")
        port = p.port
    except ValueError:
        raise WorkerError("Use an explicit private LAN or Mesh IP and port")
    if (p.scheme != "https" or p.username or p.password or p.query or p.fragment
            or p.path not in ("", "/") or not port or not any(ip in net for net in PRIVATE)):
        raise WorkerError("Use an HTTPS private LAN or Mesh IP and explicit port")
    return str(ip), port

class Transport:
    def __init__(self, url, fingerprint, credential=None):
        self.host, self.port = endpoint(url)
        if not isinstance(fingerprint, str) or not re.fullmatch(r"[0-9a-fA-F]{64}", fingerprint):
            raise WorkerError("A verified 64-hex coordinator certificate fingerprint is required")
        self.pin = fingerprint.lower()
        self.credential = credential

    def _connect(self, timeout=20):
        # A pinned self-signed peer is checked BEFORE any secret, header or payload is sent.
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        c = http.client.HTTPSConnection(self.host, self.port, context=ctx, timeout=timeout)
        try:
            c.connect()
            got = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
        except (OSError, http.client.HTTPException) as e:
            c.close()
            raise ConnectionLost("Coordinator connection interrupted") from e
        if not hmac.compare_digest(got, self.pin):
            c.close()
            raise WorkerError("Coordinator certificate fingerprint changed; stop and verify independently")
        return c

    def _headers(self, content_type):
        h = {"Content-Type": content_type}
        if self.credential:
            h["Authorization"] = "Bearer " + self.credential
        return h

    @staticmethod
    def _status(response):
        if response.status in (401, 403):
            raise WorkerError("Coordinator rejected enrollment or device credential; stop")
        if response.status >= 500:
            raise ConnectionLost("Coordinator unavailable")
        if response.status != 200:
            response.read(4096)
            raise WorkerError("Coordinator rejected request: HTTP " + str(response.status))

    def request(self, path, body):
        c = self._connect()
        try:
            c.request("POST", path, json.dumps(body, allow_nan=False).encode(), self._headers("application/json"))
            response = c.getresponse()
            self._status(response)
            raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise WorkerError("Coordinator response too large")
            result = json.loads(raw)
            if not isinstance(result, dict):
                raise WorkerError("Invalid coordinator response")
            return result
        except (OSError, http.client.HTTPException) as e:
            raise ConnectionLost("Coordinator connection interrupted") from e
        finally:
            c.close()

    def upload(self, job, n, name, data):
        """PUT a result artifact for the current attempt; the coordinator re-checks size and SHA-256."""
        ref = la.output_ref(name, data)
        c = self._connect(timeout=60)
        try:
            path = "/v1/artifacts/%s/%d/%s?sha256=%s" % (urllib.parse.quote(job, safe=""), n, name, ref["sha256"])
            c.request("PUT", path, data, self._headers("application/octet-stream"))
            response = c.getresponse()
            self._status(response)
            got = json.loads(response.read(MAX_RESPONSE))
            if not isinstance(got, dict) or got.get("sha256") != ref["sha256"] or got.get("size") != ref["size"]:
                raise WorkerError("Coordinator did not confirm the uploaded artifact")
            return ref
        except (OSError, http.client.HTTPException) as e:
            raise ConnectionLost("Artifact upload interrupted") from e
        finally:
            c.close()

    def download(self, ref, directory):
        """GET one input artifact into `directory`, kept only if size and SHA-256 match the assignment."""
        c = self._connect(timeout=60)
        try:
            try:
                c.request("GET", "/v1/artifacts/" + ref["artifact_id"], headers=self._headers("application/octet-stream"))
                response = c.getresponse()
            except (OSError, http.client.HTTPException) as e:
                raise ConnectionLost("Artifact download interrupted") from e
            self._status(response)
            if (response.getheader("Content-Length") != str(ref["size"])
                    or response.getheader("X-Artifact-SHA256") != ref["sha256"]):
                raise la.ArtifactError("Coordinator artifact does not match the assignment")

            def chunks():
                left = ref["size"]
                while left:
                    try:
                        chunk = response.read(min(1 << 20, left))
                    except (OSError, http.client.HTTPException) as e:
                        raise ConnectionLost("Artifact download interrupted") from e
                    if not chunk:
                        raise ConnectionLost("Artifact download ended early")
                    left -= len(chunk)
                    yield chunk
            la.write_verified(directory, ref["name"], chunks(), ref["size"], ref["sha256"])
        finally:
            c.close()

def private_directory(path):
    p = Path(path)
    p.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = p.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise WorkerError("Worker state directory must be private, owned and not a symlink")
    return p

class Journal:
    """A single process, durable SQLite inbox/outbox. Never rerun a completed attempt."""
    def __init__(self, path):
        self.path = private_directory(path)
        self.lock = os.open(self.path / "worker.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for name in ("worker.db", "worker.db-wal", "worker.db-shm", "device.pem"):
                p = self.path / name
                if p.exists() or p.is_symlink():
                    st = p.lstat()
                    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                        raise WorkerError("Unsafe private worker state file")
            self.db = sqlite3.connect(self.path / "worker.db")
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS incoming(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS outgoing(id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts(job TEXT, n INTEGER, status TEXT NOT NULL,
                    assignment TEXT, PRIMARY KEY(job,n));
            """)
            self.prune(int(time.time() * 1000))
        except BaseException:
            os.close(self.lock)
            raise

    def prune(self, now_ms):
        """Drop old finished attempts. Unfinished ones and cancel markers without an assignment stay."""
        with self.db:
            rows = self.db.execute("SELECT job,n,assignment FROM attempts WHERE assignment IS NOT NULL "
                                   "AND status IN ('done','abandoned','cancelled')").fetchall()
            old = []
            for r in rows:
                lease = json.loads(r["assignment"]).get("lease_expires_ms")
                if type(lease) is int and lease < now_ms - RETAIN_MS:
                    old.append((r["job"], r["n"]))
            self.db.executemany("DELETE FROM attempts WHERE job=? AND n=?", old)
        return len(old)

    def close(self):
        self.db.close()
        os.close(self.lock)

    def identity(self):
        return dict(self.db.execute("SELECT k,v FROM meta").fetchall())

    def put(self, data):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO meta VALUES(?,?)", data.items())

    def queue(self, identity, typ, payload):
        m = envelope(typ, identity, "coordinator", payload)
        self.db.execute("INSERT INTO outgoing VALUES(?,?)", (m["msg_id"], json.dumps(m)))
        return m

def capabilities(workspace=None, inference_ready=False, vos=None):
    ops = {k: {"available": True, "granted": True} for k in OPS[:2] + (HASH_INPUT,)}
    if workspace is not None:
        ops[OPS[2]] = {"available": True, "granted": True}
    if inference_ready:     # only while the owner-selected local model is actually listed by its server
        ops[li.OP] = {"available": True, "granted": True}
    extra = {"vos_resources": vos} if vos is not None else {}
    return {**extra, "operations": ops, "root": {"available": False, "granted": False},
            "max_concurrent": 1, "device_state": {"free_storage_bytes": shutil.disk_usage("/").free},
            "platform": "linux"}

def hash_workspace(root, relative):
    if (not isinstance(relative, str) or not 1 <= len(relative) <= 512
            or any(x in ("", ".", "..") for x in relative.split("/")) or "\x00" in relative):
        raise WorkerError("Expected a relative file path within the approved workspace")
    parts = relative.split("/")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd)
            fd = nxt
        filefd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(filefd, "rb") as stream:
            initial = os.fstat(stream.fileno())
            if not stat.S_ISREG(initial.st_mode) or initial.st_size > MAX_FILE or initial.st_nlink != 1:
                raise WorkerError("Only regular non-hardlinked files up to 16 MiB are accepted")
            digest = hashlib.sha256()
            size = 0
            while True:
                chunk = stream.read(min(65536, MAX_FILE + 1 - size))
                if not chunk:
                    break
                size += len(chunk)
                if size > MAX_FILE:
                    raise WorkerError("File exceeded size cap")
                digest.update(chunk)
            final = os.fstat(stream.fileno())
            if (size != initial.st_size or initial.st_size != final.st_size
                    or initial.st_mtime_ns != final.st_mtime_ns or initial.st_ctime_ns != final.st_ctime_ns):
                raise WorkerError("File changed while hashing")
            return {"sha256": digest.hexdigest(), "bytes": size}
    finally:
        os.close(fd)

def execute(p, workspace=None, staged=None):
    op, args = p.get("op"), p.get("args")
    if p.get("requires_root") or p.get("ui_exclusive") or not isinstance(args, dict) or bool(p.get("inputs")) != (staged is not None):
        raise WorkerError("Root, UI jobs, and unstaged artifact inputs are not supported")
    if op == HASH_INPUT and staged is not None and set(args) == {"name"}:
        if not isinstance(args["name"], str) or not la.NAME_RE.fullmatch(args["name"]):
            raise WorkerError("Expected the name of one of this job's input artifacts")
        return dict(hash_workspace(staged, args["name"]), name=args["name"])
    if op == "linux.hardware" and not args:
        return node.local_hardware()
    if op == "linux.hash_text" and set(args) == {"text"} and isinstance(args["text"], str):
        data = args["text"].encode()
        if len(data) <= 16384:
            return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    if op == "linux.hash_file" and workspace is not None and set(args) == {"path"}:
        return hash_workspace(workspace, args["path"])
    raise WorkerError("Operation or arguments not allowed by local worker policy")

def enroll(j, url, pin, name, secret):
    if j.identity():
        raise WorkerError("This worker already has an identity; revoke it before replacing state")
    if not 1 <= len(name) <= 80 or not 16 <= len(secret) <= 256:
        raise WorkerError("Invalid device name or pairing secret")
    transport = Transport(url, pin)
    key = j.path / "device.pem"
    if not key.exists():
        subprocess.run(["openssl", "genpkey", "-algorithm", "EC", "-pkeyopt",
                        "ec_paramgen_curve:prime256v1", "-out", str(key)], check=True, capture_output=True, timeout=10)
        key.chmod(0o600)
    pub = subprocess.run(["openssl", "pkey", "-in", str(key), "-pubout"], check=True,
                         capture_output=True, timeout=10).stdout.decode()
    nonce = uuid.uuid4().hex
    signed = f"victorfleet-enroll-v1\n{transport.pin}\n{hashlib.sha256(secret.encode()).hexdigest()}\n{nonce}".encode()
    sig = subprocess.run(["openssl", "dgst", "-sha256", "-sign", str(key)], input=signed,
                         capture_output=True, check=True, timeout=10).stdout
    request = envelope("enroll_request", "unenrolled", "coordinator", {
        "device_name": name, "public_key_pem": pub, "pairing_proof": secret,
        "signature_b64": base64.b64encode(sig).decode(), "nonce": nonce})
    response = validate_envelope(transport.request("/v1/enroll", request), expect_sender="coordinator")
    p = response["payload"]
    if (response["type"] != "enroll_response" or response.get("in_reply_to") != request["msg_id"]
            or response["target"] != p.get("device_id") or not ID_RE.fullmatch(p.get("device_id", ""))
            or p.get("coordinator_fingerprint_sha256") != transport.pin
            or not isinstance(p.get("credential"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", p["credential"])):
        raise WorkerError("Invalid enrollment response")
    j.put({"url": url, "fingerprint": transport.pin, "device_id": p["device_id"], "credential": p["credential"]})
    return p["device_id"]

INFERENCE_PROBE_S = 30
FAIL_CODES = {li.InferenceDeadline: "deadline_exceeded", li.InferenceUnavailable: "executor_unavailable"}

class Worker:
    def __init__(self, j, transport, device, workspace=None, inference=None):
        self.j, self.transport, self.device, self.workspace = j, transport, device, workspace
        self.inference = inference          # li.Policy chosen by the owner, or None (default: no inference)
        self.inference_ready = False
        self.next_probe = 0.0
        self.active = None                  # the one background inference run, if any
        self.revoked = False
        self.started = False
        self.recovered = False

    def vos(self):
        if self.inference is None:
            return None
        return li.resources(self.inference, self.inference_ready, 1 if self.active else 0)

    def caps(self):
        return capabilities(self.workspace, self.inference_ready, self.vos())

    def running(self):
        return [{"job_id": r["job"], "attempt": r["n"]} for r in
                self.j.db.execute("SELECT job,n FROM attempts WHERE status IN ('pending','ready','running','result')")]

    def _recover(self):
        """An inference that was running when the worker stopped is reported failed, never silently rerun.
        It had no side effects, so the coordinator may retry it on its own terms."""
        with self.j.db:
            for r in self.j.db.execute("SELECT job,n FROM attempts WHERE status='running'").fetchall():
                self.j.queue(self.device, "fail", {"job_id": r["job"], "attempt": r["n"], "side_effects": "none",
                    "error": {"code": "internal", "message": "Worker stopped during inference; not rerun locally"}})
                self.j.db.execute("UPDATE attempts SET status='result' WHERE job=? AND n=?", (r["job"], r["n"]))
        la.discard_all(self.j.path)         # staged inputs of interrupted attempts are refetched, never trusted
        self.recovered = True

    def _probe(self):
        if self.inference is None or self.active is not None or time.monotonic() < self.next_probe:
            return
        self.next_probe = time.monotonic() + INFERENCE_PROBE_S
        ready = li.model_available(self.inference)
        if ready != self.inference_ready:
            self.inference_ready = ready
            self.started = False            # re-send hello so the coordinator sees the live capability

    def _finish_active(self):
        a = self.active
        if a is None or not a["run"].done():
            return
        run, (kind, value) = a["run"], a["run"].outcome
        base = {"job_id": a["job"], "attempt": a["n"]}
        done = dict(base, result=value) if kind == "ok" else None
        if done is not None and a.get("save_output"):
            # Network call outside any journal transaction. On a lost connection the finished result stays in
            # memory and the upload is retried next cycle; a worker stop then reports the attempt as interrupted.
            try:
                done["artifacts"] = [self.transport.upload(a["job"], a["n"], OUTPUT_ARTIFACT, value["text"].encode("utf-8"))]
            except ConnectionLost:
                return
            except (WorkerError, la.ArtifactError):
                kind, value, done = "error", li.InferenceUnavailable("Generated text could not be stored as an artifact"), None
        self.active = None
        db = self.j.db
        with db:
            if run.cancelled() and kind != "ok":
                self.j.queue(self.device, "cancel_ack", dict(base, state="stopped"))
                db.execute("UPDATE attempts SET status='cancelled' WHERE job=? AND n=? AND status='running'", (a["job"], a["n"]))
            else:
                if done is not None:
                    self.j.queue(self.device, "complete", done)
                    if run.cancelled():
                        self.j.queue(self.device, "cancel_ack", dict(base, state="completed_before_cancel"))
                else:
                    known = isinstance(value, li.InferenceError)
                    self.j.queue(self.device, "fail", dict(base, side_effects="none", error={
                        "code": FAIL_CODES.get(type(value), "internal"),
                        "message": str(value)[:200] if known else "Inference failed"}))
                db.execute("UPDATE attempts SET status='result' WHERE job=? AND n=? AND status='running'", (a["job"], a["n"]))
        la.discard(la.attempt_dir(self.j.path, a["job"], a["n"]))

    def receive(self, msg):
        validate_envelope(msg, expect_sender="coordinator")
        if msg["target"] != self.device:
            raise WorkerError("Coordinator message target mismatch")
        db, typ, p = self.j.db, msg["type"], msg["payload"]
        if db.execute("SELECT 1 FROM incoming WHERE id=?", (msg["msg_id"],)).fetchone():
            return
        if typ == "revoke":
            self.revoked = True
            db.execute("INSERT OR REPLACE INTO meta VALUES('revoked','1')")
        elif typ in ("assignment", "cancel"):
            job, n = p.get("job_id"), p.get("attempt")
            if not isinstance(job, str) or not ID_RE.fullmatch(job) or type(n) is not int or not 1 <= n <= 5:
                raise WorkerError("Invalid attempt identifier")
            row = db.execute("SELECT status,assignment FROM attempts WHERE job=? AND n=?", (job,n)).fetchone()
            base = {"job_id": job, "attempt": n}
            if typ == "assignment" and not row:
                db.execute("INSERT INTO attempts VALUES(?,?,?,?)", (job,n,"pending",json.dumps(p)))
                self.j.queue(self.device, "ack", base)
            elif typ == "cancel":
                if not row:
                    db.execute("INSERT INTO attempts VALUES(?,?,?,NULL)", (job,n,"cancelled"))
                    self.j.queue(self.device,"cancel_ack",dict(base,state="not_running"))
                elif row["status"] in ("pending","ready"):
                    db.execute("UPDATE attempts SET status='cancelled' WHERE job=? AND n=?", (job,n))
                    self.j.queue(self.device,"cancel_ack",dict(base,state="stopped"))
                elif row["status"] == "running":
                    # Stop the stream; the cancel_ack (or a complete that won the race) is sent when the run ends.
                    if self.active is not None and (self.active["job"], self.active["n"]) == (job, n):
                        self.active["run"].abort()
                elif row["status"] in ("result","done"):
                    self.j.queue(self.device,"cancel_ack",dict(base,state="completed_before_cancel"))
                else:  # cancelled or abandoned: still answer, so the coordinator is not left waiting
                    self.j.queue(self.device,"cancel_ack",dict(base,state="not_running"))
            elif row and row["assignment"] is not None and json.loads(row["assignment"]) != p:
                raise WorkerError("Conflicting assignment replay")
        # Other coordinator features are unsupported and must not cause execution.
        db.execute("INSERT INTO incoming VALUES(?)", (msg["msg_id"],))

    def cycle(self):
        try:
            self._cycle()
        except ConnectionLost:
            raise                           # transient: a running generation continues and reports later
        except BaseException:
            if self.active is not None:     # revoked, pin change, Ctrl-C or a bug: stop the local generation too
                self.active["run"].abort()
            raise

    def _cycle(self):
        db = self.j.db
        if self.revoked or self.j.identity().get("revoked"):
            if self.active is not None:
                self.active["run"].abort()
            raise WorkerError("Device was revoked")
        if not self.recovered:
            self._recover()
        self._finish_active()
        self._probe()
        if not self.started:
            with db:
                self.j.queue(self.device, "hello", {"capabilities": self.caps(),
                    "app_version": "victor-linux-worker-1", "running": self.running()})
            self.started = True
        with db:
            # Keep one heartbeat in flight when disconnected.
            if not any(json.loads(r["body"])["type"] == "heartbeat" for r in db.execute("SELECT body FROM outgoing")):
                caps = self.caps()
                beat = {"device_state": caps["device_state"]}
                if "vos_resources" in caps:
                    beat["vos_resources"] = caps["vos_resources"]
                self.j.queue(self.device, "heartbeat", beat)
        rows = db.execute("SELECT id,body FROM outgoing ORDER BY rowid LIMIT 32").fetchall()
        messages = [json.loads(r["body"]) for r in rows]
        sent = {m["msg_id"]: m for m in messages}
        acks = [r["id"] for r in db.execute("SELECT id FROM incoming ORDER BY rowid LIMIT 128")]
        reply = self.transport.request("/v1/exchange", {"messages": messages, "acks": acks, "wait_s": 2})
        if not isinstance(reply.get("results"), list) or not isinstance(reply.get("messages"), list):
            raise WorkerError("Malformed exchange")
        receipts = reply["results"]
        if (not all(isinstance(r, dict) for r in receipts)
                or len(receipts) != len(sent)
                or {r.get("msg_id") for r in receipts} != set(sent)):
            raise WorkerError("Missing or duplicate exchange receipts")
        with db:
            for result in receipts:
                m = sent.get(result.get("msg_id"))
                if not m or type(result.get("ok")) is not bool:
                    raise WorkerError("Malformed exchange receipt")
                p, typ = m["payload"], m["type"]
                if typ in ("ack","complete","fail","cancel_ack"):
                    if typ == "ack":
                        db.execute("UPDATE attempts SET status=? WHERE job=? AND n=? AND status='pending'",
                                   ("ready" if result["ok"] else "abandoned", p["job_id"], p["attempt"]))
                    elif typ in ("complete","fail"):
                        db.execute("UPDATE attempts SET status='done' WHERE job=? AND n=? AND status='result'",
                                   (p["job_id"],p["attempt"]))
                elif typ in ("hello", "heartbeat") and not result["ok"]:
                    raise WorkerError("Coordinator rejected worker report")
                db.execute("DELETE FROM outgoing WHERE id=?", (m["msg_id"],))
            db.executemany("DELETE FROM incoming WHERE id=?", [(a,) for a in acks])
            for msg in reply["messages"]:
                self.receive(msg)
        if self.revoked:
            if self.active is not None:
                self.active["run"].abort()
            raise WorkerError("Device was revoked")
        # Execute only after the coordinator has accepted the attempt ACK. All operations
        # are bounded read-only; a crash before committing a result may repeat a read.
        # One job at a time (max_concurrent=1): nothing new starts while an inference runs.
        row = None if self.active else db.execute("SELECT * FROM attempts WHERE status='ready' ORDER BY rowid LIMIT 1").fetchone()
        if row:
            p = json.loads(row["assignment"])
            result = {"job_id": row["job"], "attempt": row["n"]}
            now = int(time.time() * 1000)
            try:
                if (type(p.get("lease_expires_ms")) is not int or p["lease_expires_ms"] <= now
                        or p.get("deadline_ms") is not None and p["deadline_ms"] <= now
                        or p.get("fence") != row["n"]):
                    raise WorkerError("Attempt lease, deadline or fence invalid")
                staged = self._stage(row, p) if p.get("inputs") else None
                if p.get("op") == li.OP:
                    self._start_inference(row, p, now, staged)
                    return
                result["result"] = execute(p, self.workspace, staged)
                typ = "complete"
            except ConnectionLost:
                raise                           # attempt stays ready; staging restarts from scratch next cycle
            except la.ArtifactError as e:
                result.update(error={"code": "bad_request", "message": str(e)[:200]}, side_effects="none")
                typ = "fail"
            except (WorkerError, li.InferenceError, OSError, UnicodeError, ValueError, TypeError):
                result.update(error={"code": "permission_denied", "message": "Read-only worker refused or could not complete operation"},
                              side_effects="none")
                typ = "fail"
            with db:
                self.j.queue(self.device, typ, result)
                db.execute("UPDATE attempts SET status='result' WHERE job=? AND n=?", (row["job"], row["n"]))
            la.discard(la.attempt_dir(self.j.path, row["job"], row["n"]))

    def _stage(self, row, p):
        if p.get("op") not in INPUT_OPS:
            raise WorkerError("This operation does not accept input artifacts")
        refs = la.check_refs(p["inputs"])
        directory = la.fresh_attempt_dir(self.j.path, row["job"], row["n"])
        try:
            for ref in refs:
                self.transport.download(ref, directory)
        except BaseException:
            la.discard(directory)
            raise
        return directory

    def _start_inference(self, row, p, now_ms, staged=None):
        if (self.inference is None or not self.inference_ready or p.get("requires_root")
                or p.get("ui_exclusive")):
            raise WorkerError("Inference is not enabled on this worker")
        args = p.get("args")
        document = None
        if isinstance(args, dict) and "input" in args:
            if staged is None:
                raise WorkerError("input names an artifact this job was not given")
            document = la.read_staged(staged, args["input"], li.MAX_PROMPT_BYTES).decode("utf-8")
        body = li.validate_args(args, self.inference, document)
        seconds = self.inference.timeout_s
        if p.get("deadline_ms") is not None:
            seconds = min(seconds, (p["deadline_ms"] - now_ms) / 1000)
        with self.j.db:
            self.j.db.execute("UPDATE attempts SET status='running' WHERE job=? AND n=? AND status='ready'", (row["job"], row["n"]))
        run = li.Run(self.inference, body, time.monotonic() + seconds)
        self.active = {"job": row["job"], "n": row["n"], "run": run, "save_output": bool(args.get("save_output"))}
        run.start()

def inference_policy(a):
    if not a.inference_endpoint and not a.inference_model:
        return None
    if not (a.inference_endpoint and a.inference_model):
        raise WorkerError("Inference needs both --inference-endpoint and --inference-model")
    key = li.load_key(a.inference_key_file) if a.inference_key_file else None
    if a.inference_reserve_mb < 0:
        raise WorkerError("--inference-reserve-mb must be 0 or more")
    policy = li.Policy(a.inference_endpoint, a.inference_model, key, a.inference_max_tokens, a.inference_timeout,
                       a.inference_reserve_mb * 1024 * 1024)
    models = li.list_models(policy)
    if a.inference_model not in models:
        raise WorkerError("Model not served by the local endpoint. Available: " + ", ".join(models[:10]))
    return policy

def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    e = sub.add_parser("enroll")
    e.add_argument("--url", required=True); e.add_argument("--fingerprint", required=True); e.add_argument("--name", required=True)
    r = sub.add_parser("run"); r.add_argument("--workspace", type=Path)
    r.add_argument("--inference-endpoint", help="opt-in: local llama.cpp server, e.g. http://127.0.0.1:18081 (loopback only)")
    r.add_argument("--inference-model", help="the one model id (as listed by /v1/models) jobs may use")
    r.add_argument("--inference-key-file", help="private file with the server's API key, if it requires one")
    r.add_argument("--inference-max-tokens", type=int, default=li.DEFAULT_MAX_TOKENS * 2,
                   help=f"per-job generation cap (1..{li.HARD_MAX_TOKENS}, default %(default)s)")
    r.add_argument("--inference-timeout", type=int, default=li.DEFAULT_TIMEOUT_S,
                   help=f"per-job wall-clock limit in seconds (5..{li.HARD_TIMEOUT_S}, default %(default)s)")
    r.add_argument("--inference-reserve-mb", type=int, default=li.DEFAULT_RESERVE_BYTES // (1024 * 1024),
                   help="RAM kept out of the AI budget reported to the coordinator (default %(default)s MiB)")
    sub.add_parser("status")
    a = ap.parse_args(argv)
    j = None
    try:
        if os.geteuid() == 0:
            raise WorkerError("Run as the normal VictorLinux owner, never root")
        os.umask(0o077)
        info = persistence.resolve()
        if not info["durable"]:
            raise WorkerError("Persistent writable VictorLinux storage required: " + info["reason"])
        j = Journal(Path(info["path"]) / "linux-worker")
        if a.action == "enroll":
            print("Compare the coordinator certificate fingerprint with the primary PC before proceeding.")
            print("Enrolled device: " + enroll(j, a.url, a.fingerprint, a.name, getpass.getpass("Pairing secret: ")))
        elif a.action == "status":
            ident = j.identity()
            print(json.dumps({"enrolled": bool(ident.get("device_id")), "device_id": ident.get("device_id"),
                "revoked": bool(ident.get("revoked")), "pending_messages": j.db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]}, indent=2))
        else:
            ident = j.identity()
            if not ident.get("credential") or ident.get("revoked"):
                raise WorkerError("Enroll a non-revoked worker first")
            workspace = None
            if a.workspace:
                workspace = a.workspace.resolve(strict=True)
                if not workspace.is_dir() or workspace == Path("/") or workspace == Path.home().resolve():
                    raise WorkerError("Choose a dedicated workspace, not the whole filesystem or home")
            policy = inference_policy(a)
            w = Worker(j, Transport(ident["url"], ident["fingerprint"], ident["credential"]), ident["device_id"], workspace, policy)
            print("Read-only worker running. Press Ctrl-C to stop. No remote shell or root.", flush=True)
            if policy:
                print(f"Local inference enabled: model {policy.model}, at most {policy.max_tokens} tokens and "
                      f"{policy.timeout_s}s per job. Prompts and outputs are stored in the worker journal.", flush=True)
            while True:
                try:
                    w.cycle()
                except ConnectionLost:
                    time.sleep(5)
        return 0
    except KeyboardInterrupt:
        return 0
    except (WorkerError, li.InferenceError, OSError, ValueError, ProtocolError, sqlite3.Error, subprocess.SubprocessError) as e:
        print("ERROR: " + str(e), file=sys.stderr)
        return 2
    finally:
        if j is not None:
            j.close()

if __name__ == "__main__":
    sys.exit(main())
