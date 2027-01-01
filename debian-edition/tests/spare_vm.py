#!/usr/bin/env python3
"""End-to-end spare-disk install test: install from the live ISO onto a blank virtual disk, then boot that disk.

    spare_vm.py ISO OUTDIR [--only plain|encrypted]

Runs the shipped `victor-install-disk execute` inside the booted live ISO (the command the Install tab runs
through pkexec), then starts the installed disk by itself under BIOS and under UEFI. The loop-device unit test
skips GRUB and copies no system, so only this proves that an installed disk starts.

TEST-ONLY: after the install, one small unit is added to the installed disk so it reports on the serial port
that it reached userspace. The bootloader, kernel, initramfs, fstab and crypttab are left as installed.

Requires: qemu-system-x86_64, xorriso, OVMF, root. Needs KVM to finish in reasonable time.
"""
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # CI runs this with python3 -I

from install_auto_vm import firmware_args  # noqa: E402
from vm_test import RESULTS, VM, accel_args, extract_kernel, rec  # noqa: E402

DISK_SIZE = "24G"
SERIAL = "VICTORTEST0"  # VM() numbers its virtio disks
DEVICE = "/dev/vda"
PASSPHRASE = "83920174"  # digits only: a keypress that lands in the GRUB menu changes nothing
MARKER = "VICTOR-INSTALLED-BOOT"

MARKER_UNIT = f"""[Unit]
Description=TEST ONLY: report on the serial port that the installed disk reached userspace
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/bin/sh -c 'echo "{MARKER} root=$(findmnt -no SOURCE /)" > /dev/ttyS0'

[Install]
WantedBy=multi-user.target
"""


def install_command(encrypt):
    cmd = (f"/usr/local/bin/victor-install-disk execute --device {DEVICE} --confirm-serial {SERIAL} "
           f"--ack-erase {shlex.quote('ERASE WHOLE DISK ' + SERIAL)}")
    if encrypt:
        cmd = (f"printf '%s\\n' {PASSPHRASE} | {cmd} --encrypt "
               f"--confirm-encrypt {shlex.quote('ENCRYPT ' + DEVICE)} --passphrase-stdin")
    return cmd + " > /tmp/install.json 2> /tmp/install.err"


def add_marker_script(encrypt):
    """Shell that mounts the installed root (found by label) and enables the TEST-ONLY marker unit."""
    if encrypt:
        dev = "/dev/mapper/vmcheck"
        unlock = f"printf '%s' {PASSPHRASE} | cryptsetup open --key-file - \"$(blkid -L VICTORLUKS)\" vmcheck && "
        lock = " && cryptsetup close vmcheck"
    else:
        dev, unlock, lock = '"$(blkid -L VICTORROOT)"', "", ""
    wants = "/mnt/etc/systemd/system/multi-user.target.wants"
    return (f"{unlock}mount {dev} /mnt && "
            f"cat > /mnt/etc/systemd/system/victor-bootmarker.service <<'UNITEOF'\n{MARKER_UNIT}UNITEOF\n"
            f"mkdir -p {wants} && ln -s ../victor-bootmarker.service {wants}/ && du -shx /mnt && "
            f"sync && umount /mnt{lock}")


def install(iso, kern, work, disk, encrypt, label):
    vm = VM(iso, work, f"install-{label}", disks=[(disk, False)], net_restrict=True, kernel=kern)
    try:
        vm.connect()
        vm.sh("systemctl is-system-running --wait >/dev/null 2>&1", 300)
        rc, _ = vm.sh(install_command(encrypt), 2400)
        _rc, log = vm.sh("tail -c 1500 /tmp/install.err; echo; tail -c 600 /tmp/install.json")
        rec(f"{label}: victor-install-disk execute finishes", rc == 0, log)
        if rc != 0:
            print(log, flush=True)
            return False
        rc, o = vm.sh(add_marker_script(encrypt), 600)
        rec(f"{label}: installed root filesystem mounts and holds the system", rc == 0, o)
        print(f"{label}: installed size: {o}", flush=True)
        return rc == 0
    finally:
        vm.poweroff()


def boot_installed(work, out, disk, firmware, encrypt, label, timeout=600):
    """Start only the installed disk. For an encrypted disk, type the passphrase until the marker appears."""
    name = f"{label}-{firmware}"
    serial = f"{work}/{name}.serial.log"
    qmp = f"{work}/{name}.qmp"
    for path in (serial, qmp):
        if os.path.exists(path):
            os.unlink(path)
    variables_dir = Path(work) / name  # UEFI variables are per boot, so no run sees another disk's boot entries
    variables_dir.mkdir(exist_ok=True)
    cmd = ["qemu-system-x86_64", *accel_args(), "-machine", "q35", "-cpu", "max", "-smp", "4", "-m", "4096",
           "-display", "none", "-vga", "std", "-nic", "none", *firmware_args(firmware, variables_dir),
           "-drive", f"file={disk},format=raw,if=none,id=d0,snapshot=on",
           "-device", f"virtio-blk-pci,drive=d0,serial={SERIAL}",
           "-serial", f"file:{serial}", "-qmp", f"unix:{qmp},server=on,wait=off"]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(f"{work}/{name}.qemu.err", "w"))
    vm = VM.__new__(VM)
    vm.qmp = qmp
    seen = ""
    try:
        started = time.time()
        typed = started + 15  # first attempt 60 s after power-on, past firmware and the GRUB menu
        while time.time() - started < timeout and proc.poll() is None:
            time.sleep(5)
            if os.path.exists(serial):
                with open(serial, errors="replace") as handle:
                    lines = [line for line in handle.read().splitlines() if MARKER in line]
                if lines:
                    seen = lines[-1]
                    break
            if encrypt and time.time() - typed >= 45:
                vm.console_line(PASSPHRASE)
                typed = time.time()
        if proc.poll() is None:
            vm.screenshot(f"{out}/{name}.png")
    finally:
        proc.kill()
        proc.wait()
    expected = "root=/dev/mapper/" if encrypt else "root=/dev/vda"
    rec(f"{label}: the installed disk starts under {firmware.upper()}", expected in seen,
        seen or f"no boot marker within {timeout}s; see {name}.png")


def run(iso, out, only=None):
    os.makedirs(out, exist_ok=True)
    work = f"{out}/vm"
    os.makedirs(work, exist_ok=True)
    kern = extract_kernel(iso, f"{work}/k")
    for label, encrypt in (("plain", False), ("encrypted", True)):
        if only and only != label:
            continue
        disk = f"{work}/{label}.img"
        subprocess.run(["truncate", "-s", DISK_SIZE, disk], check=True)
        try:
            if install(iso, kern, work, disk, encrypt, label):
                for firmware in ("bios", "uefi"):
                    boot_installed(work, out, disk, firmware, encrypt, label)
        except Exception as exc:  # a crashed variant must not hide the other one
            rec(f"{label}: test run completed", False, exc)
        finally:
            if os.path.exists(disk):
                os.unlink(disk)
    with open(f"{out}/spare-disk-report.json", "w") as handle:
        json.dump(RESULTS, handle, indent=1)
    print(f"RESULT pass={sum(r['ok'] for r in RESULTS)} fail={sum(not r['ok'] for r in RESULTS)}")
    return 0 if RESULTS and all(r["ok"] for r in RESULTS) else 1


if __name__ == "__main__":
    if len(sys.argv) not in (3, 5) or (len(sys.argv) == 5 and sys.argv[3] != "--only"):
        sys.exit(__doc__)
    sys.exit(run(sys.argv[1], sys.argv[2], sys.argv[4] if len(sys.argv) == 5 else None))
