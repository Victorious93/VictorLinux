"""Read-only victorlinux_node_v1 report for VictorSMS PC node coordination.

Served as GET /node on the inference gateway, behind the same bearer key and
remote-access rules as GET /victor/companion. The body contains only counts,
booleans, and model or node names: never tokens, filesystem paths, voice IDs,
secrets, or chat text.
"""
import http.client
import json
import os
import re
import socket

CONTRACT = "victorlinux_node_v1"
PROTOCOL = {"major": 1, "minor": 0}
NODE_ROLE = "victorlinux-pc"
NODE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]")
SAFE_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:+-]{0,199}$")
BACKENDS = ("vulkan", "cuda", "hip", "rocm", "cpu")


def basename_only(value):
    """Model or file name with every directory stripped. Empty or unsafe values become None."""
    if not isinstance(value, str) or not value.strip():
        return None
    name = os.path.basename(value.replace("\\", "/").rstrip("/"))
    if not name or name in (".", "..") or "/" in name or "\\" in name:
        return None
    if not SAFE_NAME_RE.match(name):
        return None
    return name


def node_name():
    """VSMS_NODE_NAME if set, otherwise the hostname, otherwise victorlinux-pc."""
    raw = (os.environ.get("VSMS_NODE_NAME") or "").strip()
    if not raw:
        try:
            raw = (socket.gethostname() or "").strip()
        except OSError:
            raw = ""
    cleaned = NODE_NAME_RE.sub("", raw)[:64]
    return cleaned or NODE_ROLE


def health_ok(port, timeout=2):
    """True when a loopback llama-server answers GET /health with 200."""
    if not port:
        return False
    try:
        conn = http.client.HTTPConnection("127.0.0.1", int(port), timeout=timeout)
        conn.request("GET", "/health")
        ok = conn.getresponse().status == 200
        conn.close()
        return ok
    except (OSError, ValueError, TypeError):
        return False


def filter_models(names, allow=None):
    """Unique basenames, optionally restricted to a linked-device allowlist ('*' or a list)."""
    out = []
    seen = set()
    allowed = None if allow in (None, "*") else {basename_only(x) for x in (allow or []) if basename_only(x)}
    for raw in names or []:
        name = basename_only(raw)
        if not name or name in seen:
            continue
        if allowed is not None and name not in allowed:
            continue
        seen.add(name)
        out.append(name)
    return out


def gpu_summary(backend=None, gpus=None, checked=True):
    backend = backend if backend in BACKENDS else None
    available = bool(gpus) and backend not in (None, "cpu")
    if backend is None and not checked:
        return {"checked": False, "available": False, "backend": None}
    if backend is None:
        backend = "cpu" if not gpus else None
        available = False
    return {"checked": bool(checked), "available": bool(available), "backend": backend}


def tts_summary(installed=False, loaded=False, device=None, ready=False, consented_voices=0):
    try:
        voices = max(0, int(consented_voices))
    except (TypeError, ValueError):
        voices = 0
    device = device if device in ("cuda", "cpu", "vulkan", "hip", "rocm") else None
    return {
        "installed": bool(installed),
        "loaded": bool(loaded),
        "device": device,
        "ready": bool(ready),
        "consented_voices": voices,
    }


def embeddings_summary(enabled=False, model=None, model_installed=False, ready=False):
    name = basename_only(model) if enabled else None
    return {
        "enabled": bool(enabled),
        "model": name,
        "model_installed": bool(enabled and model_installed),
        "ready": bool(enabled and ready),
    }


def build(llm, tts, embeddings, gpu, name=None):
    approved = list(llm.get("approved_models") or [])
    default = basename_only(llm.get("default_model"))
    return {
        "contract": CONTRACT,
        "protocol": dict(PROTOCOL),
        "node": {"role": NODE_ROLE, "name": name or node_name()},
        "services": {
            "llm": {
                "reachable": bool(llm.get("reachable")),
                "ready": bool(llm.get("ready")),
                "default_model": default,
                "default_model_present": bool(llm.get("default_model_present")),
                "approved_models": approved,
                "approved_count": len(approved),
            },
            "tts": tts if isinstance(tts, dict) else tts_summary(),
            "embeddings": embeddings if isinstance(embeddings, dict) else embeddings_summary(),
        },
        "gpu": gpu if isinstance(gpu, dict) else gpu_summary(checked=False),
    }


def read_json(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}
