"""Push-to-talk controller for the Phone GUI and the keyboard shortcut.

One object, two audio paths, one dispatch path:

  selected source  --PC mic-->    parec (opened ONLY while the control is held) -> local recogniser
                   --phone mic--> `victor-mic serve --ptt-socket` (audio never leaves that process) -> transcript
  transcript -> victorvoice.parse(...bound to the focus captured at press...) -> victordispatch.dispatch(...)

Nothing here executes a transcript. The mic is not opened when the control is up, the 15 s utterance cap and the
echo guard apply to both paths, and if the selected source changes or drops mid-utterance the utterance is
discarded instead of being completed from other audio. Audio and transcripts are kept in memory only and are
never written to logs, job queues or backups.
"""
from __future__ import annotations

import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any, Callable

import victordispatch as vd
import victormic as vm
import victorptt as vp
import victorscreens as vs
import victorvoice as vv

FRAME_BYTES = 640            # 20 ms of 16 kHz mono s16le


@dataclass
class SourcePlan:
    kind: str                # pc | phone | none
    label: str = ""
    ref: str = ""            # pc: audio node name; phone: session id
    state: str = "no-source"
    recovery: list[str] = field(default_factory=list)

    def same_source(self, other: "SourcePlan") -> bool:
        return (self.kind, self.ref) == (other.kind, other.ref)


def plan_source(res: vm.Resolution, pc_sources: list[vm.PcSource]) -> SourcePlan:
    """Turn the existing source resolution into something capturable. A muted or silenced phone is not capturable."""
    if res.delivering_kind == "pc":
        src = next((p for p in pc_sources if p.stable_id == res.delivering_ref), None)
        if src:
            return SourcePlan("pc", src.label, src.name, "ok")
        return SourcePlan("none", res.selected, "", "missing", ["Plug the microphone back in", "Or choose another in Settings > Audio > Microphone"])
    if res.delivering_kind == "phone":
        return SourcePlan("phone", res.delivering, res.delivering_ref, "ok")
    return SourcePlan("none", res.selected, "", res.state, list(res.recovery))


class PcCapture:
    """`parec` for one utterance. Started on press, terminated on release/cancel: the PC microphone stays closed
    between presses."""
    def __init__(self, source_name: str, on_pcm: Callable[[bytes], None],
                 spawn: Callable[..., Any] = subprocess.Popen):
        self.argv, self.on_pcm, self.spawn = vp.pc_capture_argv(source_name), on_pcm, spawn
        self.proc: Any = None
        self.thread: threading.Thread | None = None

    def start(self) -> None:
        self.proc = self.spawn(self.argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=0)
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    def _pump(self) -> None:
        out = self.proc.stdout
        while True:
            chunk = out.read(FRAME_BYTES)
            if not chunk:
                return
            self.on_pcm(chunk)

    def stop(self) -> None:
        p = self.proc
        if p is None:
            return
        try:
            p.terminate()
            p.wait(timeout=2)
        except Exception:                       # noqa: BLE001 - a stuck capture is killed, never left open
            try:
                p.kill()
            except Exception:                   # noqa: BLE001
                pass
        if self.thread:
            self.thread.join(timeout=2)
        self.proc = None


class PttController:
    """States: idle -> listening -> (release) -> idle. `on_state(state, message)` drives the button label and status line."""
    def __init__(self, mgr: vs.TileManager, plan_fn: Callable[[], SourcePlan],
                 recognizer_fn: Callable[[], vp.Recognizer],
                 remote: vp.RemotePttClient | None = None,
                 read_fn: Callable[[], str] | None = None,
                 run: Callable[..., Any] | None = None,
                 guard: vv.EchoGuard | None = None,
                 on_state: Callable[[str, str], None] | None = None,
                 capture_factory: Callable[[str, Callable[[bytes], None]], PcCapture] | None = None):
        self.mgr, self.plan_fn, self.recognizer_fn = mgr, plan_fn, recognizer_fn
        self.remote = remote or vp.RemotePttClient()
        self.read_fn, self.run = read_fn, run
        self.guard = guard or vv.EchoGuard()
        self.on_state = on_state or (lambda s, m: None)
        self.capture_factory = capture_factory or PcCapture
        self.state = "idle"
        self._plan: SourcePlan | None = None
        self._focus = ""
        self._session: vp.PttSession | None = None
        self._cap: PcCapture | None = None
        self._rec: vp.Recognizer | None = None
        self._lock = threading.RLock()

    # --- helpers
    def phones(self) -> list[vv.Phone]:
        return [vv.Phone(t.device_id, t.nickname, i + 1) for i, t in enumerate(self.mgr.tiles)]

    def _emit(self, state: str, msg: str) -> None:
        self.state = state
        self.on_state(state, msg)

    # --- press: bind focus, open the selected source
    def press(self) -> bool:
        with self._lock:
            if self.state == "listening":
                return True
            plan = self.plan_fn()
            if plan.kind == "none":
                self._emit("error", f"No microphone available ({plan.state}). " + " ".join(plan.recovery))
                return False
            self._focus = self.mgr.focus          # the phone the command applies to is fixed NOW
            self._plan = plan
            try:
                if plan.kind == "pc":
                    if self._rec is None:
                        self._rec = self.recognizer_fn()
                    self._session = vp.PttSession(self._rec, self.phones(), lambda: self.mgr.focus, self.guard)
                    self._session.press()
                    self._cap = self.capture_factory(plan.ref, self._session.feed)
                    self._cap.start()
                else:
                    self.remote.begin()
            except vp.RecognizerMissing as e:
                self._reset()
                self._emit("needs-model", str(e))
                return False
            except vp.SourceUnavailable as e:
                self._reset()
                self._emit("error", str(e))
                return False
            except OSError as e:
                self._reset()
                self._emit("error", f"Could not open the microphone: {e}")
                return False
            self._emit("listening", f"Listening on {plan.label}…")
            return True

    def _reset(self) -> None:
        if self._cap:
            self._cap.stop()
        self._cap, self._session, self._plan = None, None, None

    # --- cancel: source changed, window closed, release-input shortcut, etc.
    def cancel(self, reason: str = "Cancelled") -> None:
        with self._lock:
            if self.state != "listening":
                return
            plan = self._plan
            if self._cap:
                self._cap.stop()
            if plan and plan.kind == "pc" and self._session:
                self._session.cancel()
            elif plan and plan.kind == "phone":
                self.remote.cancel()
            self._reset()
            self._emit("idle", reason)

    # --- release: finish, parse against the focus bound at press, dispatch through the shared gate
    def release(self) -> vd.Outcome | None:
        with self._lock:
            if self.state != "listening" or self._plan is None:
                return None
            plan, now = self._plan, self.plan_fn()
            if not plan.same_source(now):
                # the chosen source changed or vanished mid-utterance: never finish it from other audio
                self.cancel("The microphone changed while you were speaking; nothing was sent. Try again.")
                return vd.Outcome(False, "The microphone changed while you were speaking; nothing was sent")
            self._emit("thinking", "Recognising…")
            try:
                if plan.kind == "pc":
                    if self._cap:
                        self._cap.stop()
                    cmd = self._session.release()                 # parses with focus_at_start
                else:
                    text, conf = self.remote.end()
                    cmd = vv.parse(text, self.phones(), self._focus, self.mgr.focus, conf)
            except vp.SourceUnavailable as e:
                self._reset()
                self._emit("error", str(e))
                return vd.Outcome(False, str(e))
            finally:
                self._cap = None
            self._session, self._plan = None, None
        out = vd.dispatch(cmd, self.mgr, self.read_fn, self.run)
        self._emit("idle", out.message)
        return out


def default_plan_fn(settings_path: str | None = None) -> Callable[[], SourcePlan]:
    """Plan from the owner's saved microphone choice, the live PC sources and the receiver's secret-free snapshot."""
    def fn() -> SourcePlan:
        s = vm.load_settings(settings_path)
        pc, default = vm.list_pc_sources()
        reg = vm.read_status_registry()
        return plan_source(vm.resolve(s, pc, default, reg), pc)
    return fn


class HoldKey:
    """Turns key press/release events into one press and one release despite X11 auto-repeat (which sends a
    release+press pair per repeat). The release only counts if no press follows within `grace_ms`."""
    def __init__(self, schedule: Callable[[int, Callable[[], None]], Any], cancel: Callable[[Any], None],
                 on_down: Callable[[], None], on_up: Callable[[], None], grace_ms: int = 60):
        self.schedule, self.cancel_sched, self.on_down, self.on_up, self.grace_ms = schedule, cancel, on_down, on_up, grace_ms
        self.down = False
        self._pending: Any = None

    def key_press(self) -> None:
        if self._pending is not None:
            self.cancel_sched(self._pending)
            self._pending = None
            return
        if not self.down:
            self.down = True
            self.on_down()

    def key_release(self) -> None:
        if not self.down or self._pending is not None:
            return
        self._pending = self.schedule(self.grace_ms, self._fire_up)

    def _fire_up(self) -> None:
        self._pending = None
        if self.down:
            self.down = False
            self.on_up()
