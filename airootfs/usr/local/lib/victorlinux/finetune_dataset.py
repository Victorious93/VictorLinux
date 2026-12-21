"""Validate and prepare owner-local JSONL datasets for small-LLM LoRA/QLoRA training.

Standard library only. Nothing is downloaded. Secret and credential lint is fail-closed:
a matching record is rejected and the secret value is never echoed.
"""
import json
import math
import os
import re
import statistics

MAX_FILE_BYTES = 64 * 1024 * 1024
MAX_LINE_BYTES = 1024 * 1024
MAX_RECORDS = 200_000
MAX_TEXT = 200_000
FORMATS = ("chat", "instruction", "tool_call")
ROLES = frozenset({"system", "user", "assistant", "tool"})

# Values are never included in reports. Patterns are conservative and fail closed.
SECRET_PATTERNS = (
    ("private_key", re.compile(r"-----BEGIN (?:RSA |OPENSSH |EC |DSA |ENCRYPTED )?PRIVATE KEY-----")),
    ("openai_api_key", re.compile(r"\bsk-(?:proj-|ant-)?[A-Za-z0-9_\-]{20,}\b")),
    ("github_token", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}\b")),
    ("github_pat", re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b")),
    ("aws_access_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{20,}\b")),
    ("bearer_token", re.compile(r"(?i)\bBearer\s+[A-Za-z0-9\-._~+/]{16,}=*")),
    ("password_assignment", re.compile(
        r"(?i)\b(?:password|passwd|pwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*['\"]?[^\s'\"]{8,}"
    )),
)


class DatasetError(ValueError):
    """Dataset cannot be used for training."""


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def estimate_tokens(text):
    """Character-based token estimate (no tokenizer download)."""
    n = len(text or "")
    return 0 if n == 0 else max(1, (n + 3) // 4)


def _percentile(sorted_vals, p):
    if not sorted_vals:
        return 0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * p
    lo, hi = math.floor(k), math.ceil(k)
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] * (hi - k) + sorted_vals[hi] * (k - lo)


def length_stats(values):
    nums = sorted(int(v) for v in values)
    if not nums:
        return {"count": 0, "min": 0, "median": 0, "p95": 0, "max": 0}
    return {
        "count": len(nums),
        "min": nums[0],
        "median": int(round(statistics.median(nums))),
        "p95": int(round(_percentile(nums, 0.95))),
        "max": nums[-1],
    }


def find_secrets(text):
    found = []
    blob = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
    for kind, pat in SECRET_PATTERNS:
        if pat.search(blob):
            found.append(kind)
    return found


def _walk_strings(obj, out):
    if isinstance(obj, str):
        out.append(obj)
    elif isinstance(obj, dict):
        for v in obj.values():
            _walk_strings(v, out)
    elif isinstance(obj, list):
        for v in obj:
            _walk_strings(v, out)


def _require_str(value, field, allow_empty=False):
    if not isinstance(value, str):
        raise ValueError(f"{field} must be a string")
    if not allow_empty and not value.strip():
        raise ValueError(f"{field} must be a non-empty string")
    if len(value) > MAX_TEXT:
        raise ValueError(f"{field} exceeds {MAX_TEXT} characters")
    return value


def _message_text(msg):
    if not isinstance(msg, dict):
        raise ValueError("each message must be an object")
    role = msg.get("role")
    if role not in ROLES:
        raise ValueError("message role must be system, user, assistant, or tool")
    content = msg.get("content", "")
    if content is None:
        content = ""
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            else:
                raise ValueError("message content parts must be strings or text objects")
        content = "".join(parts)
    if not isinstance(content, str):
        raise ValueError("message content must be a string")
    if len(content) > MAX_TEXT:
        raise ValueError("message content is too long")
    extra = []
    if "tool_calls" in msg:
        extra.append(json.dumps(msg["tool_calls"], ensure_ascii=False))
    return role, content, extra


def detect_format(row):
    if not isinstance(row, dict):
        raise ValueError("record must be a JSON object")
    keys = set(row)
    has_messages = "messages" in keys
    has_instruction = "instruction" in keys and "output" in keys
    has_tools = "tools" in keys or "tool_calls" in keys
    if has_messages and has_tools:
        return "tool_call"
    if has_messages:
        if has_instruction:
            raise ValueError("record mixes chat messages with instruction fields")
        return "chat"
    if has_instruction:
        return "instruction"
    raise ValueError("record is not chat, instruction, or tool-call JSONL")


def _validate_chat(row, require_tools=False):
    messages = row.get("messages")
    if not isinstance(messages, list) or not messages:
        raise ValueError("messages must be a non-empty array")
    texts = []
    saw_user = saw_assistant = False
    for msg in messages:
        role, content, extra = _message_text(msg)
        texts.append(content)
        texts.extend(extra)
        if role == "user":
            saw_user = True
        if role == "assistant":
            saw_assistant = True
        if role == "tool" and not (msg.get("tool_call_id") or msg.get("name")):
            raise ValueError("tool messages need tool_call_id or name")
    if require_tools:
        tools = row.get("tools")
        tool_calls = row.get("tool_calls")
        msg_calls = any(isinstance(m, dict) and m.get("tool_calls") for m in messages)
        if tools is None and tool_calls is None and not msg_calls:
            raise ValueError("tool-call records need tools, tool_calls, or message tool_calls")
        if tools is not None:
            if not isinstance(tools, list) or not tools:
                raise ValueError("tools must be a non-empty array")
            texts.append(json.dumps(tools, ensure_ascii=False))
        if tool_calls is not None:
            if not isinstance(tool_calls, list):
                raise ValueError("tool_calls must be an array")
            texts.append(json.dumps(tool_calls, ensure_ascii=False))
    elif not (saw_user and saw_assistant):
        raise ValueError("chat records need at least one user and one assistant message")
    return texts


def _validate_instruction(row):
    instruction = _require_str(row.get("instruction"), "instruction")
    output = _require_str(row.get("output"), "output")
    inp = row.get("input", "")
    if inp is None:
        inp = ""
    inp = _require_str(inp, "input", allow_empty=True)
    return [instruction, inp, output]


def validate_record(row):
    fmt = detect_format(row)
    if fmt == "chat":
        texts = _validate_chat(row, require_tools=False)
    elif fmt == "tool_call":
        texts = _validate_chat(row, require_tools=True)
    else:
        texts = _validate_instruction(row)
    blob = "\n".join(texts)
    strings = []
    _walk_strings(row, strings)
    secrets = find_secrets("\n".join(strings))
    chars = len(blob)
    return {
        "format": fmt,
        "chars": chars,
        "tokens_est": estimate_tokens(blob),
        "secrets": secrets,
        "normalized": normalize_record(row, fmt),
    }


def normalize_record(row, fmt=None):
    fmt = fmt or detect_format(row)
    if fmt == "instruction":
        user = row["instruction"]
        inp = row.get("input") or ""
        if inp:
            user = user.rstrip() + "\n" + inp
        return {
            "messages": [
                {"role": "user", "content": user},
                {"role": "assistant", "content": row["output"]},
            ]
        }
    out = {"messages": row["messages"]}
    if fmt == "tool_call":
        if "tools" in row:
            out["tools"] = row["tools"]
        if "tool_calls" in row:
            out["tool_calls"] = row["tool_calls"]
    return out


def _read_lines(path):
    try:
        size = os.path.getsize(path)
    except OSError as e:
        raise DatasetError(f"Cannot read dataset: {e}") from e
    if size > MAX_FILE_BYTES:
        raise DatasetError(f"Dataset is larger than {MAX_FILE_BYTES} bytes")
    with open(path, "rb") as f:
        raw = f.read(MAX_FILE_BYTES + 1)
    if len(raw) > MAX_FILE_BYTES:
        raise DatasetError(f"Dataset is larger than {MAX_FILE_BYTES} bytes")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as e:
        raise DatasetError("Dataset must be UTF-8 JSONL") from e
    return text.splitlines()


def validate_jsonl(path, prepare_path=None, fail_on_secrets=True):
    """Validate a JSONL file. Returns a report. Raises DatasetError when fail-closed checks fail."""
    lines = _read_lines(path)
    records = []
    malformed = []
    secret_hits = []
    formats = []
    char_lens, tok_lens = [], []
    blank = 0
    for i, line in enumerate(lines, 1):
        if not line.strip():
            blank += 1
            continue
        encoded = line.encode("utf-8")
        if len(encoded) > MAX_LINE_BYTES:
            malformed.append({"line": i, "error": "line exceeds size limit"})
            continue
        try:
            row = json.loads(line, object_pairs_hook=_unique)
            info = validate_record(row)
        except (ValueError, json.JSONDecodeError, RecursionError) as e:
            malformed.append({"line": i, "error": str(e)})
            continue
        if info["secrets"]:
            secret_hits.append({"line": i, "kinds": info["secrets"]})
            if fail_on_secrets:
                continue
        records.append(info)
        formats.append(info["format"])
        char_lens.append(info["chars"])
        tok_lens.append(info["tokens_est"])
        if len(records) + len(malformed) > MAX_RECORDS:
            raise DatasetError(f"Dataset exceeds {MAX_RECORDS} records")

    detected = None
    mixed = False
    if formats:
        uniq = sorted(set(formats))
        if len(uniq) == 1:
            detected = uniq[0]
        else:
            mixed = True
            detected = "mixed"

    report = {
        "path": os.path.abspath(path),
        "ok": False,
        "format": detected,
        "records": len(records) if not fail_on_secrets else len(records),
        "blank_lines": blank,
        "malformed": malformed,
        "secrets": secret_hits,
        "chars": length_stats(char_lens),
        "tokens_est": length_stats(tok_lens),
        "token_note": "Token counts are a character-based estimate (chars/4); no tokenizer is downloaded.",
        "prepared": None,
    }
    # records currently includes secret rows when fail_on_secrets skipped them via continue;
    # recount accepted rows:
    accepted = len(char_lens)
    report["records"] = accepted

    errors = []
    if malformed:
        errors.append(f"{len(malformed)} malformed line(s)")
    if secret_hits and fail_on_secrets:
        errors.append(f"{len(secret_hits)} line(s) contain secrets or credentials")
    if mixed:
        errors.append("mixed dataset formats in one file")
    if accepted == 0:
        errors.append("no valid records")
    if errors:
        report["ok"] = False
        report["errors"] = errors
        raise DatasetError("; ".join(errors) + _detail(malformed, secret_hits))

    if prepare_path:
        _write_normalized(prepare_path, records)
        report["prepared"] = os.path.abspath(prepare_path)
    report["ok"] = True
    return report


def _detail(malformed, secret_hits):
    bits = []
    if malformed:
        bits.append(" malformed: " + ", ".join(f"line {m['line']}: {m['error']}" for m in malformed[:8]))
    if secret_hits:
        bits.append(" secrets: " + ", ".join(
            f"line {s['line']} ({', '.join(s['kinds'])})" for s in secret_hits[:8]
        ))
    return "".join(bits)


def _write_normalized(path, records):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = f"{path}.tmp{os.getpid()}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            for rec in records:
                f.write(json.dumps(rec["normalized"], ensure_ascii=False, sort_keys=True) + "\n")
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
