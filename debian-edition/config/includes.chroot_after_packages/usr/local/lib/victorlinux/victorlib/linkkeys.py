"""Named gateway keys for the Debian inference gateway (Model Link).

The legacy single-token file ``secrets/api.key`` is unchanged. Named keys live beside it in
``secrets/gateway-keys.json``: only SHA-256 hashes are stored, plus metadata (name, rpm, optional
link policy). A new key is returned exactly once. Admin writes are local (this process / victor-ctl);
the inference gateway only re-reads the file.

Phone pairing is off until the owner opens a window. The single-use token is stored as a hash.
Standard library only. Never logs a raw bearer secret.
"""
import base64
import hashlib
import hmac
import os
import re
import secrets as pysecrets
import threading
import time

from .common import data_path, read_json, write_json_atomic

NAME_RE = re.compile(r"^[\w .:@()-]{1,48}$")
PAIR_TTL = 600
PAIR_MAX_ATTEMPTS = 3
LINK_DEFAULT = {"models": "*", "scope": "private", "paused": False}
LINK_DEFAULT_RPM = 60
STORE_NAME = "gateway-keys.json"


def store_path():
    return data_path("secrets", STORE_NAME)


def sha(s):
    return hashlib.sha256(s.encode()).hexdigest()


def key_id(h):
    return h[:12]


def empty_store():
    return {"api_keys": [], "api_key_meta": {}}


def load_store(path=None):
    path = path or store_path()
    data = read_json(path, None)
    if not isinstance(data, dict):
        return empty_store()
    data.setdefault("api_keys", [])
    data.setdefault("api_key_meta", {})
    if not isinstance(data["api_keys"], list):
        data["api_keys"] = []
    if not isinstance(data["api_key_meta"], dict):
        data["api_key_meta"] = {}
    return migrate(data)


def save_store(sec, path=None):
    path = path or store_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    write_json_atomic(path, migrate(sec), 0o600)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return sec


def migrate(sec):
    meta = sec.setdefault("api_key_meta", {})
    keys = sec.setdefault("api_keys", [])
    for h in keys:
        meta.setdefault(h, {"name": "Key created before named keys", "created": None, "expires": None, "rpm": 0})
    for h in list(meta):
        if h not in keys:
            meta.pop(h)
    return sec


def create(sec, name, expires_days=0, rpm=0, link=None, now=None):
    name = (name or "").strip() or "Unnamed key"
    if not NAME_RE.match(name):
        raise ValueError("Key name: up to 48 letters, digits, spaces and . : @ ( ) - _")
    expires_days, rpm = int(expires_days or 0), int(rpm or 0)
    if not 0 <= expires_days <= 3650 or not 0 <= rpm <= 100000:
        raise ValueError("Expiry must be 0-3650 days and the limit 0-100000 requests per minute (0 = none).")
    migrate(sec)
    now = now or time.time()
    key = "victor-" + pysecrets.token_urlsafe(32)
    h = sha(key)
    sec["api_keys"].append(h)
    meta = {"name": name, "created": int(now),
            "expires": int(now + expires_days * 86400) if expires_days else None, "rpm": rpm}
    if link is not None:
        meta["link"] = dict(link)
    sec["api_key_meta"][h] = meta
    return key, public(h, meta)


def public(h, m, now=None):
    now = now or time.time()
    exp = m.get("expires")
    return {"id": key_id(h), "name": m.get("name"), "created": m.get("created"), "expires": exp,
            "rpm": m.get("rpm") or 0, "expired": bool(exp and now >= exp),
            "linked": isinstance(m.get("link"), dict)}


def listing(sec, now=None):
    migrate(sec)
    return [public(h, sec["api_key_meta"][h], now) for h in sec.get("api_keys") or []]


def find_hash(sec, kid):
    migrate(sec)
    for h in sec.get("api_keys") or []:
        if key_id(h) == kid:
            return h
    raise ValueError("No such device.")


def revoke(sec, kid):
    h = find_hash(sec, kid)
    sec["api_keys"].remove(h)
    sec["api_key_meta"].pop(h, None)
    return 1


def check(sec, presented, now=None):
    """-> (hash, meta, None) or (None, None, reason). Constant-time compare against every stored hash."""
    if not presented:
        return None, None, "missing"
    digest = sha(presented)
    match = None
    for h in sec.get("api_keys") or []:
        if hmac.compare_digest(digest, h):
            match = h
    if not match:
        return None, None, "invalid"
    meta = (sec.get("api_key_meta") or {}).get(match) or {}
    if meta.get("expires") and (now or time.time()) >= meta["expires"]:
        return None, None, "expired"
    return match, meta, None


class RateLimiter:
    def __init__(self):
        self.lock = threading.Lock()
        self.hits = {}

    def allow(self, kid, rpm, now=None):
        if not rpm:
            return True
        now = now or time.time()
        with self.lock:
            q = [t for t in self.hits.get(kid, []) if now - t < 60]
            ok = len(q) < rpm
            if ok:
                q.append(now)
            self.hits[kid] = q
            return ok


def start_pairing(sec, now=None, ttl=PAIR_TTL):
    now = int(now or time.time())
    raw = pysecrets.token_bytes(16)
    token = base64.urlsafe_b64encode(raw).decode().rstrip("=")
    sec["pairing"] = {"hash": sha(token), "expires": now + ttl, "attempts": 0}
    return token, now + ttl


def cancel_pairing(sec):
    sec.pop("pairing", None)


def pairing_state(sec, now=None):
    p = sec.get("pairing")
    if not p or (now or time.time()) >= p.get("expires", 0) or p.get("attempts", 0) >= PAIR_MAX_ATTEMPTS:
        return {"active": False}
    return {"active": True, "expires": p["expires"]}


def redeem(sec, token, device, now=None):
    """Consume the single-use token and mint a named linked key. -> (key, public meta) or raises PairError."""
    now = now or time.time()
    p = sec.get("pairing")
    if not p:
        raise PairError("none")
    if now >= p.get("expires", 0):
        cancel_pairing(sec)
        raise PairError("expired")
    if p.get("attempts", 0) >= PAIR_MAX_ATTEMPTS:
        cancel_pairing(sec)
        raise PairError("too_many_attempts")
    if not isinstance(token, str) or not hmac.compare_digest(sha(token), p["hash"]):
        p["attempts"] = p.get("attempts", 0) + 1
        if p["attempts"] >= PAIR_MAX_ATTEMPTS:
            cancel_pairing(sec)
        raise PairError("bad_token")
    cancel_pairing(sec)
    dev = re.sub(r"[^\w .:@()-]", "", str(device or "Phone"))[:40].strip() or "Phone"
    key, pub = create(sec, "Phone: " + dev, rpm=LINK_DEFAULT_RPM, now=now, link=dict(LINK_DEFAULT))
    return key, pub


class PairError(Exception):
    pass
