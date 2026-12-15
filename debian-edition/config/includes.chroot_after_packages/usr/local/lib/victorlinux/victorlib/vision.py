"""Vision chat for a local llama-server: an mmproj the owner already has, and pictures they attach.

Nothing in this module contacts the network, downloads a file, or asks llama-server to open a
path or URL supplied by an API client. Remote image addresses and local file paths inside a
chat request are refused. The owner picks an mmproj file on a drive they already have, or
VictorLinux selects one that already sits in the same directory as the model.
"""
import base64
import json
import os
import re

NO_VISION = (
    "This model has no vision support. It was started without a multimodal projector (mmproj). "
    "Pick a multimodal GGUF and its mmproj file from your own drives. A matching mmproj that sits "
    "next to the model is selected automatically. Nothing is downloaded."
)

OLLAMA_IMAGES = (
    "Pictures are not accepted on the Ollama-compatible route. "
    "Send them to POST /v1/chat/completions as image_url data URLs (data:image/...;base64,...). "
    "Nothing is downloaded."
)

MAX_IMAGES = 4
MAX_IMAGE_BYTES = 8 << 20
CHAT_PATHS = ("/v1/chat/completions", "/chat/completions")

_QUANT = re.compile(
    r"(?i)(?:^|[-_.])(?:iq\d+_[a-z0-9]+|q\d+(?:_[a-z0-9]+)*|f16|f32|bf16|fp16)(?=$|[-_.])"
)
_DATA = re.compile(
    r"^data:(image/(?:png|jpe?g|webp|gif));base64,([A-Za-z0-9+/=\r\n]+)$",
    re.IGNORECASE,
)
_MIME = {"image/png": "image/png", "image/jpeg": "image/jpeg", "image/jpg": "image/jpeg",
         "image/webp": "image/webp", "image/gif": "image/gif"}
_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".gif": "image/gif"}


class VisionError(Exception):
    def __init__(self, message, code="invalid_request"):
        super().__init__(message)
        self.code = code


def is_mmproj_name(name):
    base = os.path.basename(name or "").lower()
    return base.endswith(".gguf") and "mmproj" in base


def normalized_tokens(name):
    base = os.path.basename(name or "")
    if base.lower().endswith(".gguf"):
        base = base[:-5]
    base = re.sub(r"(?i)mmproj", " ", base)
    base = _QUANT.sub(" ", base)
    base = re.sub(r"[^a-z0-9]+", " ", base.lower())
    return [t for t in base.split() if len(t) >= 2]


def score_match(model_name, projector_name):
    shared = set(normalized_tokens(model_name)) & set(normalized_tokens(projector_name))
    return sum(len(t) for t in shared)


def list_sibling_projectors(model_path, listdir=None, isfile=None):
    """mmproj GGUF files in the same directory as the model. Reads the directory only."""
    if not model_path:
        return []
    directory = os.path.dirname(os.path.abspath(model_path))
    listdir = listdir or os.listdir
    isfile = isfile or os.path.isfile
    try:
        names = listdir(directory)
    except OSError:
        return []
    model_base = os.path.basename(model_path)
    found = []
    for name in sorted(names):
        if name == model_base or not is_mmproj_name(name):
            continue
        path = os.path.join(directory, name)
        if isfile(path):
            found.append(path)
    return found


def choose_sibling(model_path, candidates):
    """Return (path or None, note). One neighbour is used. Several are used only on a clear name match."""
    if not candidates:
        return None, "No mmproj file sits next to this model."
    if len(candidates) == 1:
        return candidates[0], "Using the mmproj file next to the model."
    scored = sorted(((score_match(model_path, path), path) for path in candidates), reverse=True)
    best, second = scored[0], scored[1]
    if best[0] > second[0] and best[0] > 0:
        return best[1], "Using the mmproj whose name matches this model."
    return None, "Several mmproj files sit next to this model. Pick the one that belongs to it."


def check_explicit_mmproj(path, isfile=None):
    """A path the owner typed. Raises VisionError. Does not create or download the file."""
    if not isinstance(path, str) or not path.strip():
        raise VisionError("Choose an mmproj file, or leave the field empty to detect one next to the model.")
    path = path.strip()
    if not path.startswith("/"):
        raise VisionError("The mmproj path must be a full path on a drive you already have.")
    isfile = isfile or os.path.isfile
    if not isfile(path):
        raise VisionError(f"mmproj file not found: {path}. Nothing was downloaded.")
    if not is_mmproj_name(path):
        raise VisionError("The vision projector must be a .gguf file with mmproj in its name. Nothing was downloaded.")
    return os.path.realpath(path)


def resolve_mmproj(model_path, setting, listdir=None, isfile=None):
    """setting: '' or 'auto' detects a sibling, 'off' disables vision, otherwise a full path.

    Returns path, source (auto|file|off|none|ambiguous), note, vision.
    """
    setting = (setting or "").strip()
    lowered = setting.lower()
    if lowered == "off":
        return {"path": None, "source": "off", "note": "Vision is off for this model.", "vision": False}
    if setting and lowered != "auto":
        path = check_explicit_mmproj(setting, isfile=isfile)
        return {"path": path, "source": "file", "note": "Using the mmproj file you chose.", "vision": True}
    path, note = choose_sibling(model_path, list_sibling_projectors(model_path, listdir, isfile))
    if path:
        return {"path": path, "source": "auto", "note": note, "vision": True}
    source = "ambiguous" if note.startswith("Several") else "none"
    return {"path": None, "source": source, "note": note, "vision": False}


def llama_mmproj_args(resolved, help_text):
    """Flags for this llama-server binary. Raises VisionError if a chosen projector cannot be loaded.

    help_text is the output of `llama-server --help`. An empty string means --help failed; an explicit
    projector is then refused, and an auto-detected one is left unloaded so text chat can still start.
    """
    help_text = help_text or ""
    path = resolved.get("path")
    note = resolved.get("note") or ""
    if path and "--mmproj" in help_text:
        return ["--mmproj", path], True, note
    if path and resolved.get("source") == "file":
        raise VisionError(
            "This llama-server build does not support --mmproj, so the projector you chose cannot be loaded. "
            "Nothing was downloaded.")
    if path:
        return [], False, note + " This llama-server did not list --mmproj, so vision stays off."
    if "--no-mmproj" in help_text:
        return ["--no-mmproj"], False, note or NO_VISION
    return [], False, note or NO_VISION


def parse_data_url(url):
    """Return (mime, canonical data URL). Rejects remote addresses and file paths."""
    if not isinstance(url, str):
        raise VisionError("An image must be a data URL (data:image/...;base64,...).")
    url = url.strip()
    if re.match(r"(?i)^https?:", url) or url.startswith("//"):
        raise VisionError("Remote image addresses are refused. Attach the picture itself. Nothing is downloaded.")
    if url.lower().startswith("file:") or url.startswith("/") or url.startswith("./") or url.startswith("../"):
        raise VisionError("Image file paths are refused on the API. Send the picture as a data URL.")
    match = _DATA.match(url)
    if not match:
        raise VisionError("Only PNG, JPEG, WEBP and GIF data URLs are accepted.")
    mime = _MIME.get(match.group(1).lower())
    if not mime:
        raise VisionError("Only PNG, JPEG, WEBP and GIF data URLs are accepted.")
    try:
        raw = base64.b64decode(match.group(2), validate=True)
    except (ValueError, TypeError) as exc:
        raise VisionError("The image data is not valid base64.") from exc
    if not raw:
        raise VisionError("The image is empty.")
    if len(raw) > MAX_IMAGE_BYTES:
        raise VisionError(f"Each image must be at most {MAX_IMAGE_BYTES // (1 << 20)} MiB.")
    return mime, "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")


def content_has_image(content):
    if not isinstance(content, list):
        return False
    return any(isinstance(part, dict) and part.get("type") == "image_url" for part in content)


def messages_have_images(messages):
    if not isinstance(messages, list):
        return False
    return any(isinstance(message, dict) and (
        message.get("images") or content_has_image(message.get("content"))) for message in messages)


def ollama_has_images(body):
    """Ollama puts pictures in `images` on the request or on a message. Both are refused."""
    if not isinstance(body, dict):
        return False
    if body.get("images"):
        return True
    return messages_have_images(body.get("messages") or [])


def sanitize_messages(messages):
    """Rewrite image parts to canonical data URLs. Returns True when any image was present.

    Text-only messages are left unchanged. A list that contains an image is reduced to text and
    image_url parts so a client cannot hide a remote URL in an extra field.
    """
    if messages is None:
        return False
    if not isinstance(messages, list):
        raise VisionError("messages must be a list.")
    found = False
    count = 0
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        if not content_has_image(content):
            for part in content:
                if isinstance(part, dict) and part.get("type") not in (None, "text"):
                    raise VisionError("Unsupported content part. Use text or image_url.")
            continue
        rewritten = []
        for part in content:
            if not isinstance(part, dict):
                raise VisionError("Each content part must be an object.")
            kind = part.get("type")
            if kind == "text":
                if not isinstance(part.get("text"), str):
                    raise VisionError("A text part needs a text string.")
                rewritten.append({"type": "text", "text": part["text"]})
            elif kind == "image_url":
                image = part.get("image_url")
                raw_url = image.get("url") if isinstance(image, dict) else image
                _mime, canon = parse_data_url(raw_url)
                count += 1
                if count > MAX_IMAGES:
                    raise VisionError(f"At most {MAX_IMAGES} images per request.")
                rewritten.append({"type": "image_url", "image_url": {"url": canon}})
                found = True
            else:
                raise VisionError("Only image_url pictures are accepted. Audio, video and other parts are not.")
        message["content"] = rewritten
    return found


def normalize_attachments(images):
    """A list of data URLs from the Control Center or CLI, checked and rewritten."""
    if not images:
        return []
    if not isinstance(images, list):
        raise VisionError("images must be a list of data URLs.")
    if len(images) > MAX_IMAGES:
        raise VisionError(f"At most {MAX_IMAGES} images per message.")
    return [parse_data_url(item)[1] for item in images]


def file_to_data_url(path):
    """Read a picture the owner named on this PC. Does not download."""
    if not isinstance(path, str) or not path:
        raise VisionError("Choose an image file.")
    ext = os.path.splitext(path)[1].lower()
    mime = _EXT.get(ext)
    if not mime:
        raise VisionError("Attach a PNG, JPEG, WEBP or GIF file.")
    if not os.path.isfile(path):
        raise VisionError(f"Image file not found: {path}")
    size = os.path.getsize(path)
    if size <= 0:
        raise VisionError("The image is empty.")
    if size > MAX_IMAGE_BYTES:
        raise VisionError(f"Each image must be at most {MAX_IMAGE_BYTES // (1 << 20)} MiB.")
    with open(path, "rb") as handle:
        raw = handle.read()
    if len(raw) > MAX_IMAGE_BYTES:
        raise VisionError(f"Each image must be at most {MAX_IMAGE_BYTES // (1 << 20)} MiB.")
    return "data:" + mime + ";base64," + base64.b64encode(raw).decode("ascii")


def openai_content(text, images):
    images = images or []
    if not images:
        return text
    parts = []
    if text:
        parts.append({"type": "text", "text": text})
    for url in images:
        parts.append({"type": "image_url", "image_url": {"url": url}})
    return parts


def plain_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(part.get("text") or "" for part in content if isinstance(part, dict) and part.get("type") == "text").strip()
    return ""


def export_body(message):
    text = message.get("content") or ""
    if not isinstance(text, str):
        text = plain_text(text)
    count = len(message.get("images") or [])
    if count:
        label = "1 image not included in this plain-text export" if count == 1 else f"{count} images not included in this plain-text export"
        text = (text + "\n\n" if text else "") + f"[{label}]"
    return text


def runtime_enabled(path):
    """True only when the Control Center recorded that the loaded model was started with an mmproj."""
    try:
        with open(path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        return False
    return bool(isinstance(state, dict) and state.get("running") and state.get("vision"))


def prepare_chat_body(method, raw_path, body, runtime_path):
    """Return the body to forward. Image requests are checked; text requests are left as received."""
    path = (raw_path or "").split("?", 1)[0]
    if method != "POST" or path not in CHAT_PATHS or not body:
        return body
    try:
        obj = json.loads(body)
    except ValueError:
        return body
    if not isinstance(obj, dict) or not isinstance(obj.get("messages"), list):
        return body
    if not sanitize_messages(obj["messages"]):
        return body
    if not runtime_enabled(runtime_path):
        raise VisionError(NO_VISION, "vision_unsupported")
    return json.dumps(obj).encode()
