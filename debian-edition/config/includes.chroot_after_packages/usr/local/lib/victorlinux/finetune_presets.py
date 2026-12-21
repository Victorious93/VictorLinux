"""16 GB ROCm (gfx1030) LoRA/QLoRA presets and VRAM/RAM/disk/backend preflight.

Estimates are conservative starting points for an RX 6800 XT-class card with 16 GB
system RAM. They are not a guarantee that a real trainer will fit. Nothing is downloaded.
"""
import os
import shutil

GIB = 2 ** 30
MIB = 2 ** 20
TARGET_VRAM = 16 * GIB
TARGET_RAM = 16 * GIB
GFX = "gfx1030"
HSA_OVERRIDE = "10.3.0"
TIERS = ("0.5B-1.5B", "3B-4B", "7B-8B")
QUANTS = ("Q4_K_M", "Q5_K_M", "Q8_0")
CUDA_MARKERS = (
    "cuda", "--device=cuda", "device=cuda", "bitsandbytes-cuda",
    "flash-attn-cuda", "CUDA_VISIBLE_DEVICES", "--load-in-8bit-cuda",
)

# Conservative peak training estimates including activations, LoRA adapters and headroom.
PRESETS = {
    "0.5B-1.5B": {
        "tier": "0.5B-1.5B",
        "method": "lora",
        "quantization": "bf16",
        "lora_rank": 16,
        "lora_alpha": 32,
        "lora_dropout": 0.05,
        "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        "gradient_checkpointing": True,
        "micro_batch_size": 2,
        "gradient_accumulation": 8,
        "max_seq_len": 2048,
        "learning_rate": 2e-4,
        "estimated_vram_bytes": int(7.5 * GIB),
        "estimated_ram_bytes": int(8 * GIB),
        "estimated_disk_bytes": int(8 * GIB),
        "allow_bf16": True,
        "notes": "LoRA in bf16/fp16 is allowed on 16 GB VRAM for this tier when preflight agrees.",
    },
    "3B-4B": {
        "tier": "3B-4B",
        "method": "qlora",
        "quantization": "4bit",
        "lora_rank": 16,
        "lora_alpha": 32,
        "lora_dropout": 0.05,
        "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        "gradient_checkpointing": True,
        "micro_batch_size": 1,
        "gradient_accumulation": 16,
        "max_seq_len": 2048,
        "learning_rate": 1e-4,
        "estimated_vram_bytes": int(11 * GIB),
        "estimated_ram_bytes": int(10 * GIB),
        "estimated_disk_bytes": int(16 * GIB),
        "allow_bf16": False,
        "notes": "QLoRA 4-bit is the default. Full bf16/fp16 LoRA is blocked on 16 GB VRAM.",
    },
    "7B-8B": {
        "tier": "7B-8B",
        "method": "qlora",
        "quantization": "4bit",
        "lora_rank": 8,
        "lora_alpha": 16,
        "lora_dropout": 0.05,
        "target_modules": ["q_proj", "k_proj", "v_proj", "o_proj", "gate_proj", "up_proj", "down_proj"],
        "gradient_checkpointing": True,
        "micro_batch_size": 1,
        "gradient_accumulation": 16,
        "max_seq_len": 1024,
        "learning_rate": 1e-4,
        "estimated_vram_bytes": int(13 * GIB),
        "estimated_ram_bytes": int(10 * GIB),
        "estimated_disk_bytes": int(24 * GIB),
        "allow_bf16": False,
        "notes": "QLoRA 4-bit, rank 8, sequence cap 1024. bf16/fp16 full LoRA will not fit 16 GB VRAM.",
    },
}


class PreflightError(ValueError):
    """Unsafe training configuration."""


def normalize_tier(tier):
    raw = (tier or "").strip().lower().replace("–", "-").replace("—", "-")
    aliases = {
        "0.5b-1.5b": "0.5B-1.5B",
        "0.5-1.5b": "0.5B-1.5B",
        "small": "0.5B-1.5B",
        "3b-4b": "3B-4B",
        "3-4b": "3B-4B",
        "medium": "3B-4B",
        "7b-8b": "7B-8B",
        "7-8b": "7B-8B",
        "large": "7B-8B",
    }
    if raw in aliases:
        return aliases[raw]
    for name in TIERS:
        if raw == name.lower():
            return name
    raise PreflightError(f"Unknown tier {tier!r}. Use one of: {', '.join(TIERS)}")


def preset_for(tier, dry_run=False, overrides=None):
    name = normalize_tier(tier)
    cfg = dict(PRESETS[name])
    cfg["target_modules"] = list(cfg["target_modules"])
    cfg["dry_run"] = bool(dry_run)
    cfg["backend"] = "rocm"
    cfg["gfx"] = GFX
    cfg["env"] = {
        "HSA_OVERRIDE_GFX_VERSION": HSA_OVERRIDE,
        "HIP_VISIBLE_DEVICES": "0",
        "PYTORCH_ROCM_ARCH": GFX,
    }
    if overrides:
        for key, value in overrides.items():
            if key in {"env", "tier"}:
                continue
            cfg[key] = value
    return cfg


def list_presets():
    return [preset_for(t) for t in TIERS]


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def _meminfo():
    info = {}
    try:
        with open("/proc/meminfo") as f:
            for line in f:
                parts = line.split()
                if len(parts) >= 2 and parts[0].endswith(":"):
                    info[parts[0][:-1]] = int(parts[1]) * 1024
    except (OSError, ValueError):
        pass
    return info


def probe_host(overrides=None):
    """Read RAM/VRAM/disk from this PC. Tests pass overrides instead of real hardware."""
    mem = _meminfo()
    facts = {
        "ram_total": mem.get("MemTotal") or 0,
        "ram_available": mem.get("MemAvailable") or mem.get("MemFree") or 0,
        "vram_total": None,
        "vram_free": None,
        "gpu_vendor": None,
        "gpu_name": None,
        "gfx": None,
        "backend": "cpu",
        "disk_free": None,
        "hsa_override": os.environ.get("HSA_OVERRIDE_GFX_VERSION"),
        "cuda_visible": os.environ.get("CUDA_VISIBLE_DEVICES"),
    }
    drm = "/sys/class/drm"
    if os.path.isdir(drm):
        for name in sorted(os.listdir(drm)):
            if not name.startswith("card") or "-" in name:
                continue
            dev = os.path.join(drm, name, "device")
            vendor = _read(os.path.join(dev, "vendor"))
            total = _read(os.path.join(dev, "mem_info_vram_total"))
            used = _read(os.path.join(dev, "mem_info_vram_used"))
            if vendor == "0x1002" and total and total.isdigit():
                facts["gpu_vendor"] = "amd"
                facts["vram_total"] = int(total)
                facts["vram_free"] = int(total) - int(used) if used and used.isdigit() else int(total)
                facts["backend"] = "rocm"
                pci = (_read(os.path.join(dev, "device")) or "").replace("0x", "").lower()
                facts["gpu_name"] = f"AMD GPU {pci}"
                if pci == "73bf":
                    facts["gpu_name"] = "AMD Radeon RX 6800 XT"
                    facts["gfx"] = GFX
                break
            if vendor == "0x10de":
                facts["gpu_vendor"] = "nvidia"
                facts["backend"] = "cuda"
    disk_path = os.environ.get("VICTOR_DATA") or os.getcwd()
    try:
        facts["disk_free"] = shutil.disk_usage(disk_path).free
    except OSError:
        facts["disk_free"] = None
    if overrides:
        facts.update({k: v for k, v in overrides.items() if v is not None or k in overrides})
    return facts


def _cuda_flags(config, extra_flags=None):
    blob = " ".join(str(x) for x in (extra_flags or []))
    blob += " " + str(config.get("backend", ""))
    blob += " " + str(config.get("device", ""))
    found = []
    low = blob.lower()
    if config.get("backend") == "cuda" or str(config.get("device", "")).lower().startswith("cuda"):
        found.append("cuda backend/device")
    for marker in CUDA_MARKERS:
        if marker.lower() in low and marker.lower() != "cuda":
            found.append(marker)
        elif marker.lower() == "cuda" and ("--device cuda" in low or "device=cuda" in low or " cuda:" in low):
            found.append(marker)
    return found


def preflight(tier, facts=None, config=None, extra_flags=None, disk_path=None):
    """Return a diagnostic report. Raises PreflightError when the job must not start."""
    cfg = config or preset_for(tier)
    host = facts or probe_host()
    if disk_path and host.get("disk_free") is None:
        try:
            host = dict(host, disk_free=shutil.disk_usage(disk_path).free)
        except OSError:
            pass
    blockers, warnings, actions = [], [], []

    backend = (host.get("backend") or "cpu").lower()
    if backend == "cuda" or host.get("gpu_vendor") == "nvidia":
        blockers.append("This preset targets AMD ROCm gfx1030, not CUDA.")
        actions.append("Use the RX 6800 XT ROCm/HIP path. Do not pass CUDA devices or CUDA-only trainer flags.")
    cuda_hits = _cuda_flags(cfg, extra_flags)
    if cuda_hits:
        blockers.append("CUDA-only flags are not valid on the ROCm gfx1030 target: " + ", ".join(cuda_hits))
        actions.append("Remove CUDA flags and set HSA_OVERRIDE_GFX_VERSION=10.3.0 for gfx1030.")

    gfx = host.get("gfx") or cfg.get("gfx")
    hsa = host.get("hsa_override")
    if gfx == GFX or (host.get("gpu_vendor") == "amd"):
        if hsa != HSA_OVERRIDE:
            warnings.append(
                f"gfx1030 ROCm often needs HSA_OVERRIDE_GFX_VERSION={HSA_OVERRIDE}; "
                f"this process currently has {hsa!r}."
            )
            actions.append(f"Export HSA_OVERRIDE_GFX_VERSION={HSA_OVERRIDE} before a real ROCm trainer run.")

    method = str(cfg.get("method") or "")
    quant = str(cfg.get("quantization") or "")
    if not cfg.get("allow_bf16") and quant in {"bf16", "fp16", "f16"}:
        blockers.append(f"{cfg['tier']} cannot use {quant} LoRA on 16 GB VRAM; use QLoRA 4-bit.")
        actions.append("Select the default QLoRA preset for this tier.")
    if cfg["tier"] == "7B-8B" and method == "lora" and quant != "4bit":
        blockers.append("7B-8B LoRA without 4-bit quantization exceeds 16 GB VRAM.")

    seq = int(cfg.get("max_seq_len") or 0)
    cap = PRESETS[normalize_tier(cfg["tier"])]["max_seq_len"]
    if seq > cap:
        blockers.append(f"Sequence length {seq} exceeds the {cfg['tier']} cap of {cap}.")
        actions.append(f"Lower max_seq_len to {cap} or less.")
    batch = int(cfg.get("micro_batch_size") or 0)
    if batch > PRESETS[normalize_tier(cfg["tier"])]["micro_batch_size"]:
        blockers.append(f"Micro-batch {batch} is above the {cfg['tier']} preset.")
        actions.append("Use the preset micro-batch size.")

    vram_need = int(cfg.get("estimated_vram_bytes") or 0)
    ram_need = int(cfg.get("estimated_ram_bytes") or 0)
    disk_need = int(cfg.get("estimated_disk_bytes") or 0)
    vram_free = host.get("vram_free")
    vram_total = host.get("vram_total")
    ram_avail = host.get("ram_available") or 0
    ram_total = host.get("ram_total") or 0
    disk_free = host.get("disk_free")

    vram_budget_src = vram_free if vram_free is not None else vram_total
    if vram_budget_src is None:
        warnings.append("VRAM size is unknown; using the 16 GB target budget for the estimate.")
        vram_budget_src = TARGET_VRAM
    vram_budget = int(vram_budget_src * 0.92)
    if vram_need > vram_budget:
        blockers.append(
            f"Estimated VRAM {vram_need} bytes exceeds 92% of available VRAM ({vram_budget} bytes)."
        )
        actions.append("Use a smaller tier, QLoRA 4-bit, shorter sequence length, or free GPU memory.")
    if vram_total is not None and vram_total < 12 * GIB:
        blockers.append("This pipeline is sized for a 16 GB GPU; reported VRAM is under 12 GB.")

    ram_budget = int((ram_avail or ram_total or TARGET_RAM) * 0.85)
    if ram_need > ram_budget:
        blockers.append(
            f"Estimated RAM {ram_need} bytes exceeds 85% of available system memory ({ram_budget} bytes)."
        )
        actions.append("Close other programs or pick a smaller tier. 16 GB system RAM is the design target.")
    if ram_total and ram_total < 12 * GIB:
        blockers.append("System RAM is under 12 GB; the 16 GB RAM presets are not safe here.")

    if disk_free is not None and disk_free < disk_need:
        blockers.append(f"Free disk {disk_free} bytes is below the {disk_need} byte working estimate.")
        actions.append("Free space on the output drive. Training never formats or repartitions disks.")

    report = {
        "ok": not blockers,
        "tier": cfg["tier"],
        "preset": cfg,
        "host": {
            "backend": backend,
            "gpu_vendor": host.get("gpu_vendor"),
            "gpu_name": host.get("gpu_name"),
            "gfx": gfx,
            "hsa_override": hsa,
            "vram_total": vram_total,
            "vram_free": vram_free,
            "ram_total": ram_total,
            "ram_available": ram_avail,
            "disk_free": disk_free,
        },
        "estimates": {
            "vram_bytes": vram_need,
            "ram_bytes": ram_need,
            "disk_bytes": disk_need,
            "vram_budget_bytes": vram_budget,
            "ram_budget_bytes": ram_budget,
        },
        "blockers": blockers,
        "warnings": warnings,
        "actions": actions,
        "note": "Offline estimate for 16 GB VRAM gfx1030 and 16 GB RAM. Not a physical RX 6800 XT measurement.",
    }
    if blockers:
        raise PreflightError("Preflight blocked this job: " + " ".join(blockers) + " " + " ".join(actions))
    return report
