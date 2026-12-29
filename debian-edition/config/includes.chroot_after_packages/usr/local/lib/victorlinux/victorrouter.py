"""Read-only status of your OpenWrt router (model, firmware, internet link, Wi-Fi, connected devices).

VictorLinux talks to the router itself, over the router's own ubus JSON-RPC (`/ubus`, served by uhttpd for LuCI), with
a router account that may only READ a short list of status calls. It never changes a router setting. The Victorious
Mesh phone app is not needed.

Trust: HTTPS with the router's certificate pinned on first use (OpenWrt's certificate is self-signed, so normal
certificate checks cannot work); the owner confirms the fingerprint once, and any later change is refused before the
password is sent. Plain http:// is accepted only for a private address on your own network, and says so.

The connection settings (address, user, password, pin) are kept in the owner's data folder under secrets/, mode 0600.
"""
import hashlib
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import urllib.parse

NULL_SESSION = "0" * 32
USER_RE = re.compile(r"^[A-Za-z0-9_.-]{1,32}$")
ACL_NAME = "victorlinux-read"
# The ONLY ubus calls VictorLinux makes. The same list is the router-side ACL, so the account cannot do more.
READ_CALLS = {
    "system": ["board", "info"],
    "network.interface": ["dump"],
    "luci-rpc": ["getDHCPLeases"],
    "iwinfo": ["devices", "info", "assoclist"],
}
TIMEOUT = 8


class RouterError(Exception):
    """Error with a message that is safe to show (never contains the password). `code` is the ubus status, if any."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


class NoAnswer(RouterError):
    """The request may have reached the router, but no answer came back (for example the network dropped)."""


def normalize_url(url):
    url = (url or "").strip()
    if not url:
        raise RouterError("Enter the router address, for example https://192.168.1.1")
    if "://" not in url:
        url = "https://" + url
    p = urllib.parse.urlsplit(url)
    if p.scheme not in ("https", "http") or not p.hostname or p.username or p.password or p.query or p.fragment \
            or p.path not in ("", "/"):
        raise RouterError("The router address must look like https://192.168.1.1 (no user name, path or ?).")
    try:
        port = p.port
    except ValueError:
        raise RouterError("The port in the router address is not valid.")
    if p.scheme == "http" and not is_local_host(p.hostname):
        raise RouterError("Use https:// unless the router is on your own network (a private address or a .lan name).")
    return urllib.parse.urlunsplit((p.scheme, p.hostname + (f":{port}" if port else ""), "", "", ""))


LOCAL_NETS = [ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "127.0.0.0/8",
                                                 "169.254.0.0/16", "fc00::/7", "fe80::/10", "::1/128")]


def is_local_host(host):
    """Your own network only: RFC 1918, ULA, link-local and loopback addresses, or a .lan/.local/.home.arpa name."""
    try:
        ip = ipaddress.ip_address(host)
        return any(ip in n for n in LOCAL_NETS if n.version == ip.version)
    except ValueError:
        return host.endswith((".lan", ".local", ".home.arpa")) or host in ("openwrt", "router")


def valid_user(user):
    user = (user or "").strip()
    if not USER_RE.match(user):
        raise RouterError("Router user: letters, digits, . _ and -, up to 32 characters (for example victorlinux).")
    if user == "root":
        raise RouterError("Use the read-only router account, not root. `victor-router acl` shows how to make it.")
    return user


def fingerprint(der):
    h = hashlib.sha256(der).hexdigest().upper()
    return ":".join(h[i:i + 2] for i in range(0, len(h), 2))


def acl_json():
    return json.dumps({ACL_NAME: {"description": "VictorLinux read-only router status",
                                  "read": {"ubus": READ_CALLS}}}, indent=2) + "\n"


def router_steps(user="victorlinux"):
    """What the owner runs ON THE ROUTER, once, to make the read-only account. VictorLinux never runs this."""
    return (
        "On the router (ssh root@192.168.1.1), once:\n"
        f"1. Save this as /usr/share/rpcd/acl.d/{ACL_NAME}.json:\n\n{acl_json()}\n"
        "2. Make a password hash (choose a long password; you will type it into VictorLinux):\n"
        "   uhttpd -m 'YOUR-LONG-PASSWORD'\n"
        "3. Add this to /etc/config/rpcd, with the hash from step 2:\n\n"
        "config login\n"
        f"\toption username '{user}'\n"
        "\toption password 'PASTE-THE-HASH'\n"
        f"\tlist read '{ACL_NAME}'\n\n"
        "4. /etc/init.d/rpcd restart\n"
        "To see the router's certificate fingerprint for comparison: "
        "openssl x509 -in /etc/uhttpd.crt -noout -fingerprint -sha256\n"
        "(use `openssl x509 -inform der -in /etc/uhttpd.crt ...` if your router keeps it in DER form)\n")


class Client:
    """Minimal ubus JSON-RPC client. `connect` is injectable so tests run without a router.
    ALLOWED is the only list of calls this client sends; this read-only client allows READ_CALLS and nothing else."""
    ALLOWED = READ_CALLS

    def __init__(self, url, pin=None, connect=None):
        self.url = normalize_url(url)
        self.pin = pin
        self._connect = connect or self._default_connect
        self.seen_fingerprint = None

    def _default_connect(self):
        p = urllib.parse.urlsplit(self.url)
        if p.scheme == "https":
            ctx = ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = ssl.CERT_NONE             # self-signed: identity comes from the pinned fingerprint
            conn = http.client.HTTPSConnection(p.hostname, p.port or 443, timeout=TIMEOUT, context=ctx)
        else:
            conn = http.client.HTTPConnection(p.hostname, p.port or 80, timeout=TIMEOUT)
        conn.connect()
        return conn

    def open(self):
        try:
            conn = self._connect()
        except (OSError, socket.timeout, ssl.SSLError) as e:
            raise RouterError(f"Could not reach the router at {self.url} ({e.__class__.__name__}).")
        if self.url.startswith("https://"):
            der = conn.sock.getpeercert(binary_form=True) if conn.sock else None
            if not der:
                conn.close()
                raise RouterError("The router sent no certificate.")
            self.seen_fingerprint = fingerprint(der)
            if self.pin is not None and self.seen_fingerprint != self.pin:
                conn.close()
                raise RouterError("The router's certificate is not the one you confirmed before. Nothing was sent. "
                                  "If you replaced the certificate on purpose, set the router up again.")
        return conn

    def rpc(self, session, obj, method, args=None, conn=None):
        if obj != "session" and method not in self.ALLOWED.get(obj, []):
            raise RouterError(f"{obj} {method} is not one of VictorLinux's read-only calls.")
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "call",
                           "params": [session, obj, method, args or {}]})
        own = conn is None
        conn = conn or self.open()
        try:
            conn.request("POST", "/ubus", body=body, headers={"Content-Type": "application/json"})
            resp = conn.getresponse()
            data = resp.read(2 << 20)
        except (OSError, http.client.HTTPException, socket.timeout) as e:
            raise NoAnswer(f"The router did not answer ({e.__class__.__name__}).")
        finally:
            if own:
                conn.close()
        if resp.status == 404:
            raise RouterError("The router has no /ubus page. Install LuCI (it brings uhttpd-mod-ubus) or check the address.")
        try:
            msg = json.loads(data)
        except ValueError:
            raise RouterError("The router's answer was not JSON. Is this an OpenWrt router?")
        if not isinstance(msg, dict):
            raise RouterError("The router's answer was not a ubus answer. Is this an OpenWrt router?")
        if "error" in msg:
            err = msg["error"] if isinstance(msg.get("error"), dict) else {}
            raise RouterError(f"The router refused the call: {str(err.get('message', ''))[:80]}.", err.get("code"))
        res = msg.get("result") or []
        code = res[0] if res else -1
        if code == 6:
            raise RouterError(f"The router account may not read {obj} {method}. Check the ACL from `victor-router acl`.", 6)
        if code != 0:
            raise RouterError(f"The router answered {obj} {method} with error {code}.", code)
        return res[1] if len(res) > 1 else {}

    def login(self, user, password, conn=None):
        try:
            r = self.rpc(NULL_SESSION, "session", "login", {"username": user, "password": password}, conn=conn)
        except RouterError as e:
            if e.code == 6:
                raise RouterError("The router did not accept that user name and password.")
            raise
        sid = r.get("ubus_rpc_session") if isinstance(r, dict) else None
        if not sid:
            raise RouterError("The router did not accept that user name and password.")
        return sid


def _first_addr(iface, key):
    for a in iface.get(key) or []:
        if a.get("address"):
            return f"{a['address']}/{a.get('mask', '')}".rstrip("/")
    return ""


def summarize(board, info, interfaces, leases, wifi):
    """Plain status object for the screens (no secrets, nothing from the router used as an instruction)."""
    ifs = interfaces.get("interface") or []
    wan = next((i for i in ifs if i.get("interface") == "wan"), None) or \
        next((i for i in ifs if i.get("interface", "").startswith("wan")), None)
    rel = board.get("release") or {}
    devices = []
    for lease in (leases.get("dhcp_leases") or []) + (leases.get("dhcp6_leases") or []):
        devices.append({"name": str(lease.get("hostname") or "")[:63],
                        "ip": str(lease.get("ipaddr") or (lease.get("ip6addrs") or [""])[0])[:64],
                        "mac": str(lease.get("macaddr") or "")[:17]})
    return {
        "model": str(board.get("model") or "")[:80],
        "firmware": " ".join(x for x in (rel.get("distribution"), rel.get("version")) if x)[:80],
        "uptime_s": int(info.get("uptime") or 0),
        "memory": {"total": (info.get("memory") or {}).get("total"), "free": (info.get("memory") or {}).get("free")},
        "internet": {"up": bool(wan and wan.get("up")), "interface": (wan or {}).get("interface", ""),
                     "address": _first_addr(wan or {}, "ipv4-address"), "proto": (wan or {}).get("proto", "")},
        "wifi": [{"device": str(w.get("device", ""))[:32], "ssid": str(w.get("ssid") or "")[:64],
                  "clients": int(w.get("clients") or 0)} for w in wifi],
        "devices": sorted(devices, key=lambda d: (d["name"] == "", d["name"], d["ip"])),
    }


def read_status(client, user, password):
    """One fresh connection per call (uhttpd may close after each answer); the pin is checked on every one."""
    sid = client.login(user, password)
    board = client.rpc(sid, "system", "board")
    info = client.rpc(sid, "system", "info")
    interfaces = client.rpc(sid, "network.interface", "dump")
    try:
        leases = client.rpc(sid, "luci-rpc", "getDHCPLeases")
    except RouterError:
        leases = {}
    wifi = []
    try:
        devs = client.rpc(sid, "iwinfo", "devices").get("devices") or []
    except RouterError:
        devs = []
    for d in devs[:8]:
        if not isinstance(d, str) or not re.match(r"^[A-Za-z0-9_.-]{1,32}$", d):
            continue
        try:
            i = client.rpc(sid, "iwinfo", "info", {"device": d})
            a = client.rpc(sid, "iwinfo", "assoclist", {"device": d})
        except RouterError:
            continue
        wifi.append({"device": d, "ssid": i.get("ssid"), "clients": len(a.get("results") or [])})
    return summarize(board, info, interfaces, leases, wifi)


# ------------------------------------------------------------------ settings in the owner's data folder

def config_path(base):
    return os.path.join(base, "secrets", "router.json")


def load_config(base):
    try:
        with open(config_path(base)) as f:
            c = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(c, dict) or not all(isinstance(c.get(k), str) for k in ("url", "user", "password")):
        return None
    return c


def save_config(base, url, user, password, pin):
    d = os.path.join(base, "secrets")
    os.makedirs(d, mode=0o700, exist_ok=True)
    path, tmp = config_path(base), config_path(base) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump({"url": url, "user": user, "password": password, "pin": pin}, f)
    os.replace(tmp, path)


def forget(base):
    try:
        os.unlink(config_path(base))
        return True
    except FileNotFoundError:
        return False
