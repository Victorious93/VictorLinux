"""Push-to-talk controller: source selection, focus bound at press, one dispatch gate, mic open only while held,
model-missing help, phone path over the real Unix-socket server, X11 auto-repeat handling."""
import json, os, stat, subprocess, sys, threading, time
import pytest
import victormic as vm, victorptt as vp, victorpttctl as pc, victorscreens as vs, victorvoice as vv, victordispatch as vd


class FakeRec:
    def __init__(s, text="back", conf=0.9): s.text, s.conf, s.got, s.resets = text, conf, b"", 0
    def accept(s, pcm): s.got += pcm
    def finish(s): return s.text, s.conf
    def reset(s): s.got = b""; s.resets += 1


class FakeCap:
    instances = []
    def __init__(s, name, on_pcm): s.name, s.on_pcm, s.started, s.stopped = name, on_pcm, False, False; FakeCap.instances.append(s)
    def start(s): s.started = True; s.on_pcm(b"\x01\x00" * 320)
    def stop(s): s.stopped = True


def mgr3():
    m = vs.TileManager()
    for d, n in (("ser1", "Nord"), ("ser2", "Pixel"), ("ser3", "Fold")):
        m.add(d, n); m.get(d).permissions = "control"; m.set_state(d, "live")
    return m


def ctl(m, plan, rec=None, **kw):
    FakeCap.instances = []
    sent = []
    states = []
    c = pc.PttController(m, lambda: plan[0], lambda: rec or FakeRec(), run=lambda argv: subprocess.CompletedProcess(argv, 0, "", ""),
                         on_state=lambda s, msg: states.append((s, msg)), capture_factory=FakeCap, **kw)
    c.sent, c.states = sent, states
    return c


PC = pc.SourcePlan("pc", "USB mic", "alsa_input.usb", "ok")
PHONE = pc.SourcePlan("phone", "Nord · Keyboard", "sess1", "ok")


def test_pc_source_is_opened_only_while_held_and_command_goes_to_press_focus():
    m = mgr3(); m.set_focus("ser2"); m.grant_input("ser2")
    c = ctl(m, [PC], FakeRec("go home"))
    assert not FakeCap.instances                           # nothing captured before the press
    assert c.press() and FakeCap.instances[0].started and FakeCap.instances[0].name == "alsa_input.usb"
    out = c.release()
    assert FakeCap.instances[0].stopped                    # mic closed again on release
    assert out.ok and "Pixel" in out.message and c.state == "idle"


def test_focus_change_mid_utterance_asks_instead_of_acting_on_wrong_phone():
    m = mgr3(); m.set_focus("ser1"); m.grant_input("ser1")
    c = ctl(m, [PC], FakeRec("back"))
    c.press(); m.set_focus("ser3")
    out = c.release()
    assert not out.ok and out.ask is not None and out.ask.reason == "focus-changed"


def test_voice_obeys_the_same_input_gate_as_a_click():
    m = mgr3(); m.set_focus("ser1")                        # control permission but input NOT held
    c = ctl(m, [PC], FakeRec("back"))
    c.press(); out = c.release()
    assert not out.ok and "view-only or input is released" in out.message


def test_named_phone_overrides_focus():
    m = mgr3(); m.set_focus("ser1"); m.grant_input("ser3")
    c = ctl(m, [PC], FakeRec("fold home"))
    c.press(); out = c.release()
    assert out.ok and "Fold" in out.message


def test_no_source_reports_recovery_and_opens_nothing():
    m = mgr3()
    c = ctl(m, [pc.SourcePlan("none", "x", "", "needs-consent", ["Connect a phone microphone"])])
    assert not c.press() and not FakeCap.instances
    assert c.states[-1][0] == "error" and "Connect a phone microphone" in c.states[-1][1]


def test_missing_model_shows_install_steps_and_keeps_buttons_usable(tmp_path):
    m = mgr3()
    def bad(): raise vp.RecognizerMissing(vv.install_help(str(tmp_path / "stt"), have_vosk=True))
    FakeCap.instances = []; st = []
    c = pc.PttController(m, lambda: PC, bad, on_state=lambda s, msg: st.append((s, msg)), capture_factory=FakeCap)
    assert not c.press() and not FakeCap.instances
    assert st[-1][0] == "needs-model" and "alphacephei.com/vosk/models" in st[-1][1] and "unzip" in st[-1][1]
    assert "GGUF" in st[-1][1]                             # does not send people to the GGUF importer
    m.set_focus("ser1"); m.grant_input("ser1")
    assert vd.dispatch(vv.Command("back", "ser1"), m, run=lambda a: subprocess.CompletedProcess(a, 0)).ok   # manual still works


def test_source_change_mid_utterance_discards_it():
    m = mgr3(); m.grant_input("ser1")
    plan = [PC]
    c = ctl(m, plan, FakeRec("back"))
    c.press(); plan[0] = pc.SourcePlan("pc", "Headset", "alsa_input.headset", "ok")
    out = c.release()
    assert not out.ok and "changed" in out.message and c.state == "idle" and FakeCap.instances[0].stopped


def test_press_while_listening_is_idempotent_and_cancel_closes_mic():
    m = mgr3(); c = ctl(m, [PC])
    c.press(); c.press(); assert len(FakeCap.instances) == 1
    c.cancel("x"); assert FakeCap.instances[0].stopped and c.state == "idle"
    assert c.release() is None


def test_echo_guard_blocks_audio_while_read_aloud_plays():
    m = mgr3(); g = vv.EchoGuard(); g.start_output()
    rec = FakeRec(); c = ctl(m, [PC], rec, guard=g)
    c.press(); c.release()
    assert rec.got == b""                                  # the capture's first frame arrived while speaking


# ---------- phone path through the REAL Unix-socket server (fake recogniser)
def test_phone_path_over_local_socket(tmp_path):
    sock = str(tmp_path / "run" / "ptt.sock")
    rec = FakeRec("back", 0.95)
    srv = vp.PttServer(rec); stop = threading.Event()
    t = threading.Thread(target=srv.serve_unix, args=(sock,), kwargs={"stop": stop.is_set}, daemon=True); t.start()
    for _ in range(50):
        if os.path.exists(sock): break
        time.sleep(0.05)
    assert stat.S_IMODE(os.stat(sock).st_mode) == 0o600 and stat.S_IMODE(os.stat(os.path.dirname(sock)).st_mode) == 0o700
    m = mgr3(); m.set_focus("ser1"); m.grant_input("ser1")
    c = ctl(m, [PHONE], remote=vp.RemotePttClient(sock))
    assert c.press()
    srv.feed(b"\x02\x00" * 320)                            # phone audio reaches the server's sink, never the GUI process
    out = c.release()
    stop.set(); t.join(2)
    assert out.ok and "Nord" in out.message and rec.got == b"\x02\x00" * 320
    assert not os.path.exists(sock)


def test_phone_path_without_receiver_explains_what_to_start(tmp_path):
    m = mgr3()
    c = ctl(m, [PHONE], remote=vp.RemotePttClient(str(tmp_path / "none.sock")))
    assert not c.press() and "victor-mic serve" in c.states[-1][1]


def test_server_drops_audio_when_not_pressed_and_caps_utterance():
    rec = FakeRec(); s = vp.PttServer(rec)
    s.feed(b"\x00\x00"); assert rec.got == b""
    s.press(); s.feed(b"\x00" * (vp.PttSession.MAX_BYTES + 10)); s.feed(b"\x01\x01"); assert len(rec.got) == vp.PttSession.MAX_BYTES + 10
    s.cancel(); assert not s.active and s.release() == ("", 0.0)
    assert s.handle_line("zzz")["ok"] is False


# ---------- plan_source
def test_plan_source_maps_resolution():
    pcs = [vm.PcSource("id1", "node1", "USB mic", "usb")]
    r = vm.Resolution("sel", "USB mic", "pc", "id1", "ok")
    p = pc.plan_source(r, pcs); assert (p.kind, p.ref) == ("pc", "node1")
    assert pc.plan_source(vm.Resolution("s", "N", "phone", "s1", "ok"), []).kind == "phone"
    n = pc.plan_source(vm.Resolution("s", "", "none", "", "muted", ["Unmute"]), pcs)
    assert n.kind == "none" and n.state == "muted"


# ---------- real subprocess capture (no parec needed: any process that writes PCM to stdout)
def test_pc_capture_reads_from_a_real_process_and_terminates_it():
    got = []
    script = "import sys,time\nsys.stdout.buffer.write(b'\\x01\\x00'*640); sys.stdout.buffer.flush(); time.sleep(30)"
    cap = pc.PcCapture("ignored", got.append, spawn=lambda argv, **kw: subprocess.Popen([sys.executable, "-c", script], **kw))
    cap.start(); time.sleep(0.5); cap.stop()
    assert b"".join(got) == b"\x01\x00" * 640 and cap.proc is None


def test_capture_argv_is_fixed_and_has_no_shell():
    assert vp.pc_capture_argv("alsa_input.x") == ["parec", "--device=alsa_input.x", "--format=s16le", "--rate=16000", "--channels=1", "--latency-msec=40"]


# ---------- X11 key auto-repeat
def test_holdkey_collapses_autorepeat_into_one_press_one_release():
    ev, jobs = [], []
    hk = pc.HoldKey(lambda ms, fn: jobs.append(fn) or len(jobs), lambda tok: jobs.__setitem__(tok - 1, None),
                    lambda: ev.append("down"), lambda: ev.append("up"))
    hk.key_press()
    for _ in range(3):                                     # auto-repeat: release immediately followed by press
        hk.key_release(); hk.key_press()
    assert ev == ["down"]
    hk.key_release()
    [j() for j in jobs if j]
    assert ev == ["down", "up"] and not hk.down


# ---------- model detection
def test_vosk_model_found_in_nested_folder_like_the_official_zip(tmp_path):
    d = tmp_path / "stt" / "vosk-model-small-en-us-0.15"; (d / "am").mkdir(parents=True); (d / "conf").mkdir()
    st = vv.model_status(str(tmp_path / "stt"))
    assert st["installed"] and st["path"] == str(d)
    (tmp_path / "junk").mkdir(); (tmp_path / "junk" / "x.txt").write_text("a")
    assert not vv.model_status(str(tmp_path / "junk"))["installed"]       # a non-empty folder is not a model
    assert "pip install vosk" in vv.install_help(str(tmp_path), have_vosk=False)
    assert "pip install" not in vv.install_help(str(tmp_path), have_vosk=True)
