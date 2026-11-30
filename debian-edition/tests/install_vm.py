#!/usr/bin/env python3
"""Interactive, isolated installer acceptance VM. Never pass host block devices to QEMU."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys

class VMError(RuntimeError):
    pass

def regular(path):
    path = Path(path).absolute()
    if path.is_symlink() or not path.is_file() or not stat.S_ISREG(path.stat().st_mode):
        raise VMError("Expected a regular, non-symlink file: " + str(path))
    if "," in str(path) or "\n" in str(path) or "\r" in str(path):
        raise VMError("QEMU drive paths must not contain commas or line breaks")
    return path

def checked_iso(path):
    iso = regular(path)
    if "-installer-preview-" not in iso.name or iso.suffix != ".iso":
        raise VMError("Use a specifically labeled installer-preview ISO")
    checksum = regular(str(iso) + ".sha256").read_text().splitlines()
    if len(checksum) != 1:
        raise VMError("Expected a single ISO checksum")
    m = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", checksum[0])
    if not m or m[2] != iso.name:
        raise VMError("Checksum must name this exact ISO")
    with iso.open("rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    if digest != m[1].lower():
        raise VMError("ISO checksum mismatch")
    return iso

def private_dir(path, create=False):
    p = Path(path).absolute()
    if "," in str(p) or "\n" in str(p) or "\r" in str(p):
        raise VMError("Invalid work directory path")
    if create:
        p.mkdir(mode=0o700, parents=False, exist_ok=False)
    if p.is_symlink() or not p.is_dir():
        raise VMError("Expected a dedicated VM work directory")
    info = p.stat()
    if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) != 0o700:
        raise VMError("VM directory must belong to the current user and have mode 0700")
    return p

def command(args, **kw):
    return subprocess.run(args, check=True, **kw)

def prepare(args, run=command):
    iso = checked_iso(args.iso)
    code = regular(args.uefi_code) if args.firmware == "uefi" else None
    vars_template = regular(args.uefi_vars) if args.firmware == "uefi" else None
    p = private_dir(args.workdir, create=True)
    if vars_template:
        shutil.copyfile(vars_template, p / "vars.fd")
    run(["qemu-img", "create", "-f", "qcow2", str(p / "target.qcow2"), "32G"])
    state = {"firmware": args.firmware, "uefi_code": str(code) if code else None}
    (p / "vm.json").write_text(json.dumps(state) + "\n")
    return p, state, iso

def check_disk(p, run=command):
    disk = regular(p / "target.qcow2")
    info = json.loads(run(["qemu-img", "info", "--output=json", "-f", "qcow2", str(disk)],
                          capture_output=True, text=True).stdout)
    specific = info.get("format-specific", {}).get("data", {})
    if (info.get("format") != "qcow2" or info.get("virtual-size") != 32 * 1024**3
            or info.get("backing-filename") or info.get("full-backing-filename")
            or specific.get("data-file") or specific.get("external-data-file")):
        raise VMError("Not the expected standalone 32 GiB test disk")
    return disk

def qemu_args(p, state, disk, iso=None, kvm=False):
    # No USB, host filesystem, networking, or physical block-device passthrough.
    args = ["qemu-system-x86_64", "-machine", "q35", "-accel", "kvm" if kvm else "tcg",
            "-cpu", "host" if kvm else "max", "-m", "4096", "-smp", "4", "-display", "gtk",
            "-nic", "none", "-no-reboot",
            "-drive", f"file={disk},format=qcow2,if=none,id=target",
            "-device", "virtio-blk-pci,drive=target,serial=VICTORINSTALLTEST"]
    if state["firmware"] == "uefi":
        code = regular(state["uefi_code"])
        variables = regular(p / "vars.fd")
        args += ["-drive", f"if=pflash,format=raw,readonly=on,file={code}",
                 "-drive", f"if=pflash,format=raw,file={variables}"]
    elif state["firmware"] != "bios":
        raise VMError("Unknown firmware")
    if iso:
        args += ["-drive", f"file={iso},media=cdrom,readonly=on,format=raw", "-boot", "order=d"]
    else:
        args += ["-boot", "order=c"]
    return args

def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    i = sub.add_parser("install", help="new disposable VM; never overwrites an existing directory")
    i.add_argument("iso"); i.add_argument("workdir"); i.add_argument("--firmware", choices=["bios", "uefi"], default="bios")
    i.add_argument("--uefi-code"); i.add_argument("--uefi-vars")
    b = sub.add_parser("boot", help="boot only the previously created virtual disk, without the ISO")
    b.add_argument("workdir")
    a = parser.parse_args(argv)
    try:
        if os.geteuid() == 0:
            raise VMError("Run as an unprivileged desktop user, never root")
        if a.action == "install":
            if a.firmware == "uefi" and not (a.uefi_code and a.uefi_vars):
                raise VMError("UEFI requires matching OVMF code and variables files")
            p, state, iso = prepare(a)
        else:
            p = private_dir(a.workdir)
            state = json.loads(regular(p / "vm.json").read_text())
            iso = None
        disk = check_disk(p)
        print("Starting isolated " + state["firmware"] + " VM; only its disposable disk is writable.", flush=True)
        command(qemu_args(p, state, disk, iso, os.access("/dev/kvm", os.R_OK | os.W_OK)))
        return 0
    except (VMError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as e:
        print("ERROR: " + str(e), file=sys.stderr)
        return 2

if __name__ == "__main__":
    raise SystemExit(main())
