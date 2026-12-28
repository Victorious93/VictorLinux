"""victor-boot-source: read-only classification of the live boot medium (no devices touched)."""
import importlib.machinery
import importlib.util
import os

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
PATH = os.path.join(REPO, "airootfs", "usr", "local", "bin", "victor-boot-source")
loader = importlib.machinery.SourceFileLoader("victor_boot_source", PATH)
spec = importlib.util.spec_from_loader("victor_boot_source", loader)
vbs = importlib.util.module_from_spec(spec)
loader.exec_module(vbs)


def test_usb_stick_and_phone_gadget_hint():
    assert vbs.classify("/dev/sdb", "usb", "disk", "SanDisk", "Ultra", "1")[0] == "usb"
    assert vbs.classify("/dev/sdb", "usb", "disk", "Linux", "File-Stor Gadget", "1")[0] == "usb-phone-gadget?"
    assert vbs.classify("/dev/sdb", "usb", "disk", "", "Mass Storage Gadget", "1")[0] == "usb-phone-gadget?"


def test_other_kinds():
    assert vbs.classify("/dev/sr0", "sata", "rom", "", "", "0")[0] == "optical"
    assert vbs.classify("/dev/loop0", "", "loop", "", "", "0")[0] == "loop"
    assert vbs.classify("/dev/nvme0n1", "nvme", "disk", "", "", "0")[0] == "internal?"
    assert vbs.classify("/dev/sda", "", "disk", "", "", "0")[0] == "unknown"


def test_usb_strings_walk_up_sysfs(tmp_path):
    usb = tmp_path / "devices" / "pci" / "usb1" / "1-2"
    iface = usb / "1-2:1.0" / "host0"
    iface.mkdir(parents=True)
    (usb / "idVendor").write_text("1d6b\n")
    (usb / "manufacturer").write_text("Linux\n")
    (usb / "product").write_text("File-Stor Gadget\n")
    cls = tmp_path / "class" / "block"
    cls.mkdir(parents=True)
    os.symlink(iface, cls / "sdb")
    assert vbs.usb_strings("/dev/sdb", str(tmp_path)) == ("Linux", "File-Stor Gadget")


def test_installed_system_when_no_live_medium(monkeypatch):
    monkeypatch.setattr(vbs, "live_medium", lambda root="/": (None, None))
    r = vbs.report(cmdline_path="/proc/cmdline")
    assert r["boot_kind"] == "installed-or-unknown"


def test_report_is_read_only_source():
    src = open(PATH).read()
    for bad in ('umount', 'mkfs', 'wipefs', 'os.system', '"w"', '"r+"'):
        assert bad not in src
    assert os.access(PATH, os.X_OK)
