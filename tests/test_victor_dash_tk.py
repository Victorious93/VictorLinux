"""Tk dashboard end to end under a virtual display with a FAKE adb on PATH (serves PNG screenshots, records input).
Run:  xvfb-run -a /usr/bin/python3 -m pytest tests/test_victor_dash_tk.py
This proves the window, layout, tile chrome, pointer mapping and the GUI->dispatch->adb argv chain. It does not
prove behaviour against a real phone or a real adb server."""
import os, stat, sys, time
import pytest

tk = pytest.importorskip("tkinter")
if not os.environ.get("DISPLAY"):
    pytest.skip("needs a display (use xvfb-run)", allow_module_level=True)
sys.path.insert(0, os.path.dirname(__file__))
from test_victor_dash import png                      # noqa: E402
import victordash as vdash                            # noqa: E402

FAKE_ADB = """#!/bin/sh
d="$FAKE_ADB_DIR"
[ "$1" = "-s" ] || exit 0
s="$2"; shift 2
case "$1" in
  exec-out) [ -f "$d/$s.down" ] && exit 1; cat "$d/$s.png";;
  shell) shift; echo "$s $*" >> "$d/input.log";;
esac
"""


@pytest.fixture()
def fake(tmp_path, monkeypatch):
    b = tmp_path / "bin"; b.mkdir()
    (b / "adb").write_text(FAKE_ADB); (b / "adb").chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}:{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_ADB_DIR", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    for s in ("S1", "S2", "S3"):
        (tmp_path / f"{s}.png").write_bytes(png(540, 1200))
    return tmp_path


def spin(win, cond, secs=8.0):
    t0 = time.time()
    while time.time() - t0 < secs:
        win.update()
        if cond(): return True
        time.sleep(0.03)
    return False


def log(d):
    p = d / "input.log"
    return p.read_text().splitlines() if p.exists() else []


def test_three_screens_chrome_input_gate_and_reconnect(fake):
    win = vdash.open_dashboard(as_root=True, ptt_plan=lambda: __import__("victorpttctl").SourcePlan("none", "x", "", "no-source", ["Connect a phone microphone"]),
                               preload=[("S1", "Nord"), ("S2", "Pixel"), ("S3", "Fold")])
    d = win._dash; core = d["core"]
    try:
        win.update()
        assert spin(win, lambda: all(t.state == "live" for t in core.mgr.tiles))
        assert all(core.mgr.get(s).width == 540 and d["frames"].get(s) for s in ("S1", "S2", "S3"))
        # one window, three placed tiles, none overlapping the stage edge
        win.geometry("1000x700"); win.update()
        frames = [d["views"][s]["frame"] for s in ("S1", "S2", "S3")]
        assert all(f.winfo_width() > 100 and f.winfo_height() > 100 for f in frames)
        stage_w = win.winfo_children()[1].winfo_width()
        assert all(f.winfo_x() + f.winfo_width() <= stage_w + 1 for f in frames)
        # chrome shows nickname, permission, state, focus
        assert "VIEW" in d["views"]["S1"]["state"].cget("text") and "LIVE" in d["views"]["S1"]["state"].cget("text")
        assert d["views"]["S1"]["name"].cget("text").startswith("★ Nord")
        # click while view-only: refused, nothing reaches adb
        cv = d["views"]["S1"]["canvas"]
        w, h = cv.winfo_width(), cv.winfo_height()
        for ev, x, y in (("<ButtonPress-1>", w // 2, h // 2), ("<ButtonRelease-1>", w // 2, h // 2)):
            cv.event_generate(ev, x=x, y=y); win.update()
        win.update(); time.sleep(0.2)
        assert log(fake) == [] and "not allowed" in d["status"].get()
        # allow control + take input, then a click maps to the middle of the 540x1200 device
        d["views"]["S1"]["perm"].invoke(); d["views"]["S1"]["inp"].invoke(); win.update()
        assert "INPUT" in d["views"]["S1"]["state"].cget("text")
        cv.event_generate("<ButtonPress-1>", x=w // 2, y=h // 2); cv.event_generate("<ButtonRelease-1>", x=w // 2, y=h // 2); win.update()
        assert spin(win, lambda: any(" input tap " in l or l.startswith("S1 input tap") for l in log(fake)), 4)
        tap = [l for l in log(fake) if "tap" in l][-1].split()
        assert tap[0] == "S1" and abs(int(tap[-2]) - 270) < 40 and abs(int(tap[-1]) - 600) < 60, tap
        assert not any(l.startswith(("S2", "S3")) for l in log(fake))           # never fanned out
        # release-input shortcut
        win.event_generate("<Control-Shift-R>"); win.update()
        assert core.mgr.input_held == ""
        # S2 drops: only S2 changes state; S1/S3 keep streaming; S2 recovers with a new epoch
        e1, e2 = core.mgr.get("S1").epoch, core.mgr.get("S2").epoch
        (fake / "S2.down").write_text("x")
        assert spin(win, lambda: core.mgr.get("S2").state in ("reconnecting", "disconnected"))
        assert core.mgr.get("S1").state == "live" and core.mgr.get("S3").state == "live"
        (fake / "S2.down").unlink()
        assert spin(win, lambda: core.mgr.get("S2").state == "live") and core.mgr.get("S2").epoch > e2 and core.mgr.get("S1").epoch == e1
        # fourth phone: asks which tile to replace, nothing changes until the owner chooses
        (fake / "S4.png").write_bytes(png(540, 1200))
        win.update(); before = {s for s in d["views"]}
        d["add"]("S4", "Moto"); win.update()
        assert {s for s in d["views"]} == before and any(isinstance(c, tk.Toplevel) for c in win.winfo_children())
        # disconnect button
        core.disconnect("S3"); d["refresh"](); win.update()
        assert "DISCONNECTED" in d["views"]["S3"]["state"].cget("text")
        shot = os.environ.get("DASH_SHOT")
        if shot:
            win.update(); win.after(200); win.update()
            try:
                from PIL import ImageGrab
                ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(shot)
                win.geometry("420x820"); win.update(); win.after(300); win.update()
                ImageGrab.grab(xdisplay=os.environ["DISPLAY"]).save(shot.replace(".png", "-narrow.png"))
                stage = win.winfo_children()[1]
                fr = [d["views"][x]["frame"] for x in d["views"]]
                assert all(f.winfo_width() <= stage.winfo_width() for f in fr)
            except ImportError as e:                # screenshot is optional
                print("no screenshot:", e)
    finally:
        win.destroy()


def test_ptt_button_shows_model_help_when_no_model(fake, tmp_path, monkeypatch):
    import victorpttctl as pc
    monkeypatch.setenv("VICTOR_STT_MODEL", str(tmp_path / "stt"))
    win = vdash.open_dashboard(as_root=True, ptt_plan=lambda: pc.SourcePlan("pc", "USB mic", "node", "ok"), preload=[("S1", "Nord")])
    try:
        win.update()
        # press/release the real button; the real recogniser factory runs and finds no model/vosk
        d = win._dash; btn = d["talk"]
        btn.event_generate("<ButtonPress-1>"); win.update()
        assert spin(win, lambda: any(isinstance(c, tk.Toplevel) for c in win.winfo_children()), 5)
        top = [c for c in win.winfo_children() if isinstance(c, tk.Toplevel)][0]
        text = [c for c in top.winfo_children() if isinstance(c, tk.Text)][0].get("1.0", "end")
        assert "alphacephei.com/vosk/models" in text
        assert d["ptt"].state == "needs-model"
    finally:
        win.destroy()
