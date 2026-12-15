"""Debian edition: unlock / lock EXISTING LUKS1/LUKS2 drives (victor-ctl luks, victor-priv luks-*, Tk tab). No root, no kernel needed."""
import importlib.machinery, importlib.util, io, json, os, subprocess, sys, types, unittest
from unittest import mock

HERE = os.path.dirname(__file__)
LIB = os.path.join(HERE, "..", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux")
SHARED = os.path.join(HERE, "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")       # luksunlock.py is copied in at build time
sys.path[:0] = [LIB, SHARED]
import luksunlock as lk
from victorlib import storage
from victorlib.common import VictorError
from victorlib.ctl_ext import luks as ctl

BOX, INNER, SECRET = "0a1b2c3d-1111-4222-8333-444455556666", "9f8e7d6c-aaaa-4bbb-8ccc-ddddeeeeffff", "pässphrase with spaces"


def tree(unlocked=False):
    kids = [{"name": "victor-luks-" + BOX, "path": "/dev/mapper/victor-luks-" + BOX, "type": "crypt", "fstype": "ext4", "uuid": INNER,
             "label": "Vault", "mountpoints": ["/mnt/victor-vol/" + INNER]}] if unlocked else []
    return {"blockdevices": [{"name": "sdb", "type": "disk", "model": "Passport", "serial": "S", "tran": "usb", "rm": True, "size": 10, "children": [
        {"name": "sdb1", "path": "/dev/sdb1", "type": "part", "fstype": "crypto_LUKS", "uuid": BOX, "label": None, "size": 1 << 30, "children": kids}]}]}


def priv_module():
    loader = importlib.machinery.SourceFileLoader("deb_victor_priv", os.path.join(LIB, "victor-priv"))
    spec = importlib.util.spec_from_loader("deb_victor_priv", loader)
    m = importlib.util.module_from_spec(spec); loader.exec_module(m)
    return m


class Listing(unittest.TestCase):
    def test_locked_and_unlocked(self):
        (d,) = ctl.drives(storage.parse_lsblk(tree()))
        self.assertEqual((d["uuid"], d["unlocked"], d["inner"], d["model"]), (BOX, False, None, "Passport"))
        (d,) = ctl.drives(storage.parse_lsblk(tree(True)))
        self.assertTrue(d["unlocked"] and d["ours"])
        self.assertEqual((d["inner"]["uuid"], d["inner"]["fstype"], d["inner"]["mountpoints"]), (INNER, "ext4", ["/mnt/victor-vol/" + INNER]))

    def test_plain_and_bitlocker_volumes_are_not_listed(self):
        t = tree(); t["blockdevices"][0]["children"][0]["fstype"] = "BitLocker"
        self.assertEqual(ctl.drives(storage.parse_lsblk(t)), [])

    def test_resolve_by_uuid_path_label_and_ambiguity(self):
        found = ctl.drives(storage.parse_lsblk(tree()))
        for sel in (BOX, BOX.upper(), "/dev/sdb1"):
            self.assertEqual(ctl.resolve(sel, found)["uuid"], BOX)
        for bad in ("", "nope"):
            with self.assertRaises(VictorError):
                ctl.resolve(bad, found)
        with self.assertRaises(VictorError):
            ctl.resolve(BOX, found + found)


class Cli(unittest.TestCase):
    def args(self, **kw):
        return types.SimpleNamespace(**{"cmd": "unlock", "drive": BOX, "read_only": False, "keyfile": None, "passphrase_stdin": True, **kw})

    def run_handle(self, a, stdin="", unlocked=False, reply=None):
        calls = []
        def fake_run(argv, input=None, **kw):
            calls.append((list(argv), input))
            return subprocess.CompletedProcess(argv, 0, json.dumps(reply or {"locked": True}), "")
        with mock.patch.object(ctl.storage, "lsblk", lambda: storage.parse_lsblk(tree(unlocked))), mock.patch.object(ctl.storage, "enrich", lambda x: x), \
             mock.patch.object(ctl.subprocess, "run", fake_run), mock.patch.object(sys, "stdin", io.StringIO(stdin)):
            return ctl.handle(a), calls

    def test_unlock_sends_the_passphrase_on_stdin_not_argv(self):
        r, calls = self.run_handle(self.args(read_only=True), SECRET + "\n", reply={"version": 1})
        (argv, payload), = calls
        self.assertEqual(argv, ctl.PRIV + ["luks-unlock", BOX, "ro"])
        self.assertNotIn(SECRET, " ".join(argv))
        self.assertEqual(lk.decode_secret(payload), SECRET.encode())

    def test_key_file_bytes_not_path_reach_the_helper(self):
        import tempfile
        with tempfile.NamedTemporaryFile() as f:
            f.write(b"\x00key\xff"); f.flush()
            _r, calls = self.run_handle(self.args(keyfile=f.name, passphrase_stdin=False))
        argv, payload = calls[0]
        self.assertNotIn(f.name, " ".join(argv))
        self.assertEqual(lk.decode_secret(payload), b"\x00key\xff")

    def test_refusals_make_no_privileged_call(self):
        for a, stdin, unlocked in ((self.args(), "", False), (self.args(passphrase_stdin=False), "", False), (self.args(), "x\n", True),
                                   (self.args(drive="nope"), "x\n", False), (self.args(cmd="lock"), "", False)):
            with self.assertRaises(VictorError):
                with mock.patch.object(sys.stdin, "isatty", lambda: False, create=True):
                    _r, calls = self.run_handle(a, stdin, unlocked)
        _r, calls = self.run_handle(self.args(cmd="lock"), "", True)
        self.assertEqual(calls[0][0], ctl.PRIV + ["luks-lock", BOX])

    def test_there_is_no_passphrase_argument(self):
        import argparse
        sp = argparse.ArgumentParser().add_subparsers(); ctl.register(sp)
        p = sp.choices["luks"]
        with self.assertRaises(SystemExit), mock.patch("sys.stderr", io.StringIO()):
            p.parse_args(["unlock", BOX, "--passphrase", "x"])


class Priv(unittest.TestCase):
    def setUp(self):
        self.p = priv_module()
        self.calls = types.SimpleNamespace(locked=[], runs=[], opened=[])
        patches = [
            mock.patch.object(self.p.storage, "lsblk", lambda: storage.parse_lsblk(tree())), mock.patch.object(self.p.storage, "enrich", lambda x: x),
            mock.patch.object(self.p, "uid_gid", lambda: (1000, 1000)),
            mock.patch.object(self.p, "run", lambda cmd, **kw: (self.calls.runs.append(cmd), subprocess.CompletedProcess(cmd, 0, "", ""))[1]),
            mock.patch.object(self.p.luksunlock, "open_volume", self.fake_open),
            mock.patch.object(self.p.luksunlock, "probe_filesystem", lambda path, run=None: self.probe),
            mock.patch.object(self.p.luksunlock, "lock_volume", lambda u, **kw: (self.calls.locked.append((u, kw)), {"unmounted": [], "closed": True})[1]),
            mock.patch.object(self.p.os, "makedirs", lambda *a, **k: None), mock.patch.object(self.p.os, "rmdir", lambda *a: None),
        ]
        for x in patches:
            x.start(); self.addCleanup(x.stop)
        self.probe = {"fstype": "ext4", "uuid": INNER, "label": "Vault"}

    def fake_open(self, device, uuid, secret, readonly=False, **kw):
        self.calls.opened.append((device, uuid, secret, readonly))
        return {"mapper": "victor-luks-" + uuid, "path": "/dev/mapper/victor-luks-" + uuid, "version": 2, "readonly": readonly}

    def unlock(self, mode="rw", text=None):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(text if text is not None else lk.encode_secret(passphrase=SECRET))), mock.patch.object(sys, "stdout", out):
            self.p.cmd_luks_unlock(BOX, mode)
        return json.loads(out.getvalue())

    def mounts(self):
        return [c for c in self.calls.runs if c[0] == "mount"]

    def test_unlock_mounts_the_inside_read_write_with_safe_options(self):
        r = self.unlock("rw")
        self.assertEqual((r["mountpoint"], r["rw"], r["inner"]["uuid"]), ("/mnt/victor-vol/" + INNER, True, INNER))
        (m,) = self.mounts()
        self.assertEqual(m[:3], ["mount", "-t", "ext4"])
        opts = m[4].split(",")
        self.assertTrue({"nosuid", "nodev", "noexec", "rw"} <= set(opts) and "force" not in opts)
        self.assertEqual(self.calls.opened[0], ("/dev/sdb1", BOX, SECRET.encode(), False))

    def test_unlock_read_only(self):
        r = self.unlock("ro")
        self.assertFalse(r["rw"]); self.assertTrue(self.calls.opened[0][3]); self.assertTrue(self.mounts()[0][4].endswith(",ro"))

    def test_rw_mount_failure_falls_back_to_read_only_without_forcing(self):
        n = []
        def run(cmd, **kw):
            n.append(cmd)
            return subprocess.CompletedProcess(cmd, 32 if cmd[0] == "mount" and ",rw" in cmd[4] else 0, "", "wrong fs state")
        with mock.patch.object(self.p, "run", run):
            r = self.unlock("rw")
        self.assertFalse(r["rw"]); self.assertIn("read-only", r["message"])
        self.assertEqual(len([c for c in n if c[0] == "mount"]), 2)

    def test_unusable_inside_is_locked_again(self):
        self.probe = {"fstype": "LVM2_member", "uuid": INNER}
        with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr", io.StringIO()):
            self.unlock()
        self.assertEqual([u for u, _ in self.calls.locked], [BOX]); self.assertEqual(self.mounts(), [])

    def test_mount_failure_is_locked_again(self):
        with mock.patch.object(self.p, "run", lambda cmd, **kw: subprocess.CompletedProcess(cmd, 32 if cmd[0] == "mount" else 0, "", "bad")):
            with self.assertRaises(SystemExit), mock.patch.object(sys, "stderr", io.StringIO()):
                self.unlock()
        self.assertEqual([u for u, _ in self.calls.locked], [BOX])

    def test_bad_input_and_wrong_passphrase_change_nothing(self):
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            for mode, text in (("maybe", None), ("rw", "not json")):
                with self.assertRaises(SystemExit):
                    self.unlock(mode, text)
            with mock.patch.object(self.p.luksunlock, "open_volume", mock.Mock(side_effect=lk.LuksError("Wrong passphrase or key file. Nothing was changed."))):
                with self.assertRaises(SystemExit):
                    self.unlock()
        self.assertIn("Wrong passphrase", err.getvalue()); self.assertNotIn(SECRET, err.getvalue()); self.assertEqual(self.mounts(), [])

    def test_unknown_uuid_non_luks_and_already_unlocked_are_refused(self):
        with mock.patch.object(sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                self.p.cmd_luks_lock("ffffffff-1111-4222-8333-444455556666")
            t = tree(); t["blockdevices"][0]["children"][0]["fstype"] = "ext4"
            with mock.patch.object(self.p.storage, "lsblk", lambda: storage.parse_lsblk(t)), self.assertRaises(SystemExit):
                self.unlock()
            with mock.patch.object(self.p.storage, "lsblk", lambda: storage.parse_lsblk(tree(True))), self.assertRaises(SystemExit):
                self.unlock()
        self.assertEqual(self.calls.opened, [])

    def test_lock_and_close_all(self):
        with mock.patch.object(sys, "stdout", io.StringIO()):
            self.p.cmd_luks_lock(BOX)
        self.assertEqual(self.calls.locked[0], (BOX, {"protected": (self.p.DATA_MP,)}))
        self.calls.locked.clear()
        with mock.patch.object(self.p.luksunlock, "our_mappings", lambda: [(BOX, "victor-luks-" + BOX)]), mock.patch.object(sys, "stdout", io.StringIO()):
            self.p.cmd_luks_close_all()
        self.assertEqual(self.calls.locked, [(BOX, {"lazy": True})])

    def test_verbs_are_registered_with_exact_argument_counts(self):
        v = self.p.VERBS
        self.assertEqual((v["luks-unlock"][1], v["luks-lock"][1], v["luks-close-all"][1]), (2, 1, 0))


class Packaging(unittest.TestCase):
    def test_gui_tab_and_units(self):
        tk = open(os.path.join(LIB, "victorlib", "tk_ext", "luks.py")).read()
        self.assertIn('show="*"', tk); self.assertIn('pw.delete(0, "end")', tk)
        self.assertLess(tk.index('pw.delete(0, "end")'), tk.index("app.bg(lambda: app.ctl(*args"))
        self.assertNotIn("print(", tk)
        base = os.path.join(HERE, "..", "config")
        self.assertIn("\ncryptsetup\n", open(os.path.join(base, "package-lists", "10-base.list.chroot")).read())
        self.assertIn("victor-luks-close.service", open(os.path.join(base, "hooks", "live", "0200-victor-config.hook.chroot")).read())
        self.assertIn("luksunlock.py", open(os.path.join(HERE, "..", "build.sh")).read())
        self.assertIn("ExecStop=-/usr/local/lib/victorlinux/victor-priv luks-close-all",
                      open(os.path.join(base, "includes.chroot_after_packages", "etc", "systemd", "system", "victor-luks-close.service")).read())


if __name__ == "__main__":
    unittest.main()
