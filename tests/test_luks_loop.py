"""Real LUKS1 and LUKS2 unlock / mount / lock against loop devices, through the real victor-priv helper and the real victorcommon API.

Needs root, losetup, cryptsetup, mkfs.ext4 and a kernel with dm-crypt; otherwise skipped (CI sets VICTOR_REQUIRE_LUKS_LOOP=1 so a
skip there is a failure). It only touches loop devices and device-mapper names that this test creates itself.
The test images are formatted by the TEST FIXTURE to have something to unlock; the product code under test never formats anything.
"""
import hashlib
import json
import os
import pwd
import shutil
import subprocess
import sys

import pytest

import luksunlock as lk
import victorcommon as tc
import victorstorage as vs

LIB = os.path.join(os.path.dirname(__file__), "..", "airootfs", "usr", "local", "lib", "victorlinux")
PRIV = os.path.realpath(os.path.join(LIB, "victor-priv"))
REQUIRED = "1" in (os.environ.get("VICTOR_REQUIRE_LUKS_LOOP"), os.environ.get("VICTOR_LUKS_LOOP_REQUIRED"))
PW = "correct horse battery staple Ünï"


def sh(*a, input=None, check=True):
    return subprocess.run(list(a), input=input, capture_output=True, check=check)


def priv(*a, text=None):
    return subprocess.run([sys.executable, PRIV, *a], input=text, capture_output=True, text=True)


def unavailable(why):
    if REQUIRED:
        pytest.fail("LUKS loop tests are required here but cannot run: " + why)
    pytest.skip(why)


class Img:
    def __init__(self, path, ver, uuid, loop, secret):
        self.path, self.ver, self.uuid, self.loop, self.secret = path, ver, uuid, loop, secret
        self.header_len = (2 if ver == "luks1" else 16) << 20
        self.header_hash = self.hash()

    def hash(self):
        with open(self.path, "rb") as f:
            return hashlib.sha256(f.read(self.header_len)).hexdigest()


@pytest.fixture
def lab(tmp_path, monkeypatch):
    if os.geteuid() != 0:
        unavailable("needs root")
    for t in ("losetup", "cryptsetup", "mkfs.ext4", "mount", "blkid", "lsblk"):
        if not shutil.which(t):
            unavailable(f"{t} is not installed")
    subprocess.run(["modprobe", "dm_crypt"], capture_output=True)
    try:
        pwd.getpwnam("victor")
    except KeyError:
        if subprocess.run(["useradd", "-m", "-s", "/usr/sbin/nologin", "victor"], capture_output=True).returncode != 0:
            unavailable("cannot create the 'victor' account the helper needs")
    made, mapped = [], []

    def make(name, ver="luks2", secret=PW.encode(), fs=True, size="80M"):
        path = str(tmp_path / f"{name}.img")
        sh("truncate", "-s", size, path)
        if fs == "plain":
            sh("mkfs.ext4", "-q", "-F", path)
            loop = sh("losetup", "-f", "--show", path).stdout.decode().strip()
            made.append(loop)
            return Img(path, "luks1", sh("blkid", "-p", "-s", "UUID", "-o", "value", loop).stdout.decode().strip(), loop, b"")
        f = subprocess.run(["cryptsetup", "luksFormat", "--type", ver, "--batch-mode", "--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000",
                            "--key-file=-", path], input=secret, capture_output=True)
        if f.returncode != 0:
            unavailable("cannot create a test LUKS image: " + f.stderr.decode()[-200:])
        loop = sh("losetup", "-f", "--show", path).stdout.decode().strip()
        made.append(loop)
        tmp_name = f"vltest-fmt-{name}"
        o = subprocess.run(["cryptsetup", "open", "--type", "luks", "--key-file=-", loop, tmp_name], input=secret, capture_output=True)
        if o.returncode != 0:
            unavailable("dm-crypt is not usable here: " + o.stderr.decode()[-200:])
        mapped.append(tmp_name)
        sh("mkfs.ext4", "-q", "-F", "-L", "LUKSDATA", "/dev/mapper/" + tmp_name)
        mnt = str(tmp_path / f"{name}.mnt"); os.makedirs(mnt)
        sh("mount", "/dev/mapper/" + tmp_name, mnt)
        os.makedirs(mnt + "/models"); open(mnt + "/models/tiny.gguf", "wb").write(b"GGUF" + b"\0" * 4096)
        open(mnt + "/readme.txt", "w").write("already here\n")
        sh("sync"); sh("umount", mnt); sh("cryptsetup", "close", tmp_name); mapped.remove(tmp_name)
        uuid = sh("blkid", "-p", "-s", "UUID", "-o", "value", loop).stdout.decode().strip()
        return Img(path, ver, uuid, loop, secret)

    monkeypatch.setattr(tc, "PRIV", PRIV)
    monkeypatch.setattr(tc, "link_destinations", lambda home=None: None)
    yield make
    base = vs.VOL_BASE
    for d in (os.listdir(base) if os.path.isdir(base) else []):
        subprocess.run(["umount", "-l", os.path.join(base, d)], capture_output=True)
    for _u, n in lk.our_mappings():
        subprocess.run(["cryptsetup", "close", "--deferred", n], capture_output=True)
    for n in mapped:
        subprocess.run(["cryptsetup", "close", n], capture_output=True)
    for loop in made:
        subprocess.run(["losetup", "-d", loop], capture_output=True)
    shutil.rmtree("/run/victor", ignore_errors=True)


def world():
    return vs.volumes_from_tree(vs.lsblk_tree(), vs.mount_table(), frozenset())


def unlock(img, mode="rw", text=None):
    return priv("luks-unlock", img.uuid, mode, text=text if text is not None else lk.encode_secret(passphrase=PW))


def mapper(img):
    return "/dev/mapper/" + lk.mapper_name(img.uuid)


@pytest.mark.parametrize("ver", ["luks1", "luks2"])
def test_unlock_use_like_any_drive_and_lock_again(lab, ver):
    img = lab("d", ver)
    r = unlock(img)
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    mp = out["mountpoint"]
    assert out["version"] == int(ver[-1]) and out["rw"] and os.path.ismount(mp) and os.path.exists(mapper(img))
    assert open(mp + "/models/tiny.gguf", "rb").read(4) == b"GGUF" and open(mp + "/readme.txt").read() == "already here\n"      # existing data untouched
    open(mp + "/models/new.bin", "w").write("written through the unlocked drive")
    opts = [m["options"] for ms in vs.mount_table().values() for m in ms if m["mountpoint"] == mp][0].split(",")
    assert {"nosuid", "nodev", "noexec", "rw"} <= set(opts)
    # it is a normal volume now, usable for models in place, and the container reports unlocked
    vols = world()
    box = next(v for v in vols if v["uuid"] == img.uuid)
    inner = next(v for v in vols if v.get("via_luks") == img.uuid)
    assert box["luks"]["unlocked"] and box["luks"]["ours"] and not box["locked"]
    assert inner["fstype"] == "ext4" and inner["mounted"] and inner["mountpoint"] == mp and not inner["state_ok"]
    cfg = vs.empty_config(); vs.set_destination(cfg, "models", inner, "models")
    row = vs.destination_status(cfg, vols)["models"][0]
    assert row["status"] == "active" and row["path"] == mp + "/models"
    assert priv("persist-mount", inner["uuid"]).returncode != 0                      # application state never goes on a drive that cannot unlock itself
    assert unlock(img).returncode != 0                                              # not twice
    # lock: unmounted, mapping closed, the saved destination now says "locked" instead of "missing"
    r = priv("luks-lock", img.uuid)
    assert r.returncode == 0, r.stderr
    assert not os.path.exists(mapper(img)) and not os.path.ismount(mp) and not os.path.exists(mp)
    vols = world()
    assert next(v for v in vols if v["uuid"] == img.uuid)["locked"]
    assert vs.destination_status(cfg, vols)["models"][0]["status"] == "locked"
    assert priv("luks-lock", img.uuid).returncode != 0
    assert img.hash() == img.header_hash, "the LUKS header was modified"


@pytest.mark.parametrize("ver", ["luks1", "luks2"])
def test_read_only_unlock_cannot_be_written(lab, ver):
    img = lab("ro", ver)
    r = unlock(img, "ro")
    assert r.returncode == 0, r.stderr
    out = json.loads(r.stdout)
    assert out["readonly"] and not out["rw"]
    with pytest.raises(OSError):
        open(out["mountpoint"] + "/x", "w")
    assert open(out["mountpoint"] + "/models/tiny.gguf", "rb").read(4) == b"GGUF"
    assert priv("luks-lock", img.uuid).returncode == 0
    assert img.hash() == img.header_hash


def test_wrong_passphrase_changes_nothing_and_says_nothing_secret(lab):
    img = lab("bad")
    r = unlock(img, text=lk.encode_secret(passphrase="not the passphrase at all"))
    assert r.returncode != 0 and "Wrong passphrase" in r.stderr
    assert "not the passphrase" not in r.stdout + r.stderr
    assert not os.path.exists(mapper(img)) and not os.path.isdir(vs.VOL_BASE + "/x") and img.hash() == img.header_hash
    assert not any(v.get("via_luks") for v in world())


def test_key_file_unlock(lab, tmp_path):
    key = os.urandom(300)
    img = lab("kf", "luks2", secret=key)
    kf = tmp_path / "k.bin"; kf.write_bytes(key)
    assert unlock(img, text=lk.encode_secret(keyfile_bytes=b"x" * 300)).returncode != 0
    r = unlock(img, text=lk.encode_secret(keyfile_bytes=lk.read_keyfile(str(kf))))
    assert r.returncode == 0, r.stderr
    assert priv("luks-lock", img.uuid).returncode == 0 and img.hash() == img.header_hash


def test_close_all_at_shutdown_unmounts_and_closes_everything_we_opened(lab):
    a, b = lab("a", "luks1"), lab("b", "luks2")
    mps = []
    for img in (a, b):
        r = unlock(img)
        assert r.returncode == 0, r.stderr
        mps.append(json.loads(r.stdout)["mountpoint"])
    r = priv("luks-close-all")
    assert r.returncode == 0, r.stderr
    assert all(not os.path.exists(mapper(i)) for i in (a, b)) and all(not os.path.ismount(m) for m in mps)
    assert lk.our_mappings() == [] and a.hash() == a.header_hash and b.hash() == b.header_hash
    assert priv("luks-close-all").returncode == 0                                    # nothing left to do is not an error


def test_a_plain_filesystem_is_not_unlocked_or_touched(lab):
    img = lab("plain", fs="plain")
    r = unlock(img)
    assert r.returncode != 0 and not os.path.exists(mapper(img))


def test_shared_api_unlock_and_lock(lab, tmp_path, monkeypatch):
    img = lab("api")
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: world())
    out = tc.luks_unlock(img.uuid, passphrase=PW, readonly=False)
    assert out["rw"] and os.path.ismount(out["mountpoint"])
    assert tc.luks_lock(out["inner"]["uuid"])["locked"]                              # lock by the volume inside, not only by the container
    assert not os.path.exists(mapper(img))
    with pytest.raises(vs.StorageError, match="Wrong passphrase"):
        tc.luks_unlock(img.uuid, passphrase="nope nope nope")
