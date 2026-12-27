"""Control Center > Phone Boost (compute offload, v1: one model on one paired phone). Owner-only.

This is the reverse of Model Link: a paired phone that runs a small local model (a llama.cpp server on the phone)
can be offered to this PC as an extra inference endpoint for ONE chosen model. It reuses fleet enrollment (the
phone must be a paired fleet device), the Linked devices idea of per-device opt-in, and the Model Link transport
rules (modellink.classify): Victorious Mesh, pinned HTTPS on the LAN, or a loopback tunnel such as adb reverse.

Rules enforced here:
* Off by default. Every phone needs an explicit opt-in. Nothing is enabled by plugging a phone in.
* The PC's own local model stays primary. The phone answers only requests the owner sends to it from this page.
* Pinned keys: HTTPS needs the phone certificate's SHA-256 pin, checked before any request byte is sent.
* Never a public internet address, never a hostname (no DNS), never a proxy, never a redirect, never a cloud relay.
* No telemetry, no model downloads. The phone's API key is stored in an owner-only file and never returned.
* When the phone is unreachable the status says so. Nothing is sent anywhere else instead.
"""
import hashlib
import hmac
import http.client
import ipaddress
import json
import os
import re
import socket
import ssl
import stat
import threading
import time
import urllib.parse

import modellink
import victorcommon as tc
from cc_ext import continuity

SCHEMA = 1
MAX_DEVICES = 16
MAX_RESPONSE = 1 << 20
PROBE_TIMEOUT = 4
ASK_TIMEOUT = 120
ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")
PIN_RE = re.compile(r"^[0-9a-f]{64}$")
MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,127}$")
LOCK = threading.Lock()

OFFLINE = ("The fleet coordinator is not running, so paired phones cannot be listed. Start it on the Fleet tab. "
           "Local AI on this PC keeps working with Phone Boost off.")


class BoostError(ValueError):
    pass


# ------------------------------------------------------------------ storage --
def cfg_path():
    return tc.data_path("config", "phone-boost.json")


def _default():
    return {"schema": SCHEMA, "enabled": False, "selected": None, "devices": {}}


def load():
    p = cfg_path()
    if not p or not os.path.exists(p):
        return _default()
    try:
        st = os.lstat(p)
        if not stat.S_ISREG(st.st_mode):
            return _default()
        with open(p, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return _default()
    if not isinstance(data, dict) or data.get("schema") != SCHEMA or not isinstance(data.get("devices"), dict):
        return _default()
    out = _default()
    out["enabled"] = data.get("enabled") is True
    out["devices"] = {k: v for k, v in data["devices"].items() if ID_RE.fullmatch(k) and isinstance(v, dict)}
    sel = data.get("selected")
    out["selected"] = sel if isinstance(sel, str) and sel in out["devices"] else None
    return out


def save(cfg):
    p = cfg_path()
    if not p:
        raise BoostError("Set up storage first (Storage tab) so Phone Boost settings can be saved.")
    d = os.path.dirname(p)
    os.makedirs(d, exist_ok=True)
    if os.path.islink(d) or (os.path.lexists(p) and not stat.S_ISREG(os.lstat(p).st_mode)):
        raise BoostError("Refusing to write Phone Boost settings through a link.")
    tc.atomic_write(p, json.dumps(cfg, indent=2), 0o600)
    os.chmod(p, 0o600)


# ----------------------------------------------------------------- endpoint --
def parse_endpoint(url, pin):
    """Validate the phone endpoint. Returns dict(scheme, host, port, kind, pin). Raises BoostError."""
    if not isinstance(url, str) or not url.strip() or len(url) > 200:
        raise BoostError("Enter the phone's address, for example https://100.x.y.z:8080.")
    try:
        u = urllib.parse.urlsplit(url.strip())
        port = u.port
    except ValueError:
        raise BoostError("The phone address is not valid.")
    if u.scheme not in ("http", "https"):
        raise BoostError("The phone address must start with https:// (or http:// on Victorious Mesh or a local tunnel).")
    if u.username is not None or u.password is not None or "@" in u.netloc:
        raise BoostError("Do not put a user name or password in the phone address.")
    if u.query or u.fragment or u.path not in ("", "/"):
        raise BoostError("Give only the phone's base address, without a path, query or fragment.")
    host = u.hostname or ""
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        raise BoostError("Use the phone's numeric IP address (Victorious Mesh or LAN). Names are not accepted, so no DNS lookup is made.")
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    kind = modellink.classify(str(ip))
    if kind == "public":
        raise BoostError("That is a public internet address. Phone Boost only reaches a phone over Victorious Mesh, your LAN, or a local tunnel.")
    if getattr(ip, "is_multicast", False) or ip.is_unspecified:
        raise BoostError("That address cannot be a phone.")
    if u.scheme == "http" and kind == "private":
        raise BoostError("On the LAN the phone must use HTTPS with a pinned certificate. Plain HTTP is allowed only over Victorious Mesh or a local tunnel.")
    pin = (pin or "").strip().lower().replace(":", "") if isinstance(pin or "", str) else None
    if pin is None:
        raise BoostError("The certificate pin must be text.")
    if u.scheme == "https":
        if not PIN_RE.fullmatch(pin):
            raise BoostError("HTTPS needs the phone certificate's SHA-256 pin: 64 hex characters.")
    elif pin:
        raise BoostError("A certificate pin only applies to https:// addresses.")
    return {"scheme": u.scheme, "host": str(ip), "port": port or (443 if u.scheme == "https" else 80),
            "kind": kind, "pin": pin}


def endpoint_text(ep):
    host = "[%s]" % ep["host"] if ":" in ep["host"] else ep["host"]
    return "%s://%s:%d" % (ep["scheme"], host, ep["port"])


class _Pinned(http.client.HTTPSConnection):
    def __init__(self, host, port, pin, timeout):
        super().__init__(host, port, timeout=timeout, context=ssl._create_unverified_context())
        self.pin = pin

    def connect(self):
        super().connect()
        got = hashlib.sha256(self.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(got, self.pin):
            self.close()
            raise ssl.SSLError("pin mismatch")


def call(ep, method, path, body=None, api_key=None, timeout=PROBE_TIMEOUT):
    """One request to the phone. Returns (status, json). Raises BoostError with a plain reason."""
    if ep["scheme"] == "https":
        conn = _Pinned(ep["host"], ep["port"], ep["pin"], timeout)
    else:
        conn = http.client.HTTPConnection(ep["host"], ep["port"], timeout=timeout)
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    try:
        conn.request(method, path, data, headers)
        r = conn.getresponse()
        raw = r.read(MAX_RESPONSE + 1)
        status = r.status
    except ssl.SSLError as e:
        if "pin mismatch" in str(e):
            raise BoostError("The phone's certificate does not match the pinned key. Nothing was sent.")
        raise BoostError("The secure connection to the phone failed. Nothing was sent anywhere else.")
    except (socket.timeout, TimeoutError):
        raise BoostError("The phone did not answer in time. It is unreachable or busy.")
    except (ConnectionRefusedError, OSError, http.client.HTTPException):
        raise BoostError("The phone is unreachable at %s." % endpoint_text(ep))
    finally:
        conn.close()
    if 300 <= status < 400:
        raise BoostError("The phone answered with a redirect. Redirects are never followed.")
    if len(raw) > MAX_RESPONSE:
        raise BoostError("The phone's answer was too large.")
    try:
        out = json.loads(raw or b"{}")
    except ValueError:
        out = {}
    return status, out


def probe(dev):
    ep = dev["endpoint"]
    try:
        status, out = call(ep, "GET", "/v1/models", api_key=dev.get("api_key"))
    except BoostError as e:
        return {"reachable": False, "detail": str(e), "models": []}
    if status == 401 or status == 403:
        return {"reachable": False, "detail": "The phone refused the API key.", "models": []}
    if status != 200:
        return {"reachable": False, "detail": "The phone answered HTTP %d to /v1/models." % status, "models": []}
    ids = [m.get("id") for m in (out.get("data") or []) if isinstance(m, dict) and isinstance(m.get("id"), str)] \
        if isinstance(out, dict) else []
    ids = [i[:128] for i in ids][:32]
    model = dev.get("model")
    if model and ids and model not in ids:
        return {"reachable": True, "detail": "Reachable, but the phone does not list the chosen model %s." % model,
                "models": ids, "model_listed": False}
    return {"reachable": True, "detail": "Reachable.", "models": ids, "model_listed": (model in ids) if (model and ids) else None}


# -------------------------------------------------------------------- peers --
def paired(app):
    """(running, {device_id: {name, connected, state}}) from the fleet coordinator."""
    try:
        code, st = continuity.admin(app, "GET", "/status")
    except continuity.Offline:
        return False, {}
    if code != 200 or not isinstance(st, dict):
        return False, {}
    out = {}
    for d in st.get("devices") or []:
        if isinstance(d, dict) and isinstance(d.get("id"), str):
            out[d["id"]] = {"name": d.get("name"), "connected": bool(d.get("connected")), "state": d.get("state")}
    return True, out


def _public(dev):
    ep = dev.get("endpoint") or {}
    return {"opt_in": dev.get("opt_in") is True, "endpoint": endpoint_text(ep) if ep else None,
            "transport": ep.get("kind"), "tls": ep.get("scheme") == "https",
            "pin_sha256": ep.get("pin") or None, "has_api_key": bool(dev.get("api_key")),
            "model": dev.get("model")}


def status(app, q):
    cfg = load()
    running, peers = paired(app)
    rows = []
    ids = [i for i, p in peers.items() if p["state"] == "paired"]
    for i in cfg["devices"]:
        if i not in ids:
            ids.append(i)
    c = q.get("check") if isinstance(q, dict) else None
    c = c[0] if isinstance(c, list) and c else c
    check = c in ("1", "true")
    for i in ids:
        dev = cfg["devices"].get(i)
        p = peers.get(i)
        row = {"id": i, "name": (p or {}).get("name") or (dev or {}).get("name"),
               "paired": bool(p and p["state"] == "paired"), "connected": bool(p and p["connected"]),
               "configured": dev is not None, "selected": cfg["selected"] == i}
        if dev:
            row.update(_public(dev))
            if check and row["opt_in"]:
                row["probe"] = probe(dev)
        else:
            row.update({"opt_in": False, "endpoint": None, "model": None})
        rows.append(row)
    sel = cfg["selected"]
    active = bool(cfg["enabled"] and sel and cfg["devices"].get(sel, {}).get("opt_in")
                  and peers.get(sel, {}).get("state") == "paired")
    return 200, {"enabled": cfg["enabled"], "selected": sel, "active": active, "coordinator_running": running,
                 "message": None if running else OFFLINE, "devices": rows, "storage": bool(cfg_path()),
                 "primary": "This PC's local model stays primary. The phone answers only prompts you send to it here.",
                 "benefit": "Any speed or battery benefit from a phone is unmeasured."}


def _dev_id(b):
    i = b.get("id") if isinstance(b, dict) else None
    if not isinstance(i, str) or not ID_RE.fullmatch(i):
        raise BoostError("Choose a paired phone.")
    return i


def enable(app, b):
    if not isinstance(b, dict) or type(b.get("enabled")) is not bool:
        return 400, {"error": "enabled must be true or false."}
    with LOCK:
        cfg = load()
        cfg["enabled"] = b["enabled"]
        if not b["enabled"]:
            cfg["selected"] = None
        try:
            save(cfg)
        except BoostError as e:
            return 400, {"error": str(e)}
    return 200, {"ok": True, "message": "Phone Boost turned on. Choose a phone and opt it in." if b["enabled"]
                 else "Phone Boost turned off. Prompts stay on this PC."}


def configure(app, b):
    try:
        i = _dev_id(b)
        running, peers = paired(app)
        if not running:
            return 503, {"error": OFFLINE}
        if peers.get(i, {}).get("state") != "paired":
            return 400, {"error": "That phone is not paired with the fleet coordinator. Pair it on the Fleet tab first."}
        with LOCK:
            cfg = load()
            old = cfg["devices"].get(i, {})
            if i not in cfg["devices"] and len(cfg["devices"]) >= MAX_DEVICES:
                raise BoostError("At most %d phones can be set up for Phone Boost." % MAX_DEVICES)
            dev = dict(old)
            dev["name"] = peers[i].get("name")
            if "endpoint" in b or "pin_sha256" in b:
                dev["endpoint"] = parse_endpoint(b.get("endpoint", endpoint_text(old["endpoint"]) if old.get("endpoint") else ""),
                                                 b.get("pin_sha256", (old.get("endpoint") or {}).get("pin", "")))
            if not dev.get("endpoint"):
                raise BoostError("Enter the phone's address first.")
            if "model" in b:
                m = b.get("model")
                if not isinstance(m, str) or not MODEL_RE.fullmatch(m.strip()):
                    raise BoostError("Choose one model name as the phone reports it (letters, digits, . _ : + -).")
                dev["model"] = m.strip()
            if "api_key" in b:
                k = b.get("api_key")
                if k in (None, ""):
                    dev.pop("api_key", None)
                elif not isinstance(k, str) or len(k) > 256 or not k.isprintable() or " " in k:
                    raise BoostError("The phone API key must be printable text without spaces.")
                else:
                    dev["api_key"] = k
            if "opt_in" in b:
                if type(b["opt_in"]) is not bool:
                    raise BoostError("opt_in must be true or false.")
                dev["opt_in"] = b["opt_in"]
            dev.setdefault("opt_in", False)
            if dev["opt_in"] and not dev.get("model"):
                raise BoostError("Choose the one model this phone offers before opting it in.")
            if not dev["opt_in"] and cfg["selected"] == i:
                cfg["selected"] = None
            cfg["devices"][i] = dev
            save(cfg)
    except BoostError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "message": "Saved for this phone."}


def select(app, b):
    try:
        with LOCK:
            cfg = load()
            if not cfg["enabled"]:
                raise BoostError("Phone Boost is off. Turn it on first.")
            if isinstance(b, dict) and b.get("id") in (None, ""):
                cfg["selected"] = None
                save(cfg)
                return 200, {"ok": True, "message": "No phone selected. Prompts stay on this PC."}
            i = _dev_id(b)
            dev = cfg["devices"].get(i)
            if not dev or not dev.get("opt_in"):
                raise BoostError("Opt this phone in before selecting it.")
            running, peers = paired(app)
            if not running or peers.get(i, {}).get("state") != "paired":
                raise BoostError("That phone is not paired right now.")
            cfg["selected"] = i
            save(cfg)
    except BoostError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "message": "Selected. Prompts you send from Phone Boost go to this phone's chosen model."}


def remove(app, b):
    try:
        i = _dev_id(b)
        with LOCK:
            cfg = load()
            cfg["devices"].pop(i, None)
            if cfg["selected"] == i:
                cfg["selected"] = None
            save(cfg)
    except BoostError as e:
        return 400, {"error": str(e)}
    return 200, {"ok": True, "message": "Phone Boost settings and stored key for this phone removed."}


def check(app, b):
    try:
        i = _dev_id(b)
    except BoostError as e:
        return 400, {"error": str(e)}
    dev = load()["devices"].get(i)
    if not dev:
        return 400, {"error": "Set up this phone first."}
    return 200, dict(probe(dev), ok=True)


def ask(app, b):
    prompt = b.get("prompt") if isinstance(b, dict) else None
    if not isinstance(prompt, str) or not prompt.strip() or len(prompt) > 8000:
        return 400, {"error": "Enter a prompt of up to 8000 characters."}
    cfg = load()
    if not cfg["enabled"]:
        return 409, {"error": "Phone Boost is off. Nothing was sent.", "code": "boost_off"}
    i = cfg["selected"]
    dev = cfg["devices"].get(i) if i else None
    if not dev or not dev.get("opt_in"):
        return 409, {"error": "No opted-in phone is selected. Nothing was sent.", "code": "no_phone_selected"}
    running, peers = paired(app)
    if not running or peers.get(i, {}).get("state") != "paired":
        return 409, {"error": "The selected phone is no longer paired. Nothing was sent anywhere else.", "code": "not_paired"}
    body = {"model": dev["model"], "messages": [{"role": "user", "content": prompt}], "max_tokens": 512, "stream": False}
    t0 = time.monotonic()
    try:
        st, out = call(dev["endpoint"], "POST", "/v1/chat/completions", body, dev.get("api_key"), ASK_TIMEOUT)
    except BoostError as e:
        return 503, {"error": str(e) + " Nothing was sent anywhere else; this PC's local model is unchanged.",
                     "code": "phone_unreachable", "phone": i}
    if st != 200:
        return 502, {"error": "The phone refused the request (HTTP %d). Nothing was sent anywhere else." % st,
                     "code": "phone_refused", "phone": i}
    try:
        text = out["choices"][0]["message"]["content"]
        assert isinstance(text, str)
    except (KeyError, IndexError, TypeError, AssertionError):
        return 502, {"error": "The phone's answer was not a chat completion. Nothing was sent anywhere else.",
                     "code": "bad_answer", "phone": i}
    answered = out.get("model") if isinstance(out.get("model"), str) else None
    return 200, {"ok": True, "phone": i, "model": dev["model"], "answered_model": answered,
                 "text": text[:20000], "elapsed_ms": int((time.monotonic() - t0) * 1000)}


ROUTES = {
    ("GET", "/api/phone-boost"): status,
    ("POST", "/api/phone-boost/enable"): enable,
    ("POST", "/api/phone-boost/device"): configure,
    ("POST", "/api/phone-boost/select"): select,
    ("POST", "/api/phone-boost/remove"): remove,
    ("POST", "/api/phone-boost/check"): check,
    ("POST", "/api/phone-boost/ask"): ask,
}
