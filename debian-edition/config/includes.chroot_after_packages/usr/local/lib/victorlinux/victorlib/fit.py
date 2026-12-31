"""RAM-fit labels for the Debian model picker (Fits / Tight / Won't fit). Estimates only, never a load test.

The estimate and the labels are the Arch edition's (modelfit / modelmem); this module only gathers this PC's
facts. It reads model headers and memory counters: nothing is loaded, started, changed or downloaded.
"""
import os
import sys

from .common import data_path, mem_info
from . import hw, llama, models

_LIB = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _LIB not in sys.path:
    sys.path.insert(0, _LIB)

try:
    import modelfit
    import modelmem
except ImportError:  # source tree / tests: the shared modules live in the Arch edition
    _ARCH = os.path.abspath(os.path.join(
        os.path.dirname(__file__), "..", "..", "..", "..", "..", "..", "..", "..",
        "airootfs", "usr", "local", "lib", "victorlinux"))
    if _ARCH not in sys.path:
        sys.path.insert(0, _ARCH)
    import modelfit
    import modelmem

LOADED_NOTE = ("A model is loaded now, so less memory is free than usual. "
               "Stop inference to judge the other models.")


def gpu_cards():
    """Cards that report their own memory, in the shape the shared memory-pool choice expects."""
    cards = [dict(c, vendor="amd") for c in hw.sysfs_vram()]
    cards += [dict(c, vendor="nvidia", card=f"nvidia{i}") for i, c in enumerate(hw.nvidia_smi())]
    return cards


def report():
    """One label per chat model, at the saved context length and backend."""
    c = llama.load_config()
    ctx = int(c["ctx"])
    backend = hw.select_backend(c["backend"], hw.llama_devices()["devices"], None)["backend"]
    ram = mem_info()
    device = modelmem.select_device(backend, gpu_cards(), ram)
    rows = []
    for m in models.list_models():
        if "mmproj" in os.path.basename(m["name"]).lower():
            continue
        row = modelfit.model_fit(os.path.join(data_path("models"), m["name"]), ctx, ram, device, backend)
        row.update(name=m["name"], wont_fit=row["label"] == modelfit.WONT)
        rows.append(row)
    return {"ctx": ctx, "backend": backend, "models": rows,
            "note": LOADED_NOTE if llama.is_running() else "Estimates, not a load test."}
