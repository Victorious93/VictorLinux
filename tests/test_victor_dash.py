"""Dashboard core (no display): permissions, epochs, reconnect isolation, fourth phone, input gate, text safety,
frame polling. The Tk view is exercised in test_victor_dash_tk.py (needs Tk + a display)."""
import struct, subprocess, zlib, os
import pytest
import victordash as vdash, victordispatch as vd, victorscreens as vs


def png(w=1080, h=2400):
    raw = b"".join(b"\x00" + bytes([(y * 255 // h)]) * 3 * w for y in range(h))   # cheap gradient, compresses well
    def chunk(t, d): return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + chunk(b"IDAT", zlib.compress(raw, 1)) + chunk(b"IEND", b"")


class Runner:
    def __init__(s): s.calls = []
    def __call__(s, argv): s.calls.append(argv); return subprocess.CompletedProcess(argv, 0, "", "")


def core3(run=None):
    c = vdash.DashboardCore(run=run or Runner(), submit=lambda fn: fn())
    for s, n in (("A", "Nord"), ("B", "Pixel"), ("C", "Fold")):
        c.add(s, n); c.on_frame(s, png(100, 200))
    return c


def test_png_size_and_garbage():
    assert vdash.png_size(png(30, 60)) == (30, 60)
    assert vdash.png_size(b"not a png at all, just text........") is None
    assert vdash.png_size(b"\x89PNG\r\n\x1a\n" + b"\0" * 8 + b"IHDR" + struct.pack(">II", 0, 5)) is None


def test_every_phone_starts_view_only_and_input_needs_two_explicit_steps():
    c = core3()
    assert all(t.permissions == "view" for t in c.mgr.tiles)
    assert not c.take_input("A")                                   # not granted
    c.allow_control("A"); assert c.take_input("A") and c.mgr.input_held == "A"
    assert not c.event("B", c.mgr.get("B").epoch, {"kind": "touch", "x": 1, "y": 1}).ok     # one phone's input never reaches another


def test_input_goes_only_to_the_holding_phone_with_a_fixed_argv():
    r = Runner(); c = core3(r)
    c.allow_control("B"); c.take_input("B")
    assert c.event("B", c.mgr.get("B").epoch, {"kind": "touch", "x": 10, "y": 20}).ok
    assert r.calls == [["adb", "-s", "B", "shell", "input", "tap", "10", "20"]]


def test_reconnect_isolates_streams_and_kills_stale_input():
    r = Runner(); c = core3(r)
    c.allow_control("A"); c.take_input("A")
    ea, eb = c.mgr.get("A").epoch, c.mgr.get("B").epoch
    c.on_error("A")                                                # A drops
    assert c.mgr.get("A").state == "reconnecting" and c.mgr.input_held == ""
    assert c.mgr.get("B").epoch == eb and c.mgr.get("B").state == "live"     # others untouched
    c.on_frame("A", png(100, 200))                                 # A is back
    assert c.mgr.get("A").state == "live" and c.mgr.get("A").epoch > ea
    out = c.event("A", ea, {"kind": "touch", "x": 1, "y": 1})      # queued before the drop: dropped
    assert not out.ok and r.calls == []
    assert c.mgr.input_held == ""                                  # input must be taken again explicitly


def test_repeated_failures_disconnect_and_a_late_frame_cannot_revive_it():
    c = core3()
    for _ in range(vdash.DISCONNECT_AFTER_FAILURES): c.on_error("C")
    assert c.mgr.get("C").state == "disconnected"
    assert c.on_frame("C", png(100, 200)) is None and c.mgr.get("C").state == "disconnected"


def test_owner_disconnect_and_revoke():
    c = core3(); c.allow_control("A"); c.take_input("A"); ep = c.mgr.get("A").epoch
    c.revoke_control("A")
    assert c.mgr.input_held == "" and c.mgr.get("A").permissions == "view" and c.mgr.get("A").epoch > ep
    c.disconnect("B"); assert c.mgr.get("B").state == "disconnected"


def test_fourth_phone_asks_which_tile_to_replace_and_keeps_the_others():
    c = core3()
    with pytest.raises(vs.FourthPhone) as e: c.add("D", "Moto")
    assert e.value.tiles == ["A", "B", "C"]
    c.add("D", "Moto", replace="B")
    assert [t.device_id for t in c.mgr.tiles] == ["A", "C", "D"]


def test_rotation_bumps_only_that_epoch():
    c = core3(); eb = c.mgr.get("B").epoch; ea = c.mgr.get("A").epoch
    c.on_frame("A", png(200, 100))
    assert c.mgr.get("A").rotation == 90 and c.mgr.get("A").epoch > ea and c.mgr.get("B").epoch == eb


def test_back_home_recents_use_the_voice_dispatch_gate():
    r = Runner(); c = core3(r)
    assert not c.key("A", "back").ok and r.calls == []             # view-only: refused exactly like a spoken command
    c.allow_control("A"); c.take_input("A")
    assert c.key("A", "home").ok and r.calls[-1] == ["adb", "-s", "A", "shell", "input", "keyevent", "3"]


def test_text_is_sanitised_for_the_phones_shell():
    assert vd.sanitize_text("a b") == ("a%sb", 0)
    t, dropped = vd.sanitize_text("x;`reboot`$(id)|&>")
    assert dropped >= 8 and not any(ch in t for ch in ";`$()|&><\\'\"")
    assert vd.adb_event("S", {"kind": "text", "text": ";;;"}) is None
    assert vd.adb_event("S", {"kind": "key", "code": "nope"}) is None
    assert vd.adb_event("S", {"kind": "swipe", "x1": 1, "y1": 2, "x2": 3, "y2": 4, "ms": 9999})[-1] == "3000"
    assert vd.adb_event("S", {"kind": "touch", "x": "bad"}) is None


def test_responsive_layout_stacks_when_narrow_and_fills_when_wide():
    c = core3()
    wide = vdash.responsive_layout(c.mgr, 1200, 700); assert len(wide) == 3 and all(w > 0 and h > 0 for _, _, w, h in wide.values())
    narrow = vdash.responsive_layout(c.mgr, 400, 900)
    assert all(x == 0 and w == 400 for x, _, w, _ in narrow.values()) and len({y for _, y, _, _ in narrow.values()}) == 3
    one = core3().mgr; one.remove("B"); one.remove("C"); assert vdash.responsive_layout(one, 300, 500) == {"A": (0, 0, 300, 500)}


def test_subsample_factor():
    assert vdash.subsample_factor(1080, 2400, 300, 600) == 4
    assert vdash.subsample_factor(100, 100, 1000, 1000) == 1


def test_poller_tick_reports_frames_and_errors():
    got = []
    ok = lambda argv: subprocess.CompletedProcess(argv, 0, png(40, 80), b"")
    bad = lambda argv: subprocess.CompletedProcess(argv, 1, b"", b"")
    junk = lambda argv: subprocess.CompletedProcess(argv, 0, b"garbage", b"")
    def boom(argv): raise OSError("no adb")
    for run in (ok, bad, junk, boom):
        vdash.Poller("S", lambda s, k, d: got.append((k, len(d) > 0)), run=run).tick()
    assert got == [("frame", True), ("error", False), ("error", False), ("error", False)]
    assert vdash.screencap_argv("S") == ["adb", "-s", "S", "exec-out", "screencap", "-p"]


def test_nicknames_are_stored_privately(tmp_path):
    n = vdash.NicknameStore(str(tmp_path / "d" / "n.json")); n.set("S1", "  Kitchen phone  "); n.set("S2", "x" * 99)
    assert n.load() == {"S1": "Kitchen phone", "S2": "x" * 32}
    assert oct(os.stat(n.path).st_mode & 0o777) == "0o600"


def test_best_scale_is_never_larger_than_the_box():
    for dw, dh, bw, bh in ((540, 1200, 390, 500), (1080, 2400, 300, 600), (100, 100, 1000, 1000), (2400, 1080, 400, 300)):
        z, s = vdash.best_scale(dw, dh, bw, bh)
        assert dw * z // s <= bw and dh * z // s <= bh or (z, s) == (1, 1)
    assert vdash.best_scale(540, 1200, 390, 500) == (2, 5)


def test_flow_rows_wraps_instead_of_overflowing():
    assert vdash.flow_rows([100, 100, 100], 400) == [(0, 0), (0, 1), (0, 2)]
    assert vdash.flow_rows([100, 100, 100], 250) == [(0, 0), (0, 1), (1, 0)]
    assert vdash.flow_rows([500, 100], 300) == [(0, 0), (1, 0)]          # too wide for the window: still gets its own row
    assert vdash.flow_rows([], 300) == []
