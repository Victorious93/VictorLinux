"""Opt-in, bounded local-model inference for the Linux fleet worker.

The owner selects ONE local llama.cpp (OpenAI-compatible) endpoint on loopback and ONE model when starting
`victor-linux-worker run`. Jobs can only send chat messages and a few sampling limits; they cannot pick a URL,
download a model, enable tools/grammar/MCP, or reach the network. Generation is streamed so the worker can
stop it on cancellation, deadline or output cap.
"""
import hashlib
import http.client
import ipaddress
import json
import math
import os
import socket
import stat
import threading
import time
import urllib.parse

from .vos_resources import validate_vos_resources, ProtocolError as VosError

OP = "inference.linux_chat"
ROLES = ("system", "user", "assistant")
MAX_MESSAGES = 32
MAX_PROMPT_BYTES = 48 * 1024          # job args are capped at 64 KiB by the protocol
MAX_OUTPUT_CHARS = 64 * 1024          # result stays well under the 256 KiB envelope cap
DEFAULT_MAX_TOKENS = 256
HARD_MAX_TOKENS = 8192
DEFAULT_TIMEOUT_S = 120
HARD_TIMEOUT_S = 900
MAX_MODELS_BYTES = 256 * 1024
MAX_LINE_BYTES = 64 * 1024
MODEL_ID_MAX = 256
# Scheduler hints the coordinator reads (vos_resources); accepted, never forwarded to the model server.
SCHEDULER_KEYS = ("estimated_bytes", "min_ai_budget_bytes")
ARG_KEYS = {"messages", "max_tokens", "temperature", "seed", "model", "input", "save_output"} | set(SCHEDULER_KEYS)
DOCUMENT_PREFIX = "Input document:\n"
DEFAULT_RESERVE_BYTES = 1024 * 1024 * 1024


class InferenceError(RuntimeError):
    """Job refused by local policy (bad arguments)."""


class InferenceUnavailable(InferenceError):
    """Endpoint down, model not loaded, or the server answered with an error."""


class InferenceDeadline(InferenceError):
    pass


class InferenceCancelled(InferenceError):
    pass


def parse_endpoint(url):
    """Only plain HTTP on a loopback IP with an explicit port. No names, paths, credentials or remote hosts."""
    p = urllib.parse.urlsplit(url or "")
    try:
        ip = ipaddress.ip_address(p.hostname or "")
        port = p.port
    except ValueError:
        raise InferenceError("Inference endpoint must be http://127.0.0.1:PORT or http://[::1]:PORT")
    if (p.scheme != "http" or not ip.is_loopback or not port or p.username or p.password
            or p.query or p.fragment or p.path not in ("", "/")):
        raise InferenceError("Inference endpoint must be http://127.0.0.1:PORT or http://[::1]:PORT")
    return str(ip), port


def load_key(path):
    """Optional API key for a llama-server started with --api-key-file. Must be a private regular file."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(f.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077 or st.st_size > 512:
            raise InferenceError("Inference key file must be a private (0600) regular file you own, at most 512 bytes")
        key = f.read(513).decode("ascii").strip()
    if not key or any(c.isspace() for c in key):
        raise InferenceError("Inference key file is empty or malformed")
    return key


class Policy:
    def __init__(self, url, model, key=None, max_tokens=DEFAULT_MAX_TOKENS * 2, timeout_s=DEFAULT_TIMEOUT_S,
                 reserve_bytes=DEFAULT_RESERVE_BYTES):
        self.host, self.port = parse_endpoint(url)
        if not isinstance(model, str) or not 1 <= len(model) <= MODEL_ID_MAX or any(ord(c) < 32 for c in model):
            raise InferenceError("Choose the model id exactly as the local server lists it")
        if type(max_tokens) is not int or not 1 <= max_tokens <= HARD_MAX_TOKENS:
            raise InferenceError(f"--inference-max-tokens must be 1..{HARD_MAX_TOKENS}")
        if type(timeout_s) is not int or not 5 <= timeout_s <= HARD_TIMEOUT_S:
            raise InferenceError(f"--inference-timeout must be 5..{HARD_TIMEOUT_S} seconds")
        if type(reserve_bytes) is not int or not 0 <= reserve_bytes <= 1 << 50:
            raise InferenceError("--inference-reserve-mb must be a non-negative number of MiB")
        self.model, self.key, self.max_tokens, self.timeout_s = model, key, max_tokens, timeout_s
        self.reserve_bytes = reserve_bytes

    def headers(self):
        h = {"Content-Type": "application/json", "Accept": "text/event-stream, application/json"}
        if self.key:
            h["Authorization"] = "Bearer " + self.key
        return h


def validate_args(args, policy, document=None):
    """Return the exact request body sent to the local server. Anything not listed here is refused.

    `document` is the UTF-8 text of the job's `input` artifact, read by the worker from its private staging
    directory; it is sent as a user message placed just before the last message.
    """
    if not isinstance(args, dict) or not set(args) <= ARG_KEYS or "messages" not in args:
        raise InferenceError("Only messages, max_tokens, temperature, seed, model, input and save_output are accepted")
    if "save_output" in args and type(args["save_output"]) is not bool:
        raise InferenceError("save_output must be true or false")
    if ("input" in args) != (document is not None):
        raise InferenceError("input must name one of this job's input artifacts")
    msgs = args["messages"]
    if not isinstance(msgs, list) or not 1 <= len(msgs) <= MAX_MESSAGES:
        raise InferenceError(f"messages must be a list of 1..{MAX_MESSAGES} entries")
    total = 0
    clean = []
    for m in msgs:
        if (not isinstance(m, dict) or set(m) != {"role", "content"} or m["role"] not in ROLES
                or not isinstance(m["content"], str)):
            raise InferenceError("Each message needs exactly role (system/user/assistant) and text content")
        total += len(m["content"].encode("utf-8"))
        clean.append({"role": m["role"], "content": m["content"]})
    if document is not None:
        if not isinstance(document, str):
            raise InferenceError("Input document must be text")
        clean.insert(len(clean) - 1, {"role": "user", "content": DOCUMENT_PREFIX + document})
        total += len((DOCUMENT_PREFIX + document).encode("utf-8"))
    if total > MAX_PROMPT_BYTES or not any(m["role"] == "user" and m["content"].strip() for m in clean):
        raise InferenceError("Prompt is empty or larger than 48 KiB")
    if "model" in args and args["model"] != policy.model:
        raise InferenceError("This worker only serves the model its owner selected")
    max_tokens = args.get("max_tokens", min(DEFAULT_MAX_TOKENS, policy.max_tokens))
    if type(max_tokens) is not int or not 1 <= max_tokens <= policy.max_tokens:
        raise InferenceError(f"max_tokens must be 1..{policy.max_tokens} on this worker")
    body = {"model": policy.model, "messages": clean, "max_tokens": max_tokens, "stream": True}
    if "temperature" in args:
        t = args["temperature"]
        if isinstance(t, bool) or not isinstance(t, (int, float)) or not math.isfinite(t) or not 0 <= t <= 2:
            raise InferenceError("temperature must be 0..2")
        body["temperature"] = float(t)
    if "seed" in args:
        s = args["seed"]
        if type(s) is not int or not 0 <= s <= 2**31 - 1:
            raise InferenceError("seed must be a non-negative 32-bit integer")
        body["seed"] = s
    return body


def _conn(policy, timeout):
    return http.client.HTTPConnection(policy.host, policy.port, timeout=timeout)


def list_models(policy, timeout=5):
    c = _conn(policy, timeout)
    try:
        c.request("GET", "/v1/models", headers=policy.headers())
        r = c.getresponse()
        raw = r.read(MAX_MODELS_BYTES + 1)
        if r.status != 200 or len(raw) > MAX_MODELS_BYTES:
            raise InferenceUnavailable("Local model server did not list models (HTTP %d)" % r.status)
        data = json.loads(raw).get("data")
        if not isinstance(data, list):
            raise InferenceUnavailable("Local model server returned an unexpected model list")
        return [m["id"] for m in data if isinstance(m, dict) and isinstance(m.get("id"), str)]
    except (OSError, http.client.HTTPException, ValueError, AttributeError) as e:
        raise InferenceUnavailable("Local model server unreachable") from e
    finally:
        c.close()


def model_available(policy):
    try:
        return policy.model in list_models(policy)
    except InferenceUnavailable:
        return False


class Run:
    """One streamed generation. `start()` runs it on a thread; `abort()` may be called from any thread."""

    def __init__(self, policy, body, deadline_monotonic):
        self.policy, self.body, self.deadline = policy, body, deadline_monotonic
        self._cancel = threading.Event()
        self._lock = threading.Lock()
        self._conn = None
        self.outcome = None        # ("ok", result) or ("error", exception)
        self.thread = None

    def start(self):
        self.thread = threading.Thread(target=self._target, name="victor-inference", daemon=True)
        self.thread.start()
        return self

    def done(self):
        return self.thread is not None and not self.thread.is_alive()

    def abort(self):
        self._cancel.set()
        with self._lock:
            c = self._conn
        if c is not None and c.sock is not None:
            try:
                c.sock.shutdown(socket.SHUT_RDWR)   # unblocks a read in the generation thread
            except OSError:
                pass

    def cancelled(self):
        return self._cancel.is_set()

    def _target(self):
        try:
            self.outcome = ("ok", self.run())
        except BaseException as e:      # reported to the main loop; never kills the worker
            self.outcome = ("error", e)

    def _remaining(self):
        left = self.deadline - time.monotonic()
        if left <= 0:
            raise InferenceDeadline("Inference exceeded its time limit")
        return left

    def run(self):
        started = time.monotonic()
        c = _conn(self.policy, min(self._remaining(), 10))
        with self._lock:
            self._conn = c
        if self._cancel.is_set():
            raise InferenceCancelled("Cancelled before start")
        text, size, finish, usage, truncated = [], 0, None, None, False
        try:
            c.request("POST", "/v1/chat/completions", json.dumps(self.body).encode(), self.policy.headers())
            c.sock.settimeout(self._remaining())
            r = c.getresponse()
            if r.status != 200:
                r.read(4096)
                raise InferenceUnavailable("Local model server refused the request (HTTP %d)" % r.status)
            while True:
                if self._cancel.is_set():
                    raise InferenceCancelled("Cancelled")
                c.sock.settimeout(self._remaining())
                line = r.readline(MAX_LINE_BYTES + 1)   # handles chunked transfer encoding
                if not line:
                    break
                if len(line) > MAX_LINE_BYTES:
                    raise InferenceUnavailable("Local model server sent an oversized stream line")
                line = line.strip()
                if not line.startswith(b"data:"):
                    continue
                data = line[5:].strip()
                if data == b"[DONE]":
                    break
                chunk = json.loads(data)
                if isinstance(chunk.get("usage"), dict):
                    u = {k: v for k, v in chunk["usage"].items()
                         if k in ("prompt_tokens", "completion_tokens", "total_tokens") and type(v) is int and v >= 0}
                    usage = u or usage
                for ch in chunk.get("choices") or []:
                    if not isinstance(ch, dict):
                        continue
                    piece = (ch.get("delta") or {}).get("content")
                    if isinstance(piece, str) and piece:
                        room = MAX_OUTPUT_CHARS - size
                        if len(piece) > room:
                            text.append(piece[:room]); size = MAX_OUTPUT_CHARS
                            truncated, finish = True, "output_cap"
                            break
                        text.append(piece); size += len(piece)
                    if isinstance(ch.get("finish_reason"), str):
                        finish = ch["finish_reason"][:32]
                if truncated:
                    break           # closing the connection stops further generation on the server
        except (socket.timeout, TimeoutError) as e:
            raise InferenceDeadline("Inference exceeded its time limit") from e
        except (OSError, http.client.HTTPException, ValueError, AttributeError) as e:
            if self._cancel.is_set():
                raise InferenceCancelled("Cancelled") from e
            if time.monotonic() >= self.deadline:
                raise InferenceDeadline("Inference exceeded its time limit") from e
            raise InferenceUnavailable("Local model server connection failed") from e
        finally:
            with self._lock:
                self._conn = None
            c.close()
        if self._cancel.is_set():
            raise InferenceCancelled("Cancelled")
        out = "".join(text)
        result = {"model": self.policy.model, "text": out, "finish_reason": finish or "unknown",
                  "truncated": truncated, "elapsed_ms": int((time.monotonic() - started) * 1000),
                  "output_sha256": hashlib.sha256(out.encode("utf-8")).hexdigest()}
        if usage:
            result["usage"] = usage
        return result


def _meminfo(path):
    out = {}
    with open(path) as f:
        for line in f:
            k, _, rest = line.partition(":")
            parts = rest.split()
            if parts and parts[0].isdigit():
                out[k] = int(parts[0]) * (1024 if parts[1:2] == ["kB"] else 1)
    return out


def _psi(path):
    vals = {}
    try:
        with open(path) as f:
            for line in f:
                kind, *fields = line.split()
                for fld in fields:
                    k, _, v = fld.partition("=")
                    if k == "avg10":
                        vals[kind] = min(100.0, max(0.0, float(v)))
    except (OSError, ValueError):
        pass
    return vals


def resources(policy, ready, running, meminfo="/proc/meminfo", pressure="/proc/pressure/memory"):
    """The optional `vos_resources` v1 block (docs/VICTORIOUSOS_RESOURCES.md) for this Linux worker, or None.

    ai_budget_bytes is MemAvailable minus the owner's reserve. Thermal is "unknown": Linux has no portable
    severity scale, and the coordinator does not block "unknown". None means "could not measure"; the caller
    then omits the block and the coordinator stops placing inference here until a fresh report arrives.
    """
    try:
        m = _meminfo(meminfo)
        total, avail = m["MemTotal"], min(m["MemAvailable"], m["MemTotal"])
    except (OSError, KeyError, ValueError):
        return None
    v = {"schema": 1, "profile": "balanced", "thermal": "unknown", "inference_ready": bool(ready),
         "ram_total_bytes": total, "ram_available_bytes": avail,
         "ai_budget_bytes": max(0, avail - policy.reserve_bytes), "headroom_bytes": policy.reserve_bytes,
         "backends": ["llama.cpp"], "tasks_running": int(running), "gpu_memory": "unknown"}
    if "SwapTotal" in m and "SwapFree" in m:
        v["swap_total_bytes"] = m["SwapTotal"]
        v["swap_used_bytes"] = max(0, m["SwapTotal"] - m["SwapFree"])
    psi = _psi(pressure)
    if "some" in psi:
        v["psi_some_avg10"] = psi["some"]
    if "full" in psi:
        v["psi_full_avg10"] = psi["full"]
    if len(policy.model) <= 128:
        v["models"] = [{"id": policy.model}]
    try:
        return validate_vos_resources(v)
    except VosError:
        return None
