"""Control Center > Linked devices (Model Link). Owner-only: inherits the 127.0.0.1 listener and session token.

Lists phones that use this PC's models through the gateway, and fleet devices whose inference.run
jobs carry a model allowlist. Gateway policy lives next to the device's API key in secrets.json; the
gateway re-reads that file on change. Fleet policy is stored by the coordinator and changed through
`victor-fleet model-link`, the same admin socket the Fleet tab uses.
"""
import os
import re

import apikeys
import modellink
import victorcommon as tc

FLEET_ID = re.compile(r"^[A-Za-z0-9._:-]{1,96}$")


def _loaded(app):
    try:
        if app.llm.running():
            return os.path.basename((app.llm_info or {}).get("model") or "")
    except AttributeError:
        pass
    return ""


def _fleet_view(app):
    fleet = getattr(app, "fleet", None)
    if not callable(fleet):
        return [], None
    try:
        got = fleet(["model-link", "list"], timeout=20)
    except Exception as exc:  # noqa: BLE001 - a down coordinator must not blank this page
        return [], "Fleet coordinator could not be read (%s)." % type(exc).__name__
    if isinstance(got, list):
        return got, None
    if isinstance(got, dict) and got.get("error"):
        msg = str(got["error"])
        if "not running" in msg.lower():
            msg = "The fleet coordinator is not running, so fleet model-link policies are hidden. Start it on the Fleet tab."
        return [], msg[:300]
    return [], None


def _cli_models(models):
    if models == "*":
        return "*"
    if models == [] or models == "none":
        return "none"
    if not isinstance(models, list) or len(models) > modellink.MAX_MODELS:
        raise ValueError("Models must be '*' or a list of up to %d aliases." % modellink.MAX_MODELS)
    clean = []
    for name in models:
        if not isinstance(name, str) or not name.strip() or "," in name or "/" in name or len(name) > 128:
            raise ValueError("Model aliases are single names, separated by commas.")
        item = name.strip()
        if item not in clean:
            clean.append(item)
    return ",".join(clean) if clean else "none"


def status(app, q):
    sec = tc.load_secrets()
    up = app.usage_path() if hasattr(app, "usage_path") else tc.data_path("logs", "api-usage.jsonl")
    loaded = _loaded(app)
    s = tc.load_settings()
    r = s["remote"]
    names = sorted({m["name"] for m in tc.list_models(s.get("extra_model_dirs") or [])})
    fleet, fleet_error = _fleet_view(app)
    live = modellink.load_usage_snapshot(os.path.join(tc.RUN_DIR, modellink.USAGE_SNAPSHOT))
    return 200, {"devices": modellink.devices(sec, apikeys.usage_summary(up) if up else {}, apikeys.recent(up, 200) if up else [], loaded, live=live),
                 "loaded_model": loaded or None, "models": names,
                 "gateway": {"remote": bool(r.get("enabled")), "tls": bool(r.get("tls")), "bind": r.get("bind"), "port": r.get("port"),
                             "bind_kind": modellink.classify(r.get("bind")) if r.get("bind") not in ("0.0.0.0", "::") else "all"},
                 "scopes": list(modellink.SCOPES), "default_rpm": modellink.DEFAULT_RPM,
                 "fleet": fleet, "fleet_error": fleet_error}


def _fleet_action(app, act, b):
    did = str(b.get("id") or "")
    if not FLEET_ID.fullmatch(did):
        return 400, {"error": "A fleet device id is required."}
    try:
        if act == "fleet-set":
            rpm = int(b.get("rpm") if b.get("rpm") is not None else 0)
            args = ["model-link", "set", did, "--models", _cli_models(b.get("models")), "--rpm", str(rpm)]
        elif act == "fleet-pause":
            args = ["model-link", "pause", did]
        elif act == "fleet-resume":
            args = ["model-link", "resume", did]
        elif act == "fleet-clear":
            args = ["model-link", "clear", did]
        else:
            return 400, {"error": "unknown link action"}
    except (TypeError, ValueError) as exc:
        return 400, {"error": str(exc)}
    fleet = getattr(app, "fleet", None)
    if not callable(fleet):
        return 400, {"error": "Fleet control is not available in this session."}
    got = fleet(args, timeout=30)
    if isinstance(got, dict) and got.get("error"):
        return 400, {"error": got["error"]}
    return 200, {"ok": True, "result": got, "message": "Saved. It applies to the next inference.run assignment."}


def action(app, b):
    act = b.get("action")
    if isinstance(act, str) and act.startswith("fleet-"):
        return _fleet_action(app, act, b)
    kid = str(b.get("id") or "")
    sec = tc.load_secrets()
    try:
        if act == "set":
            models = b.get("models")
            extra = {}
            if "fleet_device" in b:
                extra["fleet_device"] = b.get("fleet_device") or ""
            if "max_concurrent" in b:
                extra["max_concurrent"] = b.get("max_concurrent")
            if "max_tokens_per_minute" in b:
                extra["max_tokens_per_minute"] = b.get("max_tokens_per_minute")
            pol = modellink.set_policy(sec, kid, models=models, scope=b.get("scope"), rpm=b.get("rpm"), **extra)
            msg = "Saved. It applies to this device's next request."
        elif act in ("pause", "resume"):
            pol = modellink.set_policy(sec, kid, paused=act == "pause")
            msg = "Paused. The device gets 'device paused' until you resume it." if act == "pause" else "Resumed."
        elif act == "link":
            pol = modellink.set_policy(sec, kid, rpm=b.get("rpm", modellink.DEFAULT_RPM))
            msg = "Linked. Model Link limits now apply to this key."
        elif act == "revoke":
            apikeys.revoke(sec, kid)
            tc.save_secrets(sec)
            return 200, {"ok": True, "message": "Device revoked. Its key stops working immediately; pair it again to link it back."}
        else:
            return 400, {"error": "unknown link action"}
    except ValueError as e:
        return 400, {"error": str(e)}
    tc.save_secrets(sec)
    return 200, {"ok": True, "policy": pol, "message": msg}


ROUTES = {("GET", "/api/link"): status, ("POST", "/api/link"): action}
