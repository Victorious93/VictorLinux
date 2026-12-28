"""Control Center > Storage > Remote storage (optional). Owner-only.

Inherits every Control Center guard: the 127.0.0.1 listener, the Host-header check and the per-session token.
Off by default. Credentials sent by the owner are stored in a local owner-only file (0600) and are never returned,
logged or echoed. Remote storage is file storage only and is never used for AI inference or as a model fallback.

Routes:
  GET  /api/remote-storage              status: enabled, remotes (no secrets), tool availability, destinations
  POST /api/remote-storage/enable       {"enabled": true|false}   turning off disconnects every remote
  POST /api/remote-storage/add          remote definition (+ credentials, + confirm_save_credentials)
  POST /api/remote-storage/connect      {"id", "confirm": true}   confirm shows the address first
  POST /api/remote-storage/disconnect   {"id"}
  POST /api/remote-storage/remove       {"id"}   disconnects and deletes its saved credentials
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import victorremote as vr  # noqa: E402


def _view():
    s = vr.status()
    s["destinations"] = vr.destinations()
    return s


def _guard(fn, *a):
    try:
        fn(*a)
    except vr.RemoteError as e:
        return 400, {"ok": False, "error": vr.redact(str(e))}
    except OSError as e:
        return 400, {"ok": False, "error": vr.redact("Remote storage error: " + (e.strerror or "failed"))}
    return 200, dict(_view(), ok=True)


def get_status(app, q):
    try:
        return 200, _view()
    except vr.RemoteError as e:
        return 200, {"enabled": False, "remotes": [], "message": vr.redact(str(e))}


def enable(app, b):
    return _guard(vr.set_enabled, b.get("enabled") if isinstance(b, dict) else None)


def add(app, b):
    return _guard(vr.add_remote, b)


def connect(app, b):
    b = b if isinstance(b, dict) else {}
    return _guard(vr.connect, b.get("id"), b.get("confirm") is True)


def disconnect(app, b):
    return _guard(vr.disconnect, b.get("id") if isinstance(b, dict) else None)


def remove(app, b):
    return _guard(vr.remove_remote, b.get("id") if isinstance(b, dict) else None)


def shutdown(app):
    """Leave mounts as they are; nothing to stop. Credentials are never held in memory here."""
    return None


ROUTES = {
    ("GET", "/api/remote-storage"): get_status,
    ("POST", "/api/remote-storage/enable"): enable,
    ("POST", "/api/remote-storage/add"): add,
    ("POST", "/api/remote-storage/connect"): connect,
    ("POST", "/api/remote-storage/disconnect"): disconnect,
    ("POST", "/api/remote-storage/remove"): remove,
}
