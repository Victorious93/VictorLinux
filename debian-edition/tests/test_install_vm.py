"""Host harness safety contract; never launch QEMU or modify a block device."""
import hashlib
import importlib.util
from pathlib import Path
import tempfile
import unittest
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location("install_vm", Path(__file__).with_name("install_vm.py"))
vm = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vm)

class InstallVMTests(unittest.TestCase):
    def test_checksum_and_preview_label(self):
        with tempfile.TemporaryDirectory() as d:
            iso = Path(d) / "VictorLinux-installer-preview-test.iso"
            iso.write_bytes(b"test iso")
            checksum = Path(str(iso) + ".sha256")
            checksum.write_text(hashlib.sha256(b"test iso").hexdigest() + "  " + iso.name + "\n")
            self.assertEqual(vm.checked_iso(iso), iso)
            iso.write_bytes(b"modified")
            with self.assertRaises(vm.VMError):
                vm.checked_iso(iso)
            with self.assertRaises(vm.VMError):
                vm.checked_iso("/dev/null")

    def test_install_and_reboot_have_only_disposable_disk(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            disk = p / "target.qcow2"
            iso = p / "preview.iso"
            disk.touch()
            iso.touch()
            args = vm.qemu_args(p, {"firmware": "bios"}, disk, iso)
            self.assertIn("-nic", args)
            self.assertEqual(args[args.index("-nic") + 1], "none")
            self.assertEqual(args.count("-drive"), 2)
            self.assertIn("readonly=on", args[args.index("-boot") - 1])
            self.assertIn("order=d", args)
            reboot = vm.qemu_args(p, {"firmware": "bios"}, disk)
            self.assertEqual(reboot.count("-drive"), 1)
            self.assertIn("order=c", reboot)
            self.assertNotIn(str(iso), " ".join(reboot))

    def test_reject_existing_directory_and_disk_backing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            with self.assertRaises(FileExistsError):
                vm.private_dir(p, create=True)
            disk = p / "target.qcow2"
            disk.touch()
            def fake(*a, **kw):
                return SimpleNamespace(stdout='{"format":"qcow2","virtual-size":34359738368,"backing-filename":"/dev/sda"}')
            with self.assertRaises(vm.VMError):
                vm.check_disk(p, fake)

    def test_reject_symlinks(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "real").touch()
            (p / "alias").symlink_to(p / "real")
            with self.assertRaises(vm.VMError):
                vm.regular(p / "alias")

if __name__ == "__main__":
    unittest.main()
