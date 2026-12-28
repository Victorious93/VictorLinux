"""victor-ctl remote ...: optional remote storage (SMB, NFS, SSHFS, WebDAV, rclone clouds), Debian edition.

  victor-ctl remote status
  victor-ctl remote enable | disable                 turning it off disconnects every remote
  victor-ctl remote add --definition-stdin           one JSON remote definition on stdin (credentials included, never argv)
  victor-ctl remote connect ID --confirm             --confirm means the owner checked the address shown by status
  victor-ctl remote disconnect ID
  victor-ctl remote remove ID                        disconnects and deletes its saved credentials
  victor-ctl remote destinations

Off by default. Credentials are kept only in a local owner-only file (mode 0600) and are never printed, logged or put on
a command line. Remote storage is for files only and is never used for AI inference or as a model fallback.
The shared logic is victorremote.py (also used by the Arch edition).
"""
import json
import subprocess
import sys

from ..common import VictorError
from .. import remotestore

NAME = "remote"
PRIV = ["sudo", "-n", "/usr/local/lib/victorlinux/victor-priv"]
MAX_DEFINITION = 64 * 1024


def register(sp):
    p = sp.add_parser(NAME, help="optional remote storage for files (off by default; never used for AI inference)")
    s = p.add_subparsers(dest="cmd", required=True)
    for n in ("status", "enable", "disable", "destinations"):
        s.add_parser(n)
    a = s.add_parser("add", help="add a remote from a JSON definition read on stdin")
    a.add_argument("--definition-stdin", action="store_true", required=True,
                   help="read the JSON definition (with any credentials) from stdin, never from the command line")
    c = s.add_parser("connect"); c.add_argument("id"); c.add_argument("--confirm", action="store_true")
    s.add_parser("disconnect").add_argument("id")
    s.add_parser("remove").add_argument("id")


def _priv(args, timeout=120):
    """Privileged SMB/NFS mount or unmount through the Debian victor-priv helper. Returns (rc, text)."""
    try:
        r = subprocess.run(PRIV + list(args), capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, str(e)
    return r.returncode, (r.stdout.strip() if r.returncode == 0 else (r.stderr.strip() or r.stdout.strip()))


def _definition():
    raw = sys.stdin.read(MAX_DEFINITION + 1)
    if len(raw) > MAX_DEFINITION:
        raise VictorError("The remote definition is too large.")
    try:
        b = json.loads(raw)
    except ValueError:
        raise VictorError("The remote definition on stdin is not valid JSON.") from None
    if not isinstance(b, dict):
        raise VictorError("The remote definition must be a JSON object.")
    return b


def handle(a):
    vr = remotestore.module()
    if vr is None:
        raise VictorError("Remote storage is not available in this image (shared module missing).")
    try:
        if a.cmd == "status":
            s = vr.status()
            s["destinations"] = vr.destinations()
            return s
        if a.cmd == "destinations":
            return vr.destinations()
        if a.cmd in ("enable", "disable"):
            return vr.set_enabled(a.cmd == "enable")
        if a.cmd == "add":
            return vr.add_remote(_definition())
        if a.cmd == "connect":
            return vr.connect(a.id, confirm=bool(a.confirm), priv=_priv)
        if a.cmd == "disconnect":
            return vr.disconnect(a.id, priv=_priv)
        if a.cmd == "remove":
            return vr.remove_remote(a.id)
    except vr.RemoteError as e:
        raise VictorError(str(e)) from None
    raise VictorError("Unknown remote storage command.")
