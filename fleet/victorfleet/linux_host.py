"""Per-machine owner approval for the Linux worker service lifecycle.

Copied worker state (a USB stick on an unfamiliar host, a cloned journal) must not
auto-activate. Approval is bound to this machine's identity, the enrolled device,
the state directory, and the owner-approved run policy. Missing or unreadable
machine identity fails closed; hostname is never used as a substitute.
"""
import hashlib
import hmac
import json
import os
import re
import stat
from pathlib import Path

APPROVAL_NAME = "host-approval.json"
MACHINE_ID_ENV = "VICTOR_LINUX_WORKER_MACHINE_ID"
MACHINE_ID_PATHS = (Path("/etc/machine-id"), Path("/var/lib/dbus/machine-id"))
MACHINE_ID_RE = re.compile(r"^[0-9a-f]{32}$")
FINGERPRINT_RE = re.compile(r"^[0-9a-f]{64}$")
MAX_APPROVAL = 8192
HOST_DOMAIN = b"victorlinux-linux-worker-host-v1\0"
POLICY_DOMAIN = b"victorlinux-linux-worker-policy-v1\0"


class HostError(RuntimeError):
    """Host identity or approval cannot be trusted; the worker must not start."""


def _normalize_machine_id(raw):
    if not isinstance(raw, str):
        raise HostError("Machine identity is missing or invalid; refusing to start")
    value = raw.strip().lower()
    if not MACHINE_ID_RE.fullmatch(value):
        raise HostError("Machine identity is missing or invalid; refusing to start")
    return value


def _read_id_file(path):
    """Return the machine-id string, None if the path is absent, or raise HostError."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except FileNotFoundError:
        return None
    except OSError:
        raise HostError("Machine identity is unreadable; refusing to start") from None
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise HostError("Machine identity is unreadable; refusing to start")
        raw = os.read(fd, 128)
    except OSError:
        raise HostError("Machine identity is unreadable; refusing to start") from None
    finally:
        os.close(fd)
    try:
        text = raw.decode("ascii")
    except UnicodeError:
        raise HostError("Machine identity is missing or invalid; refusing to start") from None
    return _normalize_machine_id(text)


def read_machine_id(override=None, env=None, paths=None):
    """Local machine identity. Never falls back to a constant or the hostname.

    `override` is an explicit test/internal parameter. The environment variable
    VICTOR_LINUX_WORKER_MACHINE_ID is honoured only when set, including to an
    empty value (which fails closed). Production reads /etc/machine-id, then
    /var/lib/dbus/machine-id.
    """
    if override is not None:
        return _normalize_machine_id(override)
    env = os.environ if env is None else env
    if MACHINE_ID_ENV in env:
        return _normalize_machine_id(env.get(MACHINE_ID_ENV, ""))
    for path in (MACHINE_ID_PATHS if paths is None else paths):
        value = _read_id_file(path)
        if value is not None:
            return value
    raise HostError("Machine identity is missing or unreadable; refusing to start")


def machine_fingerprint(machine_id=None, **kwargs):
    ident = read_machine_id(override=machine_id, **kwargs) if machine_id is not None else read_machine_id(**kwargs)
    return hashlib.sha256(HOST_DOMAIN + ident.encode("ascii")).hexdigest()


def policy_from_values(workspace=None, model_port=None, model=None, model_key_file=None,
                       accept_inputs=False, accept_outputs=False, ai_budget_cap_mib=None):
    """Owner-approved run policy. Paths only; never the contents of a key file."""
    return {
        "workspace": str(workspace) if workspace else None,
        "model_port": model_port,
        "model": model,
        "model_key_file": str(model_key_file) if model_key_file else None,
        "accept_inputs": bool(accept_inputs),
        "accept_outputs": bool(accept_outputs),
        "ai_budget_cap_mib": ai_budget_cap_mib,
    }


def policy_digest(policy):
    blob = json.dumps(policy, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(POLICY_DOMAIN + blob).hexdigest()


def _require_private_file(path):
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    except OSError:
        raise HostError("Unsafe private worker state file") from None
    if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077
            or info.st_nlink != 1):
        raise HostError("Unsafe private worker state file")
    return info


def approval_path(state_dir):
    return Path(state_dir) / APPROVAL_NAME


def load_approval(state_dir):
    """Return the approval dict, or None if this machine has not been approved.

    A symlink, hard link, or group/world-accessible file is refused.
    """
    path = approval_path(state_dir)
    info = _require_private_file(path)
    if info is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError:
        raise HostError("Unsafe private worker state file") from None
    try:
        raw = os.read(fd, MAX_APPROVAL + 1)
    except OSError:
        raise HostError("Host approval file is unreadable") from None
    finally:
        os.close(fd)
    if len(raw) > MAX_APPROVAL:
        raise HostError("Host approval file is too large")
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeError, ValueError):
        raise HostError("Host approval file is invalid") from None
    if not isinstance(doc, dict) or doc.get("v") != 1:
        raise HostError("Host approval file is invalid")
    return doc


def write_approval(state_dir, device_id, policy, fingerprint=None):
    if not isinstance(device_id, str) or not device_id:
        raise HostError("Enroll a non-revoked worker first")
    fingerprint = fingerprint or machine_fingerprint()
    if not FINGERPRINT_RE.fullmatch(fingerprint):
        raise HostError("Machine identity is missing or invalid; refusing to start")
    state_dir = Path(state_dir)
    path = approval_path(state_dir)
    if path.exists() or path.is_symlink():
        _require_private_file(path)
    doc = {
        "v": 1,
        "device_id": device_id,
        "state_dir": str(state_dir.resolve()),
        "machine_fingerprint": fingerprint,
        "policy_digest": policy_digest(policy),
        "policy": policy,
    }
    data = (json.dumps(doc, indent=2, sort_keys=True) + "\n").encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        fd = os.open(path, flags, 0o600)
    except OSError:
        raise HostError("Unsafe private worker state file") from None
    try:
        os.fchmod(fd, 0o600)
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    return doc


def revoke_approval(state_dir):
    """Remove this machine's approval. Missing approval is already revoked."""
    path = approval_path(state_dir)
    if path.is_symlink() or path.exists():
        _require_private_file(path)
        try:
            path.unlink()
        except OSError:
            raise HostError("Could not revoke host approval") from None
        return True
    return False


def approval_status(state_dir, identity, policy=None, fingerprint=None):
    """Match result for health and for --require-host-approval.

    Returns one of: unenrolled, unapproved, mismatch, approved.
    """
    if not identity.get("device_id") or identity.get("revoked"):
        return "unenrolled"
    doc = load_approval(state_dir)
    if doc is None:
        return "unapproved"
    fingerprint = fingerprint or machine_fingerprint()
    expected_dir = str(Path(state_dir).resolve())
    device_ok = hmac.compare_digest(str(doc.get("device_id", "")), str(identity["device_id"]))
    dir_ok = hmac.compare_digest(str(doc.get("state_dir", "")), expected_dir)
    stored_fp = str(doc.get("machine_fingerprint", ""))
    fp_ok = bool(FINGERPRINT_RE.fullmatch(stored_fp)) and hmac.compare_digest(stored_fp, fingerprint)
    policy_ok = True
    if policy is not None:
        stored_digest = str(doc.get("policy_digest", ""))
        policy_ok = (bool(FINGERPRINT_RE.fullmatch(stored_digest))
                     and hmac.compare_digest(stored_digest, policy_digest(policy)))
    if device_ok and dir_ok and fp_ok and policy_ok:
        return "approved"
    return "mismatch"


def require_host_approval(state_dir, identity, policy, fingerprint=None):
    status = approval_status(state_dir, identity, policy=policy, fingerprint=fingerprint)
    if status == "approved":
        return
    if status == "unenrolled":
        raise HostError("Enroll a non-revoked worker first")
    if status == "unapproved":
        raise HostError("This host is not approved for the Linux worker; run approve-host on this machine first")
    raise HostError("Host approval does not match this machine or the owner-approved policy; refusing to start")


def health_report(state_dir, identity, policy=None, fingerprint=None):
    """Public status only. Never includes credentials, tokens, or private keys."""
    enrolled = bool(identity.get("device_id")) and not identity.get("revoked")
    pin = identity.get("fingerprint")
    pin_present = isinstance(pin, str) and bool(re.fullmatch(r"[0-9a-fA-F]{64}", pin))
    try:
        status = approval_status(state_dir, identity, policy=policy, fingerprint=fingerprint)
        stored = load_approval(state_dir)
    except HostError:
        raise
    report = {
        "enrolled": enrolled,
        "device_id": identity.get("device_id") if enrolled else None,
        "revoked": bool(identity.get("revoked")),
        "coordinator_pin_present": pin_present,
        "host_approval": status,
        "policy": None,
    }
    if stored and isinstance(stored.get("policy"), dict):
        report["policy"] = stored["policy"]
    elif policy is not None:
        report["policy"] = policy
    return report
