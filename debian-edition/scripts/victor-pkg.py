#!/usr/bin/env python3
"""Package VictorLinux's own files as .debs so an installed PC can be updated in place.

    victor-pkg.py TREE OUTDIR --version VERSION [--preview] [--no-rustdeskv]

TREE is the assembled live-build include tree (config/includes.chroot_after_packages). The files VictorLinux owns
outright are MOVED out of TREE into packages written to OUTDIR (config/packages.chroot), which live-build installs
into the image before the include tree is copied and before the chroot hooks run. The installed system's dpkg
database then knows the files, so `apt install ./victorlinux-core_<newer>.deb` updates them without a reinstall.

What is packaged (slice 1):
  victorlinux-core       /usr/local/** (programs, libraries, the fleet coordinator), /usr/share/applications/victor-*,
                         /usr/lib/tmpfiles.d/victor.conf
  victorlinux-installed  the installer preview's tools for an installed PC (only with --preview)

What deliberately stays in the image tree, unpackaged:
  /etc/**                     units, sudoers, skel, nftables.conf, greeter config. Shipping these from a package means
                              conffile prompts on upgrade, and an installed PC masks two live-only units in
                              /etc/systemd/system that a package upgrade would silently unmask.
  /usr/share/victorlinux/**   per-build facts (versions.env, profile, the installer-preview marker, build-only CA).
  /usr/share/initramfs-tools  needs update-initramfs on upgrade; left for a later slice.
  /usr/lib/firefox-esr/...    a path another Debian package may own.
Anything not selected is left exactly where it was.
"""
import argparse
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile

MAINTAINER = "VictorLinux builders <victorlinux@users.noreply.invalid>"
INSTALLED_TOOLS = ("victor-install-finalize", "victor-installed-storage", "victor-installed-verify",
                   "victor-installed-backup")
# Must match remove_wiring() in config/hooks/live/0270-rustdeskv.hook.chroot (paths outside /etc).
RUSTDESKV_FILES = ("usr/local/bin/victor-rustdeskv", "usr/local/lib/victorlinux/victor-rustdeskv-priv",
                   "usr/local/lib/victorlinux/victorrustdeskv.py", "usr/local/lib/victorlinux/victorrdserver.py",
                   "usr/local/lib/victorlinux/victorrdpair.py",
                   "usr/share/applications/victor-rustdeskv.desktop",
                   "usr/share/applications/victor-rustdeskv-setup.desktop")
# Must match the chmod lines in config/hooks/live/0200-victor-config.hook.chroot: the hook runs after the package is
# installed, and a mode the hook changes would read as a local change to dpkg and be reset by the next upgrade.
SPECIAL_MODES = {"usr/local/lib/victorlinux/victor-priv": 0o750,
                 "usr/local/lib/victorlinux/victor-owner-setup": 0o700}
NEVER = ("usr/local/lib/victor-build/", "usr/local/sbin/")   # build-only material (compiler cache, chroot shims)


class PkgError(Exception):
    pass


def valid_version(v):
    """A Debian version that starts with a digit and uses only the characters dpkg allows."""
    ok = set("0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ.+~-")
    return bool(v) and v[0].isdigit() and set(v) <= ok and ":" not in v


def wanted_core(rel):
    if any(rel.startswith(p) for p in NEVER) or "/__pycache__/" in rel or rel.endswith((".pyc", ".pyo")):
        return False
    if rel.startswith("usr/local/"):
        return True
    if rel.startswith("usr/share/applications/") and os.path.basename(rel).startswith("victor-") \
            and rel.endswith(".desktop") and rel.count("/") == 3:
        return True
    return rel == "usr/lib/tmpfiles.d/victor.conf"


def mode_for(rel, current):
    """The mode the file must have in the package (and after hook 0200 has run in the image)."""
    if rel in SPECIAL_MODES:
        return SPECIAL_MODES[rel]
    if rel.startswith("usr/local/bin/victor-"):
        return 0o755
    if rel.startswith("usr/local/lib/victorlinux/") and rel.count("/") == 4:   # hook: chmod 0755 .../victorlinux/*
        return 0o755
    return 0o755 if current & 0o111 else 0o644


def plan(tree, preview, no_rustdeskv):
    """Return (core, installed, drop): relative paths to package and, for --no-rustdeskv, to leave out entirely."""
    tree = pathlib.Path(tree)
    core, installed, drop = [], [], []
    rustdeskv = set(RUSTDESKV_FILES) if no_rustdeskv else set()
    tools = {f"usr/local/lib/victorlinux/{t}" for t in INSTALLED_TOOLS}
    for p in sorted(tree.rglob("*")):
        if p.is_dir() and not p.is_symlink():
            continue
        rel = p.relative_to(tree).as_posix()
        if rel in rustdeskv:
            drop.append(rel)
        elif rel.startswith("usr/local/") and ("/__pycache__/" in rel or rel.endswith((".pyc", ".pyo"))):
            drop.append(rel)   # byte-code from the build host's syntax check; Python rebuilds it as needed
        elif rel in tools:
            if not preview:
                raise PkgError(f"{rel} is an installer-preview tool but --preview was not given")
            installed.append(rel)
        elif wanted_core(rel):
            if p.is_symlink():
                raise PkgError(f"{rel} is a symlink; packaging only takes regular files")
            core.append(rel)
    if preview and len(installed) != len(INSTALLED_TOOLS):
        missing = sorted(tools - set(installed))
        raise PkgError(f"installer preview tools missing from the tree: {', '.join(missing)}")
    if not core:
        raise PkgError("nothing to package: the tree has no /usr/local files")
    return core, installed, drop


CORE_POSTINST = """#!/bin/sh
set -e
if [ "$1" = configure ] && [ -d /run/systemd/system ]; then
  systemd-tmpfiles --create /usr/lib/tmpfiles.d/victor.conf >/dev/null 2>&1 || true
fi
exit 0
"""


def control(name, version, description, depends):
    lines = [f"Package: {name}", f"Version: {version}", "Architecture: all", f"Maintainer: {MAINTAINER}",
             "Section: misc", "Priority: optional"]
    if depends:
        lines.append(f"Depends: {depends}")
    lines.append(f"Description: {description[0]}")
    lines += [f" {line}" if line else " ." for line in description[1:]]
    return "\n".join(lines) + "\n"


def build_one(tree, outdir, name, version, rels, description, depends, postinst=None):
    tree = pathlib.Path(tree)
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp) / name
        (root / "DEBIAN").mkdir(parents=True)
        for rel in rels:
            src, dst = tree / rel, root / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
            os.chmod(dst, mode_for(rel, stat.S_IMODE(src.stat().st_mode)))
        for d in [root, *sorted(p for p in root.rglob("*") if p.is_dir())]:
            os.chmod(d, 0o755)
        (root / "DEBIAN" / "control").write_text(control(name, version, description, depends))
        if postinst:
            (root / "DEBIAN" / "postinst").write_text(postinst)
            os.chmod(root / "DEBIAN" / "postinst", 0o755)
        out = pathlib.Path(outdir) / f"{name}_{version}_all.deb"
        r = subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "--build", str(root), str(out)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise PkgError(f"dpkg-deb failed for {name}: {r.stderr.strip() or r.stdout.strip()}")
    return out


def remove_from_tree(tree, rels):
    tree = pathlib.Path(tree)
    for rel in rels:
        (tree / rel).unlink()
    # tidy directories the move emptied, deepest first; never the tree root
    for d in sorted({(tree / rel).parent for rel in rels}, key=lambda p: len(p.parts), reverse=True):
        while d != tree and d.is_dir() and not any(d.iterdir()):
            d.rmdir()
            d = d.parent


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("tree")
    ap.add_argument("outdir")
    ap.add_argument("--version", required=True)
    ap.add_argument("--preview", action="store_true", help="also build victorlinux-installed (installer preview images)")
    ap.add_argument("--no-rustdeskv", action="store_true", help="the build leaves RustDeskV out")
    a = ap.parse_args(argv)
    try:
        if not valid_version(a.version):
            raise PkgError(f"not a valid package version: {a.version!r}")
        if not pathlib.Path(a.tree).is_dir():
            raise PkgError(f"no such tree: {a.tree}")
        os.makedirs(a.outdir, exist_ok=True)
        core, installed, drop = plan(a.tree, a.preview, a.no_rustdeskv)
        built = [build_one(a.tree, a.outdir, "victorlinux-core", a.version, core,
                           ["VictorLinux programs, libraries and fleet coordinator",
                            "VictorLinux's own files under /usr/local, its menu entries and its tmpfiles rule.",
                            "Installing a newer version updates an installed PC in place."],
                           "python3", CORE_POSTINST)]
        if a.preview:
            built.append(build_one(a.tree, a.outdir, "victorlinux-installed", a.version, installed,
                                   ["VictorLinux tools for a PC installed from the installer preview",
                                    "Finalize, storage, verify and backup helpers used on an installed system."],
                                   f"victorlinux-core (= {a.version})"))
        remove_from_tree(a.tree, core + installed + drop)
    except PkgError as e:
        print(f"victor-pkg: {e}", file=sys.stderr)
        return 1
    for b in built:
        print(b)
    print(f"victor-pkg: packaged {len(core)} core file(s), {len(installed)} installed-PC tool(s); "
          f"left out {len(drop)} file(s) (byte-code, RustDeskV when off)", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
