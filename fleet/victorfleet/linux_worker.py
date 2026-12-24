"""Unprivileged Linux fleet worker: fixed, opt-in operations with no side effects."""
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
import random
import re
import shutil
import sqlite3
import ssl
import stat
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid
from pathlib import Path
from . import dev_jobs, linux_host, linux_resources, local_inference, node, persistence
from .protocol import envelope, validate_envelope, ERROR_CODES, ID_RE, ProtocolError

OPS = ("linux.hardware", "linux.hash_text", "linux.hash_file")
# Same name, arguments and result shape as the Android worker (droidcommand-AI FleetInferenceOperation).
INFERENCE_OP = "inference.run"
MAX_INFERENCE_PROMPT = 8192     # characters
MAX_INFERENCE_RESULT = 2000     # characters
INFERENCE_SECONDS = 120
INFERENCE_APPROVAL_SECONDS = 120  # owner must decide a gated inference.run within this window
MODEL_RECHECK_SECONDS = 60  # how often an idle worker asks its model server again whether the model is loaded
INFERENCE_APPROVAL_DIR = "inference-approvals"
# Opt-in allowlisted development jobs. Off unless the owner starts the worker with both flags.
DEV_OP = "dev.run"
DEV_APPROVAL_SECONDS = 120  # owner must decide every offered dev.run; remote jobs cannot skip this
DEV_APPROVAL_DIR = "dev-approvals"
DEV_ARG_KEYS = frozenset({"profile", "args", "timeout"})
# Opt-in: hashes the one input artifact the assignment names, then deletes the downloaded copy.
INPUT_OP = "linux.hash_input"
# Opt-in: downloads the one input artifact and uploads the same bytes back as this attempt's output named "copy".
# It exists to exercise the result-upload path end to end; it changes nothing else.
COPY_OP = "linux.copy_input"
COPY_NAME = "copy"
MAX_UPLOAD_TRIES = 3  # a coordinator refusal can look like a reset, so a lost upload is not retried forever
MAX_FILE = 16 * 1024 * 1024
MAX_RESPONSE = 2 * 1024 * 1024
# Finished attempts are kept this long past their lease; a replay after that is refused by the lease check.
RETAIN_MS = 7 * 24 * 60 * 60 * 1000
PRIVATE = tuple(ipaddress.ip_network(x) for x in
                ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "127.0.0.0/8", "fc00::/7", "::1/128"))

class WorkerError(RuntimeError):
    pass

class CoordinatorRefused(WorkerError):
    """The coordinator answered with a non-200 status. `code` is a known protocol error code, or None."""

    def __init__(self, status, code=None):
        self.status, self.code = status, code
        super().__init__("Coordinator rejected request: HTTP " + str(status) + (f" ({code})" if code else ""))


MAX_ERROR_BODY = 4096


def refusal_code(raw):
    """The protocol error code in a refusal body, only if it is one this protocol defines; free text is never echoed."""
    try:
        code = json.loads(raw).get("error", {}).get("code")
    except (ValueError, AttributeError, TypeError):
        return None
    return code if isinstance(code, str) and code in ERROR_CODES else None


class ConnectionLost(WorkerError):
    pass


class Backoff:
    """Delay before the next attempt after the coordinator could not be reached: base, doubling up to cap, each
    reduced by up to `jitter` (a fraction) so several workers do not retry in step. The delay never exceeds cap
    and is never below base * (1 - jitter). A successful cycle starts again from base. Local timing only; it
    changes no protocol message and no journal state."""

    def __init__(self, base=5.0, cap=300.0, jitter=0.2, rand=random.random):
        if not (0 < base <= cap) or not (0 <= jitter < 1):
            raise ValueError("backoff needs 0 < base <= cap and 0 <= jitter < 1")
        self.base, self.cap, self.jitter, self.rand, self.failures = base, cap, jitter, rand, 0

    def failure(self):
        delay = min(self.cap, self.base * (2 ** min(self.failures, 30)))
        self.failures += 1
        return delay * (1 - self.jitter * self.rand())

    def success(self):
        self.failures = 0


def run_forever(w, sleep=time.sleep, backoff=None, keep_going=lambda: True):
    """The foreground worker loop. An unreachable coordinator is retried with backoff; every other error
    (revoked, pin mismatch, journal trouble) still ends the loop, exactly as before."""
    backoff = backoff or Backoff()
    while keep_going():
        try:
            w.cycle()
        except ConnectionLost:
            sleep(backoff.failure())
        else:
            backoff.success()

class Fatal(Exception):
    """A fatal coordinator error seen during a generation; it stops the worker, not just the job."""

class Refused(WorkerError):
    """A job failure reported to the coordinator with its own protocol error code."""
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code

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

    def connection(self):
        """An unconnected HTTPS client; call connect_pinned() on it before sending anything."""
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        ctx.minimum_version = ssl.TLSVersion.TLSv1_2
        return http.client.HTTPSConnection(self.host, self.port, context=ctx, timeout=20)

    def connect_pinned(self, c):
        # A pinned self-signed peer is checked BEFORE any secret, header or payload is sent.
        c.connect()
        got = hashlib.sha256(c.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(got, self.pin):
            raise WorkerError("Coordinator certificate fingerprint changed; stop and verify independently")

    def request(self, path, body):
        c = self.connection()
        try:
            self.connect_pinned(c)
            headers = {"Content-Type": "application/json"}
            if self.credential:
                headers["Authorization"] = "Bearer " + self.credential
            c.request("POST", path, json.dumps(body, allow_nan=False).encode(), headers)
            response = c.getresponse()
            if response.status in (401, 403):
                raise WorkerError("Coordinator rejected enrollment or device credential; stop")
            if response.status >= 500:
                raise ConnectionLost("Coordinator unavailable")
            if response.status != 200:
                raise CoordinatorRefused(response.status, refusal_code(response.read(MAX_ERROR_BODY)))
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
        self.db = None
        try:
            fcntl.flock(self.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            for name in ("worker.db", "worker.db-wal", "worker.db-shm", "device.pem", linux_host.APPROVAL_NAME):
                p = self.path / name
                if p.exists() or p.is_symlink():
                    st = p.lstat()
                    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
                        raise WorkerError("Unsafe private worker state file")
            self.db = sqlite3.connect(self.path / "worker.db")
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.executescript("""
                CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS incoming(id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS outgoing(id TEXT PRIMARY KEY, body TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS attempts(job TEXT, n INTEGER, status TEXT NOT NULL,
                    assignment TEXT, PRIMARY KEY(job,n));
                CREATE TABLE IF NOT EXISTS copy_upload_budget(job TEXT, n INTEGER, used INTEGER NOT NULL,
                    PRIMARY KEY(job,n), FOREIGN KEY(job,n) REFERENCES attempts(job,n) ON DELETE CASCADE);
            """)
            self.prune(int(time.time() * 1000))
        except BaseException:
            try:
                if self.db is not None:
                    self.db.close()
            except sqlite3.Error:
                # Preserve the original startup error.
                pass
            finally:
                os.close(self.lock)
            raise

    def prune(self, now_ms):
        """Drop old finished attempts. Unfinished ones and cancel markers without an assignment stay."""
        with self.db:
            rows = self.db.execute("SELECT job,n,assignment FROM attempts WHERE assignment IS NOT NULL "
                                   "AND status IN ('done','abandoned','cancelled')").fetchall()
            old = []
            for r in rows:
                try:
                    lease = json.loads(r["assignment"]).get("lease_expires_ms")
                except (ValueError, AttributeError):
                    # A damaged row is kept for the owner to inspect; it must not stop the worker starting.
                    continue
                if type(lease) is int and lease < now_ms - RETAIN_MS:
                    old.append((r["job"], r["n"]))
            self.db.executemany("DELETE FROM attempts WHERE job=? AND n=?", old)
        return len(old)

    def copy_upload_tries(self, job, n):
        row = self.db.execute("SELECT used FROM copy_upload_budget WHERE job=? AND n=?", (job, n)).fetchone()
        return row["used"] if row else 0

    def reserve_copy_upload(self, job, n):
        # Commit before touching the output transport. A killed worker must not regain a try.
        with self.db:
            row = self.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
            if not row or row["status"] != "ready":
                raise WorkerError("Copy attempt no longer ready")
            used = self.copy_upload_tries(job, n)
            if used >= MAX_UPLOAD_TRIES:
                raise WorkerError("Copy upload budget exhausted")
            self.db.execute(
                "INSERT INTO copy_upload_budget VALUES(?,?,?) "
                "ON CONFLICT(job,n) DO UPDATE SET used=excluded.used", (job, n, used + 1))
        return used + 1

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

def inference_approval_reason(args):
    """Coordinator-visible summary. Names the model and sizes; never includes the prompt text."""
    args = args if isinstance(args, dict) else {}
    model_id = args.get("model_id") if isinstance(args.get("model_id"), str) else ""
    prompt = args.get("prompt") if isinstance(args.get("prompt"), str) else ""
    max_tokens = args.get("max_tokens", 256)
    if type(max_tokens) is not int:
        max_tokens = 256
    reason = "inference.run model=%s prompt_chars=%d max_tokens=%d" % (model_id[:80], len(prompt), max_tokens)
    return reason[:256]


def _decision_path(state_dir, dirname, job, n):
    if not isinstance(job, str) or not ID_RE.fullmatch(job) or type(n) is not int or not 1 <= n <= 5:
        raise WorkerError("Invalid attempt identifier")
    return Path(state_dir) / dirname / ("%s.%d" % (job, n))


def _private_named_dir(state_dir, dirname, label):
    path = Path(state_dir) / dirname
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise WorkerError(label + " approval directory must be private, owned and not a symlink")
    return path


def _write_decision(state_dir, dirname, job, n, decision, label):
    if decision not in ("approved", "denied"):
        raise WorkerError(label + " decision must be approved or denied")
    _private_named_dir(state_dir, dirname, label)
    path = _decision_path(state_dir, dirname, job, n)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        raise WorkerError("Could not record the " + label.lower() + " approval decision") from None
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, (decision + "\n").encode())
        os.fsync(fd)
    finally:
        os.close(fd)
    return path


def _read_decision(state_dir, dirname, job, n, label):
    path = _decision_path(state_dir, dirname, job, n)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise WorkerError(label + " approval decision is unreadable") from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or info.st_nlink != 1):
        raise WorkerError("Unsafe " + label.lower() + " approval decision file")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise WorkerError(label + " approval decision is unreadable") from None
    try:
        raw = os.read(fd, 32)
    finally:
        os.close(fd)
    try:
        text = raw.decode("ascii").strip()
    except UnicodeError:
        raise WorkerError("Invalid " + label.lower() + " approval decision") from None
    if text not in ("approved", "denied"):
        raise WorkerError("Invalid " + label.lower() + " approval decision")
    return text


def inference_decision_path(state_dir, job, n):
    return _decision_path(state_dir, INFERENCE_APPROVAL_DIR, job, n)


def _private_decision_dir(state_dir):
    return _private_named_dir(state_dir, INFERENCE_APPROVAL_DIR, "Inference")


def write_inference_decision(state_dir, job, n, decision):
    return _write_decision(state_dir, INFERENCE_APPROVAL_DIR, job, n, decision, "Inference")


def read_inference_decision(state_dir, job, n):
    return _read_decision(state_dir, INFERENCE_APPROVAL_DIR, job, n, "Inference")


def dev_approval_reason(args):
    """Coordinator-visible summary. Names the profile and sizes; never includes workspace paths."""
    args = args if isinstance(args, dict) else {}
    profile = args.get("profile") if isinstance(args.get("profile"), str) else ""
    extra = args.get("args") if isinstance(args.get("args"), list) else []
    timeout = args.get("timeout", dev_jobs.DEFAULT_TIMEOUT)
    if type(timeout) is not int:
        timeout = dev_jobs.DEFAULT_TIMEOUT
    reason = "dev.run profile=%s extra_args=%d timeout=%d" % (profile[:80], len(extra), timeout)
    return reason[:256]


def dev_decision_path(state_dir, job, n):
    return _decision_path(state_dir, DEV_APPROVAL_DIR, job, n)


def write_dev_decision(state_dir, job, n, decision):
    return _write_decision(state_dir, DEV_APPROVAL_DIR, job, n, decision, "Development")


def read_dev_decision(state_dir, job, n):
    return _read_decision(state_dir, DEV_APPROVAL_DIR, job, n, "Development")


def validate_dev_workspace(path):
    """Validate an owner --dev-workspace with the Stage 2A rules. Fail closed."""
    try:
        return dev_jobs.validate_workspace(path)
    except dev_jobs.JobError as exc:
        raise WorkerError(str(exc)) from None


def preflight_dev_job(workspace, args):
    """Validate the owner workspace and allowlisted argv before asking for approval."""
    profile, extra, timeout = parse_dev_args(args)
    record = validate_dev_workspace(workspace)
    try:
        dev_jobs.build_argv(profile, extra, record["checkout"])
    except dev_jobs.JobError as exc:
        raise Refused("bad_request", str(exc)[:512]) from None
    return profile, extra, timeout, record


def parse_dev_args(args):
    """Accept only a named allowlisted profile and bounded extra arguments."""
    if not isinstance(args, dict):
        raise Refused("bad_request", "dev.run arguments must be an object")
    extra_keys = set(args) - DEV_ARG_KEYS
    if extra_keys:
        raise Refused("bad_request", "dev.run accepts only profile, args and timeout")
    profile = args.get("profile")
    if not isinstance(profile, str) or profile not in dev_jobs.list_profiles():
        raise Refused("bad_request", "Unknown job profile")
    extra = args.get("args", [])
    if extra is None:
        extra = []
    if not isinstance(extra, list) or any(not isinstance(item, str) for item in extra):
        raise Refused("bad_request", "dev.run args must be a list of strings")
    timeout = args.get("timeout", dev_jobs.DEFAULT_TIMEOUT)
    if type(timeout) is not int or timeout < 1 or timeout > dev_jobs.MAX_TIMEOUT:
        raise Refused("bad_request", "Timeout must be an integer from 1 to %d seconds" % dev_jobs.MAX_TIMEOUT)
    return profile, extra, timeout


def bound_dev_timeout(timeout, assignment):
    seconds = timeout
    now = time.time()
    if assignment.get("deadline_ms") is not None:
        seconds = min(seconds, assignment["deadline_ms"] / 1000.0 - now)
    if type(assignment.get("lease_expires_ms")) is int:
        seconds = min(seconds, assignment["lease_expires_ms"] / 1000.0 - now)
    if seconds < 1:
        raise Refused("deadline_exceeded", "The development job deadline elapsed before start")
    return min(dev_jobs.MAX_TIMEOUT, max(1, int(seconds)))


def public_dev_result(receipt):
    """Bounded coordinator result. Local workspace paths and argv stay on the worker."""
    return {
        "profile": receipt["profile"],
        "exit_code": receipt["exit_code"],
        "stdout": receipt["stdout"],
        "stderr": receipt["stderr"],
        "stdout_truncated": bool(receipt["stdout_truncated"]),
        "stderr_truncated": bool(receipt["stderr_truncated"]),
        "truncated": bool(receipt["truncated"]),
        "timed_out": bool(receipt["timed_out"]),
        "cancelled": bool(receipt["cancelled"]),
        "sandbox": receipt["sandbox"],
        "network_isolated": bool(receipt["network_isolated"]),
    }


def resources_block(inference_ready, cap_bytes=None):
    """vos_resources v1 for this worker, or None if /proc/meminfo cannot be read.

    None is deliberate: a heartbeat without the block makes the coordinator stop trusting the last budget
    (`_vos_resources_missing`), so a failed read can only make inference less available, never more."""
    try:
        return linux_resources.build_report(linux_resources.read_meminfo(), inference_ready=bool(inference_ready),
                                            cap_bytes=cap_bytes)
    except linux_resources.ResourceError:
        return None

def capabilities(workspace=None, model=None, inputs=False, outputs=False, cap_bytes=None, dev_workspace=None):
    ops = {k: {"available": True, "granted": True} for k in OPS[:2]}
    if model is not None:
        try:
            model.available()
            ops[INFERENCE_OP] = {"available": True, "granted": True, "model_id": model.model}
        except local_inference.InferenceError as e:
            ops[INFERENCE_OP] = {"available": False, "granted": True, "reason": str(e)[:200]}
    if workspace is not None:
        ops[OPS[2]] = {"available": True, "granted": True}
    if inputs:
        ops[INPUT_OP] = {"available": True, "granted": True}
    if outputs:
        ops[COPY_OP] = {"available": True, "granted": True}
    if dev_workspace is not None:
        ops[DEV_OP] = {"available": True, "granted": True}
    caps = {"operations": ops, "root": {"available": False, "granted": False},
            "max_concurrent": 1, "device_state": {"free_storage_bytes": shutil.disk_usage("/").free},
            "platform": "linux"}
    if model is not None:  # only a worker that offers inference has an AI budget to report
        block = resources_block(ops[INFERENCE_OP]["available"], cap_bytes)
        if block is not None:
            caps["vos_resources"] = block
    return caps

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

def run_inference(args, model, seconds, cancelled):
    """One bounded completion by the owner's approved model. Partial answers are never reported as success."""
    extra = set(args) - {"model_id", "prompt", "max_tokens", "estimated_bytes", "min_ai_budget_bytes"}
    prompt = args.get("prompt")
    if (extra or args.get("model_id") != model.model or not isinstance(prompt, str)
            or not prompt.strip() or len(prompt) > MAX_INFERENCE_PROMPT):
        raise WorkerError("Only the approved model_id and a prompt of 1-8192 characters are accepted")
    try:
        done = model.complete(prompt, args.get("max_tokens", 256), seconds, cancelled)
    except local_inference.InferenceError as e:
        code = {"invalid_request": "bad_request", "rejected": "too_large", "unauthorized": "permission_denied",
                "unavailable": "executor_unavailable"}.get(e.code, "internal")
        raise Refused(code, str(e)) from None
    if done.finish == "timeout":
        raise Refused("deadline_exceeded", "The model did not finish in time")
    if done.finish == "cancelled":
        raise Refused("cancelled", "Cancelled")
    return {"output": done.text[:MAX_INFERENCE_RESULT],
            "truncated": done.finish != "stop" or len(done.text) > MAX_INFERENCE_RESULT}

def execute(p, workspace=None, model=None, cancelled=lambda: False):
    op, args = p.get("op"), p.get("args")
    if p.get("requires_root") or p.get("ui_exclusive") or p.get("inputs") or not isinstance(args, dict):
        raise WorkerError("Root, UI jobs, and artifact inputs are not supported")
    if op == INFERENCE_OP and model is not None:
        seconds = INFERENCE_SECONDS
        if p.get("deadline_ms") is not None:
            seconds = max(0.001, min(seconds, p["deadline_ms"] / 1000 - time.time()))
        return run_inference(args, model, seconds, cancelled)
    if op == "linux.hardware" and not args:
        return node.local_hardware()
    if op == "linux.hash_text" and set(args) == {"text"} and isinstance(args["text"], str):
        data = args["text"].encode()
        if len(data) <= 16384:
            return {"sha256": hashlib.sha256(data).hexdigest(), "bytes": len(data)}
    if op == "linux.hash_file" and workspace is not None and set(args) == {"path"}:
        return hash_workspace(workspace, args["path"])
    if op == DEV_OP:
        raise WorkerError("dev.run requires owner opt-in, a validated workspace and a local approval decision")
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
    try:
        reply = transport.request("/v1/enroll", request)
    except CoordinatorRefused as e:
        if e.code == "quota_exceeded":
            raise WorkerError("The fleet is full: the coordinator already has its maximum number of paired devices. "
                              "Revoke a device you no longer use, then enroll again (the pairing secret was not used up).") from e
        raise
    response = validate_envelope(reply, expect_sender="coordinator")
    p = response["payload"]
    if (response["type"] != "enroll_response" or response.get("in_reply_to") != request["msg_id"]
            or response["target"] != p.get("device_id") or not ID_RE.fullmatch(p.get("device_id", ""))
            or p.get("coordinator_fingerprint_sha256") != transport.pin
            or not isinstance(p.get("credential"), str) or not re.fullmatch(r"[A-Za-z0-9_-]{32,256}", p["credential"])):
        raise WorkerError("Invalid enrollment response")
    j.put({"url": url, "fingerprint": transport.pin, "device_id": p["device_id"], "credential": p["credential"]})
    return p["device_id"]

class Worker:
    def __init__(self, j, transport, device, workspace=None, model=None, inputs=False, outputs=False, ai_cap_bytes=None,
                 ai_budget_mb=None, require_inference_approval=False, inference_approver=None,
                 dev_workspace=None, allow_unsandboxed_local=False, dev_approver=None):
        if ai_budget_mb is not None:
            try:
                ai_cap_bytes = linux_resources.owner_cap_bytes(ai_budget_mb)
            except linux_resources.ResourceError as e:
                raise WorkerError("--ai-budget-mb must be a positive integer") from e
        self.ai_cap_bytes = ai_cap_bytes
        self.ai_budget_mb = ai_budget_mb
        self.j, self.transport, self.device, self.workspace = j, transport, device, workspace
        self.model, self.inputs, self.outputs = model, inputs, outputs
        self.require_inference_approval = bool(require_inference_approval)
        self.inference_approver = inference_approver
        self.dev_workspace = Path(dev_workspace) if dev_workspace is not None else None
        self.allow_unsandboxed_local = bool(allow_unsandboxed_local) and self.dev_workspace is not None
        self.dev_approver = dev_approver
        self._approval_asked = set()
        self._approval_deadlines = {}
        self._dev_approval_asked = set()
        self._dev_approval_deadlines = {}
        self.revoked = False
        self.started = False
        self.inference_ready = False
        self.generating = False     # a generation is running; the model is not asked again meanwhile
        self.running_dev = False    # a development job is running; heartbeats and cancel keep flowing
        self.next_model_check = 0.0

    def running(self):
        return [{"job_id": r["job"], "attempt": r["n"]} for r in
                self.j.db.execute("SELECT job,n FROM attempts WHERE status IN ('pending','ready','result')")]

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
                elif row["status"] in ("result","done"):
                    self.j.queue(self.device,"cancel_ack",dict(base,state="completed_before_cancel"))
                else:  # cancelled or abandoned: still answer, so the coordinator is not left waiting
                    self.j.queue(self.device,"cancel_ack",dict(base,state="not_running"))
            elif row and row["assignment"] is not None and json.loads(row["assignment"]) != p:
                raise WorkerError("Conflicting assignment replay")
        # Other coordinator features are unsupported and must not cause execution.
        db.execute("INSERT INTO incoming VALUES(?)", (msg["msg_id"],))

    def exchange(self):
        """One report/receive round trip with the coordinator. Executes nothing."""
        db = self.j.db
        if self.revoked or self.j.identity().get("revoked"):
            raise WorkerError("Device was revoked")
        if (self.started and self.model is not None and not self.generating and not self.running_dev
                and time.monotonic() >= self.next_model_check):
            # Re-ask the model server now and then. A change (model unloaded, server down, or back again)
            # is announced with a fresh hello, so placement never relies on a stale answer for long.
            self.next_model_check = time.monotonic() + MODEL_RECHECK_SECONDS
            try:
                self.model.available()
                ready = True
            except local_inference.InferenceError:
                ready = False
            if ready != self.inference_ready:
                self.started = False
        if not self.started:
            hello_caps = capabilities(self.workspace, self.model, self.inputs, self.outputs, self.ai_cap_bytes,
                                      dev_workspace=self.dev_workspace)
            # Heartbeats reuse this answer; the model is asked again every MODEL_RECHECK_SECONDS while idle.
            self.inference_ready = bool(hello_caps.get("operations", {}).get(INFERENCE_OP, {}).get("available"))
            self.next_model_check = time.monotonic() + MODEL_RECHECK_SECONDS
            with db:
                self.j.queue(self.device, "hello", {"capabilities": hello_caps,
                    "app_version": "victor-linux-worker-1", "running": self.running()})
            self.started = True
        with db:
            # Keep one heartbeat in flight when disconnected.
            if not any(json.loads(r["body"])["type"] == "heartbeat" for r in db.execute("SELECT body FROM outgoing")):
                beat = {"device_state": capabilities(self.workspace)["device_state"]}
                block = resources_block(self.inference_ready, self.ai_cap_bytes) if self.model is not None else None
                if block is not None:
                    beat["vos_resources"] = block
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
            raise WorkerError("Device was revoked")

    def infer(self, p, job, n):
        """Generate on a second thread so heartbeats and a coordinator cancel keep flowing.

        The journal is only touched by this thread. A lost connection does not stop the model;
        a cancel, revocation, fatal coordinator error or Ctrl-C does.
        """
        stop, out = threading.Event(), {}

        def generate():
            try:
                out["result"] = execute(p, self.workspace, self.model, stop.is_set)
            except Exception as e:  # re-raised on the worker thread
                out["error"] = e

        fatal = None
        thread = threading.Thread(target=generate, daemon=True)
        self.generating = True
        thread.start()
        try:
            while True:
                thread.join(0.5)
                if not thread.is_alive():
                    break
                try:
                    self.exchange()
                except ConnectionLost:
                    continue
                except WorkerError as e:
                    fatal = e
                    break
                row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
                if row["status"] != "ready":
                    break
        finally:
            stop.set()
            thread.join()
            self.generating = False
        if fatal is not None:
            raise Fatal(fatal)
        if "error" in out:
            raise out["error"]
        return out["result"]

    def decide_inference(self, job, n, approved):
        """Record a local owner decision for a gated inference.run attempt."""
        write_inference_decision(self.j.path, job, n, "approved" if approved else "denied")

    def _inference_decision(self, job, n, summary):
        if self.inference_approver is not None:
            decision = self.inference_approver(job, n, summary)
            if decision in (None, "approved", "denied"):
                return decision
            raise WorkerError("Invalid inference approval decision")
        return read_inference_decision(self.j.path, job, n)

    def poll_inference_approval(self, p, job, n):
        """Ask the owner before calling the local model. One poll per cycle so heartbeats continue.

        Returns True when the owner approved, False when the attempt is no longer ready (cancel),
        and None while the decision is still outstanding. Denial, timeout, revoke and an unreadable
        decision fail closed without calling the model.
        """
        if self.revoked or self.j.identity().get("revoked"):
            raise WorkerError("Device was revoked")
        row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
        if not row or row["status"] != "ready":
            return False
        summary = {"job_id": job, "attempt": n, "reason": inference_approval_reason(p.get("args"))}
        key = (job, n)
        if key not in self._approval_asked:
            deadline = time.time() + INFERENCE_APPROVAL_SECONDS
            if p.get("deadline_ms") is not None:
                deadline = min(deadline, p["deadline_ms"] / 1000.0)
            if type(p.get("lease_expires_ms")) is int:
                deadline = min(deadline, p["lease_expires_ms"] / 1000.0)
            with self.j.db:
                self.j.queue(self.device, "approval_needed", summary)
            self._approval_asked.add(key)
            self._approval_deadlines[key] = deadline
            try:
                self.exchange()
            except ConnectionLost:
                pass
            except WorkerError as e:
                raise Fatal(e) from None
            row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
            if not row or row["status"] != "ready":
                return False
        try:
            decision = self._inference_decision(job, n, summary)
        except WorkerError:
            raise Refused("permission_denied", "Inference approval could not be verified") from None
        if decision == "approved":
            with self.j.db:
                self.j.queue(self.device, "progress",
                             {"job_id": job, "attempt": n, "note": "owner approved inference.run"})
            return True
        if decision == "denied":
            raise Refused("permission_denied", "Owner denied inference.run")
        if time.time() >= self._approval_deadlines.get(key, 0):
            raise Refused("permission_denied", "Inference approval timed out")
        return None

    def decide_dev(self, job, n, approved):
        """Record a local owner decision for a gated dev.run attempt."""
        write_dev_decision(self.j.path, job, n, "approved" if approved else "denied")

    def _dev_decision(self, job, n, summary):
        if self.dev_approver is not None:
            decision = self.dev_approver(job, n, summary)
            if decision in (None, "approved", "denied"):
                return decision
            raise WorkerError("Invalid development approval decision")
        return read_dev_decision(self.j.path, job, n)

    def poll_dev_approval(self, p, job, n):
        """Ask the owner before every offered dev.run. Remote jobs cannot skip this gate.

        Returns True when the owner approved, False when the attempt is no longer ready (cancel),
        and None while the decision is still outstanding. Denial, timeout, revoke and an unreadable
        decision fail closed without starting the allowlisted job.
        """
        if self.revoked or self.j.identity().get("revoked"):
            raise WorkerError("Device was revoked")
        row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
        if not row or row["status"] != "ready":
            return False
        summary = {"job_id": job, "attempt": n, "reason": dev_approval_reason(p.get("args"))}
        key = (job, n)
        if key not in self._dev_approval_asked:
            deadline = time.time() + DEV_APPROVAL_SECONDS
            if p.get("deadline_ms") is not None:
                deadline = min(deadline, p["deadline_ms"] / 1000.0)
            if type(p.get("lease_expires_ms")) is int:
                deadline = min(deadline, p["lease_expires_ms"] / 1000.0)
            with self.j.db:
                self.j.queue(self.device, "approval_needed", summary)
            self._dev_approval_asked.add(key)
            self._dev_approval_deadlines[key] = deadline
            try:
                self.exchange()
            except ConnectionLost:
                pass
            except WorkerError as e:
                raise Fatal(e) from None
            row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
            if not row or row["status"] != "ready":
                return False
        try:
            decision = self._dev_decision(job, n, summary)
        except WorkerError:
            raise Refused("permission_denied", "Development approval could not be verified") from None
        if decision == "approved":
            if self.dev_approver is None:
                # One approval starts one run. A worker that crashes while the job runs must ask again
                # after restart instead of running a possibly side-effecting job on the old approval.
                try:
                    _decision_path(self.j.path, DEV_APPROVAL_DIR, job, n).unlink()
                except FileNotFoundError:
                    pass
                except OSError:
                    raise Refused("permission_denied", "Development approval could not be consumed") from None
            with self.j.db:
                self.j.queue(self.device, "progress",
                             {"job_id": job, "attempt": n, "note": "owner approved dev.run"})
            return True
        if decision == "denied":
            raise Refused("permission_denied", "Owner denied dev.run")
        if time.time() >= self._dev_approval_deadlines.get(key, 0):
            raise Refused("permission_denied", "Development approval timed out")
        return None

    def _execute_dev(self, p, handle):
        if self.dev_workspace is None:
            raise Refused("permission_denied", "dev.run is not enabled on this worker")
        if p.get("requires_root") or p.get("ui_exclusive") or p.get("inputs"):
            raise Refused("permission_denied", "Root, UI jobs, and artifact inputs are not supported")
        profile, extra, timeout = parse_dev_args(p.get("args"))
        timeout = bound_dev_timeout(timeout, p)
        try:
            receipt = dev_jobs.run_job(
                self.dev_workspace, profile, extra, timeout=timeout,
                allow_unsandboxed_local=self.allow_unsandboxed_local, handle=handle,
            )
        except dev_jobs.JobError as exc:
            message = str(exc)
            code = "bad_request" if "Unknown job profile" in message or "Rejected" in message or "argument" in message.lower() or "profile" in message.lower() else "permission_denied"
            raise Refused(code, message[:512]) from None
        if receipt["cancelled"] or handle.cancelled:
            raise Refused("cancelled", "Cancelled")
        if receipt["timed_out"]:
            raise Refused("deadline_exceeded", "The development job did not finish in time")
        return public_dev_result(receipt)

    def run_dev(self, p, job, n):
        """Run one allowlisted development job on a second thread so heartbeats and cancel keep flowing."""
        handle, out = dev_jobs.JobHandle(), {}

        def execute_job():
            try:
                out["result"] = self._execute_dev(p, handle)
            except Exception as e:  # re-raised on the worker thread
                out["error"] = e

        fatal = None
        thread = threading.Thread(target=execute_job, daemon=True)
        self.running_dev = True
        thread.start()
        try:
            while True:
                thread.join(0.5)
                if not thread.is_alive():
                    break
                try:
                    self.exchange()
                except ConnectionLost:
                    continue
                except WorkerError as e:
                    fatal = e
                    handle.cancel()
                    break
                row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
                if row["status"] != "ready":
                    handle.cancel()
                    break
        finally:
            if thread.is_alive():
                handle.cancel()
            thread.join()
            self.running_dev = False
        if fatal is not None:
            raise Fatal(fatal)
        if "error" in out:
            raise out["error"]
        if "result" not in out:
            raise Refused("cancelled", "Cancelled")
        return out["result"]

    @staticmethod
    def _one_input(p):
        refs = p.get("inputs")
        if (p.get("requires_root") or p.get("ui_exclusive") or p.get("args") != {}
                or not isinstance(refs, list) or len(refs) != 1):
            raise WorkerError("Exactly one input and no arguments are accepted")
        return refs[0]

    def hash_input(self, p):
        """Fetch the assignment's one input, hash the verified bytes and delete them again.

        ConnectionLost is passed up so the attempt stays ready and is tried again.
        """
        from . import linux_inputs  # it imports this module
        ref = self._one_input(p)
        staging = self.j.path / "input-staging"
        shutil.rmtree(staging, ignore_errors=True)  # left by a killed process; one attempt runs at a time
        try:
            path = linux_inputs.fetch_input(self.transport, ref, staging)
            with path.open("rb") as stream:
                digest = hashlib.sha256(stream.read()).hexdigest()
            return {"sha256": digest, "bytes": path.stat().st_size}
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def copy_input(self, p, job, n):
        """Fetch the one input, upload it back as this attempt's output "copy" and return (result, artifacts).

        A lost download is retried without limit like hash_input (the cancel check ends it). There are at most
        MAX_UPLOAD_TRIES total upload starts for this attempt, even across worker restarts. The staged copy is deleted.
        """
        from . import linux_inputs, linux_outputs  # they import this module
        ref = self._one_input(p)
        staging = self.j.path / "input-staging"
        shutil.rmtree(staging, ignore_errors=True)
        try:
            if self.j.copy_upload_tries(job, n) >= MAX_UPLOAD_TRIES:
                raise WorkerError("Copy upload budget exhausted")
            path = linux_inputs.fetch_input(self.transport, ref, staging)
            data = path.read_bytes()
            artifact = {"name": COPY_NAME, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
            # A cancel or revocation may have arrived during the download. Do not
            # begin sending the artifact before processing available coordinator decisions.
            try:
                self.exchange()
            except ConnectionLost:
                raise
            except WorkerError as e:
                raise Fatal(e) from None
            row = self.j.db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (job, n)).fetchone()
            if row["status"] != "ready":
                raise WorkerError("Copy attempt cancelled before upload")
            now = int(time.time() * 1000)
            if p["lease_expires_ms"] <= now or p.get("deadline_ms") is not None and p["deadline_ms"] <= now:
                raise WorkerError("Copy lease or deadline elapsed before upload")
            tries = self.j.reserve_copy_upload(job, n)
            try:
                linux_outputs.upload_output(self.transport, job, n, path, name=COPY_NAME)
            except ConnectionLost:
                if tries >= MAX_UPLOAD_TRIES:
                    raise WorkerError("Upload to the coordinator kept failing") from None
                raise
            return {"sha256": artifact["sha256"], "bytes": artifact["size"]}, [artifact]
        finally:
            shutil.rmtree(staging, ignore_errors=True)

    def cycle(self):
        self.exchange()
        db = self.j.db
        # Execute only after the coordinator has accepted the attempt ACK. A crash may
        # repeat a read, generation, or a result upload for the same attempt.
        row = db.execute("SELECT * FROM attempts WHERE status='ready' ORDER BY rowid LIMIT 1").fetchone()
        if row:
            p = json.loads(row["assignment"])
            result = {"job_id": row["job"], "attempt": row["n"]}
            now = int(time.time() * 1000)
            try:
                if (type(p.get("lease_expires_ms")) is not int or p["lease_expires_ms"] <= now
                        or p.get("deadline_ms") is not None and p["deadline_ms"] <= now
                        or p.get("fence") != row["n"]):
                    raise WorkerError("Attempt lease, deadline or fence invalid")
                if p.get("op") == INFERENCE_OP and self.model is not None:
                    if self.require_inference_approval:
                        gate = self.poll_inference_approval(p, row["job"], row["n"])
                        if gate is not True:
                            return
                    result["result"] = self.infer(p, row["job"], row["n"])
                elif p.get("op") == DEV_OP:
                    if self.dev_workspace is None:
                        raise Refused("permission_denied", "dev.run is not enabled on this worker")
                    if p.get("requires_root") or p.get("ui_exclusive") or p.get("inputs"):
                        raise Refused("permission_denied", "Root, UI jobs, and artifact inputs are not supported")
                    preflight_dev_job(self.dev_workspace, p.get("args"))
                    gate = self.poll_dev_approval(p, row["job"], row["n"])
                    if gate is not True:
                        return
                    result["result"] = self.run_dev(p, row["job"], row["n"])
                elif p.get("op") == INPUT_OP and self.inputs:
                    result["result"] = self.hash_input(p)
                elif p.get("op") == COPY_OP and self.outputs:
                    result["result"], result["artifacts"] = self.copy_input(p, row["job"], row["n"])
                else:
                    result["result"] = execute(p, self.workspace)
                typ = "complete"
            except Fatal as e:
                raise e.args[0] from None
            except (ConnectionLost, sqlite3.Error):
                raise
            except Refused as e:
                result.update(error={"code": e.code, "message": str(e)[:512]}, side_effects="none")
                typ = "fail"
            except (WorkerError, OSError, UnicodeError, ValueError, TypeError):
                result.update(error={"code": "permission_denied", "message": "Read-only worker refused or could not complete operation"},
                              side_effects="none")
                typ = "fail"
            if typ == "fail" and p.get("op") == COPY_OP and self.j.copy_upload_tries(row["job"], row["n"]):
                # A reply can be lost after the coordinator stored the bytes.
                result["side_effects"] = "possible"
            current = db.execute("SELECT status FROM attempts WHERE job=? AND n=?", (row["job"], row["n"])).fetchone()
            if current["status"] != "ready":
                return  # cancelled while running; the cancel_ack is already queued
            with db:
                self.j.queue(self.device, typ, result)
                db.execute("UPDATE attempts SET status='result' WHERE job=? AND n=?", (row["job"], row["n"]))

def _add_policy_arguments(parser):
    parser.add_argument("--workspace", type=Path)
    parser.add_argument("--model-port", type=int, help="offer inference.run using the llama-server on 127.0.0.1:PORT")
    parser.add_argument("--model", help="the one model alias coordinator jobs may use")
    parser.add_argument("--model-key-file", type=Path, help="file holding that server's API key")
    parser.add_argument("--accept-inputs", action="store_true",
                        help="offer linux.hash_input, which downloads one job input from the coordinator")
    parser.add_argument("--accept-outputs", action="store_true",
                        help="offer linux.copy_input, which downloads one job input and uploads it back as that job's result file")
    parser.add_argument("--ai-budget-cap-mib", type=int,
                        help="owner ceiling on the AI memory budget reported to the coordinator (default: free RAM minus headroom only)")
    parser.add_argument("--ai-budget-mb", type=int,
                        help="owner AI memory cap in MiB; reported budget is min(cap, MemAvailable minus 1 GiB headroom)")
    parser.add_argument("--require-inference-approval", action="store_true",
                        help="ask the owner before each inference.run job; deny, cancel, revoke or timeout skips the local model")
    parser.add_argument("--allow-dev-jobs", action="store_true",
                        help="offer owner-approved allowlisted dev.run jobs; requires --dev-workspace")
    parser.add_argument("--dev-workspace", type=Path,
                        help="prepared Stage 2A workspace used only for allowlisted dev.run profiles")
    parser.add_argument("--allow-unsandboxed-local", action="store_true",
                        help="owner-only: run dev.run without network isolation when bwrap/unshare cannot isolate")


def _normalize_cli(argv):
    """Accept --approve-host / --revoke-host / --health as well as the subcommands."""
    args = list(sys.argv[1:] if argv is None else argv)
    aliases = {"--approve-host": "approve-host", "--revoke-host": "revoke-host", "--health": "health"}
    if args and args[0] in aliases:
        args[0] = aliases[args[0]]
    return args


def _validate_owner_caps(a):
    if getattr(a, "ai_budget_mb", None) is not None and getattr(a, "ai_budget_cap_mib", None) is not None:
        raise WorkerError("Use only one of --ai-budget-mb or --ai-budget-cap-mib")
    if getattr(a, "ai_budget_mb", None) is not None and a.ai_budget_mb <= 0:
        raise WorkerError("--ai-budget-mb must be a positive integer")
    if getattr(a, "ai_budget_cap_mib", None) is not None:
        if a.model_port is None or not 0 <= a.ai_budget_cap_mib <= 1 << 24:
            raise WorkerError("--ai-budget-cap-mib needs local inference and a value from 0 to 16777216")
    if getattr(a, "require_inference_approval", False) and (a.model_port is None or not a.model):
        raise WorkerError("--require-inference-approval needs local inference")
    allow_dev = bool(getattr(a, "allow_dev_jobs", False))
    dev_workspace = getattr(a, "dev_workspace", None)
    unsandboxed = bool(getattr(a, "allow_unsandboxed_local", False))
    if allow_dev and dev_workspace is None:
        raise WorkerError("--allow-dev-jobs needs --dev-workspace")
    if dev_workspace is not None and not allow_dev:
        raise WorkerError("--dev-workspace needs --allow-dev-jobs")
    if unsandboxed and not allow_dev:
        raise WorkerError("--allow-unsandboxed-local needs --allow-dev-jobs and --dev-workspace")


def _owner_policy(a):
    _validate_owner_caps(a)
    cap = None
    if a.ai_budget_mb is not None:
        try:
            cap = linux_resources.owner_cap_bytes(a.ai_budget_mb)
        except linux_resources.ResourceError as e:
            raise WorkerError("--ai-budget-mb must be a positive integer") from e
    elif a.ai_budget_cap_mib is not None:
        cap = a.ai_budget_cap_mib << 20
    workspace = None
    if a.workspace:
        workspace = a.workspace.resolve(strict=True)
        if not workspace.is_dir() or workspace == Path("/") or workspace == Path.home().resolve():
            raise WorkerError("Choose a dedicated workspace, not the whole filesystem or home")
    if a.model_port is not None or a.model or a.model_key_file:
        if a.model_port is None or not a.model:
            raise WorkerError("Local inference needs both --model-port and --model")
    policy = linux_host.policy_from_values(
        workspace=workspace, model_port=a.model_port, model=a.model, model_key_file=a.model_key_file,
        accept_inputs=a.accept_inputs, accept_outputs=a.accept_outputs, ai_budget_cap_mib=a.ai_budget_cap_mib)
    # linux_host.policy_digest hashes this dict; extra keys bind host approval to the new owner flags.
    if a.ai_budget_mb is not None:
        policy["ai_budget_mb"] = a.ai_budget_mb
    if a.require_inference_approval:
        policy["require_inference_approval"] = True
    if a.allow_dev_jobs:
        record = validate_dev_workspace(a.dev_workspace)
        policy["allow_dev_jobs"] = True
        policy["dev_workspace"] = str(record["workspace"])
        policy["allow_unsandboxed_local"] = bool(a.allow_unsandboxed_local)
    return workspace, cap, policy


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="action", required=True)
    e = sub.add_parser("enroll")
    e.add_argument("--url", required=True); e.add_argument("--fingerprint", required=True); e.add_argument("--name", required=True)
    r = sub.add_parser("run")
    _add_policy_arguments(r)
    r.add_argument("--require-host-approval", action="store_true",
                   help="refuse to start unless this machine has an owner-approved host binding")
    approve = sub.add_parser("approve-host", help="record owner approval for this machine and the enrolled worker state")
    _add_policy_arguments(approve)
    sub.add_parser("revoke-host", help="remove this machine's host approval without re-enabling the worker")
    inf_ok = sub.add_parser("approve-inference", help="approve one waiting inference.run attempt on this worker")
    inf_ok.add_argument("--job", required=True); inf_ok.add_argument("--attempt", type=int, default=1)
    inf_no = sub.add_parser("deny-inference", help="deny one waiting inference.run attempt on this worker")
    inf_no.add_argument("--job", required=True); inf_no.add_argument("--attempt", type=int, default=1)
    dev_ok = sub.add_parser("approve-dev", help="approve one waiting dev.run attempt on this worker")
    dev_ok.add_argument("--job", required=True); dev_ok.add_argument("--attempt", type=int, default=1)
    dev_no = sub.add_parser("deny-dev", help="deny one waiting dev.run attempt on this worker")
    dev_no.add_argument("--job", required=True); dev_no.add_argument("--attempt", type=int, default=1)
    h = sub.add_parser("health", help="report enrollment, host approval and policy without secrets")
    _add_policy_arguments(h)
    h.add_argument("--json", action="store_true", help="print health as JSON")
    sub.add_parser("status")
    a = ap.parse_args(_normalize_cli(argv))
    j = None
    try:
        if a.action in ("run", "approve-host", "health"):
            _validate_owner_caps(a)
        if os.geteuid() == 0:
            raise WorkerError("Run as the normal VictorLinux owner, never root")
        os.umask(0o077)
        info = persistence.resolve()
        if not info["durable"]:
            raise WorkerError("Persistent writable VictorLinux storage required: " + info["reason"])
        state = Path(info["path"]) / "linux-worker"
        if a.action in ("approve-inference", "deny-inference"):
            # The running worker holds worker.lock; the owner records a decision beside the journal.
            private_directory(state)
            write_inference_decision(state, a.job, a.attempt,
                                     "approved" if a.action == "approve-inference" else "denied")
            print("Inference %s for %s attempt %d." % (
                "approved" if a.action == "approve-inference" else "denied", a.job, a.attempt))
            return 0
        if a.action in ("approve-dev", "deny-dev"):
            private_directory(state)
            write_dev_decision(state, a.job, a.attempt,
                               "approved" if a.action == "approve-dev" else "denied")
            print("Development job %s for %s attempt %d." % (
                "approved" if a.action == "approve-dev" else "denied", a.job, a.attempt))
            return 0
        j = Journal(state)
        if a.action == "enroll":
            print("Compare the coordinator certificate fingerprint with the primary PC before proceeding.")
            print("Enrolled device: " + enroll(j, a.url, a.fingerprint, a.name, getpass.getpass("Pairing secret: ")))
        elif a.action == "status":
            ident = j.identity()
            print(json.dumps({"enrolled": bool(ident.get("device_id")), "device_id": ident.get("device_id"),
                "revoked": bool(ident.get("revoked")), "pending_messages": j.db.execute("SELECT COUNT(*) FROM outgoing").fetchone()[0]}, indent=2))
        elif a.action == "approve-host":
            ident = j.identity()
            if not ident.get("credential") or ident.get("revoked") or not ident.get("device_id"):
                raise WorkerError("Enroll a non-revoked worker first")
            _, _, policy = _owner_policy(a)
            linux_host.write_approval(j.path, ident["device_id"], policy)
            print("Host approved for this machine and the enrolled worker state.")
        elif a.action == "revoke-host":
            removed = linux_host.revoke_approval(j.path)
            print("Host approval revoked." if removed else "No host approval was present.")
        elif a.action == "health":
            ident = j.identity()
            policy = None
            if any((a.workspace, a.model_port, a.model, a.model_key_file, a.accept_inputs, a.accept_outputs,
                    a.ai_budget_cap_mib is not None, a.ai_budget_mb is not None, a.require_inference_approval,
                    a.allow_dev_jobs, a.dev_workspace, a.allow_unsandboxed_local)):
                _, _, policy = _owner_policy(a)
            report = linux_host.health_report(j.path, ident, policy=policy)
            if a.json:
                print(json.dumps(report, indent=2, sort_keys=True))
            else:
                print("enrolled: " + ("yes" if report["enrolled"] else "no"))
                print("device_id: " + (report["device_id"] or "-"))
                print("revoked: " + ("yes" if report["revoked"] else "no"))
                print("coordinator_pin_present: " + ("yes" if report["coordinator_pin_present"] else "no"))
                print("host_approval: " + report["host_approval"])
                print("policy: " + (json.dumps(report["policy"], sort_keys=True) if report["policy"] else "-"))
        else:
            ident = j.identity()
            if not ident.get("credential") or ident.get("revoked"):
                raise WorkerError("Enroll a non-revoked worker first")
            workspace, cap, policy = _owner_policy(a)
            if a.require_host_approval:
                # Fail closed before any coordinator URL, pin or credential is used.
                linux_host.require_host_approval(j.path, ident, policy)
            model = None
            if a.model_port is not None or a.model or a.model_key_file:
                key = a.model_key_file.read_text().strip() if a.model_key_file else None
                try:
                    model = local_inference.LocalModel(a.model_port, a.model, key)
                except local_inference.InferenceError as e:
                    raise WorkerError(str(e)) from None
            dev_workspace = None
            if a.allow_dev_jobs:
                dev_workspace = validate_dev_workspace(a.dev_workspace)["workspace"]
            w = Worker(j, Transport(ident["url"], ident["fingerprint"], ident["credential"]), ident["device_id"],
                       workspace, model, a.accept_inputs, a.accept_outputs, cap,
                       require_inference_approval=a.require_inference_approval,
                       dev_workspace=dev_workspace, allow_unsandboxed_local=a.allow_unsandboxed_local)
            if model is not None:
                print("Local inference offered with model %s (availability re-checked every %d seconds while idle)."
                      % (model.model, MODEL_RECHECK_SECONDS))
            if dev_workspace is not None:
                print("Allowlisted development jobs offered; each dev.run waits for a local owner decision.")
            print("Read-only worker running. Press Ctrl-C to stop. No remote shell or root.", flush=True)
            run_forever(w)
        return 0
    except KeyboardInterrupt:
        return 0
    except (WorkerError, linux_host.HostError, dev_jobs.JobError, OSError, ValueError, ProtocolError, sqlite3.Error, subprocess.SubprocessError) as e:
        print("ERROR: " + str(e), file=sys.stderr)
        return 2
    finally:
        if j is not None:
            j.close()

if __name__ == "__main__":
    from .linux_worker import main as package_main  # one module, so linux_inputs raises the same exception classes
    sys.exit(package_main())
