"""Unlock existing LUKS volumes: secret handling, the cryptsetup allow-list, and both editions' wiring.

Nothing here formats a drive. Loopback images that do exist live in test_luks_loop.py.
"""
import argparse
import importlib.machinery
import importlib.util
import io
import json
import os
import subprocess
import sys

import pytest

import luksunlock
import victorstorage as vs

ROOT = os.path.join(os.path.dirname(__file__), "..")
DEB_LIB = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux")
ARCH_PRIV = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux", "victor-priv")
DEB_PRIV = os.path.join(DEB_LIB, "victor-priv")
CLI = os.path.join(ROOT, "airootfs", "usr", "local", "bin", "victor-storage")
HEADER_VERBS = ("luksFormat", "luksAddKey", "luksRemoveKey", "luksChangeKey", "luksConvertKey", "luksKillSlot", "reencrypt")


def test_allow_list_is_open_and_close_only():
    assert luksunlock.ALLOWED_VERBS == ("isLuks", "luksDump", "open", "close")
    for verb in HEADER_VERBS:
        with pytest.raises(luksunlock.LuksError, match="not allowed"):
            luksunlock.cryptsetup([verb, "/dev/loop0"])
    for flag in ("--key-file=/tmp/secret", "--header", "--master-key-file=/tmp/mk"):
        with pytest.raises(luksunlock.LuksError, match="not allowed"):
            luksunlock.cryptsetup(["open", flag, "/dev/loop0", "name"])


def test_passphrase_roundtrip_rejects_empty_both_and_nul():
    raw = b"\x00\x01key-bytes"
    encoded = luksunlock.encode_secret(keyfile_bytes=raw)
    assert luksunlock.decode_secret(encoded) == raw
    assert luksunlock.decode_secret(luksunlock.encode_secret(passphrase="correct horse")) == b"correct horse"
    with pytest.raises(luksunlock.LuksError):
        luksunlock.encode_secret()
    with pytest.raises(luksunlock.LuksError):
        luksunlock.encode_secret(passphrase="a", keyfile_bytes=b"b")
    with pytest.raises(luksunlock.LuksError):
        luksunlock.encode_secret(passphrase="a\0b")
    with pytest.raises(luksunlock.LuksError):
        luksunlock.decode_secret("{")
    with pytest.raises(luksunlock.LuksError):
        luksunlock.decode_secret(json.dumps({"passphrase": "a", "keyfile_b64": "YQ=="}))


def test_open_puts_the_secret_on_stdin_only():
    seen = []

    def run(cmd, input=None, capture_output=None, timeout=None):
        seen.append((list(cmd), input))
        if cmd[1] == "isLuks":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if cmd[1] == "luksDump":
            return subprocess.CompletedProcess(cmd, 0, b"LUKS header\nVersion:       2\n", b"")
        assert input == b"correct horse"
        assert "correct horse" not in cmd
        assert "--key-file=-" in cmd
        assert "--readonly" not in cmd
        return subprocess.CompletedProcess(cmd, 0, b"", b"")

    info = luksunlock.open_volume("/dev/loop9", "ABCD-1234", b"correct horse", run=run, mapper_dir="/dev/mapper")
    assert info["mapper"] == "victor-luks-abcd-1234" and info["version"] == 2 and info["readonly"] is False
    assert [c[0][1] for c in seen] == ["isLuks", "luksDump", "open"]


def test_wrong_passphrase_is_reported_without_the_secret():
    def run(cmd, input=None, capture_output=None, timeout=None):
        if cmd[1] == "isLuks":
            return subprocess.CompletedProcess(cmd, 0, b"", b"")
        if cmd[1] == "luksDump":
            return subprocess.CompletedProcess(cmd, 0, b"Version: 2\n", b"")
        return subprocess.CompletedProcess(cmd, 2, b"", b"No key available with this passphrase.\nsuper-secret")

    with pytest.raises(luksunlock.LuksError, match="Wrong passphrase") as ei:
        luksunlock.open_volume("/dev/loop9", "abcd-1234", b"super-secret", run=run, mapper_dir="/dev/mapper")
    assert "super-secret" not in str(ei.value)


def test_readonly_open_and_scrubbed_failure():
    def run(cmd, input=None, capture_output=None, timeout=None):
        if cmd[1] in ("isLuks", "luksDump"):
            out = b"Version: 1\n" if cmd[1] == "luksDump" else b""
            return subprocess.CompletedProcess(cmd, 0, out, b"")
        assert "--readonly" in cmd and input == b"super-secret"
        return subprocess.CompletedProcess(cmd, 1, b"", b"device-mapper: reload ioctl on failed: super-secret")

    with pytest.raises(luksunlock.LuksError, match="dm-crypt") as ei:
        luksunlock.open_volume("/dev/loop9", "abcd-1234", b"super-secret", readonly=True, run=run)
    assert "super-secret" not in str(ei.value)


def test_keyfile_must_be_a_regular_absolute_file(tmp_path):
    key = tmp_path / "key"
    key.write_bytes(b"abc")
    assert luksunlock.read_keyfile(str(key)) == b"abc"
    link = tmp_path / "link"
    link.symlink_to(key)
    with pytest.raises(luksunlock.LuksError, match="symbolic link"):
        luksunlock.read_keyfile(str(link))
    with pytest.raises(luksunlock.LuksError):
        luksunlock.read_keyfile("relative")
    empty = tmp_path / "empty"
    empty.write_bytes(b"")
    with pytest.raises(luksunlock.LuksError, match="empty"):
        luksunlock.read_keyfile(str(empty))


def test_lock_unmounts_then_closes_and_refuses_application_state(tmp_path):
    mapper = tmp_path / "map"
    mapper.mkdir()
    uuid = "abcd-ef12"
    (mapper / luksunlock.mapper_name(uuid)).write_text("x")
    # A regular file has device number 0:0, which is enough to match a synthetic mount table.
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text("36 35 0:0 / /mnt/victordata rw,relatime - ext4 /dev/mapper/x rw\n")
    calls = []

    def run(cmd, input=None, capture_output=None, timeout=None, text=None):
        calls.append(list(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    with pytest.raises(luksunlock.LuksError, match="application state"):
        luksunlock.lock_volume(uuid, run=run, mapper_dir=str(mapper), mountinfo=str(mountinfo), protected=["/mnt/victordata"])
    assert calls == []
    luksunlock.lock_volume(uuid, run=run, mapper_dir=str(mapper), mountinfo=str(mountinfo), protected=["/mnt/other"])
    assert calls[0][:2] == ["umount", "/mnt/victordata"]
    assert calls[1][:2] == ["cryptsetup", "close"]
    assert "--deferred" not in calls[1]


def test_locked_container_is_not_a_destination_until_the_inside_is_mounted():
    tree = [{"name": "sdd", "path": "/dev/sdd", "type": "disk", "tran": "usb", "model": "Enc", "serial": "E1", "size": 100, "children": [
        {"name": "sdd1", "path": "/dev/sdd1", "type": "part", "fstype": "crypto_LUKS", "uuid": "LUKS-1", "size": 100}]}]
    opened = [{"name": "sdd", "path": "/dev/sdd", "type": "disk", "tran": "usb", "model": "Enc", "serial": "E1", "children": [
        {"name": "sdd1", "path": "/dev/sdd1", "type": "part", "fstype": "crypto_LUKS", "uuid": "LUKS-1", "size": 100, "children": [
            {"name": "victor-luks-luks-1", "path": "/dev/mapper/victor-luks-luks-1", "type": "crypt", "fstype": "ext4",
             "uuid": "INNER-1", "label": "Models", "mountpoints": ["/mnt/victor-vol/INNER-1"]}]}]}]
    locked = vs.volumes_from_tree(tree, {})
    _v, status, msg = vs.resolve_volume(locked, {"uuid": "INNER-1", "luks_uuid": "LUKS-1", "label": "Models"})
    assert status == "locked" and "unlock" in msg
    with pytest.raises(vs.StorageError, match="locked"):
        vs.set_destination(vs.empty_config(), "models", locked[0], "models")
    vols = vs.volumes_from_tree(opened, {})
    inner = next(v for v in vols if v["uuid"] == "INNER-1")
    assert inner["via_luks"] == "LUKS-1" and inner["locked"] is False and inner["state_ok"] is False
    cfg = vs.empty_config()
    vs.set_destination(cfg, "models", inner, "models")
    assert cfg["destinations"]["models"][0]["ref"]["luks_uuid"] == "LUKS-1"


def test_cli_help_has_no_passphrase_argument():
    unlock = subprocess.run([sys.executable, CLI, "unlock", "--help"], capture_output=True, text=True)
    lock = subprocess.run([sys.executable, CLI, "lock", "--help"], capture_output=True, text=True)
    assert unlock.returncode == 0 and lock.returncode == 0
    assert "--keyfile" in unlock.stdout and "--passphrase-stdin" in unlock.stdout
    assert "--passphrase " not in unlock.stdout and "--passphrase=" not in unlock.stdout


def test_packaging_shutdown_and_debian_verbs():
    arch_pkgs = open(os.path.join(ROOT, "packages.x86_64.jinja2")).read()
    deb_pkgs = open(os.path.join(ROOT, "debian-edition/config/package-lists/10-base.list.chroot")).read()
    assert "\ncryptsetup\n" in arch_pkgs and "\ncryptsetup\n" in deb_pkgs
    built = open(os.path.join(ROOT, "debian-edition/build.sh")).read()
    assert "luksunlock.py" in built
    for unit in (os.path.join(ROOT, "airootfs/etc/systemd/system/victor-luks-close.service"),
                 os.path.join(ROOT, "debian-edition/config/includes.chroot_after_packages/etc/systemd/system/victor-luks-close.service")):
        text = open(unit).read()
        assert "luks-close-all" in text and "ExecStop" in text and "umount.target" in text
    assert "victor-luks-close.service" in open(os.path.join(ROOT, "airootfs/root/customize_airootfs.sh.jinja2")).read()
    assert "victor-luks-close.service" in open(os.path.join(ROOT, "debian-edition/config/hooks/live/0200-victor-config.hook.chroot")).read()
    if DEB_LIB not in sys.path:
        sys.path.append(DEB_LIB)
    loader = importlib.machinery.SourceFileLoader("debian_victor_priv", DEB_PRIV)
    spec = importlib.util.spec_from_loader("debian_victor_priv", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    assert {"luks-unlock", "luks-lock", "luks-close-all"} <= set(mod.VERBS)
    assert "luks-list" not in mod.VERBS
    src = open(DEB_PRIV).read() + open(ARCH_PRIV).read() + open(luksunlock.__file__).read()
    for word in HEADER_VERBS:
        assert word not in src
    import py_compile
    py_compile.compile(os.path.join(DEB_LIB, "victorlib/ctl_ext/luks.py"), doraise=True)
    py_compile.compile(os.path.join(DEB_LIB, "victorlib/tk_ext/luks.py"), doraise=True)


def test_debian_ctl_sends_the_passphrase_on_stdin_only(monkeypatch):
    if DEB_LIB not in sys.path:
        sys.path.append(DEB_LIB)
    from victorlib.ctl_ext import luks as debian_luks
    seen = {}

    def run(cmd, input=None, capture_output=None, text=None, timeout=None):
        seen["cmd"] = list(cmd)
        seen["input"] = input
        body = json.dumps({"mapper": "victor-luks-x", "version": 2, "rw": True, "mountpoint": "/mnt/victor-vol/inner",
                           "message": "mounted read-write", "inner": {"uuid": "inner", "fstype": "ext4", "label": None}})
        return subprocess.CompletedProcess(cmd, 0, body, "")

    node = {"fstype": "crypto_LUKS", "uuid": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "path": "/dev/sdd1",
            "label": "Secret", "size": 1000, "children": [], "_parent": {"model": "Enc"}}
    monkeypatch.setattr(debian_luks.storage, "lsblk", lambda: [node])
    monkeypatch.setattr(debian_luks.storage, "enrich", lambda nodes: nodes)
    monkeypatch.setattr(debian_luks.subprocess, "run", run)
    monkeypatch.setattr(debian_luks.sys, "stdin", io.StringIO("secret-phrase\n"))
    info = debian_luks.handle(argparse.Namespace(cmd="unlock", drive=node["uuid"], read_only=True,
                                                 keyfile=None, passphrase_stdin=True))
    assert info["mountpoint"] == "/mnt/victor-vol/inner"
    assert seen["cmd"][-2:] == ["aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "ro"]
    assert "secret-phrase" not in seen["cmd"]
    assert json.loads(seen["input"]) == {"passphrase": "secret-phrase"}
