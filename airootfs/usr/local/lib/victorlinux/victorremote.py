"""Optional remote storage for VictorLinux (Arch edition): SMB, NFS, SSHFS, WebDAV and rclone cloud providers.

Remote storage is strictly opt-in and OFF by default. It is never a dependency: boot, local AI and local storage work
with no remote configured, no remote reachable, or the helper tools missing. Nothing here downloads or installs tools
at runtime, nothing is contacted until the owner presses Connect, and nothing is synced or copied automatically.

Remote storage is for user-chosen FILE storage only. It is NEVER used for AI inference or as a model fallback:
`inference_refusal()` refuses any model path that lives on a remote (a VictorLinux remote mount, or any network
filesystem such as cifs/nfs/sshfs/rclone), and the model list never offers such files. A remote may hold model files
only because the owner put them there; inference still runs on a local copy or on the mesh.

Credentials (passwords, keys, tokens) live only in a local owner-only file (mode 0600) inside a 0700 folder on the
state drive. They are never logged, never returned by the API, never echoed in the UI and never placed on a command
line or in a URL: mount helpers read them from that file, from a 0600 credentials file, or from stdin.
Standard library only.
"""
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile

CONFIG_VERSION = 1
PROTOCOLS = ("smb", "nfs", "sshfs", "webdav", "cloud")
PROTOCOL_NAMES = {"smb": "SMB/CIFS share", "nfs": "NFS export", "sshfs": "SSHFS (SFTP)", "webdav": "WebDAV",
                  "cloud": "Cloud storage (rclone)"}
# Tools each protocol needs. They are packaged in the image; a missing tool degrades to "unavailable".
TOOLS = {"smb": ("mount.cifs",), "nfs": ("mount.nfs",), "sshfs": ("sshfs", "fusermount3"),
         "webdav": ("rclone", "fusermount3"), "cloud": ("rclone", "fusermount3")}
TOOL_PACKAGES = {"mount.cifs": "cifs-utils", "mount.nfs": "nfs-utils", "sshfs": "sshfs", "rclone": "rclone",
                 "fusermount3": "fuse3"}
FILE_ROLES = ("documents", "downloads", "outputs", "backups", "models")   # `models` = model FILES the owner stores
REFUSED_ROLES = ("state",)
RCLONE_TYPES = ("s3", "b2", "azureblob", "google cloud storage", "storj", "swift", "webdav", "sftp", "ftp", "drive",
                "dropbox", "onedrive", "box", "pcloud", "mega", "koofr", "jottacloud", "nextcloud", "seafile",
                "opendrive", "putio", "premiumizeme", "hidrive", "fichier", "internetarchive", "sia", "quatrix", "smb")
# rclone option names that carry secrets: accepted only inside `secrets`, stored only in the credentials file.
SECRET_KEY_RE = re.compile(r"(pass|secret|token|key|credentials|sas_url|auth)", re.I)
OPTION_KEY_RE = re.compile(r"^[a-z][a-z0-9_]{0,40}$")
ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?$|^\[[0-9A-Fa-f:.]+\]$")
USER_RE = re.compile(r"^[A-Za-z0-9._@\\-]{1,128}$")
MOUNT_DIRNAME = "remote-mounts"
REMOTE_FSTYPES = ("cifs", "smb3", "smbfs", "nfs", "nfs4", "fuse.sshfs", "fuse.rclone", "fuse.davfs", "davfs", "ncpfs",
                 "afs", "9p", "ceph", "glusterfs", "fuse.s3fs", "fuse.gcsfuse", "fuse.rclonefs")
INFERENCE_REFUSAL = ("Remote storage is for files only and is never used for AI inference or as a model fallback. "
                     "Copy the model to a local drive first; inference runs on the local copy or on the mesh.")
OFF_MESSAGE = "Remote storage is off. Turn it on to add a network or cloud location. Nothing is contacted while it is off."


class RemoteError(Exception):
    """A remote-storage request cannot be honoured; the message is safe to show (never contains a secret)."""


# ------------------------------------------------------------------------------------ locations
def state_root():
    """The VictorLinux data root (persistent or temporary), or None."""
    env = os.environ.get("VICTOR_DATA")
    if env:
        return env
    if os.geteuid() == 0:                                # the privileged helper: read the recorded state directly
        try:
            with open(os.environ.get("VICTOR_PERSIST_STATE", "/run/victor/persist.json")) as f:
                st = json.load(f)
            if st.get("mode") in ("persistent", "temporary"):
                return st.get("data_root") or None
        except (OSError, ValueError):
            pass
        return None
    try:
        import victorcommon
        return victorcommon.data_root()
    except Exception:  # noqa: BLE001
        return None


def config_dir(root=None):
    root = root or state_root()
    return os.path.join(root, "config", "remote-storage") if root else None


def config_path(root=None):
    d = config_dir(root)
    return os.path.join(d, "remotes.json") if d else None


def credentials_path(root=None):
    d = config_dir(root)
    return os.path.join(d, "credentials.json") if d else None


def keys_dir(root=None):
    d = config_dir(root)
    return os.path.join(d, "keys") if d else None


def mount_base(root=None):
    env = os.environ.get("VICTOR_REMOTE_MOUNT_BASE")
    if env:
        return env
    root = root or state_root()
    return os.path.join(root, MOUNT_DIRNAME) if root else None


def mountpoint(rid, root=None):
    base = mount_base(root)
    return os.path.join(base, rid) if base else None


# ------------------------------------------------------------------------------------ owner-only files
def _ensure_dir(d):
    os.makedirs(d, mode=0o700, exist_ok=True)
    os.chmod(d, 0o700)


def write_private(path, text):
    """Atomically write `text` to `path` with mode 0600 (created 0600, never briefly world-readable)."""
    _ensure_dir(os.path.dirname(path))
    fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=os.path.dirname(path))
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def read_private(path):
    """Read an owner-only file. Refuses symlinks and files readable by group/others. Returns None if absent."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode):
        raise RemoteError("The remote storage credentials file is not a regular file; refusing to read it.")
    if st.st_mode & 0o077:
        raise RemoteError("The remote storage credentials file is readable by other accounts (mode %o). "
                          "Fix it with chmod 600, or remove the remote and add it again." % (st.st_mode & 0o777))
    if hasattr(os, "geteuid") and st.st_uid not in (os.geteuid(), 0):
        raise RemoteError("The remote storage credentials file belongs to another account; refusing to read it.")
    with open(path, encoding="utf-8") as f:
        return f.read()


def _load_json(path, default):
    raw = read_private(path) if path else None
    if raw is None:
        return default
    try:
        v = json.loads(raw)
    except ValueError:
        return default
    return v if isinstance(v, dict) else default


def empty_config():
    return {"version": CONFIG_VERSION, "enabled": False, "remotes": []}


def load_config(root=None):
    c = _load_json(config_path(root), empty_config())
    if not isinstance(c.get("remotes"), list):
        return empty_config()
    c["enabled"] = c.get("enabled") is True
    return c


def save_config(cfg, root=None):
    p = config_path(root)
    if not p:
        raise RemoteError("No storage state is active, so remote storage settings cannot be saved. "
                          "Choose persistent storage or a temporary session first.")
    write_private(p, json.dumps(cfg, indent=2))


def load_credentials(root=None):
    return _load_json(credentials_path(root), {})


def save_credentials(creds, root=None):
    p = credentials_path(root)
    if not p:
        raise RemoteError("No storage state is active, so credentials cannot be saved.")
    if creds:
        write_private(p, json.dumps(creds, indent=2))
    elif os.path.exists(p):
        os.unlink(p)                                   # no secrets left behind when the last remote is removed


# ------------------------------------------------------------------------------------ redaction
def secret_values(root=None):
    vals = []
    try:
        creds = load_credentials(root)
    except RemoteError:
        return vals
    for entry in creds.values():
        if isinstance(entry, dict):
            for v in entry.values():
                if isinstance(v, str) and len(v) >= 3:
                    vals.append(v)
    return vals


def redact(text, extra=()):
    """Remove every stored secret (and any extra secret) from text before it is shown or logged."""
    if text is None:
        return ""
    text = str(text)
    for v in sorted(set(list(extra) + secret_values()), key=len, reverse=True):
        if v:
            text = text.replace(v, "[hidden]")
    text = re.sub(r"(?i)\b(password|passwd|pass|secret_access_key|secret|token)=([^,\s]+)", r"\1=[hidden]", text)
    text = re.sub(r"(://[^/\s:@]+):([^/\s@]+)@", r"\1:[hidden]@", text)
    return text


# ------------------------------------------------------------------------------------ validation
def _text(v, what, maxlen=512):
    if v is None:
        return ""
    if not isinstance(v, str):
        raise RemoteError(f"{what} must be text.")
    v = v.strip()
    if "\0" in v or any(ord(c) < 32 for c in v):
        raise RemoteError(f"{what} contains control characters.")
    if len(v) > maxlen:
        raise RemoteError(f"{what} is too long.")
    return v


def _rel_path(v, what):
    v = _text(v, what, 1024).replace("\\", "/")
    if "//" in v and v.startswith("//"):
        raise RemoteError(f"{what} must not start with '//'.")
    parts = [p for p in v.strip("/").split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise RemoteError(f"{what} may not contain '..'.")
    if any("," in p for p in parts):
        raise RemoteError(f"{what} may not contain commas.")
    return "/".join(parts)


def _host(v):
    h = _text(v, "Server address", 255)
    if not h:
        raise RemoteError("Enter the server address (host name or IP).")
    if "@" in h or "://" in h or "/" in h:
        raise RemoteError("Enter the server address only, without a user name, password or path.")
    if ":" in h and not h.startswith("["):
        if h.count(":") >= 2:                           # bare IPv6
            h = "[" + h + "]"
        else:
            raise RemoteError("Enter the port in the Port field, not in the server address.")
    if not HOST_RE.match(h):
        raise RemoteError("The server address may contain only letters, digits, dots and hyphens.")
    return h


def _port(v):
    if v in (None, "", 0):
        return None
    if isinstance(v, bool):
        raise RemoteError("Port must be a number.")
    try:
        p = int(v)
    except (TypeError, ValueError):
        raise RemoteError("Port must be a number.")
    if not 1 <= p <= 65535:
        raise RemoteError("Port must be between 1 and 65535.")
    return p


def make_id(name, taken):
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:24] or "remote"
    rid, n = base, 2
    while rid in taken:
        rid = f"{base}-{n}"
        n += 1
    return rid


def validate_remote(b, taken=()):
    """Validate an add/update request. Returns (public_entry, secrets_dict). Secrets are separated immediately."""
    if not isinstance(b, dict):
        raise RemoteError("Bad request.")
    allowed = {"id", "name", "protocol", "host", "port", "share", "path", "username", "domain", "roles", "readonly",
               "rclone_type", "options", "password", "private_key", "secrets", "confirm_save_credentials", "url"}
    extra = set(b) - allowed
    if extra:
        raise RemoteError("Unknown field(s): " + ", ".join(sorted(map(str, extra))) + ".")
    proto = b.get("protocol")
    if proto not in PROTOCOLS:
        raise RemoteError("Protocol must be one of: " + ", ".join(PROTOCOLS) + ".")
    name = _text(b.get("name"), "Name", 64)
    if not name:
        raise RemoteError("Give this remote a name.")
    rid = b.get("id") or make_id(name, taken)
    if not isinstance(rid, str) or not ID_RE.match(rid):
        raise RemoteError("Invalid remote id.")
    roles = b.get("roles") or []
    if not isinstance(roles, list) or not all(isinstance(r, str) for r in roles):
        raise RemoteError("Destinations must be a list.")
    for r in roles:
        if r in REFUSED_ROLES:
            raise RemoteError("Application state cannot live on remote storage (network filesystems do not give "
                              "reliable locking or permissions).")
        if r not in FILE_ROLES:
            raise RemoteError(f"Unknown destination '{r}'. Choose from: " + ", ".join(FILE_ROLES) + ".")
    roles = [r for r in FILE_ROLES if r in roles]
    readonly = b.get("readonly", True)
    if not isinstance(readonly, bool):
        raise RemoteError("readonly must be true or false.")
    entry = {"id": rid, "name": name, "protocol": proto, "roles": roles, "readonly": readonly}
    secrets = {}
    username = _text(b.get("username"), "User name", 128)
    if username and not USER_RE.match(username):
        raise RemoteError("The user name contains characters that are not allowed.")
    password = b.get("password")
    if password not in (None, ""):
        if not isinstance(password, str) or len(password) > 1024 or "\0" in password or "\n" in password:
            raise RemoteError("The password is not valid.")
        secrets["password"] = password

    if proto in ("smb", "nfs", "sshfs"):
        entry["host"] = _host(b.get("host"))
        entry["port"] = _port(b.get("port"))
    if proto == "smb":
        share = _rel_path(b.get("share"), "Share name")
        if not share or "/" in share:
            raise RemoteError("Enter the SMB share name (one name, no slashes).")
        entry["share"] = share
        entry["path"] = _rel_path(b.get("path"), "Folder in the share")
        dom = _text(b.get("domain"), "Domain", 128)
        if dom and not USER_RE.match(dom):
            raise RemoteError("The domain contains characters that are not allowed.")
        entry["domain"] = dom
        entry["username"] = username
    elif proto == "nfs":
        export = _text(b.get("share") or b.get("path"), "Export path", 1024)
        if not export.startswith("/"):
            raise RemoteError("The NFS export path must start with '/'.")
        entry["share"] = "/" + _rel_path(export, "Export path")
        if username or secrets:
            raise RemoteError("NFS uses host-based access; it takes no user name or password here.")
    elif proto == "sshfs":
        if not username:
            raise RemoteError("SSHFS needs the user name on the remote machine.")
        entry["username"] = username
        entry["path"] = _rel_path(b.get("path"), "Remote folder")
        pk = b.get("private_key")
        if pk not in (None, ""):
            if not isinstance(pk, str) or "PRIVATE KEY" not in pk or len(pk) > 65536:
                raise RemoteError("The private key does not look like an SSH private key.")
            secrets["private_key"] = pk if pk.endswith("\n") else pk + "\n"
        if not secrets:
            raise RemoteError("SSHFS needs an SSH private key (recommended) or a password.")
    elif proto in ("webdav", "cloud"):
        rtype = "webdav" if proto == "webdav" else _text(b.get("rclone_type"), "Cloud provider type", 40).lower()
        if rtype not in RCLONE_TYPES:
            raise RemoteError("Choose a supported cloud provider type: " + ", ".join(RCLONE_TYPES) + ".")
        entry["rclone_type"] = rtype
        if proto == "webdav":
            url = _text(b.get("url"), "WebDAV URL", 1024)
            if not re.match(r"^https?://", url):
                raise RemoteError("The WebDAV URL must start with https:// or http://.")
            if "@" in url.split("//", 1)[1].split("/", 1)[0]:
                raise RemoteError("Do not put a user name or password in the URL; use the separate fields.")
            entry["url"] = url
            entry["username"] = username
            vendor = _text((b.get("options") or {}).get("vendor") if isinstance(b.get("options") or {}, dict) else "", "Vendor", 40)
            entry["options"] = {"vendor": vendor or "other"}
        else:
            opts = b.get("options") or {}
            if not isinstance(opts, dict):
                raise RemoteError("Options must be an object.")
            clean = {}
            for k, v in opts.items():
                if not isinstance(k, str) or not OPTION_KEY_RE.match(k):
                    raise RemoteError("Option names may contain only lowercase letters, digits and underscores.")
                if SECRET_KEY_RE.search(k):
                    raise RemoteError(f"'{k}' is a secret: send it in the secrets field, not in options.")
                v = _text(v if isinstance(v, str) else (str(v) if isinstance(v, (int, float)) else None), f"Option {k}", 1024)
                if "@" in v and "://" in v:
                    raise RemoteError(f"Option {k} looks like it contains credentials; use the secrets field.")
                clean[k] = v
            entry["options"] = clean
            entry["path"] = _rel_path(b.get("path"), "Folder on the remote")
        sec = b.get("secrets") or {}
        if not isinstance(sec, dict):
            raise RemoteError("secrets must be an object.")
        for k, v in sec.items():
            if not isinstance(k, str) or not OPTION_KEY_RE.match(k):
                raise RemoteError("Secret names may contain only lowercase letters, digits and underscores.")
            if not isinstance(v, str) or len(v) > 16384 or "\0" in v:
                raise RemoteError(f"Secret '{k}' is not valid.")
            if v:
                secrets[k] = v
    if secrets and b.get("confirm_save_credentials") is not True:
        raise RemoteError("Confirm that the credentials may be saved in a local owner-only file (mode 0600).")
    return entry, secrets


def address_of(e):
    """Human-readable remote address, never containing credentials."""
    p = e.get("protocol")
    port = f":{e['port']}" if e.get("port") else ""
    if p == "smb":
        return f"//{e['host']}{port}/{e['share']}" + (f"/{e['path']}" if e.get("path") else "")
    if p == "nfs":
        return f"{e['host']}:{e['share']}"
    if p == "sshfs":
        return f"{e.get('username', '')}@{e['host']}{port}:/{e.get('path', '')}"
    if p == "webdav":
        return e.get("url", "")
    return f"{e.get('rclone_type', 'cloud')}:{e.get('path', '')}"


# ------------------------------------------------------------------------------------ tools
def find_tool(name):
    p = shutil.which(name)
    if p:
        return p
    for d in ("/usr/sbin", "/sbin"):
        c = os.path.join(d, name)
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    return None


def tool_status():
    out = {}
    for proto in PROTOCOLS:
        missing = [t for t in TOOLS[proto] if not find_tool(t)]
        out[proto] = {"available": not missing, "missing": missing,
                      "packages": sorted({TOOL_PACKAGES.get(t, t) for t in missing})}
    return out


# ------------------------------------------------------------------------------------ mounts
def mounted_table(path="/proc/self/mountinfo"):
    """[(mountpoint, fstype, source)] from the kernel mount table."""
    rows = []
    try:
        with open(path) as f:
            lines = f.read().splitlines()
    except OSError:
        return rows
    for l in lines:
        f = l.split(" ")
        try:
            sep = f.index("-")
        except ValueError:
            continue
        mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), f[4])
        rows.append((mp, f[sep + 1], f[sep + 2] if len(f) > sep + 2 else ""))
    return rows


def is_mounted(mp, table=None):
    table = mounted_table() if table is None else table
    real = os.path.realpath(mp)
    return any(os.path.realpath(m) == real for m, _fs, _src in table)


def _obscure(secret):
    """rclone stores passwords obscured. The secret goes to rclone on stdin, never on argv."""
    tool = find_tool("rclone")
    if not tool:
        raise RemoteError("rclone is not installed in this image, so cloud and WebDAV remotes are unavailable.")
    r = subprocess.run([tool, "obscure", "-"], input=secret + "\n", capture_output=True, text=True, timeout=20)
    if r.returncode != 0 or not r.stdout.strip():
        raise RemoteError("Could not prepare the rclone credentials file.")
    return r.stdout.strip()


def _ini_value(v):
    if "\n" in v or "\r" in v:
        raise RemoteError("A credential contains a line break.")
    return v


def build_mount(entry, secrets, mp, runtime_dir, uid=None, gid=None, key_path=None):
    """Return (argv, stdin_text_or_None, files_to_write) for mounting `entry` at `mp`.
    Secrets never appear in argv or in the remote URL; they go into 0600 files or stdin."""
    proto = entry["protocol"]
    ro = bool(entry.get("readonly", True))
    files = {}
    stdin = None
    if proto == "smb":
        opts = ["ro" if ro else "rw", "soft", "nosuid", "nodev", "noexec"]
        if entry.get("port"):
            opts.append(f"port={entry['port']}")
        if uid is not None:
            opts += [f"uid={uid}", f"gid={gid}"]
        if secrets.get("password") or entry.get("username"):
            cf = os.path.join(runtime_dir, entry["id"] + ".cifs")
            lines = []
            if entry.get("username"):
                lines.append("username=" + _ini_value(entry["username"]))
            lines.append("password=" + _ini_value(secrets.get("password", "")))
            if entry.get("domain"):
                lines.append("domain=" + _ini_value(entry["domain"]))
            files[cf] = "\n".join(lines) + "\n"
            opts.append("credentials=" + cf)
        else:
            opts.append("guest")
        src = f"//{entry['host']}/{entry['share']}"
        argv = ["mount", "-t", "cifs", src, mp, "-o", ",".join(opts)]
    elif proto == "nfs":
        opts = ["ro" if ro else "rw", "soft", "timeo=50", "retrans=2", "nosuid", "nodev"]
        if entry.get("port"):
            opts.append(f"port={entry['port']}")
        argv = ["mount", "-t", "nfs", f"{entry['host']}:{entry['share']}", mp, "-o", ",".join(opts)]
    elif proto == "sshfs":
        opts = ["nosuid", "nodev", "ConnectTimeout=10", "ServerAliveInterval=15", "ServerAliveCountMax=2",
                "StrictHostKeyChecking=accept-new",
                "UserKnownHostsFile=" + os.path.join(runtime_dir, "known_hosts")]
        if ro:
            opts.append("ro")
        if entry.get("port"):
            opts.append("port=%d" % entry["port"])
        if key_path:
            opts += ["IdentityFile=" + key_path, "IdentitiesOnly=yes", "BatchMode=yes", "PasswordAuthentication=no"]
        elif secrets.get("password"):
            opts += ["password_stdin", "PubkeyAuthentication=no"]
            stdin = secrets["password"] + "\n"
        argv = ["sshfs", f"{entry['username']}@{entry['host']}:/{entry.get('path', '')}", mp, "-o", ",".join(opts)]
    else:  # webdav or cloud through rclone
        cf = os.path.join(runtime_dir, entry["id"] + ".rclone.conf")
        sect = ["[vl]", "type = " + entry["rclone_type"]]
        if proto == "webdav":
            sect.append("url = " + _ini_value(entry["url"]))
            sect.append("vendor = " + _ini_value(entry.get("options", {}).get("vendor", "other")))
            if entry.get("username"):
                sect.append("user = " + _ini_value(entry["username"]))
        else:
            for k, v in sorted(entry.get("options", {}).items()):
                sect.append(f"{k} = " + _ini_value(v))
        for k, v in sorted(secrets.items()):
            if k in ("private_key",):
                continue
            val = _obscure(v) if (k in ("password", "pass") or k.endswith("_pass")) else v
            key = "pass" if (proto == "webdav" and k == "password") else k
            sect.append(f"{key} = " + _ini_value(val))
        files[cf] = "\n".join(sect) + "\n"
        target = "vl:" + (entry.get("path", "") if proto == "cloud" else "")
        argv = ["rclone", "mount", target, mp, "--config", cf, "--daemon", "--contimeout", "10s",
                "--timeout", "30s", "--no-update-modtime"]
        if ro:
            argv.append("--read-only")
    return argv, stdin, files


def _runtime_dir(root=None):
    d = config_dir(root)
    rd = os.path.join(d, "runtime")
    _ensure_dir(rd)
    return rd


def _write_files(files):
    for p, text in files.items():
        write_private(p, text)


def _run(argv, stdin=None, timeout=60):
    try:
        return subprocess.run(argv, input=stdin, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(argv, 124, "", "Timed out; the remote did not answer.")
    except OSError as e:
        return subprocess.CompletedProcess(argv, 127, "", str(e))


def _priv(args, timeout=90):
    try:
        import victorcommon
        return victorcommon.priv(args, timeout=timeout)
    except Exception as e:  # noqa: BLE001
        return 1, str(e)


def _find(cfg, rid):
    for e in cfg["remotes"]:
        if e.get("id") == rid:
            return e
    raise RemoteError("No remote with that id.")


def _check_id(rid):
    if not isinstance(rid, str) or not ID_RE.match(rid):
        raise RemoteError("Invalid remote id.")
    return rid


def connect(rid, confirm=False, root=None, runner=None, priv=None):
    """Mount one remote. Only when remote storage is enabled and the owner confirmed the address."""
    _check_id(rid)
    cfg = load_config(root)
    if not cfg["enabled"]:
        raise RemoteError(OFF_MESSAGE)
    e = _find(cfg, rid)
    if confirm is not True:
        raise RemoteError(f"Confirm connecting to {address_of(e)} first.")
    tools = tool_status()[e["protocol"]]
    if not tools["available"]:
        raise RemoteError("Unavailable: this image does not include " + ", ".join(tools["missing"]) +
                          " (package " + ", ".join(tools["packages"]) + "). VictorLinux never downloads tools at runtime.")
    mp = mountpoint(rid, root)
    if is_mounted(mp):
        return {"ok": True, "message": "Already connected.", "mountpoint": mp}
    os.makedirs(mp, mode=0o700, exist_ok=True)
    secrets = load_credentials(root).get(rid, {})
    rd = _runtime_dir(root)
    key_path = None
    if secrets.get("private_key"):
        key_path = os.path.join(keys_dir(root), rid + ".key")
        write_private(key_path, secrets["private_key"])
    run = runner or _run
    if e["protocol"] in ("smb", "nfs"):
        if os.geteuid() == 0:
            rc, out = privileged_mount(rid, root=root, runner=runner)
        else:
            rc, out = (priv or _priv)(["remote-mount", rid])
    else:
        argv, stdin, files = build_mount(e, secrets, mp, rd, key_path=key_path)
        _write_files(files)
        try:
            r = run(argv, stdin)
            rc, out = r.returncode, (r.stderr or r.stdout or "").strip()
        finally:
            stdin = None
    problem = None
    if rc != 0 or not is_mounted(mp):
        problem = out or "The remote could not be mounted."
    elif e["protocol"] not in ("smb", "nfs"):
        ok, why = _readable(mp)
        if not ok:
            problem = why
            try:
                disconnect(rid, root=root, runner=runner, priv=priv)
            except RemoteError:
                pass
    if problem:
        _cleanup_runtime(rid, root)
        msg = redact(problem, extra=[v for v in secrets.values() if isinstance(v, str)])
        raise RemoteError("Could not connect: " + msg[:400])
    _cleanup_runtime(rid, root)                          # helpers have read their 0600 files by now
    return {"ok": True, "message": f"Connected {e['name']} ({address_of(e)}).", "mountpoint": mp}


def _readable(mp, timeout=20):
    """A FUSE mount can appear even when the remote refused the login; listing it shows the real result."""
    code = "import os,sys\ntry:\n    os.listdir(sys.argv[1])\nexcept OSError as e:\n    print(e.strerror or e); sys.exit(1)"
    try:
        r = subprocess.run(["python3", "-I", "-c", code, mp], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, "Timed out while listing the remote."
    return r.returncode == 0, (r.stdout.strip() or "The remote refused the connection.")


def privileged_mount(rid, root=None, runner=None, owner="victor"):
    """Root side (victor-priv remote-mount): mount an SMB/NFS remote. Returns (rc, message)."""
    _check_id(rid)
    cfg = load_config(root)
    if not cfg["enabled"]:
        return 1, OFF_MESSAGE
    try:
        e = _find(cfg, rid)
    except RemoteError as ex:
        return 1, str(ex)
    if e["protocol"] not in ("smb", "nfs"):
        return 1, "Only SMB and NFS remotes are mounted by the privileged helper."
    mp = mountpoint(rid, root)
    os.makedirs(mp, mode=0o755, exist_ok=True)
    secrets = load_credentials(root).get(rid, {})
    rd = _runtime_dir(root)
    uid = gid = None
    try:
        import pwd
        pw = pwd.getpwnam(owner)
        uid, gid = pw.pw_uid, pw.pw_gid
    except (KeyError, ImportError):
        uid, gid = None, None
    argv, _stdin, files = build_mount(e, secrets, mp, rd, uid=uid, gid=gid)
    tool = find_tool(argv[2] == "cifs" and "mount.cifs" or "mount.nfs")
    if not tool:
        return 1, "Unavailable: mount helper missing."   # checked first, so no credentials file is written
    _write_files(files)
    try:
        r = (runner or _run)(argv, None)
    finally:
        for p in files:
            try:
                os.unlink(p)                           # the credentials file is needed only during the mount call
            except OSError:
                pass
    return r.returncode, redact((r.stderr or r.stdout or "").strip(),
                                extra=[v for v in secrets.values() if isinstance(v, str)])


def _cleanup_runtime(rid, root=None):
    d = config_dir(root)
    if not d:
        return
    for p in (os.path.join(d, "runtime", rid + ".cifs"), os.path.join(d, "runtime", rid + ".rclone.conf")):
        try:
            os.unlink(p)
        except OSError:
            pass


def disconnect(rid, root=None, runner=None, priv=None):
    _check_id(rid)
    cfg = load_config(root)
    e = _find(cfg, rid)
    mp = mountpoint(rid, root)
    if not is_mounted(mp):
        _cleanup_runtime(rid, root)
        return {"ok": True, "message": "Not connected."}
    if e["protocol"] in ("smb", "nfs"):
        if os.geteuid() != 0:
            rc, out = (priv or _priv)(["remote-umount", rid])
        else:
            rc, out = privileged_umount(rid, root=root, runner=runner)
    else:
        r = (runner or _run)(["fusermount3", "-u", mp])
        rc, out = r.returncode, (r.stderr or "").strip()
    if rc != 0 or is_mounted(mp):
        raise RemoteError("Could not disconnect (files may be open): " + redact(out)[:300])
    _cleanup_runtime(rid, root)
    return {"ok": True, "message": f"Disconnected {e['name']}."}


def privileged_umount(rid, root=None, runner=None):
    _check_id(rid)
    mp = mountpoint(rid, root)
    if not mp or not is_mounted(mp):
        return 0, "not mounted"
    base = os.path.realpath(mount_base(root))
    if os.path.dirname(os.path.realpath(mp)) != base:
        return 1, "That is not a VictorLinux remote mount."
    r = (runner or _run)(["umount", mp])
    return r.returncode, (r.stderr or "").strip()


# ------------------------------------------------------------------------------------ management
def set_enabled(enabled, root=None):
    if not isinstance(enabled, bool):
        raise RemoteError("enabled must be true or false.")
    cfg = load_config(root)
    if not enabled:
        for e in list(cfg["remotes"]):
            try:
                disconnect(e["id"], root=root)
            except RemoteError:
                pass
    cfg["enabled"] = enabled
    save_config(cfg, root)
    return status(root)


def add_remote(b, root=None):
    cfg = load_config(root)
    if not cfg["enabled"]:
        raise RemoteError(OFF_MESSAGE)
    taken = {e["id"] for e in cfg["remotes"]}
    if isinstance(b, dict) and b.get("id") in taken:
        raise RemoteError("A remote with that id already exists.")
    entry, secrets = validate_remote(b, taken)
    if entry["id"] in taken:
        raise RemoteError("A remote with that id already exists.")
    cfg["remotes"].append(entry)
    save_config(cfg, root)
    if secrets:
        creds = load_credentials(root)
        creds[entry["id"]] = secrets
        save_credentials(creds, root)
    return status(root)


def remove_remote(rid, root=None):
    _check_id(rid)
    cfg = load_config(root)
    e = _find(cfg, rid)
    try:
        disconnect(rid, root=root)
    except RemoteError:
        pass
    cfg["remotes"] = [x for x in cfg["remotes"] if x["id"] != rid]
    save_config(cfg, root)
    creds = load_credentials(root)
    if rid in creds:
        del creds[rid]                                  # removing a remote deletes its saved credentials
        save_credentials(creds, root)
    for p in (os.path.join(keys_dir(root) or "/nonexistent", rid + ".key"),):
        try:
            os.unlink(p)
        except OSError:
            pass
    _cleanup_runtime(rid, root)
    mp = mountpoint(rid, root)
    try:
        if mp and os.path.isdir(mp) and not is_mounted(mp):
            os.rmdir(mp)
    except OSError:
        pass
    return status(root)


def status(root=None):
    root = root or state_root()
    tools = tool_status()
    out = {"enabled": False, "available_state": bool(root), "remotes": [], "tools": tools,
           "protocols": [{"id": p, "name": PROTOCOL_NAMES[p]} for p in PROTOCOLS],
           "rclone_types": list(RCLONE_TYPES), "file_roles": list(FILE_ROLES),
           "inference_rule": INFERENCE_REFUSAL,
           "privacy": "Credentials are kept only in a local owner-only file (mode 0600). They are never logged, "
                       "never shown again and never put on a command line. No telemetry."}
    if not root:
        out["message"] = "Choose persistent storage or a temporary session first; remote storage settings are saved there."
        return out
    try:
        cfg = load_config(root)
    except RemoteError as ex:
        out["message"] = str(ex)
        return out
    out["enabled"] = cfg["enabled"]
    try:
        creds = load_credentials(root)
        cred_problem = None
    except RemoteError as ex:
        creds, cred_problem = {}, str(ex)
    table = mounted_table()
    for e in cfg["remotes"]:
        mp = mountpoint(e["id"], root)
        mounted = bool(mp) and is_mounted(mp, table)
        t = tools[e["protocol"]]
        row = {k: e.get(k) for k in ("id", "name", "protocol", "roles", "readonly", "host", "port", "share", "path",
                                     "username", "domain", "url", "rclone_type") if e.get(k) not in (None, "")}
        row.update(address=address_of(e), mounted=mounted, mountpoint=mp if mounted else None,
                   has_credentials=e["id"] in creds, tool_available=t["available"], network=True)
        if not cfg["enabled"]:
            row["state"] = "off"
        elif not t["available"]:
            row["state"] = "unavailable"
            row["message"] = "Missing " + ", ".join(t["missing"]) + "; VictorLinux never downloads tools at runtime."
        elif mounted:
            row["state"] = "connected"
        else:
            row["state"] = "disconnected"
        out["remotes"].append(row)
    if cred_problem:
        out["message"] = cred_problem
    if not cfg["enabled"]:
        out.setdefault("message", OFF_MESSAGE)
    return out


def destinations(root=None):
    """Remote storage destinations: [{role, remote id, name, path, status}]. Never used for application state."""
    root = root or state_root()
    if not root:
        return []
    try:
        cfg = load_config(root)
    except RemoteError:
        return []
    rows = []
    table = mounted_table()
    for e in cfg["remotes"]:
        mp = mountpoint(e["id"], root)
        mounted = bool(mp) and is_mounted(mp, table)
        sub = e.get("path", "") if e.get("protocol") == "smb" else ""
        folder = os.path.join(mp, sub) if mp and sub else mp
        for role in e.get("roles", []):
            rows.append({"role": role, "remote": e["id"], "name": e["name"], "network": True,
                         "path": folder if mounted and cfg["enabled"] else None,
                         "status": "active" if mounted and cfg["enabled"] else "unavailable",
                         "inference_allowed": False})
    return rows


# ------------------------------------------------------------------------------------ no-inference rule
def is_remote_path(path, root=None):
    """True when `path` is on remote storage: inside a VictorLinux remote mount base, on a network filesystem,
    or a remote URL. Used to keep remotes out of AI inference."""
    if not path or not isinstance(path, str):
        return False
    if re.match(r"^(smb|cifs|nfs|sftp|ssh|dav|davs|webdav|s3|gs|rclone):", path, re.I) or path.startswith("//"):
        return True
    real = os.path.realpath(path)
    bases = []
    for r in {root, state_root(), os.environ.get("VICTOR_DATA")}:
        b = mount_base(r) if r else None
        if b:
            bases.append(os.path.realpath(b))
    if os.environ.get("VICTOR_REMOTE_MOUNT_BASE"):
        bases.append(os.path.realpath(os.environ["VICTOR_REMOTE_MOUNT_BASE"]))
    for b in bases:
        if real == b or real.startswith(b.rstrip("/") + "/"):
            return True
    best, fs = "", None
    for mp, fstype, _src in mounted_table():
        rmp = mp
        if (real == rmp or real.startswith(rmp.rstrip("/") + "/")) and len(rmp) >= len(best):
            best, fs = rmp, fstype
    return bool(fs) and (fs in REMOTE_FSTYPES or fs.startswith("fuse.rclone") or fs.startswith("fuse.sshfs"))


def inference_refusal(path, root=None):
    """The refusal message when `path` is on remote storage, else None. Inference never falls back to a remote."""
    return INFERENCE_REFUSAL if is_remote_path(path, root) else None
