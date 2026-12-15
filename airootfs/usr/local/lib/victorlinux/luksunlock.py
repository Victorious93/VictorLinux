"""Unlock and lock EXISTING LUKS1 / LUKS2 volumes. One implementation, shared by both editions.

Arch edition:   victor-priv (luks-unlock, luks-lock, luks-close-all), victor-storage unlock|lock, Control Center "Encrypted drives" tab.
Debian edition: victor-priv (same verbs), victor-ctl luks ..., Tk Control Center "Encrypted drives" tab.
The Debian build copies this file next to its victor-priv (see debian-edition/build.sh), like model_advisor.py.

What this module will and will not do
  * It only OPENS an existing volume (cryptsetup open --type luks, LUKS1 or LUKS2) and CLOSES it again. cryptsetup verbs are
    limited to ALLOWED_VERBS below. It never formats, re-keys, adds, changes or removes a key slot, converts, repairs, resizes,
    restores or backs up a header, and never dumps the master key. The header bytes are never written.
    (Creating NEW encrypted volumes is a different feature and does not belong here.)
  * The passphrase or key file reaches cryptsetup on its stdin (--key-file=-). It is never put on a command line, in the
    environment, in a log, in an error message or in a file. A key file is read by the caller and sent as bytes; its path is
    never handed to the privileged helper.
  * Mappings are named victor-luks-<LUKS UUID>, so VictorLinux only ever closes what it opened itself.

Standard library only.
"""
import base64
import binascii
import json
import os
import re
import stat
import subprocess

PREFIX = "victor-luks-"
MAPPER_DIR = "/dev/mapper"
UUID_RE = re.compile(r"^[0-9A-Za-z][0-9A-Za-z\-]{3,63}$")
LUKS_FSTYPE = "crypto_LUKS"
# The only cryptsetup sub-commands this code may run. Everything that writes a header is deliberately absent.
ALLOWED_VERBS = ("isLuks", "luksDump", "open", "close")
ALLOWED_FLAGS = ("--type", "luks", "--key-file=-", "--readonly", "--deferred")
MAX_PASSPHRASE = 1024                 # bytes
MAX_KEYFILE = 8 * 1024 * 1024         # bytes (cryptsetup's own default key file limit)
OPEN_TIMEOUT = 300                    # LUKS2 key derivation (argon2) can take many seconds on a small PC


class LuksError(Exception):
    """The message is safe to show to the owner: it never contains a passphrase or key."""


# ---------------------------------------------------------------------------------------------- names
def mapper_name(uuid):
    if not isinstance(uuid, str) or not UUID_RE.match(uuid):
        raise LuksError("Invalid LUKS UUID.")
    return PREFIX + uuid.lower()


def mapper_path(uuid, mapper_dir=MAPPER_DIR):
    return os.path.join(mapper_dir, mapper_name(uuid))


def uuid_of_mapper(name):
    """LUKS UUID encoded in one of OUR mapping names, else None."""
    if isinstance(name, str) and name.startswith(PREFIX) and UUID_RE.match(name[len(PREFIX):]):
        return name[len(PREFIX):]
    return None


def our_mappings(mapper_dir=MAPPER_DIR):
    """[(luks uuid, mapper name)] for every mapping VictorLinux opened."""
    try:
        names = sorted(os.listdir(mapper_dir))
    except OSError:
        return []
    return [(uuid_of_mapper(n), n) for n in names if uuid_of_mapper(n)]


# ---------------------------------------------------------------------------------------------- secrets
def read_keyfile(path):
    """Bytes of a key file the owner named. Refuses symlinks, non-regular files, empty and oversized files."""
    if not isinstance(path, str) or not path.startswith("/") or "\0" in path:
        raise LuksError("The key file must be given as an absolute path.")
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise LuksError(f"Cannot read the key file ({e.strerror or 'error'}). It must be a regular file, not a symbolic link.") from None
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise LuksError("The key file must be a regular file.")
        if st.st_size == 0:
            raise LuksError("The key file is empty.")
        if st.st_size > MAX_KEYFILE:
            raise LuksError("The key file is larger than 8 MiB.")
        data = b""
        while len(data) <= MAX_KEYFILE:
            more = os.read(fd, MAX_KEYFILE + 1 - len(data))
            if not more:
                break
            data += more
    finally:
        os.close(fd)
    if not data or len(data) > MAX_KEYFILE:
        raise LuksError("The key file could not be read completely.")
    return data


def encode_secret(passphrase=None, keyfile_bytes=None):
    """JSON text for the privileged helper's stdin. Exactly one of passphrase / key file."""
    if bool(passphrase) == bool(keyfile_bytes):
        raise LuksError("Give either a passphrase or a key file (not both, not neither).")
    if passphrase:
        if not isinstance(passphrase, str):
            raise LuksError("The passphrase must be text.")
        if "\0" in passphrase or len(passphrase.encode("utf-8")) > MAX_PASSPHRASE:
            raise LuksError("The passphrase is too long or contains a NUL character.")
        return json.dumps({"passphrase": passphrase})
    if len(keyfile_bytes) > MAX_KEYFILE:
        raise LuksError("The key file is larger than 8 MiB.")
    return json.dumps({"keyfile_b64": base64.b64encode(keyfile_bytes).decode("ascii")})


def decode_secret(text):
    """Inverse of encode_secret -> the exact bytes cryptsetup should read on stdin."""
    try:
        d = json.loads(text or "")
    except ValueError:
        raise LuksError("The key material was not understood.") from None
    if not isinstance(d, dict) or set(d) not in ({"passphrase"}, {"keyfile_b64"}):
        raise LuksError("The key material was not understood.")
    if "passphrase" in d:
        p = d["passphrase"]
        if not isinstance(p, str) or not p or "\0" in p or len(p.encode("utf-8")) > MAX_PASSPHRASE:
            raise LuksError("The passphrase is empty, too long or contains a NUL character.")
        return p.encode("utf-8")
    try:
        k = base64.b64decode(d["keyfile_b64"], validate=True)
    except (binascii.Error, ValueError, TypeError):
        raise LuksError("The key material was not understood.") from None
    if not k or len(k) > MAX_KEYFILE:
        raise LuksError("The key file is empty or larger than 8 MiB.")
    return k


# ---------------------------------------------------------------------------------------------- cryptsetup
def _scrub(text, secret):
    """Never let key material reach a message, even if a tool echoed it."""
    text = text or ""
    if secret:
        try:
            s = secret.decode("utf-8")
        except UnicodeDecodeError:
            s = ""
        if s and s in text:
            text = text.replace(s, "[hidden]")
    return text


def cryptsetup(args, secret=None, run=subprocess.run, timeout=OPEN_TIMEOUT):
    """Run one allow-listed cryptsetup command. The secret, if any, goes to stdin and nowhere else."""
    args = list(args)
    if not args or args[0] not in ALLOWED_VERBS:
        raise LuksError("Refusing: that cryptsetup command is not allowed here.")
    for a in args[1:]:
        if a.startswith("-") and a not in ALLOWED_FLAGS:
            raise LuksError("Refusing: that cryptsetup option is not allowed here.")
    if secret is not None and "--key-file=-" not in args:
        raise LuksError("Internal error: key material without --key-file=-.")
    try:
        r = run(["cryptsetup"] + args, input=secret if secret is not None else b"", capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise LuksError("cryptsetup is not installed on this system.") from None
    except subprocess.TimeoutExpired:
        raise LuksError("cryptsetup took too long and was stopped.") from None
    except OSError as e:
        raise LuksError(f"cryptsetup could not run ({e.strerror or 'error'}).") from None
    out = r.stdout.decode("utf-8", "replace") if isinstance(r.stdout, bytes) else (r.stdout or "")
    err = r.stderr.decode("utf-8", "replace") if isinstance(r.stderr, bytes) else (r.stderr or "")
    return r.returncode, _scrub(out, secret), _scrub(err, secret)


def luks_version(device, run=subprocess.run):
    """1 or 2 for an existing LUKS volume. Raises LuksError for anything else. Reads the header only."""
    rc, _o, _e = cryptsetup(["isLuks", device], run=run, timeout=60)
    if rc != 0:
        raise LuksError("That is not a LUKS1 or LUKS2 volume (BitLocker, VeraCrypt and plain dm-crypt are not supported).")
    rc, out, _e = cryptsetup(["luksDump", device], run=run, timeout=60)
    m = re.search(r"^Version:\s*(\d+)\s*$", out, re.M) if rc == 0 else None
    if not m or m.group(1) not in ("1", "2"):
        raise LuksError("That LUKS header version is not supported (only LUKS1 and LUKS2).")
    return int(m.group(1))


def explain_open_failure(rc, err):
    low = (err or "").lower()
    if "device-mapper" in low or "dm_mod" in low or "dm-crypt" in low or "kernel doesn't support" in low:
        return "This kernel cannot use dm-crypt (device-mapper is unavailable), so the drive cannot be unlocked here."
    if rc == 2 or "no key available" in low or "no usable keyslot" in low:
        return "Wrong passphrase or key file. Nothing was changed."
    if rc == 5 or "already exists" in low or "in use" in low:
        return "That drive is already unlocked or its device is in use."
    if rc == 4 or "not a valid luks" in low:
        return "That is not a usable LUKS device."
    if rc == 3:
        return "Not enough memory to derive the key (LUKS2 uses a lot of RAM). Close other programs and try again."
    last = (err or "").strip().splitlines()[-1:] or ["unknown error"]
    return f"cryptsetup could not unlock it: {last[0][:200]}"


def open_volume(device, uuid, secret, readonly=False, run=subprocess.run, mapper_dir=MAPPER_DIR):
    """Unlock the LUKS volume at device as victor-luks-<uuid>. Returns {mapper, path, version, readonly}. The header is only read."""
    name = mapper_name(uuid)
    if os.path.exists(os.path.join(mapper_dir, name)):
        raise LuksError("That drive is already unlocked.")
    version = luks_version(device, run)
    args = ["open", "--type", "luks", "--key-file=-"] + (["--readonly"] if readonly else []) + [device, name]
    rc, _o, err = cryptsetup(args, secret=secret, run=run)
    if rc != 0:
        raise LuksError(explain_open_failure(rc, err))
    return {"mapper": name, "path": os.path.join(mapper_dir, name), "version": version, "readonly": bool(readonly)}


def close_volume(uuid, run=subprocess.run, deferred=False):
    name = mapper_name(uuid)
    rc, _o, err = cryptsetup(["close"] + (["--deferred"] if deferred else []) + [name], run=run, timeout=120)
    if rc == 0:
        return True
    if rc == 4 or "not active" in (err or "").lower():
        return False                               # nothing to close
    if rc == 5 or "busy" in (err or "").lower() or "in use" in (err or "").lower():
        raise LuksError("The drive is still in use. Close files and programs that use it, then lock it again.")
    raise LuksError("Could not lock the drive: " + ((err or "").strip().splitlines() or ["unknown error"])[-1][:200])


# ---------------------------------------------------------------------------------------------- mounts
def mounts_of_device(dev_path, mountinfo="/proc/self/mountinfo"):
    """Mount points (deepest first) of the block device behind dev_path, matched by major:minor, not by name."""
    try:
        rdev = os.stat(dev_path).st_rdev
        majmin = f"{os.major(rdev)}:{os.minor(rdev)}"
        lines = open(mountinfo).read().splitlines()
    except OSError:
        return []
    mps = []
    for ln in lines:
        f = ln.split(" ")
        if len(f) > 5 and f[2] == majmin:
            mps.append(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[4]))
    return sorted(set(mps), key=lambda p: -len(p))


def lock_volume(uuid, run=subprocess.run, mapper_dir=MAPPER_DIR, mountinfo="/proc/self/mountinfo", protected=(), lazy=False):
    """Unmount everything on the mapping, then close it. Refuses when a protected mount point (application state) is on it.
    lazy=True is for shutdown only: detach busy mounts and close with --deferred."""
    dev = mapper_path(uuid, mapper_dir)
    if not os.path.exists(dev):
        raise LuksError("That drive is not unlocked by VictorLinux.")
    mps = mounts_of_device(dev, mountinfo)
    for mp in mps:
        if not lazy and any(os.path.normpath(mp) == os.path.normpath(p) for p in protected):
            raise LuksError("This drive holds VictorLinux application state, so it cannot be locked while in use.")
    for mp in mps:
        r = run(["umount"] + (["-l"] if lazy else []) + [mp], capture_output=True, text=True)
        if r.returncode != 0:
            raise LuksError(f"Could not unmount {mp}: files are still open on it. Close them and try again. Nothing was forced.")
    close_volume(uuid, run=run, deferred=lazy)
    return {"unmounted": mps, "closed": True}


def probe_filesystem(path, run=subprocess.run):
    """{fstype, uuid, label} of the filesystem inside an unlocked mapping (blkid low-level probe), or {}."""
    r = run(["blkid", "-p", "-o", "export", path], capture_output=True, text=True)
    if r.returncode != 0:
        return {}
    kv = {k: re.sub(r"\\(.)", r"\1", v) for k, v in (ln.split("=", 1) for ln in r.stdout.splitlines() if "=" in ln)}
    return {"fstype": kv.get("TYPE"), "uuid": kv.get("UUID"), "label": kv.get("LABEL")}


def mount_options(fstype, readonly, uid, gid):
    """Same options as the Arch victor-priv mount_options (a test keeps them identical)."""
    o = ["nosuid", "nodev", "noexec"]
    if fstype in ("vfat", "exfat", "ntfs"):
        o += [f"uid={uid}", f"gid={gid}", "dmask=0022", "fmask=0133"]
    if fstype == "vfat":
        o += ["shortname=mixed", "iocharset=utf8", "flush"]
    if fstype == "ntfs":
        o += ["windows_names"]
    elif fstype in ("ext4", "ext3", "ext2", "btrfs", "xfs", "f2fs"):
        o += ["noatime"]
    o.append("ro" if readonly else "rw")
    return ",".join(o)
