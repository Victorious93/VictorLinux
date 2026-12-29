"""Safe changes to your OpenWrt router: turn a Wi-Fi radio, a Wi-Fi network or a VPN interface on or off.

Every change undoes itself after 2 minutes unless you press Keep. The undo runs ON THE ROUTER: VictorLinux uses
rpcd's own "apply with rollback" (`uci apply {rollback: true, timeout: 120}`). rpcd copies the old settings, saves the
new ones, reloads, and puts the old settings back by itself when the timer runs out, unless `uci confirm` arrives from
the same login session first. So a change that cuts this PC off from the router (for example turning off the Wi-Fi the
PC uses) comes back on its own. VictorLinux never sends `uci commit` (that would skip the undo).

What VictorLinux sends is limited here, in code: only the `disabled` option of a `wifi-device` or `wifi-iface` section
in /etc/config/wireless, or of a VPN `interface` section (WireGuard, OpenVPN and similar) in /etc/config/network.
LAN, WAN and every other interface are refused before anything is sent. Firewall changes are not offered.

The router-side account limit is per config file (that is how rpcd ACLs work): the change account may write
/etc/config/wireless and /etc/config/network. VictorLinux reads those files to list what can be switched and copies
only whitelisted fields (never Wi-Fi keys or VPN private keys).

Changes need https:// with the pinned certificate; plain http:// stays read-only.
No root helper is involved. The VictorLinux side is the Victorious Mesh phone app's idea, rebuilt here; the app is not
needed.
"""
import json
import os
import re
import time

import victorrouter as vr

CHANGE_ACL_NAME = "victorlinux-change"
CONFIGS = ("wireless", "network")
# Calls this client may send, on top of the read-only status calls. Never a plain commit: it has no undo.
CHANGE_READ = {"uci": ["get"]}
CHANGE_WRITE = {"uci": ["set", "revert", "apply", "confirm", "rollback"]}
UNDO_SECONDS = 120
VPN_PROTOS = frozenset({"wireguard", "openvpn", "openconnect", "vpnc", "strongswan", "pptp", "l2tp", "sstp",
                        "zerotier", "tailscale"})
NEVER_SWITCH = frozenset({"loopback", "lan", "wan", "wan6"})
SECTION_RE = re.compile(r"^[A-Za-z0-9_]{1,64}$")
SWITCH_RE = re.compile(r"^(wifi-radio|wifi-net|vpn):([A-Za-z0-9_]{1,64})$")
BANDS = {"2g": "2.4 GHz", "5g": "5 GHz", "6g": "6 GHz", "60g": "60 GHz"}
# ubus statuses (libubus): 0 ok, 4 not found, 5 no data, 6 permission denied. -32002 = JSON-RPC "Access denied".
NO_DATA, PERMISSION_DENIED, ACCESS_DENIED = 5, 6, -32002


def _merge(*maps):
    out = {}
    for m in maps:
        for obj, methods in m.items():
            out.setdefault(obj, [])
            out[obj] = out[obj] + [x for x in methods if x not in out[obj]]
    return out


class ChangeClient(vr.Client):
    """The read-only client plus the few uci calls a safe change needs."""
    ALLOWED = _merge(vr.READ_CALLS, CHANGE_READ, CHANGE_WRITE)


def change_acl_json():
    return json.dumps({CHANGE_ACL_NAME: {
        "description": "VictorLinux router changes (Wi-Fi and VPN on/off, always with a 2-minute automatic undo)",
        "read": {"ubus": CHANGE_READ, "uci": list(CONFIGS)},
        "write": {"ubus": CHANGE_WRITE, "uci": list(CONFIGS)},
    }}, indent=2) + "\n"


def change_steps(user="victorlinux"):
    """What the owner runs ON THE ROUTER, once, to let the VictorLinux account make changes. Optional."""
    return (
        "Optional: let VictorLinux turn Wi-Fi and VPN on or off. First make the read-only account "
        "(`victor-router acl`). Then on the router (ssh root@192.168.1.1), once:\n"
        f"1. Save this as /usr/share/rpcd/acl.d/{CHANGE_ACL_NAME}.json:\n\n{change_acl_json()}\n"
        f"2. In /etc/config/rpcd, add this line to the '{user}' login section (keep its `list read` line):\n\n"
        f"\tlist write '{CHANGE_ACL_NAME}'\n\n"
        "3. /etc/init.d/rpcd restart\n"
        "What this allows: the account may change /etc/config/wireless and /etc/config/network on the router "
        "(rpcd limits by file). VictorLinux itself only turns a Wi-Fi radio, a Wi-Fi network or a VPN interface on "
        "or off, and every change undoes itself after 2 minutes unless you press Keep.\n"
        "To take it back: delete that line and the file, then /etc/init.d/rpcd restart.\n")


def _clean(value, n=64):
    s = value if isinstance(value, str) else ("" if value is None else str(value))
    return "".join(ch for ch in s if ch.isprintable())[:n]


def _is_on(sec):
    v = sec.get("disabled")
    return not (isinstance(v, str) and v.strip().lower() in ("1", "true", "yes", "on"))


def _sections(values):
    """Sections in the router's own order; only safe names, only table values."""
    if not isinstance(values, dict):
        return []
    items = [(n, s) for n, s in values.items() if isinstance(s, dict) and SECTION_RE.match(str(n))]
    return sorted(items, key=lambda kv: (kv[1].get(".index") if isinstance(kv[1].get(".index"), int) else 1 << 30, kv[0]))


def switches_from(wireless, network):
    """Turn `uci get` answers into the list of switches. Copies only whitelisted fields."""
    out = []
    wl = _sections(wireless)
    radios = {}
    for name, s in wl:
        if s.get(".type") == "wifi-device":
            band = BANDS.get(_clean(s.get("band"), 8), _clean(s.get("band"), 8))
            radios[name] = _is_on(s)
            out.append({"id": f"wifi-radio:{name}", "kind": "wifi-radio", "on": _is_on(s),
                        "label": f"Wi-Fi radio {name}" + (f" ({band})" if band else "")})
    for name, s in wl:
        if s.get(".type") == "wifi-iface":
            dev = _clean(s.get("device"), 32)
            mode = _clean(s.get("mode"), 16)
            ssid = _clean(s.get("ssid"), 32)
            item = {"id": f"wifi-net:{name}", "kind": "wifi-net", "on": _is_on(s),
                    "label": f"Wi-Fi network \"{ssid or name}\"" + (f" ({mode} on {dev})" if mode or dev else "")}
            if dev in radios and not radios[dev]:
                item["note"] = f"its radio {dev} is off"
            out.append(item)
    for name, s in _sections(network):
        proto = _clean(s.get("proto"), 16).lower()
        if s.get(".type") == "interface" and proto in VPN_PROTOS and name not in NEVER_SWITCH:
            out.append({"id": f"vpn:{name}", "kind": "vpn", "on": _is_on(s), "label": f"VPN {name} ({proto})"})
    return out


def _target(switch_id):
    m = SWITCH_RE.match(switch_id or "")
    if not m:
        raise vr.RouterError("That is not a switch VictorLinux can change. `victor-router switches` lists them.")
    kind, section = m.groups()
    if kind == "vpn" and section in NEVER_SWITCH:
        raise vr.RouterError(f"VictorLinux never turns off {section}: you could lose the router.")
    return kind, ("network" if kind == "vpn" else "wireless"), section


def _needs_https(client):
    if not client.url.startswith("https://") or not client.pin:
        raise vr.RouterError("Router changes need https:// with the certificate you confirmed. Plain http:// stays "
                             "read-only. Install luci-ssl on the router, then set the router up again with https://.")


def _uci_get(client, sid, config):
    try:
        r = client.rpc(sid, "uci", "get", {"config": config})
    except vr.RouterError as e:
        if e.code in (PERMISSION_DENIED, ACCESS_DENIED):
            raise vr.RouterError("The router account may not make changes yet. `victor-router acl --changes` (or "
                                 "Router steps) shows the one-time step on the router.", e.code)
        raise
    return r.get("values") if isinstance(r, dict) else {}


def list_switches(client, user, password):
    _needs_https(client)
    sid = client.login(user, password)
    return switches_from(_uci_get(client, sid, "wireless"), _uci_get(client, sid, "network"))


# ------------------------------------------------------------------ the waiting change (secrets/router-pending.json)

def pending_path(base):
    return os.path.join(base, "secrets", "router-pending.json")


def load_pending(base, now=None):
    """The change that waits for Keep, or None. A change whose 2 minutes are over is cleared."""
    try:
        with open(pending_path(base)) as f:
            p = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(p, dict) or not isinstance(p.get("sid"), str) or not isinstance(p.get("deadline"), (int, float)):
        clear_pending(base)
        return None
    if (now or time.time()) > p["deadline"]:
        clear_pending(base)
        return None
    return p


def save_pending(base, pending):
    d = os.path.join(base, "secrets")
    os.makedirs(d, mode=0o700, exist_ok=True)
    path, tmp = pending_path(base), pending_path(base) + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(pending, f)
    os.replace(tmp, path)


def clear_pending(base):
    try:
        os.unlink(pending_path(base))
    except FileNotFoundError:
        pass


def public(pending, now=None):
    """What screens may show: no session id."""
    if not pending:
        return None
    left = max(0, int(round(pending["deadline"] - (now or time.time()))))
    return {"switch": pending.get("switch"), "label": pending.get("label"), "on": pending.get("on"),
            "seconds_left": left, "uncertain": bool(pending.get("uncertain"))}


def describe(sw, on):
    words = f"Turn {'on' if on else 'off'} {sw['label']}"
    warn = ""
    if sw["kind"] in ("wifi-radio", "wifi-net") and not on:
        warn = ("If this PC reaches the router over this Wi-Fi, it drops and you cannot press Keep; the router then "
                "turns it back on by itself within 2 minutes.")
    elif sw["kind"] == "vpn" and not on:
        warn = "Devices that use this VPN through the router lose it until you turn it back on."
    return words, warn


def apply_change(client, user, password, base, switch_id, on, now=None):
    """Stage one `disabled` change, apply it with the router's 2-minute undo, and remember it for Keep/Undo."""
    _needs_https(client)
    kind, config, section = _target(switch_id)
    if load_pending(base, now):
        raise vr.RouterError("Another router change is waiting for Keep or Undo. Finish that one first.")
    sid = client.login(user, password)
    current = {"wireless": None, "network": None}
    current[config] = _uci_get(client, sid, config)
    found = [s for s in switches_from(current["wireless"], current["network"]) if s["id"] == switch_id]
    if not found:
        raise vr.RouterError("The router has no such Wi-Fi radio, Wi-Fi network or VPN interface any more. "
                             "Nothing was changed.")
    sw = found[0]
    if sw["on"] == bool(on):
        raise vr.RouterError(f"{sw['label']} is already {'on' if on else 'off'}. Nothing was changed.")
    words, warn = describe(sw, on)

    def revert():
        try:
            client.rpc(sid, "uci", "revert", {"config": config})
        except vr.RouterError:
            pass

    try:
        client.rpc(sid, "uci", "set", {"config": config, "section": section, "values": {"disabled": "0" if on else "1"}})
    except vr.RouterError as e:
        revert()
        if e.code in (PERMISSION_DENIED, ACCESS_DENIED):
            raise vr.RouterError("The router account may not make changes yet. `victor-router acl --changes` shows "
                                 "the one-time step on the router. Nothing was changed.")
        raise vr.RouterError(f"The router did not take the change ({e}). Nothing was changed.")
    started = now or time.time()
    pending = {"sid": sid, "deadline": started + UNDO_SECONDS, "applied_at": started, "switch": switch_id,
               "on": bool(on), "label": sw["label"], "url": client.url, "pin": client.pin}
    try:
        client.rpc(sid, "uci", "apply", {"rollback": True, "timeout": UNDO_SECONDS})
    except vr.NoAnswer:
        # The apply may have reached the router before the connection dropped. Keep/Undo still work if it did.
        pending["uncertain"] = True
        save_pending(base, pending)
        return {"pending": public(pending, started), "words": words, "warning": warn,
                "message": "VictorLinux could not tell whether the router took the change (no answer). If it did, "
                           "the router undoes it by itself within 2 minutes unless you press Keep."}
    except vr.RouterError as e:
        revert()
        if e.code == PERMISSION_DENIED:
            raise vr.RouterError("The router refused: another change may be waiting there (for example from LuCI), "
                                 "or this account may not change these settings. Nothing was changed.")
        if e.code == NO_DATA:
            raise vr.RouterError("The router saw nothing to change. Nothing was changed.")
        raise vr.RouterError(f"The router did not apply the change ({e}). Nothing was changed.")
    save_pending(base, pending)
    return {"pending": public(pending, started), "words": words, "warning": warn,
            "message": f"Done: {words}. The router undoes it by itself in 2 minutes unless you press Keep."}


def _waiting(base, client_for, now=None):
    p = load_pending(base, now)
    if not p:
        raise vr.RouterError("No router change is waiting. (A change that was not kept is undone by the router "
                             "after 2 minutes.)")
    client = client_for(p)
    if client.url != p.get("url") or client.pin != p.get("pin"):
        clear_pending(base)
        raise vr.RouterError("The saved router changed since that change was made. The router undoes the change by "
                             "itself after 2 minutes.")
    return p, client


def keep(base, client_for, now=None):
    p, client = _waiting(base, client_for, now)
    try:
        client.rpc(p["sid"], "uci", "confirm")
    except vr.NoAnswer:
        raise vr.RouterError("The router did not answer. Try Keep again before the 2 minutes are over.")
    except vr.RouterError as e:
        if e.code == NO_DATA:
            clear_pending(base)
            raise vr.RouterError("No change was waiting on the router: it has already put the old setting back.")
        if e.code == PERMISSION_DENIED:
            clear_pending(base)
            raise vr.RouterError("A different change is waiting on the router (not this one). This change was "
                                 "already undone.")
        if e.code == ACCESS_DENIED:
            clear_pending(base)
            raise vr.RouterError("The router no longer knows this change's login (it may have restarted). It has "
                                 "most likely undone the change already.")
        raise
    clear_pending(base)
    return {"kept": True, "message": f"Kept: {'on' if p['on'] else 'off'} for {p['label']}."}


def undo(base, client_for, now=None):
    p, client = _waiting(base, client_for, now)
    try:
        client.rpc(p["sid"], "uci", "rollback")
    except vr.NoAnswer:
        raise vr.RouterError("The router did not answer. It still undoes the change by itself when the 2 minutes "
                             "are over.")
    except vr.RouterError as e:
        if e.code in (NO_DATA, PERMISSION_DENIED, ACCESS_DENIED):
            clear_pending(base)
            return {"undone": True, "message": "The router had already put the old setting back."}
        raise
    clear_pending(base)
    return {"undone": True, "message": f"Undone: {p['label']} is back as it was."}
