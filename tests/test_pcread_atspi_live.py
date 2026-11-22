"""AtspiBackend against a REAL AT-SPI bus and a real GTK window (Xvfb + private D-Bus session). Not a full desktop
(no window manager, no Wayland compositor), but the real accessibility stack, not a fake backend."""
import os, shutil, subprocess, sys, textwrap
import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "..", "airootfs", "usr", "local", "lib", "victorlinux")
PY = "/usr/bin/python3.12"
need = [shutil.which(x) for x in ("xvfb-run", "dbus-run-session")]
try:
    ok_gi = subprocess.run([PY, "-c", "import gi; gi.require_version('Atspi','2.0'); gi.require_version('Gtk','3.0')"], capture_output=True).returncode == 0
except OSError:
    ok_gi = False
pytestmark = pytest.mark.skipif(not all(need) or not ok_gi or not os.path.exists("/usr/libexec/at-spi-bus-launcher"),
                                reason="needs xvfb-run, dbus-run-session, python3-gi (Atspi, Gtk) and at-spi2-core")

PROBE = textwrap.dedent(f"""
    import sys, time
    sys.path.insert(0, {LIB!r})
    import pcread
    be = pcread.AtspiBackend()
    w = None
    for _ in range(40):
        w = be.active_window()
        if w: break
        time.sleep(0.3)
    assert w, "no active window on the AT-SPI bus"
    runs = be.runs(w)
    print("ROLES", sorted({{r.role for r in runs}}))
    res = pcread.read_selection(be, "pc1", True)
    print("OK", res.ok, "TEXT", repr(res.text))
""")

def run_script(probe_path):
    return f"""
export NO_AT_BRIDGE=0 GTK_A11Y=atspi
/usr/libexec/at-spi-bus-launcher --launch-immediately >/dev/null 2>&1 &
sleep 1
{PY} {HERE}/atspi_gtk_app.py >/dev/null 2>&1 &
APP=$!
sleep 4
{PY} -I {probe_path}
rc=$?
kill $APP 2>/dev/null
exit $rc
"""


def test_reads_the_selection_and_never_the_password_field(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(PROBE)
    r = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", "dbus-run-session", "--", "bash", "-c", run_script(probe)],
                       capture_output=True, text=True, timeout=120)
    out = r.stdout
    assert r.returncode == 0, r.stdout + r.stderr[-800:]
    assert "password text" in out                         # the password widget was seen and classified...
    assert "OK True" in out and "Hello from the owner's des" in out       # ...the selected text was read
    assert "hunter2" not in out and "PASSWORD" not in out                 # ...and the secret never reached the result
