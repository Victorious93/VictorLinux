"""VictorLinux Debian edition install-to-disk v1: pure planner + gated executor.

Scope (v1):
- Separate from the live boot path (live boot stays the default).
- Erases a whole spare/throwaway target disk only (no dual-boot resizing in v1).
- Partition table: GPT with BIOS boot (EF02, 2 MiB) + EFI System Partition (EF00, FAT32)
  + Linux root (8300, ext4 or optional LUKS2 argon2id encrypted root).
- Bootloader: GRUB for both UEFI (x86_64-efi) and BIOS (i386-pc).
- Existing VICTORDATA/TORIDATA drives are reused in place and NEVER formatted or erased.
- Secure Boot is NOT supported in v1.
- No automatic downloads, no telemetry. Passphrases never appear in argv, URLs, or logs.
"""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from typing import Any, Callable

SCHEMA_VERSION = 1
MiB = 1024 * 1024
GiB = 1024 * MiB

MIN_DISK_BYTES = 16 * GiB
MIN_LOOP_DISK_BYTES = 64 * MiB
BIOS_GRUB_BYTES = 2 * MiB
ESP_BYTES = 512 * MiB
LOOP_SMALL_ESP_BYTES = 32 * MiB
# Encrypted installs only. GRUB 2.12 cannot open a LUKS2 argon2id volume, so the kernel and initramfs
# live on their own unencrypted partition and the initramfs asks for the passphrase.
BOOT_BYTES = 1 * GiB
LOOP_SMALL_BOOT_BYTES = 32 * MiB
GPT_START_OFFSET = 1 * MiB
GPT_END_OVERHEAD = 1 * MiB

LUKS_PBKDF = "argon2id"
LUKS_MAPPER_NAME = "victor_root"
MIN_PASSPHRASE_LEN = 8

DATA_LABELS = ("VICTORDATA", "TORIDATA")
LIVE_MEDIUM_MOUNTS = (
    "/run/live/medium",
    "/lib/live/mount/medium",
    "/run/archiso/bootmnt",
    "/run/initramfs/live",
)
SYSTEM_MOUNT_PREFIXES = (
    "/boot",
    "/usr",
    "/var",
    "/etc",
    "/opt",
    "/home",
    "/srv",
    "/nix",
    "/snap",
    "/root",
    "/proc",
    "/sys",
    "/run/live",
    "/lib/live",
)
PHONE_GADGET_TOKENS = (
    "file-stor gadget",
    "file-cd gadget",
    "usb gadget",
    "drivedroid",
    "victorious flash",
    "g_mass_storage",
    "mass storage gadget",
    "linux file-cd",
    "linux file-stor",
    "android",
)
EXCLUDED_NAME_PREFIXES = ("zram", "ram", "sr", "fd", "dm-")

SECURE_BOOT_NOTICE = (
    "Secure Boot is NOT supported in v1. Disable Secure Boot in your PC firmware "
    "(UEFI) settings before booting the installed VictorLinux system."
)
BACKUP_WARNING = (
    "WARNING: This install erases the ENTIRE selected target disk permanently. "
    "Back up all important data first (use 'victor-installed-backup' for an existing "
    "VictorLinux install, or your own verified backup for any other OS)."
)

RSYNC_EXCLUDES = (
    "/dev/*",
    "/proc/*",
    "/sys/*",
    "/tmp/*",
    "/run/*",
    "/mnt/*",
    "/media/*",
    "/lost+found",
    "/lib/live/*",
    "/var/tmp/*",
    "/var/cache/apt/archives/*.deb",
)


class InstallerError(Exception):
    """Raised when planning, validation, or execution refuses or fails safely."""


# ---------------------------------------------------------------------------
# Pure inspection & planner helpers (no root, no disk writes)
# ---------------------------------------------------------------------------


def align_down(n: int, align: int = MiB) -> int:
    return (int(n) // align) * align


def partition_path(device: str, number: int) -> str:
    """Return partition device path (/dev/sda1 vs /dev/nvme0n1p1 vs /dev/loop0p1)."""
    if number < 1:
        raise InstallerError(f"invalid partition number: {number}")
    if device and device[-1].isdigit():
        return f"{device}p{number}"
    return f"{device}{number}"


def normalize_serial(disk: dict[str, Any]) -> str:
    return (str(disk.get("serial") or "")).strip()


def normalize_model(disk: dict[str, Any]) -> str:
    return re.sub(r"\s+", "_", (str(disk.get("model") or "unknown-model")).strip()) or "unknown-model"


def disk_identity(disk: dict[str, Any]) -> str:
    """Stable identity string used for TOCTOU verification right before writing."""
    size = int(disk.get("size") or 0)
    serial = normalize_serial(disk) or "no-serial"
    return f"{normalize_model(disk)}:{serial}:{size}"


def _walk_nodes(disk: dict[str, Any]):
    yield disk
    for child in disk.get("children") or []:
        yield from _walk_nodes(child)


def all_mountpoints(disk: dict[str, Any]) -> list[str]:
    mounts: list[str] = []
    for node in _walk_nodes(disk):
        mps = node.get("mountpoints")
        if isinstance(mps, list):
            mounts.extend(str(m) for m in mps if m)
        mp = node.get("mountpoint")
        if mp:
            mounts.append(str(mp))
    return sorted(set(mounts))


def all_labels(disk: dict[str, Any]) -> list[str]:
    labels: list[str] = []
    for node in _walk_nodes(disk):
        lbl = (str(node.get("label") or "")).strip()
        if lbl:
            labels.append(lbl)
    return sorted(set(labels))


def is_phone_exposed(disk: dict[str, Any]) -> tuple[bool, str]:
    """Detect phone-exposed USB mass-storage / gadget media (DriveDroid, Victorious Flash, Android)."""
    fields = {
        "model": str(disk.get("model") or ""),
        "vendor": str(disk.get("vendor") or ""),
        "serial": str(disk.get("serial") or ""),
        "subsystems": str(disk.get("subsystems") or ""),
        "tran": str(disk.get("tran") or ""),
    }
    blob = " ".join(fields.values()).lower()
    for token in PHONE_GADGET_TOKENS:
        if token in blob:
            return True, f"looks like phone-exposed media (matched {token!r})"
    if str(disk.get("type") or "").lower() == "rom":
        return True, "is optical/CD-ROM gadget media (type=rom)"
    return False, ""


def detect_existing_os_hints(disk: dict[str, Any]) -> list[str]:
    """Read-only summary of existing partitions/filesystems on a disk."""
    hints: list[str] = []
    for child in disk.get("children") or []:
        name = child.get("path") or child.get("name") or "?"
        fstype = str(child.get("fstype") or "unknown")
        label = str(child.get("label") or "").strip()
        ptype = str(child.get("parttypename") or "").strip()
        size_gib = int(child.get("size") or 0) / GiB
        desc = f"{name} ({size_gib:.2f} GiB, {fstype}"
        if label:
            desc += f", label={label}"
        if ptype:
            desc += f", {ptype}"
        desc += ")"
        if fstype.lower() == "ntfs":
            desc += " [possible Windows partition]"
        elif fstype.lower() == "crypto_luks":
            desc += " [encrypted LUKS volume]"
        elif label in DATA_LABELS:
            desc += " [VictorLinux data drive]"
        hints.append(desc)
    return hints


def find_victordata_drives(all_disks: list[dict[str, Any]], exclude_path: str | None = None) -> list[dict[str, Any]]:
    """Return existing VICTORDATA/TORIDATA partitions that will be reused in place and never formatted."""
    found: list[dict[str, Any]] = []
    for disk in all_disks:
        dpath = str(disk.get("path") or f"/dev/{disk.get('name', '')}")
        if exclude_path and dpath == exclude_path:
            continue
        for node in _walk_nodes(disk):
            lbl = (str(node.get("label") or "")).strip()
            if lbl in DATA_LABELS:
                found.append({
                    "disk_path": dpath,
                    "partition_path": str(node.get("path") or f"/dev/{node.get('name', '')}"),
                    "label": lbl,
                    "uuid": str(node.get("uuid") or ""),
                    "fstype": str(node.get("fstype") or ""),
                    "size_bytes": int(node.get("size") or 0),
                    "policy": "reused in place — never formatted",
                })
    return found


def _is_truthy_ro(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        return val != 0
    return str(val or "").strip().lower() in ("1", "true", "yes")


def refusal_reasons(
    disk: dict[str, Any],
    *,
    root_majmin: str | None = None,
    live_source_paths: tuple[str, ...] | list[str] = (),
    allow_loop: bool = False,
) -> list[str]:
    """Pure safety policy: return all reasons why disk MUST NOT be an install target."""
    reasons: list[str] = []
    dtype = str(disk.get("type") or "").lower()
    name = str(disk.get("name") or "")
    if name.startswith(EXCLUDED_NAME_PREFIXES):
        reasons.append(f"virtual or non-install device ({name})")
    if dtype == "loop":
        if not allow_loop:
            reasons.append("loop device refused unless --allow-loop test mode is enabled")
    elif dtype != "disk":
        reasons.append(f"not a whole disk (type={dtype or 'unknown'})")

    if _is_truthy_ro(disk.get("ro")):
        reasons.append("disk is read-only")

    phone_hit, phone_reason = is_phone_exposed(disk)
    if phone_hit:
        reasons.append(phone_reason)

    mps = all_mountpoints(disk)
    for mp in mps:
        if mp in LIVE_MEDIUM_MOUNTS:
            reasons.append(f"is the live boot/source medium ({mp})")
        if mp == "/" or mp == "[SWAP]" or mp.startswith(SYSTEM_MOUNT_PREFIXES):
            reasons.append(f"backs the running system ({mp})")
    if mps:
        reasons.append(f"disk has mounted partitions ({', '.join(mps)}); unmount before installing")

    for sp in live_source_paths:
        if not sp:
            continue
        for mp in mps:
            if mp != "/" and (sp == mp or sp.startswith(mp.rstrip("/") + "/")):
                reasons.append(f"backs live source path ({sp})")

    if root_majmin:
        for node in _walk_nodes(disk):
            if str(node.get("maj:min") or "") == root_majmin:
                reasons.append("backs the running root filesystem (major:minor match)")
                break

    labels = all_labels(disk)
    for lbl in labels:
        if lbl in DATA_LABELS:
            reasons.append(f"contains existing {lbl} drive (reused in place; installer never formats VICTORDATA)")

    serial = normalize_serial(disk)
    if not serial:
        reasons.append("disk has no hardware serial number (typed serial confirmation required)")

    size = int(disk.get("size") or 0)
    min_size = MIN_LOOP_DISK_BYTES if (allow_loop and dtype == "loop") else MIN_DISK_BYTES
    if size < min_size:
        reasons.append(
            f"disk too small ({size / GiB:.2f} GiB; minimum {min_size / GiB:.2f} GiB)"
        )

    return sorted(set(reasons))


def compute_gpt_layout(
    total_bytes: int,
    *,
    encrypt: bool = False,
    allow_loop: bool = False,
) -> dict[str, Any]:
    """Pure GPT partition layout for BIOS + UEFI GRUB with optional LUKS2 root."""
    min_size = MIN_LOOP_DISK_BYTES if allow_loop else MIN_DISK_BYTES
    if total_bytes < min_size:
        raise InstallerError(
            f"Target disk ({total_bytes / GiB:.2f} GiB) is smaller than the minimum "
            f"{min_size / GiB:.2f} GiB."
        )
    small_loop = allow_loop and total_bytes < 2 * GiB
    esp_bytes = LOOP_SMALL_ESP_BYTES if small_loop else ESP_BYTES
    boot_bytes = (LOOP_SMALL_BOOT_BYTES if small_loop else BOOT_BYTES) if encrypt else 0
    usable = align_down(total_bytes) - GPT_START_OFFSET - GPT_END_OVERHEAD
    root_bytes = align_down(usable - BIOS_GRUB_BYTES - esp_bytes - boot_bytes)
    min_root = 16 * MiB if allow_loop else 8 * GiB
    if root_bytes < min_root:
        raise InstallerError(
            f"Insufficient space for root partition ({root_bytes / MiB:.1f} MiB < {min_root / MiB:.1f} MiB)."
        )

    p1_start = GPT_START_OFFSET
    p1_end = p1_start + BIOS_GRUB_BYTES
    p2_start = p1_end
    p2_end = p2_start + esp_bytes
    root_start = p2_end + boot_bytes
    root_end = root_start + root_bytes
    root_number = 4 if encrypt else 3

    partitions = [
        {
            "number": 1,
            "role": "bios_grub",
            "gpt_type": "EF02",
            "name": "VICTORBIOS",
            "start_bytes": p1_start,
            "size_bytes": BIOS_GRUB_BYTES,
            "end_bytes": p1_end,
            "filesystem": None,
            "mountpoint": None,
            "flags": ["bios_grub"],
        },
        {
            "number": 2,
            "role": "efi",
            "gpt_type": "EF00",
            "name": "VICTOREFI",
            "start_bytes": p2_start,
            "size_bytes": esp_bytes,
            "end_bytes": p2_end,
            "filesystem": "vfat",
            "label": "VICTOREFI",
            "mountpoint": "/boot/efi",
            "flags": ["esp"],
        },
        {
            "number": root_number,
            "role": "root",
            "gpt_type": "8300",
            "name": "VICTORROOT",
            "start_bytes": root_start,
            "size_bytes": root_bytes,
            "end_bytes": root_end,
            "filesystem": "luks2+ext4" if encrypt else "ext4",
            "label": "VICTORROOT",
            "luks": {
                "enabled": True,
                "type": "luks2",
                "pbkdf": LUKS_PBKDF,
                "label": "VICTORLUKS",
                "mapper_name": LUKS_MAPPER_NAME,
            } if encrypt else {"enabled": False},
            "mountpoint": "/",
            "flags": [],
        },
    ]
    if encrypt:
        partitions.insert(2, {
            "number": 3,
            "role": "boot",
            "gpt_type": "8300",
            "name": "VICTORBOOT",
            "start_bytes": p2_end,
            "size_bytes": boot_bytes,
            "end_bytes": root_start,
            "filesystem": "ext4",
            "label": "VICTORBOOT",
            "mountpoint": "/boot",
            "flags": [],
        })
    return {
        "partition_table": "gpt",
        "total_bytes": total_bytes,
        "alignment_bytes": MiB,
        "encrypted_root": bool(encrypt),
        "bootloader": {
            "uefi": "grub-efi (x86_64-efi, --removable)",
            "bios": "grub-pc (i386-pc via EF02 bios_grub)",
            "secure_boot_supported": False,
        },
        "partitions": partitions,
    }


def required_confirmations(disk: dict[str, Any], *, encrypt: bool = False) -> dict[str, str | None]:
    serial = normalize_serial(disk)
    path = str(disk.get("path") or f"/dev/{disk.get('name', '')}")
    return {
        "confirm_serial": serial,
        "ack_erase": f"ERASE WHOLE DISK {serial}",
        "confirm_encrypt": f"ENCRYPT {path}" if encrypt else None,
    }


def validate_confirmations(
    plan: dict[str, Any],
    *,
    confirm_serial: str | None,
    ack_erase: str | None,
    confirm_encrypt: str | None = None,
    passphrase: str | None = None,
) -> None:
    """Validate all explicit user confirmations before any disk write."""
    if not plan.get("eligible"):
        reasons = "; ".join(plan.get("refusal_reasons") or ["ineligible target"])
        raise InstallerError(f"Target disk refused: {reasons}")

    req = plan["required_confirmations"]
    if (confirm_serial or "").strip() != req["confirm_serial"]:
        raise InstallerError(
            f"Typed disk serial does not match target serial ({req['confirm_serial']}). Nothing written."
        )
    if (ack_erase or "").strip() != req["ack_erase"]:
        raise InstallerError(
            f"Whole-disk erase acknowledgement must match exactly: {req['ack_erase']!r}. Nothing written."
        )
    if plan["layout"]["encrypted_root"]:
        if (confirm_encrypt or "").strip() != req["confirm_encrypt"]:
            raise InstallerError(
                f"Encryption confirmation must match exactly: {req['confirm_encrypt']!r}. Nothing written."
            )
        if not passphrase or len(passphrase) < MIN_PASSPHRASE_LEN:
            raise InstallerError(
                f"LUKS2 passphrase must be at least {MIN_PASSPHRASE_LEN} characters (supplied via stdin/fd only). Nothing written."
            )


def build_plan(
    target_path: str | None,
    all_disks: list[dict[str, Any]],
    *,
    encrypt: bool = False,
    root_majmin: str | None = None,
    live_source_paths: tuple[str, ...] | list[str] = (),
    allow_loop: bool = False,
) -> dict[str, Any]:
    """Pure dry-run planner. Writes nothing. Refuses default/missing target."""
    if not target_path or not str(target_path).strip():
        raise InstallerError("No target disk specified. VictorLinux never picks a default install disk.")

    target_norm = str(target_path).strip()
    disk = None
    for d in all_disks:
        dpath = str(d.get("path") or f"/dev/{d.get('name', '')}")
        if dpath == target_norm:
            disk = d
            break
    if disk is None:
        raise InstallerError(f"Target disk {target_norm} not found in block device list.")

    reasons = refusal_reasons(
        disk,
        root_majmin=root_majmin,
        live_source_paths=live_source_paths,
        allow_loop=allow_loop,
    )
    eligible = len(reasons) == 0
    layout = None
    if eligible:
        layout = compute_gpt_layout(int(disk.get("size") or 0), encrypt=encrypt, allow_loop=allow_loop)

    dpath = str(disk.get("path") or f"/dev/{disk.get('name', '')}")
    victordata = find_victordata_drives(all_disks, exclude_path=dpath)
    format_steps = (
        [
            f"Format {partition_path(dpath, 3)} as ext4 (VICTORBOOT, /boot: kernel and startup files, NOT encrypted)",
            f"Format {partition_path(dpath, 4)} as LUKS2 ({LUKS_PBKDF}) and inner ext4 (VICTORROOT)",
        ]
        if encrypt
        else [f"Format {partition_path(dpath, 3)} as ext4 (VICTORROOT)"]
    )
    destructive_steps = [
        f"Wipe all partition tables and signatures on {dpath}",
        f"Create new GPT partition table on {dpath} (BIOS boot 2 MiB, ESP FAT32, "
        f"{'unencrypted /boot, ' if encrypt else ''}Root)",
        f"Format {partition_path(dpath, 2)} as FAT32 (VICTOREFI)",
        *format_steps,
        f"Install VictorLinux Debian rootfs, /etc/fstab{', /etc/crypttab' if encrypt else ''}, and GRUB (UEFI + BIOS)",
    ]

    return {
        "schema_version": SCHEMA_VERSION,
        "mode": "dry-run",
        "scope": "spare-disk-only (no dual-boot resizing in v1)",
        "eligible": eligible,
        "refusal_reasons": reasons,
        "target": {
            "path": dpath,
            "name": str(disk.get("name") or ""),
            "model": (str(disk.get("model") or "")).strip(),
            "serial": normalize_serial(disk),
            "size_bytes": int(disk.get("size") or 0),
            "transport": str(disk.get("tran") or ""),
            "removable": bool(disk.get("rm")),
            "identity": disk_identity(disk),
            "existing_partitions": detect_existing_os_hints(disk),
            "mountpoints": all_mountpoints(disk),
        },
        "layout": layout,
        "victordata_drives_untouched": victordata,
        "destructive_steps": destructive_steps,
        "backup_warning": BACKUP_WARNING,
        "secure_boot_notice": SECURE_BOOT_NOTICE,
        "required_confirmations": required_confirmations(disk, encrypt=encrypt) if eligible else None,
    }


def format_fstab(root_uuid: str, efi_uuid: str, *, encrypt: bool = False, boot_uuid: str | None = None) -> str:
    """Generate UUID-based /etc/fstab for installed VictorLinux Debian."""
    if not root_uuid or not efi_uuid:
        raise InstallerError("root_uuid and efi_uuid are required for /etc/fstab")
    if encrypt and not boot_uuid:
        raise InstallerError("boot_uuid is required for the /boot line of an encrypted install")
    root_spec = f"/dev/mapper/{LUKS_MAPPER_NAME}" if encrypt else f"UUID={root_uuid}"
    boot_line = f"UUID={boot_uuid}  /boot      ext4  defaults           0  2\n" if boot_uuid else ""
    return (
        "# /etc/fstab: generated by VictorLinux Debian install-to-disk v1\n"
        f"{root_spec}  /          ext4  errors=remount-ro  0  1\n"
        f"{boot_line}"
        f"UUID={efi_uuid}  /boot/efi  vfat  umask=0077         0  1\n"
    )


def format_crypttab(luks_uuid: str) -> str:
    """Generate UUID-based /etc/crypttab for LUKS2 root."""
    if not luks_uuid:
        raise InstallerError("luks_uuid is required for /etc/crypttab")
    return (
        "# /etc/crypttab: generated by VictorLinux Debian install-to-disk v1\n"
        f"{LUKS_MAPPER_NAME} UUID={luks_uuid} none luks,discard\n"
    )


def sanitize_audit_record(obj: Any) -> Any:
    """Strip any secret-bearing keys before writing logs or returning diagnostics."""
    secret_words = ("passphrase", "password", "secret", "key_bytes", "token")
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            kl = str(k).lower()
            if any(w in kl for w in secret_words):
                out[k] = "[REDACTED]"
            else:
                out[k] = sanitize_audit_record(v)
        return out
    if isinstance(obj, list):
        return [sanitize_audit_record(x) for x in obj]
    return obj


# ---------------------------------------------------------------------------
# System inspection & gated executor
# ---------------------------------------------------------------------------


def current_root_majmin() -> str | None:
    try:
        st = os.stat("/")
        return f"{os.major(st.st_dev)}:{os.minor(st.st_dev)}"
    except OSError:
        return None


def _loop_backing_file(dev_name: str) -> str | None:
    path = f"/sys/block/{dev_name}/loop/backing_file"
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return None


def probe_disks(*, allow_loop: bool = False) -> list[dict[str, Any]]:
    """Run lsblk -J -b -O and return top-level block devices."""
    p = subprocess.run(
        ["lsblk", "-J", "-b", "-O"],
        capture_output=True,
        text=True,
        timeout=20,
    )
    if p.returncode != 0:
        raise InstallerError(f"lsblk failed: {p.stderr.strip()}")
    devs = json.loads(p.stdout).get("blockdevices", [])
    out: list[dict[str, Any]] = []
    for d in devs:
        dtype = str(d.get("type") or "").lower()
        name = str(d.get("name") or "")
        if dtype == "loop" and allow_loop:
            bf = _loop_backing_file(name)
            if bf and not d.get("serial"):
                d["serial"] = f"LOOP-{os.path.basename(bf)}"
            if bf:
                d["_loop_backing_file"] = bf
            out.append(d)
        elif dtype == "disk" and not name.startswith(EXCLUDED_NAME_PREFIXES):
            out.append(d)
    return out


def list_candidates(*, allow_loop: bool = False, all_disks: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    disks = all_disks if all_disks is not None else probe_disks(allow_loop=allow_loop)
    rmm = current_root_majmin()
    rows = []
    for d in disks:
        dpath = str(d.get("path") or f"/dev/{d.get('name', '')}")
        reasons = refusal_reasons(d, root_majmin=rmm, allow_loop=allow_loop)
        rows.append({
            "path": dpath,
            "model": (str(d.get("model") or "")).strip(),
            "serial": normalize_serial(d),
            "size_bytes": int(d.get("size") or 0),
            "transport": str(d.get("tran") or ""),
            "removable": bool(d.get("rm")),
            "identity": disk_identity(d),
            "existing_partitions": detect_existing_os_hints(d),
            "mountpoints": all_mountpoints(d),
            "eligible": len(reasons) == 0,
            "refusal_reasons": reasons,
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "disks": rows,
        "victordata_drives": find_victordata_drives(disks),
        "default_target": None,
        "backup_warning": BACKUP_WARNING,
        "secure_boot_notice": SECURE_BOOT_NOTICE,
    }


def _default_runner(cmd: list[str], *, stdin_bytes: bytes | None = None, check: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(
        cmd,
        input=stdin_bytes,
        capture_output=True,
        timeout=1800,
    )
    if check and p.returncode != 0:
        err = (p.stderr or p.stdout or b"").decode("utf-8", errors="replace").strip()
        raise InstallerError(f"command failed ({p.returncode}): {cmd[0]}: {err}")
    return p


def _blkid_uuid(dev: str, runner: Callable[..., subprocess.CompletedProcess]) -> str:
    p = runner(["blkid", "-s", "UUID", "-o", "value", dev], check=True)
    uuid = (p.stdout or b"").decode("utf-8", errors="replace").strip()
    if not uuid:
        raise InstallerError(f"blkid returned empty UUID for {dev}")
    return uuid


def execute_install(
    plan: dict[str, Any],
    *,
    confirm_serial: str,
    ack_erase: str,
    confirm_encrypt: str | None = None,
    passphrase: str | None = None,
    allow_loop: bool = False,
    source_rootfs: str | None = None,
    install_grub: bool = True,
    audit_log_path: str | None = None,
    runner: Callable[..., subprocess.CompletedProcess] = _default_runner,
    lsblk_fn: Callable[[], list[dict[str, Any]]] | None = None,
    root_majmin: str | None = None,
    mapper_name: str = LUKS_MAPPER_NAME,
    mount_root_dir: str | None = None,
) -> dict[str, Any]:
    """Execute a previously built dry-run plan after re-verifying all safeguards and identity."""
    validate_confirmations(
        plan,
        confirm_serial=confirm_serial,
        ack_erase=ack_erase,
        confirm_encrypt=confirm_encrypt,
        passphrase=passphrase,
    )

    target_path = plan["target"]["path"]
    target_identity = plan["target"]["identity"]
    encrypt = bool(plan["layout"]["encrypted_root"])

    # TOCTOU safeguard: re-read disk list and verify identity + refusal rules right before writing
    fresh_disks = lsblk_fn() if lsblk_fn is not None else probe_disks(allow_loop=allow_loop)
    fresh = None
    for d in fresh_disks:
        if str(d.get("path") or f"/dev/{d.get('name', '')}") == target_path:
            fresh = d
            break
    if fresh is None:
        raise InstallerError(f"Target disk {target_path} disappeared before write. Aborting.")
    if disk_identity(fresh) != target_identity:
        raise InstallerError(
            f"Target disk identity changed before write (expected {target_identity}, "
            f"got {disk_identity(fresh)}). Aborting with nothing written."
        )
    fresh_reasons = refusal_reasons(
        fresh,
        root_majmin=root_majmin if root_majmin is not None else current_root_majmin(),
        allow_loop=allow_loop,
    )
    if fresh_reasons:
        raise InstallerError(f"Target disk became ineligible before write: {'; '.join(fresh_reasons)}")

    # Extra hard safeguard for loop-device testing: backing file must be under /tmp/
    if str(fresh.get("type") or "").lower() == "loop":
        bf = fresh.get("_loop_backing_file") or _loop_backing_file(str(fresh.get("name") or ""))
        if not bf or not os.path.realpath(bf).startswith("/tmp/"):
            raise InstallerError(
                f"Refusing loop device {target_path}: backing file {bf!r} is not under /tmp/."
            )

    parts = {part["role"]: part for part in plan["layout"]["partitions"]}
    bios_mib = parts["bios_grub"]["size_bytes"] // MiB
    esp_mib = parts["efi"]["size_bytes"] // MiB
    boot = parts.get("boot")
    if encrypt and boot is None:
        raise InstallerError("Encrypted plan has no /boot partition; build a new plan. Nothing written.")
    p2 = partition_path(target_path, 2)
    boot_dev = partition_path(target_path, boot["number"]) if boot else None
    root_number = parts["root"]["number"]
    root_part = partition_path(target_path, root_number)
    boot_args = []
    if boot:
        boot_mib = boot["size_bytes"] // MiB
        boot_args = ["-n", f"{boot['number']}:0:+{boot_mib}M", "-t", f"{boot['number']}:8300",
                     "-c", f"{boot['number']}:VICTORBOOT"]

    # 1. Partition GPT (BIOS boot + ESP + /boot when encrypted + Root)
    runner(["wipefs", "-a", target_path], check=True)
    runner(["sgdisk", "--zap-all", target_path], check=True)
    runner([
        "sgdisk",
        "-n", f"1:2048:+{bios_mib}M", "-t", "1:EF02", "-c", "1:VICTORBIOS",
        "-n", f"2:0:+{esp_mib}M", "-t", "2:EF00", "-c", "2:VICTOREFI",
        *boot_args,
        "-n", f"{root_number}:0:0", "-t", f"{root_number}:8300", "-c", f"{root_number}:VICTORROOT",
        target_path,
    ], check=True)
    runner(["partprobe", target_path], check=False)
    runner(["udevadm", "settle"], check=False)

    # 2. Format EFI System Partition
    runner(["mkfs.vfat", "-F", "32", "-n", "VICTOREFI", p2], check=True)

    luks_opened = False
    mounted_efi = False
    mounted_boot = False
    mounted_root = False
    bound_dirs: list[str] = []
    temp_mnt_obj = None
    mnt = mount_root_dir

    try:
        # 3. Format Root (optional LUKS2 argon2id; passphrase piped on stdin, NEVER argv)
        if encrypt:
            pw_bytes = (passphrase or "").encode("utf-8")
            runner(
                [
                    "cryptsetup", "luksFormat",
                    "--type", "luks2",
                    "--pbkdf", LUKS_PBKDF,
                    "--label", "VICTORLUKS",
                    "--batch-mode",
                    "--key-file", "-",
                    root_part,
                ],
                stdin_bytes=pw_bytes,
                check=True,
            )
            runner(
                [
                    "cryptsetup", "open",
                    "--key-file", "-",
                    root_part,
                    mapper_name,
                ],
                stdin_bytes=pw_bytes,
                check=True,
            )
            luks_opened = True
            root_block = f"/dev/mapper/{mapper_name}"
            luks_uuid = _blkid_uuid(root_part, runner)
        else:
            root_block = root_part
            luks_uuid = None

        runner(["mkfs.ext4", "-F", "-L", "VICTORROOT", root_block], check=True)
        root_uuid = _blkid_uuid(root_block, runner)
        efi_uuid = _blkid_uuid(p2, runner)
        boot_uuid = None
        if boot_dev:
            runner(["mkfs.ext4", "-F", "-L", "VICTORBOOT", boot_dev], check=True)
            boot_uuid = _blkid_uuid(boot_dev, runner)

        # 4. Mount target root, then /boot (before the copy, so the kernel lands on it), then the ESP
        if mnt is None:
            temp_mnt_obj = tempfile.TemporaryDirectory(prefix="victor-install-", dir="/tmp")
            mnt = temp_mnt_obj.name
        runner(["mount", root_block, mnt], check=True)
        mounted_root = True

        if boot_dev:
            boot_dir = os.path.join(mnt, "boot")
            os.makedirs(boot_dir, exist_ok=True)
            runner(["mount", boot_dev, boot_dir], check=True)
            mounted_boot = True

        efi_dir = os.path.join(mnt, "boot", "efi")
        os.makedirs(efi_dir, exist_ok=True)
        runner(["mount", p2, efi_dir], check=True)
        mounted_efi = True

        # 5. Copy live rootfs if requested
        if source_rootfs:
            cmd = ["rsync", "-aHAX", "--numeric-ids"]
            for pat in RSYNC_EXCLUDES:
                cmd.extend(["--exclude", pat])
            src = source_rootfs.rstrip("/") + "/"
            cmd.extend([src, mnt.rstrip("/") + "/"])
            runner(cmd, check=True)

        # 6. Write /etc/fstab and (if encrypted) /etc/crypttab
        etc_dir = os.path.join(mnt, "etc")
        os.makedirs(etc_dir, exist_ok=True)
        with open(os.path.join(etc_dir, "fstab"), "w", encoding="utf-8") as f:
            f.write(format_fstab(root_uuid, efi_uuid, encrypt=encrypt, boot_uuid=boot_uuid))
        if encrypt and luks_uuid:
            with open(os.path.join(etc_dir, "crypttab"), "w", encoding="utf-8") as f:
                f.write(format_crypttab(luks_uuid))

        # 7. Prepare installed-target private data directory (never touches VICTORDATA drives)
        vl_etc = os.path.join(etc_dir, "victorlinux")
        os.makedirs(vl_etc, exist_ok=True)
        with open(os.path.join(vl_etc, "installed-preview"), "w", encoding="utf-8") as f:
            f.write("installed-by=victor-install-disk-v1\n")
        inst_data = os.path.join(mnt, "var", "lib", "victorlinux", "installed-data")
        os.makedirs(inst_data, mode=0o700, exist_ok=True)
        for sub in ("models", "chat", "settings", "images", "llama", "kali", "documents", "logs", "secrets"):
            os.makedirs(os.path.join(inst_data, sub), mode=0o700, exist_ok=True)

        # 8. Install GRUB for both UEFI and BIOS
        if install_grub:
            for d in ("dev", "proc", "sys"):
                dp = os.path.join(mnt, d)
                os.makedirs(dp, exist_ok=True)
                runner(["mount", "--bind", f"/{d}", dp], check=True)
                bound_dirs.append(dp)
            runner([
                "grub-install",
                "--target=x86_64-efi",
                f"--efi-directory={efi_dir}",
                f"--boot-directory={os.path.join(mnt, 'boot')}",
                "--removable",
                "--no-nvram",
            ], check=True)
            runner([
                "grub-install",
                "--target=i386-pc",
                f"--boot-directory={os.path.join(mnt, 'boot')}",
                target_path,
            ], check=True)
            runner(["chroot", mnt, "update-initramfs", "-u"], check=True)
            runner(["chroot", mnt, "update-grub"], check=True)

        result = {
            "schema_version": SCHEMA_VERSION,
            "status": "installed",
            "target": plan["target"],
            "encrypted_root": encrypt,
            "root_uuid": root_uuid,
            "efi_uuid": efi_uuid,
            "boot_uuid": boot_uuid,
            "luks_uuid": luks_uuid,
            "grub_installed": bool(install_grub),
            "victordata_drives_untouched": plan["victordata_drives_untouched"],
            "secure_boot_notice": SECURE_BOOT_NOTICE,
            "timestamp_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        }
    finally:
        for dp in reversed(bound_dirs):
            runner(["umount", dp], check=False)
        if mounted_efi and mnt:
            runner(["umount", os.path.join(mnt, "boot", "efi")], check=False)
        if mounted_boot and mnt:
            runner(["umount", os.path.join(mnt, "boot")], check=False)
        if mounted_root and mnt:
            runner(["umount", mnt], check=False)
        if luks_opened:
            runner(["cryptsetup", "close", mapper_name], check=False)
        if temp_mnt_obj is not None:
            temp_mnt_obj.cleanup()

    sanitized = sanitize_audit_record(result)
    if audit_log_path:
        os.makedirs(os.path.dirname(os.path.abspath(audit_log_path)), exist_ok=True)
        with open(audit_log_path, "w", encoding="utf-8") as f:
            json.dump(sanitized, f, indent=2)
    return sanitized


# ---------------------------------------------------------------------------
# Passphrase input & CLI (never accepts passphrase on argv)
# ---------------------------------------------------------------------------


def read_passphrase(*, use_stdin: bool = False, fd: int | None = None) -> str:
    """Read passphrase from fd, stdin, or interactive tty. Never from argv."""
    if fd is not None:
        with os.fdopen(os.dup(fd), "r", encoding="utf-8") as f:
            return f.readline().rstrip("\r\n")
    if use_stdin or not sys.stdin.isatty():
        return sys.stdin.readline().rstrip("\r\n")
    first = getpass.getpass("LUKS2 root passphrase (min 8 chars): ")
    second = getpass.getpass("Repeat LUKS2 root passphrase: ")
    if first != second:
        raise InstallerError("Passphrases do not match. Nothing written.")
    return first


def build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="victor-install-disk",
        description="VictorLinux Debian install-to-disk v1 (spare disk, GPT, optional LUKS2, GRUB UEFI+BIOS).",
    )
    p.add_argument("--json", action="store_true", help="Output JSON")
    p.add_argument("--allow-loop", action="store_true", help="Allow /tmp loop devices for disposable testing only")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List candidate disks, refusal reasons, and untouched VICTORDATA drives")

    pl = sub.add_parser("plan", help="Dry-run install plan preview (writes nothing)")
    pl.add_argument("--device", required=True, help="Target whole disk (e.g. /dev/sdb); no default")
    pl.add_argument("--encrypt", action="store_true", help="Plan optional LUKS2 (argon2id) encrypted root")

    ex = sub.add_parser("execute", help="Execute install-to-disk after explicit confirmations")
    ex.add_argument("--device", required=True, help="Target whole disk (e.g. /dev/sdb); no default")
    ex.add_argument("--encrypt", action="store_true", help="Encrypt root filesystem with LUKS2 (argon2id)")
    ex.add_argument("--confirm-serial", required=True, help="Exact hardware serial of target disk")
    ex.add_argument("--ack-erase", required=True, help="Exact phrase: ERASE WHOLE DISK <SERIAL>")
    ex.add_argument("--confirm-encrypt", default=None, help="Exact phrase: ENCRYPT <DEVICE> (required with --encrypt)")
    ex.add_argument("--passphrase-stdin", action="store_true", help="Read LUKS2 passphrase from stdin (never argv)")
    ex.add_argument("--passphrase-fd", type=int, default=None, help="Read LUKS2 passphrase from file descriptor N")
    ex.add_argument("--source-rootfs", default="/", help="Source rootfs directory to copy (default: /)")
    ex.add_argument("--skip-grub", action="store_true", help="Skip GRUB install (loop-device tests only)")
    ex.add_argument("--audit-log", default=None, help="Write sanitized JSON audit log to this path")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        if args.cmd == "list":
            res = list_candidates(allow_loop=args.allow_loop)
        elif args.cmd == "plan":
            disks = probe_disks(allow_loop=args.allow_loop)
            res = build_plan(
                args.device,
                disks,
                encrypt=args.encrypt,
                root_majmin=current_root_majmin(),
                allow_loop=args.allow_loop,
            )
        elif args.cmd == "execute":
            if os.geteuid() != 0:
                raise InstallerError("execute requires root privileges.")
            disks = probe_disks(allow_loop=args.allow_loop)
            plan = build_plan(
                args.device,
                disks,
                encrypt=args.encrypt,
                root_majmin=current_root_majmin(),
                allow_loop=args.allow_loop,
            )
            pw = None
            if args.encrypt:
                pw = read_passphrase(use_stdin=args.passphrase_stdin, fd=args.passphrase_fd)
            res = execute_install(
                plan,
                confirm_serial=args.confirm_serial,
                ack_erase=args.ack_erase,
                confirm_encrypt=args.confirm_encrypt,
                passphrase=pw,
                allow_loop=args.allow_loop,
                source_rootfs=args.source_rootfs if args.source_rootfs != "NONE" else None,
                install_grub=not args.skip_grub,
                audit_log_path=args.audit_log,
            )
        else:
            raise InstallerError(f"unknown command: {args.cmd}")
    except InstallerError as exc:
        print(f"victor-install-disk: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(res, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
