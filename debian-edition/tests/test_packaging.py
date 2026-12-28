"""scripts/victor-pkg.py: VictorLinux's own files as .debs, so an installed PC can be updated in place."""
import importlib.util
import os
import pathlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
PKG = BASE / "scripts" / "victor-pkg.py"
HOOKS = BASE / "config" / "hooks" / "live"
INCLUDES = BASE / "config" / "includes.chroot_after_packages"
PREVIEW = BASE / "installer-preview"

spec = importlib.util.spec_from_file_location("victor_pkg", PKG)
vp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vp)

HAVE_DPKG = shutil.which("dpkg-deb") is not None and shutil.which("dpkg") is not None


def write(root, rel, text="x\n", mode=0o644):
    p = pathlib.Path(root) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    os.chmod(p, mode)
    return p


def sample_tree(root, preview=False):
    write(root, "usr/local/bin/victor-ctl", "#!/usr/bin/env python3\n", 0o644)   # hook 0200 makes it 0755
    write(root, "usr/local/bin/victor-rustdeskv", "#!/bin/sh\n", 0o755)
    write(root, "usr/local/lib/victorlinux/victor-priv", "#!/usr/bin/env python3\n", 0o755)
    write(root, "usr/local/lib/victorlinux/victor-owner-setup", "#!/usr/bin/env python3\n", 0o755)
    write(root, "usr/local/lib/victorlinux/netproof.py", "x = 1\n", 0o644)       # top level: hook makes it 0755
    write(root, "usr/local/lib/victorlinux/victorrustdeskv.py", "x = 1\n")
    write(root, "usr/local/lib/victorlinux/victorlib/common.py", "x = 1\n", 0o644)
    write(root, "usr/local/lib/victorlinux/victorlib/__pycache__/common.cpython-313.pyc", "pyc")
    write(root, "usr/local/lib/victorfleet/victorfleet/node.py", "x = 1\n")
    write(root, "usr/local/lib/victor-build/sccache/wrapper", "#!/bin/sh\n", 0o755)
    write(root, "usr/share/applications/victor-chat.desktop", "[Desktop Entry]\n")
    write(root, "usr/share/applications/victor-rustdeskv.desktop", "[Desktop Entry]\n")
    write(root, "usr/lib/tmpfiles.d/victor.conf", "d /run/victor 0755 root root -\n")
    write(root, "usr/share/victorlinux/versions.env", "DEBIAN_SUITE=trixie\n")
    write(root, "usr/share/initramfs-tools/hooks/victordata", "#!/bin/sh\n", 0o755)
    write(root, "etc/systemd/system/victor-access.service", "[Unit]\n")
    write(root, "etc/nftables.conf", "flush ruleset\n")
    if preview:
        for t in vp.INSTALLED_TOOLS:
            write(root, f"usr/local/lib/victorlinux/{t}", "#!/bin/sh\n", 0o755)


def files(root):
    return sorted(p.relative_to(root).as_posix() for p in pathlib.Path(root).rglob("*") if p.is_file())


class PlanTests(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)

    def test_only_victorlinux_owned_paths_are_packaged(self):
        sample_tree(self.d)
        core, installed, drop = vp.plan(self.d, preview=False, no_rustdeskv=False)
        self.assertEqual(installed, [])
        self.assertIn("usr/local/bin/victor-ctl", core)
        self.assertIn("usr/local/lib/victorfleet/victorfleet/node.py", core)
        self.assertIn("usr/share/applications/victor-chat.desktop", core)
        self.assertIn("usr/lib/tmpfiles.d/victor.conf", core)
        for rel in ("etc/nftables.conf", "etc/systemd/system/victor-access.service", "usr/share/victorlinux/versions.env",
                    "usr/share/initramfs-tools/hooks/victordata", "usr/local/lib/victor-build/sccache/wrapper"):
            self.assertNotIn(rel, core)
        self.assertEqual(drop, ["usr/local/lib/victorlinux/victorlib/__pycache__/common.cpython-313.pyc"])

    def test_rustdeskv_left_out_when_the_build_turns_it_off(self):
        sample_tree(self.d)
        core, _, drop = vp.plan(self.d, preview=False, no_rustdeskv=True)
        for rel in ("usr/local/bin/victor-rustdeskv", "usr/local/lib/victorlinux/victorrustdeskv.py",
                    "usr/share/applications/victor-rustdeskv.desktop"):
            self.assertNotIn(rel, core)
            self.assertIn(rel, drop)

    def test_preview_tools_go_to_their_own_package(self):
        sample_tree(self.d, preview=True)
        core, installed, _ = vp.plan(self.d, preview=True, no_rustdeskv=False)
        self.assertEqual(sorted(installed), sorted(f"usr/local/lib/victorlinux/{t}" for t in vp.INSTALLED_TOOLS))
        self.assertFalse(set(installed) & set(core))

    def test_preview_tools_without_preview_flag_is_an_error(self):
        sample_tree(self.d, preview=True)
        with self.assertRaises(vp.PkgError):
            vp.plan(self.d, preview=False, no_rustdeskv=False)

    def test_preview_flag_without_all_tools_is_an_error(self):
        sample_tree(self.d)
        write(self.d, "usr/local/lib/victorlinux/victor-install-finalize", "#!/bin/sh\n", 0o755)
        with self.assertRaises(vp.PkgError):
            vp.plan(self.d, preview=True, no_rustdeskv=False)

    def test_symlink_in_packaged_path_is_refused(self):
        sample_tree(self.d)
        os.symlink("victor-ctl", self.d / "usr/local/bin/victor-link")
        with self.assertRaises(vp.PkgError):
            vp.plan(self.d, preview=False, no_rustdeskv=False)

    def test_modes_follow_hook_0200(self):
        self.assertEqual(vp.mode_for("usr/local/bin/victor-ctl", 0o644), 0o755)
        self.assertEqual(vp.mode_for("usr/local/lib/victorlinux/netproof.py", 0o644), 0o755)
        self.assertEqual(vp.mode_for("usr/local/lib/victorlinux/victor-priv", 0o755), 0o750)
        self.assertEqual(vp.mode_for("usr/local/lib/victorlinux/victor-owner-setup", 0o755), 0o700)
        self.assertEqual(vp.mode_for("usr/local/lib/victorlinux/victorlib/common.py", 0o644), 0o644)
        self.assertEqual(vp.mode_for("usr/local/lib/victorlinux/victorlib/common.py", 0o775), 0o755)

    def test_versions(self):
        for good in ("0.1~20261227204500+g0439ef5abc", "1.0", "0.1~20261227204500+gunknown"):
            self.assertTrue(vp.valid_version(good), good)
        for bad in ("", "v1", "1:0.1", "0.1 beta", "0.1/2", "0.1_2"):
            self.assertFalse(vp.valid_version(bad), bad)


class ContractTests(unittest.TestCase):
    """The packer duplicates two facts from the chroot hooks; keep them in step."""

    def test_rustdeskv_list_matches_hook_0270(self):
        hook = (HOOKS / "0270-rustdeskv.hook.chroot").read_text()
        body = re.search(r"remove_wiring\(\) \{(.*?)\n\}", hook, re.S).group(1)
        paths = {p.lstrip("/") for p in re.findall(r"(/[\w./-]+)", body.split("if [")[0])}
        self.assertEqual({p for p in paths if not p.startswith("etc/")}, set(vp.RUSTDESKV_FILES))

    def test_special_modes_match_hook_0200(self):
        hook = (HOOKS / "0200-victor-config.hook.chroot").read_text()
        modes = {m.group(2).lstrip("/"): int(m.group(1), 8)
                 for m in re.finditer(r"^chmod (0[0-7]{3}) (/usr/local/lib/victorlinux/[\w-]+)$", hook, re.M)}
        self.assertEqual(modes, vp.SPECIAL_MODES)
        self.assertRegex(hook, r"(?m)^chmod 0755 /usr/local/bin/victor-\* /usr/local/lib/victorlinux/\* ")
        self.assertIn("victorlinux-core", hook)

    def test_build_sh_packages_after_the_syntax_check_and_before_the_compiler_cache(self):
        build = (BASE / "build.sh").read_text()
        check = build.index('"$HERE/scripts/check-sources.sh" config')
        pkg = build.index('"$HERE/scripts/victor-pkg.py"')
        stage = build.index('"$SS" stage')
        tools = build.index("installer-preview/$tool")
        self.assertLess(tools, check)
        self.assertLess(check, pkg)
        self.assertLess(pkg, stage)


@unittest.skipUnless(HAVE_DPKG, "dpkg-deb not available")
class BuildTests(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)
        self.tree, self.out = self.d / "tree", self.d / "out"

    def run_pkg(self, *extra, version="0.1~20261227204500+gabc"):
        return subprocess.run([sys.executable, "-I", str(PKG), str(self.tree), str(self.out), "--version", version, *extra],
                              capture_output=True, text=True)

    def contents(self, deb):
        r = subprocess.run(["dpkg-deb", "-c", str(deb)], capture_output=True, text=True, check=True)
        out = {}
        for line in r.stdout.splitlines():
            perms, owner, *_, name = line.split()
            if not perms.startswith("d"):
                out[name.removeprefix("./")] = (perms, owner)
        return out

    def field(self, deb, name):
        return subprocess.run(["dpkg-deb", "-f", str(deb), name], capture_output=True, text=True, check=True).stdout.strip()

    def test_builds_core_and_moves_its_files_out_of_the_tree(self):
        sample_tree(self.tree)
        r = self.run_pkg()
        self.assertEqual(r.returncode, 0, r.stderr)
        deb = self.out / "victorlinux-core_0.1~20261227204500+gabc_all.deb"
        self.assertTrue(deb.is_file())
        self.assertFalse((self.out / "victorlinux-installed_0.1~20261227204500+gabc_all.deb").exists())
        c = self.contents(deb)
        self.assertEqual(c["usr/local/bin/victor-ctl"], ("-rwxr-xr-x", "root/root"))
        self.assertEqual(c["usr/local/lib/victorlinux/victor-priv"][0], "-rwxr-x---")
        self.assertEqual(c["usr/local/lib/victorlinux/victor-owner-setup"][0], "-rwx------")
        self.assertEqual(c["usr/local/lib/victorlinux/victorlib/common.py"][0], "-rw-r--r--")
        self.assertNotIn("usr/local/lib/victorlinux/victorlib/__pycache__/common.cpython-313.pyc", c)
        self.assertEqual(self.field(deb, "Package"), "victorlinux-core")
        self.assertEqual(self.field(deb, "Architecture"), "all")
        self.assertEqual(self.field(deb, "Depends"), "python3")
        # left in the image tree: exactly what the package does not own, and nothing under /usr/local but build-only material
        self.assertEqual(files(self.tree), sorted([
            "etc/nftables.conf", "etc/systemd/system/victor-access.service",
            "usr/local/lib/victor-build/sccache/wrapper", "usr/share/initramfs-tools/hooks/victordata",
            "usr/share/victorlinux/versions.env"]))
        self.assertFalse((self.tree / "usr/local/bin").exists())   # emptied directories are tidied

    def test_preview_builds_installed_package_pinned_to_core(self):
        sample_tree(self.tree, preview=True)
        r = self.run_pkg("--preview")
        self.assertEqual(r.returncode, 0, r.stderr)
        deb = self.out / "victorlinux-installed_0.1~20261227204500+gabc_all.deb"
        self.assertEqual(self.field(deb, "Depends"), "victorlinux-core (= 0.1~20261227204500+gabc)")
        self.assertEqual(sorted(self.contents(deb)), sorted(f"usr/local/lib/victorlinux/{t}" for t in vp.INSTALLED_TOOLS))

    def test_bad_version_changes_nothing(self):
        sample_tree(self.tree)
        before = files(self.tree)
        r = self.run_pkg(version="v1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not a valid package version", r.stderr)
        self.assertEqual(files(self.tree), before)

    def test_build_sh_version_format_sorts_newer_commits_higher(self):
        older, newer = "0.1~20261227180000+g0439ef5abc", "0.1~20261227204500+g00b744b068"
        r = subprocess.run(["dpkg", "--compare-versions", newer, "gt", older])
        self.assertEqual(r.returncode, 0)
        # the build version also sorts above a hand-made 0.1 pre-release, and below a future 0.1 release
        self.assertEqual(subprocess.run(["dpkg", "--compare-versions", newer, "lt", "0.1"]).returncode, 0)

    def test_real_include_tree_packages_cleanly(self):
        """The edition's own include tree plus the preview tools: everything under /usr/local is packaged."""
        shutil.copytree(INCLUDES, self.tree, symlinks=True)
        for t in vp.INSTALLED_TOOLS:
            shutil.copy2(PREVIEW / t, self.tree / "usr/local/lib/victorlinux" / t)
        r = self.run_pkg("--preview")
        self.assertEqual(r.returncode, 0, r.stderr)
        left = files(self.tree)
        self.assertFalse([f for f in left if f.startswith("usr/local/")], left)
        self.assertIn("etc/sudoers.d/victor-priv", left)
        self.assertIn("etc/systemd/system/victor-owner-console.service", left)
        c = self.contents(self.out / "victorlinux-core_0.1~20261227204500+gabc_all.deb")
        self.assertIn("usr/local/bin/victor-control", c)
        self.assertTrue(all(owner == "root/root" for _, owner in c.values()))


if __name__ == "__main__":
    unittest.main()
