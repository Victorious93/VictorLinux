"""Static contract checks; never invoke privileged installer or mount helpers."""
import pathlib
import re
import subprocess
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
PREVIEW = BASE / "installer-preview"

import os
import shutil
import stat
import tempfile

STUBS = {
    "chroot": '#!/bin/sh\nshift\nexec "$@"\n',
    "getent": '#!/bin/sh\ncase "$1" in passwd) [ -n "$FAKE_PASSWD" ] && echo "$FAKE_PASSWD" || exit 2;; '
              'shadow) echo "victor:$FAKE_HASH:20000:0:99999:7:::";; esac\n',
    "id": '#!/bin/sh\necho "victor audio video wireshark victor-admin"\n',
    "userdel": '#!/bin/sh\necho "$@" >> "$FAKE_LOG"\n',
    "logger": '#!/bin/sh\nshift 2\necho "log $*" >> "$FAKE_LOG"\n',
}


class PlaceholderOwnerHookTests(unittest.TestCase):
    """finish-install.d/05victor-owner, run with stub chroot/getent/id/userdel (no real target)."""

    def run_hook(self, passwd="victor:x:1000:1000:VictorLinux owner:/home/victor:/bin/bash", hash_="!", marker=True):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        bin_ = d / "bin"
        bin_.mkdir()
        for name, body in STUBS.items():
            (bin_ / name).write_text(body)
            (bin_ / name).chmod(0o755)
        target = d / "target"
        (target / "usr/share/victorlinux").mkdir(parents=True)
        if marker:
            (target / "usr/share/victorlinux/installer-preview").write_text("experimental\n")
        log = d / "log"
        log.write_text("")
        env = dict(os.environ, PATH=f"{bin_}:{os.environ['PATH']}", VICTOR_TARGET=str(target),
                   FAKE_PASSWD=passwd or "", FAKE_HASH=hash_, FAKE_LOG=str(log))
        r = subprocess.run(["sh", str(PREVIEW / "finish-install-05victor-owner")], env=env, capture_output=True, text=True)
        groups = target / "var/lib/victorlinux-installer/image-groups"
        calls = [l for l in log.read_text().splitlines() if not l.startswith("log ")]
        return r.returncode, calls, groups.read_text() if groups.exists() else None

    def test_the_locked_placeholder_is_removed_and_its_groups_recorded(self):
        rc, calls, groups = self.run_hook()
        self.assertEqual(rc, 0)
        self.assertEqual(calls, ["victor"])                         # userdel victor, without -r: the home is kept
        self.assertEqual(groups.split(), ["audio", "video", "wireshark", "victor-admin"])

    def test_anything_but_the_exact_placeholder_is_left_alone(self):
        for kw in ({"hash_": "$6$salt$realhash"}, {"passwd": "victor:x:1001:1001::/home/victor:/bin/bash"},
                   {"passwd": None}, {"marker": False}):
            with self.subTest(**{k: str(v) for k, v in kw.items()}):
                rc, calls, groups = self.run_hook(**kw)
                self.assertEqual(rc, 0)
                self.assertEqual(calls, [])
                self.assertIsNone(groups)

    def test_the_build_puts_it_in_the_installer_before_user_setup(self):
        build = (BASE / "build.sh").read_text()
        self.assertIn("config/includes.installer/usr/lib/finish-install.d/05victor-owner", build)
        mode = (PREVIEW / "finish-install-05victor-owner").stat().st_mode
        self.assertTrue(mode & stat.S_IXUSR)


class InstalledPreviewContract(unittest.TestCase):
    def test_preseed_only_account_choice_and_late_hook(self):
        lines = [x.split(None, 3) for x in (PREVIEW / "preseed.cfg").read_text().splitlines()
                 if x.strip() and not x.lstrip().startswith("#")]
        self.assertEqual({x[1] for x in lines}, {"passwd/username", "passwd/root-login", "passwd/make-user", "preseed/late_command"})
        self.assertEqual(len(lines), 4)
        self.assertTrue(all(x[0] == "d-i" and len(x) == 4 for x in lines))
        self.assertIn(["d-i", "passwd/username", "string", "victor"], lines)
        self.assertIn(["d-i", "preseed/late_command", "string", "in-target /usr/local/lib/victorlinux/victor-install-finalize"], lines)

    def test_live_is_default_and_candidate_named(self):
        source = (BASE / "build.sh").read_text()
        self.assertIn('INSTALLER=none; SUFFIX=""', source)
        self.assertIn('--installer-preview) INSTALLER=live; SUFFIX="-installer-preview"', source)
        self.assertIn('--debian-installer "$INSTALLER"', source)
        self.assertIn('if [ "$INSTALLER" = live ]; then', source)
        self.assertIn('config/includes.installer/preseed.cfg', source)
        self.assertIn('amd64${SUFFIX}', source)
        self.assertIn("victor-installed-backup", source)
        self.assertIn('INSTALLER=none; SUFFIX=""', source)

    def test_scripts_parse_and_refuse_direct_disk_writes(self):
        for name in ("victor-install-finalize", "victor-installed-storage"):
            file = PREVIEW / name
            subprocess.run(["bash", "-n", str(file)], check=True)
            source = file.read_text()
            self.assertNotRegex(source, r"(?m)^\s*(dd|wipefs|mkfs\S*|parted|sfdisk|fdisk|sgdisk)\s")
        finalize = (PREVIEW / "victor-install-finalize").read_text()
        self.assertIn("boot=live", finalize)
        self.assertIn("getent shadow victor", finalize)
        self.assertIn("autologin-user=\n", finalize)
        self.assertIn("mask victor-owner-console.service victor-access.service", finalize)
        self.assertIn("installed-preview", finalize)
        self.assertIn("sudo", finalize)

if __name__ == "__main__":
    unittest.main()
