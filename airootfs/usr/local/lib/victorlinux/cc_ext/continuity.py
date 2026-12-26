"""Control Center > Continuity (Victorious Continuity Phase 1 directional grants). Owner-only.

Inherits every Control Center guard: the 127.0.0.1 listener, the Host-header check and the per-session token.
This module is a thin proxy to the fleet coordinator's private Unix admin socket (/continuity routes). It never
opens a network port, never starts the coordinator, and returns metadata only: peer ids and names, directions,
capabilities, expiries and redacted decision reasons. Pairing secrets, credentials and request payloads are
never read, returned or logged here.

Routes:
  GET  /api/continuity                 status, sharing, grants, paired peers, outstanding requests, decisions
  POST /api/continuity/sharing         {"enabled": true|false}
  POST /api/continuity/grants          {"peer_id", "direction", "capability", "ttl_s" | "expires_at_ms"}
  POST /api/continuity/grants/revoke   {"grant_id"}
  POST /api/continuity/peers/revoke    {"peer_id"}   (Continuity grants of that peer only; other peers untouched)
"""
import http.client
import json
import os
import re
import socket
import sys
import urllib.parse

ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")
DIRECTIONS = ("phone_to_pc", "pc_to_phone", "phone_to_phone")
CAPABILITIES = ("files", "sms", "clipboard", "notifications", "tabs", "documents", "workspace")
FORBIDDEN = ("root", "shell", "sending", "capture")
OFFLINE = ("The fleet coordinator is not running, so Continuity grants cannot be read or changed. "
           "Start it on the Fleet tab. Local AI and files keep working with Continuity off.")
TIMEOUT_S = 10


class _Unix(http.client.HTTPConnection):
    def __init__(self, path):
        super().__init__("localhost", timeout=TIMEOUT_S)
        self.path = path

    def connect(self):
        self.sock = socket.socket(socket.AF_UNIX)
        self.sock.settimeout(TIMEOUT_S)
        self.sock.connect(self.path)


def _fleet_lib(app):
    paths = []
    getter = getattr(app, "_fleet_lib_paths", None)
    if callable(getter):
        paths = list(getter())
    here = os.path.dirname(os.path.abspath(__file__))
    paths += [os.environ.get("VICTOR_FLEET_LIB", ""), "/usr/local/lib/victorfleet",
              os.path.abspath(os.path.join(here, "..", "..", "..", "..", "..", "fleet"))]
    for lib in paths:
        if lib and os.path.isdir(os.path.join(lib, "victorfleet")):
            if lib not in sys.path:
                sys.path.insert(0, lib)
            return True
    return False


def sock_path(app):
    """Same resolution as `victor-fleet`: VICTOR_FLEET_DIR, else the fleet persistence rules."""
    if _fleet_lib(app):
        try:
            from victorfleet import persistence
            d = os.environ.get("VICTOR_FLEET_DIR") or persistence.resolve()["path"]
            return os.path.join(d, "admin.sock")
        except Exception:  # noqa: BLE001 - fall back to the explicit override only
            pass
    d = os.environ.get("VICTOR_FLEET_DIR")
    return os.path.join(d, "admin.sock") if d else None


class Offline(Exception):
    pass


def admin(app, method, path, body=None):
    """(status, json) from the coordinator admin socket. Raises Offline when it is not running."""
    sp = sock_path(app)
    if not sp or not os.path.exists(sp):
        raise Offline()
    conn = _Unix(sp)
    try:
        conn.request(method, path, json.dumps(body) if method == "POST" else None,
                     {"Content-Type": "application/json"})
        r = conn.getresponse()
        raw = r.read()
    except (FileNotFoundError, ConnectionRefusedError, ConnectionResetError, socket.timeout, OSError):
        raise Offline()
    finally:
        conn.close()
    try:
        data = json.loads(raw or b"{}")
    except ValueError:
        data = {"error": {"message": "The coordinator returned an unreadable answer."}}
    return r.status, data


def _message(data, status):
    err = data.get("error") if isinstance(data, dict) else None
    if isinstance(err, dict):
        return str(err.get("message") or err.get("code") or "request refused")[:300]
    if isinstance(err, str):
        return err[:300]
    return "The coordinator refused the request (HTTP %d)." % status


def _pick(row, keys):
    return {k: row.get(k) for k in keys if isinstance(row, dict) and k in row}


def _offline_view():
    return 200, {"coordinator_running": False, "continuity_sharing": False, "message": OFFLINE,
                 "grants": [], "peers": [], "requests": [], "decisions": [],
                 "directions": list(DIRECTIONS), "capabilities": list(CAPABILITIES),
                 "forbidden": list(FORBIDDEN)}


def status(app, q):
    try:
        code, grants = admin(app, "GET", "/continuity")
        if code != 200:
            return 200, dict(_offline_view()[1], message=_message(grants, code))
        _, st = admin(app, "GET", "/status")
        _, reqs = admin(app, "GET", "/continuity/requests")
        _, dec = admin(app, "GET", "/continuity/decisions?n=100")
    except Offline:
        return _offline_view()
    names = {}
    peers = []
    for d in (st.get("devices") or []) if isinstance(st, dict) else []:
        if not isinstance(d, dict):
            continue
        names[d.get("id")] = d.get("name")
        if d.get("state") == "paired":
            peers.append({"id": d.get("id"), "name": d.get("name"), "connected": bool(d.get("connected"))})
    out_grants = []
    for g in grants.get("grants") or []:
        row = _pick(g, ("id", "peer_id", "direction", "capability", "expires_at_ms", "created_ms", "expired"))
        row["peer_name"] = names.get(row.get("peer_id"))
        out_grants.append(row)
    out_reqs = []
    for r in reqs if isinstance(reqs, list) else []:
        row = _pick(r, ("request_id", "peer_id", "direction", "capability", "state", "reason"))
        row["peer_name"] = names.get(row.get("peer_id"))
        out_reqs.append(row)
    out_dec = []
    for d in dec if isinstance(dec, list) else []:
        row = _pick(d, ("id", "at_ms", "decision", "peer_id", "direction", "capability", "request_id", "reason"))
        row["peer_name"] = names.get(row.get("peer_id"))
        out_dec.append(row)
    return 200, {"coordinator_running": True, "continuity_sharing": bool(grants.get("continuity_sharing")),
                 "grants": out_grants, "peers": peers, "requests": out_reqs, "decisions": out_dec,
                 "directions": list(DIRECTIONS), "capabilities": list(CAPABILITIES),
                 "forbidden": list(FORBIDDEN)}


def _post(app, path, body, ok_message):
    try:
        code, data = admin(app, "POST", path, body)
    except Offline:
        return 503, {"error": OFFLINE, "coordinator_running": False}
    if code != 200:
        return (code if code in (400, 403, 404) else 400), {"error": _message(data, code)}
    out = {"ok": True, "message": ok_message}
    if isinstance(data, dict):
        out["result"] = {k: v for k, v in data.items()
                         if k in ("grant_id", "peer_id", "direction", "capability", "expires_at_ms",
                                  "continuity_sharing", "cancelled_requests", "grants_removed", "revoked")}
    return 200, out


def sharing(app, b):
    if not isinstance(b, dict) or type(b.get("enabled")) is not bool:
        return 400, {"error": "enabled must be true or false."}
    on = b["enabled"]
    return _post(app, "/continuity/sharing", {"enabled": on},
                 "Continuity sharing turned on." if on else
                 "Continuity sharing turned off. Outstanding Continuity requests were cancelled.")


def _int(v):
    if type(v) is bool:
        return None
    if type(v) is int:
        return v
    if isinstance(v, str) and re.fullmatch(r"-?\d{1,16}", v.strip()):
        return int(v.strip())
    return None


def create_grant(app, b):
    if not isinstance(b, dict):
        return 400, {"error": "bad request"}
    extra = set(b) - {"peer_id", "direction", "capability", "ttl_s", "expires_at_ms"}
    if extra:
        return 400, {"error": "A grant accepts peer, direction, capability and expiry only."}
    peer = b.get("peer_id")
    if not isinstance(peer, str) or not ID_RE.fullmatch(peer):
        return 400, {"error": "Choose a paired peer."}
    direction, capability = b.get("direction"), b.get("capability")
    if isinstance(capability, str) and capability.lower() in FORBIDDEN:
        return 403, {"error": "root, shell, sending and capture privileges are never granted by Continuity."}
    if direction not in DIRECTIONS:
        return 400, {"error": "Direction must be one of " + ", ".join(DIRECTIONS) + "."}
    if capability not in CAPABILITIES:
        return 400, {"error": "Capability must be one of " + ", ".join(CAPABILITIES) + "."}
    body = {"peer_id": peer, "direction": direction, "capability": capability}
    if "ttl_s" in b and "expires_at_ms" in b:
        return 400, {"error": "Give a duration or an expiry time, not both."}
    if "ttl_s" in b:
        ttl = _int(b["ttl_s"])
        if ttl is None or ttl <= 0:
            return 400, {"error": "The duration must be a positive number of seconds."}
        body["ttl_s"] = ttl
    elif "expires_at_ms" in b:
        exp = _int(b["expires_at_ms"])
        if exp is None:
            return 400, {"error": "The expiry time must be a Unix time in milliseconds."}
        body["expires_at_ms"] = exp
    else:
        return 400, {"error": "A grant needs an expiry: a duration or an expiry time."}
    return _post(app, "/continuity/grants", body, "Grant saved. It applies to this peer's next Continuity request.")


def revoke_grant(app, b):
    gid = b.get("grant_id") if isinstance(b, dict) else None
    if not isinstance(gid, str) or not ID_RE.fullmatch(gid):
        return 400, {"error": "A grant id is required."}
    return _post(app, "/continuity/grants/%s/revoke" % urllib.parse.quote(gid, safe=""),
                 {}, "Grant revoked. Its outstanding requests were cancelled.")


def revoke_peer(app, b):
    pid = b.get("peer_id") if isinstance(b, dict) else None
    if not isinstance(pid, str) or not ID_RE.fullmatch(pid):
        return 400, {"error": "A peer id is required."}
    return _post(app, "/continuity/peers/%s/revoke" % urllib.parse.quote(pid, safe=""),
                 {}, "Continuity grants for this peer revoked. Other peers keep theirs.")


ROUTES = {
    ("GET", "/api/continuity"): status,
    ("POST", "/api/continuity/sharing"): sharing,
    ("POST", "/api/continuity/grants"): create_grant,
    ("POST", "/api/continuity/grants/revoke"): revoke_grant,
    ("POST", "/api/continuity/peers/revoke"): revoke_peer,
}
