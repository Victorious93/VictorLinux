#!/usr/bin/env python3
"""Boot the built stick image in QEMU as a USB drive and check what it really does.

    boot_test.py IMAGE.img OUTDIR

A RustDesk ID/relay server (hbbs, hbbr from $HBBS_DIR) runs on this host, and the host's own RustDesk client connects to
the booted stick. Boots are changed only on COPIES of the image (test settings file, serial debug shell).
This is a virtual machine: it says nothing about any particular PC's firmware, graphics or Wi-Fi.

Needs: qemu-system-x86_64, OVMF (Secure Boot files), mtools, Xvfb, x11-apps (xwd), imagemagick, rustdesk, $HBBS_DIR.
"""
import glob
import json
import os
import shutil
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "debian-edition", "tests"))
import vm_test  # noqa: E402  (serial shell, screenshots and power-off are shared with the Debian edition's VM tests)

PASSWORD = "boot-test-password-1"
PART = "@@1048576"
OVMF_CODE = "/usr/share/OVMF/OVMF_CODE_4M.secboot.fd"
OVMF_VARS = "/usr/share/OVMF/OVMF_VARS_4M.ms.fd"                 # Microsoft keys enrolled, Secure Boot on
rec = vm_test.rec


class Stick(vm_test.VM):
    def __init__(self, img, out, name, firmware, online=True):
        self.w, self.name = out, name
        self.sock, self.qmp = f"{out}/{name}.shell.sock", f"{out}/{name}.qmp"
        self.console = f"{out}/{name}.console.log"
        for p in (self.sock, self.qmp):
            if os.path.exists(p):
                os.unlink(p)
        machine = ["-machine", "q35"]
        if firmware == "uefi-secureboot":
            variables = f"{out}/{name}.vars.fd"
            shutil.copy(OVMF_VARS, variables)
            machine = ["-machine", "q35,smm=on", "-global", "driver=cfi.pflash01,property=secure,value=on",
                       "-drive", f"if=pflash,format=raw,unit=0,readonly=on,file={OVMF_CODE}",
                       "-drive", f"if=pflash,format=raw,unit=1,file={variables}"]
        cmd = ["qemu-system-x86_64", *vm_test.accel_args(), *machine, "-cpu", "max", "-smp", "4", "-m", "3072",
               "-display", "none", "-vga", "std", "-device", "qemu-xhci,id=xhci",
               "-drive", f"file={img},format=raw,if=none,id=stick",
               "-device", "usb-storage,bus=xhci.0,drive=stick,bootindex=1,removable=on",
               "-netdev", f"user,id=n0{'' if online else ',restrict=on'}", "-device", "virtio-net-pci,netdev=n0",
               "-serial", f"file:{self.console}", "-serial", f"unix:{self.sock},server=on,wait=off",
               "-qmp", f"unix:{self.qmp},server=on,wait=off", "-no-reboot"]
        self.p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=open(f"{out}/{name}.qemu.err", "w"))
        self.s = None

    def status(self, timeout=360):
        """Wait for the boot-time setup to finish and return what it wrote."""
        t0 = time.time()
        st = {}
        while time.time() - t0 < timeout:
            code, text = self.sh("cat /run/rustdesk-stick/status.json 2>/dev/null; echo", 30)
            try:
                st = json.loads(text[text.index("{"):text.rindex("}") + 1])
            except ValueError:
                st = {}
            if st.get("state") in ("on", "problem"):
                break
            time.sleep(5)
        return st

    def diagnose(self):
        for cmd in ("journalctl -u rustdesk-stick -u rustdesk --no-pager | tail -n 60",
                    "loginctl; loginctl show-session 1; ps aux | grep -i '[r]ustdesk'; ls -la /tmp/RustDesk*",
                    "for f in /root/.local/share/logs/RustDesk/*.log /root/.local/share/logs/RustDesk/*/*.log "
                    "/home/remote/.local/share/logs/RustDesk/*.log /home/remote/.local/share/logs/RustDesk/*/*.log; "
                    "do echo == $f; tail -n 30 $f; done"):
            print(f"--- {self.name}: {cmd}\n{self.sh(cmd, 60)[1][-6000:]}", flush=True)


def test_copy(image, path, settings=None):
    """A copy of the image with a serial debug shell and, optionally, test settings."""
    shutil.copy(image, path)
    env = dict(os.environ, MTOOLS_SKIP_CHECK="1")
    for name in ("::/EFI/debian/grub.cfg", "::/syslinux/syslinux.cfg"):
        text = subprocess.run(["mtype", "-i", path + PART, name], env=env, check=True, capture_output=True, text=True).stdout
        text = text.replace("quiet", "console=tty0 console=ttyS0 systemd.debug_shell=/dev/ttyS1")
        with open(path + ".cfg", "w") as f:
            f.write(text)
        subprocess.run(["mcopy", "-o", "-i", path + PART, path + ".cfg", name], env=env, check=True)
    if settings is not None:
        with open(path + ".cfg", "w") as f:
            f.write(settings)
        subprocess.run(["mcopy", "-o", "-i", path + PART, path + ".cfg", "::/rustdesk-stick.conf"], env=env, check=True)
    os.unlink(path + ".cfg")


def host_address():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.connect(("192.0.2.1", 9))                                  # no packet is sent; this only picks the interface
    ip = s.getsockname()[0]
    s.close()
    return ip


def start_server(out, ip):
    d = os.path.abspath(f"{out}/server")
    os.makedirs(d, exist_ok=True)
    bins = os.environ["HBBS_DIR"]
    procs = [subprocess.Popen([f"{bins}/hbbr", "-k", "_"], cwd=d, stdout=open(f"{d}/hbbr.log", "w"), stderr=subprocess.STDOUT)]
    time.sleep(2)
    procs.append(subprocess.Popen([f"{bins}/hbbs", "-k", "_", "-r", f"{ip}:21117"], cwd=d,
                                  stdout=open(f"{d}/hbbs.log", "w"), stderr=subprocess.STDOUT, env=dict(os.environ, RUST_LOG="info")))
    for _ in range(30):
        if os.path.exists(f"{d}/id_ed25519.pub"):
            break
        time.sleep(1)
    with open(f"{d}/id_ed25519.pub") as f:
        return procs, f.read().strip(), f"{d}/hbbs.log"


def signed_in(home):
    """The stick sends its host name only after it accepts the login, and the client then saves it for that ID."""
    for path in glob.glob(f"{home}/.config/rustdesk/peers/*.toml"):
        with open(path, errors="replace") as f:
            if "rustdesk-stick" in f.read():
                return True
    return False


def controller(out, name, ip, key, rid, password, stick, seconds):
    """Connect to the stick with this host's RustDesk client. Returns (the stick saw the attempt, it was let in)."""
    home = os.path.abspath(f"{out}/{name}.home")
    os.makedirs(f"{home}/.config/rustdesk", exist_ok=True)
    with open(f"{home}/.config/rustdesk/RustDesk2.toml", "w") as f:
        f.write(f"[options]\ncustom-rendezvous-server = '{ip}'\nrelay-server = '{ip}:21117'\nkey = '{key}'\n")
    env = dict(os.environ, HOME=home, DISPLAY=":99", LIBGL_ALWAYS_SOFTWARE="1")
    env.pop("XDG_CONFIG_HOME", None)
    x = subprocess.Popen(["Xvfb", ":99", "-screen", "0", "1600x1000x24"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(2)
    client = subprocess.Popen(["dbus-run-session", "--", "rustdesk", "--connect", rid, "--password", password], env=env,
                              stdout=open(f"{out}/{name}.log", "w"), stderr=subprocess.STDOUT, start_new_session=True)
    reached = let_in = False
    deadline = time.time() + seconds
    while time.time() < deadline and not let_in:
        if not reached and stick.sh("pgrep -f -- 'rustdesk --cm' >/dev/null", 20)[0] == 0:
            reached = True                                       # RustDesk opens its connection process for any attempt
            deadline = min(deadline, time.time() + 30)
        let_in = signed_in(home)
        time.sleep(3)
    if let_in:
        time.sleep(15)                                           # let the picture arrive before the screenshot
    subprocess.run(f"xwd -root -display :99 | convert xwd:- '{out}/{name}.png'", shell=True, check=False)
    try:
        os.killpg(client.pid, 9)
    except ProcessLookupError:
        pass
    x.kill()
    x.wait()
    return reached or let_in, let_in


def main():
    image, out = sys.argv[1], sys.argv[2]
    os.makedirs(out, exist_ok=True)
    ip = host_address()
    servers, key, hbbs_log = start_server(out, ip)
    configured = f"{out}/configured.img"
    test_copy(image, configured, f"server = {ip}\r\nkey = {key}\r\npassword = {PASSWORD}\r\n")

    # 1. UEFI with Secure Boot, own server, password from the file
    vm = Stick(configured, out, "secureboot", "uefi-secureboot")
    first = {}
    try:
        vm.connect(600)
        sb = vm.sh("od -An -tu1 /sys/firmware/efi/efivars/SecureBoot-8be4df61-93ca-11d2-aa0d-00e098032b8c")[1]
        rec("boots from USB with Secure Boot on", sb.split()[-1:] == ["1"], sb)
        first = vm.status()
        rec("remote access turns on by itself", first.get("state") == "on", first)
        if first.get("state") != "on":
            vm.diagnose()
        rid = first.get("id", "")
        rec("the password from the file is not echoed to the screen", first.get("password") == "", first)
        rec("RustDesk is running", vm.sh("systemctl is-active --quiet rustdesk")[0] == 0)
        mount = vm.sh("findmnt -no OPTIONS /run/live/medium")[1]
        rec("the stick is read-only again after saving", mount.startswith("ro"), mount)
        saved = vm.sh("ls /run/live/medium/rustdesk-identity")[1]
        rec("the ID is saved on the stick", "RustDesk.toml" in saved and "machine-id" in saved, saved)
        code, listen = vm.sh("ss -ltnH")
        rec("no SSH server is listening", code == 0 and ":22 " not in listen, listen)
        rec("the screen user has no sudo rights", vm.sh("command -v sudo pgrep")[0] == 0
            and vm.sh("runuser -u remote -- sudo -n true")[0] != 0)
        registered = False
        for _ in range(20):
            with open(hbbs_log, errors="replace") as f:
                registered = bool(rid) and rid in f.read()
            if registered:
                break
            time.sleep(3)
        rec("registers with the server named in the file", registered, rid)
        vm.screenshot(f"{out}/secureboot-screen.png")
        rec("the screen is drawn", vm.last_colors > 20, vm.last_colors)
        reached, let_in = controller(out, "wrong-password", ip, key, rid, "not-the-password-1", vm, 90)
        rec("a wrong password reaches the stick and is not let in", reached and not let_in, f"reached={reached} let_in={let_in}")
        reached, good = controller(out, "right-password", ip, key, rid, PASSWORD, vm, 90)
        rec("a RustDesk client signs in with the password", good, f"reached={reached}")
        if not good:
            vm.diagnose()
        vm.screenshot(f"{out}/secureboot-connected.png")
    finally:
        vm.poweroff()

    # 2. the same stick on an older (BIOS) PC: same ID
    vm = Stick(configured, out, "bios", "bios")
    try:
        vm.connect(600)
        second = vm.status()
        rec("BIOS boot turns remote access on", second.get("state") == "on", second)
        rec("the ID stays the same across restarts", bool(first.get("id")) and second.get("id") == first.get("id"),
            f"{first.get('id')} then {second.get('id')}")
    finally:
        vm.poweroff()

    # 3. untouched settings file, kept off the internet so CI never registers with the public servers
    plain = f"{out}/plain.img"
    test_copy(image, plain)
    vm = Stick(plain, out, "no-settings", "uefi-secureboot", online=False)
    try:
        vm.connect(600)
        st = vm.status()
        rec("with no settings a password is made and shown",
            st.get("state") == "on" and len(st.get("password", "")) == 12 and st.get("server") == "RustDesk public servers",
            st.get("state"))
        if st.get("state") != "on":
            vm.diagnose()
        time.sleep(5)
        vm.screenshot(f"{out}/no-settings-screen.png")
        rec("the screen user cannot turn remote access on",
            vm.sh("systemctl stop rustdesk; runuser -u remote -- systemctl --no-ask-password start rustdesk")[0] != 0)
        rec("the screen user can turn remote access off",
            vm.sh("systemctl start rustdesk && runuser -u remote -- systemctl --no-ask-password stop rustdesk")[0] == 0
            and vm.sh("systemctl is-active --quiet rustdesk")[0] != 0)
    finally:
        vm.poweroff()

    # 4. a settings file with a mistake keeps remote access off
    mistake = f"{out}/mistake.img"
    test_copy(image, mistake, "password = short\r\n")
    vm = Stick(mistake, out, "mistake", "uefi-secureboot", online=False)
    try:
        vm.connect(600)
        st = vm.status()
        rec("a bad settings file leaves remote access off",
            st.get("state") == "problem" and vm.sh("systemctl is-active --quiet rustdesk")[0] != 0, st)
        time.sleep(5)
        vm.screenshot(f"{out}/mistake-screen.png")
    finally:
        vm.poweroff()

    for p in servers:
        p.kill()
    for name in ("configured.img", "plain.img", "mistake.img"):
        os.unlink(f"{out}/{name}")
    with open(f"{out}/results.json", "w") as f:
        json.dump(vm_test.RESULTS, f, indent=1)
    failed = [r["check"] for r in vm_test.RESULTS if not r["ok"]]
    print(f"{len(vm_test.RESULTS) - len(failed)} passed, {len(failed)} failed: {failed}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
