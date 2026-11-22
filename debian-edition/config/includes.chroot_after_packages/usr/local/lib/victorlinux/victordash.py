"""Phone dashboard: one, two or three Android screens in ONE dark, responsive window.

What is real here, stated plainly:
  * In-window view = `adb exec-out screencap -p` polled per phone (about 1-2 frames/second, no audio). scrcpy cannot
    be embedded in a Tk window (it has no parent-window option; it opens its own SDL window), so for smooth 30+ fps
    video the "Live" button starts scrcpy windows placed beside this one by victorscreens.scrcpy_tile_argvs.
  * Every input (click, drag, scroll, typing, Back/Home/Recents, voice) goes through victordispatch, which asks
    TileManager.route_input() first: the phone must be live, control must have been granted, this phone must hold
    input, and the event's epoch must be current. A reconnect bumps only that phone's epoch, so stale input dies and
    the other streams are untouched. View-only is the default for every phone.
  * Nothing from a screen is written to disk or logs; frames live in memory only.

DashboardCore has no Tk dependency and is what the tests exercise. open_dashboard() is the thin Tk view.
"""
from __future__ import annotations

import base64
import json
import os
import struct
import subprocess
import threading
import time
from typing import Any, Callable

import victordispatch as vd
import victorpttctl as pc
import victorscreens as vs
import victorvoice as vv

PREVIEW_INTERVAL_S = 0.7           # normal profile; the low-load profile uses 2.0 (see docs)
LOW_LOAD_INTERVAL_S = 2.0
DISCONNECT_AFTER_FAILURES = 5
DRAG_THRESHOLD_PX = 8


def screencap_argv(serial: str) -> list[str]:
    return ["adb", "-s", serial, "exec-out", "screencap", "-p"]


def png_size(data: bytes) -> tuple[int, int] | None:
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return (w, h) if 0 < w < 20000 and 0 < h < 20000 else None


def responsive_layout(mgr: vs.TileManager, w: int, h: int, gap: int = 8) -> dict[str, tuple[int, int, int, int]]:
    """Wide window: TileManager's own layout. Narrow window (portrait or < 900 px): equal rows, so phones never get thinner than tall."""
    n = len(mgr.tiles)
    if n <= 1 or w >= 900:
        return mgr.layout(w, h, gap)
    rh = (h - gap * (n - 1)) // n
    return {t.device_id: (0, i * (rh + gap), w, rh) for i, t in enumerate(mgr.tiles)}


def flow_rows(widths: list[int], avail: int, gap: int = 6) -> list[tuple[int, int]]:
    """(row, column) for each item so a toolbar wraps instead of running off the window. An item wider than the
    window still gets its own row."""
    out, row, col, used = [], 0, 0, 0
    for w in widths:
        if col and used + gap + w > avail:
            row, col, used = row + 1, 0, 0
        out.append((row, col))
        used += (gap if col else 0) + w
        col += 1
    return out


def best_scale(dev_w: int, dev_h: int, box_w: int, box_h: int) -> tuple[int, int]:
    """(zoom, subsample) so the picture is as large as fits the box without exceeding it. Tk only scales by integers,
    so shrink first (subsample) then enlarge (zoom <= 3): memory stays near the picture's own size."""
    if box_w <= 0 or box_h <= 0 or dev_w <= 0 or dev_h <= 0:
        return 1, 1
    fit = min(box_w / dev_w, box_h / dev_h)
    best = (1, max(1, int(1 / fit) + (0 if 1 / fit == int(1 / fit) else 1)))
    for z in (1, 2, 3):
        for sub in range(1, 13):
            if z / sub <= fit and z / sub > best[0] / best[1]:
                best = (z, sub)
    return best


def subsample_factor(dev_w: int, dev_h: int, box_w: int, box_h: int) -> int:
    """Integer Tk subsample so the picture fits the box (Tk cannot scale by fractions)."""
    if box_w <= 0 or box_h <= 0:
        return 1
    f = max(dev_w / box_w, dev_h / box_h)
    return max(1, int(f) if f == int(f) else int(f) + 1)


class NicknameStore:
    """Serial -> nickname, 0600, under ~/.config/victorlinux. Nicknames only; no screen content, no secrets."""
    def __init__(self, path: str | None = None):
        self.path = path or os.path.join(os.path.expanduser("~/.config/victorlinux"), "phone-nicknames.json")

    def load(self) -> dict[str, str]:
        try:
            with open(self.path, encoding="utf-8") as fh:
                d = json.load(fh)
            return {str(k): str(v)[:32] for k, v in d.items()} if isinstance(d, dict) else {}
        except (OSError, ValueError):
            return {}

    def set(self, serial: str, nickname: str) -> None:
        d = self.load()
        d[serial] = nickname.strip()[:32]
        os.makedirs(os.path.dirname(self.path), mode=0o700, exist_ok=True)
        fd = os.open(self.path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(d, fh)
        os.replace(self.path + ".tmp", self.path)


class DashboardCore:
    def __init__(self, mgr: vs.TileManager | None = None,
                 run: Callable[..., subprocess.CompletedProcess] | None = None,
                 submit: Callable[[Callable[[], None]], None] | None = None):
        self.mgr = mgr or vs.TileManager()
        self.run = run
        self.submit = submit or (lambda fn: threading.Thread(target=fn, daemon=True).start())
        self.failures: dict[str, int] = {}
        self.last_message = ""

    # ---- phones
    def add(self, serial: str, nickname: str, replace: str = "") -> vs.Tile:
        """Raises victorscreens.FourthPhone (with the tile ids) when three are showing and `replace` is empty."""
        had = {t.device_id for t in self.mgr.tiles}
        t = self.mgr.add(serial, nickname or serial, replace)
        if serial not in had:
            self.failures[serial] = 0
        return t

    def remove(self, serial: str) -> None:
        self.mgr.remove(serial)
        self.failures.pop(serial, None)

    def disconnect(self, serial: str) -> None:
        self.mgr.set_state(serial, "disconnected")

    # ---- permissions: view-only until the owner says otherwise, revocable at any time
    def allow_control(self, serial: str) -> None:
        self.mgr.get(serial).permissions = "control"

    def revoke_control(self, serial: str) -> None:
        self.mgr.get(serial).permissions = "view"
        if self.mgr.input_held == serial:
            self.mgr.release_input()
        self.mgr.get(serial).epoch += 1               # anything already queued for that phone dies

    def take_input(self, serial: str) -> bool:
        try:
            self.mgr.grant_input(serial)
            return True
        except PermissionError:
            self.last_message = "Allow control and wait for the phone to be live first"
            return False

    def release_input(self) -> None:
        self.mgr.release_input()

    # ---- frames and connection state (called from the UI thread with what the pollers produced)
    def on_frame(self, serial: str, png: bytes) -> tuple[int, int] | None:
        try:
            t = self.mgr.get(serial)
        except StopIteration:
            return None
        if t.state == "disconnected":
            return None                                # the owner disconnected it: a late frame must not revive it
        size = png_size(png)
        if size is None:
            return None
        self.failures[serial] = 0
        if t.state != "live":
            self.mgr.set_state(serial, "live")          # reconnect: this phone's epoch advances, others untouched
        w, h = size
        if (w, h) != (t.width, t.height):
            self.mgr.rotate(serial, 90 if w > h else 0, w, h)
        return size

    def on_error(self, serial: str) -> None:
        try:
            t = self.mgr.get(serial)
        except StopIteration:
            return
        if t.state == "disconnected":
            return
        n = self.failures[serial] = self.failures.get(serial, 0) + 1
        if n >= DISCONNECT_AFTER_FAILURES:
            self.mgr.set_state(serial, "disconnected")
        elif t.state != "reconnecting":
            self.mgr.set_state(serial, "reconnecting")

    # ---- input: always through victordispatch
    def key(self, serial: str, action: str) -> vd.Outcome:
        out = vd.dispatch(vv.Command(action, serial), self.mgr, run=self.run)
        self.last_message = out.message
        return out

    def event(self, serial: str, epoch: int, ev: dict) -> vd.Outcome:
        """Fire-and-forget on a worker so the UI never waits for adb; the gate is checked first, synchronously."""
        if self.mgr.route_input(serial, epoch, ev) is None:
            self.last_message = "Input is not allowed for that phone right now"
            return vd.Outcome(False, self.last_message)
        self.submit(lambda: vd.send_event(self.mgr, serial, epoch, ev, self.run))
        return vd.Outcome(True, "queued")


class Poller:
    """One preview thread per phone. It only fetches bytes and hands them to `post`; it never touches TileManager
    (the UI thread does). A slow phone cannot delay another: each has its own thread."""
    def __init__(self, serial: str, post: Callable[[str, str, bytes], None], interval: float = PREVIEW_INTERVAL_S,
                 run: Callable[..., Any] | None = None, alive: Callable[[], bool] | None = None):
        self.serial, self.post, self.interval = serial, post, interval
        self.run = run or (lambda argv: subprocess.run(argv, capture_output=True, timeout=15))
        self.alive = alive or (lambda: True)
        self._stop = threading.Event()
        self._t: threading.Thread | None = None

    def tick(self) -> None:
        try:
            r = self.run(screencap_argv(self.serial))
            ok = r.returncode == 0 and png_size(r.stdout) is not None
            self.post(self.serial, "frame" if ok else "error", r.stdout if ok else b"")
        except (OSError, subprocess.SubprocessError):
            self.post(self.serial, "error", b"")

    def start(self) -> None:
        def loop() -> None:
            while not self._stop.is_set() and self.alive():
                t0 = time.monotonic()
                self.tick()
                self._stop.wait(max(0.05, self.interval - (time.monotonic() - t0)))
        self._t = threading.Thread(target=loop, daemon=True)
        self._t.start()

    def stop(self) -> None:
        self._stop.set()


# ============================================================================================ Tk view
def open_dashboard(parent: Any = None, run: Callable[..., Any] | None = None, low_load: bool = False,
                   preload: list[tuple[str, str]] | None = None, ptt_plan: Callable[[], pc.SourcePlan] | None = None,
                   as_root: bool = False) -> Any:
    """Open the dashboard. `preload` = [(serial, nickname)]. Returns the window (call .mainloop() when as_root)."""
    import queue
    import tkinter as tk
    from tkinter import ttk

    import victorphone as ph
    import victorptt as vp

    P = ph.PALETTE
    win = tk.Tk() if as_root or parent is None else tk.Toplevel(parent)
    win.title("VictorLinux Phones")
    win.geometry("1100x760")
    win.minsize(400, 420)
    win.configure(bg=P["bg"])
    if as_root or parent is None:
        ph.apply_brand_theme(win)

    core = DashboardCore(run=run)
    nicks = NicknameStore()
    q: "queue.Queue[tuple[str, str, bytes]]" = queue.Queue(maxsize=64)
    pollers: dict[str, Poller] = {}
    views: dict[str, dict[str, Any]] = {}
    interval = LOW_LOAD_INTERVAL_S if low_load else PREVIEW_INTERVAL_S
    status = tk.StringVar(value="Add a phone to start. Every phone begins view-only.")

    # ---- Talk (push-to-talk)
    ui_q: "queue.Queue[Callable[[], None]]" = queue.Queue()      # worker threads never touch Tk: they queue closures

    def on_ptt_state(state: str, msg: str) -> None:
        def apply() -> None:
            talk_btn.configure(text="Release to send" if state == "listening" else "Hold to talk (F9)")
            status.set(msg)
            if state == "needs-model":
                show_model_help(msg)
        ui_q.put(apply)

    def show_model_help(msg: str) -> None:
        d = tk.Toplevel(win)
        d.title("Speech model needed")
        d.configure(bg=P["bg"])
        tk.Label(d, text="Push-to-talk needs an offline speech model", bg=P["bg"], fg=P["accent"], font=("Sans", 11, "bold")).pack(padx=16, pady=(14, 4), anchor="w")
        t = tk.Text(d, width=78, height=9, wrap="word", bg=P["entry"], fg=P["fg"], relief="flat")
        t.insert("end", msg)
        t.configure(state="disabled")
        t.pack(padx=16, pady=4)
        ttk.Button(d, text="Close", command=d.destroy).pack(pady=(4, 14))
        d.transient(win)

    guard = vv.EchoGuard()
    ptt = pc.PttController(core.mgr, ptt_plan or pc.default_plan_fn(), lambda: vp.VoskRecognizer(), run=run, guard=guard,
                           on_state=on_ptt_state)

    def ptt_down(_e: Any = None) -> None:
        threading.Thread(target=ptt.press, daemon=True).start()

    def ptt_up(_e: Any = None) -> None:
        threading.Thread(target=lambda: ptt.release(), daemon=True).start()

    hold = pc.HoldKey(lambda ms, fn: win.after(ms, fn), win.after_cancel, ptt_down, ptt_up)

    st_ = ttk.Style(win)
    st_.configure("Tile.TButton", padding=(8, 5))
    st_.configure("TileDanger.TButton", padding=(8, 3), background="#2A1222", foreground="#FF9DB1", bordercolor="#6E2C46")

    # ---- toolbar (wraps: see flow_rows)
    bar = tk.Frame(win, bg=P["bg"])
    bar.pack(fill="x", padx=10, pady=6)
    brand = ttk.Label(bar, text="VICTORLINUX · PHONES", style="Eyebrow.TLabel")
    add_btn = ttk.Button(bar, text="Add phone", style="Tile.TButton")
    talk_btn = ttk.Button(bar, text="Hold to talk (F9)", style="Accent.TButton")
    talk_btn.bind("<ButtonPress-1>", ptt_down)
    talk_btn.bind("<ButtonRelease-1>", ptt_up)
    rel_btn = ttk.Button(bar, text="Release input", style="Tile.TButton", command=lambda: (core.release_input(), refresh_chrome()))
    mic_btn = ttk.Button(bar, text="Mic settings", style="Tile.TButton", command=lambda: __import__("victormicgui").open_window(win))
    live_btn = ttk.Button(bar, text="Live (scrcpy)", style="Tile.TButton")
    bar_items = [brand, add_btn, talk_btn, rel_btn, mic_btn, live_btn]

    def reflow_bar(_e: Any = None) -> None:
        avail = max(bar.winfo_width(), 1)
        pos = flow_rows([w.winfo_reqwidth() for w in bar_items], avail)
        for w, (r, c) in zip(bar_items, pos):
            w.grid(row=r, column=c, padx=(0, 6), pady=2, sticky="w")
    bar.bind("<Configure>", reflow_bar)
    win.after(30, reflow_bar)

    stage = tk.Frame(win, bg=P["bg"])
    stage.pack(fill="both", expand=True, padx=8, pady=(0, 4))
    ttk.Label(win, textvariable=status, style="Status.TLabel", anchor="w").pack(fill="x", side="bottom")
    hint = ttk.Label(win, text="Hold F9 to talk · Ctrl+Shift+R releases input · phones start view-only", style="Muted.TLabel")
    hint.pack(fill="x", side="bottom", padx=10)
    win.bind("<Configure>", lambda e: hint.configure(wraplength=max(120, win.winfo_width() - 24)) if e.widget is win else None, add="+")

    # ---- tiles
    BADGE = {"live": P["ok"], "connecting": P["warn"], "reconnecting": P["warn"], "disconnected": P["bad"]}

    def make_view(serial: str) -> None:
        t = core.mgr.get(serial)
        f = tk.Frame(stage, bg=P["card"], highlightthickness=2, highlightbackground=P["border"])
        head = tk.Frame(f, bg=P["card"])
        head.pack(fill="x")
        name = tk.Label(head, text=t.nickname, bg=P["card"], fg=P["fg"], font=("Sans", 10, "bold"))
        name.pack(side="left", padx=6)
        st = tk.Label(head, text="", bg=P["card"], font=("Sans", 9, "bold"))
        st.pack(side="left")
        head2 = tk.Frame(f, bg=P["card"])
        head2.pack(fill="x")
        perm = ttk.Button(head2, text="Allow control", style="Tile.TButton")
        perm.pack(side="left", padx=2, pady=1)
        inp = ttk.Button(head2, text="Take input", style="Tile.TButton")
        inp.pack(side="left", padx=2, pady=1)
        foot = tk.Frame(f, bg=P["card"])
        foot.pack(fill="x", side="bottom")               # packed BEFORE the canvas so a short tile never squeezes it out
        canvas = tk.Canvas(f, bg=P["entry"], highlightthickness=0, width=10, height=10)
        canvas.pack(fill="both", expand=True)
        for label, act in (("◀ Back", "back"), ("● Home", "home"), ("▣ Recents", "recents")):
            ttk.Button(foot, text=label, style="Tile.TButton", command=lambda a=act, s=serial: core.key(s, a) and status.set(core.last_message)).pack(side="left", padx=2, pady=2)
        ttk.Button(head2, text="Disconnect", style="TileDanger.TButton", command=lambda s=serial: do_disconnect(s)).pack(side="right", padx=2, pady=1)
        v = {"frame": f, "canvas": canvas, "state": st, "perm": perm, "inp": inp, "photo": None, "img": None, "name": name}
        views[serial] = v
        perm.configure(command=lambda s=serial: toggle_control(s))
        inp.configure(command=lambda s=serial: toggle_input(s))
        canvas.bind("<Button-1>", lambda e, s=serial: pointer_down(s, e))
        canvas.bind("<ButtonRelease-1>", lambda e, s=serial: pointer_up(s, e))
        canvas.bind("<Button-4>", lambda e, s=serial: wheel(s, e, 1))
        canvas.bind("<Button-5>", lambda e, s=serial: wheel(s, e, -1))
        canvas.bind("<MouseWheel>", lambda e, s=serial: wheel(s, e, 1 if e.delta > 0 else -1))
        f.bind("<Button-1>", lambda e, s=serial: focus_tile(s))

    def focus_tile(serial: str) -> None:
        core.mgr.set_focus(serial)
        relayout()

    def toggle_control(serial: str) -> None:
        t = core.mgr.get(serial)
        if t.permissions == "control":
            core.revoke_control(serial)
        else:
            core.allow_control(serial)
        refresh_chrome()

    def toggle_input(serial: str) -> None:
        if core.mgr.input_held == serial:
            core.release_input()
        elif not core.take_input(serial):
            status.set(core.last_message)
        refresh_chrome()
        if core.mgr.input_held == serial:
            win.focus_set()

    def do_disconnect(serial: str) -> None:
        core.disconnect(serial)
        refresh_chrome()
        status.set(f"Disconnected {core.mgr.get(serial).nickname}")

    def refresh_chrome() -> None:
        for serial, v in views.items():
            try:
                t = core.mgr.get(serial)
            except StopIteration:
                continue
            col = BADGE.get(t.state, P["muted"])
            v["state"].configure(text=f"  {t.state.upper()} · {t.permissions.upper()}" + (" · INPUT" if core.mgr.input_held == serial else ""), fg=col)
            v["perm"].configure(text="Revoke control" if t.permissions == "control" else "Allow control")
            v["inp"].configure(text="Release input" if core.mgr.input_held == serial else "Take input",
                               state="normal" if t.permissions == "control" and t.state == "live" else "disabled")
            v["frame"].configure(highlightbackground=P["accent"] if core.mgr.focus == serial else P["border"],
                                 highlightthickness=3 if core.mgr.input_held == serial else 2)
            v["name"].configure(text=("★ " if core.mgr.focus == serial else "") + t.nickname)

    def relayout(_e: Any = None) -> None:
        w, h = max(stage.winfo_width(), 1), max(stage.winfo_height(), 1)
        for serial, (x, y, tw, th) in responsive_layout(core.mgr, w, h).items():
            if serial in views:
                views[serial]["frame"].place(x=x, y=y, width=tw, height=th)
        refresh_chrome()
        for serial in views:
            draw(serial)

    stage.bind("<Configure>", relayout)

    # ---- drawing a frame
    frames: dict[str, bytes] = {}

    def draw(serial: str) -> None:
        v, png = views.get(serial), frames.get(serial)
        if not v or not png:
            return
        t = core.mgr.get(serial)
        cw, ch = max(v["canvas"].winfo_width(), 2), max(v["canvas"].winfo_height(), 2)
        img = tk.PhotoImage(data=base64.b64encode(png))
        z, sub = best_scale(t.width, t.height, cw, ch)
        if sub > 1:
            img = img.subsample(sub, sub)
        if z > 1:
            img = img.zoom(z, z)
        v["photo"] = img                                  # keep a reference
        v["canvas"].delete("all")
        v["canvas"].create_image(cw // 2, ch // 2, image=img)
        v["scale"] = (z, sub)

    def pump() -> None:
        while True:
            try:
                ui_q.get_nowait()()
            except queue.Empty:
                break
        try:
            for _ in range(12):
                serial, kind, data = q.get_nowait()
                if serial not in views:
                    continue
                if kind == "frame":
                    if core.on_frame(serial, data):
                        frames[serial] = data
                        draw(serial)
                else:
                    core.on_error(serial)
                refresh_chrome()
        except queue.Empty:
            pass
        if win.winfo_exists():
            win.after(80, pump)

    def post(serial: str, kind: str, data: bytes) -> None:
        try:
            q.put_nowait((serial, kind, data))            # latest-wins: a full queue drops the frame, never blocks the poller
        except queue.Full:
            pass

    # ---- pointer -> device coordinates -> victordispatch
    drag: dict[str, tuple[float, float, int]] = {}

    def to_device(serial: str, e: Any) -> tuple[int, int] | None:
        v, t = views[serial], core.mgr.get(serial)
        cw, ch = v["canvas"].winfo_width(), v["canvas"].winfo_height()
        z, sub = v.get("scale", (1, 1))
        iw, ih = t.width * z // sub, t.height * z // sub
        return vs.map_point(e.x, e.y, ((cw - iw) // 2, (ch - ih) // 2, iw, ih), t.width, t.height, t.rotation) if iw else None

    def pointer_down(serial: str, e: Any) -> None:
        if core.mgr.focus != serial:
            focus_tile(serial)
        drag[serial] = (e.x, e.y, core.mgr.get(serial).epoch)       # epoch at gesture start: a reconnect mid-drag drops it

    def pointer_up(serial: str, e: Any) -> None:
        d = drag.pop(serial, None)
        if d is None:
            return
        x0, y0, epoch = d
        a, b = to_device(serial, type("E", (), {"x": x0, "y": y0})()), to_device(serial, e)
        if a is None or b is None:
            return
        moved = abs(e.x - x0) + abs(e.y - y0) > DRAG_THRESHOLD_PX
        ev = {"kind": "swipe", "x1": a[0], "y1": a[1], "x2": b[0], "y2": b[1], "ms": 250} if moved else {"kind": "touch", "x": a[0], "y": a[1]}
        out = core.event(serial, epoch, ev)
        if not out.ok:
            status.set(out.message)

    def wheel(serial: str, e: Any, direction: int) -> None:
        p = to_device(serial, e)
        t = core.mgr.get(serial)
        if p:
            out = core.event(serial, t.epoch, {"kind": "scroll", "x": p[0], "y": p[1], "dy": direction * t.height // 4})
            if not out.ok:
                status.set(out.message)

    # ---- keyboard: typed keys go to the phone that holds input; the release shortcut is never forwarded
    def on_key(e: Any) -> str | None:
        held = core.mgr.input_held
        if not held or e.widget.winfo_class() in ("TEntry", "Entry", "Text"):
            return None
        if e.keysym in ("F9",):
            return None
        t = core.mgr.get(held)
        special = {"Return": "enter", "BackSpace": "backspace", "Tab": "tab", "Escape": "escape"}.get(e.keysym)
        if special:
            core.event(held, t.epoch, {"kind": "key", "code": special})
        elif e.char and e.char.isprintable():
            safe, dropped = vd.sanitize_text(e.char)
            if safe:
                core.event(held, t.epoch, {"kind": "text", "text": e.char})
            elif dropped:
                status.set("That character is not sent (only letters, digits and . , - _ @ and space are typed on the phone)")
        return "break"

    win.bind("<KeyPress>", on_key, add="+")
    win.bind("<KeyPress-F9>", lambda e: hold.key_press())
    win.bind("<KeyRelease-F9>", lambda e: hold.key_release())
    win.bind("<Control-Shift-R>", lambda e: (core.release_input(), ptt.cancel("Input released"), refresh_chrome(), "break")[-1])
    win.bind("<Control-Shift-r>", lambda e: (core.release_input(), ptt.cancel("Input released"), refresh_chrome(), "break")[-1])

    # ---- add / replace phone
    def start_poller(serial: str) -> None:
        old = pollers.pop(serial, None)
        if old:
            old.stop()
        p = Poller(serial, post, interval, run=run and (lambda argv: run(argv)),
                   alive=lambda s=serial: s in views and core.mgr.get(s).state != "disconnected")
        pollers[serial] = p
        p.start()

    def add_phone(serial: str, nickname: str, replace: str = "") -> None:
        try:
            core.add(serial, nickname, replace)
        except vs.FourthPhone as fp:
            choose_replace(serial, nickname, fp.tiles)
            return
        if replace:
            drop_view(replace)
        if serial not in views:
            make_view(serial)
        nicks.set(serial, nickname)
        start_poller(serial)
        relayout()

    def drop_view(serial: str) -> None:
        p = pollers.pop(serial, None)
        if p:
            p.stop()
        v = views.pop(serial, None)
        frames.pop(serial, None)
        if v:
            v["frame"].destroy()

    def center(d: Any) -> None:
        d.transient(win)
        win.update_idletasks()
        d.update_idletasks()
        d.geometry(f"+{win.winfo_rootx() + max(0, (win.winfo_width() - d.winfo_reqwidth()) // 2)}+{win.winfo_rooty() + 90}")

    def choose_replace(serial: str, nickname: str, tiles: list[str]) -> None:
        d = tk.Toplevel(win)
        d.title("Three screens are showing")
        d.configure(bg=P["bg"])
        tk.Label(d, text=f"Which screen should “{nickname}” replace?", bg=P["bg"], fg=P["fg"]).pack(padx=16, pady=(14, 6))
        for s in tiles:
            ttk.Button(d, text=core.mgr.get(s).nickname, command=lambda s=s: (d.destroy(), add_phone(serial, nickname, s))).pack(fill="x", padx=16, pady=2)
        ttk.Button(d, text="Cancel", command=d.destroy).pack(pady=(8, 14))
        center(d)

    def pick_phone() -> None:
        devs, _ = ph.list_devices()
        have = {t.device_id for t in core.mgr.tiles}
        ready = [d for d in devs if d.ready and d.serial not in have]
        if not ready:
            status.set("No other authorised phone found. " + (ph.device_hint(devs) or "Connect it with USB debugging on."))
            return
        d = tk.Toplevel(win)
        d.title("Add phone")
        d.configure(bg=P["bg"])
        saved = nicks.load()
        rows: list[tuple[str, tk.StringVar]] = []
        for dev in ready:
            r = tk.Frame(d, bg=P["bg"])
            r.pack(fill="x", padx=14, pady=4)
            tk.Label(r, text=dev.serial, bg=P["bg"], fg=P["muted"], width=22, anchor="w").pack(side="left")
            sv = tk.StringVar(value=saved.get(dev.serial) or dev.model or dev.serial)
            ttk.Entry(r, textvariable=sv, width=20).pack(side="left", padx=6)
            ttk.Button(r, text="Add", command=lambda s=dev.serial, v=sv: (d.destroy(), add_phone(s, v.get().strip() or s))).pack(side="left")

    add_btn.configure(command=pick_phone)

    def go_live() -> None:
        if not core.mgr.tiles:
            return
        rooted = (win.winfo_rootx(), win.winfo_rooty())
        argvs = vs.scrcpy_tile_argvs(core.mgr, win.winfo_width(), win.winfo_height() - 90, (rooted[0], rooted[1] + 60),
                                     view_only=core.mgr.input_held == "")
        for serial, argv in argvs.items():
            subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        status.set("scrcpy windows started beside this window (close them to return to the preview).")

    live_btn.configure(command=go_live)

    def close() -> None:
        ptt.cancel("closing")
        for p in pollers.values():
            p.stop()
        win.destroy()

    win.protocol("WM_DELETE_WINDOW", close)
    for serial, nick in preload or []:
        add_phone(serial, nick)
    win.after(80, pump)
    win._dash = {"core": core, "ptt": ptt, "views": views, "add": add_phone, "q": q, "post": post, "frames": frames,   # type: ignore[attr-defined]
                 "talk": talk_btn, "refresh": refresh_chrome, "relayout": relayout, "status": status, "hold": hold}
    return win


def main(argv: list[str] | None = None) -> int:
    import sys
    try:
        win = open_dashboard(as_root=True, low_load="--low-load" in (argv or sys.argv[1:]))
    except ImportError:
        print("The dashboard needs Tk (Arch: tk; Debian: python3-tk). `victor-phone-headless` still works.", file=sys.stderr)
        return 1
    win.mainloop()
    return 0
