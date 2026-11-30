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
    if paths["settings"] != folder + "/settings.json" or paths["state"] != folder + "/tailscaled.state":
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
        info = os.stat("tailscaled.state", dir_fd=dfd, follow_symlinks=False)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != root_uid
                or info.st_mode & 0o077 or not 0 < info.st_size <= MAX_STATE):
            raise BootPolicyError("Missing or unsafe saved node identity")
        return settings
    finally:
        os.close(dfd)
