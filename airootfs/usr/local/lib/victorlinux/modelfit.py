"""RAM-fit labels for the model picker (Fits / Tight / Won't fit). Estimates only, never a load test.

Reuses the existing GGUF memory estimate (weights + KV cache for the configured context + overhead) and the
existing host memory-pool choice (hostplan.select_device), so the picker agrees with the rest of the Control Center.
Nothing here starts, loads, downloads or changes a model, and nothing touches the network.
"""
import victorcommon as tc
import hostplan

FITS = "Fits"
TIGHT = "Tight"
WONT = "Won't fit (would spill to CPU / swap)"
UNKNOWN = "Fit unknown"
RAM_FRACTION = hostplan.RAM_FRACTION      # 0.75 of available system RAM is the comfortable budget
GPU_FRACTION = hostplan.GPU_FRACTION      # 0.88 of free dedicated VRAM is the comfortable budget


def label_against(total, available, fraction):
    """Fits when total is within the comfortable budget, Tight up to all available memory, else Won't fit."""
    available = max(0, int(available or 0))
    if total > available:
        return WONT
    if total > available * fraction:
        return TIGHT
    return FITS


def classify(est, ram, device, backend):
    """Label one estimate for this host. GPU backends with dedicated VRAM are judged against VRAM first."""
    total = int(est["total"])
    ram_avail = int(ram.get("available", 0) or 0)
    ram_label = label_against(total, ram_avail, RAM_FRACTION)
    gpu = backend not in (None, "cpu") and device is not None and device.get("kind") == "dedicated" \
        and device.get("free") is not None
    out = {"estimated_total": total, "ram_available": ram_avail, "ram_label": ram_label,
           "memory": "available system RAM", "available": ram_avail}
    if not gpu:
        out.update(label=ram_label, gpu=False)
        if ram_label == WONT:
            out["warning"] = "This model is estimated to need more memory than is available. It may spill to swap or fail to load."
        elif ram_label == TIGHT:
            out["warning"] = "This model is estimated to use most of the available RAM. Other apps may slow down."
        return out
    vram_free = int(device.get("free") or 0)
    vram_label = label_against(total, vram_free, GPU_FRACTION)
    out.update(gpu=True, vram_free=vram_free, memory="free GPU memory (VRAM)", available=vram_free, label=vram_label)
    if vram_label == WONT:
        out["spills_to"] = "CPU / system RAM" if ram_label != WONT else "swap"
        out["warning"] = ("This model is estimated not to fit in free GPU memory. It would spill to the CPU (slower)."
                          if ram_label != WONT else
                          "This model is estimated not to fit in free GPU memory or available RAM. It would spill to swap or fail to load.")
    elif vram_label == TIGHT:
        out["warning"] = "This model is estimated to use most of the free GPU memory. Lower the context if loading fails."
    return out


def model_fit(path, ctx, ram, device, backend):
    try:
        est = tc.estimate_memory(path, ctx)
    except (tc.GGUFError, OSError, ValueError) as e:
        return {"label": UNKNOWN, "error": f"Not a readable GGUF: {e}"}
    row = classify(est, ram, device, backend)
    row.update(weights=est["weights"], kv_cache=est["kv_cache"], kv_known=est["kv_known"], overhead=est["overhead"], ctx=ctx)
    return row
