"""Open and close real LUKS1 and LUKS2 images on loop devices.

The fixture below is the only place a LUKS header is written, and it writes that header only to a
temporary file this test created. Product code is limited to cryptsetup isLuks/luksDump/open/close.

Skipped unless running as root with cryptsetup. CI sets VICTOR_LUKS_LOOP_REQUIRED=1 so a skip there fails.
"""
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile

import pytest

import luksunlock

ROOT = os.path.join(os.path.dirname(__file__), "..")
PRIV = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux", "victor-priv")
PHRASE = "test-passphrase-ok"


def _need(name):
    if shutil.which(name):
        return
    if os.environ.get("VICTOR_LUKS_LOOP_REQUIRED") == "1":
        pytest.fail(f"{name} is required for the loopback LUKS test")
    pytest.skip(f"{name} is not installed")


def _require_root():
    if os.geteuid() == 0:
        return
    if os.environ.get("VICTOR_LUKS_LOOP_REQUIRED") == "1":
        pytest.fail("loopback LUKS tests must run as root")
    pytest.skip("root required")


def _require_device_mapper():
    """cryptsetup open needs the dm_mod kernel module. A missing module is a host limit, not a product bug."""
    try:
        with open("/proc/devices", encoding="utf-8") as fh:
            present = "device-mapper" in fh.read()
    except OSError:
        present = False
    if present:
        return
    msg = "device-mapper is not available in this kernel, so a loop image cannot be opened"
    if os.environ.get("VICTOR_LUKS_LOOP_REQUIRED") == "1":
        pytest.fail(msg)
    pytest.skip(msg)


class Image:
    """A throwaway file this test formats. Not a drive the owner plugged in."""

    def __init__(self):
        fd, self.path = tempfile.mkstemp(prefix="victor-luks-")
        os.ftruncate(fd, 64 * 1024 * 1024)
        os.close(fd)
        self.loop = None
        self.uuid = None
        self._user_created = False

    def attach(self):
        r = subprocess.run(["losetup", "--find", "--show", self.path], capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr)
        self.loop = r.stdout.strip()
        return self.loop

    def format(self, version, secret):
        """Test fixture only. Product code has no format verb."""
        cmd = ["cryptsetup", "luksFormat", "--batch-mode", "--type", f"luks{version}", "--key-file=-"]
        if version == 2:
            cmd += ["--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000"]
        cmd.append(self.loop)
        r = subprocess.run(cmd, input=secret, capture_output=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr.decode("utf-8", "replace") or "luksFormat failed")
        probe = subprocess.run(["blkid", "-p", "-o", "export", self.loop], capture_output=True, text=True)
        vals = dict(line.split("=", 1) for line in probe.stdout.splitlines() if "=" in line)
        if vals.get("TYPE") != "crypto_LUKS" or not vals.get("UUID"):
            raise RuntimeError("blkid did not see a LUKS header: " + probe.stdout + probe.stderr)
        self.uuid = vals["UUID"]
        if shutil.which("udevadm"):
            subprocess.run(["udevadm", "settle", "--timeout=10"], capture_output=True)
        return self.uuid

    def close_mapper(self):
        if not self.uuid:
            return
        dev = luksunlock.mapper_path(self.uuid)
        if os.path.exists(dev):
            for mp in luksunlock.mounts_of_device(dev):
                subprocess.run(["umount", "-l", mp], capture_output=True)
        subprocess.run(["cryptsetup", "close", luksunlock.mapper_name(self.uuid)], capture_output=True)

    def cleanup(self):
        self.close_mapper()
        if self.loop:
            subprocess.run(["losetup", "-d", self.loop], capture_output=True)
        try:
            os.unlink(self.path)
        except OSError:
            pass


def _ensure_victor():
    try:
        pwd.getpwnam("victor")
        return False
    except KeyError:
        r = subprocess.run(["useradd", "--system", "--no-create-home", "--shell", "/usr/sbin/nologin", "victor"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise RuntimeError(r.stderr)
        return True


def _drop_victor():
    subprocess.run(["userdel", "victor"], capture_output=True)


@pytest.fixture
def image():
    _require_root()
    _require_device_mapper()
    for tool in ("cryptsetup", "losetup", "blkid", "mkfs.ext4", "mount", "umount"):
        _need(tool)
    img = Image()
    created = False
    try:
        img.attach()
        created = _ensure_victor()
        yield img
    finally:
        img.cleanup()
        if created:
            _drop_victor()


def test_luks1_passphrase_and_luks2_keyfile_roundtrip(image):
    image.format(1, PHRASE.encode())
    info = luksunlock.open_volume(image.loop, image.uuid, PHRASE.encode())
    assert info["version"] == 1 and info["mapper"].startswith("victor-luks-")
    assert os.path.exists(info["path"])
    assert luksunlock.close_volume(image.uuid) is True
    assert not os.path.exists(info["path"])
    with pytest.raises(luksunlock.LuksError, match="Wrong passphrase"):
        luksunlock.open_volume(image.loop, image.uuid, b"not-the-passphrase")
    assert not os.path.exists(info["path"])

    key = os.urandom(32)
    image.format(2, key)
    info = luksunlock.open_volume(image.loop, image.uuid, key)
    assert info["version"] == 2
    subprocess.run(["mkfs.ext4", "-F", "-q", info["path"]], check=True)
    mnt = tempfile.mkdtemp(prefix="victor-luks-mnt-")
    try:
        opts = luksunlock.mount_options("ext4", False, 0, 0)
        subprocess.run(["mount", "-t", "ext4", "-o", opts, info["path"], mnt], check=True)
        open(os.path.join(mnt, "model.txt"), "w").write("weights")
        assert "nosuid" in opts and "noexec" in opts
        subprocess.run(["umount", mnt], check=True)
    finally:
        subprocess.run(["umount", mnt], capture_output=True)
        os.rmdir(mnt)
    result = luksunlock.lock_volume(image.uuid)
    assert result["closed"] is True
    with pytest.raises(luksunlock.LuksError, match="not unlocked"):
        luksunlock.lock_volume(image.uuid)


def test_victor_priv_unlocks_mounts_and_locks(image):
    image.format(2, PHRASE.encode())
    opened = luksunlock.open_volume(image.loop, image.uuid, PHRASE.encode())
    subprocess.run(["mkfs.ext4", "-F", "-q", opened["path"]], check=True)
    luksunlock.close_volume(image.uuid)
    if shutil.which("udevadm"):
        subprocess.run(["udevadm", "settle", "--timeout=10"], capture_output=True)
    proc = subprocess.run([sys.executable, PRIV, "luks-unlock", image.uuid, "rw"],
                          input=json.dumps({"passphrase": PHRASE}), text=True, capture_output=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert PHRASE not in proc.args
    info = json.loads(proc.stdout)
    assert info["version"] == 2 and info["rw"] is True
    assert os.path.isdir(info["mountpoint"])
    marker = os.path.join(info["mountpoint"], "keep.txt")
    open(marker, "w").write("data")
    assert open(marker).read() == "data"
    locked = subprocess.run([sys.executable, PRIV, "luks-lock", image.uuid], capture_output=True, text=True, timeout=60)
    assert locked.returncode == 0, locked.stderr
    assert json.loads(locked.stdout)["locked"] is True
    assert not os.path.exists(luksunlock.mapper_path(image.uuid))
    closed = subprocess.run([sys.executable, PRIV, "luks-close-all"], capture_output=True, text=True, timeout=60)
    assert closed.returncode == 0, closed.stderr
