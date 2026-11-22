"""Offline push-to-talk: audio from the SELECTED source -> local recogniser -> grammar -> shared dispatcher.

The microphone and the controlled phone are independent: the command is bound to the focus captured when the button
went down (or to a named phone). Audio while read-aloud/mirrored playback is active is ignored (EchoGuard). Audio
is processed in memory only. If the recogniser or model is missing, `RecognizerMissing` explains how to install it
and manual control keeps working."""
from __future__ import annotations

import json
import os
from typing import Callable, Protocol

import victorvoice as vv


class RecognizerMissing(Exception):
    pass


class Recognizer(Protocol):
    def accept(self, pcm: bytes) -> None: ...
    def finish(self) -> tuple[str, float]: ...      # (text, confidence 0..1)
    def reset(self) -> None: ...


class VoskRecognizer:
    """Vosk (Apache-2.0) offline recogniser. Needs `pip install vosk` and a model directory; neither is bundled or
    downloaded automatically. UNVERIFIED with a real model in the build sandbox (the official model host was blocked)."""
    def __init__(self, model_dir: str | None = None, rate: int = 16000):
        st = vv.model_status(model_dir)
        try:
            import vosk
        except ImportError as e:
            raise RecognizerMissing("The offline recogniser is not installed.\n" + vv.install_help(model_dir, have_vosk=False)) from e
        if not st["installed"]:
            raise RecognizerMissing(st["help"])
        vosk.SetLogLevel(-1)
        self._vosk, self._model, self._rate = vosk, vosk.Model(st["path"]), rate
        self.reset()

    def reset(self) -> None:
        self._rec = self._vosk.KaldiRecognizer(self._model, self._rate)
        self._rec.SetWords(True)

    def accept(self, pcm: bytes) -> None:
        self._rec.AcceptWaveform(pcm)

    def finish(self) -> tuple[str, float]:
        r = json.loads(self._rec.FinalResult())
        words = r.get("result") or []
        conf = sum(w.get("conf", 0.0) for w in words) / len(words) if words else 0.0
        return r.get("text", ""), conf


class PttSession:
    MAX_BYTES = 16000 * 2 * 15                      # 15 s utterance cap

    def __init__(self, rec: Recognizer, phones: list[vv.Phone], focus_fn: Callable[[], str],
                 guard: vv.EchoGuard | None = None):
        self.rec, self.phones, self.focus_fn = rec, phones, focus_fn
        self.guard = guard or vv.EchoGuard()
        self.active = False
        self.focus_at_start = ""
        self._bytes = 0

    def press(self) -> None:
        self.rec.reset()
        self.active, self.focus_at_start, self._bytes = True, self.focus_fn(), 0

    def feed(self, pcm: bytes) -> None:
        if not self.active or not self.guard.accept_input() or self._bytes >= self.MAX_BYTES:
            return
        self._bytes += len(pcm)
        self.rec.accept(pcm)

    def cancel(self) -> None:
        """Source disconnected/changed/muted mid-utterance: drop it, never complete it from other audio."""
        self.active = False
        self._bytes = 0
        self.rec.reset()

    def release(self) -> "vv.Command | vv.Ask":
        if not self.active:
            return vv.Ask("unknown")
        self.active = False
        text, conf = self.rec.finish()
        return vv.parse(text, self.phones, self.focus_at_start, self.focus_fn(), conf)


def pc_capture_argv(source_name: str) -> list[str]:
    return ["parec", f"--device={source_name}", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=40"]


# ------------------------------------------------------------------------------------- phone audio: local control socket
class SourceUnavailable(Exception):
    """The selected audio source cannot deliver right now (message says what to do)."""


def default_socket_path() -> str:
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/tmp/victorlinux-{os.getuid()}"
    return os.path.join(base, "victorlinux", "ptt.sock")


class PttServer:
    """Runs next to the phone-audio receiver (`victor-mic serve --ptt-socket`). A local client (the Phone GUI or a
    shortcut) sends one line: P = start an utterance, R = finish it, X = drop it. R answers with the transcript
    and confidence ONLY; parsing, focus binding and dispatch stay with the client. Audio is recognised in memory and
    never stored; the socket is 0600 inside a 0700 directory and each peer's uid must equal ours."""
    def __init__(self, rec: Recognizer, guard: vv.EchoGuard | None = None):
        self.rec, self.guard = rec, guard or vv.EchoGuard()
        self.active = False
        self._bytes = 0
        self._lock = __import__("threading").Lock()

    def feed(self, pcm: bytes) -> None:
        with self._lock:
            if not self.active or not self.guard.accept_input() or self._bytes >= PttSession.MAX_BYTES:
                return
            self._bytes += len(pcm)
            self.rec.accept(pcm)

    def press(self) -> None:
        with self._lock:
            self.rec.reset()
            self.active, self._bytes = True, 0

    def cancel(self) -> None:
        with self._lock:
            self.active, self._bytes = False, 0
            self.rec.reset()

    def release(self) -> tuple[str, float]:
        with self._lock:
            if not self.active:
                return "", 0.0
            self.active = False
            return self.rec.finish()

    def handle_line(self, line: str) -> dict:
        c = line.strip().upper()
        if c == "P":
            self.press()
            return {"ok": True}
        if c == "R":
            text, conf = self.release()
            return {"ok": True, "text": text, "conf": conf}
        if c == "X":
            self.cancel()
            return {"ok": True}
        return {"ok": False, "error": "unknown command"}

    def serve_unix(self, path: str, stop: "Callable[[], bool] | None" = None) -> None:
        import socket
        import struct
        d = os.path.dirname(path)
        os.makedirs(d, mode=0o700, exist_ok=True)
        os.chmod(d, 0o700)
        if os.path.exists(path):
            os.unlink(path)
        ls = socket.socket(socket.AF_UNIX)
        ls.bind(path)
        os.chmod(path, 0o600)
        ls.listen(4)
        ls.settimeout(0.5)
        try:
            while not (stop and stop()):
                try:
                    conn, _ = ls.accept()
                except socket.timeout:
                    continue
                try:
                    uid = struct.unpack("3i", conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i")))[1]
                    if uid != os.getuid():
                        continue
                    conn.settimeout(20)
                    f = conn.makefile("rwb")
                    line = f.readline(16).decode("ascii", "ignore")
                    f.write((json.dumps(self.handle_line(line)) + "\n").encode())
                    f.flush()
                except OSError:
                    pass
                finally:
                    conn.close()
        finally:
            ls.close()
            try:
                os.unlink(path)
            except OSError:
                pass


class RemotePttClient:
    """Client for PttServer: the phone-microphone path of the Phone GUI / shortcut."""
    def __init__(self, path: str | None = None, timeout: float = 20.0):
        self.path, self.timeout = path or default_socket_path(), timeout

    def _call(self, cmd: str) -> dict:
        import socket
        s = socket.socket(socket.AF_UNIX)
        s.settimeout(self.timeout)
        try:
            s.connect(self.path)
            s.sendall(cmd.encode() + b"\n")
            data = s.makefile("rb").readline(65536)
        except OSError as e:
            raise SourceUnavailable("The phone microphone is not being received. Start `victor-mic serve --ptt-socket ...` "
                                    "and connect the phone, or choose a PC microphone.") from e
        finally:
            s.close()
        r = json.loads(data or b"{}")
        if not r.get("ok"):
            raise SourceUnavailable(str(r.get("error", "no answer from the receiver")))
        return r

    def begin(self) -> None:
        self._call("P")

    def end(self) -> tuple[str, float]:
        r = self._call("R")
        return str(r.get("text", "")), float(r.get("conf", 0.0))

    def cancel(self) -> None:
        try:
            self._call("X")
        except SourceUnavailable:
            pass
