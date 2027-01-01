"""Real loop-device execution tests for Debian install-to-disk v1.

Runs ONLY against disposable sparse loop files created under /tmp.
Skipped automatically when not running as root or when required block tools are absent.
"""
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.abspath(os.path.join(HERE, "..", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux"))
if LIB not in sys.path:
    sys.path.insert(0, LIB)

from victorlib import disk_installer as di

REQUIRED_TOOLS = ("losetup", "lsblk", "blkid", "wipefs", "sgdisk", "mkfs.vfat", "mkfs.ext4", "cryptsetup")
MISSING_TOOLS = [t for t in REQUIRED_TOOLS if not shutil.which(t)]


@unittest.skipUnless(os.geteuid() == 0, "loop-device execution test requires root")
@unittest.skipIf(MISSING_TOOLS, f"missing tools: {MISSING_TOOLS}")
class TestLoopDeviceInstall(unittest.TestCase):
    def _run_loop_case(self, *, encrypt: bool):
        with tempfile.TemporaryDirectory(prefix="vl-loop-test-", dir="/tmp") as tmp:
            img = os.path.join(tmp, "spare.img")
            with open(img, "wb") as f:
                f.truncate(160 * di.MiB)
            loop_dev = subprocess.check_output(["losetup", "--find", "--show", "-P", img], text=True).strip()
            try:
                disks = di.probe_disks(allow_loop=True)
                plan = di.build_plan(loop_dev, disks, encrypt=encrypt, allow_loop=True)
                self.assertTrue(plan["eligible"], plan.get("refusal_reasons"))
                req = plan["required_confirmations"]
                audit_path = os.path.join(tmp, "audit.json")
                mapper = f"vl_test_{os.getpid()}_{int(encrypt)}"
                res = di.execute_install(
                    plan,
                    confirm_serial=req["confirm_serial"],
                    ack_erase=req["ack_erase"],
                    confirm_encrypt=req["confirm_encrypt"],
                    passphrase="loop-test-passphrase-123" if encrypt else None,
                    allow_loop=True,
                    source_rootfs=None,
                    install_grub=False,
                    audit_log_path=audit_path,
                    mapper_name=mapper,
                )
                self.assertEqual(res["status"], "installed")
                self.assertTrue(res["root_uuid"])
                self.assertTrue(res["efi_uuid"])
                if encrypt:
                    self.assertTrue(res["luks_uuid"])
                    self.assertFalse(os.path.exists(f"/dev/mapper/{mapper}"))
                # Verify real GPT partitions exist on the loop device
                sg = subprocess.check_output(["sgdisk", "-p", loop_dev], text=True)
                self.assertIn("EF02", sg)
                self.assertIn("EF00", sg)
                self.assertIn("8300", sg)
                self.assertEqual("VICTORBOOT" in sg, encrypt)
                # Audit log must never contain the passphrase
                self.assertNotIn("loop-test-passphrase-123", open(audit_path, encoding="utf-8").read())
            finally:
                subprocess.run(["losetup", "-d", loop_dev], check=False)

    def test_plain_gpt_install_on_tmp_loop_device(self):
        self._run_loop_case(encrypt=False)

    def test_luks2_encrypted_gpt_install_on_tmp_loop_device(self):
        self._run_loop_case(encrypt=True)


if __name__ == "__main__":
    unittest.main()
