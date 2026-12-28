"""Host checks for the CI-only unattended install test (install_auto_vm.py). No QEMU is started."""
import gzip
import importlib.machinery
import importlib.util
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

HERE = pathlib.Path(__file__).resolve().parent
SHIPPED = (HERE.parent / "installer-preview" / "preseed.cfg").read_text()


def load():
    loader = importlib.machinery.SourceFileLoader("install_auto_vm_under_test", str(HERE / "install_auto_vm.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


A = load()


class CpioTests(unittest.TestCase):
    def test_round_trip_and_the_later_archive_wins(self):
        first = gzip.compress(A.cpio_newc({"preseed.cfg": b"old\n", "etc/x": b"keep"}))
        second = gzip.compress(A.cpio_newc({"preseed.cfg": b"new\n"}))
        blob = A.gunzip_all(first + second)
        self.assertEqual(A.cpio_read(blob, "preseed.cfg"), b"new\n")
        self.assertEqual(A.cpio_read(blob, "etc/x"), b"keep")
        self.assertIsNone(A.cpio_read(blob, "missing"))

    @unittest.skipUnless(shutil.which("cpio"), "needs the cpio tool")
    def test_reads_an_archive_made_by_gnu_cpio_and_gnu_cpio_reads_ours(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "src").mkdir()
            (d / "src" / "preseed.cfg").write_text(SHIPPED)
            made = subprocess.run(["cpio", "-o", "-H", "newc", "--quiet"], cwd=d / "src", input=b"preseed.cfg\n",
                                  capture_output=True, check=True).stdout
            self.assertEqual(A.cpio_read(made, "preseed.cfg").decode(), SHIPPED)
            (d / "out").mkdir()
            subprocess.run(["cpio", "-i", "--quiet"], cwd=d / "out", input=A.cpio_newc({"preseed.cfg": b"x\n"}), check=True)
            self.assertEqual((d / "out" / "preseed.cfg").read_bytes(), b"x\n")


class PreseedTests(unittest.TestCase):
    def test_the_shipped_preseed_comes_first_unchanged_and_test_answers_follow(self):
        seed = A.test_preseed(SHIPPED, "$6$salt$hash", "bios")
        self.assertTrue(seed.startswith(SHIPPED.rstrip("\n")))
        tail = seed[len(SHIPPED.rstrip("\n")):]
        self.assertIn("TEST-ONLY", tail)
        self.assertIn("d-i partman-auto/disk string /dev/vda", tail)
        self.assertIn("d-i grub-installer/bootdev string /dev/vda", tail)
        self.assertIn("d-i passwd/user-password-crypted password $6$salt$hash", tail)
        self.assertIn("d-i netcfg/enable boolean false", tail)
        self.assertIn("in-target /usr/local/lib/victorlinux/victor-install-finalize", seed)
        self.assertNotIn("force-efi-extra-removable", seed)
        self.assertIn("force-efi-extra-removable boolean true", A.test_preseed(SHIPPED, "$6$s$h", "uefi"))

    def test_refuses_a_preseed_that_is_not_the_installer_preview_or_already_answers_the_disk(self):
        with self.assertRaises(A.InstallTestError):
            A.test_preseed("d-i passwd/username string someone\n", "$6$s$h", "bios")
        with self.assertRaises(A.InstallTestError):
            A.test_preseed(SHIPPED + "d-i partman-auto/disk string /dev/sda\n", "$6$s$h", "bios")

    @unittest.skipUnless(shutil.which("openssl"), "needs openssl")
    def test_password_hash_is_sha512_crypt_and_does_not_contain_the_password(self):
        value = A.password_hash("not-a-real-password")
        self.assertTrue(value.startswith("$6$"))
        self.assertNotIn("not-a-real-password", value)

    def test_a_non_installer_iso_name_is_refused_before_anything_runs(self):
        with tempfile.TemporaryDirectory() as d:
            iso = pathlib.Path(d) / "VictorLinux-portable.iso"
            iso.write_bytes(b"")
            self.assertEqual(A.main([str(iso), os.path.join(d, "out")]), 2)
            self.assertFalse(os.path.exists(os.path.join(d, "out")))


class FakeProc:
    def __init__(self, exits_after):
        self.calls, self.exits_after, self.returncode = 0, exits_after, None

    def poll(self):
        self.calls += 1
        if self.exits_after is not None and self.calls > self.exits_after:
            self.returncode = 0
        return self.returncode


class WatchInstallTests(unittest.TestCase):
    def run_watch(self, proc, log_lines, grow=True):
        with tempfile.TemporaryDirectory() as d:
            log = pathlib.Path(d) / "syslog"
            t = {"now": 0.0}
            lines = iter(log_lines)

            def sleep(n):
                t["now"] += n
                nxt = next(lines, None)
                if nxt is not None:
                    with open(log, "a") as f:
                        f.write(nxt + "\n")
            return A.watch_install(proc, log, clock=lambda: t["now"], sleep=sleep)

    def test_a_clean_exit_returns_none(self):
        self.assertIsNone(self.run_watch(FakeProc(3), ["a", "b", "c"]))

    def test_a_failed_preseed_command_stops_the_wait_at_once(self):
        why = self.run_watch(FakeProc(None), ["ok", "debconf: --> INPUT critical preseed/command_failed", "GO"])
        self.assertIn("preseed command failed", why)

    def test_an_installer_log_that_stops_changing_is_a_stall(self):
        why = self.run_watch(FakeProc(None), ["one line"])
        self.assertIn("did not change", why)


if __name__ == "__main__":
    unittest.main()


class UpgradeStepTests(unittest.TestCase):
    """The in-place upgrade step: newer copies of the build's own packages, on a read-only second disk."""

    def test_dpkg_verify_output(self):
        self.assertTrue(A.verify_clean(0, ""))
        self.assertTrue(A.verify_clean(0, "\n  \n"))
        self.assertFalse(A.verify_clean(0, "??5?????? c /etc/x"))
        self.assertFalse(A.verify_clean(0, "missing     /usr/local/bin/victor-ctl"))
        self.assertFalse(A.verify_clean(1, ""))

    def test_second_disk_is_read_only(self):
        orig = A.firmware_args
        A.firmware_args = lambda firmware, work: []
        try:
            cmd = A.base_qemu(pathlib.Path("/tmp"), "bios", "/tmp/d.qcow2", extra="/tmp/u.iso")
            plain = A.base_qemu(pathlib.Path("/tmp"), "bios", "/tmp/d.qcow2")
        finally:
            A.firmware_args = orig
        self.assertIn("file=/tmp/u.iso,format=raw,if=none,id=upd,readonly=on", cmd)
        self.assertNotIn("id=upd", " ".join(plain))
        self.assertIn("-nic", plain)
        self.assertEqual(plain[plain.index("-nic") + 1], "none")     # still no network in the guest

    @unittest.skipUnless(shutil.which("dpkg-deb") and shutil.which("xorriso"), "needs dpkg-deb and xorriso")
    def test_newer_packages_raise_the_version_and_add_only_the_marker(self):
        import sys
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            tree, pkgs, work = d / "tree", d / "pkgs", d / "work"
            work.mkdir()
            for rel, mode in (("usr/local/bin/victor-ctl", 0o755), ("usr/local/lib/victorlinux/victor-owner-setup", 0o700)):
                p = tree / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text("#!/bin/sh\n")
                p.chmod(mode)
            for t in ("victor-install-finalize", "victor-installed-storage", "victor-installed-verify", "victor-installed-backup"):
                p = tree / "usr/local/lib/victorlinux" / t
                p.write_text("#!/bin/sh\n")
                p.chmod(0o755)
            v = "0.1~20261227210000+gabc"
            subprocess.run([sys.executable, "-I", str(HERE.parent / "scripts/victor-pkg.py"), str(tree), str(pkgs),
                            "--version", v, "--preview"], check=True, capture_output=True)
            iso, old, new = A.make_newer_packages(pkgs, work)
            self.assertEqual((old, new), (v, v + "+upgradetest1"))
            self.assertEqual(subprocess.run(["dpkg", "--compare-versions", new, "gt", old]).returncode, 0)
            listing = subprocess.run(["xorriso", "-indev", str(iso), "-find", "/", "-name", "*.deb"],
                                     capture_output=True, text=True).stdout
            self.assertIn(f"victorlinux-core_{new}_all.deb", listing)
            self.assertIn(f"victorlinux-installed_{new}_all.deb", listing)
            core = work / "upgrade" / f"victorlinux-core_{new}_all.deb"
            inst = work / "upgrade" / f"victorlinux-installed_{new}_all.deb"
            self.assertEqual(A.deb_field(core, "Version"), new)
            self.assertEqual(A.deb_field(inst, "Depends"), f"victorlinux-core (= {new})")
            files = subprocess.run(["dpkg-deb", "-c", str(core)], capture_output=True, text=True, check=True).stdout
            self.assertIn("./" + A.UPGRADE_MARKER, files)
            self.assertIn("-rwx------ root/root", [l[:21] for l in files.splitlines() if l.endswith("victor-owner-setup")][0])

    def test_refuses_a_folder_without_both_packages(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(A.InstallTestError):
                A.make_newer_packages(d, pathlib.Path(d))
