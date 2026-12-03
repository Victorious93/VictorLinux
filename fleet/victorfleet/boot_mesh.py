"""Fail-closed checks for an explicitly requested portable boot reconnect."""
import json
import os
import re
import stat

BOOT_FLAG = "victor.mesh-reconnect=1"
MAX_SETTINGS = 16 * 1024
MAX_STATE = 4 * 1024 * 1024

class BootPolicyError(ValueError):
    pass

def opted_in(cmdline):
    # Refuse ambiguous duplicate settings, including an explicit opt-out.
    flags = [x for x in cmdline.split() if x == "victor.mesh-reconnect" or x.startswith("victor.mesh-reconnect=")]
    return flags == [BOOT_FLAG]

def validate_settings(raw, mesh):
    if not isinstance(raw, dict) or set(raw) != set(mesh.DEFAULTS):
        raise BootPolicyError("Saved mesh settings are incomplete or invalid")
    if any(type(raw[k]) is not type(v) for k, v in mesh.DEFAULTS.items()):
        raise BootPolicyError("Invalid saved setting type")
    if any(raw[k] for k in mesh.TOGGLES):
        raise BootPolicyError("Turn off saved SSH, sharing, exit-node, Wake-on-LAN and Taildrop before boot reconnect")
    # HTTPS only for unattended boot; explicit interactive join still allows private HTTP.
    url = mesh.normalize_url(raw["control_url"])
    if not url.startswith("https://") or url != raw["control_url"]:
        raise BootPolicyError("Boot reconnect requires a previously enrolled HTTPS Headscale endpoint")
    if not raw["hostname"] or mesh.valid_hostname(raw["hostname"]) != raw["hostname"]:
        raise BootPolicyError("Invalid saved device name")
    if raw["tag"] != mesh.tag_for(mesh.edition()):
        raise BootPolicyError("Saved node tag does not match this edition")
    return dict(raw)

def read_saved(paths, mesh, root_uid=0):
    if not paths.get("persistent"):
        raise BootPolicyError("No persistent mesh identity")
    folder = paths["dir"]
    # The existing helper renders this path into a systemd drop-in. Reject
    # paths requiring escaping or expansion instead of interpolating them.
    if (not re.fullmatch(r"/[A-Za-z0-9_./-]+", folder)
            or os.path.normpath(folder) != folder or os.path.realpath(folder) != folder):
        raise BootPolicyError("Unsafe mesh storage path")
    store_dir = paths.get("state_store_dir") or os.path.join(folder, "tailscaled")
    store = paths.get("state_store") or os.path.join(store_dir, "tailscaled.state")
    if paths["settings"] != folder + "/settings.json":
        raise BootPolicyError("Unexpected mesh storage layout")
    if (os.path.normpath(store_dir) != store_dir or os.path.dirname(store) != store_dir
            or os.path.basename(store) != "tailscaled.state" or not store_dir.startswith(folder + "/")):
        raise BootPolicyError("Unexpected mesh storage layout")
    dfd = mesh.safefs.open_path(folder)
    try:
        fd = os.open("settings.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=dfd)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_SETTINGS or info.st_mode & 0o022:
                raise BootPolicyError("Unsafe settings file")
            payload = f.read(MAX_SETTINGS + 1)
            if len(payload) > MAX_SETTINGS:
                raise BootPolicyError("Settings file too large")
            settings = validate_settings(json.loads(payload), mesh)
        if _trusted_identity(store_dir, "tailscaled.state", root_uid, safefs=mesh.safefs):
            return settings
        # Pre-F-12 layout: identity file still in the victor-owned mesh folder.
        if _trusted_identity(folder, "tailscaled.state", root_uid, dfd=dfd):
            return settings
        raise BootPolicyError("Missing or unsafe saved node identity")
    finally:
        os.close(dfd)


def _trusted_identity(dirpath, name, root_uid, dfd=None, safefs=None):
    """True when name is a regular, root-owned, owner-only file. Never follows a symlink."""
    own = False
    if dfd is None:
        if safefs is None:
            return False
        try:
            dfd = safefs.open_path(dirpath)
        except OSError:
            return False
        own = True
    try:
        try:
            info = os.stat(name, dir_fd=dfd, follow_symlinks=False)
        except OSError:
            return False
        return (stat.S_ISREG(info.st_mode) and info.st_uid == root_uid
                and not (info.st_mode & 0o077) and 0 < info.st_size <= MAX_STATE)
    finally:
        if own:
            os.close(dfd)
