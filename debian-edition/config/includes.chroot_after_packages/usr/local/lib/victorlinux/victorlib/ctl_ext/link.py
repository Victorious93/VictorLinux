"""victor-ctl link ...: local Model Link key admin for the Debian gateway.

Admin stays on this machine. The inference gateway never exposes create/pause/revoke.
Raw keys are printed only once, at create or pairing-window start (the pairing token).
"""
from ..common import VictorError
from .. import linkkeys, modellink

NAME = "link"


def register(sp):
    p = sp.add_parser(NAME, help="named gateway keys and Model Link policy (local admin only)")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("list")
    c = s.add_parser("create")
    c.add_argument("name")
    c.add_argument("--rpm", type=int, default=modellink.DEFAULT_RPM)
    c.add_argument("--models", default="*")
    c.add_argument("--scope", default="private", choices=modellink.SCOPES)
    c.add_argument("--unlinked", action="store_true", help="named key without a Model Link policy")
    st = s.add_parser("set")
    st.add_argument("id")
    st.add_argument("--models")
    st.add_argument("--scope", choices=modellink.SCOPES)
    st.add_argument("--rpm", type=int)
    s.add_parser("pause").add_argument("id")
    s.add_parser("resume").add_argument("id")
    s.add_parser("revoke").add_argument("id")
    s.add_parser("pair-start")
    s.add_parser("pair-cancel")
    s.add_parser("pair-status")


def _models(raw):
    if raw is None:
        return None
    if raw == "*":
        return "*"
    return [p.strip() for p in raw.split(",") if p.strip()]


def handle(a):
    try:
        sec = linkkeys.load_store()
    except (VictorError, OSError) as exc:
        raise VictorError(str(exc)) from None
    try:
        return _handle(a, sec)
    except ValueError as exc:
        raise VictorError(str(exc)) from None


def _handle(a, sec):
    if a.cmd == "list":
        return {"keys": linkkeys.listing(sec), "devices": modellink.devices(sec),
                "pairing": linkkeys.pairing_state(sec)}
    if a.cmd == "create":
        link = None if a.unlinked else dict(modellink.LINK_DEFAULT)
        key, pub = linkkeys.create(sec, a.name, rpm=a.rpm, link=link)
        if link is not None:
            modellink.set_policy(sec, pub["id"], models=_models(a.models), scope=a.scope, rpm=a.rpm)
            pub = next((row for row in modellink.devices(sec) if row["id"] == pub["id"]), pub)
        linkkeys.save_store(sec)
        return {"created": pub, "api_key": key,
                "note": "Store this key now. It is not shown again and is not written to the key store."}
    if a.cmd == "set":
        modellink.set_policy(sec, a.id, models=_models(a.models) if a.models is not None else None,
                             scope=a.scope, rpm=a.rpm)
        linkkeys.save_store(sec)
        return {"ok": True, "id": a.id}
    if a.cmd == "pause":
        modellink.set_policy(sec, a.id, paused=True)
        linkkeys.save_store(sec)
        return {"ok": True, "id": a.id, "paused": True}
    if a.cmd == "resume":
        modellink.set_policy(sec, a.id, paused=False)
        linkkeys.save_store(sec)
        return {"ok": True, "id": a.id, "paused": False}
    if a.cmd == "revoke":
        linkkeys.revoke(sec, a.id)
        linkkeys.save_store(sec)
        return {"ok": True, "revoked": a.id}
    if a.cmd == "pair-start":
        token, expires = linkkeys.start_pairing(sec)
        linkkeys.save_store(sec)
        return {"pairing": True, "token": token, "expires": expires,
                "note": "Single-use pairing token. It is not an API key."}
    if a.cmd == "pair-cancel":
        linkkeys.cancel_pairing(sec)
        linkkeys.save_store(sec)
        return {"ok": True, "pairing": False}
    if a.cmd == "pair-status":
        return linkkeys.pairing_state(sec)
    raise VictorError("unknown link command")
