"""Debian Tk Control Center fleet helpers: node types, capacity, jobs, approvals, fleet-off. No display required.

Stdlib unittest only: Debian ISO / isolated discovery runs `python3 -I -m unittest`.
"""
import importlib.machinery
import importlib.util
import sys
import types
import unittest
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
HEALTH = {
    "ttl_s": 120, "pin": "dev-phone01", "dispatch": False,
    "devices": [{
        "id": "dev-phone01", "name": "pixel", "state": "paired", "online": True,
        "health_opt_in": True, "pinned": True, "stale": True, "fresh": False, "sample_age_seconds": 190,
        "summary": {"schema": "victorlinux_fleet_health_v1", "version": 1, "battery_pct": 11,
                    "charging": False, "thermal_status": "overheating",
                    "available_memory_bytes": 200 << 20, "models_available": ["victor-local"],
                    "queued_work": 2},
    }],
}


class DebianFleetControlTests(unittest.TestCase):
    def test_debian_control_source_keeps_phone_controls_and_adds_worker_controls(self):
        text = CONTROL.read_text()
        for needle in ("Pair device", "Cancel selected job", "fleet_cancel_job", "Disable", "Enable", "Revoke",
                       "Terminal...", "Draft message...", "Network-only", "Fleet off", "askyesno(\"Revoke\"",
                       "Linux compute workers and Android devices"):
            self.assertIn(needle, text, needle)
        self.assertNotIn("Revoke this phone?", text)

    def test_debian_helpers_classify_and_label_capacity(self):
        linux = cv.debian_device_line(cv.device_view(LINUX))
        android = cv.debian_device_line(cv.device_view(ANDROID))
        mesh = cv.debian_mesh_line(cv.mesh_peer_view({"name": "peer", "os": "linux", "online": True, "ips": ["100.64.0.4"]}))
        self.assertIn("Linux compute worker", linux)
        self.assertIn("hardware estimate", linux)
        self.assertIn("Android device", android)
        self.assertTrue(mesh.startswith("Network-only mesh peer"))
        self.assertFalse(cv.mesh_peer_view({"name": "peer", "online": True})["ready"])

    def test_debian_dashboard_jobs_approvals_and_fleet_off(self):
        status = {"running": True, "bind": "127.0.0.1:1", "devices": [LINUX, ANDROID], "fingerprint_sha256": "ee" * 32}
        jobs = [{"id": "plan-z.a", "plan_id": "plan-z", "op": "linux.hash_text", "state": "queued", "attempts": 0, "note": None}]
        plans = [{"id": "plan-z", "title": "Need approval", "state": "proposed"}]
        dash = cv.build_dashboard(status, jobs=jobs, plans=plans)
        self.assertEqual(dash["pending_approval_count"], 1)
        self.assertIn("queued", cv.debian_job_line(dash["jobs_active"][0]))
        self.assertIn("Need approval", cv.debian_approval_line(dash["pending_approvals"][0]))
        off = cv.build_dashboard({"running": False})
        self.assertIn("Fleet off", cv.debian_status_text(off))
        dirty = cv.attach_dashboard(dict(status, pairing_secret="nope", devices=[dict(LINUX, token="zzz")]), jobs=jobs, plans=plans)
        blob = str(dirty)
        self.assertNotIn("nope", blob)
        self.assertNotIn("zzz", blob)

    def test_debian_control_loads_shared_fleet_view(self):
        mod = load_control()
        view = mod.App._fleet_view()
        self.assertEqual(view.NODE_LINUX, "linux_worker")
        self.assertIn("Fleet off", view.FLEET_OFF_MESSAGE)

    def test_debian_health_rendering_stale_and_overheating(self):
        dash = cv.build_dashboard({"running": True, "devices": [LINUX, ANDROID]}, health=HEALTH)
        phone = dash["android_devices"][0]
        linux = dash["linux_workers"][0]
        self.assertFalse(linux["health"]["present"])
        self.assertIn("health not reported", cv.debian_health_line(linux))
        line = cv.debian_device_line(phone)
        self.assertIn("battery 11%", line)
        self.assertIn("OVERHEATING", line)
        self.assertIn("STALE", line)
        self.assertIn("PINNED", line)
        self.assertTrue(phone["health"]["overheating"])
        self.assertTrue(phone["health"]["expired"])

    def test_debian_placement_deferral_and_standalone_notice(self):
        rec = cv.normalize_recommendation({
            "workload": "local_inference",
            "chosen": None,
            "deferred": True,
            "explanation": "No suitable phone for local_inference; work is deferred.",
            "devices": [{"id": "dev-phone01", "name": "pixel", "eligible": False,
                         "reasons": ["thermal status overheating"]}],
            "dispatch": False,
        })
        text = cv.debian_placement_text(rec)
        self.assertIn("work deferred", text)
        self.assertIn("Standalone PC operation is preserved", text)
        self.assertIn("thermal status overheating", text)
        self.assertIn("dispatch: false", text)
        self.assertFalse(rec["dispatch"])

    def test_debian_source_has_pin_unpin_and_placement_controls(self):
        text = CONTROL.read_text()
        for needle in ("Pin", "Unpin", "fleet_pin", "fleet_unpin", "fleet_recommend",
                       "Placement recommendation", "local_inference", "automation", "rest", "maintenance",
                       "never dispatches a job", "health", "--json"):
            self.assertIn(needle, text, needle)
        palette = load_control().PALETTES["dark"]
        self.assertEqual(palette["bg"], "#0b0f1a")
        self.assertEqual(palette["accent"], "#00e5ff")
        self.assertEqual(palette["accent2"], "#ff2bd6")

    def test_debian_pin_unpin_helpers_never_dispatch(self):
        calls = []

        def fleet(args):
            calls.append(list(args))
            if args[0] == "pin":
                return {"ok": True, "pin": args[1]}
            return {"ok": True, "pin": None}

        pinned = cv.owner_pin(fleet, "dev-phone01")
        cleared = cv.owner_unpin(fleet)
        self.assertEqual(pinned["pin"], "dev-phone01")
        self.assertFalse(pinned["dispatch"])
        self.assertIsNone(cleared["pin"])
        self.assertFalse(cleared["dispatch"])
        self.assertEqual(calls, [["pin", "dev-phone01"], ["unpin"]])

    def test_debian_source_has_local_worker_host_controls(self):
        text = CONTROL.read_text()
        for needle in ("Approve this host", "Revoke this host", "Stop local worker service",
                       "fleet_approve_host", "fleet_revoke_host", "fleet_stop_local_worker",
                       "askyesno(\"Approve this host\"", "askyesno(\"Revoke this host\"",
                       "askyesno(\"Stop local worker service\"", "victor-linux-worker",
                       "health", "--json", "never starts automatically"):
            self.assertIn(needle, text, needle)
        self.assertNotIn("systemctl --user enable", text)
        self.assertNotIn("systemctl --user start", text)
        palette = load_control().PALETTES["dark"]
        self.assertEqual(palette["bg"], "#0b0f1a")
        self.assertEqual(palette["accent"], "#00e5ff")
        self.assertEqual(palette["accent2"], "#ff2bd6")

    def test_debian_local_worker_rendering_states(self):
        unapproved = cv.normalize_local_worker_health({
            "enrolled": True, "device_id": "device-local-1", "revoked": False,
            "coordinator_pin_present": True, "host_approval": "unapproved", "policy": None,
        }, service="inactive")
        text = cv.debian_local_worker_text(unapproved)
        self.assertIn("host approval: unapproved", text)
        self.assertIn("host-approval.json: missing", text)
        self.assertIn("user service: inactive", text)
        mismatch = cv.debian_local_worker_text(cv.normalize_local_worker_health({
            "enrolled": True, "device_id": "device-local-1", "host_approval": "mismatch",
            "policy": {"workspace": None, "model_port": None, "model": None, "model_key_file": None,
                       "accept_inputs": False, "accept_outputs": False, "ai_budget_cap_mib": None},
        }, service="unavailable"))
        self.assertIn("host approval: mismatch", mismatch)
        self.assertIn("policy digest:", mismatch)
        standalone = cv.debian_local_worker_text(cv.local_worker_standalone(installed=False))
        self.assertIn("not installed", standalone)
        self.assertIn("standalone workstation", standalone)

    def test_debian_local_worker_actions_need_confirmation(self):
        calls = []

        def worker(args):
            calls.append(list(args))
            return {"message": "Host approved for this machine and the enrolled worker state."}

        refused = cv.owner_approve_host(worker, {"confirm": False})
        self.assertIn("confirmation", refused["error"])
        self.assertEqual(calls, [])
        approved = cv.owner_approve_host(worker, {"confirm": True})
        self.assertTrue(approved["ok"])
        self.assertFalse(approved["auto_start"])
        self.assertEqual(calls, [["approve-host"]])
        stop = cv.owner_stop_local_worker(
            lambda: {"unavailable": True, "error": "Failed to connect to bus: No medium found"},
            {"confirm": True},
        )
        self.assertFalse(stop["ok"])
        self.assertIn("systemd user manager is unavailable", stop["error"])

    def test_debian_control_center_loads_linked_devices_tab(self):
        tab = (ROOT / "debian-edition/config/includes.chroot_after_packages/usr/local/lib/victorlinux/"
               "victorlib/tk_ext/link.py").read_text()
        init = (ROOT / "debian-edition/config/includes.chroot_after_packages/usr/local/lib/victorlinux/"
                "victorlib/tk_ext/__init__.py").read_text()
        control = CONTROL.read_text()
        self.assertIn("tab_ext", control)
        self.assertIn("build_all", init)
        for needle in ("Linked devices", "Add linked device", "Save policy", "Pause", "Resume", "Revoke",
                       "Copy this key now", "link", "create", "pause", "resume", "revoke"):
            self.assertIn(needle, tab, needle)
        palette = load_control().PALETTES["dark"]
        self.assertEqual(palette["bg"], "#0b0f1a")
        self.assertEqual(palette["accent"], "#00e5ff")
        self.assertEqual(palette["accent2"], "#ff2bd6")

    def test_debian_helpers_do_not_enable_or_start_service(self):
        mod = load_control()
        code, _out, err = mod.systemctl_user("--user", "start", "victor-linux-worker.service")
        self.assertEqual(code, 2)
        self.assertIn("refusing to enable or start", err)
        code, _out, err = mod.systemctl_user("--user", "enable", "victor-linux-worker.service")
        self.assertEqual(code, 2)


if __name__ == "__main__":
    unittest.main()
