"""Opt-in versioned fleet health summary (`victorlinux_fleet_health_v1`).

Paired phones may share a bounded health snapshot on `hello` capabilities and
`heartbeat` payloads. Older clients that omit these fields stay valid. Raw logs,
app histories, process lists and any unexpected key are rejected so those stay
on the phone. Cached summaries expire; revocation and opt-out purge them.
"""
from __future__ import annotations

import json
import math
import re
from datetime import datetime, timezone


# Standalone ProtocolError so this module never imports protocol (avoids a cycle).
class ProtocolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code
        self.message = message

HEALTH_SCHEMA = "victorlinux_fleet_health_v1"
HEALTH_VERSION = 1
HEALTH_TTL_S_DEFAULT = 120
MAX_HEALTH_BYTES = 4096
MAX_MODELS = 16
MAX_MODEL_NAME = 128
THERMAL_STATUSES = ("nominal", "warm", "hot", "overheating", "unknown")
HEALTH_SUMMARY_KEYS = frozenset({
    "schema", "version", "sampled_at", "battery_pct", "charging", "thermal_status",
    "available_memory_bytes", "models_available", "queued_work",
})
HEALTH_REPORT_KEYS = frozenset({"health_opt_in", "health_summary"})
ISO_UTC_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]00:00)$"
)
# sampled_at more than this far in the future is rejected (clock skew bound).
MAX_FUTURE_SKEW_S = 60


def parse_sampled_at(value):
    """Return epoch seconds as float. Accepts epoch seconds or ISO-8601 UTC."""
    if isinstance(value, bool) or value is None:
        raise ProtocolError("bad_request", "health_summary.sampled_at must be epoch seconds or ISO-8601 UTC")
    if isinstance(value, (int, float)):
        if not math.isfinite(value) or value < 0:
            raise ProtocolError("bad_request", "health_summary.sampled_at must be a non-negative epoch second")
        # Values that look like milliseconds are refused so sample age stays deterministic.
        if value >= 1e11:
            raise ProtocolError("bad_request", "health_summary.sampled_at must be epoch seconds, not milliseconds")
        return float(value)
    if isinstance(value, str):
        if not ISO_UTC_RE.match(value):
            raise ProtocolError("bad_request", "health_summary.sampled_at must be ISO-8601 UTC")
        text = value[:-1] + "+00:00" if value.endswith("Z") else value
        try:
            dt = datetime.fromisoformat(text)
        except ValueError:
            raise ProtocolError("bad_request", "health_summary.sampled_at is not a valid ISO-8601 UTC timestamp")
        if dt.tzinfo is None:
            raise ProtocolError("bad_request", "health_summary.sampled_at must include a UTC timezone")
        return dt.astimezone(timezone.utc).timestamp()
    raise ProtocolError("bad_request", "health_summary.sampled_at must be epoch seconds or ISO-8601 UTC")


def _require_number_0_100(value, key):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProtocolError("bad_request", f"health_summary.{key} must be a number from 0 to 100")
    if not 0 <= value <= 100:
        raise ProtocolError("bad_request", f"health_summary.{key} must be a number from 0 to 100")
    return value


def _require_nonneg_int(value, key):
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise ProtocolError("bad_request", f"health_summary.{key} must be a non-negative integer")
    return value


def validate_health_summary(summary, now_s=None):
    """Strictly validate a versioned health summary. Returns the same object."""
    if not isinstance(summary, dict):
        raise ProtocolError("bad_request", "health_summary must be an object")
    extra = set(summary) - HEALTH_SUMMARY_KEYS
    if extra:
        raise ProtocolError("bad_request", f"health_summary has unexpected keys: {sorted(extra)}")
    missing = HEALTH_SUMMARY_KEYS - set(summary)
    if missing:
        raise ProtocolError("bad_request", f"health_summary missing fields: {sorted(missing)}")
    if summary.get("schema") != HEALTH_SCHEMA:
        raise ProtocolError("bad_request", f"health_summary.schema must be {HEALTH_SCHEMA}")
    if summary.get("version") != HEALTH_VERSION or isinstance(summary.get("version"), bool):
        raise ProtocolError("bad_request", "health_summary.version must be 1")
    sampled = parse_sampled_at(summary["sampled_at"])
    if now_s is not None and sampled - now_s > MAX_FUTURE_SKEW_S:
        raise ProtocolError("bad_request", "health_summary.sampled_at is too far in the future")
    _require_number_0_100(summary["battery_pct"], "battery_pct")
    if not isinstance(summary["charging"], bool):
        raise ProtocolError("bad_request", "health_summary.charging must be boolean")
    if summary["thermal_status"] not in THERMAL_STATUSES:
        raise ProtocolError("bad_request", "health_summary.thermal_status invalid")
    _require_nonneg_int(summary["available_memory_bytes"], "available_memory_bytes")
    models = summary["models_available"]
    if not isinstance(models, list) or len(models) > MAX_MODELS:
        raise ProtocolError("too_large" if isinstance(models, list) else "bad_request",
                            f"health_summary.models_available must be a list of at most {MAX_MODELS} names")
    for name in models:
        if not isinstance(name, str) or not 1 <= len(name) <= MAX_MODEL_NAME:
            raise ProtocolError("bad_request", "health_summary.models_available entries must be strings of 1..128 chars")
    _require_nonneg_int(summary["queued_work"], "queued_work")
    encoded = json.dumps(summary, separators=(",", ":"), ensure_ascii=True)
    if len(encoded) > MAX_HEALTH_BYTES:
        raise ProtocolError("too_large", "health_summary payload too large")
    return summary


def validate_health_fields(container, now_s=None):
    """Validate optional health_opt_in / health_summary on a hello capabilities or heartbeat payload.

    Missing fields are allowed (older clients). Explicit opt-out is health_opt_in false
    or health_summary null. A present summary must be a valid v1 object.
    """
    if not isinstance(container, dict):
        return
    if "health_opt_in" in container and not isinstance(container["health_opt_in"], bool):
        raise ProtocolError("bad_request", "health_opt_in must be boolean")
    if "health_summary" not in container:
        return
    summary = container["health_summary"]
    if summary is None:
        if container.get("health_opt_in") is True:
            raise ProtocolError("bad_request", "health_opt_in true cannot be combined with health_summary null")
        return
    if container.get("health_opt_in") is False:
        raise ProtocolError("bad_request", "health_opt_in false cannot include a health_summary")
    validate_health_summary(summary, now_s=now_s)


def health_opted_in(container):
    """True when the report explicitly opts in or carries a valid versioned summary."""
    if not isinstance(container, dict):
        return False
    if container.get("health_opt_in") is True:
        return True
    summary = container.get("health_summary")
    return isinstance(summary, dict) and summary.get("schema") == HEALTH_SCHEMA and summary.get("version") == HEALTH_VERSION


def health_opted_out(container):
    if not isinstance(container, dict):
        return False
    if container.get("health_opt_in") is False:
        return True
    return "health_summary" in container and container["health_summary"] is None


def apply_health_report(store, device_id, container, now_ms):
    """Update cached health for one paired device from a validated hello/heartbeat report.

    Older clients that omit health fields leave the cache unchanged. Opt-out and a
    null summary purge immediately. A valid summary is cached and marks the device opted in.
    """
    if health_opted_out(container):
        store.purge_device_health(device_id, opt_in=False)
        return
    summary = container.get("health_summary") if isinstance(container, dict) else None
    if isinstance(summary, dict):
        store.cache_device_health(device_id, summary, now_ms, opt_in=True)
        return
    if isinstance(container, dict) and container.get("health_opt_in") is True:
        store.set_device_health_opt_in(device_id, True)


def sample_age_seconds(summary, now_s):
    if not isinstance(summary, dict) or "sampled_at" not in summary:
        return None
    try:
        sampled = parse_sampled_at(summary["sampled_at"])
    except ProtocolError:
        return None
    return max(0.0, float(now_s) - sampled)


def health_freshness(summary, cached_ms, now_ms, ttl_s):
    """Return (age_seconds, stale). Age uses sampled_at; cache receive time also expires."""
    now_s = now_ms / 1000.0
    age = sample_age_seconds(summary, now_s)
    ttl = float(ttl_s)
    stale = False
    if age is None:
        stale = True
        age = None if cached_ms is None else max(0.0, (now_ms - cached_ms) / 1000.0)
    elif age > ttl:
        stale = True
    if cached_ms is not None and (now_ms - cached_ms) / 1000.0 > ttl:
        stale = True
        if age is None:
            age = max(0.0, (now_ms - cached_ms) / 1000.0)
    return age, stale
