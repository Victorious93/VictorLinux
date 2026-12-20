"""Debian-edition facts for the shared victorlinux_node_v1 GET /node report."""
import os
import sys

from .common import RUN, VictorError, data_path, read_json
from . import llama, models, voice

_LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

try:
    import nodestatus
except ImportError:  # source tree / tests: the shared builder lives in the Arch edition
    _ARCH = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "..", "..", "..", "..", "..",
        "airootfs", "usr", "local", "lib", "victorlinux"))
    if _ARCH not in sys.path:
        sys.path.insert(0, _ARCH)
    import nodestatus


def _voice_state():
    try:
        cfg = voice.load(data_path("config", "voice.json"))
        files = voice.model_files([data_path("voice")])
    except (VictorError, OSError):
        cfg, files = dict(voice.DEFAULTS), {"stt": [], "tts": []}
    st = voice.status(cfg, files)
    installed = bool(st.get("tts_bin") or files.get("tts"))
    ready = bool(cfg.get("enabled") and st.get("tts_ready"))
    return nodestatus.tts_summary(installed=installed, loaded=False, device=None, ready=ready, consented_voices=0)


def _embeddings_state():
    # Debian document chat can use embeddings when an owner starts that path; there is no
    # separate always-on embeddings service or saved embed_model on this edition today.
    return nodestatus.embeddings_summary(enabled=False, model=None, model_installed=False, ready=False)


def _gpu_state():
    runtime = read_json(os.path.join(RUN, "llama.runtime.json"), {}) or {}
    backend_info = runtime.get("backend") if isinstance(runtime.get("backend"), dict) else {}
    backend = backend_info.get("backend") or runtime.get("backend")
    if isinstance(backend, dict):
        backend = backend.get("backend")
    accelerated = bool(backend_info.get("accelerated")) if backend_info else backend not in (None, "cpu")
    gpus = [1] if accelerated else []
    checked = bool(runtime) or backend in nodestatus.BACKENDS
    return nodestatus.gpu_summary(backend=backend if isinstance(backend, str) else None, gpus=gpus, checked=checked)


def report(upstream_port):
    cfg = llama.load_config()
    reachable = nodestatus.health_ok(upstream_port)
    runtime = read_json(os.path.join(RUN, "llama.runtime.json"), {}) or {}
    running_flag = bool(runtime.get("running"))
    default = nodestatus.basename_only(runtime.get("model") or cfg.get("model"))
    try:
        local_rows = models.list_models()
        model_dir = data_path("models")
    except (VictorError, OSError):
        local_rows, model_dir = [], None
    local = [nodestatus.basename_only(row.get("name")) for row in local_rows]
    local = [n for n in local if n]
    present = False
    if default and model_dir:
        candidate = os.path.join(model_dir, cfg.get("model") or default)
        present = os.path.isfile(candidate) or default in local
    approved = nodestatus.filter_models(local, "*")
    return nodestatus.build(
        llm={
            "reachable": reachable,
            "ready": bool(reachable and running_flag),
            "default_model": default,
            "default_model_present": present,
            "approved_models": approved,
        },
        tts=_voice_state(),
        embeddings=_embeddings_state(),
        gpu=_gpu_state(),
    )
