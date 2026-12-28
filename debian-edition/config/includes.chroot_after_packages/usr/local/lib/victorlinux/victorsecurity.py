"""VictorLinux security switches: kernel hardening, Wi-Fi MAC privacy, AppArmor and automatic security updates.

Each switch is ON by default and can be turned off. A switch backed by a config file is turned off by renaming the
file to `<name>.off` (sysctl and NetworkManager only read `*.conf`), so turning it back on restores exactly what
VictorLinux shipped. Turning a protection OFF needs the owner's current password when the owner has one; turning one
ON never does. Status is readable by the owner without root.

This module is pure logic plus small file operations rooted at `root` (default "/"), so it is tested without a
real system. Commands go through `runner` (a callable taking an argv list).
"""
import os
import subprocess

SYSCTL_CONF = "etc/sysctl.d/60-victor-hardening.conf"
WIFI_CONF = "etc/NetworkManager/conf.d/60-victor-mac-privacy.conf"
APPARMOR_PARAM = "sys/module/apparmor/parameters/enabled"
# Read after Debian's 20auto-upgrades, so this file decides. The origins (security only) are in 51victor-unattended-upgrades.
AUTO_CONF = "etc/apt/apt.conf.d/52victor-auto-upgrades"
INSTALLED_MARKER = "etc/victorlinux/installed-preview"

FEATURES = ("kernel", "wifi-mac", "apparmor", "auto-updates")
TITLES = {
    "kernel": "Kernel hardening",
    "wifi-mac": "Wi-Fi MAC privacy",
    "apparmor": "AppArmor",
    "auto-updates": "Automatic security updates",
}
ABOUT = {
    "kernel": "Hides kernel addresses and logs from programs, limits debugging other programs, ignores network "
              "redirects and source routing. Debugging your own programs from a terminal still works.",
    "wifi-mac": "Each Wi-Fi network sees its own stable made-up address for this PC instead of the real one. "
                "A router reservation made for the old address needs to be made again.",
    "apparmor": "Debian's AppArmor profiles limit what the programs that ship one can read and change.",
    "auto-updates": "An installed PC installs Debian security fixes by itself once a day. Other updates stay your "
                    "choice, and it never restarts the PC on its own.",
}


class SecurityError(Exception):
    pass


def _p(root, rel):
    return os.path.join(root, rel)


def _run(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=60)


def file_switch_state(root, rel):
    """True when the .conf is in place, False when only the .off copy is, None when neither exists (not shipped)."""
    on, off = _p(root, rel), _p(root, rel) + ".off"
    if os.path.isfile(on) and not os.path.islink(on):
        return True
    if os.path.isfile(off) and not os.path.islink(off):
        return False
    return None


def apparmor_kernel(root):
    try:
        with open(_p(root, APPARMOR_PARAM)) as f:
            return f.read().strip() == "Y"
    except OSError:
        return False


def apparmor_unit_enabled(runner=_run):
    try:
        r = runner(["systemctl", "is-enabled", "apparmor.service"])
    except (OSError, subprocess.SubprocessError):
        return None
    out = (r.stdout or "").strip()
    if out == "enabled":
        return True
    if out in ("disabled", "masked"):
        return False
    return None


def status(root="/", runner=_run):
    """One entry per switch: id, title, about, on (True/False/None) and a plain-words detail."""
    items = []
    k = file_switch_state(root, SYSCTL_CONF)
    items.append({"id": "kernel", "on": k,
                  "detail": {True: "On.", False: "Off. Fully off after the next restart.",
                             None: "Not part of this build."}[k]})
    w = file_switch_state(root, WIFI_CONF)
    items.append({"id": "wifi-mac", "on": w,
                  "detail": {True: "On. Takes effect the next time Wi-Fi connects.",
                             False: "Off. Wi-Fi uses the real address from the next connection.",
                             None: "Not part of this build."}[w]})
    kern, unit = apparmor_kernel(root), apparmor_unit_enabled(runner)
    if unit is None:
        aa_on, aa_detail = None, "AppArmor is not installed in this build."
    elif unit and kern:
        aa_on, aa_detail = True, "On. Profiles are loaded at boot."
    elif unit:
        aa_on, aa_detail = True, "Turned on, but the kernel has AppArmor off (check the boot options)."
    else:
        aa_on, aa_detail = False, "Off. Profiles are not loaded at boot."
    items.append({"id": "apparmor", "on": aa_on, "detail": aa_detail})
    au = auto_updates_state(root)
    items.append({"id": "auto-updates", "on": au,
                  "detail": {True: "On. Debian security fixes install once a day.",
                             False: "Off. Install updates yourself (sudo apt update && sudo apt upgrade).",
                             None: "Only on an installed PC. A temporary session is never updated."}[au]})
    for it in items:
        it["title"], it["about"] = TITLES[it["id"]], ABOUT[it["id"]]
    return items


AUTO_TEXT = ("// VictorLinux: automatic security updates ({word}). Changed by `victor-security on|off auto-updates`.\n"
             "APT::Periodic::Update-Package-Lists \"{n}\";\nAPT::Periodic::Unattended-Upgrade \"{n}\";\n")


def auto_updates_state(root):
    """True/False on an installed PC from the switch file; None on a temporary (live) session."""
    if not os.path.isfile(_p(root, INSTALLED_MARKER)):
        return None
    try:
        with open(_p(root, AUTO_CONF)) as f:
            text = f.read()
    except OSError:
        return False
    return 'APT::Periodic::Unattended-Upgrade "1";' in text


def write_auto_updates(root, on):
    path = _p(root, AUTO_CONF)
    if os.path.islink(path):
        raise SecurityError(f"Refusing to use {path}: it is a symbolic link.")
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        f.write(AUTO_TEXT.format(word="on" if on else "off", n="1" if on else "0"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def _rename_switch(root, rel, on):
    conf, off = _p(root, rel), _p(root, rel) + ".off"
    src, dst = (off, conf) if on else (conf, off)
    state = file_switch_state(root, rel)
    if state is None:
        raise SecurityError("This switch is not part of this build.")
    if state == on:
        return False
    for path in (src, dst):
        if os.path.islink(path):
            raise SecurityError(f"Refusing to use {path}: it is a symbolic link.")
    os.replace(src, dst)
    return True


def set_feature(feature, on, root="/", runner=_run):
    """Turn one switch on or off. Returns a plain-words message. Root only (the caller checks the password)."""
    if feature not in FEATURES:
        raise SecurityError(f"Unknown switch: {feature}. Choose one of: {', '.join(FEATURES)}.")
    if feature == "kernel":
        changed = _rename_switch(root, SYSCTL_CONF, on)
        if on:
            r = runner(["sysctl", "-q", "-p", _p(root, SYSCTL_CONF)])
            if r.returncode != 0:
                return "Kernel hardening is on; some settings apply after the next restart."
            return "Kernel hardening is on."
        return ("Kernel hardening is off. It is fully off after the next restart." if changed
                else "Kernel hardening was already off.")
    if feature == "wifi-mac":
        changed = _rename_switch(root, WIFI_CONF, on)
        runner(["nmcli", "general", "reload", "conf"])
        word = "on" if on else "off"
        if not changed:
            return f"Wi-Fi MAC privacy was already {word}."
        return f"Wi-Fi MAC privacy is {word}. It takes effect the next time Wi-Fi connects."
    if feature == "auto-updates":
        if auto_updates_state(root) is None:
            raise SecurityError("Automatic updates are only for an installed PC. A temporary session is never updated.")
        write_auto_updates(root, on)
        return ("Automatic security updates are on. Debian security fixes install once a day." if on
                else "Automatic security updates are off. Install updates yourself.")
    # apparmor
    if apparmor_unit_enabled(runner) is None:
        raise SecurityError("AppArmor is not installed in this build.")
    if on:
        r = runner(["systemctl", "enable", "--now", "apparmor.service"])
        if r.returncode != 0:
            raise SecurityError("Could not turn AppArmor on: " + ((r.stderr or r.stdout).strip()[-300:] or "systemctl failed"))
        return "AppArmor is on."
    r = runner(["systemctl", "disable", "apparmor.service"])
    if r.returncode != 0:
        raise SecurityError("Could not turn AppArmor off: " + ((r.stderr or r.stdout).strip()[-300:] or "systemctl failed"))
    runner(["aa-teardown"])
    return "AppArmor is off. Profiles are unloaded now and not loaded at the next boot."


def owner_hash(root="/", owner="victor"):
    try:
        with open(_p(root, "etc/shadow")) as f:
            for line in f:
                parts = line.split(":")
                if parts[0] == owner:
                    return parts[1]
    except OSError:
        pass
    return "!"


def password_needed(hash_):
    """An owner without a password (a fresh temporary session) has nothing to prove."""
    return bool(hash_) and not hash_.startswith(("!", "*"))


def check_password(hash_, password, runner=None):
    """True when `password` matches a SHA-512 crypt hash, using openssl like victor-priv does."""
    parts = hash_.split("$")
    if len(parts) < 4 or parts[1] != "6":
        raise SecurityError("The owner password uses a hash this check does not support.")
    run = runner or (lambda argv, data: subprocess.run(argv, input=data, capture_output=True, text=True, timeout=30))
    r = run(["openssl", "passwd", "-6", "-salt", parts[2], "-stdin"], password + "\n")
    return r.returncode == 0 and r.stdout.strip() == hash_


def render_text(items):
    lines = []
    for it in items:
        mark = {True: "ON ", False: "OFF", None: "-- "}[it["on"]]
        lines.append(f"[{mark}] {it['title']}: {it['detail']}")
    return "\n".join(lines)
