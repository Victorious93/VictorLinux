"""Transport gating for external drives in scripts/make-usb.sh, on file-backed loop devices only (never a real disk).

Loop devices report no transport. In loop test mode (VICTOR_USB_TEST_LOOP=1) a test can name one with
VICTOR_USB_TEST_TRAN, which turns the real transport gate on for that loop device.
"""
import hashlib
import os
import shutil
import subprocess

import pytest

import test_layout_planner as tlp

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
SCRIPT = os.path.join(REPO, "scripts", "make-usb.sh")
need = ["losetup", "sgdisk", "mkfs.ext4", "blockdev", "lsblk", "wipefs", "partprobe", "findmnt"]
pytestmark = pytest.mark.skipif(os.geteuid() != 0 or any(shutil.which(t) is None for t in need), reason="needs root and " + ", ".join(need))


def sh(*a, check=True):
    return subprocess.run(list(a), capture_output=True, text=True, check=check)


def usb(*a, tran=None, loop=True):
    env = dict(os.environ)
    env.pop("VICTOR_USB_TEST_LOOP", None)
    env.pop("VICTOR_USB_TEST_TRAN", None)
    if loop:
        env["VICTOR_USB_TEST_LOOP"] = "1"
    if tran is not None:
        env["VICTOR_USB_TEST_TRAN"] = tran
    return subprocess.run(["bash", SCRIPT, *a], capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL)


@pytest.fixture
def loopdisk(tmp_path):
    made = []

    def make(size=6 << 30):
        p = tmp_path / f"disk{len(made)}.img"
        with open(p, "wb") as f:
            f.truncate(size)
            f.write(b"OWNER-DATA" * 1000)
        r = sh("losetup", "-f", "--show", "-P", str(p), check=False)
        if r.returncode != 0:
            pytest.skip("cannot create loop device: " + r.stderr.strip())
        made.append(r.stdout.strip())
        return str(p), r.stdout.strip()
    yield make
    for d in made:
        sh("losetup", "-d", d, check=False)


def image_with_sha(tmp_path, size=100 << 20, name="x.iso"):
    iso = tmp_path / name
    tlp.make_iso(str(iso), size=size, kind="mbr")
    with open(iso, "r+b") as f:
        f.seek(1 << 20); f.write(hashlib.sha256(name.encode()).digest() * 4096)
    (tmp_path / (name + ".sha256")).write_text(hashlib.sha256(iso.read_bytes()).hexdigest() + "  " + name + "\n")
    return str(iso)


def digest(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@pytest.mark.parametrize("tran", ["sata", "nvme", "ata", ""])
def test_non_usb_transport_is_refused_without_the_opt_in(tmp_path, loopdisk, tran):
    iso = image_with_sha(tmp_path)
    img, dev = loopdisk()
    before = digest(img)
    for args in (("plan",), ("write", "--confirm-serial", "LOOPTEST"), ("update", "--confirm-serial", "LOOPTEST")):
        r = usb(args[0], "--iso", iso, "--device", dev, *args[1:], tran=tran)
        assert r.returncode != 0 and "not usb" in r.stderr and "--allow-non-usb-external" in r.stderr, r.stderr
    # the second confirmation alone does not open the gate
    r = usb("write", "--iso", iso, "--device", dev, "--confirm-serial", "LOOPTEST", "--confirm-external", "EXTERNAL LOOPTEST", tran=tran)
    assert r.returncode != 0 and "not usb" in r.stderr
    assert digest(img) == before


def test_opt_in_previews_but_write_needs_the_second_confirmation(tmp_path, loopdisk):
    iso = image_with_sha(tmp_path)
    img, dev = loopdisk()
    before = digest(img)
    r = usb("plan", "--iso", iso, "--device", dev, "--allow-non-usb-external", tran="sata")
    assert r.returncode == 0 and "WARNING" in r.stdout and "transport 'sata'" in r.stdout, r.stdout + r.stderr
    assert digest(img) == before                                   # preview writes nothing
    for extra in ([], ["--confirm-external", "EXTERNAL WRONG"], ["--confirm-external", "LOOPTEST"], ["--confirm-external", "EXTERNAL"]):
        r = usb("write", "--iso", iso, "--device", dev, "--confirm-serial", "LOOPTEST", "--allow-non-usb-external", *extra, tran="sata")
        assert r.returncode != 0 and "--confirm-external 'EXTERNAL LOOPTEST'" in r.stderr, (extra, r.stderr)
        assert digest(img) == before
    # the typed serial is still required as well
    r = usb("write", "--iso", iso, "--device", dev, "--confirm-serial", "NOPE", "--allow-non-usb-external",
            "--confirm-external", "EXTERNAL LOOPTEST", tran="sata")
    assert r.returncode != 0 and "serial mismatch" in r.stderr
    assert digest(img) == before


def test_opt_in_with_both_confirmations_writes_and_verifies(tmp_path, loopdisk):
    iso = image_with_sha(tmp_path)
    img, dev = loopdisk()
    r = usb("write", "--iso", iso, "--device", dev, "--confirm-serial", "LOOPTEST", "--allow-non-usb-external",
            "--confirm-external", "EXTERNAL LOOPTEST", tran="sata")
    assert r.returncode == 0, r.stdout + r.stderr
    assert "WARNING" in r.stdout and "matches" in r.stdout
    assert sh("blkid", "-p", "-s", "LABEL", "-o", "value", dev + "p3").stdout.strip() == "VICTORDATA"
    assert usb("verify", "--iso", iso, "--device", dev).returncode == 0


def test_update_on_non_usb_drive_needs_both_confirmations(tmp_path, loopdisk):
    old = image_with_sha(tmp_path, name="old.iso")
    img, dev = loopdisk()
    assert usb("write", "--iso", old, "--device", dev, "--confirm-serial", "LOOPTEST").returncode == 0
    new = image_with_sha(tmp_path, size=150 << 20, name="new.iso")
    before = digest(img)
    r = usb("update", "--iso", new, "--device", dev, "--confirm-serial", "LOOPTEST", tran="sata")
    assert r.returncode != 0 and "not usb" in r.stderr
    r = usb("update", "--iso", new, "--device", dev, "--confirm-serial", "LOOPTEST", "--allow-non-usb-external", tran="sata")
    assert r.returncode != 0 and "--confirm-external" in r.stderr
    assert digest(img) == before
    r = usb("update", "--iso", new, "--device", dev, "--confirm-serial", "LOOPTEST", "--allow-non-usb-external",
            "--confirm-external", "EXTERNAL LOOPTEST", tran="sata")
    assert r.returncode == 0, r.stdout + r.stderr


def test_usb_transport_behaves_as_before(tmp_path, loopdisk):
    iso = image_with_sha(tmp_path)
    img, dev = loopdisk()
    r = usb("plan", "--iso", iso, "--device", dev, tran="usb")
    assert r.returncode == 0 and "WARNING" not in r.stdout
    r = usb("write", "--iso", iso, "--device", dev, "--confirm-serial", "LOOPTEST", tran="usb")
    assert r.returncode == 0 and "WARNING" not in r.stdout, r.stdout + r.stderr


def test_mounted_drive_is_refused_even_with_the_opt_in(tmp_path, loopdisk):
    iso = image_with_sha(tmp_path)
    img, dev = loopdisk()
    sh("mkfs.ext4", "-q", "-F", img)
    sh("losetup", "-d", dev)
    r = sh("losetup", "-f", "--show", "-P", img)
    dev2 = r.stdout.strip()
    loopdisk_list_fix = dev2
    mnt = tmp_path / "mnt"; mnt.mkdir()
    sh("mount", dev2, str(mnt))
    try:
        before = digest(img)
        r = usb("write", "--iso", iso, "--device", dev2, "--confirm-serial", "LOOPTEST", "--allow-non-usb-external",
                "--confirm-external", "EXTERNAL LOOPTEST", tran="sata")
        assert r.returncode != 0 and "mounted" in r.stderr, r.stderr
        assert digest(img) == before
    finally:
        sh("umount", str(mnt), check=False)
        sh("losetup", "-d", loopdisk_list_fix, check=False)


def test_system_disk_is_refused_even_with_the_opt_in(tmp_path):
    """Read-only check against the disk that backs / (plan never writes)."""
    iso = image_with_sha(tmp_path)
    src = sh("findmnt", "-n", "-o", "SOURCE", "--target", "/").stdout.strip()
    if not src.startswith("/dev/"):
        pytest.skip("root is not on a block device")
    names = sh("lsblk", "-nsro", "NAME,TYPE", src).stdout.splitlines()
    disks = ["/dev/" + l.split()[0] for l in names if len(l.split()) == 2 and l.split()[1] in ("disk", "loop")]
    if not disks:
        pytest.skip("cannot find the disk behind /")
    for d in disks:
        r = usb("plan", "--iso", iso, "--device", d, "--allow-non-usb-external", loop=False)
        assert r.returncode != 0, r.stdout + r.stderr
        assert "refusing" in r.stderr or "not a whole disk" in r.stderr, r.stderr


def test_loop_device_outside_test_mode_is_not_a_whole_disk(tmp_path, loopdisk):
    iso = image_with_sha(tmp_path)
    img, dev = loopdisk()
    r = usb("plan", "--iso", iso, "--device", dev, "--allow-non-usb-external", loop=False)
    assert r.returncode != 0 and "not a whole disk" in r.stderr


def test_virtual_disks_are_never_external_candidates():
    src = open(SCRIPT).read()
    body = src[src.index("external_refusal_reason()"):src.index("external_candidate()")]
    for pat in ("vd*", "xvd*", "dm-*", "md*", "internal eMMC"):
        assert pat in body
    for p in ("/run/archiso/bootmnt", "/run/live/medium", "/run/initramfs/live"):
        assert p in src
