"""Unit tests for VictorLinux Debian install-to-disk v1 (planner, refusal rules, confirmations, executor)."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.abspath(os.path.join(HERE, "..", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux"))
if LIB not in sys.path:
    sys.path.insert(0, LIB)

from victorlib import disk_installer as di

GiB = di.GiB
MiB = di.MiB


def make_spare_disk(**overrides):
    d = {
        "name": "sdb",
        "path": "/dev/sdb",
        "type": "disk",
        "size": 64 * GiB,
        "model": "SPARE SSD 64G",
        "serial": "SN-SPARE-001",
        "tran": "sata",
        "rm": False,
        "ro": False,
        "maj:min": "8:16",
        "mountpoints": [],
        "children": [],
    }
    d.update(overrides)
    return d


def make_victordata_disk():
    return {
        "name": "sdc",
        "path": "/dev/sdc",
        "type": "disk",
        "size": 128 * GiB,
        "model": "DATA STICK",
        "serial": "SN-VDATA-999",
        "tran": "usb",
        "rm": True,
        "ro": False,
        "maj:min": "8:32",
        "mountpoints": [],
        "children": [{
            "name": "sdc1",
            "path": "/dev/sdc1",
            "type": "part",
            "size": 100 * GiB,
            "fstype": "ext4",
            "label": "VICTORDATA",
            "uuid": "11111111-2222-3333-4444-555555555555",
            "mountpoints": [],
        }],
    }


class TestPlannerAndLayout(unittest.TestCase):
    def test_no_default_target_disk(self):
        with self.assertRaises(di.InstallerError):
            di.build_plan(None, [make_spare_disk()])
        with self.assertRaises(di.InstallerError):
            di.build_plan("", [make_spare_disk()])
        cand = di.list_candidates(all_disks=[make_spare_disk()])
        self.assertIsNone(cand["default_target"])

    def test_plain_gpt_layout(self):
        layout = di.compute_gpt_layout(64 * GiB, encrypt=False)
        self.assertEqual(layout["partition_table"], "gpt")
        self.assertFalse(layout["encrypted_root"])
        self.assertFalse(layout["bootloader"]["secure_boot_supported"])
        parts = layout["partitions"]
        self.assertEqual([p["gpt_type"] for p in parts], ["EF02", "EF00", "8300"])
        self.assertEqual(parts[0]["size_bytes"], 2 * MiB)
        self.assertEqual(parts[1]["size_bytes"], 512 * MiB)
        self.assertEqual(parts[1]["filesystem"], "vfat")
        self.assertEqual(parts[2]["filesystem"], "ext4")
        self.assertFalse(parts[2]["luks"]["enabled"])
        self.assertLessEqual(parts[2]["end_bytes"], 64 * GiB)
        for p in parts:
            self.assertEqual(p["start_bytes"] % MiB, 0)
            self.assertEqual(p["size_bytes"] % MiB, 0)

    def test_encrypted_luks2_gpt_layout(self):
        layout = di.compute_gpt_layout(64 * GiB, encrypt=True)
        self.assertTrue(layout["encrypted_root"])
        parts = layout["partitions"]
        self.assertEqual([p["role"] for p in parts], ["bios_grub", "efi", "boot", "root"])
        self.assertEqual([p["number"] for p in parts], [1, 2, 3, 4])
        boot, root = parts[2], parts[3]
        # GRUB cannot open argon2id, so /boot must be a plain filesystem outside the encrypted volume.
        self.assertEqual((boot["filesystem"], boot["mountpoint"], boot["size_bytes"]), ("ext4", "/boot", GiB))
        self.assertEqual(boot["start_bytes"], parts[1]["end_bytes"])
        self.assertEqual(root["start_bytes"], boot["end_bytes"])
        self.assertLessEqual(root["end_bytes"], 64 * GiB)
        self.assertEqual(root["filesystem"], "luks2+ext4")
        self.assertTrue(root["luks"]["enabled"])
        self.assertEqual(root["luks"]["type"], "luks2")
        self.assertEqual(root["luks"]["pbkdf"], "argon2id")

    def test_partition_path_naming(self):
        self.assertEqual(di.partition_path("/dev/sda", 2), "/dev/sda2")
        self.assertEqual(di.partition_path("/dev/nvme0n1", 3), "/dev/nvme0n1p3")
        self.assertEqual(di.partition_path("/dev/loop0", 1), "/dev/loop0p1")

    def test_dry_run_plan_includes_warnings_and_untouched_victordata(self):
        plan = di.build_plan("/dev/sdb", [make_spare_disk(), make_victordata_disk()], encrypt=True)
        self.assertEqual(plan["mode"], "dry-run")
        self.assertTrue(plan["eligible"])
        self.assertIn("Secure Boot is NOT supported", plan["secure_boot_notice"])
        self.assertIn("victor-installed-backup", plan["backup_warning"])
        self.assertEqual(len(plan["victordata_drives_untouched"]), 1)
        self.assertEqual(plan["victordata_drives_untouched"][0]["label"], "VICTORDATA")
        self.assertIn("never formatted", plan["victordata_drives_untouched"][0]["policy"])
        self.assertEqual(plan["required_confirmations"]["confirm_serial"], "SN-SPARE-001")
        self.assertEqual(plan["required_confirmations"]["ack_erase"], "ERASE WHOLE DISK SN-SPARE-001")
        self.assertEqual(plan["required_confirmations"]["confirm_encrypt"], "ENCRYPT /dev/sdb")


class TestRefusalRules(unittest.TestCase):
    def test_refuses_boot_live_medium(self):
        for mp in ("/run/live/medium", "/lib/live/mount/medium"):
            d = make_spare_disk(children=[{"name": "sdb1", "mountpoints": [mp]}])
            reasons = di.refusal_reasons(d)
            self.assertTrue(any("live boot/source medium" in r for r in reasons), reasons)

    def test_refuses_running_system_and_root_majmin(self):
        d = make_spare_disk(children=[{"name": "sdb1", "maj:min": "8:17", "mountpoints": []}])
        reasons = di.refusal_reasons(d, root_majmin="8:17")
        self.assertTrue(any("running root filesystem" in r for r in reasons), reasons)

    def test_refuses_phone_exposed_media(self):
        for model in ("Linux File-Stor Gadget", "DriveDroid ISO", "Victorious Flash", "Android Mass Storage"):
            d = make_spare_disk(model=model, tran="usb", rm=True)
            reasons = di.refusal_reasons(d)
            self.assertTrue(any("phone-exposed" in r for r in reasons), (model, reasons))

    def test_refuses_mounted_disk(self):
        d = make_spare_disk(children=[{"name": "sdb1", "mountpoints": ["/mnt/existing"]}])
        reasons = di.refusal_reasons(d)
        self.assertTrue(any("mounted partitions" in r for r in reasons), reasons)

    def test_refuses_readonly_disk(self):
        d = make_spare_disk(ro=True)
        reasons = di.refusal_reasons(d)
        self.assertTrue(any("read-only" in r for r in reasons), reasons)

    def test_refuses_victordata_disk(self):
        reasons = di.refusal_reasons(make_victordata_disk())
        self.assertTrue(any("VICTORDATA" in r for r in reasons), reasons)

    def test_refuses_missing_serial(self):
        d = make_spare_disk(serial="")
        reasons = di.refusal_reasons(d)
        self.assertTrue(any("serial" in r for r in reasons), reasons)

    def test_refuses_too_small(self):
        d = make_spare_disk(size=8 * GiB)
        reasons = di.refusal_reasons(d)
        self.assertTrue(any("too small" in r for r in reasons), reasons)

    def test_refuses_loop_without_allow_loop(self):
        d = make_spare_disk(name="loop0", path="/dev/loop0", type="loop", size=128 * MiB, serial="LOOP-test.img")
        reasons = di.refusal_reasons(d, allow_loop=False)
        self.assertTrue(any("loop device refused" in r for r in reasons), reasons)
        self.assertEqual(di.refusal_reasons(d, allow_loop=True), [])


class TestConfirmationsAndExecutor(unittest.TestCase):
    def test_confirmations_strict_and_never_leak_passphrase(self):
        plan = di.build_plan("/dev/sdb", [make_spare_disk()], encrypt=True)
        with self.assertRaises(di.InstallerError):
            di.validate_confirmations(plan, confirm_serial="WRONG", ack_erase="ERASE WHOLE DISK SN-SPARE-001", confirm_encrypt="ENCRYPT /dev/sdb", passphrase="long-secret-pass")
        with self.assertRaises(di.InstallerError):
            di.validate_confirmations(plan, confirm_serial="SN-SPARE-001", ack_erase="YES", confirm_encrypt="ENCRYPT /dev/sdb", passphrase="long-secret-pass")
        with self.assertRaises(di.InstallerError):
            di.validate_confirmations(plan, confirm_serial="SN-SPARE-001", ack_erase="ERASE WHOLE DISK SN-SPARE-001", confirm_encrypt="ENCRYPT /dev/sdc", passphrase="long-secret-pass")
        with self.assertRaises(di.InstallerError) as ctx:
            di.validate_confirmations(plan, confirm_serial="SN-SPARE-001", ack_erase="ERASE WHOLE DISK SN-SPARE-001", confirm_encrypt="ENCRYPT /dev/sdb", passphrase="short")
        self.assertNotIn("short", str(ctx.exception))

    def test_toctou_identity_change_aborts_before_any_command(self):
        disk = make_spare_disk()
        plan = di.build_plan("/dev/sdb", [disk], encrypt=False)
        calls = []
        def fake_runner(cmd, **kw):
            calls.append(cmd)
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        swapped = make_spare_disk(serial="SN-DIFFERENT-999")
        with self.assertRaises(di.InstallerError) as ctx:
            di.execute_install(
                plan,
                confirm_serial="SN-SPARE-001",
                ack_erase="ERASE WHOLE DISK SN-SPARE-001",
                runner=fake_runner,
                lsblk_fn=lambda: [swapped],
            )
        self.assertIn("identity changed", str(ctx.exception))
        self.assertEqual(calls, [])

    def test_mocked_encrypted_execution_pipes_passphrase_and_cleans_up(self):
        disk = make_spare_disk()
        plan = di.build_plan("/dev/sdb", [disk, make_victordata_disk()], encrypt=True)
        secret = "super-secret-luks2-pass"
        calls = []
        def fake_runner(cmd, *, stdin_bytes=None, check=True):
            calls.append((cmd, stdin_bytes))
            if cmd[:3] == ["blkid", "-s", "UUID"]:
                dev = cmd[-1]
                if dev.endswith("2"):
                    return subprocess.CompletedProcess(cmd, 0, b"EFI-UUID-1234\n", b"")
                if dev.endswith("3"):
                    return subprocess.CompletedProcess(cmd, 0, b"BOOT-UUID-4321\n", b"")
                if dev.endswith("4"):
                    return subprocess.CompletedProcess(cmd, 0, b"LUKS-UUID-5678\n", b"")
                return subprocess.CompletedProcess(cmd, 0, b"ROOT-UUID-9999\n", b"")
            return subprocess.CompletedProcess(cmd, 0, b"", b"")

        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            mnt = os.path.join(tmp, "mnt")
            os.makedirs(mnt)
            audit = os.path.join(tmp, "audit.json")
            res = di.execute_install(
                plan,
                confirm_serial="SN-SPARE-001",
                ack_erase="ERASE WHOLE DISK SN-SPARE-001",
                confirm_encrypt="ENCRYPT /dev/sdb",
                passphrase=secret,
                source_rootfs=None,
                install_grub=True,
                audit_log_path=audit,
                runner=fake_runner,
                lsblk_fn=lambda: [disk, make_victordata_disk()],
                mount_root_dir=mnt,
            )
            # Passphrase must NEVER appear in any command argv
            for cmd, _ in calls:
                self.assertNotIn(secret, " ".join(cmd))
            # Passphrase must be piped to cryptsetup luksFormat and open
            luks_cmds = [(c, s) for c, s in calls if c[0] == "cryptsetup" and c[1] in ("luksFormat", "open")]
            self.assertEqual(len(luks_cmds), 2)
            for c, s in luks_cmds:
                self.assertIn("/dev/sdb4", c)
                self.assertIn("--key-file", c)
                self.assertEqual(s, secret.encode("utf-8"))
            # Both UEFI and BIOS grub-install must run
            grub_targets = [c[1] for c, _ in calls if c[0] == "grub-install"]
            self.assertIn("--target=x86_64-efi", grub_targets)
            self.assertIn("--target=i386-pc", grub_targets)
            # Cleanup must close LUKS mapper and unmount
            self.assertTrue(any(c == ["cryptsetup", "close", "victor_root"] for c, _ in calls))
            # Generated fstab and crypttab use UUIDs
            fstab = open(os.path.join(mnt, "etc", "fstab"), encoding="utf-8").read()
            crypttab = open(os.path.join(mnt, "etc", "crypttab"), encoding="utf-8").read()
            self.assertIn("/dev/mapper/victor_root", fstab)
            self.assertIn("UUID=EFI-UUID-1234", fstab)
            self.assertIn("UUID=BOOT-UUID-4321  /boot ", fstab)
            # /boot is mounted before /boot/efi and released after it
            mounts = [c for c, _ in calls if c[0] in ("mount", "umount") and "--bind" not in c]
            paths = [(c[0], os.path.relpath(c[-1], mnt)) for c in mounts]
            self.assertEqual([p for p in paths if p[1] in (".", "boot", "boot/efi")], [
                ("mount", "."), ("mount", "boot"), ("mount", "boot/efi"),
                ("umount", "boot/efi"), ("umount", "boot"), ("umount", "."),
            ])
            self.assertIn("victor_root UUID=LUKS-UUID-5678 none luks,discard", crypttab)
            # Audit log never contains secret
            audit_text = open(audit, encoding="utf-8").read()
            self.assertNotIn(secret, audit_text)
            self.assertEqual(res["status"], "installed")

    def test_victor_ctl_as_root_copies_the_running_system(self):
        from victorlib.ctl_ext import install as ctl_install

        args = argparse.Namespace(
            cmd="execute", device="/dev/sdb", encrypt=False, confirm_serial="SN-SPARE-001",
            ack_erase="ERASE WHOLE DISK SN-SPARE-001", confirm_encrypt=None,
            passphrase_stdin=False, passphrase_fd=None,
        )
        with mock.patch.object(ctl_install.os, "geteuid", return_value=0), \
             mock.patch.object(di, "probe_disks", return_value=[make_spare_disk()]), \
             mock.patch.object(di, "current_root_majmin", return_value=None), \
             mock.patch.object(di, "execute_install", return_value={"status": "installed"}) as run:
            ctl_install.handle(args)
        self.assertEqual(run.call_args.kwargs["source_rootfs"], "/")

    def test_cli_rejects_passphrase_on_argv(self):
        parser = di.build_arg_parser()
        with self.assertRaises(SystemExit):
            parser.parse_args(["execute", "--device", "/dev/sdb", "--confirm-serial", "S", "--ack-erase", "A", "--passphrase", "leak"])

    def test_tk_tab_dark_neon_and_english_only(self):
        tk_path = os.path.join(LIB, "victorlib", "tk_ext", "install.py")
        src = open(tk_path, encoding="utf-8").read()
        self.assertIn("#0B0F1A", src)
        self.assertIn("#00E5FF", src)
        self.assertIn("#FF2BD6", src)
        self.assertNotIn("#ffffff", src.lower())
        self.assertNotIn("bg=\"white\"", src.lower())
        self.assertIn("Install to disk", src)


if __name__ == "__main__":
    unittest.main()
