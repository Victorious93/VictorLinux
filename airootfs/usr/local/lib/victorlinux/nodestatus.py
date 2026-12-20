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

import companion
import modellink
import victorcommon as tc
import voice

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


def _read_json(path):
    try:
        with open(path) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def arch_report(cfg=None, meta=None):
    """Map the Arch edition's live gateway, runtime, voice and embeddings state onto the contract."""
    cfg = cfg or {}
    runtime = companion._read_json(os.path.join(tc.RUN_DIR, "runtime.json"))
    host = companion._read_json(os.path.join(tc.RUN_DIR, "host.json"))
    reachable = health_ok(cfg.get("upstream_port"))
    running = bool(runtime.get("running")) and reachable
    default = basename_only(runtime.get("model") or cfg.get("model_path"))
    settings = tc.load_settings()
    local = [m.get("name") for m in tc.list_models(settings.get("extra_model_dirs") or [])]
    if default and default not in local:
        local.append(default)
    pol = modellink.policy(meta) if meta else None
    allow = pol["models"] if pol else "*"
    approved = filter_models(local, allow)
    present = False
    if default:
        present = any(basename_only(n) == default for n in local) or bool(
            cfg.get("model_path") and os.path.isfile(cfg.get("model_path")))
        if not present:
            for row in tc.list_models(settings.get("extra_model_dirs") or []):
                if basename_only(row.get("name")) == default and os.path.isfile(row.get("path") or ""):
                    present = True
                    break

    voice_cfg_path = tc.data_path("config", "voice.json")
    voice_dir = tc.data_path("voice")
    vcfg = voice.load(voice_cfg_path) if voice_cfg_path else dict(voice.DEFAULTS)
    files = voice.model_files([voice_dir] if voice_dir else [])
    vst = voice.status(vcfg, files)
    tts_installed = bool(vst.get("tts_bin") or files.get("tts"))
    tts_ready = bool(vcfg.get("enabled") and vst.get("tts_ready"))
    # Piper is invoked per request; VictorLinux has no consented-clone voice registry.
    tts = tts_summary(installed=tts_installed, loaded=False, device=None, ready=tts_ready, consented_voices=0)

    docs = _read_json(tc.data_path("docs", "config.json") or "")
    embed_path = docs.get("embed_model") if isinstance(docs.get("embed_model"), str) else ""
    embed_name = basename_only(embed_path)
    embed_installed = bool(embed_path and os.path.isfile(embed_path))
    embed_ready = bool(embed_installed and health_ok(18082))
    embeddings = embeddings_summary(enabled=bool(embed_path), model=embed_name,
                                    model_installed=embed_installed, ready=embed_ready)

    backend = runtime.get("backend") or host.get("backend")
    gpus = tc.gpus()
    checked = bool(host or runtime or backend)
    gpu = gpu_summary(backend=backend, gpus=gpus, checked=checked or bool(gpus) or backend == "cpu")

    return build(
        llm={
            "reachable": reachable,
            "ready": running,
            "default_model": default,
            "default_model_present": present,
            "approved_models": approved,
        },
        tts=tts,
        embeddings=embeddings,
        gpu=gpu,
    )
