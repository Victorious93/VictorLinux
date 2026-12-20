"""Debian Tk Control Center fleet helpers: node types, capacity, jobs, approvals, fleet-off. No display required."""
import importlib.machinery
import importlib.util
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
CONTROL = ROOT / "debian-edition/config/includes.chroot_after_packages/usr/local/bin/victor-control"
sys.path.insert(0, str(ROOT / "fleet"))

from victorfleet import control_view as cv  # noqa: E402


def load_control():
    tk = types.ModuleType("tkinter")
    tk.Tk = type("Tk", (), {})
    for name in ("ttk", "filedialog", "messagebox", "scrolledtext"):
        sub = types.ModuleType("tkinter." + name)
        setattr(tk, name, sub)
        sys.modules["tkinter." + name] = sub
    saved = sys.modules.get("tkinter")
    sys.modules["tkinter"] = tk
    try:
        loader = importlib.machinery.SourceFileLoader("victor_control_fleet", str(CONTROL))
        spec = importlib.util.spec_from_loader("victor_control_fleet", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        if saved is not None:
            sys.modules["tkinter"] = saved
        else:
            sys.modules.pop("tkinter", None)
        for name in ("ttk", "filedialog", "messagebox", "scrolledtext"):
            sys.modules.pop("tkinter." + name, None)


LINUX = {
    "id": "dev-linux01", "name": "pc-01", "state": "paired", "enabled": True, "paused": False, "connected": True,
    "active_jobs": [],
    "capabilities": {"platform": "linux", "max_concurrent": 1,
                     "operations": {"linux.hash_text": {"available": True, "granted": True}},
                     "vos_resources": {"schema": 1, "profile": "balanced", "thermal": "unknown", "inference_ready": False,
                                       "ram_total_bytes": 4 << 30, "ram_available_bytes": 2 << 30, "ai_budget_bytes": 1 << 30}},
    "features": {}, "device_state": {},
}
ANDROID = {
    "id": "dev-phone01", "name": "pixel", "state": "paired", "enabled": True, "paused": False, "connected": True,
    "active_jobs": [],
    "capabilities": {"operations": {"hash_files": {"available": True, "granted": True}}},
    "features": {"terminal": {"state": "not_supported"}}, "device_state": {"battery_percent": 50},
}


def test_debian_control_source_keeps_phone_controls_and_adds_worker_controls():
    text = CONTROL.read_text()
    for needle in ("Pair device", "Cancel selected job", "fleet_cancel_job", "Disable", "Enable", "Revoke",
                   "Terminal...", "Draft message...", "Network-only", "Fleet off", "askyesno(\"Revoke\"",
                   "Linux compute workers and Android devices"):
        assert needle in text, needle
    assert "Revoke this phone?" not in text


def test_debian_helpers_classify_and_label_capacity():
    linux = cv.debian_device_line(cv.device_view(LINUX))
    android = cv.debian_device_line(cv.device_view(ANDROID))
    mesh = cv.debian_mesh_line(cv.mesh_peer_view({"name": "peer", "os": "linux", "online": True, "ips": ["100.64.0.4"]}))
    assert "Linux compute worker" in linux
    assert "hardware estimate" in linux
    assert "Android device" in android
    assert mesh.startswith("Network-only mesh peer")
    assert cv.mesh_peer_view({"name": "peer", "online": True})["ready"] is False


def test_debian_dashboard_jobs_approvals_and_fleet_off():
    status = {"running": True, "bind": "127.0.0.1:1", "devices": [LINUX, ANDROID], "fingerprint_sha256": "ee" * 32}
    jobs = [{"id": "plan-z.a", "plan_id": "plan-z", "op": "linux.hash_text", "state": "queued", "attempts": 0, "note": None}]
    plans = [{"id": "plan-z", "title": "Need approval", "state": "proposed"}]
    dash = cv.build_dashboard(status, jobs=jobs, plans=plans)
    assert dash["pending_approval_count"] == 1
    assert "queued" in cv.debian_job_line(dash["jobs_active"][0])
    assert "Need approval" in cv.debian_approval_line(dash["pending_approvals"][0])
    off = cv.build_dashboard({"running": False})
    assert "Fleet off" in cv.debian_status_text(off)
    dirty = cv.attach_dashboard(dict(status, pairing_secret="nope", devices=[dict(LINUX, token="zzz")]), jobs=jobs, plans=plans)
    blob = str(dirty)
    assert "nope" not in blob and "zzz" not in blob


def test_debian_control_loads_shared_fleet_view():
    mod = load_control()
    view = mod.App._fleet_view()
    assert view.NODE_LINUX == "linux_worker"
    assert "Fleet off" in view.FLEET_OFF_MESSAGE
