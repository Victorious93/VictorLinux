#!/usr/bin/env python3
"""CI-only unattended install check of the installer-preview ISO. Work by Victorious.

TEST-ONLY. This is not how an owner installs VictorLinux, and it does not replace the interactive gate in
docs/VICTORLINUX_REMAINING_WORK.md (install_vm.py, where a person chooses the disk and the password).

What it does, on a throwaway 32 GiB qcow2 disk and with no network device in the guest:
1. Boots Debian Installer from the ISO's own /install/vmlinuz and /install/initrd.gz. The shipped preseed is read out of that
   initrd and kept unchanged; a TEST-ONLY block is appended after it that answers the questions the shipped preseed leaves to
   the person: the disk (/dev/vda, the only disk), partitioning, a random one-run owner password, and a serial console for
   the installed system. The shipped late_command (victor-install-finalize) still runs.
2. Boots the installed disk alone (no ISO, no -kernel), logs in on the serial console as victor and runs
   victor-installed-verify --record, then shuts the guest down over ACPI.
3. With --upgrade-packages DIR (the build's own victorlinux-*.deb): boots it again with a small read-only disk that holds
   NEWER copies of those packages (same files, a higher version and one marker file, made here), installs them with
   dpkg as an owner would, and checks the new version, the marker, that a file in the owner's data is untouched, that
   dpkg finds no changed or missing packaged file before and after, and that victor-installed-verify still passes.
4. Boots it again and runs victor-installed-verify --verify-reboot, which needs a new boot id.

The password is generated per run and never printed; it is typed only at the login prompt, which does not echo it. The
appended preseed adds console=ttyS0 to the installed kernel command line, which a real install does not have.

  install_auto_vm.py ISO OUTDIR [--firmware bios|uefi] [--upgrade-packages DIR]
"""
import argparse
import gzip
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
import uuid
import zlib

RESULTS = []
INSTALL_TIMEOUT = 60 * 60
BOOT_TIMEOUT = 20 * 60
OVMF_CODE = ("/usr/share/OVMF/OVMF_CODE_4M.fd", "/usr/share/OVMF/OVMF_CODE.fd")
OVMF_VARS = ("/usr/share/OVMF/OVMF_VARS_4M.fd", "/usr/share/OVMF/OVMF_VARS.fd")


class InstallTestError(RuntimeError):
    pass


def rec(name, ok, detail=""):
    RESULTS.append({"check": name, "ok": bool(ok), "detail": str(detail)[:800]})
    print(("PASS " if ok else "FAIL ") + name + (f"  [{str(detail)[:300]}]" if detail and not ok else ""), flush=True)


# ---------------------------------------------------------------- initrd and preseed (pure functions, unit-tested)

def _align4(n):
    return (4 - n % 4) % 4


def cpio_newc(entries):
    """A newc cpio archive of regular files. `entries` maps a relative name to bytes."""
    out = bytearray()
    ino = 1000
    for name, data in list(entries.items()) + [("TRAILER!!!", b"")]:
        raw = name.encode() + b"\0"
        mode = 0o100644 if name != "TRAILER!!!" else 0
        fields = [ino, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(raw), 0]
        out += b"070701" + b"".join(b"%08X" % f for f in fields) + raw
        out += b"\0" * _align4(110 + len(raw))
        out += data + b"\0" * _align4(len(data))
        ino += 1
    return bytes(out)


def cpio_read(blob, wanted):
    """Return the contents of `wanted` from an uncompressed newc cpio archive, or None. Later entries win, as in the kernel."""
    found = None
    pos = 0
    while pos + 110 <= len(blob):
        magic = blob[pos:pos + 6]
        if magic not in (b"070701", b"070702"):
            if blob[pos:pos + 1] == b"\0":          # padding between concatenated archives
                pos += 1
                continue
            raise InstallTestError("initrd is not a newc cpio archive")
        fields = [int(blob[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        size, namesize = fields[6], fields[11]
        name_start = pos + 110
        name = blob[name_start:name_start + namesize - 1].decode(errors="replace")
        data_start = name_start + namesize + _align4(110 + namesize)
        data = blob[data_start:data_start + size]
        pos = data_start + size + _align4(size)
        if name == "TRAILER!!!":
            continue
        if name.lstrip("./") == wanted.lstrip("./"):
            found = bytes(data)
    return found


def gunzip_all(data):
    """Decompress one or more concatenated gzip members."""
    out = bytearray()
    while data:
        d = zlib.decompressobj(16 + 15)
        out += d.decompress(data)
        data = d.unused_data
        while data[:1] == b"\0":
            data = data[1:]
    return bytes(out)


def test_preseed(shipped, password_hash, firmware):
    """The shipped preseed, unchanged, followed by the TEST-ONLY answers for one throwaway disk."""
    if "victor-install-finalize" not in shipped or "passwd/username string victor" not in shipped:
        raise InstallTestError("the ISO's preseed is not the VictorLinux installer-preview preseed")
    for forbidden in ("partman", "user-password", "grub-installer/bootdev"):
        if forbidden in shipped:
            raise InstallTestError(f"the shipped preseed already answers {forbidden}; the interactive design changed")
    lines = [
        "",
        "# ---- TEST-ONLY answers appended by debian-edition/tests/install_auto_vm.py (throwaway CI VM disk) ----",
        # Diagnostics for the CI log: copy the installer's syslog (with debconf questions) to the second serial port.
        # The copy must not keep any of the installer's descriptors open (stdin or the debconf pipes), or the installer
        # waits for it forever.
        "d-i preseed/early_command string sh -c 'exec </dev/null >/dev/ttyS1 2>&1 3>&- 4>&- 5>&- 6>&- 7>&- 8>&- 9>&-; "
        "tail -n +1 -f /var/log/syslog &'",
        "d-i debian-installer/locale string en_US.UTF-8",
        "d-i keyboard-configuration/xkb-keymap select us",
        "d-i netcfg/enable boolean false",
        "d-i netcfg/get_hostname string victorlinux",
        "d-i netcfg/get_domain string",
        "d-i hw-detect/load_firmware boolean false",
        "d-i clock-setup/utc boolean true",
        "d-i clock-setup/ntp boolean false",
        "d-i time/zone string UTC",
        "d-i passwd/user-fullname string victor",
        "d-i passwd/user-password-crypted password " + password_hash,
        "d-i user-setup/encrypt-home boolean false",
        "d-i partman-auto/disk string /dev/vda",
        "d-i partman-auto/method string regular",
        "d-i partman-auto/choose_recipe select atomic",
        "d-i partman-lvm/device_remove_lvm boolean true",
        "d-i partman-md/device_remove_md boolean true",
        "d-i partman-partitioning/confirm_write_new_label boolean true",
        "d-i partman/choose_partition select finish",
        "d-i partman/confirm boolean true",
        "d-i partman/confirm_nooverwrite boolean true",
        "d-i apt-setup/use_mirror boolean false",
        "d-i apt-setup/cdrom/set-first boolean false",
        "d-i apt-setup/cdrom/set-next boolean false",
        "d-i apt-setup/cdrom/set-failed boolean false",
        "d-i apt-setup/services-select multiselect",
        "d-i pkgsel/run_tasksel boolean false",
        "d-i pkgsel/upgrade select none",
        "d-i pkgsel/update-policy select none",
        "popularity-contest popularity-contest/participate boolean false",
        "d-i grub-installer/only_debian boolean true",
        "d-i grub-installer/with_other_os boolean false",
        "d-i grub-installer/bootdev string /dev/vda",
        "d-i debian-installer/add-kernel-opts string console=tty0 console=ttyS0,115200n8",
        "d-i finish-install/reboot_in_progress note",
        "d-i debian-installer/exit/poweroff boolean true",
    ]
    if firmware == "uefi":
        lines += ["d-i grub-installer/force-efi-extra-removable boolean true"]
    else:
        lines += ["d-i partman-efi/non_efi_system boolean true"]
    return shipped.rstrip("\n") + "\n" + "\n".join(lines) + "\n"


def password_hash(password):
    r = subprocess.run(["openssl", "passwd", "-6", "-stdin"], input=password, text=True, capture_output=True, check=True)
    value = r.stdout.strip()
    if not value.startswith("$6$"):
        raise InstallTestError("openssl did not return a SHA-512 crypt hash")
    return value


# ---------------------------------------------------------------- QEMU

def accel():
    return ["-accel", "kvm", "-cpu", "host"] if os.access("/dev/kvm", os.R_OK | os.W_OK) else ["-accel", "tcg", "-cpu", "max"]


def firmware_args(firmware, work):
    if firmware == "bios":
        return []
    code = next((p for p in OVMF_CODE if os.path.exists(p)), None)
    vars_template = next((p for p in OVMF_VARS if os.path.exists(p)), None)
    if not code or not vars_template:
        raise InstallTestError("OVMF code and variables files are not installed")
    variables = work / "vars.fd"
    if not variables.exists():
        shutil.copyfile(vars_template, variables)
    return ["-drive", f"if=pflash,format=raw,readonly=on,file={code}", "-drive", f"if=pflash,format=raw,file={variables}"]


def base_qemu(work, firmware, disk, extra=None):
    cmd = ["qemu-system-x86_64", "-machine", "q35", *accel(), "-smp", "4", "-m", "4096", "-display", "none",
           "-vga", "std", "-nic", "none", "-no-reboot", *firmware_args(firmware, work),
           "-drive", f"file={disk},format=qcow2,if=none,id=target",
           "-device", "virtio-blk-pci,drive=target,serial=VICTORINSTALLCI",
           "-object", "rng-random,id=rng0,filename=/dev/urandom", "-device", "virtio-rng-pci,rng=rng0"]
    if extra:                                       # read-only second disk (the upgrade packages); /dev/vdb in the guest
        cmd += ["-drive", f"file={extra},format=raw,if=none,id=upd,readonly=on",
                "-device", "virtio-blk-pci,drive=upd,serial=VICTORUPGRADE"]
    return cmd


def extract_installer(iso, work):
    for name in ("vmlinuz", "initrd.gz"):
        subprocess.run(["xorriso", "-osirrox", "on", "-indev", str(iso), "-extract", f"/install/{name}", str(work / name)],
                       check=True, capture_output=True)
    return work / "vmlinuz", work / "initrd.gz"


def install(iso, work, firmware, password):
    kernel, initrd = extract_installer(iso, work)
    shipped = cpio_read(gunzip_all(initrd.read_bytes()), "preseed.cfg")
    rec("the ISO's installer carries the shipped preseed", shipped is not None)
    if shipped is None:
        raise InstallTestError("no preseed.cfg in the ISO's /install/initrd.gz")
    seed = test_preseed(shipped.decode(), password_hash(password), firmware)
    combined = work / "initrd-test.gz"
    combined.write_bytes(initrd.read_bytes() + gzip.compress(cpio_newc({"preseed.cfg": seed.encode()})))
    disk = work / "target.qcow2"
    subprocess.run(["qemu-img", "create", "-f", "qcow2", str(disk), "32G"], check=True, capture_output=True)
    log = work / "install.serial.log"
    syslog = work / "install.syslog.log"
    cmd = base_qemu(work, firmware, disk) + [
        "-kernel", str(kernel), "-initrd", str(combined),
        "-append", "auto=true priority=critical preseed/file=/preseed.cfg locale=en_US.UTF-8 keymap=us DEBCONF_DEBUG=5 "
                   "DEBIAN_FRONTEND=text console=ttyS0,115200n8",
        "-drive", f"file={iso},media=cdrom,readonly=on,if=ide", "-serial", f"file:{log}", "-serial", f"file:{syslog}"]
    t0 = time.time()
    with open(work / "install.qemu.err", "w") as err:
        p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
        stalled = watch_install(p, syslog)
        if stalled:
            p.kill()
            p.wait()
            print_syslog_tail(syslog)
            rec("unattended install finished and powered off", False, stalled)
            return None
        code = p.returncode
    if code != 0:
        print_syslog_tail(syslog)
    rec("unattended install finished and powered off", code == 0, f"exit {code} after {time.time() - t0:.0f}s")
    return disk if code == 0 else None


STALL_SECONDS = 15 * 60


def watch_install(p, syslog, clock=time.monotonic, sleep=time.sleep):
    """Wait for the installer VM to exit. Return None when it did, or why it was stopped: a failed preseed command
    (the installer then waits on an error dialog), no new installer log for STALL_SECONDS, or INSTALL_TIMEOUT."""
    start = last_change = clock()
    last_size = -1
    while p.poll() is None:
        now = clock()
        size = syslog.stat().st_size if syslog.exists() else 0
        if size != last_size:
            last_size, last_change = size, now
        if size and b"preseed/command_failed" in syslog.read_bytes()[-65536:]:
            return "a preseed command failed (preseed/command_failed); see the installer syslog above"
        if now - last_change > STALL_SECONDS:
            return f"the installer log did not change for {STALL_SECONDS}s; it is waiting at a prompt"
        if now - start > INSTALL_TIMEOUT:
            return f"timed out after {INSTALL_TIMEOUT}s"
        sleep(10)
    return None


def print_syslog_tail(path, lines=120):
    """The installer's last syslog lines, for the CI log. Lines that carry a password value are left out."""
    if not path.exists():
        print("no installer syslog was captured", flush=True)
        return
    text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", path.read_text(errors="replace"))
    # Keep error messages that mention passwords (they explain failures); drop only lines that could carry a value.
    kept = [l for l in text.splitlines() if "$6$" not in l and "user-password" not in l and "passwd/root-password" not in l]
    print("---- installer syslog (last %d lines) ----" % lines, flush=True)
    print("\n".join(kept[-lines:]), flush=True)
    print("---- end installer syslog ----", flush=True)


class SerialGuest:
    """The installed system booted from its own disk; one serial console, read through a socket."""

    def __init__(self, work, firmware, disk, name, extra=None):
        self.work, self.name = work, name
        self.sock_path = work / f"{name}.serial.sock"
        self.qmp_path = work / f"{name}.qmp"
        for p in (self.sock_path, self.qmp_path):
            if p.exists():
                p.unlink()
        self.log = work / f"{name}.serial.log"
        cmd = base_qemu(work, firmware, disk, extra) + [
            "-boot", "order=c",
            "-chardev", f"socket,id=s0,path={self.sock_path},server=on,wait=off,logfile={self.log},logappend=off",
            "-serial", "chardev:s0", "-qmp", f"unix:{self.qmp_path},server=on,wait=off"]
        self.p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(work / f"{name}.qemu.err", "w"))
        self.s = None
        self.buf = ""

    def _recv(self, wait=1.0):
        self.s.settimeout(wait)
        try:
            data = self.s.recv(65536)
        except (socket.timeout, OSError):
            return ""
        text = data.decode(errors="replace")
        self.buf += text
        return text

    def wait_for(self, pattern, timeout):
        t0 = time.time()
        while time.time() - t0 < timeout:
            if self.p.poll() is not None:
                raise InstallTestError(f"QEMU exited during {self.name}")
            if re.search(pattern, self.buf):
                return time.time() - t0
            self._recv()
        raise InstallTestError(f"'{pattern}' not seen on the {self.name} console; tail: {self.buf[-800:]}")

    def connect(self, timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            try:
                s = socket.socket(socket.AF_UNIX)
                s.connect(str(self.sock_path))
                self.s = s
                return
            except OSError:
                time.sleep(1)
        raise InstallTestError("could not attach to the serial console")

    def send(self, text):
        self.s.sendall(text.encode())

    def login(self, password):
        self.connect()
        booted = None
        t0 = time.time()
        while time.time() - t0 < BOOT_TIMEOUT:
            try:
                booted = self.wait_for(r"login: ?$|login: ", 30)
                break
            except InstallTestError:
                if self.p.poll() is not None:
                    raise
                self.send("\n")
        if booted is None:
            raise InstallTestError("no login prompt on the installed system's serial console; tail: " + self.buf[-800:])
        self.buf = ""
        self.send("victor\n")
        self.wait_for(r"[Pp]assword: ?", 60)
        self.buf = ""
        self.send(password + "\n")                 # the login prompt does not echo it
        self.wait_for(r"\$ ?$|\$ ", 90)
        self.send("stty -echo; export PS1='' TERM=dumb; unset PROMPT_COMMAND\n")
        time.sleep(2)
        self._recv(2)
        return time.time() - t0

    def sh(self, cmd, timeout=120):
        tag = uuid.uuid4().hex[:8]
        while self._recv(0.5):
            pass
        self.buf = ""
        self.send(f"{cmd}\necho __END_{tag}_$?__\n")
        t0 = time.time()
        while time.time() - t0 < timeout:
            self._recv()
            m = re.search(rf"__END_{tag}_(\d+)__", self.buf)
            if m:
                return int(m.group(1)), self.buf.split(f"__END_{tag}_")[0].strip()
        return 124, self.buf[-500:]

    def sudo_sh(self, cmd, password, timeout=300):
        """Run cmd as root with the owner's sudo. The password is typed on its own line after sudo starts, never placed on a
        command line; the console does not echo it (stty -echo) and the command's stdin is /dev/null."""
        tag = uuid.uuid4().hex[:8]
        while self._recv(0.5):
            pass
        self.buf = ""
        self.send(f"sudo -S -p '' sh -c {shlex.quote(cmd + ' </dev/null')}; echo __END_{tag}_$?__\n")
        time.sleep(2)
        self.send(password + "\n")
        t0 = time.time()
        while time.time() - t0 < timeout:
            self._recv()
            m = re.search(rf"__END_{tag}_(\d+)__", self.buf)
            if m:
                return int(m.group(1)), self.buf.split(f"__END_{tag}_")[0].strip()
        return 124, self.buf[-500:]

    def powerdown(self, timeout=300):
        try:
            q = socket.socket(socket.AF_UNIX)
            q.connect(str(self.qmp_path))
            q.settimeout(10)
            q.recv(4096)
            q.sendall(b'{"execute":"qmp_capabilities"}\n')
            q.recv(4096)
            q.sendall(b'{"execute":"system_powerdown"}\n')
            q.recv(4096)
            q.close()
        except OSError:
            pass
        try:
            return self.p.wait(timeout) == 0
        except subprocess.TimeoutExpired:
            self.p.kill()
            self.p.wait()
            return False


def verify_json(out):
    m = re.search(r"\{.*\}", out, re.S)
    if not m:
        return None
    try:
        return json.loads(m.group(0))
    except ValueError:
        return None


def installed_boot(work, firmware, disk, password, name, verify_flag):
    guest = SerialGuest(work, firmware, disk, name)
    try:
        t = guest.login(password)
        rec(f"{name}: the installed disk boots to a serial login and victor can sign in", True, f"{t:.0f}s")
        rc, o = guest.sh("grep -c 'boot=live' /proc/cmdline || true; findmnt -n -o SOURCE,FSTYPE /")
        rec(f"{name}: root is the installed disk, not the live image", "/dev/vda" in o and "squashfs" not in o, o)
        rc, o = guest.sh("command -v victor vl; victor --version")
        rec(f"{name}: VictorCLI is installed and `victor --version` runs",
            rc == 0 and "/usr/local/bin/victor" in o and re.search(r"(?m)^victor \d+\.\d+\.\d+\s*$", o) is not None, o[-300:])
        rc, o = guest.sh(f"/usr/local/lib/victorlinux/victor-installed-verify {verify_flag}", 120)
        result = verify_json(o)
        (work.parent / f"{name}-verify.json").write_text(json.dumps(result if result is not None else {"raw": o[-2000:]}, indent=1))
        checks = result.get("checks") if isinstance(result, dict) else None
        failed = sorted(k for k, v in checks.items() if not v) if isinstance(checks, dict) else ["no checks in output"]
        passed = isinstance(result, dict) and result.get("passed") is True
        rec(f"{name}: victor-installed-verify {verify_flag}", rc == 0 and passed and not failed,
            f"exit {rc}; failed: {failed}; error: {(result or {}).get('error') if isinstance(result, dict) else o[-300:]}")
        if verify_flag == "--record":
            rc, o = guest.sh("ss -ltnH | awk '{print $4}'")
            rec(f"{name}: nothing listening on a non-loopback address", not re.search(r"(0\.0\.0\.0|\*|\[::\]):\d+", o), o)
            rc, o = guest.sh("systemctl --failed --no-legend --plain | awk '{print $1}'")
            rec(f"{name}: no failed units", o.strip() == "", o)
    except InstallTestError as e:
        rec(f"{name}: boot and checks completed", False, e)
    finally:
        rec(f"{name}: ACPI shutdown finishes", guest.powerdown())


UPGRADE_MARKER = "usr/local/lib/victorlinux/.victor-upgrade-test"


def deb_field(deb, field):
    return subprocess.run(["dpkg-deb", "-f", str(deb), field], check=True, capture_output=True, text=True).stdout.strip()


def verify_clean(rc, out):
    """`dpkg --verify` prints one line per changed or missing file (e.g. '??5?????? c /etc/x', 'missing   /usr/y')."""
    return rc == 0 and not [l for l in out.splitlines() if l.strip()]


def make_newer_packages(pkg_dir, work):
    """Rebuild the build's own packages with a higher version, plus one marker file in core. Returns (iso, versions)."""
    debs = sorted(Path(pkg_dir).glob("victorlinux-*_all.deb"))
    names = {deb_field(d, "Package"): d for d in debs}
    if "victorlinux-core" not in names or "victorlinux-installed" not in names:
        raise InstallTestError(f"{pkg_dir} must hold victorlinux-core and victorlinux-installed (found {sorted(names)})")
    old = deb_field(names["victorlinux-core"], "Version")
    new = old + "+upgradetest1"
    out = work / "upgrade"
    if out.exists():
        shutil.rmtree(out)
    out.mkdir()
    for name, deb in names.items():
        root = work / f"unpack-{name}"
        if root.exists():
            shutil.rmtree(root)
        subprocess.run(["dpkg-deb", "-R", str(deb), str(root)], check=True, capture_output=True)
        control = root / "DEBIAN" / "control"
        text = control.read_text().replace(f"Version: {old}\n", f"Version: {new}\n")
        text = text.replace(f"victorlinux-core (= {old})", f"victorlinux-core (= {new})")
        if f"Version: {new}" not in text:
            raise InstallTestError(f"could not raise the version of {name}")
        control.write_text(text)
        if name == "victorlinux-core":
            marker = root / UPGRADE_MARKER
            marker.write_text(new + "\n")
            os.chmod(marker, 0o644)
        subprocess.run(["dpkg-deb", "--root-owner-group", "-Zxz", "-b", str(root), str(out / f"{name}_{new}_all.deb")],
                       check=True, capture_output=True)
        shutil.rmtree(root)
    iso = work / "upgrade.iso"
    subprocess.run(["xorriso", "-as", "mkisofs", "-quiet", "-V", "VICTORUPG", "-r", "-o", str(iso), str(out)],
                   check=True, capture_output=True)
    return iso, old, new


def upgrade_boot(work, firmware, disk, password, name, upd_iso, old, new):
    guest = SerialGuest(work, firmware, disk, name, extra=upd_iso)
    try:
        guest.login(password)
        rc, o = guest.sh("unset HISTFILE; dpkg-query -W -f='${Version}' victorlinux-core")
        rec(f"{name}: the installed PC has the build's victorlinux-core", o.strip().endswith(old), o[-200:])
        # as root: some packaged files are root-only (victor-owner-setup is 0700), and dpkg reports '?' for what it cannot read
        rc, o = guest.sudo_sh("dpkg --verify victorlinux-core victorlinux-installed", password)
        rec(f"{name}: before the upgrade, dpkg finds no changed or missing packaged file", verify_clean(rc, o), o[-400:])
        keep = "/var/lib/victorlinux/installed-data/documents/upgrade-keep.txt"
        guest.sh(f"printf 'owner data %s\\n' {uuid.uuid4().hex} > {keep}; sha256sum {keep} > /tmp/keep.sum")
        rc, o = guest.sudo_sh("mkdir -p /mnt/victor-upgrade && mount -o ro /dev/vdb /mnt/victor-upgrade && "
                              "dpkg -i /mnt/victor-upgrade/victorlinux-core_*.deb /mnt/victor-upgrade/victorlinux-installed_*.deb; "
                              "r=$?; umount /mnt/victor-upgrade; exit $r", password)
        rec(f"{name}: dpkg installs the newer VictorLinux packages in place", rc == 0, o[-600:])
        rc, o = guest.sh("dpkg-query -W -f='${Version} ${Status}\\n' victorlinux-core victorlinux-installed")
        rec(f"{name}: both packages now report the new version", o.count(new + " install ok installed") == 2, o[-300:])
        rc, o = guest.sh(f"cat /{UPGRADE_MARKER}")
        rec(f"{name}: a file only the new package has is in place", o.strip().endswith(new), o[-200:])
        rc, o = guest.sh("sha256sum -c /tmp/keep.sum")
        rec(f"{name}: the owner's data is untouched by the upgrade", rc == 0, o[-200:])
        # as root: some packaged files are root-only (victor-owner-setup is 0700), and dpkg reports '?' for what it cannot read
        rc, o = guest.sudo_sh("dpkg --verify victorlinux-core victorlinux-installed", password)
        rec(f"{name}: after the upgrade, dpkg finds no changed or missing packaged file", verify_clean(rc, o), o[-400:])
        rc, o = guest.sh("/usr/local/lib/victorlinux/victor-installed-verify", 120)
        result = verify_json(o)
        rec(f"{name}: victor-installed-verify still passes after the upgrade",
            rc == 0 and isinstance(result, dict) and result.get("passed") is True, o[-400:])
    except InstallTestError as e:
        rec(f"{name}: upgrade and checks completed", False, e)
    finally:
        rec(f"{name}: ACPI shutdown finishes", guest.powerdown())


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("iso")
    ap.add_argument("out")
    ap.add_argument("--firmware", choices=("bios", "uefi"), default="bios")
    ap.add_argument("--upgrade-packages", help="folder with the build's victorlinux-*.deb: also test an in-place upgrade")
    a = ap.parse_args(argv)
    iso = Path(a.iso).resolve()
    if "-installer-preview-" not in iso.name or iso.suffix != ".iso" or not iso.is_file():
        print("ERROR: give a built *-installer-preview-*.iso", file=sys.stderr)
        return 2
    out = Path(a.out).resolve()
    work = out / f"vm-{a.firmware}"
    work.mkdir(parents=True, exist_ok=False)
    password = secrets.token_urlsafe(18)         # one run, one throwaway disk; never printed
    try:
        disk = install(iso, work, a.firmware, password)
        if disk:
            installed_boot(work, a.firmware, disk, password, f"{a.firmware}-boot1", "--record")
            if a.upgrade_packages:
                upd, old, new = make_newer_packages(a.upgrade_packages, work)
                upgrade_boot(work, a.firmware, disk, password, f"{a.firmware}-upgrade", upd, old, new)
            installed_boot(work, a.firmware, disk, password, f"{a.firmware}-boot2", "--verify-reboot")
    except (InstallTestError, OSError, subprocess.SubprocessError) as e:
        rec("install test completed", False, e)
    report = out / f"install-{a.firmware}-report.json"
    report.write_text(json.dumps(RESULTS, indent=1))
    for leftover in work.glob("*.qcow2"):
        leftover.unlink()
    print(f"RESULT pass={sum(r['ok'] for r in RESULTS)} fail={sum(not r['ok'] for r in RESULTS)}")
    return 0 if RESULTS and all(r["ok"] for r in RESULTS) else 1


if __name__ == "__main__":
    sys.exit(main())
