"""Offline push-to-talk command grammar for the phone dashboard.

Turns a transcript into a typed Command. Nothing here executes anything: commands are dispatched by the GUI to
the SAME action table the manual buttons use, so authorization is identical. Transcripts and screen text never
reach a shell. If a speech model is missing, manual control is unaffected (see model_status()).
"""
from __future__ import annotations

import os
import re
import time
from dataclasses import dataclass, field
from typing import Any

ACTIONS = {"show_all": "Show all phones", "focus": "Focus", "back": "Back", "home": "Home", "recents": "Recents",
           "read_selected": "Read the selected PC text", "disconnect": "Disconnect", "release_input": "Release input"}
MIN_CONFIDENCE = 0.6
ORD = {"one": 1, "first": 1, "1": 1, "two": 2, "second": 2, "2": 2, "three": 3, "third": 3, "3": 3}
FILLER = re.compile(r"\b(please|the|my|a|on|to|of|show me|can you)\b")


@dataclass
class Phone:
    device_id: str
    nickname: str
    slot: int            # 1-based tile order


@dataclass
class Command:
    action: str
    target: str = ""     # device_id, "" for PC/global actions
    implicit_target: bool = False


@dataclass
class Ask:               # the user must choose; nothing is dispatched
    reason: str          # ambiguous | low-confidence | focus-changed | unknown
    choices: list[str] = field(default_factory=list)   # device ids (or empty)
    text: str = ""


def _norm(t: str) -> str:
    t = re.sub(r"[^a-z0-9 ]", " ", t.lower())
    return re.sub(r"\s+", " ", t).strip()


def _find_targets(t: str, phones: list[Phone]) -> list[str]:
    hits = [p.device_id for p in phones if _norm(p.nickname) and re.search(rf"\b{re.escape(_norm(p.nickname))}\b", t)]
    if hits:
        return hits
    m = re.search(r"\bphone (one|two|three|1|2|3)\b|\b(first|second|third) phone\b", t)
    if m:
        n = ORD[m.group(1) or m.group(2).replace(" phone", "")]
        return [p.device_id for p in phones if p.slot == n]
    return []


def parse(text: str, phones: list[Phone], focus_at_start: str, focus_now: str | None = None,
          confidence: float = 1.0) -> Command | Ask:
    """focus_at_start: device focused when push-to-talk began (the binding for commands with no named target)."""
    t = _norm(text)
    if not t:
        return Ask("unknown", text=text)
    if confidence < MIN_CONFIDENCE:
        return Ask("low-confidence", text=text)
    if re.search(r"\bshow (all|every)\b.*\bphones?\b|\ball (three|3|two|2) phones\b", t):
        return Command("show_all")
    if re.search(r"\bread\b.*\b(selected|selection)\b.*\b(pc|text)?\b|\bread (the )?(pc )?(screen|selected text)\b", t):
        return Command("read_selected")
    action = None
    for pat, a in ((r"\bgo back\b|\bback\b", "back"), (r"\bgo home\b|\bhome\b", "home"), (r"\brecents?\b|\brecent apps\b", "recents"),
                   (r"\bdisconnect\b", "disconnect"), (r"\brelease (the )?input\b|\brelease control\b", "release_input"),
                   (r"\bfocus\b|\benlarge\b|\bswitch to\b", "focus")):
        if re.search(pat, t):
            action = a
            break
    if action is None:
        return Ask("unknown", text=text)
    targets = _find_targets(FILLER.sub(" ", t) if False else t, phones)
    if len(targets) > 1:
        return Ask("ambiguous", targets, text)
    if len(targets) == 1:
        return Command(action, targets[0])
    if action == "focus":
        return Ask("ambiguous", [p.device_id for p in phones], text)   # focus needs a named phone
    if action == "release_input":
        return Command(action)
    # implicit target: the phone focused when the button went down; if focus moved mid-command, ask.
    if not focus_at_start or (focus_now is not None and focus_now != focus_at_start):
        return Ask("focus-changed" if focus_at_start else "ambiguous", [p.device_id for p in phones], text)
    return Command(action, focus_at_start, implicit_target=True)


class EchoGuard:
    """Prevents our own read-aloud TTS or mirrored phone playback from being recognised as commands: audio is
    ignored while output is playing and for a short tail afterwards."""
    def __init__(self, tail_s: float = 0.8, clock=time.monotonic):
        self.tail_s, self.clock = tail_s, clock
        self._playing = 0
        self._until = 0.0

    def start_output(self) -> None:
        self._playing += 1

    def end_output(self) -> None:
        self._playing = max(0, self._playing - 1)
        self._until = self.clock() + self.tail_s

    def accept_input(self) -> bool:
        return self._playing == 0 and self.clock() >= self._until


VOSK_MODELS_PAGE = "https://alphacephei.com/vosk/models"          # the Vosk project's own list (official source)
VOSK_SMALL_EN = "vosk-model-small-en-us-0.15"                      # ~40 MB English model named on that page


def default_model_dir() -> str:
    return os.environ.get("VICTOR_STT_MODEL", os.path.expanduser("~/.local/share/victorlinux/stt"))


def is_vosk_model(path: str) -> bool:
    """A Vosk model directory holds am/ and conf/ (plus graph/ etc.). Anything else is not usable."""
    return os.path.isdir(os.path.join(path, "am")) and os.path.isdir(os.path.join(path, "conf"))


def resolve_model_dir(d: str) -> str | None:
    """The model may sit directly in `d` or in exactly one sub-folder (that is how the official zip unpacks)."""
    if not os.path.isdir(d):
        return None
    if is_vosk_model(d):
        return d
    subs = [e.path for e in os.scandir(d) if e.is_dir() and is_vosk_model(e.path)]
    return subs[0] if len(subs) == 1 else None


def install_help(model_dir: str | None = None, have_vosk: bool | None = None) -> str:
    """Exact steps to get push-to-talk working. Nothing here is downloaded automatically."""
    d = model_dir or default_model_dir()
    if have_vosk is None:
        try:
            import vosk  # noqa: F401
            have_vosk = True
        except ImportError:
            have_vosk = False
    steps = []
    if not have_vosk:
        steps.append("1. Install the recogniser (offline, Apache-2.0):  pip install vosk")
    steps.append(f"{len(steps) + 1}. Download a speech model from the Vosk project's own page ({VOSK_MODELS_PAGE}), "
                 f"for example {VOSK_SMALL_EN}.zip (about 40 MB, English).")
    steps.append(f"{len(steps) + 1}. Unpack it so the folder that contains 'am' and 'conf' is inside {d}:  "
                 f"mkdir -p {d} && unzip {VOSK_SMALL_EN}.zip -d {d}")
    steps.append("Then press Talk again. Buttons and shortcuts keep working without a model. "
                 "(`victor-model-import` is for GGUF language models only; it does not import speech models.)")
    return "\n".join(steps)


def model_status(model_dir: str | None = None) -> dict[str, Any]:
    """Offline recogniser presence. The dashboard shows `help` and keeps manual control usable when missing."""
    d = model_dir or default_model_dir()
    found = resolve_model_dir(d)
    return {"installed": found is not None, "path": found or d, "searched": d,
            "help": None if found else "No offline speech model found.\n" + install_help(d)}
