"""Real local Git workspace tests (no provider accounts or network)."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet.dev_workspace import checkpoint, prepare, WorkspaceError


def git(path, *args):
    return subprocess.check_output(["/usr/bin/git", "-C", str(path), *args],
                                   stderr=subprocess.DEVNULL, text=True).strip()


class DevelopmentWorkspaceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.repo = self.base / "source"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "config", "user.name", "Fixture")
        git(self.repo, "config", "user.email", "fixture@example.invalid")
        (self.repo / "app.txt").write_text("original\n")
        git(self.repo, "add", "app.txt")
        git(self.repo, "commit", "-qm", "initial")
        self.commit = git(self.repo, "rev-parse", "HEAD")
        self.root = self.base / "workspaces"

    def test_independent_attempts_and_pinned_base(self):
        first = prepare(self.root, self.repo, self.commit, "task-one")
        second = prepare(self.root, self.repo, self.commit, "task-one")
        a, b = Path(first["checkout"]), Path(second["checkout"])
        self.assertNotEqual(a, b)
        self.assertEqual(git(a, "rev-parse", "HEAD"), self.commit)
        self.assertEqual(git(a, "branch", "--show-current"), "victor-task/task-one")
        self.assertEqual(git(a, "remote"), "")
        self.assertEqual(git(a, "config", "--local", "core.hooksPath"), "/dev/null")
        self.assertEqual(git(a, "config", "--local", "protocol.allow"), "never")
        self.assertTrue((a / ".git").is_dir())
        self.assertFalse((a / ".git/objects/info/alternates").exists())
        (a / "app.txt").write_text("changed\n")
        git(a, "add", "app.txt")
        git(a, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
            "commit", "-qm", "change")
        self.assertEqual(git(b, "rev-parse", "HEAD"), self.commit)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), self.commit)
        self.assertEqual((b / "app.txt").read_text(), "original\n")
        self.assertEqual((self.repo / "app.txt").read_text(), "original\n")
        self.assertEqual(json.loads((a.parent / "workspace.json").read_text()), first)
        self.assertFalse(first["agent_started"])

    def test_checkpoint_round_trip_tracks_staged_and_unstaged_without_source_changes(self):
        first = prepare(self.root, self.repo, self.commit, "work")
        checkout = Path(first["checkout"])
        self.assertEqual(checkpoint(checkout.parent)["status"], "no_tracked_changes")
        binary = checkout / "binary.dat"
        binary.write_bytes(b"\x00\x01\xff")
        git(checkout, "add", "binary.dat")
        (checkout / "app.txt").write_text("changed\n")
        (checkout / "private.txt").write_text("skip untracked content")
        before = git(checkout, "status", "--porcelain")
        result = checkpoint(checkout.parent)
        patch_file = Path(result["patch"])
        self.assertEqual(result["base_commit"], self.commit)
        self.assertEqual(result["bytes"], patch_file.stat().st_size)
        self.assertNotIn(b"private.txt", patch_file.read_bytes())
        self.assertEqual(git(checkout, "status", "--porcelain"), before)
        self.assertEqual((self.repo / "app.txt").read_text(), "original\n")

        other = Path(prepare(self.root, self.repo, self.commit, "restore")["checkout"])
        git(other, "apply", "--check", str(patch_file))
        git(other, "apply", str(patch_file))
        self.assertEqual((other / "app.txt").read_text(), "changed\n")
        self.assertEqual((other / "binary.dat").read_bytes(), binary.read_bytes())

    def test_checkpoint_rejects_symlink_or_oversized_output(self):
        checkout = Path(prepare(self.root, self.repo, self.commit, "work")["checkout"])
        link = self.base / "attempt-link"
        link.symlink_to(checkout.parent)
        with self.assertRaises(WorkspaceError):
            checkpoint(link)
        (checkout / "app.txt").write_text("changed\n")
        with patch("victorfleet.dev_workspace.MAX_PATCH_BYTES", 16):
            with self.assertRaisesRegex(WorkspaceError, "size limit"):
                checkpoint(checkout.parent)
        self.assertEqual(list(checkout.parent.glob("checkpoint-*")), [])

    def test_reject_unpinned_commit_invalid_task_and_cleanup(self):
        for commit, task in (("HEAD", "task"), (self.commit, "../escape"),
                             (self.commit, "A"), ("0" * 40, "missing")):
            with self.assertRaises(WorkspaceError):
                prepare(self.root, self.repo, commit, task)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_private_root_and_overlapping_source(self):
        self.root.mkdir(mode=0o755)
        self.root.chmod(0o755)
        with self.assertRaises(WorkspaceError):
            prepare(self.root, self.repo, self.commit, "task")
        self.root.chmod(0o700)
        link = self.base / "link"
        link.symlink_to(self.root)
        with self.assertRaises(WorkspaceError):
            prepare(link, self.repo, self.commit, "task")
        with self.assertRaises(WorkspaceError):
            prepare(self.repo / "inside", self.repo, self.commit, "task")
        self.assertFalse((self.repo / "inside").exists())

    def test_inherited_git_environment_is_not_used(self):
        marker = self.base / "hook-fired"
        hooks = self.base / "hooks"
        hooks.mkdir()
        hook = hooks / "post-checkout"
        hook.write_text("#!/bin/sh\ntouch '" + str(marker) + "'\n")
        hook.chmod(0o700)
        with patch.dict(os.environ, {"GIT_DIR": "/nonexistent", "GIT_CONFIG_COUNT": "1",
                                     "GIT_CONFIG_KEY_0": "core.hooksPath",
                                     "GIT_CONFIG_VALUE_0": str(hooks)}):
            record = prepare(self.root, self.repo, self.commit, "clean-env")
        self.assertEqual(git(Path(record["checkout"]), "rev-parse", "HEAD"), self.commit)
        self.assertFalse(marker.exists())


if __name__ == "__main__":
    unittest.main()
