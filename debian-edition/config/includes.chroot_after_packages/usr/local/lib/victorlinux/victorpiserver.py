"""Pi server cards from VictorLinux: find Victorious Flash, notice a newly inserted SD card, and open Flash in its
Pi server mode (WireGuard VPN and/or Headscale on a Raspberry Pi).

VictorLinux does not flash anything itself: Victorious Flash is the one engine (signature and SHA-256 checks, typed
device name, read-back). VictorLinux works fully without it; the button and the card prompt then explain how to get
it. Nothing here erases a card. The one root step is opening DHCP/DNS in the firewall for a Pi on a USB cable
(victor-priv pi-usb-fw), so it can use the internet that Victorious Flash shares with it.
"""
import json
import os
import shutil
import subprocess

FLASH_NAMES = ("victorious-flash",)
SERVERS_REL = os.path.join(".local", "share", "victorious-flash", "pi-servers")
MIN_BYTES = 4 * 2**30       # Raspberry Pi OS Lite needs a card of at least 4 GB
MAX_BYTES = 2 * 2**40       # Victorious Flash refuses disks over 2 TiB
LSBLK = ["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,RM,HOTPLUG,SIZE,TRAN,MODEL,RO"]
FLASH_PAGE = "https://github.com/Victorious93/victorious-flash"
# rpi-usb-gadget's USB IDs: a Raspberry Pi in USB gadget mode (Pi server cards turn it on).
PI_GADGET = ("2e8a", "0013")
PRIV = ["sudo", "-n", "/usr/local/lib/victorlinux/victor-priv"]


def find_flash(path=None):
    """Path of the Victorious Flash program, or None when it is not installed."""
    for n in FLASH_NAMES:
        p = shutil.which(n, path=path)
        if p:
            return p
    return None


def _config_file(home=None):
    return os.path.join(home or os.path.expanduser("~"), ".config", "victorlinux", "pi-card-prompt")


def prompt_enabled(home=None):
    """The SD card prompt is on unless the owner turned it off in the Pi servers tab."""
    try:
        with open(_config_file(home), encoding="utf-8") as f:
            return f.read().strip() != "off"
    except OSError:
        return True


def set_prompt_enabled(on, home=None):
    p = _config_file(home)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "w", encoding="utf-8") as f:
        f.write("on\n" if on else "off\n")


def eligible_cards(lsblk_json):
    """Removable whole disks that could be a Pi card: SD readers and USB drives, writable, 4 GB to 2 TiB.
    Victorious Flash checks the device again itself before writing."""
    try:
        devs = json.loads(lsblk_json).get("blockdevices", [])
    except (ValueError, AttributeError):
        return []
    out = []
    for d in devs:
        name, path = str(d.get("name") or ""), str(d.get("path") or "")
        tran = (d.get("tran") or "").lower()
        removable = bool(d.get("rm")) or bool(d.get("hotplug"))
        try:
            size = int(d.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        if d.get("type") != "disk" or d.get("ro") or not removable:
            continue
        if not (tran in ("usb", "mmc") or name.startswith("mmcblk")):
            continue
        if name.startswith(("loop", "zram", "sr", "nvme")) or "boot" in name or "rpmb" in name:
            continue
        if not path.startswith("/dev/") or "/" in path[5:] or not (MIN_BYTES <= size <= MAX_BYTES):
            continue
        out.append({"path": path, "name": name, "size": size, "model": (d.get("model") or "").strip()})
    return out


def list_cards(run=subprocess.run):
    r = run(LSBLK, capture_output=True, text=True, timeout=15)
    return eligible_cards(r.stdout if r.returncode == 0 else "")


def new_cards(before, now):
    """Cards present now that were not there before (compared by device path)."""
    seen = {c["path"] for c in before}
    return [c for c in now if c["path"] not in seen]


def describe(card):
    gb = card["size"] / 1e9
    return f"{card['model'] or 'SD card'}, {gb:.0f} GB ({card['path']})"


def flash_command(flash, device=None, finish=False, rustdesk_zero=False):
    cmd = [flash, "--pi-server"]
    if rustdesk_zero:                       # preselect the RustDesk server on a Pi Zero (32-bit)
        cmd += ["--rustdesk", "--pi-zero"]
    if device:
        cmd += ["--device", device]
    if finish:
        cmd += ["--finish"]
    return cmd


def launch(device=None, popen=subprocess.Popen, flash=None, finish=False, rustdesk_zero=False):
    """Open Victorious Flash in Pi server mode (on its Finish step with finish=True). False when Flash is not installed."""
    flash = flash or find_flash()
    if not flash:
        return False
    popen(flash_command(flash, device, finish, rustdesk_zero), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
          stderr=subprocess.DEVNULL, start_new_session=True)
    return True


def _valid_ifname(n):
    return 0 < len(n) <= 15 and n not in (".", "..") and not n.startswith("-") and all(c.isalnum() or c in "_.-" for c in n)


def usb_links(sys_root="/sys"):
    """Network interfaces of Raspberry Pis plugged into this PC by USB cable (gadget mode), sorted."""
    base = os.path.join(sys_root, "class", "net")
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return []
    out = []
    for n in names:
        if not _valid_ifname(n) or not n.isascii():
            continue
        usb = os.path.dirname(os.path.realpath(os.path.join(base, n, "device")))
        try:
            with open(os.path.join(usb, "idVendor")) as v, open(os.path.join(usb, "idProduct")) as p:
                ids = (v.read().strip().lower(), p.read().strip().lower())
        except OSError:
            continue
        if ids == PI_GADGET:
            out.append(n)
    return out


def usb_firewall(iface, on, run=subprocess.run):
    """Open (or close) DHCP/DNS for one Pi's USB interface in VictorLinux's firewall. Returns (ok, message)."""
    if not _valid_ifname(iface):
        return False, "bad interface name"
    r = run([*PRIV, "pi-usb-fw", iface, "on" if on else "off"], capture_output=True, text=True, timeout=20)
    return r.returncode == 0, (r.stderr or r.stdout or "").strip()


def finish_over_usb(iface, run=subprocess.run, popen=subprocess.Popen, flash=None):
    """Lets the Pi on iface get an address from this PC, then opens Victorious Flash on its Finish step, where
    "Share this PC's internet with the Pi" does the sharing. Returns (ok, message)."""
    flash = flash or find_flash()
    if not flash:
        return False, "Victorious Flash is not installed."
    ok, msg = usb_firewall(iface, True, run)
    if not ok:
        return False, f"Could not open DHCP for {iface} in the firewall: {msg}"
    launch(popen=popen, flash=flash, finish=True)
    return True, ""


def servers(home=None):
    """Pi servers that Victorious Flash made keys for on this PC (names, and WireGuard configs already fetched)."""
    base = os.path.join(home or os.path.expanduser("~"), SERVERS_REL)
    out = []
    try:
        names = sorted(os.listdir(base))
    except OSError:
        return out
    for n in names:
        keys = os.path.join(base, n, "keys")
        if not os.path.isdir(keys):
            continue
        confs = sorted(f for f in os.listdir(keys) if f.startswith("wg-") and f.endswith(".conf"))
        out.append({"name": n, "folder": keys, "wireguard_configs": [os.path.join(keys, c) for c in confs]})
    return out
