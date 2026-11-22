"""Dispatch for voice AND manual controls: one action table, so a spoken command is authorised exactly like a click.

Transcripts and screen text are never passed to a shell: an action maps to a fixed adb key code on one named
serial (argv list, no shell), or to a TileManager/pcread call. Commands that need input control require the tile
to hold the input grant, same as manual buttons."""
from __future__ import annotations

import subprocess
from dataclasses import dataclass
from typing import Callable

import victorscreens as vs
import victorvoice as vv

KEYCODES = {"back": 4, "home": 3, "recents": 187}


@dataclass
class Outcome:
    ok: bool
    message: str
    ask: vv.Ask | None = None


def adb_key(serial: str, action: str) -> list[str]:
    return ["adb", "-s", serial, "shell", "input", "keyevent", str(KEYCODES[action])]


def dispatch(cmd: "vv.Command | vv.Ask", mgr: vs.TileManager, read_fn: Callable[[], str] | None = None,
             run: Callable[..., subprocess.CompletedProcess] | None = None) -> Outcome:
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=10))
    if isinstance(cmd, vv.Ask):
        return Outcome(False, "Please choose: " + cmd.reason, cmd)
    a = cmd.action
    if a == "show_all":
        return Outcome(True, f"Showing {len(mgr.tiles)} phone(s)")
    if a == "read_selected":
        return Outcome(True, read_fn() if read_fn else "Reading is not available")
    if a == "release_input":
        mgr.release_input()
        return Outcome(True, "Input released")
    try:
        tile = mgr.get(cmd.target)
    except StopIteration:
        return Outcome(False, "That phone is not on the dashboard")
    if a == "focus":
        mgr.set_focus(tile.device_id)
        return Outcome(True, f"Focused {tile.nickname}")
    if a == "disconnect":
        mgr.set_state(tile.device_id, "disconnected")
        return Outcome(True, f"Disconnected {tile.nickname}")
    if a in KEYCODES:
        # same gate as a manual click: the tile must be live, control-granted and holding input
        if mgr.route_input(tile.device_id, tile.epoch, {"kind": "key", "code": a}) is None:
            return Outcome(False, f"{tile.nickname} is view-only or input is released")
        r = run(adb_key(tile.device_id, a))
        return Outcome(r.returncode == 0, f"{a.title()} sent to {tile.nickname}" if r.returncode == 0 else "adb failed")
    return Outcome(False, "Unsupported action")


# ------------------------------------------------------------------------------------ pointer / keyboard events
# Manual pointer and keyboard input uses the SAME gate as a spoken or clicked Back/Home: mgr.route_input() must
# approve it (tile live, control granted, input held, epoch current) before any adb argv is built.
EDIT_KEYS = {"enter": 66, "backspace": 67, "tab": 61, "escape": 111}
SAFE_TEXT = frozenset("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.,-_@")
MAX_TEXT = 200


def sanitize_text(text: str) -> tuple[str, int]:
    """`adb shell input text` is parsed by the PHONE's shell, so only a conservative alphabet is ever sent
    (space becomes %s). Returns (safe text, number of characters dropped). Nothing typed is ever interpreted as a command."""
    out, dropped = [], 0
    for ch in text[:MAX_TEXT]:
        if ch in SAFE_TEXT:
            out.append(ch)
        elif ch == " ":
            out.append("%s")
        else:
            dropped += 1
    return "".join(out), dropped + max(0, len(text) - MAX_TEXT)


def adb_event(serial: str, ev: dict) -> list[str] | None:
    k = ev.get("kind")
    base = ["adb", "-s", serial, "shell", "input"]
    try:
        if k == "touch":
            return base + ["tap", str(int(ev["x"])), str(int(ev["y"]))]
        if k == "swipe":
            return base + ["swipe", str(int(ev["x1"])), str(int(ev["y1"])), str(int(ev["x2"])), str(int(ev["y2"])),
                           str(max(50, min(int(ev.get("ms", 250)), 3000)))]
        if k == "scroll":    # a short swipe: dy>0 scrolls content down (finger moves up)
            y2 = int(ev["y"]) - int(ev["dy"])
            return base + ["swipe", str(int(ev["x"])), str(int(ev["y"])), str(int(ev["x"])), str(max(0, y2)), "200"]
        if k == "key":
            code = KEYCODES.get(ev.get("code")) or EDIT_KEYS.get(ev.get("code"))
            return base + ["keyevent", str(code)] if code else None
        if k == "text":
            safe, _ = sanitize_text(str(ev.get("text", "")))
            return base + ["text", safe] if safe else None
    except (KeyError, TypeError, ValueError):
        return None
    return None


def send_event(mgr: vs.TileManager, serial: str, epoch: int, ev: dict,
               run: Callable[..., subprocess.CompletedProcess] | None = None) -> Outcome:
    """The only path from the dashboard's pointer/keyboard to a phone."""
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=10))
    if mgr.route_input(serial, epoch, ev) is None:
        return Outcome(False, "Input is not allowed for that phone right now")
    argv = adb_event(serial, ev)
    if argv is None:
        return Outcome(False, "That input is not supported")
    r = run(argv)
    return Outcome(r.returncode == 0, "sent" if r.returncode == 0 else "adb failed")
