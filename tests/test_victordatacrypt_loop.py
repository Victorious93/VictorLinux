"""Loopback LUKS2 tests for encrypted VICTORDATA. Never touches a real disk.

Needs root, losetup, cryptsetup and mkfs.ext4. A cheap argon2id cost is used only in this process.
"""
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

import pytest

import victordatacrypt as vdc

REPO = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
PRIV = os.path.join(REPO, "airootfs", "usr", "local", "lib", "victorlinux", "victor-priv")
CRYPT = os.path.join(REPO, "airootfs", "usr", "local", "lib", "victorlinux", "victordatacrypt.py")
PASS = "correct-horse"
OTHER = "battery-staple-ok"
ENV = dict(os.environ, VICTOR_DATACRYPT_TEST_KDF="1")
def mapper_ok():
    return subprocess.run(["dmsetup", "version"], capture_output=True).returncode == 0


pytestmark = pytest.mark.skipif(
    os.geteuid() != 0 or any(shutil.which(t) is None for t in ("losetup", "cryptsetup", "mkfs.ext4", "blkid", "dmsetup")) or not mapper_ok(),
    reason="needs root, losetup, cryptsetup, mkfs.ext4, blkid and a working device-mapper")


def sh(*a, check=True, input=None, env=None):
    return subprocess.run(list(a), capture_output=True, text=True, check=check, input=input, env=env)


def crypt(*args, passphrase=None, check=True):
    proc = subprocess.run([sys.executable, CRYPT, *args], input=passphrase, capture_output=True, env=ENV, check=False)
    if check and proc.returncode != 0:
        raise AssertionError(proc.stderr.decode(errors="replace")[-800:])
    return proc


class Loop:
    def __init__(self, path, size):
        self.path, self.dev = path, None
        with open(path, "wb") as fh:
            fh.truncate(size)

    def attach(self):
        self.dev = sh("losetup", "-f", "--show", self.path).stdout.strip()
        return self.dev

    def detach(self):
        if self.dev:
            for mp in ("/mnt/victor-crypt-test", "/mnt/victor-crypt-plain"):
                sh("umount", mp, check=False)
            sh("cryptsetup", "close", "victordata", check=False)
            sh("losetup", "-d", self.dev, check=False)
            self.dev = None


@pytest.fixture
def loops(tmp_path):
    made = []

    def make(size):
        loop = Loop(str(tmp_path / f"disk{len(made)}.img"), size)
        loop.attach()
        made.append(loop)
        return loop
    yield make
    for loop in made:
        loop.detach()


def ensure_victor():
    import pwd
    try:
        pwd.getpwnam("victor")
    except KeyError:
        made = subprocess.run(["useradd", "-m", "-s", "/usr/sbin/nologin", "victor"], capture_output=True)
        if made.returncode != 0:
            pytest.skip("cannot create the victor account")


def test_format_unlock_change_and_refuse_the_wrong_device(loops):
    disk = loops(64 * 1024 * 1024)
    other = loops(32 * 1024 * 1024)
    before = open(other.path, "rb").read()
    refused = crypt("format", "--device", other.dev, "--confirm", f"ENCRYPT {disk.dev}", "--passphrase-fd", "0",
                    passphrase=PASS.encode(), check=False)
    assert refused.returncode != 0
    assert open(other.path, "rb").read() == before
    assert PASS.encode() not in refused.stderr and PASS.encode() not in refused.stdout

    made = crypt("format", "--device", disk.dev, "--confirm", f"ENCRYPT {disk.dev}", "--tree", "arch", "--uid", "0",
                 "--passphrase-fd", "0", passphrase=PASS.encode())
    assert b"argon2id" in made.stdout
    assert PASS.encode() not in made.stdout and PASS.encode() not in made.stderr
    info = sh("blkid", "-p", "-o", "export", disk.dev).stdout
    assert "TYPE=crypto_LUKS" in info and "LABEL=VICTORDATA" in info
    dump = sh("cryptsetup", "luksDump", disk.dev).stdout
    assert re.search(r"^Version:\s+2\s*$", dump, re.M), dump[:200]
    assert "argon2id" in dump

    wrong = crypt("unlock", "--device", disk.dev, "--no-mount", "--passphrase-fd", "0",
                  passphrase=b"not-the-passphrase", check=False)
    assert wrong.returncode != 0
    assert not os.path.exists("/dev/mapper/victordata")

    opened = crypt("unlock", "--device", disk.dev, "--no-mount", "--passphrase-fd", "0", passphrase=PASS.encode())
    assert b"/dev/mapper/victordata" in opened.stdout or os.path.exists("/dev/mapper/victordata")
    inside = sh("blkid", "-p", "-o", "export", "/dev/mapper/victordata").stdout
    assert "TYPE=ext4" in inside and "LABEL=VICTORDATA" in inside
    mp = "/mnt/victor-crypt-test"
    os.makedirs(mp, exist_ok=True)
    sh("mount", "/dev/mapper/victordata", mp)
    try:
        assert os.path.isdir(os.path.join(mp, "victorlinux", "chats"))
        open(os.path.join(mp, "victorlinux", "documents", "keep.txt"), "w").write("kept\n")
    finally:
        sh("umount", mp)
    crypt("lock", "--device", disk.dev)
    assert not os.path.exists("/dev/mapper/victordata")

    r1, w1 = os.pipe(); r2, w2 = os.pipe()
    os.write(w1, PASS.encode()); os.close(w1)
    os.write(w2, OTHER.encode()); os.close(w2)
    changed = subprocess.run([sys.executable, CRYPT, "change-passphrase", "--device", disk.dev,
                              "--passphrase-fd", str(r1), "--new-passphrase-fd", str(r2)],
                             pass_fds=(r1, r2), capture_output=True, env=ENV)
    os.close(r1); os.close(r2)
    assert changed.returncode == 0, changed.stderr.decode(errors="replace")
    assert PASS.encode() not in changed.stdout and OTHER.encode() not in changed.stdout
    assert crypt("unlock", "--device", disk.dev, "--no-mount", "--passphrase-fd", "0",
                 passphrase=PASS.encode(), check=False).returncode != 0
    crypt("unlock", "--device", disk.dev, "--no-mount", "--passphrase-fd", "0", passphrase=OTHER.encode())
    sh("mount", "/dev/mapper/victordata", mp)
    try:
        assert open(os.path.join(mp, "victorlinux", "documents", "keep.txt")).read() == "kept\n"
    finally:
        sh("umount", mp)
        crypt("lock", "--device", disk.dev)
    state = json.load(open("/run/victor/datacrypt.json"))
    assert PASS not in json.dumps(state) and OTHER not in json.dumps(state)


def test_existing_plain_partition_is_not_modified_and_migration_checks_space(loops, tmp_path):
    plain = loops(64 * 1024 * 1024)
    sh("mkfs.ext4", "-q", "-F", "-L", "VICTORDATA", "-E", "lazy_itable_init=1", plain.dev)
    mp = "/mnt/victor-crypt-plain"
    os.makedirs(mp, exist_ok=True)
    sh("mount", plain.dev, mp)
    open(os.path.join(mp, "plain.txt"), "w").write("untouched\n")
    sh("umount", mp)
    digest = hashlib_head(plain.path)
    refused = crypt("migrate", "--device", plain.dev, "--confirm", "ENCRYPT /dev/not-this", "--passphrase-fd", "0",
                    passphrase=PASS.encode(), check=False)
    assert refused.returncode != 0
    assert hashlib_head(plain.path) == digest
    tight = crypt("migrate", "--device", plain.dev, "--confirm", f"ENCRYPT {plain.dev}", "--passphrase-fd", "0",
                  passphrase=PASS.encode(), check=False)
    assert tight.returncode != 0
    assert b"free space" in tight.stderr.lower() or b"Not enough" in tight.stderr
    assert "TYPE=ext4" in sh("blkid", "-p", "-o", "export", plain.dev).stdout
    sh("mount", plain.dev, mp)
    try:
        assert open(os.path.join(mp, "plain.txt")).read() == "untouched\n"
    finally:
        sh("umount", mp)

    wide = loops(512 * 1024 * 1024)
    sh("mkfs.ext4", "-q", "-F", "-L", "VICTORDATA", "-E", "lazy_itable_init=1", wide.dev)
    sh("mount", wide.dev, mp)
    open(os.path.join(mp, "moved.txt"), "w").write("still here\n")
    sh("umount", mp)
    migrated = crypt("migrate", "--device", wide.dev, "--confirm", f"ENCRYPT {wide.dev}", "--passphrase-fd", "0",
                     passphrase=PASS.encode())
    assert b"now encrypted" in migrated.stdout
    assert PASS.encode() not in migrated.stdout and PASS.encode() not in migrated.stderr
    assert "TYPE=crypto_LUKS" in sh("blkid", "-p", "-o", "export", wide.dev).stdout
    crypt("unlock", "--device", wide.dev, "--no-mount", "--passphrase-fd", "0", passphrase=PASS.encode())
    sh("mount", "/dev/mapper/victordata", mp)
    try:
        assert open(os.path.join(mp, "moved.txt")).read() == "still here\n"
    finally:
        sh("umount", mp)
        crypt("lock", "--device", wide.dev)


def test_skipped_passphrase_starts_a_temporary_session_and_plain_data_still_mounts(loops, tmp_path):
    ensure_victor()
    enc = loops(64 * 1024 * 1024)
    crypt("format", "--device", enc.dev, "--confirm", f"ENCRYPT {enc.dev}", "--tree", "none",
          "--passphrase-fd", "0", passphrase=PASS.encode())
    os.makedirs("/run/victor", exist_ok=True)
    state = "/run/victor/datacrypt.json"
    with open(state, "w") as fh:
        json.dump({"state": "skipped", "device": enc.dev, "message": "Passphrase skipped."}, fh)
    proc = sh(sys.executable, PRIV, "persist-auto", check=False)
    assert proc.returncode == 0, proc.stderr
    assert "temporary session" in proc.stdout
    saved = json.load(open("/run/victor/persist.json"))
    assert saved["mode"] == "temporary" and "TEMPORARY SESSION" in saved["message"]
    assert PASS not in json.dumps(saved)

    plain = loops(64 * 1024 * 1024)
    sh("mkfs.ext4", "-q", "-F", "-L", "VICTORDATA", "-E", "lazy_itable_init=1", plain.dev)
    # The encrypted volume is still locked, and a plain VICTORDATA is also attached: discovery must keep
    # using the plain one. Detach the encrypted disk first so this assertion is about the plain volume alone.
    enc.detach()
    os.remove(state)
    proc = sh(sys.executable, PRIV, "persist-auto", check=False)
    assert proc.returncode == 0, proc.stderr
    assert "persistent storage mounted" in proc.stdout
    saved = json.load(open("/run/victor/persist.json"))
    assert saved["mode"] == "persistent"


def hashlib_head(path):
    with open(path, "rb") as fh:
        return hashlib.sha256(fh.read(1024 * 1024)).hexdigest()
