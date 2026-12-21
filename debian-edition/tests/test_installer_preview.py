"""Static contract checks; never invoke privileged installer or mount helpers."""
import pathlib
import re
import subprocess
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
PREVIEW = BASE / "installer-preview"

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
