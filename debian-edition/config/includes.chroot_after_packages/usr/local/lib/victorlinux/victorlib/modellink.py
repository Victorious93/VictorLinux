"""Model Link policy and transport rules for the Debian inference gateway.

A linked device is a named gateway key that carries a link policy:

    {"models": "*" | ["model-file.gguf", ...],
     "scope": "private" | "mesh",
     "paused": false}

plus the per-key rpm limit. Legacy single-token auth (secrets/api.key) is not a linked device and
keeps the previous unrestricted gateway behaviour.

Rules for a linked key:
* TLS, a Victorious Mesh address, or loopback. Plain HTTP on a LAN is refused.
* Public internet addresses are refused.
* Inference paths only.
* The model that answers must be on the device allowlist.

Standard library only. No relay, no discovery, no outbound connection.
"""
import ipaddress
import json
import os
import re

from .common import RUN

SCHEMA = 1
SCOPES = ("private", "mesh")
DEFAULT_RPM = 60
MAX_MODELS = 64
MODEL_NAME_RE = re.compile(r"^[\w .()+,@=\[\]-]{1,200}\.gguf$", re.I)
FLEET_DEVICE_RE = re.compile(r"^dev-[A-Za-z0-9_-]{6,40}$")
_UNSET = object()
GENERIC_NAMES = ("", "victor-local")
LINK_DEFAULT = {"models": "*", "scope": "private", "paused": False}

MESH_NETS = tuple(ipaddress.ip_network(n) for n in ("100.64.0.0/10", "fd7a:115c:a1e0::/48"))
PRIVATE_NETS = tuple(ipaddress.ip_network(n) for n in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                                                      "169.254.0.0/16", "fc00::/7", "fe80::/10"))
LOOPBACK_NETS = tuple(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "::1/128"))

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
    return dict(LINK_DEFAULT)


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
    out = {"models": models, "scope": scope, "paused": bool(p.get("paused"))}
    fleet_device = p.get("fleet_device")
    if isinstance(fleet_device, str) and FLEET_DEVICE_RE.fullmatch(fleet_device):
        out["fleet_device"] = fleet_device
    return out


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
    if not isinstance(body, dict):
        return ""
    m = body.get("model")
    return m.strip() if isinstance(m, str) else ""


def model_denial(pol, loaded, wanted=""):
    if wanted and wanted not in GENERIC_NAMES and wanted != loaded:
        if not model_allowed(pol, wanted):
            return 403, "model_not_allowed", "This device is not allowed to use that model."
        return 409, "model_not_loaded", "That model is allowed but not loaded. Ask the PC owner to switch models; phones cannot switch them."
    if not loaded:
        return None
    if not model_allowed(pol, loaded):
        return 403, "model_not_allowed", "The model running on this PC is not on this device's allowlist."
    return None


def loaded_model(run_dir=None, cfg_model_path=None):
    """File name of the model llama-server runs now. Debian writes llama.runtime.json."""
    run_dir = run_dir or RUN
    for name in ("llama.runtime.json", "runtime.json"):
        try:
            with open(os.path.join(run_dir, name)) as f:
                rt = json.load(f)
            if isinstance(rt, dict) and rt.get("running") and isinstance(rt.get("model"), str):
                return os.path.basename(rt["model"])
        except (OSError, ValueError):
            pass
    return os.path.basename(cfg_model_path) if cfg_model_path else ""


def link_info(kid, meta, loaded, tls, client_ip):
    """Device-scoped self-description served at GET /victor/link. No keys, paths or other devices."""
    pol = policy(meta) or default_policy()
    published = {"models": pol["models"], "scope": pol["scope"], "rpm": int(meta.get("rpm") or 0), "paused": pol["paused"]}
    if pol.get("fleet_device"):
        published["fleet_device"] = pol["fleet_device"]
    return {"v": SCHEMA, "device": {"key_id": kid, "name": meta.get("name")},
            "policy": published,
            "loaded_model": {"name": loaded or None, "allowed": model_allowed(pol, loaded) if loaded else None,
                             "id": "victor-local"},
            "transport": {"tls": bool(tls), "from": classify(client_ip)},
            "endpoints": sorted({p for _m, p in LINK_EXACT})}


def models_list(pol, loaded, created=0):
    data = []
    if loaded and model_allowed(pol, loaded):
        data.append({"id": "victor-local", "object": "model", "created": created, "owned_by": "victorlinux",
                     "victor": {"file": loaded}})
    return {"object": "list", "data": data}


def set_policy(sec, kid, models=None, scope=None, rpm=None, paused=None, fleet_device=_UNSET):
    from . import linkkeys
    h = linkkeys.find_hash(sec, kid)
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
    meta["link"] = pol
    return pol


def unlink(sec, kid):
    from . import linkkeys
    h = linkkeys.find_hash(sec, kid)
    sec["api_key_meta"][h].pop("link", None)


def devices(sec, now=None):
    """Non-sensitive rows for Control Center > Linked devices. Never includes hashes or raw keys."""
    from . import linkkeys
    linkkeys.migrate(sec)
    out = []
    for h in sec.get("api_keys") or []:
        meta = (sec.get("api_key_meta") or {}).get(h) or {}
        pol = policy(meta)
        if pol is None:
            continue
        pub = linkkeys.public(h, meta, now)
        if pub["expired"]:
            status = "expired"
        elif pol["paused"]:
            status = "paused"
        else:
            status = "active"
        out.append({
            "id": pub["id"],
            "name": pub["name"],
            "created": pub["created"],
            "expires": pub["expires"],
            "expired": pub["expired"],
            "rpm": pub["rpm"],
            "linked": True,
            "models": pol["models"],
            "scope": pol["scope"],
            "paused": pol["paused"],
            "status": status,
        })
    return out
