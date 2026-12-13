"""Bounded client for the llama-server already running on this machine.

The Linux worker's local-model executor: coordinator jobs reach it only as
`inference.run`, and only while the owner runs the worker with a model named.

By construction: it only ever connects to 127.0.0.1 (the caller supplies a port,
never a URL), follows no redirects or proxies, starts and downloads nothing, has
no cloud fallback and runs no commands. The owner names the one model alias that
may be used; context use, prompt, token, output and wall-clock time are all bounded.
"""
import http.client
import json
import re
import socket
import threading
import time
from dataclasses import dataclass

HOST = "127.0.0.1"
MODEL_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
MAX_PROMPT = 16 * 1024          # UTF-8 bytes
MAX_TOKENS = 512
MAX_OUTPUT = 64 * 1024          # UTF-8 bytes of generated text
MAX_SECONDS = 300
MAX_LINE = 256 * 1024           # one server-sent event
MAX_LISTING = 256 * 1024


class InferenceError(RuntimeError):
    """`code` is one of: invalid_request, unavailable, unauthorized, rejected, bad_response."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class InferenceResult:
    text: str
    finish: str     # "stop", "length", "cancelled", "timeout" or "output_limit"
    model: str


class _Watchdog:
    """Shuts the socket down on cancel or deadline, so a stalled or trickling server cannot hold us."""

    def __init__(self, sock, seconds, cancelled):
        self.reason = None
        self._sock = sock
        self._deadline = time.monotonic() + seconds
        self._cancelled = cancelled
        self._done = threading.Event()
        self._thread = threading.Thread(target=self._watch, daemon=True)

    def _watch(self):
        while not self._done.wait(0.05):
            if self._cancelled():
                self.reason = "cancelled"
            elif time.monotonic() >= self._deadline:
                self.reason = "timeout"
            else:
                continue
            try:
                self._sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass
            return

    def __enter__(self):
        self._thread.start()
        return self

    def __exit__(self, *_):
        self._done.set()
        self._thread.join()


class LocalModel:
    def __init__(self, port, model, api_key=None):
        if type(port) is not int or not 1024 <= port <= 65535:
            raise InferenceError("invalid_request", "Port must be 1024-65535")
        if not isinstance(model, str) or not MODEL_RE.fullmatch(model):
            raise InferenceError("invalid_request", "Name the owner-approved model alias")
        if api_key is not None and (not api_key.isascii() or not api_key.isprintable()):
            raise InferenceError("invalid_request", "Invalid API key")
        self.port, self.model, self._key = port, model, api_key

    def _open(self, method, path, body=None, timeout=10):
        conn = http.client.HTTPConnection(HOST, self.port, timeout=timeout)
        headers = {"Content-Type": "application/json"}
        if self._key:
            headers["Authorization"] = "Bearer " + self._key
        try:
            conn.connect()
            sock = conn.sock
            conn.request(method, path, body=body, headers=headers)
        except OSError:
            conn.close()
            raise InferenceError("unavailable", "No model server is answering on this machine") from None
        return conn, sock

    @staticmethod
    def _check_status(status):
        if status in (401, 403):
            raise InferenceError("unauthorized", "The model server refused the API key")
        if status in (400, 413):
            raise InferenceError("rejected", "The model server rejected the request (context too small?)")
        if status != 200:
            raise InferenceError("unavailable", "The model server answered HTTP %d" % status)

    def _json(self, method, path, body=None):
        """One small request to the server, returning its JSON answer."""
        conn, _ = self._open(method, path, None if body is None else json.dumps(body).encode())
        try:
            response = conn.getresponse()
            self._check_status(response.status)
            raw = response.read(MAX_LISTING + 1)
            if len(raw) > MAX_LISTING:
                raise InferenceError("bad_response", "The server's answer is too large")
            return json.loads(raw)
        except (OSError, http.client.HTTPException):
            raise InferenceError("unavailable", "The model server stopped answering") from None
        except ValueError:
            raise InferenceError("bad_response", "Unreadable response from the model server") from None
        finally:
            conn.close()

    def available(self):
        """Raise unless the server is up and currently serves the approved model."""
        listing = self._json("GET", "/v1/models")
        try:
            ids = [entry["id"] for entry in listing["data"]]
        except (KeyError, TypeError):
            raise InferenceError("bad_response", "Unreadable model list") from None
        if self.model not in ids:
            raise InferenceError("unavailable", "The approved model is not loaded")

    def check_context(self, messages, max_tokens):
        """Raise "rejected" unless the templated prompt plus `max_tokens` fits one server slot.

        The server's own template and tokenizer do the counting. A server that cannot
        report these (router mode, or the VictorLinux gateway, which does not forward
        /apply-template) is refused rather than guessed at.
        """
        props = self._json("GET", "/props")
        templated = self._json("POST", "/apply-template", {"model": self.model, "messages": messages})
        try:
            limit = props["default_generation_settings"]["n_ctx"]
            prompt = templated["prompt"]
        except (KeyError, TypeError):
            raise InferenceError("bad_response", "The server did not report its context or template") from None
        if type(limit) is not int or limit < 1 or not isinstance(prompt, str):
            raise InferenceError("bad_response", "The server did not report its context or template")
        answer = self._json("POST", "/tokenize", {"content": prompt, "add_special": True, "parse_special": True})
        tokens = answer.get("tokens") if isinstance(answer, dict) else None
        if not isinstance(tokens, list) or not tokens:
            raise InferenceError("bad_response", "The server did not count the prompt")
        if len(tokens) + max_tokens >= limit:
            raise InferenceError("rejected", "Prompt (%d tokens) plus %d new tokens does not fit the %d-token context"
                                 % (len(tokens), max_tokens, limit))

    def complete(self, prompt, max_tokens=256, seconds=120, cancelled=lambda: False):
        """Stream one chat completion. Cancel, deadline and the output cap return the text so far."""
        if (not isinstance(prompt, str) or not prompt.strip()
                or len(prompt.encode("utf-8", "replace")) > MAX_PROMPT):
            raise InferenceError("invalid_request", "Prompt must be 1 byte to 16 KiB")
        if type(max_tokens) is not int or not 1 <= max_tokens <= MAX_TOKENS:
            raise InferenceError("invalid_request", "max_tokens must be 1-%d" % MAX_TOKENS)
        if not isinstance(seconds, (int, float)) or not 0 < seconds <= MAX_SECONDS:
            raise InferenceError("invalid_request", "seconds must be above 0 and at most %d" % MAX_SECONDS)
        if cancelled():
            return InferenceResult("", "cancelled", self.model)
        self.available()
        messages = [{"role": "user", "content": prompt}]
        self.check_context(messages, max_tokens)
        if cancelled():
            return InferenceResult("", "cancelled", self.model)
        body = json.dumps({"model": self.model, "stream": True, "max_tokens": max_tokens,
                           "messages": messages}).encode()
        # The socket timeout is only a backstop; the watchdog enforces the deadline and names the reason.
        conn, sock = self._open("POST", "/v1/chat/completions", body, timeout=seconds + 5)
        parts, size, finish = [], 0, None
        watchdog = _Watchdog(sock, seconds, cancelled)
        try:
            with watchdog:
                response = conn.getresponse()
                self._check_status(response.status)
                while finish is None:
                    line = response.readline(MAX_LINE + 1)
                    if not line or len(line) > MAX_LINE:
                        break
                    if not line.startswith(b"data:"):
                        continue
                    data = line[5:].strip()
                    if data == b"[DONE]":
                        break
                    choice = json.loads(data)["choices"][0]
                    piece = choice.get("delta", {}).get("content") or ""
                    size += len(piece.encode("utf-8", "replace"))
                    if size > MAX_OUTPUT:
                        finish = "output_limit"
                        break
                    parts.append(piece)
                    finish = choice.get("finish_reason")
        except (OSError, http.client.HTTPException):
            if watchdog.reason is None:
                raise InferenceError("unavailable", "The model server stopped answering") from None
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            if watchdog.reason is None:
                raise InferenceError("bad_response", "Unreadable response from the model server") from None
        finally:
            conn.close()
        finish = finish if finish in ("stop", "length", "output_limit") else watchdog.reason
        if finish is None:
            raise InferenceError("bad_response", "The answer ended before the model finished")
        return InferenceResult("".join(parts), finish, self.model)
