#!/usr/bin/env python3
"""rustdesk-stick: turn remote access on at boot from the settings file on the USB stick.

Runs once per boot as root (rustdesk-stick.service). RustDesk itself is not enabled at boot: this script is the only thing
that starts it, and it stops it again if the chosen access policy cannot be confirmed (fail closed). The settings are read
from the boot medium only, never from the PC's own drives. The permanent password is never logged.
"""
import base64
import binascii
import grp
import json
import os
import pwd
import re
import secrets
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import victorrustdeskv as rv  # noqa: E402  (validators shared with VictorLinux, installed here by build.sh)

MEDIUM = os.environ.get("STICK_MEDIUM", "/run/live/medium")
CONF_NAME = "rustdesk-stick.conf"
IDENTITY_DIR = "rustdesk-identity"
STATUS_DIR = "/run/rustdesk-stick"
USER = "remote"
ROOT_CFG = "/root/.config/rustdesk"
USER_CFG = f"/home/{USER}/.config/rustdesk"
MACHINE_ID = "/etc/machine-id"
UNIT = "rustdesk.service"
KEYS = ("server", "relay", "key", "password", "wifi_name", "wifi_password")
# No 0/O, 1/l/I: the generated password is read off a screen.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def parse_config(text):
    """KEY = VALUE lines. Unknown keys and bad values are errors, never silently ignored."""
    out = {k: "" for k in KEYS}
    for n, raw in enumerate(text.lstrip("\ufeff").splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise rv.SetupError(f"line {n}: expected name = value")
        k, v = (s.strip() for s in line.split("=", 1))
        if k not in KEYS:
            raise rv.SetupError(f"line {n}: unknown setting '{k[:20]}'")
        out[k] = v
    out["server"] = rv.validate_host(out["server"], "server")
    out["relay"] = rv.validate_host(out["relay"], "relay")
    if out["server"]:
        try:
            if len(base64.b64decode(out["key"], validate=True)) != 32:
                raise ValueError
        except (ValueError, binascii.Error):
            raise rv.SetupError("key: paste your server's public key (the line in id_ed25519.pub)") from None
    elif out["key"] or out["relay"]:
        raise rv.SetupError("key and relay only work together with server")
    if out["password"]:
        rv.validate_password(out["password"])
    name, wpw = out["wifi_name"], out["wifi_password"]
    if wpw and not name:
        raise rv.SetupError("wifi_password is set but wifi_name is empty")
    if len(name.encode()) > 32 or any(ord(c) < 32 for c in name):
        raise rv.SetupError("wifi_name must be at most 32 bytes")
    if wpw and not (8 <= len(wpw) <= 63 and all(32 <= ord(c) < 127 for c in wpw)):
        raise rv.SetupError("wifi_password must be 8 to 63 plain characters")
    return out


def load_config(path):
    try:
        with open(path, encoding="utf-8-sig") as f:
            return parse_config(f.read())
    except FileNotFoundError:
        return parse_config("")
    except UnicodeDecodeError:
        raise rv.SetupError("save the settings file as plain text (UTF-8)") from None


def options(cfg):
    """RustDesk options for this boot. Permanent password only; no one can be let in by a click."""
    out = [("verification-method", "use-permanent-password"), ("approve-mode", "password")]
    if cfg["server"]:
        out += [("custom-rendezvous-server", cfg["server"]), ("relay-server", cfg["relay"]), ("key", cfg["key"])]
    return out


def options_toml(cfg):
    """Seed RustDesk2.toml before the first start, so a private server is used from the first packet. Values are validated
    host names and base64, so they cannot contain a quote."""
    return "[options]\n" + "".join(f"{k} = '{v}'\n" for k, v in options(cfg) if v)


def new_password(length=12):
    return "".join(secrets.choice(ALPHABET) for _ in range(length))


def escape_keyfile(value):
    return value.replace("\\", "\\\\").replace(";", "\\;")


def wifi_keyfile(name, password):
    ssid = "".join(f"{b};" for b in name.encode())          # byte list form: safe for any SSID
    text = f"[connection]\nid=stick-wifi\ntype=wifi\nautoconnect=true\n\n[wifi]\nmode=infrastructure\nssid={ssid}\n"
    if password:
        text += f"\n[wifi-security]\nkey-mgmt=wpa-psk\npsk={escape_keyfile(password)}\n"
    return text + "\n[ipv4]\nmethod=auto\n\n[ipv6]\nmethod=auto\n"


def run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"{cmd[0]} timed out")


def last_line(text):
    lines = [s.strip() for s in (text or "").splitlines() if s.strip()]
    return lines[-1] if lines else ""


def write_status(state, message="", **extra):
    os.makedirs(STATUS_DIR, mode=0o755, exist_ok=True)
    path = os.path.join(STATUS_DIR, "status.json")
    tmp = path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w") as f:
        json.dump({"state": state, "message": message, **extra}, f)
    os.chown(tmp, 0, grp.getgrnam(USER).gr_gid)          # the generated password is readable by the screen's user only
    os.chmod(tmp, 0o640)
    os.replace(tmp, path)


def write_private(path, data, owner=None):
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    if owner:
        u = pwd.getpwnam(owner)
        d = os.path.dirname(path)
        while d.startswith(u.pw_dir + "/"):
            os.chown(d, u.pw_uid, u.pw_gid)
            d = os.path.dirname(d)
        os.chown(path, u.pw_uid, u.pw_gid)


def read_bytes(path):
    try:
        with open(path, "rb") as f:
            return f.read(65536)
    except OSError:
        return None


def restore_identity(medium):
    """The stick keeps one RustDesk ID. RustDesk ties its ID and key to the machine id, so both are restored together."""
    mid = read_bytes(os.path.join(medium, IDENTITY_DIR, "machine-id"))
    toml = read_bytes(os.path.join(medium, IDENTITY_DIR, "RustDesk.toml"))
    if not mid or not toml or not re.fullmatch(rb"[0-9a-f]{32}\s*", mid):
        return False
    with open(MACHINE_ID, "wb") as f:
        f.write(mid.strip() + b"\n")
    write_private(f"{ROOT_CFG}/RustDesk.toml", toml)
    write_private(f"{USER_CFG}/RustDesk.toml", toml, owner=USER)
    return True


def identity_toml():
    """The config that holds the key pair, from whichever RustDesk process wrote it."""
    for path in (f"{ROOT_CFG}/RustDesk.toml", f"{USER_CFG}/RustDesk.toml"):
        data = read_bytes(path)
        if data and b"key_pair" in data and b"enc_id" in data:
            return data
    return None


def save_identity(medium):
    """Write the identity to the stick (it is mounted read-only). Returns False on a read-only medium such as a CD."""
    toml = None
    for _ in range(20):
        toml = identity_toml()
        if toml:
            break
        time.sleep(1)
    mid = read_bytes(MACHINE_ID)
    if not toml or not mid:
        return False
    target = os.path.join(medium, IDENTITY_DIR)
    if read_bytes(f"{target}/RustDesk.toml") == toml and read_bytes(f"{target}/machine-id") == mid:
        return True
    if run(["mount", "-o", "remount,rw", medium]).returncode != 0:
        return False
    try:
        os.makedirs(target, exist_ok=True)
        for name, data in (("machine-id", mid), ("RustDesk.toml", toml)):
            with open(f"{target}/{name}.tmp", "wb") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(f"{target}/{name}.tmp", f"{target}/{name}")
        return True
    except OSError as e:
        print(f"could not save the identity: {e.strerror}", file=sys.stderr)
        return False
    finally:
        os.sync()
        run(["mount", "-o", "remount,ro", medium])


def setup_wifi(cfg):
    if not cfg["wifi_name"]:
        return
    write_private("/etc/NetworkManager/system-connections/stick-wifi.nmconnection",
                  wifi_keyfile(cfg["wifi_name"], cfg["wifi_password"]).encode())
    run(["nmcli", "connection", "reload"])
    run(["nmcli", "--wait", "0", "connection", "up", "stick-wifi"])


def rd(*args):
    return run([rv.BIN, *args], timeout=15)


def apply_policy(cfg, password, deadline):
    """Set the password and confirm every option by reading it back. Returns the RustDesk ID."""
    last = "no answer from RustDesk"
    while time.time() < deadline:
        r = rd("--password", password)
        if "Done!" in (r.stdout or ""):
            break
        last = last_line((r.stdout or "") + (r.stderr or "")).replace(password, "***") or last
        time.sleep(2)
    else:
        raise rv.SetupError(f"RustDesk did not take the password: {last[-200:]}")
    for k, v in options(cfg):
        while True:
            rd("--option", k, v)
            got = rd("--option", k)
            if got.returncode == 0 and last_line(got.stdout) == v:
                break
            if time.time() >= deadline:
                raise RuntimeError(f"RustDesk did not accept the setting {k}")
            time.sleep(2)
    while time.time() < deadline:
        rid = last_line(rd("--get-id").stdout)
        if re.fullmatch(r"[0-9A-Za-z_-]{6,32}", rid):
            return rid
        time.sleep(2)
    raise RuntimeError("RustDesk did not give an ID")


def main():
    write_status("starting", "Reading the settings on the stick")
    try:
        cfg = load_config(os.path.join(MEDIUM, CONF_NAME))
        setup_wifi(cfg)
        restore_identity(MEDIUM)
        toml = options_toml(cfg).encode()
        write_private(f"{ROOT_CFG}/RustDesk2.toml", toml)
        write_private(f"{USER_CFG}/RustDesk2.toml", toml, owner=USER)
        password = cfg["password"] or new_password()
        write_status("starting", "Starting RustDesk")
        r = run(["systemctl", "start", UNIT], timeout=60)
        if r.returncode != 0:
            raise RuntimeError("RustDesk did not start")
        rid = apply_policy(cfg, password, time.time() + 150)
        saved = save_identity(MEDIUM)
        write_status("on", "" if saved else "The stick could not be written, so the ID will change next time.",
                     id=rid, server=cfg["server"] or "RustDesk public servers",
                     password="" if cfg["password"] else password)
        print(f"remote access is on, id {rid}")
        return 0
    except (rv.SetupError, RuntimeError, OSError, KeyError) as e:
        run(["systemctl", "stop", UNIT], timeout=60)
        write_status("problem", str(e)[:300])
        print(f"remote access is OFF: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
