"""Installed-preview backup/verify/restore checks. Stdlib unittest only."""
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / "installer-preview" / "victor-installed-backup"
SCHEMA = "victorlinux_installed_backup_v1"


def run_cli(*args):
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        text=True,
        capture_output=True,
        timeout=30,
    )


def write_file(path, data, mode=0o600):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    os.chmod(path, mode)


def populate_source(root):
    root = Path(root)
    write_file(root / "etc/victorlinux/installed-preview", "experimental\n")
    write_file(root / "home/victor/.config/victorlinux/ui.json", '{"theme":"dark"}\n')
    write_file(root / "home/victor/projects/demo/README", "project notes\n")
    write_file(root / "var/lib/victorlinux/installed-data/settings/llama.json", '{"ctx":2048}\n')
    write_file(root / "var/lib/victorlinux/installed-data/models/tiny.json", '{"name":"tiny"}\n')
    write_file(root / "var/lib/victorlinux/installed-data/models/tiny.gguf", b"GGUF-WEIGHTS")
    write_file(root / "var/lib/victorlinux/installed-data/secrets/api.key", "SECRET-API-KEY\n")
    write_file(root / "etc/victorlinux/service.key", "STANDALONE-KEY\n")
    write_file(root / "var/lib/victorlinux/installed-data/tls.pem", "-----BEGIN KEY-----\n")
    write_file(root / "home/victor/.config/victorlinux/host-approval.json", '{"approved":true}\n')
    write_file(root / "home/victor/.ssh/id_ed25519", "PRIVATE-KEY-MATERIAL\n")
    write_file(root / "home/victor/projects/tokens.json", "tok_live_example\n")
    write_file(root / "home/victor/projects/credentials.txt", "user:password\n")
    return root


def snapshot_tree(root):
    root = Path(root)
    out = {}
    if not root.exists():
        return out
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for name in filenames:
            path = Path(dirpath) / name
            rel = str(path.relative_to(root))
            if path.is_symlink():
                out[rel] = ("symlink", os.readlink(path))
            else:
                out[rel] = ("file", path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
        for name in dirnames:
            path = Path(dirpath) / name
            rel = str(path.relative_to(root))
            if path.is_symlink():
                out[rel] = ("symlink", os.readlink(path))
    return out


class InstalledBackupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.source = populate_source(self.base / "source")
        self.dest = self.base / "backup"
        self.target = self.base / "restore-target"
        self.target.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def backup(self, dest=None, extra=()):
        dest = self.dest if dest is None else dest
        result = run_cli(
            "backup", "--source-root", str(self.source), "--dest", str(dest), "--json", *extra
        )
        return result

    def test_backup_manifest_schema_and_verify_success(self):
        created = self.backup()
        self.assertEqual(created.returncode, 0, created.stderr + created.stdout)
        payload = json.loads(created.stdout)
        self.assertTrue(payload["ok"])
        manifest = json.loads((self.dest / "manifest.json").read_text())
        self.assertEqual(manifest["schema"], SCHEMA)
        self.assertEqual(manifest["version"], 1)
        self.assertTrue(manifest["created"].endswith("Z"))
        self.assertIn("source", manifest)
        self.assertGreaterEqual(manifest["source"]["file_count"], 4)
        paths = {item["path"] for item in manifest["files"]}
        self.assertIn("etc/victorlinux/installed-preview", paths)
        self.assertIn("home/victor/.config/victorlinux/ui.json", paths)
        self.assertIn("home/victor/projects/demo/README", paths)
        self.assertIn("var/lib/victorlinux/installed-data/settings/llama.json", paths)
        self.assertIn("var/lib/victorlinux/installed-data/models/tiny.json", paths)
        self.assertNotIn("var/lib/victorlinux/installed-data/models/tiny.gguf", paths)
        for item in manifest["files"]:
            blob = (self.dest / "files" / item["path"]).read_bytes()
            self.assertEqual(item["size"], len(blob))
            self.assertEqual(item["sha256"], hashlib.sha256(blob).hexdigest())
        self.assertTrue((self.dest / "SHA256SUMS").is_file())
        verified = run_cli("verify", "--backup", str(self.dest), "--json")
        self.assertEqual(verified.returncode, 0, verified.stderr + verified.stdout)
        self.assertTrue(json.loads(verified.stdout)["ok"])

    def test_include_models_copies_weights(self):
        created = self.backup(extra=("--include-models",))
        self.assertEqual(created.returncode, 0, created.stderr + created.stdout)
        copied = self.dest / "files/var/lib/victorlinux/installed-data/models/tiny.gguf"
        self.assertEqual(copied.read_bytes(), b"GGUF-WEIGHTS")

    def test_secret_and_key_exclusion_by_default(self):
        created = self.backup()
        self.assertEqual(created.returncode, 0, created.stderr + created.stdout)
        payload_root = self.dest / "files"
        forbidden = [
            "var/lib/victorlinux/installed-data/secrets/api.key",
            "etc/victorlinux/service.key",
            "var/lib/victorlinux/installed-data/tls.pem",
            "home/victor/.config/victorlinux/host-approval.json",
            "home/victor/.ssh/id_ed25519",
            "home/victor/projects/tokens.json",
            "home/victor/projects/credentials.txt",
        ]
        for rel in forbidden:
            self.assertFalse((payload_root / rel).exists(), rel)
        manifest = json.loads((self.dest / "manifest.json").read_text())
        listed = {item["path"] for item in manifest["files"]}
        for rel in forbidden:
            self.assertNotIn(rel, listed)
        excluded = manifest["excluded"]
        self.assertFalse(excluded["secrets_exported"])
        self.assertGreaterEqual(excluded["total"], 7)
        self.assertGreaterEqual(excluded["counts"]["secrets_dir"], 1)
        self.assertGreaterEqual(excluded["counts"]["key_files"], 1)
        self.assertGreaterEqual(excluded["counts"]["pem_files"], 1)
        self.assertGreaterEqual(excluded["counts"]["host_approval"], 1)
        self.assertGreaterEqual(excluded["counts"]["ssh"], 1)
        dumped = json.dumps(manifest)
        self.assertNotIn("SECRET-API-KEY", dumped)
        self.assertNotIn("PRIVATE-KEY-MATERIAL", dumped)
        self.assertNotIn("tok_live_example", dumped)

    def test_tamper_byte_fails_verify_and_restore_without_writing_target(self):
        self.assertEqual(self.backup().returncode, 0)
        target_file = self.dest / "files/home/victor/projects/demo/README"
        data = bytearray(target_file.read_bytes())
        data[0] = data[0] ^ 0x01
        target_file.write_bytes(bytes(data))
        before = snapshot_tree(self.target)
        verified = run_cli("verify", "--backup", str(self.dest), "--json")
        self.assertNotEqual(verified.returncode, 0)
        restored = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", str(self.target), "--json"
        )
        self.assertNotEqual(restored.returncode, 0)
        self.assertEqual(snapshot_tree(self.target), before)
        self.assertEqual(list(self.target.iterdir()), [])

    def test_removed_file_fails_verify_and_restore_without_writing_target(self):
        self.assertEqual(self.backup().returncode, 0)
        (self.dest / "files/etc/victorlinux/installed-preview").unlink()
        before = snapshot_tree(self.target)
        verified = run_cli("verify", "--backup", str(self.dest))
        self.assertNotEqual(verified.returncode, 0)
        restored = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target))
        self.assertNotEqual(restored.returncode, 0)
        self.assertEqual(snapshot_tree(self.target), before)

    def test_restore_round_trip_preserves_bytes(self):
        self.assertEqual(self.backup().returncode, 0)
        restored = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", str(self.target), "--json"
        )
        self.assertEqual(restored.returncode, 0, restored.stderr + restored.stdout)
        expected = {
            "etc/victorlinux/installed-preview": b"experimental\n",
            "home/victor/.config/victorlinux/ui.json": b'{"theme":"dark"}\n',
            "home/victor/projects/demo/README": b"project notes\n",
            "var/lib/victorlinux/installed-data/settings/llama.json": b'{"ctx":2048}\n',
            "var/lib/victorlinux/installed-data/models/tiny.json": b'{"name":"tiny"}\n',
        }
        for rel, blob in expected.items():
            self.assertEqual((self.target / rel).read_bytes(), blob)
            self.assertEqual((self.source / rel).read_bytes(), blob)
        self.assertFalse((self.target / "var/lib/victorlinux/installed-data/models/tiny.gguf").exists())
        self.assertFalse((self.target / "home/victor/.ssh/id_ed25519").exists())

    def test_restore_refuses_overwrite_without_force_and_dry_run_force_is_noop(self):
        self.assertEqual(self.backup().returncode, 0)
        first = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target))
        self.assertEqual(first.returncode, 0, first.stderr + first.stdout)
        marker = self.target / "home/victor/projects/demo/README"
        marker.write_bytes(b"owner changed this\n")
        refused = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", str(self.target), "--json"
        )
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(marker.read_bytes(), b"owner changed this\n")
        before = snapshot_tree(self.target)
        dry = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", str(self.target),
            "--force", "--dry-run", "--json",
        )
        self.assertEqual(dry.returncode, 0, dry.stderr + dry.stdout)
        dry_payload = json.loads(dry.stdout)
        self.assertTrue(dry_payload["dry_run"])
        self.assertIn("home/victor/projects/demo/README", dry_payload["overwrites"])
        self.assertEqual(snapshot_tree(self.target), before)
        forced = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", str(self.target), "--force"
        )
        self.assertEqual(forced.returncode, 0, forced.stderr + forced.stdout)
        self.assertEqual(marker.read_bytes(), b"project notes\n")

    def test_backup_dry_run_makes_zero_disk_changes(self):
        before_parent = snapshot_tree(self.base)
        result = self.backup(extra=("--dry-run",))
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertTrue(json.loads(result.stdout)["dry_run"])
        self.assertFalse(self.dest.exists())
        self.assertEqual(snapshot_tree(self.base), before_parent)

    def test_symlink_escaping_source_root_is_rejected(self):
        outside = self.base / "outside-secret"
        outside.write_text("should-not-be-copied\n")
        link = self.source / "home/victor/projects/escape"
        link.symlink_to(outside)
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.dest.exists())

    def test_path_traversal_arguments_are_rejected(self):
        sneaky_source = str(self.source) + "/../source"
        result = run_cli(
            "backup", "--source-root", sneaky_source, "--dest", str(self.dest), "--json"
        )
        self.assertNotEqual(result.returncode, 0)
        sneaky_dest = str(self.base) + "/../" + self.base.name + "/backup"
        result = run_cli(
            "backup", "--source-root", str(self.source), "--dest", sneaky_dest, "--json"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.backup().returncode, 0)
        sneaky_target = str(self.target) + "/../restore-target"
        restored = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", sneaky_target, "--json"
        )
        self.assertNotEqual(restored.returncode, 0)

    def test_symlink_and_traversal_in_backup_are_rejected_on_verify_and_restore(self):
        self.assertEqual(self.backup().returncode, 0)
        payload = self.dest / "files/home/victor/projects/demo/README"
        payload.unlink()
        payload.symlink_to(self.source / "home/victor/projects/demo/README")
        verified = run_cli("verify", "--backup", str(self.dest), "--json")
        self.assertNotEqual(verified.returncode, 0)
        restored = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target))
        self.assertNotEqual(restored.returncode, 0)
        self.assertEqual(list(self.target.iterdir()), [])

        self.dest = self.base / "backup-traversal"
        self.assertEqual(self.backup(dest=self.dest).returncode, 0)
        manifest_path = self.dest / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        manifest["files"].append({"path": "../escape", "size": 1, "sha256": "0" * 64})
        manifest_path.write_text(json.dumps(manifest))
        verified = run_cli("verify", "--backup", str(self.dest))
        self.assertNotEqual(verified.returncode, 0)
        restored = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target))
        self.assertNotEqual(restored.returncode, 0)
        self.assertFalse((self.base / "escape").exists())
        self.assertEqual(list(self.target.iterdir()), [])

    def rewrite_manifest(self, change):
        """Edit manifest.json and recompute SHA256SUMS, as someone forging a backup would."""
        manifest_path = self.dest / "manifest.json"
        manifest = json.loads(manifest_path.read_text())
        change(manifest)
        data = json.dumps(manifest, indent=2, sort_keys=True).encode() + b"\n"
        manifest_path.write_bytes(data)
        lines = [f"{item['sha256']}  files/{item['path']}\n" for item in manifest["files"]]
        lines.append(f"{hashlib.sha256(data).hexdigest()}  manifest.json\n")
        (self.dest / "SHA256SUMS").write_text("".join(lines))

    def forge(self, rel, blob):
        write_file(self.dest / "files" / rel, blob)
        digest = hashlib.sha256(blob).hexdigest()
        self.rewrite_manifest(lambda m: m["files"].append({"path": rel, "size": len(blob), "sha256": digest}))

    def test_a_forged_path_outside_the_backed_up_trees_is_refused_even_with_matching_sums(self):
        for rel in ("etc/sudoers.d/victor", "root/.bashrc", "home/victor/.bashrc",
                    "home/victor/projects/.ssh/authorized_keys", "etc/victorlinux/secrets/token",
                    "home/victor/.config/victorlinux/host-approval.json"):
            with self.subTest(rel=rel):
                self.dest = self.base / ("forged-" + hashlib.sha256(rel.encode()).hexdigest()[:8])
                self.assertEqual(self.backup().returncode, 0)
                self.forge(rel, b"planted\n")
                verified = run_cli("verify", "--backup", str(self.dest), "--json")
                self.assertNotEqual(verified.returncode, 0, verified.stdout)
                self.assertIn("outside the backed-up trees", json.loads(verified.stdout)["error"])
                restored = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target))
                self.assertNotEqual(restored.returncode, 0)
                self.assertEqual(list(self.target.iterdir()), [])

    def test_restore_keeps_each_files_permissions(self):
        os.chmod(self.source / "home/victor/projects/demo/README", 0o644)
        os.chmod(self.source / "etc/victorlinux/installed-preview", 0o640)
        self.assertEqual(self.backup().returncode, 0)
        restored = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target))
        self.assertEqual(restored.returncode, 0, restored.stderr + restored.stdout)
        mode = lambda rel: stat.S_IMODE((self.target / rel).stat().st_mode)
        self.assertEqual(mode("home/victor/projects/demo/README"), 0o644)
        self.assertEqual(mode("etc/victorlinux/installed-preview"), 0o640)
        self.assertEqual(mode("home/victor/.config/victorlinux/ui.json"), 0o600)

    def test_a_backup_without_recorded_modes_still_restores_and_an_overwrite_keeps_the_files_mode(self):
        self.assertEqual(self.backup().returncode, 0)
        def drop_modes(m):
            for item in m["files"]:
                item.pop("mode", None)
        self.rewrite_manifest(drop_modes)
        self.assertEqual(run_cli("verify", "--backup", str(self.dest)).returncode, 0)
        marker = self.target / "home/victor/projects/demo/README"
        write_file(marker, "owner changed this\n", mode=0o664)
        forced = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target), "--force")
        self.assertEqual(forced.returncode, 0, forced.stderr + forced.stdout)
        self.assertEqual(marker.read_bytes(), b"project notes\n")
        self.assertEqual(stat.S_IMODE(marker.stat().st_mode), 0o664)
        self.assertEqual(stat.S_IMODE((self.target / "home/victor/.config/victorlinux/ui.json").stat().st_mode), 0o600)

    def test_a_failed_forced_overwrite_leaves_the_existing_file_in_place(self):
        import importlib.machinery, importlib.util, errno
        loader = importlib.machinery.SourceFileLoader("victor_installed_backup_under_test", str(SCRIPT))
        spec = importlib.util.spec_from_loader(loader.name, loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(self.backup().returncode, 0)
        self.assertEqual(run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target)).returncode, 0)
        marker = self.target / "home/victor/projects/demo/README"
        marker.write_bytes(b"owner changed this\n")
        real_copy = mod.copy_regular
        def full_disk(src, dst):
            real_copy(src, dst)
            if "README" in Path(dst).name:          # the disk fills while this one file is written
                raise OSError(errno.ENOSPC, "No space left on device")
        mod.copy_regular = full_disk
        with self.assertRaises(OSError):
            mod.run_restore(str(self.dest), str(self.target), force=True)
        self.assertEqual(marker.read_bytes(), b"owner changed this\n")
        leftovers = [p.name for p in marker.parent.iterdir() if "victor-restore" in p.name]
        self.assertEqual(leftovers, [])

    @unittest.skipUnless(os.geteuid() == 0, "needs root to restore as root and set other owners")
    def test_restore_as_root_gives_files_the_owner_of_the_directory_they_land_in(self):
        self.assertEqual(self.backup().returncode, 0)
        home = self.target / "home/victor"
        home.mkdir(parents=True)
        os.chown(home, 4242, 4243)
        kept = self.target / "var/lib/victorlinux/installed-data/settings/llama.json"
        write_file(kept, "older settings\n", mode=0o644)
        os.chown(kept, 5000, 5001)
        restored = run_cli("restore", "--backup", str(self.dest), "--target-root", str(self.target), "--force")
        self.assertEqual(restored.returncode, 0, restored.stderr + restored.stdout)
        owner = lambda rel: (lambda st: (st.st_uid, st.st_gid))((self.target / rel).lstat())
        # Under the owner's existing home: the owner's, including the directories created on the way.
        self.assertEqual(owner("home/victor/projects/demo/README"), (4242, 4243))
        self.assertEqual(owner("home/victor/projects"), (4242, 4243))
        self.assertEqual(owner("home/victor/.config/victorlinux/ui.json"), (4242, 4243))
        # Under directories that only root had: root's.
        self.assertEqual(owner("etc/victorlinux/installed-preview"), (0, 0))
        self.assertEqual(owner("etc"), (0, 0))
        # An overwritten file keeps its own owner.
        self.assertEqual(owner("var/lib/victorlinux/installed-data/settings/llama.json"), (5000, 5001))
        self.assertEqual(kept.read_bytes(), b'{"ctx":2048}\n')

    def test_restore_rejects_symlink_in_target_path(self):
        self.assertEqual(self.backup().returncode, 0)
        outside = self.base / "outside-target"
        outside.mkdir()
        (self.target / "home").symlink_to(outside)
        restored = run_cli(
            "restore", "--backup", str(self.dest), "--target-root", str(self.target), "--json"
        )
        self.assertNotEqual(restored.returncode, 0)
        self.assertEqual(list(outside.iterdir()), [])

    def test_nonempty_destination_is_refused(self):
        self.dest.mkdir()
        (self.dest / "keep-me.txt").write_text("existing user data\n")
        result = self.backup()
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual((self.dest / "keep-me.txt").read_text(), "existing user data\n")
        self.assertFalse((self.dest / "manifest.json").exists())

    def test_script_is_executable_python(self):
        self.assertTrue(SCRIPT.is_file())
        self.assertTrue(os.access(SCRIPT, os.X_OK))
        self.assertTrue(SCRIPT.read_text().startswith("#!/usr/bin/env python3"))


if __name__ == "__main__":
    unittest.main()
