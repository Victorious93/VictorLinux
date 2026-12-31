"""Private RustDeskV server (rendezvous `hbbs` + relay `hbbr`) hosted on this PC. Off until the owner turns it on.

Used by `victor-rustdeskv server ...` through the root half, victor-rustdeskv-priv. The binaries are the unmodified
upstream rustdesk-server OSS release (AGPL-3.0), checked against a pinned SHA-256 when the image is built.

Reachability is private only, enforced twice:
  * nftables: the set `rdsrv_src` (interface . source network) is empty unless the server is running;
  * systemd: both units have IPAddressDeny=any plus private ranges only, so the servers can neither be reached from a
    public address nor contact one (upstream hbbs otherwise checks for updates on the internet once a day).
"""
import base64
import binascii
import ipaddress
import json
import os
import subprocess
import time

import victorrustdeskv as rv

try:                                   # Arch keeps safefs next to the helpers, the Debian edition inside victorlib/
    import safefs
except ImportError:                    # pragma: no cover
    from victorlib import safefs

BIN_DIR = "/usr/lib/victorlinux/rustdesk-server"
HBBS_UNIT = "victor-rustdeskv-hbbs.service"
HBBR_UNIT = "victor-rustdeskv-hbbr.service"
NFT_SET = ("inet", "victor", "rdsrv_src")
MESH_IF = "tailscale0"
MESH_NET = ipaddress.ip_network("100.64.0.0/10")
NOT_LAN = ("lo", MESH_IF, "wg", "tun", "tap", "docker", "podman", "veth", "br-", "virbr", "cni")   # prefixes
LAN_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16"))
RELAY_MARK = "# Written by: victor-rustdeskv server (removed again by: victor-rustdeskv server off)"
KEY_FILE, PUB_FILE, CONF_FILE = "id_ed25519", "id_ed25519.pub", "server.json"
PERSIST_PREFIX = "server-"             # names inside the persistent rustdeskv folder


class ServerError(RuntimeError):
    pass


def data_dir():
    return os.path.join(rv.STATE_DIR, "server")


def marker():
    """Present = the server units may start (ConditionPathExists in both)."""
    return os.path.join(rv.STATE_DIR, "server-on")


def run(cmd, timeout=30):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, "", f"{cmd[0]} not found")
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"{cmd[0]} timed out")


def installed():
    return all(os.access(os.path.join(BIN_DIR, n), os.X_OK) for n in ("hbbs", "hbbr", "rustdesk-utils"))


# ------------------------------------------------------------------ which private network

def _ip_json(*args):
    r = run(["ip", "-j", "-4", *args], timeout=10)
    if r.returncode != 0:
        return []
    try:
        return json.loads(r.stdout or "[]")
    except ValueError:
        return []


def _addresses(iface):
    for link in _ip_json("addr", "show", "dev", iface):
        for a in link.get("addr_info", []):
            if a.get("family") == "inet" and a.get("local"):
                yield a["local"], int(a.get("prefixlen", 32))


def validate_scope(cfg):
    """A saved or detected {scope, iface, addr, subnet} that can only ever describe a private network."""
    try:
        scope, iface = cfg["scope"], cfg["iface"]
        addr = ipaddress.IPv4Address(cfg["addr"])
        net = ipaddress.IPv4Network(cfg["subnet"])
    except (KeyError, TypeError, ValueError):
        raise ServerError("the saved server settings are not valid; run: victor-rustdeskv server on") from None
    if not (isinstance(iface, str) and 0 < len(iface) <= 15 and all(c.isalnum() or c in "-_." for c in iface)):
        raise ServerError("bad interface name")
    if scope == "mesh":
        ok = iface == MESH_IF and net == MESH_NET and addr in MESH_NET
    elif scope == "lan":
        ok = iface not in ("lo", MESH_IF) and addr in net and any(net.subnet_of(p) for p in LAN_NETS)
    else:
        ok = False
    if not ok:
        raise ServerError(f"{addr} on {iface} is not a private {scope} network")
    return {"scope": scope, "iface": iface, "addr": str(addr), "subnet": str(net)}


def detect(scope):
    if scope == "mesh":
        for addr, _ in _addresses(MESH_IF):
            if ipaddress.IPv4Address(addr) in MESH_NET:
                return validate_scope({"scope": "mesh", "iface": MESH_IF, "addr": addr, "subnet": str(MESH_NET)})
        raise ServerError("Victorious Mesh is not connected on this PC. Join it first (victor-mesh), "
                          "or serve your home network with: victor-rustdeskv server on lan")
    for route in _ip_json("route", "show", "default"):
        found = _lan_on(route.get("dev", ""))
        if found:
            return found[0]
    # A home network with no internet router has no default route: take the only private network there is.
    found = [c for link in _ip_json("addr", "show") for c in _lan_on(link.get("ifname", ""))]
    if len(found) == 1:
        return found[0]
    if found:
        raise ServerError("more than one private network and no default route: "
                          + ", ".join(f"{c['subnet']} on {c['iface']}" for c in found)
                          + ". Disconnect the ones you do not want to serve, or use: victor-rustdeskv server on")
    raise ServerError("no private home-network address found (only 10.x, 172.16-31.x and 192.168.x are accepted)")


def _lan_on(iface):
    """The private network on this interface as a one-item list, or [] when it cannot be a home network."""
    if not iface or iface.startswith(NOT_LAN):
        return []
    for addr, prefix in _addresses(iface):
        net = ipaddress.ip_network(f"{addr}/{prefix}", strict=False)
        if prefix < 32 and any(net.subnet_of(p) for p in LAN_NETS):
            return [validate_scope({"scope": "lan", "iface": iface, "addr": addr, "subnet": str(net)})]
    return []


# ------------------------------------------------------------------ firewall

def fw_close():
    run(["nft", "flush", "set", *NFT_SET], timeout=10)


def fw_open(cfg):
    cfg = validate_scope(cfg)
    fw_close()
    r = run(["nft", "add", "element", *NFT_SET, f'{{ "{cfg["iface"]}" . {cfg["subnet"]} }}'], timeout=10)
    if r.returncode != 0:
        raise ServerError("could not open the firewall: " + (r.stderr or r.stdout).strip()[-200:])


# ------------------------------------------------------------------ identity (key pair) and settings

def valid_pair(secret, public):
    """base64 of a 64-byte Ed25519 secret key whose second half is the 32-byte public key."""
    try:
        sk = base64.b64decode((secret or "").strip(), validate=True)
        pk = base64.b64decode((public or "").strip(), validate=True)
    except (binascii.Error, ValueError):
        return False
    return len(sk) == 64 and len(pk) == 32 and sk[32:] == pk


def parse_keypair(text):
    fields = dict(line.split(":", 1) for line in (text or "").splitlines() if ":" in line)
    secret = fields.get("Secret Key", "").strip()
    public = fields.get("Public Key", "").strip()
    if not valid_pair(secret, public):
        raise ServerError("could not generate the server key pair")
    return secret, public


def new_keypair():
    for _ in range(100):                # like upstream: no '/' or ':' in the public key clients type and share
        r = run([os.path.join(BIN_DIR, "rustdesk-utils"), "genkeypair"])
        if r.returncode != 0:
            break
        secret, public = parse_keypair(r.stdout)
        if "/" not in public and ":" not in public:
            return secret, public
    raise ServerError("could not generate the server key pair")


def _read(name):
    try:
        dfd = safefs.open_dir(data_dir())
    except FileNotFoundError:
        return None
    try:
        return safefs.read_file(dfd, name, limit=4096)
    finally:
        os.close(dfd)


def _write(name, text):
    os.makedirs(rv.STATE_DIR, mode=0o700, exist_ok=True)
    dfd = safefs.open_dir(data_dir(), create=True)
    try:
        safefs.write_file(dfd, name, text, mode=0o600)
    finally:
        os.close(dfd)


def _remove(dfd, *names):
    for name in names:
        try:
            os.unlink(name, dir_fd=dfd)
        except FileNotFoundError:
            pass


def public_key():
    return (_read(PUB_FILE) or "").strip()


def saved_config():
    text = _read(CONF_FILE)
    if not text:
        return None
    try:
        return validate_scope(json.loads(text))
    except ValueError:
        raise ServerError("the saved server settings are not valid; run: victor-rustdeskv server on") from None


def ensure_keys(pdfd):
    """Keep the existing identity (clients stay configured); else take the persistent one; else make a new one."""
    if valid_pair(_read(KEY_FILE), _read(PUB_FILE)):
        return
    pair = None
    if pdfd is not None:
        pair = (safefs.read_file(pdfd, PERSIST_PREFIX + KEY_FILE, limit=4096),
                safefs.read_file(pdfd, PERSIST_PREFIX + PUB_FILE, limit=4096))
        if not valid_pair(*pair):
            pair = None
    secret, public = pair or new_keypair()
    _write(KEY_FILE, secret.strip())
    _write(PUB_FILE, public.strip())


def persist(pdfd):
    """Keep only the identity on the data drive. The drive is not trusted (audit F-10), so it can never turn the server
    on or choose an address: after a reboot of a live system the owner runs `server on` again and clients keep the key."""
    if pdfd is None:
        return
    for name in (KEY_FILE, PUB_FILE):
        text = _read(name)
        if text is not None:
            safefs.write_file(pdfd, PERSIST_PREFIX + name, text, uid=0, gid=0, mode=0o600)


# ------------------------------------------------------------------ this PC's own RustDeskV host settings

def relay_text(cfg, key):
    return (f"{RELAY_MARK}\nrendezvous_server = {cfg['addr']}:21116\nrelay_server = {cfg['addr']}:21117\n"
            f"api_server =\nkey = {key}\n")


def _read_relay():
    try:
        with open(rv.RELAY_CONF) as f:
            return f.read()
    except FileNotFoundError:
        return ""


def use_here(cfg, key):
    """Point this PC's RustDeskV host at its own server, unless the owner already configured a different one."""
    current = _read_relay()
    if RELAY_MARK not in current:
        try:
            if any(rv.parse_relay(current).values()):
                return False
        except rv.SetupError:
            return False
        os.makedirs(rv.STATE_DIR, mode=0o700, exist_ok=True)
        with open(os.path.join(rv.STATE_DIR, "relay.conf.before-server"), "w") as f:
            f.write(current)
    os.makedirs(os.path.dirname(rv.RELAY_CONF), exist_ok=True)
    with open(rv.RELAY_CONF, "w") as f:
        f.write(relay_text(cfg, key))
    return True


def stop_using_here():
    if RELAY_MARK not in _read_relay():
        return
    backup = os.path.join(rv.STATE_DIR, "relay.conf.before-server")
    try:
        with open(backup) as f:
            before = f.read()
    except FileNotFoundError:
        before = ""
    with open(rv.RELAY_CONF, "w") as f:
        f.write(before)


# ------------------------------------------------------------------ verbs

def _active(unit):
    return run(["systemctl", "is-active", unit], timeout=10).stdout.strip()


def _start():
    run(["systemctl", "stop", HBBR_UNIT, HBBS_UNIT], timeout=60)
    run(["systemctl", "enable", HBBS_UNIT, HBBR_UNIT])
    run(["systemctl", "reset-failed", HBBS_UNIT, HBBR_UNIT])
    r = run(["systemctl", "start", HBBS_UNIT, HBBR_UNIT], timeout=90)
    time.sleep(3)                      # a server that rejects its key or port exits right after starting
    if r.returncode != 0 or _active(HBBS_UNIT) != "active" or _active(HBBR_UNIT) != "active":
        log = run(["journalctl", "-u", HBBS_UNIT, "-u", HBBR_UNIT, "-n", "12", "--no-pager"]).stdout
        raise ServerError("the server did not start: " + (log or r.stderr).strip()[-600:])


def turn_on(scope, pdfd):
    if not installed():
        raise ServerError("The RustDeskV server is not in this image (it was built with RustDeskV turned off).")
    cfg = detect(scope)
    ensure_keys(pdfd)
    _write(CONF_FILE, json.dumps(cfg))
    with open(marker(), "w") as f:
        f.write("1\n")
    try:
        _start()
    except ServerError:
        turn_off(pdfd)
        raise
    persist(pdfd)
    use_here(cfg, public_key())


def turn_off(pdfd, forget_identity=False):
    """Stop and stay off. The key pair is kept (clients stay configured) unless forget_identity."""
    run(["systemctl", "stop", HBBR_UNIT, HBBS_UNIT], timeout=60)
    fw_close()
    if os.path.exists(marker()):
        os.unlink(marker())
    stop_using_here()
    keys = [KEY_FILE, PUB_FILE] if forget_identity else []
    try:
        dfd = safefs.open_dir(data_dir())
    except FileNotFoundError:
        dfd = None
    if dfd is not None:
        try:
            _remove(dfd, CONF_FILE, *keys)
        finally:
            os.close(dfd)
    if pdfd is not None:
        _remove(pdfd, *[PERSIST_PREFIX + n for n in keys])


def info(persistent):
    """Everything a client needs. The public key is not a secret; the private key is never returned."""
    try:
        cfg, error = saved_config(), ""
    except (ServerError, OSError) as e:
        cfg, error = None, str(e)
    out = {"installed": installed(), "on": os.path.exists(marker()), "hbbs": _active(HBBS_UNIT),
           "hbbr": _active(HBBR_UNIT), "persistent": persistent, "error": error, "key": public_key(),
           "uses_here": RELAY_MARK in _read_relay()}
    if cfg:
        out.update(cfg)
        # tell the owner when the address clients were given is no longer this PC's address
        out["address_now"] = next((a for a, _ in _addresses(cfg["iface"])), "")
    return out


def client_config(addr, key):
    """The text RustDesk's mobile app reads from a QR code: `config=` + reversed base64 JSON (ServerConfig.decode)."""
    body = json.dumps({"host": f"{addr}:21116", "relay": f"{addr}:21117", "api": "", "key": key},
                      separators=(",", ":"))
    return "config=" + base64.urlsafe_b64encode(body.encode()).decode()[::-1]
