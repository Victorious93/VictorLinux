"""victor-ctl install: Debian install-to-disk v1 CLI extension (dry-run default, explicit confirmations)."""
import json
import os
import subprocess
import sys
from victorlib.common import VictorError
from victorlib import disk_installer

NAME = "install"


def register(sp):
    p = sp.add_parser("install", help="Install VictorLinux Debian to a spare/throwaway disk (v1)")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list", help="List candidate disks, refusal reasons, and untouched VICTORDATA drives")

    pl = sub.add_parser("plan", help="Dry-run install plan preview (writes nothing)")
    pl.add_argument("--device", required=True, help="Target whole disk (e.g. /dev/sdb); no default")
    pl.add_argument("--encrypt", action="store_true", help="Plan optional LUKS2 (argon2id) encrypted root")

    ex = sub.add_parser("execute", help="Execute spare-disk install after explicit confirmations")
    ex.add_argument("--device", required=True, help="Target whole disk; no default")
    ex.add_argument("--encrypt", action="store_true", help="Encrypt root with LUKS2 (argon2id)")
    ex.add_argument("--confirm-serial", required=True, help="Exact hardware serial of target disk")
    ex.add_argument("--ack-erase", required=True, help="Exact phrase: ERASE WHOLE DISK <SERIAL>")
    ex.add_argument("--confirm-encrypt", default=None, help="Exact phrase: ENCRYPT <DEVICE> (required with --encrypt)")
    ex.add_argument("--passphrase-stdin", action="store_true", help="Read LUKS2 passphrase from stdin (never argv)")
    ex.add_argument("--passphrase-fd", type=int, default=None, help="Read LUKS2 passphrase from file descriptor N")


def handle(a):
    try:
        if a.cmd == "list":
            return disk_installer.list_candidates()
        if a.cmd == "plan":
            disks = disk_installer.probe_disks()
            return disk_installer.build_plan(
                a.device,
                disks,
                encrypt=a.encrypt,
                root_majmin=disk_installer.current_root_majmin(),
            )
        if a.cmd == "execute":
            if os.geteuid() != 0:
                cmd = [
                    "pkexec", "/usr/local/bin/victor-install-disk", "execute",
                    "--device", a.device,
                    "--confirm-serial", a.confirm_serial,
                    "--ack-erase", a.ack_erase,
                ]
                stdin_data = None
                if a.encrypt:
                    cmd.append("--encrypt")
                    if a.confirm_encrypt:
                        cmd.extend(["--confirm-encrypt", a.confirm_encrypt])
                    cmd.append("--passphrase-stdin")
                    pw = disk_installer.read_passphrase(use_stdin=a.passphrase_stdin, fd=a.passphrase_fd)
                    stdin_data = (pw + "\n").encode("utf-8")
                p = subprocess.run(cmd, input=stdin_data, capture_output=True, timeout=1800)
                if p.returncode != 0:
                    err = (p.stderr or p.stdout or b"").decode("utf-8", errors="replace").strip()
                    raise VictorError(err or f"install failed ({p.returncode})")
                return json.loads((p.stdout or b"{}").decode("utf-8", errors="replace"))
            disks = disk_installer.probe_disks()
            plan = disk_installer.build_plan(
                a.device,
                disks,
                encrypt=a.encrypt,
                root_majmin=disk_installer.current_root_majmin(),
            )
            pw = None
            if a.encrypt:
                pw = disk_installer.read_passphrase(use_stdin=a.passphrase_stdin, fd=a.passphrase_fd)
            return disk_installer.execute_install(
                plan,
                confirm_serial=a.confirm_serial,
                ack_erase=a.ack_erase,
                confirm_encrypt=a.confirm_encrypt,
                passphrase=pw,
                source_rootfs="/",  # same as victor-install-disk: without it nothing is copied to the disk
            )
    except disk_installer.InstallerError as exc:
        raise VictorError(str(exc)) from exc
    raise VictorError(f"unknown install subcommand: {a.cmd}")
