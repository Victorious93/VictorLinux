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
