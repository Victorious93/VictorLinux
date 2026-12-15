"""Encrypted drives (Arch Control Center): unlock an EXISTING LUKS1/LUKS2 drive, use it, lock it again.

Routes (all behind the Control Center's 127.0.0.1 listener, Host check and session token):
  GET  /api/luks/state    encrypted drives and, for unlocked ones, the volume inside
  POST /api/luks/unlock   {uuid, passphrase | keyfile, readonly}   passphrase or key file path, never both
  POST /api/luks/lock     {uuid}                                    uuid of the encrypted drive or of the volume inside it
The passphrase is used once, goes to the privileged helper on stdin and is never stored, logged or echoed back.
Nothing here formats, re-keys or changes a LUKS header.
"""
import victorcommon as tc

vs = tc.vs


def drives(vols):
    """Encrypted containers with the filesystem inside them (if unlocked). Pure given the volume list."""
    inner_by_box = {}
    for v in vols:
        if v.get("via_luks"):
            inner_by_box[str(v["via_luks"]).lower()] = v
    out = []
    for v in vols:
        if not v.get("luks"):
            continue
        inner = inner_by_box.get((v.get("uuid") or "").lower())
        out.append({
            "uuid": v["uuid"], "path": v["path"], "label": v.get("label"), "size": v["size"], "kind": v["kind"],
            "model": v.get("model"), "serial": v.get("serial"), "unlocked": bool(v["luks"]["unlocked"]),
            "ours": bool(v["luks"]["ours"]), "device_ro": bool(v.get("device_ro")),
            "inner": inner and {"uuid": inner["uuid"], "path": inner["path"], "label": inner.get("label"), "fstype": inner["fstype"],
                                "mountpoint": inner.get("mountpoint"), "mounted_ro": bool(inner.get("mounted_ro")),
                                "free": inner.get("free"), "size": inner["size"]},
        })
    return out


def state(app, q):
    return 200, {"drives": drives(tc.volume_snapshot(0)),
                 "note": "Unlocking only opens an existing LUKS1/LUKS2 drive. Nothing is formatted or re-keyed and the passphrase is never saved."}


def unlock(app, b):
    try:
        r = tc.luks_unlock(str(b.get("uuid", "")), passphrase=str(b.get("passphrase") or "") or None,
                           keyfile=str(b.get("keyfile") or "").strip() or None, readonly=bool(b.get("readonly")))
    except vs.StorageError as e:
        return 400, {"ok": False, "error": str(e)}
    return 200, {"ok": True, "mountpoint": r["mountpoint"], "rw": r["rw"], "inner": r["inner"], "version": r["version"],
                 "message": f"Unlocked (LUKS{r['version']}) and mounted {'read-write' if r['rw'] else 'read-only'} at {r['mountpoint']}."}


def lock(app, b):
    try:
        r = tc.luks_lock(str(b.get("uuid", "")))
    except vs.StorageError as e:
        return 400, {"ok": False, "error": str(e)}
    return 200, {"ok": True, "message": "Locked. It is safe to disconnect the drive.", "unmounted": r["unmounted"]}


ROUTES = {("GET", "/api/luks/state"): state, ("POST", "/api/luks/unlock"): unlock, ("POST", "/api/luks/lock"): lock}
