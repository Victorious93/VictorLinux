"""Virus scan (victorclam.py, the virus-* verbs of victor-security and victor-security-priv, the Tk card): host tests,
no ClamAV and no network needed."""
import ast
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
INC = BASE / "config" / "includes.chroot_after_packages"
LIB = INC / "usr" / "local" / "lib" / "victorlinux"
sys.path.insert(0, str(LIB))
import victorclam as vc  # noqa: E402

CLEAN = """
----------- SCAN SUMMARY -----------
Known viruses: 8700000
Engine version: 1.4.3
Scanned directories: 12
Scanned files: 340
Infected files: 0
Data scanned: 120.50 MiB
Time: 9.100 sec (0 m 9 s)
"""

FOUND = """/home/victor/Downloads/eicar.com: Eicar-Test-Signature FOUND
/home/victor/odd: name.txt: Win.Test.Something FOUND

----------- SCAN SUMMARY -----------
Scanned files: 41
Infected files: 2
Total errors: 1
"""


class FakeRunner:
    def __init__(self, version="ClamAV 1.4.3/27500/Tue Dec 30 09:22:01 2026", scan_out=CLEAN, scan_rc=0,
                 fresh_rc=0, fresh_out="daily.cvd updated"):
        self.calls = []
        self.version, self.scan_out, self.scan_rc = version, scan_out, scan_rc
        self.fresh_rc, self.fresh_out = fresh_rc, fresh_out

    def __call__(self, argv, timeout=None):
        self.calls.append((argv, timeout))
        if argv[:2] == ["clamscan", "--version"]:
            return subprocess.CompletedProcess(argv, 0, self.version + "\n", "")
        if argv[0] == "clamscan":
            return subprocess.CompletedProcess(argv, self.scan_rc, self.scan_out, "")
        if argv[0] == "freshclam":
            return subprocess.CompletedProcess(argv, self.fresh_rc, self.fresh_out, "")
        raise AssertionError(argv)


def db_root(test, parts=("main.cvd", "daily.cld", "bytecode.cvd")):
    d = pathlib.Path(tempfile.mkdtemp())
    test.addCleanup(shutil.rmtree, d)
    (d / vc.DB_DIR).mkdir(parents=True)
    for p in parts:
        (d / vc.DB_DIR / p).write_bytes(b"x")
    return str(d)


class VersionTests(unittest.TestCase):
    def test_with_and_without_definitions(self):
        self.assertEqual(vc.parse_version("ClamAV 1.4.3/27500/Tue Dec 30 09:22:01 2026\n"),
                         {"engine": "1.4.3", "db_version": 27500, "db_date": "Tue Dec 30 09:22:01 2026"})
        self.assertEqual(vc.parse_version("ClamAV 1.0.7"), {"engine": "1.0.7", "db_version": None, "db_date": None})
        self.assertIsNone(vc.parse_version(""))
        self.assertIsNone(vc.parse_version("something else"))


class StatusTests(unittest.TestCase):
    def test_ready(self):
        st = vc.status(db_root(self), FakeRunner())
        self.assertTrue(st["installed"])
        self.assertEqual(st["definitions"], ["main", "daily", "bytecode"])
        self.assertIn("Tue Dec 30", st["detail"])

    def test_no_definitions_says_to_update(self):
        st = vc.status(db_root(self, ()), FakeRunner(version="ClamAV 1.4.3"))
        self.assertEqual(st["definitions"], [])
        self.assertIn("Update virus definitions", st["detail"])

    def test_empty_or_linked_files_do_not_count(self):
        root = db_root(self, ())
        (pathlib.Path(root) / vc.DB_DIR / "main.cvd").write_bytes(b"")
        os.symlink("/etc/passwd", pathlib.Path(root) / vc.DB_DIR / "daily.cvd")
        self.assertEqual(vc.definitions_present(root), [])

    def test_not_installed(self):
        def missing(argv, timeout=None):
            raise FileNotFoundError(argv[0])
        st = vc.status(db_root(self), missing)
        self.assertFalse(st["installed"])
        self.assertIn("not part of this build", st["detail"])


class ScanArgvTests(unittest.TestCase):
    def test_reads_only(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        argv = vc.scan_argv(d + "/")
        self.assertEqual(argv[0], "clamscan")
        self.assertEqual(argv[-2:], ["--", d])
        joined = " ".join(argv)
        for bad in ("--remove", "--move", "--copy", "--bell", "--on-"):
            self.assertNotIn(bad, joined)
        self.assertIn("--recursive", argv)
        self.assertIn("--infected", argv)

    def test_refused_paths(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        os.symlink(d, d + "-link")
        self.addCleanup(os.unlink, d + "-link")
        for bad in ("", "relative/path", d + "/missing", d + "-link", "/proc", "/proc/1", "/sys/kernel", "/dev",
                    "/tmp/x\ny", "/tmp/\x00"):
            with self.assertRaises(vc.ClamError, msg=repr(bad)):
                vc.scan_argv(bad)

    def test_system_folders_are_skipped(self):
        argv = vc.scan_argv("/")
        for skip in vc.SKIP_DIRS:
            pat = [a for a in argv if a.startswith("--exclude-dir=")]
            self.assertTrue(any(re.match(p.split("=", 1)[1], skip + "/x") for p in pat), skip)
        self.assertFalse(any(re.match(p.split("=", 1)[1], "/home/victor/proc")
                             for p in argv if p.startswith("--exclude-dir=")))


class ParseScanTests(unittest.TestCase):
    def test_clean(self):
        r = vc.parse_scan(CLEAN, 0)
        self.assertTrue(r["clean"])
        self.assertEqual((r["scanned"], r["infected"], r["findings"]), (340, 0, []))

    def test_found_keeps_paths_with_colons(self):
        r = vc.parse_scan(FOUND, 1)
        self.assertFalse(r["clean"])
        self.assertEqual(r["infected"], 2)
        self.assertEqual(r["errors"], 1)
        self.assertEqual(r["findings"][1], {"path": "/home/victor/odd: name.txt", "signature": "Win.Test.Something"})

    def test_error_without_summary_is_an_error(self):
        with self.assertRaises(vc.ClamError):
            vc.parse_scan("LibClamAV Error: cl_load(): No such file or directory\n", 2)
        with self.assertRaises(vc.ClamError):
            vc.parse_scan(CLEAN, 40)

    def test_error_with_summary_still_reports(self):
        r = vc.parse_scan(CLEAN.replace("Infected files: 0", "Infected files: 0\nTotal errors: 3"), 2)
        self.assertFalse(r["clean"])
        self.assertEqual(r["errors"], 3)

    def test_findings_are_capped(self):
        many = "".join(f"/f{i}: Sig FOUND\n" for i in range(vc.MAX_FINDINGS + 5))
        r = vc.parse_scan(many + "----------- SCAN SUMMARY -----------\nInfected files: %d\n" % (vc.MAX_FINDINGS + 5), 1)
        self.assertEqual(len(r["findings"]), vc.MAX_FINDINGS)
        self.assertTrue(r["truncated"])
        self.assertIn("first", vc.render_scan({**r, "path": "/"}))


class ScanTests(unittest.TestCase):
    def test_scan_needs_definitions(self):
        orig = vc.definitions_present
        vc.definitions_present = lambda root="/": []
        self.addCleanup(setattr, vc, "definitions_present", orig)
        with self.assertRaises(vc.ClamError):
            vc.scan("/", FakeRunner())

    def test_scan_reports_and_renders(self):
        orig = vc.definitions_present
        vc.definitions_present = lambda root="/": ["main", "daily"]
        self.addCleanup(setattr, vc, "definitions_present", orig)
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        run = FakeRunner(scan_out=FOUND, scan_rc=1)
        r = vc.scan(d, run)
        self.assertEqual(r["path"], d)
        self.assertEqual(run.calls[-1][1], vc.SCAN_TIMEOUT)
        text = vc.render_scan(r)
        self.assertIn("Nothing was deleted or moved", text)
        self.assertIn("eicar.com: Eicar-Test-Signature", text)
        clean = vc.render_scan(vc.scan(d, FakeRunner()) )
        self.assertIn("No viruses found", clean)


class UpdateTests(unittest.TestCase):
    def test_fixed_command(self):
        run = FakeRunner()
        self.assertEqual(vc.update_definitions(run), "Virus definitions are updated.")
        self.assertEqual(run.calls, [(["freshclam", "--stdout", "--no-warnings"], vc.UPDATE_TIMEOUT)])

    def test_up_to_date_and_failure(self):
        self.assertIn("already up to date", vc.update_definitions(FakeRunner(fresh_out="daily.cld database is up-to-date")))
        self.assertIn("already up to date", vc.update_definitions(FakeRunner(fresh_rc=1)))
        with self.assertRaises(vc.ClamError) as e:
            vc.update_definitions(FakeRunner(fresh_rc=55, fresh_out="Can't connect to port 443 of host database.clamav.net"))
        self.assertIn("database.clamav.net", str(e.exception))


class PackagingTests(unittest.TestCase):
    def test_packages_and_no_daemon(self):
        lst = (BASE / "config/package-lists/10-base.list.chroot").read_text().split()
        self.assertIn("clamav", lst)
        self.assertIn("clamav-freshclam", lst)
        for name in ("clamav-daemon", "clamdscan", "clamav-milter", "clamonacc"):
            self.assertNotIn(name, lst)

    def test_updater_is_off_at_boot(self):
        hook = (BASE / "config/hooks/live/0200-victor-config.hook.chroot").read_text()
        for verb in ("disable", "mask"):
            line = next(l for l in hook.splitlines() if l.startswith(f"systemctl {verb} clamav-freshclam"))
            for unit in ("clamav-freshclam.service", "clamav-freshclam-once.service", "clamav-freshclam-once.timer"):
                self.assertIn(unit, line.split(), (verb, unit))

    def test_priv_helper_takes_only_the_fixed_update_verb(self):
        src = (LIB / "victor-security-priv").read_text()
        self.assertIn('if argv == ["virus-update"]:', src)
        self.assertNotIn("virus-scan", src)  # scans run as the owner, never as root

    def test_tab_and_cli_parse(self):
        for rel in ("usr/local/bin/victor-security", "usr/local/lib/victorlinux/victor-security-priv",
                    "usr/local/lib/victorlinux/victorlib/tk_ext/security.py", "usr/local/lib/victorlinux/victorclam.py"):
            ast.parse((INC / rel).read_text(), rel)
        tab = (LIB / "victorlib/tk_ext/security.py").read_text()
        for verb in ('"virus-status"', '"virus-update"', '"virus-scan"'):
            self.assertIn(verb, tab)


class PrivHelperTests(unittest.TestCase):
    def run_priv(self, args):
        code = (
            "import os, sys, runpy\n"
            f"sys.path.insert(0, {str(LIB)!r})\n"
            "import victorclam as vc\n"
            "os.geteuid = lambda: 0\n"
            "calls = []\n"
            "def fake(argv, timeout=None):\n"
            "    calls.append(argv)\n"
            "    print('RAN', argv, file=sys.stderr)\n"
            "    return __import__('subprocess').CompletedProcess(argv, 0, 'updated', '')\n"
            "vc._run = fake\n"
            "vc.update_definitions.__defaults__ = (fake,)\n"
            f"sys.argv = ['victor-security-priv', *{list(args)!r}]\n"
            f"runpy.run_path({str(LIB / 'victor-security-priv')!r}, run_name='__main__')\n"
        )
        return subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True)

    def test_update_runs_freshclam_only(self):
        r = self.run_priv(["virus-update"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Virus definitions are updated.", r.stdout)
        self.assertIn("RAN ['freshclam', '--stdout', '--no-warnings']", r.stderr)

    def test_extra_arguments_are_refused(self):
        for args in (["virus-update", "--datadir=/tmp"], ["virus-scan", "/"], ["virus-update", "x"]):
            r = self.run_priv(args)
            self.assertEqual(r.returncode, 2, (args, r.stderr))
            self.assertNotIn("RAN", r.stderr)


if __name__ == "__main__":
    unittest.main()
