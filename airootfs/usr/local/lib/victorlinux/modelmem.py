"""Model memory facts: GGUF header reading, memory estimates and which memory pool a model will live in.

Standard library only and no other VictorLinux imports, so the Arch edition (through victorcommon and hostplan)
and the Debian edition use one implementation. Nothing here loads a model or touches the network.
"""
import os
import re
import struct

GIB = 2**30
GPU_FRACTION = 0.88          # share of free device memory we plan to use
RAM_FRACTION = 0.75          # share of available system RAM we plan to use
SHARED_MEM_MAX_DEDICATED = 1 * GIB   # [Likely] a "VRAM" carve-out this small means shared/system memory

_SPLIT_RE = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$", re.I)


def check_split_complete(path):
    m = _SPLIT_RE.search(path)
    if not m:
        return True, None
    total = int(m.group(2))
    if total < 1 or total > 1024 or not 1 <= int(m.group(1)) <= total:
        return False, "Invalid split-model part/count (maximum 1024 parts)."
    base = path[:m.start()]
    missing = [i for i in range(1, total + 1)
               if not os.path.exists(f"{base}-{i:05d}-of-{total:05d}.gguf")]
    if missing:
        return False, f"Split model is missing parts: {missing}"
    return True, None


# ------------------------------------------------------------------- GGUF --
_GGUF_TYPES = {0: ("<B", 1), 1: ("<b", 1), 2: ("<H", 2), 3: ("<h", 2), 4: ("<I", 4), 5: ("<i", 4),
               6: ("<f", 4), 7: ("<?", 1), 10: ("<Q", 8), 11: ("<q", 8), 12: ("<d", 8)}
_WANTED_SUFFIXES = (".block_count", ".attention.head_count", ".attention.head_count_kv",
                    ".embedding_length", ".context_length", ".attention.key_length",
                    ".attention.value_length", ".expert_count")


class GGUFError(ValueError):
    pass


def _rd(f, fmt, n):
    b = f.read(n)
    if len(b) != n:
        raise GGUFError("truncated GGUF header")
    return struct.unpack(fmt, b)[0]


def _rd_str(f):
    n = _rd(f, "<Q", 8)
    if n > 1 << 24:
        raise GGUFError("implausible string length in GGUF header")
    b = f.read(n)
    if len(b) != n:
        raise GGUFError("truncated GGUF header")
    return b.decode("utf-8", "replace")


def _skip_value(f, t):
    if t in _GGUF_TYPES:
        f.seek(_GGUF_TYPES[t][1], 1)
    elif t == 8:
        _rd_str(f)
    elif t == 9:
        et = _rd(f, "<I", 4)
        n = _rd(f, "<Q", 8)
        if et in _GGUF_TYPES:
            f.seek(_GGUF_TYPES[et][1] * n, 1)
        else:
            for _ in range(n):
                _skip_value(f, et)
    else:
        raise GGUFError(f"unknown GGUF value type {t}")


def read_gguf_header(path):
    """Parse the GGUF metadata header. Raises GGUFError on structural problems.

    This validates structure only - it cannot detect corrupted tensor data.
    Use a checksum for integrity.
    """
    size = os.path.getsize(path)
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF":
            raise GGUFError("not a GGUF file (bad magic)")
        ver = _rd(f, "<I", 4)
        if ver not in (2, 3):
            raise GGUFError(f"unsupported GGUF version {ver}")
        n_tensors = _rd(f, "<Q", 8)
        n_kv = _rd(f, "<Q", 8)
        if n_tensors > 1_000_000 or n_kv > 1_000_000:
            raise GGUFError("implausible tensor/metadata count")
        meta = {}
        for _ in range(n_kv):
            key = _rd_str(f)
            t = _rd(f, "<I", 4)
            keep = key == "general.architecture" or key == "general.name" or key == "general.file_type" \
                or key.endswith(_WANTED_SUFFIXES)
            if keep and t in _GGUF_TYPES:
                fmt, n = _GGUF_TYPES[t]
                meta[key] = _rd(f, fmt, n)
            elif keep and t == 8:
                meta[key] = _rd_str(f)
            else:
                _skip_value(f, t)
        pos = f.tell()
        if pos > size:
            raise GGUFError("metadata runs past end of file")
    return {"version": ver, "tensors": n_tensors, "kv": n_kv, "meta": meta, "size": size}


def _arch_key(meta, suffix):
    arch = meta.get("general.architecture", "")
    return meta.get(f"{arch}{suffix}")


def estimate_memory(path, ctx, kv_bytes_per_elem=2):
    """Estimate weights + KV cache + overhead. Heuristic: real use varies by backend."""
    hdr = read_gguf_header(path)
    m = hdr["meta"]
    weights = hdr["size"]
    if _SPLIT_RE.search(path):
        ok, why = check_split_complete(path)
        if not ok:
            raise GGUFError(why)
        match = _SPLIT_RE.search(path)
        base = path[:match.start()]
        count = int(match.group(2))
        weights = sum(os.path.getsize(f"{base}-{i:05d}-of-{count:05d}.gguf") for i in range(1, count + 1))
    n_layer = _arch_key(m, ".block_count")
    n_head = _arch_key(m, ".attention.head_count")
    n_kv = _arch_key(m, ".attention.head_count_kv") or n_head
    emb = _arch_key(m, ".embedding_length")
    klen = _arch_key(m, ".attention.key_length")
    vlen = _arch_key(m, ".attention.value_length") or klen
    kv = None
    if n_layer and n_kv and (klen or (emb and n_head)):
        kd = klen or emb // n_head
        vd = vlen or kd
        # n_kv may be a list on some archs; only scalars are handled here
        if isinstance(n_kv, int):
            kv = int(n_layer * ctx * n_kv * (kd + vd) * kv_bytes_per_elem)
    overhead = int(max(300 * 1048576, weights * 0.05))
    total = weights + (kv or 0) + overhead
    return {"weights": weights, "kv_cache": kv, "overhead": overhead, "total": total,
            "kv_known": kv is not None, "arch": m.get("general.architecture"),
            "name": m.get("general.name"), "n_layer": n_layer,
            "ctx_train": _arch_key(m, ".context_length")}


# ----------------------------------------------------------- device --
def _free(g):
    if g.get("vram_total") is None:
        return None
    return max(0, g["vram_total"] - (g.get("vram_used") or 0))


def _dedicated(g):
    return g.get("vram_total") is not None and g["vram_total"] >= SHARED_MEM_MAX_DEDICATED and not g.get("shared_memory")


def select_device(backend, gpu_list, ram, vk=None):
    """Pick the memory pool the model will really live in.

    Never adds VRAM to RAM, never pools different GPUs, never calls shared memory VRAM.
    Returns a dict: kind (dedicated|shared|system|unknown), budget (bytes), device, others, notes.
    """
    ram_avail = ram.get("available", 0) or 0
    ram_budget = int(ram_avail * RAM_FRACTION)
    if backend in (None, "cpu"):
        return {"kind": "system", "device": None, "free": ram_avail, "budget": ram_budget, "others": [],
                "ambiguous": False, "notes": ["CPU inference uses available system RAM."]}
    vendor_for = {"cuda": "nvidia", "hip": "amd"}.get(backend)
    cands = [g for g in gpu_list if vendor_for is None or g.get("vendor") == vendor_for]
    notes = []
    if vk is not None and backend == "vulkan":
        # Software renderers are not devices we may count; they never show up in gpu_list (sysfs/nvidia-smi) anyway.
        real = [d for d in vk.get("devices", []) if not any(
            x in (d.get("deviceName", "") or "").lower() for x in ("llvmpipe", "lavapipe", "swiftshader", "softpipe"))
            and "CPU" not in (d.get("deviceType", "") or "").upper()]
        if not real:
            return {"kind": "system", "device": None, "free": ram_avail, "budget": ram_budget, "others": [],
                    "ambiguous": False, "notes": ["No hardware Vulkan device; using system RAM."]}
    dedicated = [g for g in cands if _dedicated(g)]
    if dedicated:
        dedicated.sort(key=lambda g: _free(g) or 0, reverse=True)
        ambiguous = False
        if len(dedicated) > 1:
            if backend == "vulkan":
                # Vulkan enumeration order is not guaranteed to match sysfs order, and llama.cpp may split layers
                # across every visible device. Plan against the smallest so we cannot overcommit any one card.
                pick = dedicated[-1]
                ambiguous = True
                notes.append("Several GPUs: memory is not pooled. Planning against the smallest card because the "
                             "Vulkan device order cannot be matched to a card automatically; set GGML_VK_VISIBLE_DEVICES to pin one.")
            else:
                pick = dedicated[0]
                notes.append("Several GPUs: using the one with the most free memory; others are not counted.")
        else:
            pick = dedicated[0]
        free = _free(pick)
        return {"kind": "dedicated", "device": pick, "free": free, "budget": int(free * GPU_FRACTION),
                "others": [g for g in dedicated if g is not pick], "ambiguous": ambiguous, "notes": notes,
                "index": _device_index(pick)}
    if cands:
        g = cands[0]
        if g.get("vram_total") is None:
            notes.append("GPU memory size unknown: planning against system RAM, not assuming dedicated VRAM.")
            kind = "unknown"
        else:
            notes.append("Integrated/shared graphics memory is system RAM, not extra VRAM.")
            kind = "shared"
        return {"kind": kind, "device": g, "free": ram_avail, "budget": ram_budget, "others": cands[1:],
                "ambiguous": False, "notes": notes}
    return {"kind": "system", "device": None, "free": ram_avail, "budget": ram_budget, "others": [], "ambiguous": False,
            "notes": ["No GPU matching this backend was enumerated; using system RAM."]}


def _device_index(g):
    card = g.get("card", "")
    if card.startswith("nvidia") and card[6:].isdigit():
        return int(card[6:])
    return None
