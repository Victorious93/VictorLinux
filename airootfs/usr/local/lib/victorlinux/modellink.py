"""Model Link: a paired phone uses this PC's local models as if they were on the phone.

It is not a new protocol. A linked device is an ordinary gateway API key (usually minted by *Pair phone*,
POST /victor/pair) that carries a link policy in secrets.json -> api_key_meta[<hash>]["link"]:

    {"models": "*" | ["model-file.gguf", ...],   # per-device model allowlist (file names, never paths)
     "scope": "private" | "mesh",                # where the device may connect from
     "paused": false,                            # owner can pause a device without revoking it
     "max_concurrent": 1,                        # optional; omitted/null = unlimited simultaneous inference
     "max_tokens_per_minute": 8000}              # optional; omitted/null = unlimited rolling 60 s tokens

plus the existing per-key "rpm" limit. An optional "fleet_device" names the paired fleet device this key
belongs to. Revoking that device from the Fleet tab drops the key. Revocation of the key itself is the
existing key revocation and applies on the next request.

Rules enforced by the gateway for a linked key (and only for linked keys; other keys behave as before):
* Encrypted end to end: the request must arrive over the gateway's TLS (the phone pinned its fingerprint 'gfp'
  when it paired) or from a Victorious Mesh / tailnet address (WireGuard), or over loopback (an explicit
  tunnel such as adb reverse that the owner runs). Plain HTTP over a LAN is refused.
* Never public: a request from a public internet address is refused even if the gateway was bound to one.
  "mesh" scope accepts tailnet addresses only (100.64.0.0/10, fd7a:115c:a1e0::/48).
* Only inference paths (OpenAI-compatible, the Ollama subset, read-only /victor endpoints). No llama.cpp
  admin or introspection paths (/props, /slots, /metrics), which can reveal file paths.
* The model that answers must be on the device's allowlist. A phone cannot switch or load models.
Standard library only. There is no relay, no discovery and no outbound connection of any kind.
"""
import ipaddress
import json
import os
import re
import threading
import time

import apikeys

SCHEMA = 1
SCOPES = ("private", "mesh")
DEFAULT_RPM = apikeys.LINK_DEFAULT_RPM
MAX_MODELS = 64
MAX_CONCURRENT = 1024
MAX_TOKENS_PER_MINUTE = 10_000_000
TOKEN_WINDOW_S = 60
USAGE_SNAPSHOT = "link-usage.json"
MODEL_NAME_RE = re.compile(r"^[\w .()+,@=\[\]-]{1,200}\.gguf$", re.I)
FLEET_DEVICE_RE = re.compile(r"^dev-[A-Za-z0-9_-]{6,40}$")
_UNSET = object()
GENERIC_NAMES = ("", "victor-local")
INFERENCE_PATHS = {
    "/v1/chat/completions", "/v1/completions", "/v1/embeddings",
    "/chat/completions", "/completions", "/embeddings",
    "/api/generate", "/api/chat",
}

MESH_NETS = tuple(ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48"))
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                                      "169.254.0.0/16", "fc00::/7", "fe80::/10"))
LOOPBACK_NETS = tuple(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128"))

# Paths a linked device may use. Everything else is 404 for linked keys.
LINK_EXACT = {
    ("GET", "/victor/link"), ("GET", "/victor/capabilities"), ("GET", "/victor/companion"),
    ("GET", "/node"),
    ("GET", "/v1/models"), ("GET", "/models"),
    ("POST", "/v1/chat/completions"), ("POST", "/v1/completions"), ("POST", "/v1/embeddings"),
    ("POST", "/chat/completions"), ("POST", "/completions"), ("POST", "/embeddings"),
    ("GET", "/api/version"), ("GET", "/api/tags"), ("POST", "/api/generate"), ("POST", "/api/chat"),
}
MODEL_LIST_PATHS = ("/v1/models", "/models")


def default_policy():
    return dict(apikeys.LINK_DEFAULT)


def _ip(addr):
    try:
        ip = ipaddress.ip_address(str(addr).split("%", 1)[0])
    except ValueError:
        return None
    if ip.version == 6 and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip


def classify(addr):
    """-> 'loopback' | 'mesh' | 'private' | 'public' (unparseable counts as public)."""
    ip = _ip(addr)
    if ip is None:
        return "public"
    for kind, nets in (("loopback", LOOPBACK_NETS), ("mesh", MESH_NETS), ("private", PRIVATE_NETS)):
        if any(ip.version == n.version and ip in n for n in nets):
            return kind
    return "public"


def policy(meta):
    """The link policy of a key's metadata, normalised, or None when the key is not a linked device."""
    p = (meta or {}).get("link")
    if not isinstance(p, dict):
        return None
    models = p.get("models")
    if models != "*":
        models = [m for m in models if isinstance(m, str)] if isinstance(models, list) else []
    scope = p.get("scope") if p.get("scope") in SCOPES else "private"
    out = {"models": models, "scope": scope, "paused": bool(p.get("paused")),
           "max_concurrent": _stored_limit(p.get("max_concurrent"), MAX_CONCURRENT),
           "max_tokens_per_minute": _stored_limit(p.get("max_tokens_per_minute"), MAX_TOKENS_PER_MINUTE)}
    fleet_device = p.get("fleet_device")
    if isinstance(fleet_device, str) and FLEET_DEVICE_RE.fullmatch(fleet_device):
        out["fleet_device"] = fleet_device
    return out


def _stored_limit(value, maximum):
    """A persisted optional limit: a positive int within range, otherwise unset (unlimited)."""
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= maximum:
        return None
    return value


def parse_optional_limit(value, label, maximum):
    """Owner input for an optional positive-int limit. None/'' clears it. Rejects 0, negatives, bools, floats."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("%s must be a whole number, or empty for no limit." % label)
    if not 1 <= value <= maximum:
        raise ValueError("%s must be 1-%d, or empty for no limit." % (label, maximum))
    return value


def model_allowed(pol, name):
    return bool(name) and (pol["models"] == "*" or name in pol["models"])


def denial(pol, client_ip, tls, method, path):
    """Transport, scope and path checks. -> None when allowed, else (http_status, code, message)."""
    where = classify(client_ip)
    if pol["paused"]:
        return 403, "device_paused", "This device is paused on the PC. Resume it in Control Center > Linked devices."
    if where == "public":
        return 403, "public_address", "Model Link never accepts connections from the public internet. Use Victorious Mesh or your LAN."
    if pol["scope"] == "mesh" and where != "mesh":
        return 403, "mesh_only", "This device may only connect over Victorious Mesh."
    if not tls and where not in ("mesh", "loopback"):
        return 403, "encryption_required", "Model Link needs the gateway's HTTPS (pinned at pairing) or Victorious Mesh. Plain HTTP on a LAN is refused."
    if (method, path) not in LINK_EXACT:
        return 404, "not_linked_path", "This path is not part of Model Link."
    return None


def requested_model(body):
    """Model name a request asks for ('' when none or generic)."""
    if not isinstance(body, dict):
        return ""
    m = body.get("model")
    return m.strip() if isinstance(m, str) else ""


def model_denial(pol, loaded, wanted=""):
    """-> None or (status, code, message). 'loaded' is the running model's file name ('' when none is running)."""
    if wanted and wanted not in GENERIC_NAMES and wanted != loaded:
        if not model_allowed(pol, wanted):
            return 403, "model_not_allowed", "This device is not allowed to use that model."
        return 409, "model_not_loaded", "That model is allowed but not loaded. Ask the PC owner to switch models; phones cannot switch them."
    if not loaded:
        return None                                  # nothing running: let the normal 'no model loaded' error through
    if not model_allowed(pol, loaded):
        return 403, "model_not_allowed", "The model running on this PC is not on this device's allowlist."
    return None


def loaded_model(run_dir, cfg_model_path=None):
    """File name of the model llama-server runs now. runtime.json follows hot swaps; the gateway's start-up setting does not."""
    try:
        with open(os.path.join(run_dir, "runtime.json")) as f:
            rt = json.load(f)
        if isinstance(rt, dict) and rt.get("running") and isinstance(rt.get("model"), str):
            return os.path.basename(rt["model"])
    except (OSError, ValueError):
        pass
    return os.path.basename(cfg_model_path) if cfg_model_path else ""


def link_info(kid, meta, loaded, tls, client_ip, usage=None):
    """Device-scoped self-description served at GET /victor/link. No keys, paths or other devices."""
    pol = policy(meta) or default_policy()
    published = {"models": pol["models"], "scope": pol["scope"], "rpm": int(meta.get("rpm") or 0), "paused": pol["paused"]}
    if pol.get("max_concurrent") is not None:
        published["max_concurrent"] = pol["max_concurrent"]
    if pol.get("max_tokens_per_minute") is not None:
        published["max_tokens_per_minute"] = pol["max_tokens_per_minute"]
    if pol.get("fleet_device"):
        published["fleet_device"] = pol["fleet_device"]
    out = {"v": SCHEMA, "device": {"key_id": kid, "name": meta.get("name")},
           "policy": published,
           "loaded_model": {"name": loaded or None, "allowed": model_allowed(pol, loaded) if loaded else None,
                            "id": "victor-local"},
           "transport": {"tls": bool(tls), "from": classify(client_ip)},
           "endpoints": sorted({p for _m, p in LINK_EXACT})}
    if usage:
        out["usage"] = {"active": int(usage.get("active") or 0),
                        "tokens_this_minute": int(usage.get("tokens_this_minute") or 0)}
    return out


def models_list(pol, loaded, created=0):
    """OpenAI /v1/models for a linked device: the running model when it is allowed, otherwise empty."""
    data = []
    if loaded and model_allowed(pol, loaded):
        data.append({"id": "victor-local", "object": "model", "created": created, "owned_by": "victorlinux", "victor": {"file": loaded}})
    return {"object": "list", "data": data}


# --------------------------------------------------------------- owner side (Control Center, 127.0.0.1) --
def _find(sec, kid):
    apikeys.migrate(sec)
    for h in sec.get("api_keys") or []:
        if apikeys.key_id(h) == kid:
            return h
    raise ValueError("No such device.")


def revoke_fleet_device(sec, device_id):
    """Drop gateway keys tagged with this fleet device. Returns how many keys were removed."""
    if not isinstance(device_id, str) or not FLEET_DEVICE_RE.fullmatch(device_id):
        return 0
    apikeys.migrate(sec)
    hit = []
    for h in sec.get("api_keys") or []:
        pol = policy(sec["api_key_meta"].get(h))
        if pol and pol.get("fleet_device") == device_id:
            hit.append(apikeys.key_id(h))
    for kid in hit:
        apikeys.revoke(sec, kid)
    return len(hit)


def set_policy(sec, kid, models=None, scope=None, rpm=None, paused=None, fleet_device=_UNSET,
               max_concurrent=_UNSET, max_tokens_per_minute=_UNSET):
    """Create or change a device's link policy. Turning any key into a linked device is allowed (owner action)."""
    h = _find(sec, kid)
    meta = sec["api_key_meta"][h]
    pol = policy(meta) or default_policy()
    if models is not None:
        if models == "*":
            pol["models"] = "*"
        else:
            if not isinstance(models, list) or len(models) > MAX_MODELS:
                raise ValueError("Models must be '*' or a list of up to %d model file names." % MAX_MODELS)
            clean = []
            for m in models:
                if not isinstance(m, str) or not MODEL_NAME_RE.match(m) or "/" in m:
                    raise ValueError("Model names are .gguf file names without folders.")
                if m not in clean:
                    clean.append(m)
            pol["models"] = clean
    if scope is not None:
        if scope not in SCOPES:
            raise ValueError("Scope must be 'private' or 'mesh'.")
        pol["scope"] = scope
    if paused is not None:
        pol["paused"] = bool(paused)
    if rpm is not None:
        try:
            rpm = int(rpm)
        except (TypeError, ValueError):
            raise ValueError("The limit must be a whole number.")
        if not 0 <= rpm <= 100000:
            raise ValueError("The limit must be 0-100000 requests per minute (0 = none).")
        meta["rpm"] = rpm
    if fleet_device is not _UNSET:
        if fleet_device in ("", None):
            pol.pop("fleet_device", None)
        elif not isinstance(fleet_device, str) or not FLEET_DEVICE_RE.fullmatch(fleet_device):
            raise ValueError("Fleet device id looks like dev- followed by the id from victor-fleet devices.")
        else:
            pol["fleet_device"] = fleet_device
    if max_concurrent is not _UNSET:
        parsed = parse_optional_limit(max_concurrent, "Max simultaneous requests", MAX_CONCURRENT)
        if parsed is None:
            pol.pop("max_concurrent", None)
        else:
            pol["max_concurrent"] = parsed
    if max_tokens_per_minute is not _UNSET:
        parsed = parse_optional_limit(max_tokens_per_minute, "Tokens per minute", MAX_TOKENS_PER_MINUTE)
        if parsed is None:
            pol.pop("max_tokens_per_minute", None)
        else:
            pol["max_tokens_per_minute"] = parsed
    meta["link"] = {k: v for k, v in pol.items() if v is not None or k in ("models", "scope", "paused")}
    return policy(meta)


def unlink(sec, kid):
    """Drop the link policy (the key keeps working as a plain API key). Use revoke to cut a device off."""
    h = _find(sec, kid)
    sec["api_key_meta"][h].pop("link", None)


def is_phone_key(meta):
    return str((meta or {}).get("name") or "").startswith("Phone: ")


def devices(sec, usage=None, recent=None, loaded="", now=None, live=None):
    """Rows for Control Center > Linked devices: linked keys plus older phone keys that have no policy yet."""
    apikeys.migrate(sec)
    usage, recent, live = usage or {}, recent or [], live or {}
    last_from = {}
    for r in recent:                                     # newest first
        if r.get("key") and r["key"] not in last_from:
            last_from[r["key"]] = classify(r.get("ip")) if r.get("ip") else None
    out = []
    for h in sec.get("api_keys") or []:
        meta = sec["api_key_meta"][h]
        pol = policy(meta)
        if pol is None and not is_phone_key(meta):
            continue
        pub = apikeys.public(h, meta, now)
        u = usage.get(pub["id"]) or {}
        snap = live.get(pub["id"]) or {}
        out.append({**pub, "linked": pol is not None, "policy": pol,
                    "loaded_allowed": (model_allowed(pol, loaded) if (pol and loaded) else None),
                    "usage": {"last_24h": u.get("last_24h", 0), "errors_24h": u.get("errors_24h", 0), "last": u.get("last"),
                              "active": int(snap.get("active") or 0),
                              "tokens_this_minute": int(snap.get("tokens_this_minute") or 0)},
                    "last_network": last_from.get(pub["id"])})
    return out


# --------------------------------------------------------------- runtime limits (gateway process) --
class ConcurrencyGate:
    """Per-key in-flight inference slots. acquire/release are paired with try/finally in the gateway."""

    def __init__(self):
        self.lock = threading.Lock()
        self.freed = threading.Condition(self.lock)
        self.active = {}

    def acquire(self, kid, limit, wait=0.0):
        """Take a slot. With `wait`, a full gate waits that many seconds for a slot to be released before refusing.

        The gateway releases a slot in the request handler's `finally`, after the response has reached the phone, so a
        phone that sends its next request at once can arrive before that release. A short wait keeps that sequential
        phone from a spurious 429 without ever letting more than `limit` requests run at the same time."""
        if not limit:
            return True
        deadline = time.monotonic() + max(0.0, wait)
        with self.lock:
            while self.active.get(kid, 0) >= limit:
                left = deadline - time.monotonic()
                if left <= 0:
                    return False
                self.freed.wait(left)
            self.active[kid] = self.active.get(kid, 0) + 1
            return True

    def release(self, kid):
        with self.lock:
            n = self.active.get(kid, 0) - 1
            if n <= 0:
                self.active.pop(kid, None)
            else:
                self.active[kid] = n
            self.freed.notify_all()

    def count(self, kid):
        with self.lock:
            return self.active.get(kid, 0)


class TokenBudget:
    """Rolling 60-second token counter per key. Unset budget always allows."""

    def __init__(self, clock=None):
        self.lock = threading.Lock()
        self.hits = {}
        self.clock = clock or time.time

    def _now(self, now):
        return self.clock() if now is None else now

    def _prune(self, kid, now):
        q = [(t, n) for t, n in self.hits.get(kid, []) if now - t < TOKEN_WINDOW_S]
        self.hits[kid] = q
        return q

    def used(self, kid, now=None):
        now = self._now(now)
        with self.lock:
            return sum(n for _t, n in self._prune(kid, now))

    def allow(self, kid, budget, now=None):
        if not budget:
            return True
        return self.used(kid, now) < budget

    def add(self, kid, tokens, now=None):
        try:
            tokens = int(tokens)
        except (TypeError, ValueError):
            return
        if tokens <= 0:
            return
        now = self._now(now)
        with self.lock:
            q = self._prune(kid, now)
            q.append((now, tokens))
            self.hits[kid] = q

    def retry_after(self, kid, now=None):
        now = self._now(now)
        with self.lock:
            q = self._prune(kid, now)
            if not q:
                return 1
            oldest = min(t for t, _n in q)
            return max(1, int(TOKEN_WINDOW_S - (now - oldest) + 0.999))


def _text_tokens(text):
    if not isinstance(text, str) or not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def prompt_estimate(body):
    """Conservative prompt token estimate from the request body (about 4 characters per token)."""
    if not isinstance(body, dict):
        return 1
    n = 0
    for key in ("prompt", "input"):
        val = body.get(key)
        if isinstance(val, str):
            n += _text_tokens(val)
        elif isinstance(val, list):
            for item in val:
                n += _text_tokens(item) if isinstance(item, str) else 1
    for msg in body.get("messages") or []:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, str):
            n += _text_tokens(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    n += _text_tokens(part["text"])
                else:
                    n += 1
    return n or 1


def requested_max_tokens(body):
    if not isinstance(body, dict):
        return None
    for key in ("max_tokens", "n_predict", "max_completion_tokens"):
        val = body.get(key)
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    opts = body.get("options")
    if isinstance(opts, dict):
        val = opts.get("num_predict")
        if isinstance(val, int) and not isinstance(val, bool) and val > 0:
            return val
    return None


def tokens_from_usage(usage):
    """Prefer usage.total_tokens; otherwise prompt+completion when both are present."""
    if not isinstance(usage, dict):
        return None
    total = usage.get("total_tokens")
    if isinstance(total, int) and not isinstance(total, bool) and total >= 0:
        return total
    prompt, completion = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if (isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0
            and isinstance(completion, int) and not isinstance(completion, bool) and completion >= 0):
        return prompt + completion
    prompt, completion = usage.get("prompt_eval_count"), usage.get("eval_count")
    if (isinstance(prompt, int) and not isinstance(prompt, bool) and prompt >= 0
            and isinstance(completion, int) and not isinstance(completion, bool) and completion >= 0):
        return prompt + completion
    return None


def _usage_from_payload(obj):
    if not isinstance(obj, dict):
        return None
    got = tokens_from_usage(obj.get("usage"))
    if got is not None:
        return got
    return tokens_from_usage(obj)


def tokens_for_request(body, raw_response, streamed_text=""):
    """Tokens to charge for one inference: upstream usage when present, else a conservative estimate."""
    raw = raw_response or b""
    if isinstance(raw, str):
        raw = raw.encode()
    parsed = None
    try:
        parsed = json.loads(raw.decode("utf-8", "replace") or "null")
    except ValueError:
        parsed = None
    got = _usage_from_payload(parsed) if parsed is not None else None
    if got is None and raw:
        text = raw.decode("utf-8", "replace")
        last_usage = None
        completion = []
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                data = line[5:].strip()
                if not data or data == "[DONE]":
                    continue
                try:
                    ev = json.loads(data)
                except ValueError:
                    continue
                u = _usage_from_payload(ev)
                if u is not None:
                    last_usage = u
                ch = (ev.get("choices") or [{}])[0] if isinstance(ev, dict) else {}
                delta = (ch.get("delta") or {}) if isinstance(ch, dict) else {}
                piece = delta.get("content") or (ch.get("text") if isinstance(ch, dict) else None) or ev.get("content")
                if isinstance(piece, str):
                    completion.append(piece)
            else:
                try:
                    ev = json.loads(line)
                except ValueError:
                    continue
                u = _usage_from_payload(ev)
                if u is not None:
                    last_usage = u
        if last_usage is not None:
            return last_usage
        if completion:
            streamed_text = streamed_text or "".join(completion)
    if got is not None:
        return got
    prompt = prompt_estimate(body)
    cap = requested_max_tokens(body)
    if cap is not None:
        return prompt + cap
    if streamed_text:
        return prompt + _text_tokens(streamed_text)
    if isinstance(parsed, dict):
        choices = parsed.get("choices") or []
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = msg.get("content") if isinstance(msg, dict) else None
            if isinstance(content, str):
                return prompt + _text_tokens(content)
        if isinstance(parsed.get("content"), str):
            return prompt + _text_tokens(parsed["content"])
        if isinstance(parsed.get("response"), str):
            return prompt + _text_tokens(parsed["response"])
    return prompt + 1


def snapshot_usage(path, concurrency, tokens):
    """Write non-sensitive live counters (key ids only) for the Control Center. Failures are ignored."""
    if not path:
        return
    now = time.time()
    kids = set(concurrency.active) | set(tokens.hits)
    out = {}
    for kid in kids:
        out[kid] = {"active": concurrency.count(kid), "tokens_this_minute": tokens.used(kid), "t": int(now)}
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(out, f)
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except OSError:
        pass


def load_usage_snapshot(path, max_age=120):
    try:
        with open(path) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    now = time.time()
    out = {}
    for kid, row in data.items():
        if not isinstance(kid, str) or not isinstance(row, dict):
            continue
        if now - float(row.get("t") or 0) > max_age:
            continue
        out[kid] = {"active": int(row.get("active") or 0), "tokens_this_minute": int(row.get("tokens_this_minute") or 0)}
    return out
