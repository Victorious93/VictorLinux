"""victor-ctl luks ...: unlock an EXISTING LUKS1/LUKS2 drive, use it, lock it again (Debian edition).

  victor-ctl luks list                                      encrypted drives and the volume inside each unlocked one
  victor-ctl luks unlock DRIVE [--read-only] [--keyfile FILE] [--passphrase-stdin]
  victor-ctl luks lock DRIVE

DRIVE is the LUKS UUID (see list), a /dev path or a label. The passphrase is asked for without echo or read from stdin; it is
never taken from the command line. The privileged half is victor-priv luks-unlock / luks-lock; the shared logic is
luksunlock.py (also used by the Arch edition's victor-storage). Nothing is formatted, re-keyed or changed on the drive.
An unlocked drive is mounted under /mnt/victor-vol/<filesystem UUID>; pick models from there with the Models tab's file chooser.
"""
import getpass
import json
import subprocess
import sys

import luksunlock
from ..common import VictorError
from .. import storage

NAME = "luks"
PRIV = ["sudo", "-n", "/usr/local/lib/victorlinux/victor-priv"]


def register(sp):
    p = sp.add_parser(NAME, help="unlock / lock existing LUKS1/LUKS2 encrypted drives (never formats or re-keys)")
    s = p.add_subparsers(dest="cmd", required=True)
    s.add_parser("list")
    u = s.add_parser("unlock"); u.add_argument("drive"); u.add_argument("--read-only", action="store_true")
    u.add_argument("--keyfile", metavar="FILE"); u.add_argument("--passphrase-stdin", action="store_true")
    s.add_parser("lock").add_argument("drive")


def drives(nodes):
    """Encrypted drives from a flattened lsblk list (storage.enrich(storage.lsblk())). Pure."""
    out = []
    for d in nodes:
        if d.get("fstype") != "crypto_LUKS" or not d.get("uuid"):
            continue
        kids = [c for c in (d.get("children") or []) if c.get("type") == "crypt"]
        inner = None
        if kids:
            k = kids[0]
            inner = {"path": k.get("path") or f"/dev/mapper/{k.get('name')}", "fstype": k.get("fstype"), "uuid": k.get("uuid"),
                     "label": k.get("label"), "mountpoints": [m for m in (k.get("mountpoints") or []) if m]}
        out.append({"uuid": d["uuid"], "path": d.get("path") or f"/dev/{d.get('name')}", "label": d.get("label"),
                    "size": int(d.get("size") or 0), "unlocked": bool(kids),
                    "ours": bool(kids) and (kids[0].get("name") or "").startswith("victor-luks-"),
                    "model": ((d.get("_parent") or {}).get("model") or "").strip(), "inner": inner})
    return out


def resolve(sel, found):
    s = (sel or "").strip().lower()
    hits = [d for d in found if s and (d["uuid"].lower() == s or d["path"].lower() == s or (d.get("label") or "").lower() == s)]
    if not hits:
        raise VictorError(f"No encrypted drive matches '{sel}'. Run: victor-ctl luks list")
    if len(hits) > 1:
        raise VictorError(f"'{sel}' matches {len(hits)} drives; use the LUKS UUID from: victor-ctl luks list")
    return hits[0]


def _priv(args, payload=None, timeout=400):
    r = subprocess.run(PRIV + args, input=payload, capture_output=True, text=True, timeout=timeout)
    text = (r.stdout if r.returncode == 0 else (r.stderr or r.stdout)) or ""
    if payload and payload in text:
        text = text.replace(payload, "[hidden]")
    if r.returncode != 0:
        raise VictorError(text.strip() or "privileged helper failed")
    return text.strip()


def _secret(a):
    if a.keyfile:
        return None
    if a.passphrase_stdin:
        p = sys.stdin.readline().rstrip("\r\n")              # one line; never from argv
    elif sys.stdin.isatty():
        p = getpass.getpass("Passphrase (not shown): ")
    else:
        raise VictorError("Give the passphrase on stdin with --passphrase-stdin, or use --keyfile FILE.")
    if not p:
        raise VictorError("Empty passphrase.")
    return p


def handle(a):
    found = drives(storage.enrich(storage.lsblk()))
    if a.cmd == "list":
        return found
    d = resolve(a.drive, found)
    if a.cmd == "lock":
        if not d["unlocked"]:
            raise VictorError("That drive is not unlocked.")
        return json.loads(_priv(["luks-lock", d["uuid"]], timeout=200))
    if d["unlocked"]:
        raise VictorError("That drive is already unlocked. Use the volume inside it (victor-ctl luks list).")
    try:
        key = luksunlock.read_keyfile(a.keyfile) if a.keyfile else None
        payload = luksunlock.encode_secret(_secret(a), key)
    except luksunlock.LuksError as e:
        raise VictorError(str(e))
    return json.loads(_priv(["luks-unlock", d["uuid"], "ro" if a.read_only else "rw"], payload))
