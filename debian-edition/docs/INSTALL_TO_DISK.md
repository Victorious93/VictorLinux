# VictorLinux Debian Edition — Install to Disk (v1)

This document describes the **v1 install-to-disk** path for the VictorLinux Debian edition.

## Live boot vs. install-to-disk

- **Live boot remains the default.** Booting the ISO never writes to internal disks.
- **Install-to-disk is a separate, explicit action** started from a running Debian live session via `victor-install-disk` (CLI), `victor-ctl install`, or the Tk Control Center **Install to disk** tab.
- **v1 scope: spare/throwaway whole disk only.** Dual-boot partition resizing is not included in v1.
- **No automatic downloads, no telemetry, no cloud fallback.** GRUB (`grub2-common`, `grub-pc-bin`, `grub-efi-amd64-bin`) and `cryptsetup-initramfs` ship offline in the image.

## Partition layout and bootloader

- Partition table: **GPT** (1 MiB aligned).
  1. `p1` (`EF02`, `VICTORBIOS`, 2 MiB, `bios_grub`) — allows GRUB legacy BIOS boot on GPT.
  2. `p2` (`EF00`, `VICTOREFI`, 512 MiB, FAT32, `/boot/efi`) — EFI System Partition for UEFI GRUB.
  3. Without encryption: `p3` (`8300`, `VICTORROOT`, remaining space, `/`) — `ext4`.
- With **LUKS2 (`argon2id`)** encryption:
  1. `p3` (`8300`, `VICTORBOOT`, 1 GiB, `/boot`) — **unencrypted** `ext4` holding the kernel and initramfs. GRUB 2.12 cannot open an `argon2id` volume, so these files cannot be inside it.
  2. `p4` (`8300`, `VICTORROOT`, remaining space, `/`) — `VICTORLUKS` -> `/dev/mapper/victor_root` -> `ext4` + `/etc/crypttab`. The initramfs asks for the passphrase once at every start.
- **What encryption does not cover:** the EFI and `/boot` partitions can be read and changed by someone who has the disk in their hands. Your files and the installed system are on the encrypted partition.
- Bootloader: **GRUB for both UEFI (`x86_64-efi`, `--removable`) and BIOS (`i386-pc`)**.
- **Secure Boot is NOT supported in v1.** Disable Secure Boot in your PC's UEFI firmware settings before booting the installed disk.
- **Existing `VICTORDATA` / `TORIDATA` drives** are reused in place and are **never** formatted or erased by the installer. Any disk containing a `VICTORDATA`/`TORIDATA` partition is automatically refused as an install target.

## Safeguards (enforced before any disk write)

1. **Dry-run plan preview by default** (`plan` writes nothing).
2. **No default target disk** — you must explicitly specify `--device /dev/sdX` (or select it in the UI).
3. **Automatic refusals**:
   - Boot/source live medium (`/run/live/medium`, `/lib/live/mount/medium`, running `/` / `/boot` / `[SWAP]`, major:minor root match).
   - Phone-exposed USB mass-storage/gadget media (DriveDroid, Victorious Flash, Android USB Gadget, `File-Stor Gadget`, `rom`).
   - Any disk with mounted partitions.
   - Read-only disks, virtual/non-disk devices (`zram`, `sr*`), disks without a hardware serial, or disks smaller than 16 GiB.
   - Any disk holding an existing `VICTORDATA` or `TORIDATA` partition.
4. **Explicit confirmations**:
   - Typed disk hardware serial (`--confirm-serial <SERIAL>`).
   - Explicit whole-disk erase acknowledgement (`--ack-erase "ERASE WHOLE DISK <SERIAL>"`).
   - When encrypting: `--confirm-encrypt "ENCRYPT <DEVICE>"`.
5. **TOCTOU identity re-check**: the executor re-reads the disk's model, serial, size, and mount state immediately before wiping and aborts if anything changed.
6. **Backup warning** shown in both CLI plan output and Tk Control Center (use `victor-installed-backup` for existing VictorLinux installs).
7. **Passphrase handling**: LUKS2 passphrases are read only from stdin, an inherited fd (`--passphrase-fd`), or an interactive TTY — **never** from argv, URLs, or logs, and piped directly to `cryptsetup --key-file -`.

## CLI usage

```bash
# 1. List disks, refusal reasons, and untouched VICTORDATA drives
victor-ctl install list

# 2. Preview dry-run plan (writes nothing)
victor-ctl install plan --device /dev/sdb --encrypt

# 3. Execute on a spare disk (requires root; passphrase read from stdin/tty only)
sudo victor-install-disk execute \
  --device /dev/sdb \
  --confirm-serial <SERIAL> \
  --ack-erase "ERASE WHOLE DISK <SERIAL>" \
  --encrypt \
  --confirm-encrypt "ENCRYPT /dev/sdb" \
  --passphrase-stdin
```

## Testing policy

- CI installs from the live ISO onto a blank virtual disk and starts that disk, plain and encrypted, under BIOS and UEFI (`debian-edition/tests/spare_vm.py`). This is a VM, not real hardware.
- Unit tests (`debian-edition/tests/test_disk_installer.py`) test the pure planner, refusal rules, confirmation checks, TOCTOU guard, fstab/crypttab generation, and mocked executor.
- Real block-device execution (`debian-edition/tests/test_disk_installer_loop.py`) runs **only** against disposable sparse loop files under `/tmp` (with `--allow-loop`), never against real disks.
- Unattended Debian Installer VM verification continues to run via `debian-edition/tests/install_auto_vm.py` (see [INSTALL_PREVIEW.md](INSTALL_PREVIEW.md)).
