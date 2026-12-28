"""VictorLinux VPN client: import a WireGuard config (file or QR picture) made by your own server, e.g. your Pi.

The config is checked here before NetworkManager sees it: only the plain WireGuard keys are accepted, and wg-quick's
command hooks (PreUp/PostUp/PreDown/PostDown) are refused, because they would run commands as root. NetworkManager
keeps the private key in its root-only connection store; this module never prints or logs it. Imported connections do
not connect by themselves: the owner turns them on.

Pure logic (parsing, names, nmcli argument lists) so it is tested without NetworkManager.
"""
import base64
import binascii
import ipaddress
import re

PREFIX = "wg-"                       # interface name and connection name; Linux allows 15 characters
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,11}$")
MAX_CONFIG = 16 * 1024
INTERFACE_KEYS = {"privatekey", "address", "dns", "mtu", "listenport", "fwmark"}
PEER_KEYS = {"publickey", "presharedkey", "allowedips", "endpoint", "persistentkeepalive"}
HOOK_KEYS = {"preup", "postup", "predown", "postdown", "saveconfig", "table"}
REDACT = ("privatekey", "presharedkey")


class VPNError(Exception):
    """Error with a message that is safe to show (never contains a key)."""


def valid_name(name):
    n = (name or "").strip().lower()
    if n.startswith(PREFIX):
        n = n[len(PREFIX):]
    if not NAME_RE.match(n):
        raise VPNError("VPN name: lowercase letters, digits and -, up to 12 characters (for example: pi or home).")
    return PREFIX + n


def _key(value, what):
    try:
        raw = base64.b64decode(value, validate=True)
    except (ValueError, binascii.Error):
        raw = b""
    if len(value) != 44 or len(raw) != 32:
        raise VPNError(f"The {what} in this config is not a WireGuard key.")
    return value


def _addresses(value, what):
    out = []
    for part in value.split(","):
        part = part.strip()
        try:
            out.append(str(ipaddress.ip_interface(part)) if "/" in part else str(ipaddress.ip_address(part)))
        except ValueError:
            raise VPNError(f"{what} has an address that is not valid: {part[:60]!r}.")
    if not out:
        raise VPNError(f"{what} is empty.")
    return out


def _endpoint(value):
    v = value.strip()
    m = re.match(r"^\[([0-9a-fA-F:.]+)\]:(\d{1,5})$", v) or re.match(r"^([A-Za-z0-9.-]{1,253}):(\d{1,5})$", v)
    if not m or not 0 < int(m.group(2)) < 65536:
        raise VPNError("Endpoint must look like host:port (for example vpn.example.com:51820).")
    return v


def parse(text):
    """Check a WireGuard config and return a summary without secrets: {'address', 'dns', 'peers': [...]}.

    Raises VPNError for anything that is not a plain client config."""
    if not isinstance(text, str) or not text.strip():
        raise VPNError("The config is empty.")
    if len(text.encode()) > MAX_CONFIG:
        raise VPNError("The config is too large to be a WireGuard config.")
    if any(ord(c) < 0x20 and c not in "\n\r\t" for c in text):
        raise VPNError("The config contains control characters.")
    sections, cur = [], None
    for lineno, raw in enumerate(text.splitlines(), 1):
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if line.startswith("[") and line.endswith("]"):
            name = line[1:-1].strip().lower()
            if name not in ("interface", "peer"):
                raise VPNError(f"Line {lineno}: unknown section [{line[1:-1][:20]}].")
            cur = {"_": name}
            sections.append(cur)
            continue
        if cur is None or "=" not in line:
            raise VPNError(f"Line {lineno} is not part of a WireGuard config.")
        key, value = (x.strip() for x in line.split("=", 1))
        k = key.lower()
        if k in HOOK_KEYS:
            raise VPNError(f"This config has {key}, which would run commands as root. Remove it and import again.")
        allowed = INTERFACE_KEYS if cur["_"] == "interface" else PEER_KEYS
        if k not in allowed:
            raise VPNError(f"Line {lineno}: {key[:30]} is not a WireGuard {cur['_']} setting.")
        if k in cur:
            raise VPNError(f"Line {lineno}: {key} appears twice.")
        cur[k] = value
    ifaces = [s for s in sections if s["_"] == "interface"]
    peers = [s for s in sections if s["_"] == "peer"]
    if len(ifaces) != 1:
        raise VPNError("A WireGuard config needs exactly one [Interface] section.")
    if not peers:
        raise VPNError("A WireGuard config needs at least one [Peer] section.")
    i = ifaces[0]
    if "privatekey" not in i or "address" not in i:
        raise VPNError("[Interface] needs PrivateKey and Address.")
    _key(i["privatekey"], "private key")
    summary = {"address": _addresses(i["address"], "Address"),
               "dns": _addresses(i["dns"], "DNS") if i.get("dns") else [], "peers": []}
    if "mtu" in i and not (i["mtu"].isdigit() and 576 <= int(i["mtu"]) <= 9000):
        raise VPNError("MTU must be a number from 576 to 9000.")
    for k in ("listenport", "fwmark"):
        if k in i and not (i[k].isdigit() and int(i[k]) < 2 ** 32):
            raise VPNError(f"{k} must be a number.")
    for p in peers:
        if "publickey" not in p or "allowedips" not in p:
            raise VPNError("Every [Peer] needs PublicKey and AllowedIPs.")
        _key(p["publickey"], "public key")
        if "presharedkey" in p:
            _key(p["presharedkey"], "preshared key")
        if "persistentkeepalive" in p and not (p["persistentkeepalive"].isdigit() and int(p["persistentkeepalive"]) < 65536):
            raise VPNError("PersistentKeepalive must be a number of seconds.")
        allowed = _addresses(p["allowedips"], "AllowedIPs")
        summary["peers"].append({"endpoint": _endpoint(p["endpoint"]) if p.get("endpoint") else "",
                                 "allowed_ips": allowed,
                                 "full_tunnel": any(a in ("0.0.0.0/0", "::/0") for a in allowed)})
    return summary


def redact(text):
    """The config with its secret keys masked, for showing back to the owner."""
    out = []
    for line in (text or "").splitlines():
        k = line.split("=", 1)[0].strip().lower()
        out.append(f"{line.split('=', 1)[0].rstrip()} = (hidden)" if k in REDACT and "=" in line else line)
    return "\n".join(out)


def import_args(conf_path):
    return ["nmcli", "connection", "import", "type", "wireguard", "file", conf_path]


def after_import_args(name):
    """Imported connections never connect by themselves: the owner turns them on."""
    return ["nmcli", "connection", "modify", name, "connection.autoconnect", "no"]


def parse_list(nmcli_terse):
    """`nmcli -t -f NAME,TYPE,DEVICE connection show` -> WireGuard connections only."""
    out = []
    for line in (nmcli_terse or "").splitlines():
        parts = re.split(r"(?<!\\):", line)
        if len(parts) < 3:
            continue
        name, typ, dev = (p.replace("\\:", ":") for p in parts[:3])
        if typ == "wireguard":
            out.append({"name": name, "active": bool(dev), "device": dev})
    return out
