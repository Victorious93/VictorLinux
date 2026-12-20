"""Arch-edition facts for the shared victorlinux_node_v1 GET /node report."""
import os

import companion
import modellink
import nodestatus
import victorcommon as tc
import voice


def arch_report(cfg=None, meta=None):
    """Map the Arch edition's live gateway, runtime, voice and embeddings state onto the contract."""
    cfg = cfg or {}
    runtime = companion._read_json(os.path.join(tc.RUN_DIR, "runtime.json"))
    host = companion._read_json(os.path.join(tc.RUN_DIR, "host.json"))
    reachable = nodestatus.health_ok(cfg.get("upstream_port"))
    running = bool(runtime.get("running")) and reachable
    default = nodestatus.basename_only(runtime.get("model") or cfg.get("model_path"))
    settings = tc.load_settings()
    local = [m.get("name") for m in tc.list_models(settings.get("extra_model_dirs") or [])]
    if default and default not in local:
        local.append(default)
    pol = modellink.policy(meta) if meta else None
    allow = pol["models"] if pol else "*"
    approved = nodestatus.filter_models(local, allow)
    present = False
    if default:
        present = any(nodestatus.basename_only(n) == default for n in local) or bool(
            cfg.get("model_path") and os.path.isfile(cfg.get("model_path")))
        if not present:
            for row in tc.list_models(settings.get("extra_model_dirs") or []):
                if nodestatus.basename_only(row.get("name")) == default and os.path.isfile(row.get("path") or ""):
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
    tts = nodestatus.tts_summary(installed=tts_installed, loaded=False, device=None, ready=tts_ready, consented_voices=0)

    docs = nodestatus.read_json(tc.data_path("docs", "config.json") or "")
    embed_path = docs.get("embed_model") if isinstance(docs.get("embed_model"), str) else ""
    embed_name = nodestatus.basename_only(embed_path)
    embed_installed = bool(embed_path and os.path.isfile(embed_path))
    embed_ready = bool(embed_installed and nodestatus.health_ok(18082))
    embeddings = nodestatus.embeddings_summary(enabled=bool(embed_path), model=embed_name,
                                              model_installed=embed_installed, ready=embed_ready)

    backend = runtime.get("backend") or host.get("backend")
    gpus = tc.gpus()
    checked = bool(host or runtime or backend)
    gpu = nodestatus.gpu_summary(backend=backend, gpus=gpus, checked=checked or bool(gpus) or backend == "cpu")

    return nodestatus.build(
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
