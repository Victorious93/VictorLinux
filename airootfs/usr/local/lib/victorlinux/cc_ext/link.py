"""Control Center > Linked devices (Model Link). Owner-only: inherits the 127.0.0.1 listener and session token.

Lists phones that use this PC's models through the gateway, and lets the owner set each device's model allowlist,
network scope and request limit, pause or resume it, or revoke it. Policy lives next to the device's API key in
secrets.json; the gateway re-reads that file on change, so every change applies to the next request.
"""
import os

import apikeys
import modellink
import victorcommon as tc


def _loaded(app):
    try:
        if app.llm.running():
            return os.path.basename((app.llm_info or {}).get("model") or "")
    except AttributeError:
        pass
    return ""


def status(app, q):
    sec = tc.load_secrets()
    up = app.usage_path() if hasattr(app, "usage_path") else tc.data_path("logs", "api-usage.jsonl")
    loaded = _loaded(app)
    s = tc.load_settings()
    r = s["remote"]
    names = sorted({m["name"] for m in tc.list_models(s.get("extra_model_dirs") or [])})
    return 200, {"devices": modellink.devices(sec, apikeys.usage_summary(up) if up else {}, apikeys.recent(up, 200) if up else [], loaded),
                 "loaded_model": loaded or None, "models": names,
                 "gateway": {"remote": bool(r.get("enabled")), "tls": bool(r.get("tls")), "bind": r.get("bind"), "port": r.get("port"),
                             "bind_kind": modellink.classify(r.get("bind")) if r.get("bind") not in ("0.0.0.0", "::") else "all"},
                 "scopes": list(modellink.SCOPES), "default_rpm": modellink.DEFAULT_RPM}


def action(app, b):
    act = b.get("action")
    kid = str(b.get("id") or "")
    sec = tc.load_secrets()
    try:
        if act == "set":
            models = b.get("models")
            pol = modellink.set_policy(sec, kid, models=models, scope=b.get("scope"), rpm=b.get("rpm"))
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
