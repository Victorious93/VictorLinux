"""Unlocking EXISTING LUKS1/LUKS2 drives: shared logic, volume model, privileged helper flow, CLI, Control Center routes, packaging.

Runs without root. A real header-level check (isLuks / luksDump / --test-passphrase over stdin, header bytes unchanged) runs when
cryptsetup is installed. Real unlock + mount against loop devices is tests/test_luks_loop.py (needs root and dm-crypt).
"""
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import sys
import types

import pytest

import luksunlock as lk
import victorcommon as tc
import victorstorage as vs

ROOT = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
LIB = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux")
DEB = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages", "usr", "local")
BOX_UUID = "0a1b2c3d-1111-4222-8333-444455556666"
INNER_UUID = "9f8e7d6c-aaaa-4bbb-8ccc-ddddeeeeffff"
SECRET = "correct horse battery staple Ünï"
FORBIDDEN_VERBS = ("luksFormat", "luksAddKey", "luksChangeKey", "luksKillSlot", "luksRemoveKey", "luksErase", "luksHeaderRestore",
                   "luksHeaderBackup", "luksConvertKey", "reencrypt", "convert", "repair", "resize", "--dump-master-key", "luksSuspend",
                   "luksResume", "erase", "benchmark", "config")


# ------------------------------------------------------------------------------ a fake cryptsetup (no kernel needed)
class FakeRun:
    """Stands in for subprocess.run. Records every call (argv, stdin, kwargs) so tests can assert where secrets went."""
    def __init__(self, version=2, passphrase=SECRET.encode(), mapper_dir=None):
        self.calls, self.version, self.passphrase, self.mapper_dir = [], version, passphrase, mapper_dir
        self.open_rc = None

    def __call__(self, argv, **kw):
        self.calls.append((list(argv), kw))
        a = argv[1:]
        ok = lambda out=b"": subprocess.CompletedProcess(argv, 0, out, b"")        # noqa: E731
        if argv[0] != "cryptsetup":
            return subprocess.CompletedProcess(argv, 0, "", "")
        if a[0] == "isLuks":
            return ok()
        if a[0] == "luksDump":
            return ok(f"LUKS header information\n\nVersion:       \t{self.version}\nCipher name:   \taes\n".encode())
        if a[0] == "open":
            if self.open_rc:
                return subprocess.CompletedProcess(argv, self.open_rc, b"", b"No key available with this passphrase.\n")
            if kw.get("input") != self.passphrase:
                return subprocess.CompletedProcess(argv, 2, b"", b"No key available with this passphrase.\n")
            if self.mapper_dir:
                open(os.path.join(self.mapper_dir, argv[-1]), "w").close()
            return ok()
        if a[0] == "close":
            if self.mapper_dir:
                try:
                    os.unlink(os.path.join(self.mapper_dir, a[-1]))
                except OSError:
                    return subprocess.CompletedProcess(argv, 4, b"", b"Device not active\n")
            return ok()
        raise AssertionError(argv)


# ------------------------------------------------------------------------------ shared module
def test_mapper_names_are_ours_and_validated():
    assert lk.mapper_name(BOX_UUID) == "victor-luks-" + BOX_UUID
    assert lk.uuid_of_mapper("victor-luks-" + BOX_UUID) == BOX_UUID
    assert lk.uuid_of_mapper("luks-" + BOX_UUID) is None and lk.uuid_of_mapper("victor-luks-../etc") is None
    for bad in ("", "../x", "a b", "x" * 80, None, "-abc-def"):
        with pytest.raises(lk.LuksError):
            lk.mapper_name(bad)


def test_secret_roundtrip_is_exact_and_exclusive():
    assert lk.decode_secret(lk.encode_secret(passphrase=SECRET)) == SECRET.encode()
    blob = bytes(range(256)) * 9
    assert lk.decode_secret(lk.encode_secret(keyfile_bytes=blob)) == blob
    for args in ({}, {"passphrase": "a", "keyfile_bytes": b"b"}):
        with pytest.raises(lk.LuksError):
            lk.encode_secret(**args)
    for bad in ("", "nope", "[]", '{"passphrase": ""}', '{"passphrase": 5}', '{"passphrase": "a", "keyfile_b64": "AA=="}',
                '{"keyfile_b64": "!!!"}', '{"other": "x"}', json.dumps({"passphrase": "x" * 2000})):
        with pytest.raises(lk.LuksError):
            lk.decode_secret(bad)
    with pytest.raises(lk.LuksError):
        lk.encode_secret(passphrase="a\0b")


def test_read_keyfile_refuses_symlinks_special_files_and_empty(tmp_path):
    good = tmp_path / "key.bin"; good.write_bytes(b"\x00\x01binary\xff")
    assert lk.read_keyfile(str(good)) == b"\x00\x01binary\xff"
    os.symlink(good, tmp_path / "link")
    (tmp_path / "empty").write_bytes(b"")
    for p in (str(tmp_path / "link"), str(tmp_path / "empty"), str(tmp_path), str(tmp_path / "missing"), "relative/key", "/dev/null"):
        with pytest.raises(lk.LuksError):
            lk.read_keyfile(p)


def test_only_open_and_close_style_commands_are_allowed():
    run = FakeRun()
    for verb in FORBIDDEN_VERBS[:-1] + ("luksUUID", "luksOpen", "open-evil"):
        with pytest.raises(lk.LuksError):
            lk.cryptsetup([verb, "/dev/x"], run=run)
    for flag in ("--header=/tmp/h", "--dump-master-key", "--key-file=/etc/shadow", "--force-password", "--master-key-file=/tmp/k"):
        with pytest.raises(lk.LuksError):
            lk.cryptsetup(["open", flag, "/dev/x", "n"], run=run)
    with pytest.raises(lk.LuksError):
        lk.cryptsetup(["open", "/dev/x", "n"], secret=b"s", run=run)          # a secret needs --key-file=-
    assert run.calls == []


def test_open_sends_the_secret_on_stdin_only_and_never_in_argv_or_env(tmp_path):
    run = FakeRun(version=2, mapper_dir=str(tmp_path))
    info = lk.open_volume("/dev/sdb1", BOX_UUID, SECRET.encode(), readonly=False, run=run, mapper_dir=str(tmp_path))
    assert info == {"mapper": "victor-luks-" + BOX_UUID, "path": str(tmp_path / ("victor-luks-" + BOX_UUID)), "version": 2, "readonly": False}
    opens = [(a, kw) for a, kw in run.calls if a[1] == "open"]
    assert len(opens) == 1
    argv, kw = opens[0]
    assert argv == ["cryptsetup", "open", "--type", "luks", "--key-file=-", "/dev/sdb1", "victor-luks-" + BOX_UUID]
    assert kw["input"] == SECRET.encode() and "env" not in kw
    for a, kw in run.calls:
        assert SECRET not in " ".join(a)
    assert "--readonly" not in argv


def test_read_only_unlock_passes_readonly():
    run = FakeRun()
    lk.open_volume("/dev/sdb1", BOX_UUID, SECRET.encode(), readonly=True, run=run, mapper_dir="/nonexistent")
    assert "--readonly" in [a for a, _ in run.calls if a[1] == "open"][0]


def test_wrong_passphrase_and_failures_are_explained_without_leaking(tmp_path):
    run = FakeRun()
    with pytest.raises(lk.LuksError, match="Wrong passphrase"):
        lk.open_volume("/dev/sdb1", BOX_UUID, b"wrong guess", run=run, mapper_dir=str(tmp_path))
    assert "wrong guess" not in lk.explain_open_failure(2, "no key available wrong guess")
    assert "device-mapper" in lk.explain_open_failure(1, "Cannot initialize device-mapper. Is dm_mod kernel module loaded?")
    assert "already unlocked" in lk.explain_open_failure(5, "")
    assert "RAM" in lk.explain_open_failure(3, "")
    # an echoed secret is scrubbed from whatever cryptsetup says
    def echo(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, b"", b"bad things with hunter2hunter2 happened")
    rc, _o, err = lk.cryptsetup(["open", "--key-file=-", "d", "n"], secret=b"hunter2hunter2", run=echo)
    assert "hunter2" not in err
    # an already-existing mapping is refused before cryptsetup is asked anything
    (tmp_path / ("victor-luks-" + BOX_UUID)).write_text("")
    run2 = FakeRun()
    with pytest.raises(lk.LuksError, match="already unlocked"):
        lk.open_volume("/dev/sdb1", BOX_UUID, SECRET.encode(), run=run2, mapper_dir=str(tmp_path))
    assert run2.calls == []


def test_non_luks_and_unknown_versions_are_refused():
    def notluks(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, b"", b"")
    with pytest.raises(lk.LuksError, match="not a LUKS1 or LUKS2"):
        lk.luks_version("/dev/sdb1", notluks)
    assert lk.luks_version("/dev/x", FakeRun(version=1)) == 1 and lk.luks_version("/dev/x", FakeRun(version=2)) == 2
    with pytest.raises(lk.LuksError, match="not supported"):
        lk.luks_version("/dev/x", FakeRun(version=3))


def test_missing_cryptsetup_is_a_clear_error():
    def gone(argv, **kw):
        raise FileNotFoundError("cryptsetup")
    with pytest.raises(lk.LuksError, match="not installed"):
        lk.luks_version("/dev/x", gone)


def test_lock_unmounts_then_closes_and_cleans_up(tmp_path):
    dm = tmp_path / ("victor-luks-" + BOX_UUID); dm.write_text("")
    run = FakeRun(mapper_dir=str(tmp_path))
    mi = tmp_path / "mountinfo"
    mi.write_text(f"60 30 0:0 / /mnt/victor-vol/{INNER_UUID} rw,nosuid - ext4 /dev/mapper/x rw\n61 30 0:0 / /mnt/victor-vol/{INNER_UUID}/sub rw - ext4 /dev/mapper/x rw\n62 30 8:1 / /other rw - ext4 /dev/sda1 rw\n")
    r = lk.lock_volume(BOX_UUID, run=run, mapper_dir=str(tmp_path), mountinfo=str(mi))
    assert r["unmounted"] == [f"/mnt/victor-vol/{INNER_UUID}/sub", f"/mnt/victor-vol/{INNER_UUID}"]         # deepest first
    order = [a[0] for a, _ in run.calls]
    assert order == ["umount", "umount", "cryptsetup"] and run.calls[-1][0][1] == "close"
    assert not dm.exists()


def test_lock_refuses_busy_protected_and_foreign_mappings(tmp_path):
    with pytest.raises(lk.LuksError, match="not unlocked by VictorLinux"):
        lk.lock_volume(BOX_UUID, run=FakeRun(), mapper_dir=str(tmp_path))
    (tmp_path / ("victor-luks-" + BOX_UUID)).write_text("")
    mi = tmp_path / "mi"; mi.write_text("60 30 0:0 / /mnt/victordata rw - ext4 /dev/mapper/x rw\n")
    run = FakeRun()
    with pytest.raises(lk.LuksError, match="application state"):
        lk.lock_volume(BOX_UUID, run=run, mapper_dir=str(tmp_path), mountinfo=str(mi), protected=("/mnt/victordata",))
    assert run.calls == []
    def busy(argv, **kw):
        return subprocess.CompletedProcess(argv, 32, "", "target is busy")
    with pytest.raises(lk.LuksError, match="still open"):
        lk.lock_volume(BOX_UUID, run=busy, mapper_dir=str(tmp_path), mountinfo=str(mi))
    def cs_busy(argv, **kw):
        return subprocess.CompletedProcess(argv, 5 if argv[0] == "cryptsetup" else 0, b"" if argv[0] == "cryptsetup" else "", b"Device is busy" if argv[0] == "cryptsetup" else "")
    with pytest.raises(lk.LuksError, match="still in use"):
        lk.lock_volume(BOX_UUID, run=cs_busy, mapper_dir=str(tmp_path), mountinfo=str(tmp_path / "none"))


def test_shutdown_lock_is_lazy_and_ignores_protection(tmp_path):
    (tmp_path / ("victor-luks-" + BOX_UUID)).write_text("")
    mi = tmp_path / "mi"; mi.write_text("60 30 0:0 / /mnt/victor-vol/z rw - ext4 /dev/mapper/x rw\n")
    run = FakeRun(mapper_dir=str(tmp_path))
    lk.lock_volume(BOX_UUID, run=run, mapper_dir=str(tmp_path), mountinfo=str(mi), protected=("/mnt/victor-vol/z",), lazy=True)
    assert run.calls[0][0] == ["umount", "-l", "/mnt/victor-vol/z"]
    assert "--deferred" in run.calls[-1][0]
    assert lk.our_mappings(str(tmp_path)) == []


def test_our_mappings_only_lists_what_we_opened(tmp_path):
    for n in ("victor-luks-" + BOX_UUID, "luks-other", "cryptroot", "victor-luks-../x"):
        (tmp_path / n.replace("/", "_")).write_text("")
    assert lk.our_mappings(str(tmp_path)) == [(BOX_UUID, "victor-luks-" + BOX_UUID)]


def test_mount_options_match_the_arch_helper(priv):
    for fs in ("ext4", "btrfs", "xfs", "exfat", "ntfs", "vfat"):
        for ro in (True, False):
            assert lk.mount_options(fs, ro, 1000, 1000) == priv.mount_options(fs, ro)


def test_luks_code_never_calls_a_header_changing_cryptsetup_command():
    files = [os.path.join(LIB, "luksunlock.py"), os.path.join(LIB, "cc_ext", "luks.py"), os.path.join(LIB, "victorcommon.py"),
             os.path.join(ROOT, "airootfs/usr/local/bin/victor-storage"),
             os.path.join(DEB, "lib/victorlinux/victorlib/ctl_ext/luks.py"), os.path.join(DEB, "lib/victorlinux/victorlib/tk_ext/luks.py")]
    for f in files:
        src = open(f).read()
        for verb in FORBIDDEN_VERBS[:-1]:
            assert not re.search(r"""["']""" + re.escape(verb) + r"""["']""", src), (f, verb)
        assert not re.search(r"""["']cryptsetup["']""", src) or f.endswith("luksunlock.py"), f      # only the shared module runs cryptsetup
    for f in (os.path.join(LIB, "victor-priv"), os.path.join(DEB, "lib/victorlinux/victor-priv")):
        assert "cryptsetup" not in open(f).read().replace("luksunlock", "")                       # the helpers only call luksunlock
    allowed = set(lk.ALLOWED_VERBS)
    assert allowed == {"isLuks", "luksDump", "open", "close"}


# ------------------------------------------------------------------------------ real header-level check (cryptsetup, no root, no dm)
@pytest.mark.skipif(not shutil.which("cryptsetup"), reason="cryptsetup not installed")
@pytest.mark.parametrize("ver", ["luks1", "luks2"])
def test_real_header_version_and_passphrase_over_stdin_leave_the_header_untouched(tmp_path, ver):
    img = tmp_path / "v.img"
    img.write_bytes(b"\0" * (32 << 20))
    f = subprocess.run(["cryptsetup", "luksFormat", "--type", ver, "--batch-mode", "--pbkdf", "pbkdf2", "--pbkdf-force-iterations", "1000",
                        "--key-file=-", str(img)], input=SECRET.encode(), capture_output=True)
    if f.returncode != 0:
        pytest.skip("this system cannot create a test LUKS image: " + f.stderr.decode()[-100:])
    before = hashlib.sha256(img.read_bytes()).hexdigest()
    assert lk.luks_version(str(img)) == int(ver[-1])
    # same stdin / --key-file=- path as a real unlock, but --test-passphrase so no device-mapper is needed
    def test_only(argv, **kw):
        if argv[1] == "open":
            argv = ["cryptsetup", "open", "--test-passphrase", "--type", "luks", "--key-file=-", str(img)]
        return subprocess.run(argv, **kw)
    rc, _o, err = lk.cryptsetup(["open", "--type", "luks", "--key-file=-", str(img), "n"], secret=SECRET.encode(), run=test_only)
    assert rc == 0, err
    rc, _o, err = lk.cryptsetup(["open", "--type", "luks", "--key-file=-", str(img), "n"], secret=b"wrong", run=test_only)
    assert rc == 2 and "Wrong passphrase" in lk.explain_open_failure(rc, err)
    assert hashlib.sha256(img.read_bytes()).hexdigest() == before          # not one byte of the image changed


# ------------------------------------------------------------------------------ volume model
def lsblk_tree(unlocked=False, whole_disk=False, ours=True):
    inner = {"name": ("victor-luks-" + BOX_UUID) if ours else "luks-other", "path": "/dev/mapper/" + (("victor-luks-" + BOX_UUID) if ours else "luks-other"),
             "type": "crypt", "fstype": "ext4", "uuid": INNER_UUID, "label": "Vault", "size": 1 << 40, "maj:min": "254:0", "ro": False}
    box = {"name": "sdb1" if not whole_disk else "sdb", "path": "/dev/sdb1" if not whole_disk else "/dev/sdb", "type": "part" if not whole_disk else "disk",
           "fstype": "crypto_LUKS", "uuid": BOX_UUID, "label": None, "size": 1 << 40, "maj:min": "8:17", "ro": False,
           "children": [inner] if unlocked else []}
    if whole_disk:
        box.update(tran="usb", model="Passport", serial="WX1", rm=True)
        return [box]
    return [{"name": "sdb", "path": "/dev/sdb", "type": "disk", "tran": "usb", "model": "Passport", "serial": "WX1", "rm": True, "rota": True,
             "size": 1 << 40, "maj:min": "8:16", "children": [box]}]


def vols(tree, mounts=None):
    return vs.volumes_from_tree(tree, mounts or {}, free=lambda mp: (5 << 30, 1 << 30))


def test_locked_luks_drive_is_listed_as_unlockable():
    (v,) = vols(lsblk_tree())
    assert v["locked"] and v["luks"] == {"unlocked": False, "mapper": None, "ours": False, "inner": None}
    assert not v["supported"] and not v["state_ok"] and "victor-storage unlock" in v["note"]
    assert vs.select_candidates([v], BOX_UUID) is v


def test_unlocked_drive_shows_container_unlocked_and_the_volume_inside_as_a_normal_drive():
    v = vols(lsblk_tree(unlocked=True), {"254:0": [{"mountpoint": "/mnt/victor-vol/" + INNER_UUID, "fstype": "ext4", "ro": False, "options": "rw"}]})
    box, inner = sorted(v, key=lambda x: x["fstype"] != "crypto_LUKS")
    assert not box["locked"] and box["luks"]["unlocked"] and box["luks"]["ours"] and box["luks"]["mapper"] == "victor-luks-" + BOX_UUID
    assert inner["via_luks"] == BOX_UUID and inner["supported"] and not inner["locked"]
    assert inner["mounted"] and inner["kind"] == "usb-hdd" and inner["removable"]                     # behaves like the physical drive it sits on
    assert not inner["state_ok"], "application state must not live on a drive that cannot unlock itself at boot"
    assert "not for application state" in inner["note"]
    cfg = vs.empty_config()
    vs.set_destination(cfg, "models", inner, "models")                                                 # usable for models like any drive
    assert cfg["destinations"]["models"][0]["ref"]["luks_uuid"] == BOX_UUID


def test_whole_disk_luks_with_a_mapping_is_still_listed():
    v = vols(lsblk_tree(unlocked=True, whole_disk=True))
    assert {x["fstype"] for x in v} == {"crypto_LUKS", "ext4"}


def test_a_drive_unlocked_by_another_tool_is_not_ours():
    box = [x for x in vols(lsblk_tree(unlocked=True, ours=False)) if x["fstype"] == "crypto_LUKS"][0]
    assert box["luks"]["unlocked"] and not box["luks"]["ours"]


def test_bitlocker_stays_locked_with_an_honest_note():
    t = lsblk_tree(); t[0]["children"][0]["fstype"] = "BitLocker"
    (v,) = vols(t)
    assert v["locked"] and v["luks"] is None and "cannot unlock" in v["note"]


def test_saved_destination_reports_locked_not_missing_after_relock():
    inner = [x for x in vols(lsblk_tree(unlocked=True)) if x["via_luks"]][0]
    cfg = vs.empty_config(); vs.set_destination(cfg, "models", inner, "models")
    locked_now = vols(lsblk_tree(unlocked=False))
    row = vs.destination_status(cfg, locked_now)["models"][0]
    assert row["status"] == "locked" and "victor-storage unlock" in row["message"] and row["path"] is None
    assert vs.destination_status(cfg, [])["models"][0]["status"] == "missing"                       # genuinely unplugged is still "missing"


# ------------------------------------------------------------------------------ Arch privileged helper flow (no root, stubs)
@pytest.fixture
def priv(monkeypatch):
    loader = importlib.machinery.SourceFileLoader("victor_priv_luks", os.path.join(LIB, "victor-priv"))
    spec = importlib.util.spec_from_loader("victor_priv_luks", loader)
    m = importlib.util.module_from_spec(spec); loader.exec_module(m)
    monkeypatch.setattr(m.pwd, "getpwnam", lambda n: types.SimpleNamespace(pw_uid=1000, pw_gid=1000))
    return m


def box_dict(**kw):
    d = {"path": "/dev/sdb1", "type": "part", "fstype": "crypto_LUKS", "uuid": BOX_UUID, "children": [], "ro": False}
    d.update(kw)
    return d


@pytest.fixture
def unlock_world(priv, monkeypatch, tmp_path):
    calls = types.SimpleNamespace(opened=[], locked=[], mounted=[], runs=[])
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: box_dict())
    monkeypatch.setattr(priv, "is_boot_dev", lambda d: False)
    monkeypatch.setattr(priv, "run", lambda cmd, **kw: calls.runs.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    def fake_open(device, uuid, secret, readonly=False, **kw):
        calls.opened.append((device, uuid, secret, readonly))
        return {"mapper": "victor-luks-" + uuid, "path": "/dev/mapper/victor-luks-" + uuid, "version": 2, "readonly": readonly}
    monkeypatch.setattr(priv.luksunlock, "open_volume", fake_open)
    monkeypatch.setattr(priv.luksunlock, "probe_filesystem", lambda p, run=None: {"fstype": "ext4", "uuid": INNER_UUID, "label": "Vault"})
    monkeypatch.setattr(priv.luksunlock, "lock_volume", lambda uuid, **kw: calls.locked.append((uuid, kw)) or {"unmounted": [], "closed": True})
    def fake_mount(d, want_ro=False):
        calls.mounted.append((d, want_ro))
        return {"mountpoint": "/mnt/victor-vol/" + d["uuid"], "rw": not want_ro, "message": "mounted"}
    monkeypatch.setattr(priv, "mount_volume", fake_mount)
    return calls


def feed(monkeypatch, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))


def test_priv_unlock_opens_then_mounts_inside_and_reports(priv, unlock_world, monkeypatch, capsys):
    feed(monkeypatch, lk.encode_secret(passphrase=SECRET))
    priv.cmd_luks_unlock([BOX_UUID, "rw"])
    out = json.loads(capsys.readouterr().out)
    assert out["inner"] == {"path": "/dev/mapper/victor-luks-" + BOX_UUID, "uuid": INNER_UUID, "fstype": "ext4", "label": "Vault"}
    assert out["mountpoint"] == "/mnt/victor-vol/" + INNER_UUID and out["rw"] is True and out["version"] == 2
    assert unlock_world.opened == [("/dev/sdb1", BOX_UUID, SECRET.encode(), False)]
    assert unlock_world.mounted[0][1] is False and unlock_world.locked == []
    assert SECRET not in json.dumps(out)


def test_priv_unlock_read_only_flag_reaches_cryptsetup_and_mount(priv, unlock_world, monkeypatch, capsys):
    feed(monkeypatch, lk.encode_secret(passphrase=SECRET))
    priv.cmd_luks_unlock([BOX_UUID, "ro"])
    assert unlock_world.opened[0][3] is True and unlock_world.mounted[0][1] is True and json.loads(capsys.readouterr().out)["rw"] is False


def test_priv_unlock_read_only_media_is_never_opened_read_write(priv, unlock_world, monkeypatch, capsys):
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: box_dict(ro=True))
    feed(monkeypatch, lk.encode_secret(passphrase=SECRET))
    priv.cmd_luks_unlock([BOX_UUID, "rw"])
    assert unlock_world.opened[0][3] is True


def test_priv_unlock_locks_again_when_the_inside_cannot_be_used(priv, unlock_world, monkeypatch, capsys):
    monkeypatch.setattr(priv.luksunlock, "probe_filesystem", lambda p, run=None: {"fstype": "LVM2_member", "uuid": INNER_UUID})
    feed(monkeypatch, lk.encode_secret(passphrase=SECRET))
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    assert "locked again" in capsys.readouterr().err and [u for u, _ in unlock_world.locked] == [BOX_UUID] and unlock_world.mounted == []


def test_priv_unlock_locks_again_when_mount_fails(priv, unlock_world, monkeypatch, capsys):
    def boom(d, want_ro=False):
        priv.die("Mount failed: nope")
    monkeypatch.setattr(priv, "mount_volume", boom)
    feed(monkeypatch, lk.encode_secret(passphrase=SECRET))
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    assert [u for u, _ in unlock_world.locked] == [BOX_UUID]


def test_priv_unlock_wrong_passphrase_changes_nothing_and_leaks_nothing(priv, unlock_world, monkeypatch, capsys):
    def deny(device, uuid, secret, readonly=False, **kw):
        raise lk.LuksError("Wrong passphrase or key file. Nothing was changed.")
    monkeypatch.setattr(priv.luksunlock, "open_volume", deny)
    feed(monkeypatch, lk.encode_secret(passphrase=SECRET))
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    cap = capsys.readouterr()
    assert "Wrong passphrase" in cap.err and SECRET not in cap.out + cap.err and unlock_world.mounted == []


def test_priv_unlock_refuses_bad_input_boot_medium_non_luks_and_already_unlocked(priv, unlock_world, monkeypatch, capsys):
    for args in ([], [BOX_UUID, "maybe"], [BOX_UUID, "rw", "extra"]):
        with pytest.raises(SystemExit):
            priv.cmd_luks_unlock(args)
    feed(monkeypatch, "not json")
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: box_dict(fstype="ext4"))
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: box_dict(fstype="BitLocker"))
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: box_dict())
    monkeypatch.setattr(priv, "is_boot_dev", lambda d: True)
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    monkeypatch.setattr(priv, "is_boot_dev", lambda d: False)
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: box_dict(children=[{"type": "crypt", "path": "/dev/mapper/x"}]))
    with pytest.raises(SystemExit):
        priv.cmd_luks_unlock([BOX_UUID, "rw"])
    assert unlock_world.opened == []


def test_priv_lock_and_close_all(priv, unlock_world, monkeypatch, capsys):
    priv.cmd_luks_lock([BOX_UUID])
    assert json.loads(capsys.readouterr().out)["locked"] is True
    assert unlock_world.locked[0] == (BOX_UUID, {"protected": (priv.DATA_MNT,)})
    monkeypatch.setattr(priv.luksunlock, "our_mappings", lambda: [(BOX_UUID, "victor-luks-" + BOX_UUID)])
    unlock_world.locked.clear()
    priv.cmd_luks_close_all([])
    assert unlock_world.locked == [(BOX_UUID, {"lazy": True})] and json.loads(capsys.readouterr().out)["closed"][0]["closed"] is True
    def fail(uuid, **kw):
        raise lk.LuksError("busy")
    monkeypatch.setattr(priv.luksunlock, "lock_volume", fail)
    priv.cmd_luks_close_all([])                                              # shutdown must never raise
    assert json.loads(capsys.readouterr().out)["closed"][0]["closed"] is False


def test_priv_registers_the_verbs_and_blocks_state_on_an_unlocked_drive(priv, monkeypatch):
    assert {"luks-unlock", "luks-lock", "luks-close-all"} <= set(priv.COMMANDS)
    d = {"path": "/dev/mapper/victor-luks-" + BOX_UUID, "fstype": "ext4", "uuid": INNER_UUID}
    monkeypatch.setattr(priv, "part_by_uuid", lambda u: d)
    monkeypatch.setattr(priv, "is_boot_dev", lambda d: False)
    with pytest.raises(SystemExit):
        priv.cmd_persist_mount([INNER_UUID])


def test_priv_list_storage_does_not_offer_unlocked_drives_for_app_state(priv, monkeypatch, capsys):
    monkeypatch.setattr(priv, "lsblk", lambda: lsblk_tree(unlocked=True))
    monkeypatch.setattr(priv.vs, "mount_table", lambda *a: {})
    monkeypatch.setattr(priv, "boot_devices", lambda: set())
    priv.cmd_list_storage([])
    parts = {p["fstype"]: p for p in json.loads(capsys.readouterr().out)["partitions"]}
    assert parts["ext4"]["persist_ok"] is False and parts["ext4"]["ro_ok"] is True and parts["crypto_LUKS"]["ro_ok"] is False


# ------------------------------------------------------------------------------ shared API + CLI + Control Center
class FakePriv:
    def __init__(self, reply=None, rc=0):
        self.calls, self.reply, self.rc = [], reply, rc

    def __call__(self, args, stdin=None, timeout=120):
        self.calls.append((list(args), stdin))
        return self.rc, (json.dumps(self.reply) if self.rc == 0 else self.reply)


UNLOCK_REPLY = {"mapper": "m", "version": 2, "readonly": False, "inner": {"path": "/dev/mapper/m", "uuid": INNER_UUID, "fstype": "ext4", "label": "Vault"},
                "mountpoint": "/mnt/victor-vol/" + INNER_UUID, "rw": True, "message": "mounted read-write"}


@pytest.fixture
def api(monkeypatch):
    locked = vols(lsblk_tree())
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: locked)
    monkeypatch.setattr(tc, "link_destinations", lambda home=None: None)
    return locked


def test_unlock_api_sends_the_passphrase_on_stdin_never_in_argv(api, monkeypatch):
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp)
    r = tc.luks_unlock(BOX_UUID, passphrase=SECRET, readonly=True)
    (args, stdin), = fp.calls
    assert args == ["luks-unlock", BOX_UUID, "ro"] and SECRET not in " ".join(args)
    assert lk.decode_secret(stdin) == SECRET.encode() and r["mountpoint"].endswith(INNER_UUID)


def test_unlock_api_reads_the_key_file_as_the_caller_and_sends_bytes(api, monkeypatch, tmp_path):
    kf = tmp_path / "k"; kf.write_bytes(b"\x01\x02\x03raw")
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp)
    tc.luks_unlock("/dev/sdb1", keyfile=str(kf))
    args, stdin = fp.calls[0]
    assert str(kf) not in " ".join(args) and lk.decode_secret(stdin) == b"\x01\x02\x03raw" and args[2] == "rw"


def test_unlock_api_rejects_bad_requests_before_any_privileged_call(api, monkeypatch, tmp_path):
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp)
    for kw in ({}, {"passphrase": "x", "keyfile": str(tmp_path / "nope")}):
        with pytest.raises(vs.StorageError):
            tc.luks_unlock(BOX_UUID, **kw)
    with pytest.raises(vs.StorageError, match="No connected volume"):
        tc.luks_unlock("nope", passphrase="x")
    assert fp.calls == []
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: vols(lsblk_tree(unlocked=True)))
    with pytest.raises(vs.StorageError, match="already unlocked"):
        tc.luks_unlock(BOX_UUID, passphrase="x")
    plain = vols([{"name": "sdc1", "path": "/dev/sdc1", "type": "part", "fstype": "ext4", "uuid": "AAAA-1111", "size": 1, "maj:min": "8:33"}])
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: plain)
    with pytest.raises(vs.StorageError, match="not a LUKS"):
        tc.luks_unlock("AAAA-1111", passphrase="x")
    assert fp.calls == []


def test_helper_errors_surface_without_the_passphrase(api, monkeypatch):
    monkeypatch.setattr(tc, "priv", FakePriv("Wrong passphrase or key file. Nothing was changed.", rc=2))
    with pytest.raises(vs.StorageError, match="Wrong passphrase") as e:
        tc.luks_unlock(BOX_UUID, passphrase=SECRET)
    assert SECRET not in str(e.value)


def test_lock_api_accepts_the_container_or_the_volume_inside(monkeypatch):
    t = vols(lsblk_tree(unlocked=True))
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: t)
    monkeypatch.setattr(tc, "link_destinations", lambda home=None: None)
    fp = FakePriv({"locked": True, "unmounted": ["/mnt/victor-vol/x"]}); monkeypatch.setattr(tc, "priv", fp)
    tc.luks_lock(BOX_UUID); tc.luks_lock(INNER_UUID)
    assert [c[0] for c in fp.calls] == [["luks-lock", BOX_UUID]] * 2
    plain = vols([{"name": "sdc1", "path": "/dev/sdc1", "type": "part", "fstype": "ext4", "uuid": "AAAA-1111", "size": 1, "maj:min": "8:33"}])
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: plain)
    with pytest.raises(vs.StorageError, match="not on an encrypted drive"):
        tc.luks_lock("AAAA-1111")


@pytest.fixture
def cli():
    loader = importlib.machinery.SourceFileLoader("victor_storage_cli", os.path.join(ROOT, "airootfs", "usr", "local", "bin", "victor-storage"))
    spec = importlib.util.spec_from_loader("victor_storage_cli", loader)
    m = importlib.util.module_from_spec(spec); loader.exec_module(m)
    return m


def run_cli(cli, monkeypatch, argv, stdin_text=None, tty=False):
    monkeypatch.setattr(sys, "argv", ["victor-storage"] + argv)
    if stdin_text is not None:
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin_text))
    if tty:
        monkeypatch.setattr(sys.stdin, "isatty", lambda: True, raising=False)
    cli.main()


def test_cli_unlock_reads_the_passphrase_from_stdin_and_prints_next_steps(cli, api, monkeypatch, capsys):
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp)
    run_cli(cli, monkeypatch, ["unlock", BOX_UUID, "--passphrase-stdin"], SECRET + "\n")
    out = capsys.readouterr().out
    assert "Unlocked (LUKS2)" in out and f"victor-storage use models {INNER_UUID}" in out and SECRET not in out
    assert lk.decode_secret(fp.calls[0][1]) == SECRET.encode()                              # trailing newline stripped, nothing else


def test_cli_unlock_prompts_without_echo_on_a_terminal(cli, api, monkeypatch, capsys):
    import getpass
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp)
    monkeypatch.setattr(getpass, "getpass", lambda prompt="": SECRET)
    run_cli(cli, monkeypatch, ["unlock", BOX_UUID, "--read-only"], "", tty=True)
    assert fp.calls[0][0][2] == "ro"


def test_cli_unlock_has_no_passphrase_argument_and_refuses_a_bare_pipe(cli, api, monkeypatch):
    assert "--passphrase " not in open(os.path.join(ROOT, "airootfs/usr/local/bin/victor-storage")).read()
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp)
    with pytest.raises(SystemExit):
        run_cli(cli, monkeypatch, ["unlock", BOX_UUID, "--passphrase", SECRET])         # argparse rejects it: the secret can never be an argument
    with pytest.raises(SystemExit):
        run_cli(cli, monkeypatch, ["unlock", BOX_UUID], "piped but no flag\n")
    assert fp.calls == []


def test_cli_list_and_lock(cli, monkeypatch, capsys):
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: vols(lsblk_tree()))
    run_cli(cli, monkeypatch, ["list"])
    assert "LOCKED (encrypted; victor-storage unlock)" in capsys.readouterr().out
    t = vols(lsblk_tree(unlocked=True))
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: t)
    monkeypatch.setattr(tc, "link_destinations", lambda home=None: None)
    run_cli(cli, monkeypatch, ["list"])
    out = capsys.readouterr().out
    assert "UNLOCKED (use the volume inside)" in out and "encrypted (unlocked)" in out
    fp = FakePriv({"locked": True, "unmounted": ["/mnt/victor-vol/x"]}); monkeypatch.setattr(tc, "priv", fp)
    run_cli(cli, monkeypatch, ["lock", BOX_UUID])
    assert "Locked." in capsys.readouterr().out and fp.calls[0][0] == ["luks-lock", BOX_UUID]


def test_control_center_routes(monkeypatch):
    import cc_ext
    cc_ext.load()
    assert {("GET", "/api/luks/state"), ("POST", "/api/luks/unlock"), ("POST", "/api/luks/lock")} <= set(cc_ext.ROUTES)
    from cc_ext import luks as ext
    t = vols(lsblk_tree(unlocked=True))
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: t)
    st, body = ext.state(None, {})
    (d,) = body["drives"]
    assert st == 200 and d["unlocked"] and d["ours"] and d["inner"]["uuid"] == INNER_UUID
    monkeypatch.setattr(tc, "volume_snapshot", lambda max_age=2.0: vols(lsblk_tree()))
    fp = FakePriv(UNLOCK_REPLY); monkeypatch.setattr(tc, "priv", fp); monkeypatch.setattr(tc, "link_destinations", lambda home=None: None)
    st, body = ext.unlock(None, {"uuid": BOX_UUID, "passphrase": SECRET, "readonly": True})
    assert st == 200 and body["ok"] and SECRET not in json.dumps(body) and fp.calls[0][0] == ["luks-unlock", BOX_UUID, "ro"]
    st, body = ext.unlock(None, {"uuid": BOX_UUID})
    assert st == 400 and "passphrase" in body["error"].lower()
    st, body = ext.unlock(None, {"uuid": BOX_UUID, "passphrase": "x", "keyfile": "/etc/passwd"})
    assert st == 400 and len(fp.calls) == 1
    st, body = ext.unlock(None, {"uuid": "nope", "passphrase": "x"})
    assert st == 400


def test_control_center_screen_is_dark_neon_english_and_never_stores_the_passphrase():
    html = open(os.path.join(LIB, "web", "ext", "luks.html")).read()
    js = open(os.path.join(LIB, "web", "ext", "luks.js")).read()
    assert 'type="password"' in html and 'autocomplete="off"' in html and "background" not in html
    assert not re.search(r"localStorage|sessionStorage|console\.|\?passphrase|fetch\(", js)
    assert js.index('$("lxPass").value=""') < js.index('api("/api/luks/unlock"')                # cleared before the request is even sent
    assert not re.search(r"[^\x00-\x7f]", html.replace("·", "").replace("●", "")) and not re.search(r"[^\x00-\x7f]", js.replace("·", "").replace("●", ""))


# ------------------------------------------------------------------------------ packaging: cryptsetup + shutdown
def test_cryptsetup_is_in_every_edition_package_list():
    assert re.search(r"^cryptsetup$", open(os.path.join(ROOT, "packages.x86_64.jinja2")).read(), re.M)
    assert re.search(r"^cryptsetup$", open(os.path.join(ROOT, "debian-edition/config/package-lists/10-base.list.chroot")).read(), re.M)
    assert re.search(r"^cryptsetup$", open(os.path.join(ROOT, "pi-edition/profiles/common.list")).read(), re.M)


@pytest.mark.parametrize("unit", ["airootfs/etc/systemd/system/victor-luks-close.service",
                                  "debian-edition/config/includes.chroot_after_packages/etc/systemd/system/victor-luks-close.service"])
def test_shutdown_unit_closes_unlocked_drives_before_filesystems_go_away(unit):
    t = open(os.path.join(ROOT, unit)).read()
    assert re.search(r"^ExecStop=-/usr/local/lib/victorlinux/victor-priv luks-close-all$", t, re.M)
    assert "RemainAfterExit=yes" in t and "After=local-fs.target" in t and "WantedBy=multi-user.target" in t


def test_shutdown_unit_is_enabled_in_every_edition():
    assert "systemctl enable victor-luks-close.service" in open(os.path.join(ROOT, "airootfs/root/customize_airootfs.sh.jinja2")).read()
    assert "victor-luks-close.service" in open(os.path.join(ROOT, "debian-edition/config/hooks/live/0200-victor-config.hook.chroot")).read()
    assert "victor-luks-close.service" in open(os.path.join(ROOT, "pi-edition/hooks/10-pi-config.sh")).read()


def test_debian_build_ships_the_shared_module():
    assert "airootfs/usr/local/lib/victorlinux/luksunlock.py" in open(os.path.join(ROOT, "debian-edition/build.sh")).read()
