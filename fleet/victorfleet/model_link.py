"""Per-device Model Link policy for fleet `inference.run`.

A paired device may be given its own model allowlist, request rate and pause switch.
Until the owner sets one, inference.run keeps the behaviour from #133: the worker's
`--model` flag is the standing consent, and this module adds no extra refusal.

The owner may also turn on a fleet-wide default-deny. That setting is off unless
the owner enables it. While it is off, a device with no stored policy stays
permissive. While it is on, `inference.run` is refused unless that device has an
explicit valid policy. Corrupt JSON still fails closed in either mode. Other
operations are not gated here.

The policy does not open a port, relay traffic or create a credential. Chat from a
phone still uses the gateway's OpenAI-compatible API (see docs/model-link.md). This
module only decides whether the coordinator may assign `inference.run` to a device.
Revocation remains the existing device revoke: a revoked device is not paired, so it
is never assigned.
"""
import json
import re

from .protocol import ID_RE, ProtocolError

ALIAS_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
MAX_MODELS = 64
WINDOW_MS = 60_000
DEFAULT_DENY_META = "default_deny_inference"
UNSET_DENY = "inference.run denied: fleet default-deny is on and this device has no model link policy"
_INVALID = {"models": [], "rpm": 0, "paused": True, "invalid": True}


def parse(raw):
    """Normalised policy, None when unset, or a fail-closed policy when the stored JSON is unreadable."""
    if raw is None or raw == "":
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return dict(_INVALID)
    if not isinstance(data, dict):
        return dict(_INVALID)
    models = data.get("models")
    if models != "*":
        if not isinstance(models, list) or len(models) > MAX_MODELS:
            return dict(_INVALID)
        clean = []
        for name in models:
            if not isinstance(name, str) or not ALIAS_RE.fullmatch(name) or name in clean:
                return dict(_INVALID)
            clean.append(name)
        models = clean
    rpm = data.get("rpm", 0)
    if type(rpm) is not int or isinstance(rpm, bool) or not 0 <= rpm <= 100000:
        return dict(_INVALID)
    if type(data.get("paused", False)) is not bool:
        return dict(_INVALID)
    return {"models": models, "rpm": rpm, "paused": bool(data.get("paused", False))}


def _raw(row):
    try:
        return row["model_link_json"]
    except (KeyError, IndexError):
        return None


def default_deny_enabled(store):
    """True only when the owner has turned fleet-wide inference default-deny on."""
    return store.meta(DEFAULT_DENY_META, "0") in ("1", "true", "on")


def default_deny_status(store):
    return {"default_deny_inference": default_deny_enabled(store)}


def set_default_deny(store, enabled):
    """Persist the fleet-wide inference default-deny switch. Survives coordinator restart."""
    if type(enabled) is not bool:
        raise ProtocolError("bad_request", "enabled must be true or false")
    store.set_meta(DEFAULT_DENY_META, "1" if enabled else "0")
    store.event("model_link_default_deny", detail="on" if enabled else "off")
    return default_deny_status(store)


def apply_default_deny(store, body):
    """Owner action from the local admin socket. Body key: enabled."""
    if not isinstance(body, dict) or set(body) - {"enabled"}:
        raise ProtocolError("bad_request", "default-deny accepts enabled")
    if "enabled" not in body:
        raise ProtocolError("bad_request", "enabled is required")
    return set_default_deny(store, body["enabled"])


def allow(device, args, now_ms, store):
    """Whether `inference.run` may be assigned to this device.

    Unset policy allows it unless fleet default-deny is on. Corrupt JSON fails closed
    in either mode.
    """
    pol = parse(_raw(device))
    if pol is None:
        if default_deny_enabled(store):
            return False, UNSET_DENY
        return True, ""
    if pol.get("invalid"):
        return False, "model link policy on this device is unreadable"
    if pol["paused"]:
        return False, "model link paused on this device"
    model_id = args.get("model_id") if isinstance(args, dict) else None
    if pol["models"] != "*" and (not isinstance(model_id, str) or model_id not in pol["models"]):
        return False, "model not on this device's allowlist"
    if pol["rpm"]:
        since = int(now_ms) - WINDOW_MS
        count = store.one(
            """SELECT COUNT(*) AS c FROM attempts a JOIN jobs j ON j.id=a.job_id
               WHERE a.device_id=? AND j.op='inference.run' AND a.started_ms>=?""",
            (device["id"], since))["c"]
        if count >= pol["rpm"]:
            return False, "model link rate limit"
    return True, ""


def _check_models(models):
    if models == "*":
        return "*"
    if not isinstance(models, list) or len(models) > MAX_MODELS:
        raise ProtocolError("bad_request", "models must be '*' or a list of up to %d aliases" % MAX_MODELS)
    clean = []
    for name in models:
        if not isinstance(name, str) or not ALIAS_RE.fullmatch(name):
            raise ProtocolError("bad_request", "model aliases are names like victor-local, with no paths")
        if name not in clean:
            clean.append(name)
    return clean


def _device(store, device_id):
    if not isinstance(device_id, str) or not ID_RE.fullmatch(device_id):
        raise ProtocolError("bad_request", "bad device id")
    row = store.one("SELECT * FROM devices WHERE id=?", (device_id,))
    if not row or row["state"] != "paired":
        raise ProtocolError("unknown_job", "no such paired device")
    return row


def _save(store, device_id, policy, kind):
    with store.tx() as db:
        db.execute("UPDATE devices SET model_link_json=? WHERE id=? AND state='paired'",
                   (json.dumps(policy, separators=(",", ":")), device_id))
        store.event(kind, device_id=device_id, detail="rpm=%s paused=%s" % (policy["rpm"], policy["paused"]), db=db)
    return {"id": device_id, "model_link": policy}


def apply(store, device_id, body):
    """Owner action from the local admin socket. Body keys: models, rpm, paused, clear."""
    if not isinstance(body, dict) or set(body) - {"models", "rpm", "paused", "clear"}:
        raise ProtocolError("bad_request", "model link accepts models, rpm, paused and clear")
    row = _device(store, device_id)
    if body.get("clear") is True and set(body) == {"clear"}:
        with store.tx() as db:
            db.execute("UPDATE devices SET model_link_json=NULL WHERE id=?", (device_id,))
            store.event("model_link_cleared", device_id=device_id, db=db)
        return {"id": device_id, "model_link": None}
    if "clear" in body:
        raise ProtocolError("bad_request", "clear cannot be combined with other fields")
    current = parse(_raw(row))
    if current and current.get("invalid"):
        current = None
    if set(body) <= {"paused"}:
        if "paused" not in body or type(body["paused"]) is not bool:
            raise ProtocolError("bad_request", "paused must be true or false")
        if current is None:
            raise ProtocolError("bad_request", "set a model allowlist before pausing model link")
        current["paused"] = body["paused"]
        return _save(store, device_id, current, "model_link_set")
    if "models" not in body:
        raise ProtocolError("bad_request", "models is required")
    if "rpm" in body and (type(body["rpm"]) is not int or isinstance(body["rpm"], bool) or not 0 <= body["rpm"] <= 100000):
        raise ProtocolError("bad_request", "rpm must be an integer from 0 to 100000 (0 = no limit)")
    if "paused" in body and type(body["paused"]) is not bool:
        raise ProtocolError("bad_request", "paused must be true or false")
    policy = {
        "models": _check_models(body["models"]),
        "rpm": body["rpm"] if "rpm" in body else (current["rpm"] if current else 60),
        "paused": body["paused"] if "paused" in body else (current["paused"] if current else False),
    }
    return _save(store, device_id, policy, "model_link_set")


def listing(store):
    """Owner view. No credentials, public keys or job prompts."""
    out = []
    for row in store.q("SELECT id,name,state,model_link_json FROM devices ORDER BY created_ms"):
        out.append({"id": row["id"], "name": row["name"], "state": row["state"],
                    "model_link": parse(row["model_link_json"])})
    return out
