"""Vision chat helpers (shared by both editions): find a model's mmproj projector, validate image parts, build data URLs.

* Pure logic, no network. Projector files are never downloaded: the owner picks them, or one that sits next to the model
  is used. llama-server loads it with --mmproj (multimodal support in the pinned llama.cpp build).
* Images reach llama-server only as inline base64 data: URLs. Remote (http/https/ftp) and file:// image URLs are
  refused, because llama-server would otherwise fetch them itself (network or local-disk access this PC never allows).
"""
import base64
import os
import re
import struct

PROJECTOR_MAX_BYTES = 8 << 30
MAX_SCAN_FILES = 200
MAX_IMAGES = 8                       # per API request
MAX_IMAGE_BYTES = 8 << 20            # decoded size of one image
IMAGE_MIMES = ("image/png", "image/jpeg", "image/webp", "image/gif", "image/bmp")
NO_VISION = ("This model cannot read images: no mmproj (vision projector) file is loaded. "
             "On the Models tab, pick a vision model together with its mmproj file, then start it again.")
REMOTE_URL = ("Only inline images (data:image/...;base64,...) are accepted. This PC never fetches an image from a web "
              "address or from its own disk.")
_PRECISION = re.compile(r"(?:^|[-_.])(?:f32|f16|bf16|fp16|fp32|q\d(?:_[a-z0-9]+)*|iq\d(?:_[a-z0-9]+)*|ud|imatrix|gguf)(?=$|[-_.])", re.I)
_SPLIT = re.compile(r"-\d{5}-of-\d{5}$", re.I)
_PREFER = ("f16", "bf16", "q8_0", "f32")


class VisionError(Exception):
    pass


def looks_like_projector_name(fn):
    return "mmproj" in os.path.basename(fn).lower()


def _skip(f, t):
    sizes = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
    if t in sizes:
        f.seek(sizes[t], 1)
    elif t == 8:
        n = struct.unpack("<Q", f.read(8))[0]
        f.seek(n, 1)
    elif t == 9:
        et, n = struct.unpack("<IQ", f.read(12))
        if et in sizes:
            f.seek(sizes[et] * n, 1)
        else:
            for _ in range(n):
                _skip(f, et)
    else:
        raise VisionError("unknown GGUF value type")


def gguf_arch(path):
    """general.architecture of a GGUF file (llama.cpp writes it first), or None if unreadable. Projectors say 'clip'."""
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"GGUF":
                return None
            ver, _nt, nkv = struct.unpack("<IQQ", f.read(20))
            if ver not in (2, 3):
                return None
            for _ in range(min(nkv, 64)):
                kl = struct.unpack("<Q", f.read(8))[0]
                if kl > 1 << 16:
                    return None
                key = f.read(kl).decode("utf-8", "replace")
                t = struct.unpack("<I", f.read(4))[0]
                if key == "general.architecture" and t == 8:
                    n = struct.unpack("<Q", f.read(8))[0]
                    return f.read(n).decode("utf-8", "replace") if n < 256 else None
                _skip(f, t)
    except (OSError, struct.error, VisionError):
        return None
    return None


def is_projector(path):
    """A projector file: 'mmproj' in the name, or a GGUF whose architecture is 'clip'."""
    if not path.lower().endswith(".gguf"):
        return False
    if looks_like_projector_name(path):
        return True
    try:
        if os.path.getsize(path) > PROJECTOR_MAX_BYTES:
            return False
    except OSError:
        return False
    return gguf_arch(path) == "clip"


def _norm(name):
    s = os.path.basename(name)
    s = re.sub(r"\.gguf$", "", s, flags=re.I)
    s = _SPLIT.sub("", s)
    s = re.sub("mmproj", "", s, flags=re.I)
    for _ in range(4):
        s = _PRECISION.sub("", s)
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _precision_rank(fn):
    low = os.path.basename(fn).lower()
    for i, p in enumerate(_PREFER):
        if re.search(r"(?:^|[-_.])" + p + r"(?=$|[-_.])", low):
            return i
    return len(_PREFER)


def projectors_in(directory):
    """Projector files directly inside one directory (cheap: name check first, header check for small unnamed files)."""
    out = []
    try:
        names = sorted(os.listdir(directory))
    except OSError:
        return out
    for fn in names[:MAX_SCAN_FILES * 5]:
        p = os.path.join(directory, fn)
        if not fn.lower().endswith(".gguf") or not os.path.isfile(p):
            continue
        if len(out) >= MAX_SCAN_FILES:
            break
        if is_projector(p):
            try:
                out.append({"path": p, "name": fn, "size": os.path.getsize(p)})
            except OSError:
                pass
    return out


def detect(model_path):
    """Look next to the model. Returns {'path': str|None, 'ambiguous': bool, 'candidates': [...], 'reason': str}.

    A projector whose name carries the model's own name is used automatically (best precision first). A generic
    'mmproj-F16.gguf' is used only when the folder holds a single model; with several models it is offered, not assumed."""
    d = os.path.dirname(os.path.abspath(model_path))
    cands = projectors_in(d)
    if not cands:
        return {"path": None, "ambiguous": False, "candidates": [],
                "reason": f"No mmproj file was found next to {os.path.basename(model_path)}."}
    base = _norm(model_path)
    named, generic, other = [], [], []
    for c in cands:
        rest = _norm(c["name"])
        if not rest:
            generic.append(c)
        elif base and (base.startswith(rest) or rest.startswith(base)):
            named.append(c)
        else:
            other.append(c)
    pool = None
    if named:
        pool = named
    elif generic:
        models = {_norm(fn) for fn in _safe_listdir(d) if fn.lower().endswith(".gguf") and not is_projector(os.path.join(d, fn))}
        if len(models) <= 1:
            pool = generic
    for c in cands:
        c["match"] = "name" if c in named else "generic" if c in generic else "other"
    if pool is None:
        return {"path": None, "ambiguous": True, "candidates": cands,
                "reason": "mmproj files were found in this folder, but none is clearly this model's. Choose one on the Models tab."}
    pool = sorted(pool, key=lambda c: (_precision_rank(c["name"]), c["name"]))
    return {"path": pool[0]["path"], "ambiguous": False, "candidates": cands, "reason": "Found next to the model."}


def _safe_listdir(d):
    try:
        return os.listdir(d)
    except OSError:
        return []


def resolve(model_path, choice, allowed=()):
    """Decide the projector for a start. choice: '' or 'auto' = look next to the model; 'off' = text only; else a path.

    Returns {'mmproj': path|None, 'mode': 'auto'|'explicit'|'off'|'none', 'message': str}. Raises VisionError for a bad explicit
    choice. 'allowed' are the projector paths the owner may pick (files in the model folders)."""
    choice = (choice or "").strip()
    if choice == "off":
        return {"mmproj": None, "mode": "off", "message": "Vision is turned off for this model (text only)."}
    if choice and choice != "auto":
        real = os.path.realpath(choice)
        if allowed is not None and real not in {os.path.realpath(a) for a in allowed}:
            raise VisionError("The mmproj file must be inside a configured model directory.")
        if not os.path.isfile(real) or not real.lower().endswith(".gguf"):
            raise VisionError("The selected mmproj file no longer exists.")
        if not is_projector(real):
            raise VisionError("That file is not a vision projector (its architecture is not 'clip').")
        return {"mmproj": real, "mode": "explicit", "message": f"Vision projector: {os.path.basename(real)} (chosen by you)."}
    if not model_path:
        return {"mmproj": None, "mode": "none", "message": NO_VISION}
    d = detect(model_path)
    if d["path"]:
        return {"mmproj": d["path"], "mode": "auto", "message": f"Vision projector: {os.path.basename(d['path'])} (found next to the model)."}
    return {"mmproj": None, "mode": "none",
            "message": f"{d['reason']} This model answers text only. To chat about images, pick its mmproj file on the Models tab."}


# ----------------------------------------------------------------- images --
def sniff_image(raw):
    """MIME type from magic bytes, or None."""
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    if raw[:2] == b"BM":
        return "image/bmp"
    return None


def check_data_url(url):
    """Validate one image data URL; returns (mime, decoded_size). Raises VisionError with a plain-English reason."""
    if not isinstance(url, str):
        raise VisionError(REMOTE_URL)
    m = re.match(r"^data:(image/[a-z0-9.+-]+);base64,", url[:80], re.I)
    if not m:
        raise VisionError(REMOTE_URL)
    mime = m.group(1).lower()
    if mime == "image/jpg":
        mime = "image/jpeg"
    if mime not in IMAGE_MIMES:
        raise VisionError("Unsupported image type " + mime + ". Use PNG, JPEG, WebP, GIF or BMP.")
    b64 = url[m.end():]
    size = len(b64) * 3 // 4 - (b64.count("=", -2))
    if size > MAX_IMAGE_BYTES:
        raise VisionError(f"An image is larger than {MAX_IMAGE_BYTES >> 20} MiB. Use a smaller picture.")
    try:
        head = base64.b64decode(b64[:64] + "=" * (-len(b64[:64]) % 4))
    except ValueError:
        raise VisionError("An image is not valid base64.")
    if sniff_image(head) is None:
        raise VisionError("An attached file does not look like a PNG, JPEG, WebP, GIF or BMP image.")
    return mime, size


def make_data_url(raw):
    mime = sniff_image(raw[:16])
    if mime is None:
        raise VisionError("That file does not look like a PNG, JPEG, WebP, GIF or BMP image.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise VisionError(f"The image is larger than {MAX_IMAGE_BYTES >> 20} MiB. Use a smaller picture.")
    return f"data:{mime};base64," + base64.b64encode(raw).decode()


_URL_KEYS = ("url", "image_url", "video_url", "audio_url", "file_url")
_REMOTE = re.compile(r"^\s*(?:https?|ftp|file)://", re.I)


def scan_request(obj, max_images=MAX_IMAGES):
    """Walk a request body. Returns the number of image_url parts. Raises VisionError for a remote/file URL or a bad image."""
    count = 0
    stack = [obj]
    while stack:
        x = stack.pop()
        if isinstance(x, list):
            stack.extend(x)
        elif isinstance(x, dict):
            for k, v in x.items():
                if k in _URL_KEYS and isinstance(v, str):
                    if _REMOTE.match(v):
                        raise VisionError(REMOTE_URL)
                    if k == "image_url":                     # legacy string form
                        check_data_url(v)
                        count += 1
                elif k == "image_url" and isinstance(v, dict):
                    check_data_url(v.get("url"))
                    count += 1
                    stack.extend(w for kk, w in v.items() if kk != "url")
                elif isinstance(v, (dict, list)):
                    stack.append(v)
    if count > max_images:
        raise VisionError(f"Too many images in one request (limit {max_images}).")
    return count
