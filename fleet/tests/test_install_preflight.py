"""Read-only installer inventory (`victor-install-check`): the failure paths and the "never approve a target" rules.

No source change. Uses fake `lsblk` output only; nothing here reads a real disk, mounts anything or installs anything.
"""
import contextlib
import io
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from victorfleet import install_preflight as pf


def lsblk_result(payload, code=0):
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, code, payload if isinstance(payload, str) else json.dumps(payload), "")
    return run


class DescribeTests(unittest.TestCase):
    def test_nothing_is_ever_allowed_and_status_follows_mounts(self):
        disks = [
            {"type": "disk", "path": "/dev/sda", "size": 100, "ro": False, "rm": False, "tran": "sata", "model": "M1", "serial": "S1",
             "children": [{"type": "part", "fstype": "ext4", "mountpoints": ["/"]}]},
            {"type": "disk", "path": "/dev/sdb", "size": 200, "ro": True, "rm": True, "tran": "usb", "model": None, "serial": None},
        ]
        rows = pf.describe(disks)
        self.assertEqual([r["path"] for r in rows], ["/dev/sda", "/dev/sdb"])
        self.assertEqual([r["status"] for r in rows], ["in_use", "not_validated_for_install"])
        self.assertTrue(all(r["install_allowed"] is False for r in rows))
        self.assertEqual(rows[0]["transport"], "sata")
        self.assertEqual(rows[0]["size_bytes"], 100)
        self.assertEqual(rows[1]["read_only"], True)
        self.assertEqual(rows[1]["removable"], True)
        self.assertIsNone(rows[1]["model"])

    def test_a_mount_deep_in_the_tree_marks_the_whole_disk_in_use(self):
        disk = {"type": "disk", "path": "/dev/nvme0n1", "children": [
            {"type": "part", "children": [{"type": "crypt", "fstype": "ext4", "children": [
                {"type": "lvm", "fstype": "xfs", "mountpoints": [None, "/home", "/home"]}]}]}]}
        row = pf.describe([disk])[0]
        self.assertEqual(row["status"], "in_use")
        self.assertEqual(row["mountpoints"], ["/home"])
        self.assertEqual(row["filesystems"], ["ext4", "xfs"])

    def test_empty_or_null_mount_entries_do_not_count_as_mounted(self):
        disk = {"type": "disk", "path": "/dev/sdc", "children": [
            {"type": "part", "fstype": "vfat", "mountpoints": [None, ""]}, {"type": "part", "mountpoints": None}]}
        row = pf.describe([disk])[0]
        self.assertEqual(row["status"], "not_validated_for_install")
        self.assertEqual(row["mountpoints"], [])
        self.assertEqual(row["filesystems"], ["vfat"])

    def test_only_whole_disks_are_listed(self):
        rows = pf.describe([{"type": "loop", "path": "/dev/loop0"}, {"type": "rom", "path": "/dev/sr0"},
                            {"type": "part", "path": "/dev/sda1"}, {"path": "/dev/unknown"}, {"type": "disk", "path": "/dev/sda"}])
        self.assertEqual([r["path"] for r in rows], ["/dev/sda"])

    def test_no_disks_is_an_empty_list(self):
        self.assertEqual(pf.describe([]), [])

    def test_unmounted_does_not_mean_safe_to_erase(self):
        row = pf.describe([{"type": "disk", "path": "/dev/sdd", "children": [{"type": "part", "fstype": "ntfs"}]}])[0]
        self.assertEqual(row["status"], "not_validated_for_install")
        self.assertFalse(row["install_allowed"])
        self.assertEqual(row["filesystems"], ["ntfs"])


class InventoryTests(unittest.TestCase):
    def test_runs_only_a_read_only_lsblk_with_a_timeout(self):
        seen = {}

        def run(argv, **kwargs):
            seen["argv"], seen["kwargs"] = argv, kwargs
            return subprocess.CompletedProcess(argv, 0, json.dumps({"blockdevices": []}), "")

        self.assertEqual(pf.inventory(run), [])
        self.assertEqual(seen["argv"][0], "lsblk")
        self.assertFalse({"mount", "umount", "wipefs", "dd", "mkfs", "parted", "sgdisk"} & set(seen["argv"]))
        self.assertEqual(seen["kwargs"].get("timeout"), 15)
        self.assertTrue(seen["kwargs"].get("check"))

    def test_bad_lsblk_output_is_refused(self):
        for payload in ("not json", "[]", "null", json.dumps({}), json.dumps({"blockdevices": None}),
                        json.dumps({"blockdevices": {"name": "sda"}})):
            with self.assertRaises((ValueError, AttributeError), msg=payload):
                pf.inventory(lsblk_result(payload))


class MainTests(unittest.TestCase):
    def run_main(self, run):
        out = io.StringIO()
        # `inventory(run=subprocess.run)` binds its default when the module loads, so patching `subprocess.run`
        # later would not reach it and main() would run the real lsblk. Replace the bound default instead.
        with patch.object(pf.inventory, "__defaults__", (run,)), patch.object(sys, "argv", ["victor-install-check"]), contextlib.redirect_stdout(out):
            code = pf.main()
        return code, json.loads(out.getvalue())

    def test_the_fake_lsblk_is_the_one_that_runs(self):
        calls = []

        def run(argv, **kwargs):
            calls.append(argv[0])
            return subprocess.CompletedProcess(argv, 0, json.dumps({"blockdevices": [{"type": "disk", "path": "/dev/fake"}]}), "")

        code, report = self.run_main(run)
        self.assertEqual(calls, ["lsblk"])
        self.assertEqual([d["path"] for d in report["disks"]], ["/dev/fake"])

    def test_a_good_inventory_never_offers_an_installer(self):
        fixture = [{"type": "disk", "path": "/dev/sda", "size": 1}]
        code, report = self.run_main(lsblk_result({"blockdevices": fixture}))
        self.assertEqual(code, 0)
        self.assertIs(report["installer_available"], False)
        self.assertEqual(report["disks"][0]["install_allowed"], False)
        self.assertIn("No target is approved", report["note"])
        self.assertIn(report["firmware"], ("UEFI", "legacy_or_unknown"))

    def test_failures_report_an_error_and_exit_2_without_an_installer(self):
        failures = [
            lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError("lsblk")),
            lambda argv, **kw: (_ for _ in ()).throw(subprocess.CalledProcessError(32, argv)),
            lambda argv, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, 15)),
            lsblk_result("not json"),
            lsblk_result({"blockdevices": "x"}),
        ]
        for run in failures:
            code, report = self.run_main(run)
            self.assertEqual(code, 2)
            self.assertIs(report["installer_available"], False)
            self.assertIn("error", report)
            self.assertNotIn("disks", report)


if __name__ == "__main__":
    unittest.main()
