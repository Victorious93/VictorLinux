"""VictorRoute owner preview. Only metadata crosses the local admin socket.

The preview ranks owner-supplied benchmarks. It never starts jobs, never sends
or races prompts, and never makes network calls. Activation stays a separate
owner-controlled step.
"""
import json
import re
from fractions import Fraction

from .model_link import ALIAS_RE
from .protocol import ID_RE, ProtocolError
from .vos_resources import placement_key


REQUIRED_SPEC = frozenset({"app", "task", "candidates"})
OPTIONAL_SPEC = frozenset({
    "max_sample_age_s", "privacy", "allowed_devices", "pin_device", "pin_model",
    "complexity", "require_vram", "now_ms", "min_battery",
})
REQUIRED_CANDIDATE = frozenset({
    "device", "model_id", "passed", "total", "p95_ms", "estimated_bytes",
})
OPTIONAL_CANDIDATE = frozenset({
    "sample_age_s", "sampled_at_ms", "ttft_ms", "first_token_ms",
    "estimated_vram_bytes", "complexity", "cloud", "evidence",
})
# Optional per-candidate measurement evidence (plan: reviewed import of task-level summaries). When a candidate
# carries it, all six fields must be present and well formed; it is shown in the details and never changes ranking.
EVIDENCE_TEXT = frozenset({"model_revision", "runtime", "quantization", "worker_class", "method"})
EVIDENCE_KEYS = EVIDENCE_TEXT | {"context"}
EVIDENCE_TEXT_RE = re.compile(r"[A-Za-z0-9._:+@=,()-](?:[A-Za-z0-9._:+@=,() -]{0,78}[A-Za-z0-9._:+@=,()-])?")
EVIDENCE_MAX_CONTEXT = 10_000_000
PRIVACY_MODES = frozenset({"fleet", "private", "local-only", "local_only"})
PRIVATE_PRIVACY = frozenset({"private", "local-only", "local_only"})
DEFAULT_MAX_SAMPLE_AGE_S = 86400
LOW_BATTERY_DISCHARGE = 20
THROTTLED_THERMAL = frozenset({"moderate", "severe", "critical", "emergency", "shutdown"})
BLOCKED_THERMAL = frozenset({"severe", "critical", "emergency", "shutdown"})
INT_MAX = 2**63 - 1


def _require(ok, message):
    if not ok:
        raise ProtocolError("bad_request", message)


def _name(value, pattern=ID_RE):
    return isinstance(value, str) and pattern.fullmatch(value)


def _positive_int(value, allow_zero=False):
    if type(value) is not int:
        return False
    if allow_zero:
        return 0 <= value <= INT_MAX
    return 0 < value <= INT_MAX


def _now_ms(coord, spec):
    if "now_ms" in spec:
        return spec["now_ms"]
    return coord.now()


def _validate_optional_spec(spec):
    if "now_ms" in spec:
        _require(_positive_int(spec["now_ms"], allow_zero=True), "invalid now_ms")
    if "max_sample_age_s" in spec:
        _require(_positive_int(spec["max_sample_age_s"]), "invalid max_sample_age_s")
    if "require_vram" in spec:
        _require(type(spec["require_vram"]) is bool, "invalid require_vram")
    if "complexity" in spec:
        _complexity(spec["complexity"], "complexity")
    if "min_battery" in spec:
        _require(type(spec["min_battery"]) is int and 0 <= spec["min_battery"] <= 100, "invalid min_battery")
    _privacy_mode(spec)
    _allowed_devices(spec)
    _optional_pin(spec, "pin_device")
    _optional_pin(spec, "pin_model", ALIAS_RE)


def _privacy_mode(spec):
    mode = spec.get("privacy", "fleet")
    _require(mode in PRIVACY_MODES, "invalid privacy policy")
    return "local-only" if mode == "local_only" else mode


def _allowed_devices(spec):
    if "allowed_devices" not in spec:
        return None
    rows = spec["allowed_devices"]
    _require(isinstance(rows, list) and len(rows) <= 64, "invalid allowed_devices")
    seen = set()
    for device in rows:
        _require(_name(device) and device not in seen, "invalid allowed_devices")
        seen.add(device)
    return seen


def _optional_pin(spec, key, pattern=ID_RE):
    if key not in spec or spec[key] is None:
        return None
    _require(_name(spec[key], pattern), "invalid %s" % key)
    return spec[key]


def _complexity(value, field):
    _require(type(value) is int and 1 <= value <= 5, "invalid %s" % field)
    return value


def _ttft_ms(row):
    values = []
    for key in ("ttft_ms", "first_token_ms"):
        if key in row:
            _require(_positive_int(row[key]), "invalid first-token latency")
            values.append(row[key])
    if not values:
        return None
    _require(len(set(values)) == 1, "ttft_ms and first_token_ms disagree")
    return values[0]


def _sample_age_s(row, now_ms):
    age = None
    if "sample_age_s" in row:
        _require(_positive_int(row["sample_age_s"], allow_zero=True), "invalid sample age")
        age = row["sample_age_s"]
    if "sampled_at_ms" in row:
        _require(_positive_int(row["sampled_at_ms"], allow_zero=True), "invalid sampled_at_ms")
        derived = max(0, (now_ms - row["sampled_at_ms"]) // 1000)
        _require(age is None or age == derived, "sample_age_s and sampled_at_ms disagree")
        age = derived
    return age


def _evidence(row):
    """The validated evidence object of a candidate, or None when it supplied none (routing is unchanged then)."""
    if "evidence" not in row:
        return None
    ev = row["evidence"]
    _require(isinstance(ev, dict) and set(ev) == EVIDENCE_KEYS, "invalid candidate evidence")
    for key in EVIDENCE_TEXT:
        _require(isinstance(ev[key], str) and EVIDENCE_TEXT_RE.fullmatch(ev[key]), "invalid candidate evidence")
    _require(_positive_int(ev["context"]) and ev["context"] <= EVIDENCE_MAX_CONTEXT, "invalid candidate evidence")
    return {key: ev[key] for key in sorted(EVIDENCE_KEYS)}


def _parse_candidate(row, seen):
    _require(isinstance(row, dict), "invalid candidate fields")
    keys = set(row)
    _require(REQUIRED_CANDIDATE <= keys <= (REQUIRED_CANDIDATE | OPTIONAL_CANDIDATE),
             "invalid candidate fields")
    device, model = row["device"], row["model_id"]
    _require(_name(device) and _name(model, ALIAS_RE), "invalid device or model")
    _require((device, model) not in seen, "duplicate candidate")
    seen.add((device, model))
    _require(all(_positive_int(row[k]) for k in ("total", "p95_ms", "estimated_bytes")),
             "invalid benchmark")
    passed, total = row["passed"], row["total"]
    _require(type(passed) is int and 0 <= passed <= total, "invalid pass count")
    if "estimated_vram_bytes" in row:
        _require(_positive_int(row["estimated_vram_bytes"]), "invalid estimated VRAM")
    if "complexity" in row:
        _complexity(row["complexity"], "candidate complexity")
    if "cloud" in row:
        _require(type(row["cloud"]) is bool, "invalid cloud flag")
    _ttft_ms(row)
    _evidence(row)
    return device, model, passed, total


def _device_maps(device):
    caps = json.loads(device["caps_json"] or "{}")
    state = json.loads(device["device_state_json"] or "{}")
    vos = caps.get("vos_resources") or {}
    health = None
    raw = device["health_summary_json"] if "health_summary_json" in device.keys() else None
    if raw:
        try:
            health = json.loads(raw)
        except (TypeError, ValueError):
            health = None
    return caps, state, vos, health if isinstance(health, dict) else None


def _availability(coord, device):
    if device is None:
        return dict(available=False, online=False, paused=False, enabled=False, reason="device not paired")
    online = coord.online(device)
    paused = bool(device["paused"])
    enabled = bool(device["enabled"])
    available = bool(enabled and not paused and online)
    reason = None
    if not enabled or paused:
        reason = "device disabled or paused"
    elif not online:
        reason = "device offline"
    return dict(available=available, online=online, paused=paused, enabled=enabled, reason=reason)


def _thermal_readings(state, vos, health):
    readings = []
    for source in (vos.get("thermal"), state.get("thermal")):
        if isinstance(source, str) and source:
            readings.append(source)
    if health and isinstance(health.get("thermal_status"), str):
        readings.append(health["thermal_status"])
    return readings


def _thermal_state(state, vos, health):
    readings = _thermal_readings(state, vos, health)
    return readings[0] if readings else None


def _battery_state(state, vos, health):
    percent = state.get("battery_percent")
    charging = state.get("charging")
    if percent is None and isinstance(vos.get("battery_percent"), int):
        percent = vos.get("battery_percent")
    if charging is None and isinstance(vos.get("charging"), bool):
        charging = vos.get("charging")
    if percent is None and health and isinstance(health.get("battery_pct"), int):
        percent = health.get("battery_pct")
    if charging is None and health and isinstance(health.get("charging"), bool):
        charging = health.get("charging")
    return percent, charging


def _vram_budget(caps, vos):
    for source in (vos, caps):
        for key in ("vram_available_bytes", "vram_budget_bytes", "vram_free_bytes"):
            value = source.get(key)
            if type(value) is int and value >= 0:
                return value
    return None


def _max_complexity(row, caps, vos):
    for value in (row.get("complexity"), vos.get("max_complexity"), caps.get("max_complexity")):
        if type(value) is int and 1 <= value <= 5:
            return value
    return None


def _legacy_reason(coord, device, model, row, job):
    if device is None:
        return "device not paired", {}, {}, {}, None
    caps, state, vos, health = _device_maps(device)
    op = caps.get("operations", {}).get("inference.run", {})
    ok, reason = coord._eligible(device, job)
    if ok and op.get("model_id") != model:
        reason = "worker has not advertised this model"
    elif ok and vos.get("ai_budget_bytes") is None:
        reason = "unknown AI memory budget"
    elif ok and row["passed"] * 10 < row["total"] * 9:
        reason = "below 90% pass rate"
    return reason, caps, state, vos, health


def _constraint_reason(coord, spec, row, device, caps, state, vos, health, now_ms, allowed, privacy):
    sample_age = _sample_age_s(row, now_ms)
    max_age = spec.get("max_sample_age_s", DEFAULT_MAX_SAMPLE_AGE_S)
    if sample_age is not None and sample_age > max_age:
        return "benchmark sample is stale (%ss exceeds %ss max age)" % (sample_age, max_age)

    if row.get("cloud") is True:
        return "cloud fallback is not allowed"

    if privacy in PRIVATE_PRIVACY:
        if allowed is None:
            return "privacy policy requires an explicit local peer list"
        if row["device"] not in allowed:
            return "privacy policy disallows this peer"

    if allowed is not None and privacy not in PRIVATE_PRIVACY and row["device"] not in allowed:
        return "privacy policy disallows this peer"

    need_vram = spec.get("require_vram") is True or "estimated_vram_bytes" in row
    if need_vram:
        budget = _vram_budget(caps, vos)
        if budget is None:
            return "unknown VRAM budget"
        need = row.get("estimated_vram_bytes")
        if need is not None and budget < need:
            return "insufficient VRAM"

    for thermal in _thermal_readings(state, vos, health):
        if thermal == "overheating":
            return "thermal status overheating"
        if thermal in THROTTLED_THERMAL and thermal not in BLOCKED_THERMAL:
            return "worker is thermally throttled (%s)" % thermal

    percent, charging = _battery_state(state, vos, health)
    floor = LOW_BATTERY_DISCHARGE
    if "min_battery" in spec:
        floor = max(floor, spec["min_battery"])
    if percent is not None and charging is False and percent < floor:
        return "low battery while discharging"

    if "complexity" in spec:
        needed = spec["complexity"]
        supported = _max_complexity(row, caps, vos)
        if supported is None:
            return "unknown task complexity support"
        if supported < needed:
            return "task complexity exceeds worker capability"

    pin_device = _optional_pin(spec, "pin_device")
    pin_model = _optional_pin(spec, "pin_model", ALIAS_RE)
    if pin_device and row["device"] != pin_device:
        return "pinned to another worker"
    if pin_model and row["model_id"] != pin_model:
        return "pinned to another model"
    return ""


def _pin_status(coord, spec, devices, details):
    pin_device = _optional_pin(spec, "pin_device")
    pin_model = _optional_pin(spec, "pin_model", ALIAS_RE)
    if not pin_device and not pin_model:
        return None
    matches = [item for item in details
               if (pin_device is None or item["device"] == pin_device)
               and (pin_model is None or item["model_id"] == pin_model)]
    if pin_device and pin_device not in devices:
        reason = "pinned worker is disconnected or not paired"
    elif not matches:
        reason = "pinned model or worker is missing from the candidate list"
    elif any(item["eligible"] for item in matches):
        reason = None
    else:
        reasons = [item["reason"] for item in matches if item["reason"]]
        if pin_device and devices.get(pin_device) is not None and not coord.online(devices[pin_device]):
            reason = "pinned worker is disconnected"
        elif reasons:
            reason = "pinned model or worker is ineligible: %s" % reasons[0]
        else:
            reason = "pinned model or worker is ineligible"
    return dict(device=pin_device, model_id=pin_model, satisfied=reason is None, reason=reason)


def _detail(row, device_row, coord, now_ms, reason, eligible):
    availability = _availability(coord, device_row)
    caps = state = vos = health = None
    if device_row is not None:
        caps, state, vos, health = _device_maps(device_row)
    percent, charging = _battery_state(state or {}, vos or {}, health)
    return dict(
        device=row["device"],
        model_id=row["model_id"],
        eligible=eligible,
        reason=reason or None,
        available=availability["available"],
        availability=availability,
        sample_age_s=_sample_age_s(row, now_ms),
        ttft_ms=_ttft_ms(row),
        first_token_ms=_ttft_ms(row),
        p95_ms=row["p95_ms"],
        passed=row["passed"],
        total=row["total"],
        thermal=_thermal_state(state or {}, vos or {}, health),
        battery_percent=percent,
        charging=charging,
        ai_budget_bytes=(vos or {}).get("ai_budget_bytes"),
        vram_budget_bytes=_vram_budget(caps or {}, vos or {}),
        evidence=_evidence(row),
    )


def preview(coord, spec):
    """Rank owner-supplied benchmarks for one app/task without creating jobs."""
    _require(isinstance(spec, dict), "expected app, task and candidates")
    keys = set(spec)
    _require(REQUIRED_SPEC <= keys <= (REQUIRED_SPEC | OPTIONAL_SPEC),
             "expected app, task and candidates")
    _require(_name(spec["app"]) and _name(spec["task"]), "invalid app or task")
    rows = spec["candidates"]
    _require(isinstance(rows, list) and 1 <= len(rows) <= 64, "expected 1-64 candidates")
    _validate_optional_spec(spec)
    privacy = _privacy_mode(spec)
    allowed = _allowed_devices(spec)
    now_ms = _now_ms(coord, spec)
    devices = {d["id"]: d for d in coord._devices()}
    seen, ranked, rejected, details = set(), [], [], []
    for row in rows:
        device, model, passed, total = _parse_candidate(row, seen)
        d = devices.get(device)
        args = {"model_id": model, "estimated_bytes": row["estimated_bytes"]}
        job = dict(op="inference.run", args_json=json.dumps(args), device_pin=device,
                   requires_root=False, min_battery=0, min_free_bytes=0, ui_exclusive=False)
        reason, caps, state, vos, health = _legacy_reason(coord, d, model, row, job)
        if not reason and d is not None:
            reason = _constraint_reason(coord, spec, row, d, caps, state, vos, health,
                                        now_ms, allowed, privacy)
        details.append(_detail(row, d, coord, now_ms, reason, not reason))
        if reason:
            rejected.append(dict(device=device, model_id=model, reason=reason))
            continue
        load = placement_key(vos, len(coord._active_attempts(device)))
        ranked.append(((-Fraction(passed, total), row["p95_ms"], load, device, model), row))
    ordered = [row for _, row in sorted(ranked)]
    pin = _pin_status(coord, spec, devices, details)
    selected = ordered[0] if ordered else None
    if pin is not None and not pin["satisfied"]:
        selected = None
    return dict(preview_only=True, app=spec["app"], task=spec["task"],
                selected=selected, eligible=ordered, rejected=rejected,
                details=details, pin=pin, dispatch=False, activation="owner-controlled",
                cloud_fallback=False)


def _placement_eligible(coord, device, model, estimated_bytes):
    if device is None:
        return False, "device not paired", {}
    caps = json.loads(device["caps_json"] or "{}")
    op = caps.get("operations", {}).get("inference.run", {})
    vos = caps.get("vos_resources") or {}
    args = {"model_id": model, "estimated_bytes": estimated_bytes}
    job = dict(op="inference.run", args_json=json.dumps(args), device_pin=device["id"],
               requires_root=False, min_battery=0, min_free_bytes=0, ui_exclusive=False)
    ok, reason = coord._eligible(device, job)
    if ok and "model_id" in op and op.get("model_id") != model:
        return False, "worker offers a different model", vos
    if not ok:
        return False, reason, vos
    return True, "", vos


def baseline_placement(coord, spec):
    """Current scheduler-style placement: eligibility and load, not VictorRoute quality."""
    _require(isinstance(spec, dict) and REQUIRED_SPEC <= set(spec),
             "expected app, task and candidates")
    rows = spec["candidates"]
    _require(isinstance(rows, list) and 1 <= len(rows) <= 64, "expected 1-64 candidates")
    devices = {d["id"]: d for d in coord._devices()}
    ranked = []
    for row in rows:
        _require(isinstance(row, dict) and REQUIRED_CANDIDATE <= set(row), "invalid candidate fields")
        device, model = row["device"], row["model_id"]
        ok, _, vos = _placement_eligible(coord, devices.get(device), model, row["estimated_bytes"])
        if not ok:
            continue
        load = placement_key(vos, len(coord._active_attempts(device)))
        ranked.append(((load, device, model), row))
    ordered = [row for _, row in sorted(ranked)]
    return dict(selected=ordered[0] if ordered else None, eligible=ordered)


def _metrics(row):
    if row is None:
        return dict(device=None, model_id=None, quality=None, latency_ms=None,
                    failure_rate=1.0, below_pass_floor=True)
    quality = row["passed"] / row["total"]
    return dict(device=row["device"], model_id=row["model_id"], quality=quality,
                latency_ms=row["p95_ms"], failure_rate=1.0 - quality,
                below_pass_floor=row["passed"] * 10 < row["total"] * 9)


def compare_scenario(coord, name, spec):
    """Compare one fixed-task VictorRoute preview with current placement."""
    routed = preview(coord, spec)
    baseline = baseline_placement(coord, spec)
    return dict(
        name=name,
        preview_only=True,
        dispatch=False,
        victorroute=_metrics(routed["selected"]),
        baseline=_metrics(baseline["selected"]),
        victorroute_selected=None if routed["selected"] is None else dict(
            device=routed["selected"]["device"], model_id=routed["selected"]["model_id"]),
        baseline_selected=None if baseline["selected"] is None else dict(
            device=baseline["selected"]["device"], model_id=baseline["selected"]["model_id"]),
        rejected=routed["rejected"],
        pin=routed["pin"],
    )


def compare_scenarios(coord, scenarios):
    """Deterministic comparison report for fixed synthetic tasks. Never starts jobs."""
    _require(isinstance(scenarios, list) and scenarios, "expected comparison scenarios")
    reports = []
    for item in scenarios:
        _require(isinstance(item, dict) and set(item) == {"name", "spec"}, "invalid scenario")
        _require(isinstance(item["name"], str) and item["name"], "invalid scenario name")
        reports.append(compare_scenario(coord, item["name"], item["spec"]))
    return dict(preview_only=True, dispatch=False, activation="owner-controlled",
                cloud_fallback=False, scenarios=reports)
