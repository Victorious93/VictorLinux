# Updating an installed VictorLinux PC (packages)

Labels: **[Certain]** = in the code and covered by tests; **[Likely]** = reasoned, not tried on hardware;
**[Guessing]** = not confirmed.

## What exists today (slice 1)

Every Debian build now packages VictorLinux's own files as `.deb` packages instead of only copying them into the image
[Certain, host tests in `tests/test_packaging.py`]:

| Package | What it holds | Built when |
|---|---|---|
| `victorlinux-core` | everything under `/usr/local` (programs, libraries, the fleet coordinator), the `victor-*` menu entries, `/usr/lib/tmpfiles.d/victor.conf` | every build |
| `victorlinux-installed` | the installer preview's tools for an installed PC (`victor-install-finalize`, `victor-installed-storage`, `victor-installed-verify`, `victor-installed-backup`), pinned to the same core version | `--installer-preview` builds |

`scripts/victor-pkg.py` builds them from the assembled include tree, right after the syntax check, and moves the
packaged files out of the tree. live-build installs them from `config/packages.chroot` before the include tree is copied
and before the chroot hooks run; hook `0200` fails the build if they are missing. The same `.deb` files are kept in
`out/debian/packages/` and in the CI artifact.

Versions are `0.1~<commit time UTC>+g<commit>`, so a build of a newer commit sorts higher (`VICTOR_PKG_VERSION`
overrides it). Because an installed PC's dpkg database already lists these packages, a newer build's package updates
those files in place. The Debian ISO workflow's install test checks this on a throwaway installed VM, BIOS and UEFI
[Certain once that job is green]: it installs newer copies of the build's own packages with `dpkg -i`, then checks the new
version, a file only the new package has, that a file in the owner's data is unchanged, that `dpkg --verify` finds no
changed or missing packaged file before and after, that `victor-installed-verify` passes, and that the PC boots again:

```sh
sudo apt install ./victorlinux-core_<newer>_all.deb ./victorlinux-installed_<newer>_all.deb
```

Install both together on an installed PC: `victorlinux-installed` requires the matching core version. Your files in
`/home`, VICTORDATA and models are not part of either package and are not touched.

## What is deliberately NOT packaged yet

- **`/etc`** (systemd units, sudoers, skel, `nftables.conf`, greeter config). Packaging `/etc` means config prompts on
  upgrade, and an installed PC masks two live-only units in `/etc/systemd/system` that a package upgrade would silently
  unmask. Units move to `/usr/lib/systemd/system` in a later slice; until then a change to a unit or to sudoers still
  needs a new image.
- **`/usr/share/victorlinux`** (per-build facts: versions, profile, installer-preview marker).
- **`/usr/share/initramfs-tools`** (needs `update-initramfs` on upgrade).
- Debian's own packages already update with `apt` as usual.

The files stay under `/usr/local`, which Debian policy reserves for the local admin. That is a known deviation, kept so
paths do not change for slice 1.

## Not done yet

1. The CI upgrade uses packages made from the same build with a higher version, not a real older release; an upgrade
   across real releases, and one on physical hardware, are not tested yet.
2. A signed apt repository. The signing key is created and held by the owner, not by CI; the hosting choice is the
   owner's too. Until then, packages are installed from a file and are only as trustworthy as where you got them:
   check the build's `.sha256` and manifest first.
