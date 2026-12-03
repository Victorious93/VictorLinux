"""The mesh root helper writes inside a folder the unprivileged user owns: it must never follow a planted symlink."""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "airootfs/usr/local/lib/victorlinux"))

import safefs  # noqa: E402
import victormesh as vm  # noqa: E402
from test_victor_mesh import load_priv  # noqa: E402


def test_open_path_refuses_symlink_in_the_middle(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    fd = safefs.open_path(str(tmp_path / "real"))
    os.close(fd)
    with pytest.raises(safefs.UnsafePath):
        safefs.open_path(str(tmp_path / "link" / "x"), create=True)
    assert not (tmp_path / "real" / "x").exists()


def test_open_path_creates_missing_components_with_mode(tmp_path):
    fd = safefs.open_path(str(tmp_path / "a" / "b"), create=True)
    os.close(fd)
    assert (tmp_path / "a" / "b").is_dir() and oct((tmp_path / "a" / "b").stat().st_mode & 0o777) == "0o700"
    with pytest.raises(safefs.UnsafePath):
        safefs.open_path("relative/path")


def test_mesh_write_does_not_follow_a_planted_file_link(tmp_path):
    victim = tmp_path / "victim"
    victim.write_text("keep")
    d = tmp_path / "state"
    d.mkdir()
    (d / "settings.json").symlink_to(victim)
    vm._write(str(d / "settings.json"), '{"x": 1}')
    assert victim.read_text() == "keep"
    assert (d / "settings.json").read_text() == '{"x": 1}' and not (d / "settings.json").is_symlink()


def test_mesh_write_refuses_a_symlinked_state_folder(tmp_path):
    target = tmp_path / "etc"
    target.mkdir()
    (tmp_path / "state").symlink_to(target)
    with pytest.raises(OSError):
        vm._write(str(tmp_path / "state" / "settings.json"), "{}")
    assert list(target.iterdir()) == []


def test_ensure_dirs_refuses_symlinked_folders_and_does_not_chmod_the_target(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    target = tmp_path / "target"
    target.mkdir(mode=0o755)
    os.chmod(target, 0o755)
    state = tmp_path / "state"
    state.symlink_to(target)
    p = {"dir": str(state), "share_dir": str(state / "share"), "received": str(state / "received")}
    with pytest.raises(SystemExit):
        mod.ensure_dirs(p)
    assert oct(target.stat().st_mode & 0o777) == "0o755" and list(target.iterdir()) == []


def test_ensure_dirs_refuses_a_symlinked_share_folder(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    target = tmp_path / "target"
    target.mkdir(mode=0o755)
    state = tmp_path / "state"
    state.mkdir()
    (state / "share").symlink_to(target)
    p = {"dir": str(state), "share_dir": str(state / "share"), "received": str(state / "received")}
    with pytest.raises(SystemExit):
        mod.ensure_dirs(p)
    assert oct(target.stat().st_mode & 0o777) == "0o755"


def test_ensure_dirs_happy_path(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    monkeypatch.setenv("VICTOR_MESH_DIR", str(tmp_path / "s"))
    p = vm.paths()
    mod.ensure_dirs(p)
    for d in (p["dir"], p["share_dir"], p["received"], p["state_store_dir"], os.path.dirname(p["state"])):
        assert os.path.isdir(d) and oct(os.stat(d).st_mode & 0o777) == "0o700"


def test_mesh_files_are_identical_across_editions():
    deb = ROOT / "debian-edition/config/includes.chroot_after_packages/usr/local/lib/victorlinux"
    arch = ROOT / "airootfs/usr/local/lib/victorlinux"
    for name, other in (("victormesh.py", "victormesh.py"), ("victor-mesh-priv", "victor-mesh-priv"),
                        ("safefs.py", "victorlib/safefs.py")):
        assert (arch / name).read_bytes() == (deb / other).read_bytes(), name


def test_read_file_bytes_refuses_a_symlink(tmp_path):
    target = tmp_path / "victim"
    target.write_bytes(b"secret")
    d = tmp_path / "d"
    d.mkdir()
    (d / "state").symlink_to(target)
    dfd = safefs.open_dir(str(d))
    try:
        with pytest.raises(safefs.UnsafePath):
            safefs.read_file_bytes(dfd, "state")
    finally:
        os.close(dfd)
    assert target.read_bytes() == b"secret"


def test_persist_restore_round_trip_and_legacy_migration(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    monkeypatch.setenv("VICTOR_MESH_DIR", str(tmp_path / "mesh"))
    p = vm.paths()
    mod.ensure_dirs(p)
    # pre-F-12 layout: identity file in the victor-owned mesh folder
    legacy = Path(p["legacy_state"])
    legacy.write_bytes(b"\x00legacy-identity\xff")
    assert mod.restore_state(p) is True
    assert Path(p["state"]).read_bytes() == b"\x00legacy-identity\xff"
    assert Path(p["state_store"]).read_bytes() == b"\x00legacy-identity\xff"
    assert not legacy.exists()
    # a later live update is copied back to the store
    Path(p["state"]).write_bytes(b"live-update")
    assert mod.persist_state(p) is True
    assert Path(p["state_store"]).read_bytes() == b"live-update"


def test_restore_refuses_a_planted_store_symlink(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    monkeypatch.setenv("VICTOR_MESH_DIR", str(tmp_path / "mesh"))
    p = vm.paths()
    mod.ensure_dirs(p)
    victim = tmp_path / "victim"
    victim.write_bytes(b"do-not-copy")
    Path(p["state_store"]).unlink(missing_ok=True)
    Path(p["state_store"]).symlink_to(victim)
    assert mod.restore_state(p) is False
    assert not Path(p["state"]).exists()
    assert victim.read_bytes() == b"do-not-copy"


def test_persist_replaces_a_planted_store_symlink(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    monkeypatch.setenv("VICTOR_MESH_DIR", str(tmp_path / "mesh"))
    p = vm.paths()
    mod.ensure_dirs(p)
    Path(os.path.dirname(p["state"])).mkdir(parents=True, exist_ok=True)
    Path(p["state"]).write_bytes(b"identity")
    victim = tmp_path / "victim"
    victim.write_bytes(b"keep")
    Path(p["state_store"]).unlink(missing_ok=True)
    Path(p["state_store"]).symlink_to(victim)
    assert mod.persist_state(p) is True
    assert victim.read_bytes() == b"keep"
    assert Path(p["state_store"]).is_file() and not Path(p["state_store"]).is_symlink()
    assert Path(p["state_store"]).read_bytes() == b"identity"


def test_ensure_dirs_refuses_a_symlinked_store_folder(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    monkeypatch.setenv("VICTOR_MESH_DIR", str(tmp_path / "mesh"))
    p = vm.paths()
    Path(p["dir"]).mkdir(parents=True)
    target = tmp_path / "target"
    target.mkdir(mode=0o755)
    os.chmod(target, 0o755)
    Path(p["state_store_dir"]).symlink_to(target)
    with pytest.raises(SystemExit):
        mod.ensure_dirs(p)
    assert oct(target.stat().st_mode & 0o777) == "0o755" and list(target.iterdir()) == []


def test_clear_identity_removes_live_store_and_legacy(tmp_path, monkeypatch):
    mod = load_priv()
    monkeypatch.setattr(mod, "owner_ids", lambda: (os.getuid(), os.getgid(), str(tmp_path)))
    monkeypatch.setenv("VICTOR_MESH_DIR", str(tmp_path / "mesh"))
    p = vm.paths()
    mod.ensure_dirs(p)
    Path(p["state"]).write_bytes(b"live")
    Path(p["state_store"]).write_bytes(b"store")
    Path(p["legacy_state"]).write_bytes(b"old")
    mod.clear_identity(p)
    assert not Path(p["state"]).exists()
    assert not Path(p["state_store"]).exists()
    assert not Path(p["legacy_state"]).exists()
