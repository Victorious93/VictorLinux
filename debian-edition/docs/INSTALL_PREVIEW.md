# Permanent desktop installation — experimental preview

**Not a release. Test only in a VM with disposable virtual disks. Do not use this build to replace Ubuntu or install onto a disk containing real data.** No physical installation or complete installed-system VM boot has been verified.

VictorLinux retains its existing default portable build. The optional installer preview includes both live boot and Debian Installer's live-image installation mode (graphical and text). This copies the VictorLinux live filesystem to the selected target, then lets Debian Installer configure the bootloader and user. It does not implement a custom disk partitioner.

- Debian Live Manual: https://live-team.pages.debian.net/live-manual/html/live-manual/customizing-installer.en.html
- Pinned live-build reference: https://manpages.debian.org/trixie/live-build/lb_config.1.en.html

## Build
On the usual supported build host:
```sh
sudo ./debian-edition/build.sh --profile amd --installer-preview
```
The generated filename includes `-installer-preview-`. The regular command without the flag produces the current portable image unchanged. The Debian ISO workflow builds both variants on PRs and can be dispatched with the experimental checkbox. CI stores them separately; neither is automatically published as a release.

## Design
The live desktop remains Xfce with the existing owner account, live storage and portable boot behavior. In the installer preview only, the embedded preseed fixes the required runtime owner name to `victor` and requests password-gated sudo without a root login. No disk, partition, encryption choice, password, disk confirmation or unattended install is preseeded. The person running the installer must explicitly select the target disk and enter a unique owner password. Any install operation may erase data depending on the installer choices.

The live image carries a locked placeholder `victor` account (UID 1000, no password, not in sudo) so live-config never applies its shared default password. Debian Installer's user setup leaves an existing account alone, so before it runs, `finish-install.d/05victor-owner` removes only that placeholder's account entries (its home directory stays) and records its groups; user setup then creates `victor` with the password the person typed and sudo, and the late setup puts the image's device and tool groups back. An account that already has a usable password, or a different UID, is left alone. Without this step the late setup refused every install with "owner password was not configured" (found by the CI install test).

The late target setup checks for an installed root fstab entry, the owner UID and a configured owner password and sudo membership. It removes the live LightDM autologin setting, masks live credential restore and console setup, leaves SSH/Mesh/input off, restores normal APT timer configuration and removes volatile-only journald settings. It creates a new installed-only application data directory on the installed system and uses the existing data-root layout through a bind mount. The live storage mount/session/repair and owner reset/restore verbs are refused in the installed preview. Existing application state on a USB is not imported. The standard Debian update tools still require valid repositories and verification; this is not a signed VictorLinux OS update/rollback system.

## Isolated install/reboot test harness (interactive)
Install QEMU and its graphical display support on a Linux desktop; do not run as root. Verify the ISO provenance as well as its adjacent checksum. The launcher refuses pre-existing working directories, block devices, symlinks and backing-file disks, and creates one standalone 32 GiB qcow2 in a private directory. It attaches the ISO read-only, disables guest networking and never passes through host disks or USB hardware.

```sh
python3 debian-edition/tests/install_vm.py install /path/to/VictorLinux-installer-preview-CANDIDATE.iso ./install-bios-test
```

Perform the interactive installation in the guest only and select its one disposable disk. Choose your own test password. On completion close the guest, then launch the disk alone:

```sh
python3 debian-edition/tests/install_vm.py boot ./install-bios-test
```

Log into the guest as victor; run the following **inside the guest**, without sudo:

```sh
/usr/local/lib/victorlinux/victor-installed-verify --record
```

Shut down the guest, start it again with the same `boot` command, then log in and run:

```sh
/usr/local/lib/victorlinux/victor-installed-verify --verify-reboot
```

The verifier checks installed mode, password policy, relevant service states, private data binding and permissions, and a dedicated marker that must survive a different boot ID. It does not disclose the password or its hash. Record both JSON outputs. The test marker is deliberately exclusive-create; use a new test disk for a fresh full acceptance run.

For UEFI repeat with a **new** directory, adding `--firmware uefi --uefi-code /path/to/OVMF_CODE.fd --uefi-vars /path/to/OVMF_VARS.fd` to the install command (matching firmware/variables from your OS's OVMF package). The launcher copies variables into the private directory and uses the firmware code read-only. Guest networking is deliberately disabled; if an installer requires network packages, record the failure rather than enabling unreviewed passthrough.

The host tests exercise launcher safety and arguments without actually starting QEMU. The installed verifier checks policy files and runtime states, not actual login screen behavior, encryption, rollback, GPU or hardware. An interactive test must still be performed and recorded; a successful live ISO CI build is not proof of a successful permanent install.

## Backup, Restore, and Rollback (Preview)

This section documents **preview tooling only**. `victor-installed-backup` is unit-tested on the host. It has **not** been physically verified on a real installed PC, and it is **not** a signed VictorLinux OS rollback, update, or disaster-recovery system. Keep a separate copy of anything you cannot lose. The default portable Debian image does not ship this helper.

On an installer-preview image the tool is installed at `/usr/local/lib/victorlinux/victor-installed-backup`. From a source checkout you can run `debian-edition/installer-preview/victor-installed-backup` the same way. Point `--source-root` at the installed filesystem root (or a copied tree with the same layout) and `--dest` at an **empty** directory you chose. The command refuses a non-empty destination and never formats disks.

```sh
/usr/local/lib/victorlinux/victor-installed-backup backup \
  --source-root / --dest /path/to/empty-backup-dir --json
/usr/local/lib/victorlinux/victor-installed-backup verify \
  --backup /path/to/empty-backup-dir --json
/usr/local/lib/victorlinux/victor-installed-backup restore \
  --backup /path/to/empty-backup-dir --target-root /path/to/restore-root --dry-run --json
```

`backup` copies installed settings (`/etc/victorlinux`, `/home/victor/.config/victorlinux`), project/workspace files (`/home/victor/projects`), and the installed data root (`/var/lib/victorlinux/installed-data`). Model **manifests and configs** are included by default; full model weights are copied only with `--include-models`. `--dry-run` reports the plan and writes nothing.

By default the backup **does not export secrets or credentials**, including `*.key`, `*.pem`, `host-approval.json`, `/home/victor/.ssh/`, names starting with `tokens` or `credentials`, and files under a `secrets/` directory. The versioned `manifest.json` (`schema: victorlinux_installed_backup_v1`) records excluded counts and categories so those files are not silently omitted. Treat the backup as private user data anyway; it still contains settings and project files.

`verify` checks the manifest schema, every listed file's size and SHA-256, `SHA256SUMS`, and rejects symlinks plus unexpected extra or missing files. `restore` runs that verification first and refuses a tampered or incomplete backup. The sums show a backup is complete, not who made it, so `verify` and `restore` also refuse any listed path outside the four backed-up trees or in an excluded category (SSH, `secrets/`, `*.key`, `*.pem`, `host-approval.json`, `tokens*`, `credentials*`), even when its sums match. Each file is written next to its target, checked, and renamed over it, so a failed `--force` overwrite leaves the existing file in place; files restored earlier in the same run stay restored. New backups record each file's permission bits and restore puts them back; an older backup without them keeps an overwritten file's mode and writes new files as 0600. Ownership is not stored in a backup. Run as root, each restored file and each directory created for it takes the owner of the nearest directory that already existed under the target root (so files under an existing `home/victor` stay the owner's), and an overwritten file keeps its own owner. Run as a normal user, restored files belong to that user. Restore writes into `--target-root` only; it will not overwrite existing files unless you pass `--force`. `--dry-run` shows writes and overwrites without changing the target. Symlinks and `..` path traversal are rejected in backup and restore paths.

A successful unit test or a verified backup directory is not proof of a bootable rollback after a failed upgrade. Installed-preview recovery still needs the interactive VM gates below, and physical restore remains unverified.

## Acceptance gates (not yet verified)
1. In a QEMU VM with an empty disposable qcow2 disk, boot the candidate, confirm the live option remains available and no disk is written simply by booting. Boot the graphical installer and confirm the account name is victor; verify the partition choice is interactive.
2. Install to the blank virtual disk, inspect installer logs including successful late setup, then remove the ISO and reboot from the virtual disk. Repeat in UEFI and BIOS; verify bootloader and owner login require the chosen password, not live autologin. Confirm sudo is password-gated and no remote service has started.
3. Verify `/run/victor/root` resolves to the installed bind mount and settings, models and fleet database survive reboot; check no external USB is auto-selected for installed application state. Verify normal updates, disk permissions, storage and the complete Control Center.
4. Test separate disk preservation and cancelled installation with disposable disks, encrypted-root boot and recovery. Never test erase on a real primary system.
5. Test local AI on the actual AMD GPU, networking, sleep/resume, audio, Bluetooth, developer tools, private Mesh and RustDeskV. Review installed-mode helpers for remaining assumptions from live boot; verify physical devices after VM tests and backups.
6. Only then promote to a supported permanent desktop build. Existing portable images stay independently available.

The current automated checks validate the source contract and build both images, verify ISO metadata and the installer initrd, and exercise the existing live VM tests. They do **not** automate or prove a full SSD install, target sanitation, post-install boot, encrypted root, update rollback, arbitrary usernames, or installed app compatibility. The experimental preview can fail at the installer or late setup; do not deploy it until those gates are complete.
