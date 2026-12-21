"""Arch ISO manifest git.dirty must describe the source checkout, not build writes."""
import json
import os
import subprocess
import sys

import pytest

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
HELPER = os.path.join(ROOT, "scripts", "git_build_state.py")
BUILD_INNER = os.path.join(ROOT, "scripts", "build-inner.sh")

MANIFEST_GIT_KEYS = ("commit", "dirty", "branch")
MANIFEST_TOP_KEYS = (
    "built_utc",
    "profile",
    "iso",
    "iso_bytes",
    "iso_sha256",
    "git",
    "pins",
    "llama_cpp_commit",
    "nvidia_pstated_sha256",
    "llama_ui_bundle_sha256",
    "gpu_stack_packages",
    "package_count",
    "build_env",
    "network",
)


def git(cwd, *args):
    return subprocess.check_output(["git", *args], cwd=cwd, text=True).strip()


def capture(cwd):
    out = subprocess.check_output([sys.executable, HELPER, cwd], text=True)
    state = json.loads(out)
    assert tuple(state) == MANIFEST_GIT_KEYS
    assert isinstance(state["dirty"], bool)
    return state


def init_repo(path):
    path.mkdir()
    git(path, "init")
    git(path, "config", "user.email", "manifest-test@example.invalid")
    git(path, "config", "user.name", "Manifest Test")
    tracked = path / "tracked.txt"
    tracked.write_text("clean\n")
    gitignore = path / ".gitignore"
    gitignore.write_text("out/\nairootfs/root/sources/\nprofiledef.sh\n")
    git(path, "add", "tracked.txt", ".gitignore")
    git(path, "commit", "-m", "clean checkout")
    return path


def apply_arch_build_writes(repo):
    """Reproduce the in-tree writes the Arch ISO build performs after checkout."""
    (repo / "profiledef.sh").write_text("install_dir=victorlinux\n")
    sources = repo / "airootfs" / "root" / "sources"
    sources.mkdir(parents=True)
    (sources / "llama.cpp.rev").write_text("abc\n")
    fleet_bin = repo / "airootfs" / "usr" / "local" / "bin"
    fleet_bin.mkdir(parents=True)
    (fleet_bin / "victor-fleet").write_text("#!/bin/sh\n")
    fleet_lib = repo / "airootfs" / "usr" / "local" / "lib" / "victorfleet"
    fleet_lib.mkdir(parents=True)
    (fleet_lib / "cli.py").write_text("# fleet copy\n")
    out = repo / "out"
    out.mkdir()
    (out / "victorlinux.iso").write_bytes(b"iso")


def manifest_from_state(state):
    """Keep the published manifest git object and top-level keys schema-compatible."""
    manifest = {key: None for key in MANIFEST_TOP_KEYS}
    manifest["git"] = {
        "commit": state.get("commit"),
        "dirty": bool(state.get("dirty")),
        "branch": state.get("branch"),
    }
    return manifest


def test_clean_checkout_reports_dirty_false(tmp_path):
    repo = init_repo(tmp_path / "clean")
    state = capture(repo)
    assert state["dirty"] is False
    assert state["commit"] == git(repo, "rev-parse", "HEAD")
    assert state["branch"] == git(repo, "rev-parse", "--abbrev-ref", "HEAD")


def test_modified_tracked_file_reports_dirty_true(tmp_path):
    repo = init_repo(tmp_path / "modified")
    (repo / "tracked.txt").write_text("local edit\n")
    assert capture(repo)["dirty"] is True


def test_untracked_file_reports_dirty_true(tmp_path):
    repo = init_repo(tmp_path / "untracked")
    (repo / "notes.txt").write_text("owner note\n")
    assert capture(repo)["dirty"] is True


def test_ignored_prepare_sources_and_out_do_not_dirty_clean_checkout(tmp_path):
    repo = init_repo(tmp_path / "ignored")
    sources = repo / "airootfs" / "root" / "sources"
    sources.mkdir(parents=True)
    (sources / "llama.cpp.rev").write_text("abc\n")
    out = repo / "out"
    out.mkdir()
    (out / "build.log").write_text("ok\n")
    (repo / "profiledef.sh").write_text("rendered\n")
    assert capture(repo)["dirty"] is False


def test_clean_checkout_stays_clean_after_arch_build_writes_if_captured_first(tmp_path):
    repo = init_repo(tmp_path / "ci")
    before = capture(repo)
    apply_arch_build_writes(repo)
    after_porcelain = git(repo, "status", "--porcelain")
    after = capture(repo)

    assert before["dirty"] is False
    # fleet/install.sh copies are untracked and not ignored, so a late status is dirty.
    assert after_porcelain
    assert after["dirty"] is True
    assert before["commit"] == after["commit"]


def test_dirty_checkout_stays_dirty_when_captured_before_build_writes(tmp_path):
    repo = init_repo(tmp_path / "dirty-build")
    (repo / "tracked.txt").write_text("owner edit\n")
    before = capture(repo)
    apply_arch_build_writes(repo)
    assert before["dirty"] is True
    assert capture(repo)["dirty"] is True


def test_manifest_git_object_stays_schema_compatible(tmp_path):
    repo = init_repo(tmp_path / "schema")
    manifest = manifest_from_state(capture(repo))
    assert tuple(manifest) == MANIFEST_TOP_KEYS
    assert tuple(manifest["git"]) == MANIFEST_GIT_KEYS
    assert manifest["git"]["dirty"] is False
    encoded = json.dumps(manifest)
    decoded = json.loads(encoded)
    assert decoded["git"]["dirty"] is False
    assert set(decoded["git"]) == set(MANIFEST_GIT_KEYS)


def test_build_inner_captures_git_state_before_tree_mutations():
    src = open(BUILD_INNER).read()
    helper_at = src.index("scripts/git_build_state.py")
    configure_at = src.index(".ci/configure.py")
    fleet_at = src.index("fleet/install.sh airootfs")
    manifest_at = src.index("manifest-{stamp}.json")
    late_status = 'git", "status", "--porcelain"'

    assert helper_at < configure_at < fleet_at < manifest_at
    assert late_status not in src
    assert "git_state_json" in src
    assert '"dirty": bool(git_state.get("dirty"))' in src
    for key in MANIFEST_GIT_KEYS:
        assert f'"{key}"' in src


@pytest.mark.parametrize("kind", ["clean", "modified"])
def test_helper_cli_matches_git_status_on_temp_repo(tmp_path, kind):
    repo = init_repo(tmp_path / kind)
    if kind == "modified":
        (repo / "tracked.txt").write_text("changed\n")
    state = capture(repo)
    porcelain = subprocess.check_output(["git", "status", "--porcelain"], cwd=repo, text=True)
    assert state["dirty"] is bool(porcelain.strip())
