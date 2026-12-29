"""Pi server cards from VictorLinux (victorpiserver.py, victor-pi-card-watch, the Tk "Pi servers" tab): host tests."""
import importlib.util
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
INC = BASE / "config" / "includes.chroot_after_packages"
LIB = INC / "usr" / "local" / "lib" / "victorlinux"
sys.path.insert(0, str(LIB))
import victorpiserver as vp  # noqa: E402

GB = 10**9


def dev(name, size=32 * GB, tran="usb", rm=True, hotplug=False, ro=False, typ="disk", model="SD Reader"):
    return {"name": name, "path": f"/dev/{name}", "type": typ, "rm": rm, "hotplug": hotplug, "size": size,
            "tran": tran, "model": model, "ro": ro}


def lsblk(*devs):
    return json.dumps({"blockdevices": list(devs)})


class Cards(unittest.TestCase):
    def test_sd_readers_and_usb_sticks_qualify(self):
        got = vp.eligible_cards(lsblk(dev("sdb"), dev("mmcblk0", tran=None, rm=False, hotplug=True, model="")))
        self.assertEqual([c["path"] for c in got], ["/dev/sdb", "/dev/mmcblk0"])

    def test_internal_small_huge_readonly_and_odd_devices_are_left_out(self):
        bad = [dev("nvme0n1", tran="nvme", rm=False), dev("sda", tran="sata", rm=False), dev("sdc", size=2 * GB),
               dev("sdd", size=3 * 2**40), dev("sde", ro=True), dev("sdf", rm=False, hotplug=False),
               dev("sdg1", typ="part"), dev("loop0", tran=None), dev("mmcblk0boot0", tran=None),
               {"name": "sdh", "path": "/dev/../sdh", "type": "disk", "rm": True, "size": 32 * GB, "tran": "usb"}]
        self.assertEqual(vp.eligible_cards(lsblk(*bad)), [])
        self.assertEqual(vp.eligible_cards("not json"), [])

    def test_only_newly_inserted_cards_are_offered(self):
        a, b = vp.eligible_cards(lsblk(dev("sdb"))), vp.eligible_cards(lsblk(dev("sdb"), dev("sdc")))
        self.assertEqual([c["path"] for c in vp.new_cards(a, b)], ["/dev/sdc"])
        self.assertEqual(vp.new_cards(b, b), [])
        self.assertIn("32 GB (/dev/sdc)", vp.describe(b[1]))


class FlashLaunch(unittest.TestCase):
    def test_finds_flash_on_path_and_builds_the_command(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertIsNone(vp.find_flash(path=d))
            p = os.path.join(d, "victorious-flash")
            open(p, "w").write("#!/bin/sh\n")
            os.chmod(p, 0o755)
            self.assertEqual(vp.find_flash(path=d), p)
            calls = []
            self.assertTrue(vp.launch("/dev/sdb", popen=lambda cmd, **kw: calls.append(cmd), flash=p))
            self.assertEqual(calls, [[p, "--pi-server", "--device", "/dev/sdb"]])
            self.assertEqual(vp.flash_command(p), [p, "--pi-server"])

    def test_no_flash_means_no_launch(self):
        calls = []
        old = vp.find_flash
        vp.find_flash = lambda path=None: None
        try:
            self.assertFalse(vp.launch("/dev/sdb", popen=lambda cmd, **kw: calls.append(cmd)))
        finally:
            vp.find_flash = old
        self.assertEqual(calls, [])


class Settings(unittest.TestCase):
    def test_prompt_is_on_by_default_and_can_be_turned_off(self):
        with tempfile.TemporaryDirectory() as home:
            self.assertTrue(vp.prompt_enabled(home))
            vp.set_prompt_enabled(False, home)
            self.assertFalse(vp.prompt_enabled(home))
            vp.set_prompt_enabled(True, home)
            self.assertTrue(vp.prompt_enabled(home))

    def test_lists_pi_servers_and_their_wireguard_configs(self):
        with tempfile.TemporaryDirectory() as home:
            keys = pathlib.Path(home, vp.SERVERS_REL, "pi-vpn", "keys")
            keys.mkdir(parents=True)
            (keys / "wg-phone.conf").write_text("x")
            (keys / "wg-phone.key").write_text("x")
            pathlib.Path(home, vp.SERVERS_REL, "stray-file").write_text("x")
            got = vp.servers(home)
            self.assertEqual([s["name"] for s in got], ["pi-vpn"])
            self.assertEqual([os.path.basename(c) for c in got[0]["wireguard_configs"]], ["wg-phone.conf"])
            self.assertEqual(vp.servers(os.path.join(home, "missing")), [])


class Shipped(unittest.TestCase):
    def test_watcher_autostart_and_tab_are_in_place(self):
        w = INC / "usr/local/bin/victor-pi-card-watch"
        self.assertTrue(w.stat().st_mode & stat.S_IXUSR)
        r = subprocess.run([sys.executable, "-I", "-m", "py_compile", str(w),
                            str(LIB / "victorlib/tk_ext/piserver.py"), str(LIB / "victorpiserver.py")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        desktop = (INC / "etc/xdg/autostart/victor-pi-card-watch.desktop").read_text()
        self.assertIn("Exec=/usr/local/bin/victor-pi-card-watch\n", desktop)
        src = w.read_text()
        # It only asks: it never writes to a device itself.
        for forbidden in ("dd ", "pkexec", "wipefs", "open(card", "O_WRONLY"):
            self.assertNotIn(forbidden, src)
        tab = (LIB / "victorlib/tk_ext/piserver.py").read_text()
        self.assertIn('text="Pi servers"', tab)
        self.assertIn("Set up a Pi server", tab)

    @unittest.skipUnless(importlib.util.find_spec("tkinter"), "python3-tk not installed")
    def test_tab_status_text_without_flash(self):
        sys.path.insert(0, str(LIB))
        from victorlib.tk_ext import piserver
        old = vp.find_flash
        vp.find_flash = lambda path=None: None
        try:
            self.assertIn("Victorious Flash: not installed", piserver.status_text())
        finally:
            vp.find_flash = old


if __name__ == "__main__":
    unittest.main()
