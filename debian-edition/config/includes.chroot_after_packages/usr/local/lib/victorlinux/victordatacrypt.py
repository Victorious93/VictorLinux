#!/usr/bin/env python3
"""Encrypted VICTORDATA: opt-in LUKS2 encryption of the persistent data partition (shared by both editions).

Like Tails' persistent storage, a new stick can get its VICTORDATA partition as a LUKS2 container (argon2id
where cryptsetup supports it) holding the usual ext4 filesystem labelled VICTORDATA. At boot the owner is asked
for the passphrase on the physical console; pressing Enter (or no answer) keeps the drive locked and the session
temporary (RAM only). Existing unencrypted VICTORDATA partitions keep working untouched.

Rules this module keeps:
* A passphrase only ever travels through a pipe (stdin or an inherited file descriptor) to cryptsetup. It is
  never put on a command line, in the environment, in a file, in a log or in the state file.
* Formatting ('format') and in-place encryption ('migrate') need the exact typed confirmation
  'ENCRYPT <device>' naming the partition; they refuse mounted devices and the live boot medium.
* Unlocking never formats or modifies anything.

Labels: the LUKS2 header label is VICTORDATA (so lsblk/blkid show LABEL=VICTORDATA, TYPE=crypto_LUKS) and the
ext4 filesystem inside is labelled VICTORDATA too, so the existing discovery code finds the opened volume
(/dev/mapper/victordata) exactly as it finds a plain partition.

CLI (root): victor-datacrypt status|console|unlock|lock|change-passphrase|format|migrate  (see --help)
"""
import argparse
import json
import os
import re
import select
import stat
import subprocess
import sys
import tempfile
import termios
import time

LABEL = "VICTORDATA"
DATA_LABELS = ("VICTORDATA", "TORIDATA")
MAPPER = "victordata"
RUN = os.environ.get("VICTOR_RUN", "/run/victor")
STATE = os.path.join(RUN, "datacrypt.json")
MIN_PASSPHRASE = 8
MAX_PASSPHRASE = 512
HEADER_MIB = 32                      # space given to the LUKS2 header by an in-place migration (cryptsetup's own advice)
MIGRATE_MIN_FREE = 256 * 1024 * 1024  # free space the filesystem must keep beyond the header before it is shrunk
BOOT_MOUNTS = ("/run/archiso/bootmnt", "/run/archiso/copytoram", "/run/live/medium", "/run/initramfs/live")
SYSTEM_MOUNTS = ("/", "/usr", "/boot", "/home", "/var", "/var/tmp", "/tmp")
DEV_RE = re.compile(r"^/dev/[A-Za-z0-9_./-]+$")
DECIDED = ("unlocked", "skipped", "timeout", "failed", "ambiguous")
ARCH_TREE = ("models", "chats", "config", "images", "outputs", "documents", "logs", "server")
STATE_KEYS = ("state", "device", "uuid", "mapper", "message", "time")


class CryptError(Exception):
    """An error with a message the owner can act on."""


# ------------------------------------------------------------------ small pure helpers (unit tested)

def confirm_token(device):
    return f"ENCRYPT {device}"


def check_confirmation(given, device):
    want = confirm_token(device)
    if given != want:
        raise CryptError(f"Confirmation mismatch. This formats {device}; to approve, type exactly: {want}")


def check_passphrase(p, confirm=None):
    """Policy for a NEW passphrase. Raises CryptError; never echoes the passphrase back."""
    if not isinstance(p, str) or not p:
        raise CryptError("Empty passphrase.")
    if len(p) < MIN_PASSPHRASE:
        raise CryptError(f"Passphrase too short: use at least {MIN_PASSPHRASE} characters (a few random words is best).")
    if len(p) > MAX_PASSPHRASE:
        raise CryptError(f"Passphrase too long (more than {MAX_PASSPHRASE} characters).")
    if "\n" in p or "\r" in p or "\0" in p:
        raise CryptError("Passphrase must be a single line.")
    if p.strip().upper() in DATA_LABELS:
        raise CryptError("Passphrase must not be the drive label.")
    if confirm is not None and confirm != p:
        raise CryptError("The two passphrases do not match.")
    return p


def test_kdf_args():
    """Tests only (loop images on small CI runners): a cheap, fixed argon2id cost instead of cryptsetup's benchmark.
    Never set VICTOR_DATACRYPT_TEST_KDF on a real system; the default keeps cryptsetup's full-strength argon2id."""
    return ["--pbkdf-memory", "32768", "--pbkdf-force-iterations", "4"] if os.environ.get("VICTOR_DATACRYPT_TEST_KDF") == "1" else []


test_kdf_args.__test__ = False


def pbkdf_from_help(help_text):
    """argon2id where cryptsetup supports it, else pbkdf2 (old cryptsetup builds only)."""
    return "argon2id" if "argon2id" in (help_text or "") else "pbkdf2"


def format_cmd(device, pbkdf):
    return ["cryptsetup", "luksFormat", "--batch-mode", "--type", "luks2", "--pbkdf", pbkdf, *test_kdf_args(),
            "--label", LABEL, "--key-file", "-", device]


def open_cmd(device, name=MAPPER):
    return ["cryptsetup", "open", "--type", "luks2", "--key-file", "-", device, name]


def migrate_cmd(device, pbkdf):
    return ["cryptsetup", "reencrypt", "--encrypt", "--batch-mode", "--type", "luks2", "--pbkdf", pbkdf, *test_kdf_args(),
            "--label", LABEL, "--reduce-device-size", f"{HEADER_MIB}M", "--key-file", "-", device]


def flatten(js):
    out = []

    def walk(n, parent):
        d = dict(n)
        d["_parent"] = parent
        out.append(d)
        for c in n.get("children") or []:
            walk(c, d)
    for n in (js or {}).get("blockdevices", []):
        walk(n, None)
    return out


def _top(d):
    while d.get("_parent"):
        d = d["_parent"]
    return d


def encrypted_candidates(devs, boot=()):
    """LUKS volumes that are VictorLinux data partitions (LUKS label or GPT name VICTORDATA/TORIDATA)."""
    res = []
    for d in devs:
        if d.get("fstype") != "crypto_LUKS" or d.get("type") not in ("part", "disk", "loop"):
            continue
        if (d.get("label") or "") not in DATA_LABELS and (d.get("partlabel") or "") not in DATA_LABELS:
            continue
        chain, p = [], d
        while p:
            chain.append(os.path.realpath(p.get("path") or ""))
            p = p.get("_parent")
        if any(c in boot for c in chain):
            continue
        opened = [c for c in d.get("children") or [] if c.get("type") == "crypt"]
        disk = _top(d)
        res.append({"path": d.get("path"), "uuid": d.get("uuid"), "size": int(d.get("size") or 0),
                    "model": (disk.get("model") or "").strip(), "serial": (disk.get("serial") or "").strip(),
                    "open": bool(opened), "mapper": opened[0].get("path") if opened else None})
    return res


def fallback_decision(locked, state):
    """What storage discovery does when the only data partition is an encrypted VICTORDATA that is still locked.

    'state' is the console result (datacrypt.json). Skipping, a timeout or too many wrong tries is the owner's
    answer: a temporary RAM-only session. No answer recorded at all (prompt not run): stay 'locked' and explain.
    """
    if not locked:
        return None, None
    s = (state or {}).get("state")
    if s in ("skipped", "timeout", "failed", "ambiguous"):
        why = {"skipped": "you skipped the passphrase", "timeout": "no passphrase was entered in time",
               "failed": "the passphrase was wrong too many times",
               "ambiguous": "more than one encrypted VICTORDATA drive is attached"}[s]
        return "session", (f"Encrypted VICTORDATA stayed locked ({why}). TEMPORARY SESSION: everything is kept in RAM "
                           "and lost at shutdown. To use your data, run 'sudo victor-datacrypt unlock' or reboot.")
    return "locked", ("Encrypted VICTORDATA found but it is locked. Unlock it with 'sudo victor-datacrypt unlock', "
                      "or start a temporary session (nothing is saved).")


def clean_state(d):
    return {k: d[k] for k in STATE_KEYS if k in d}


# ------------------------------------------------------------------ system access

def run(cmd, data=None, timeout=600, pass_fds=()):
    try:
        p = subprocess.run(cmd, input=data, capture_output=True, timeout=timeout, pass_fds=pass_fds)
    except FileNotFoundError:
        return subprocess.CompletedProcess(cmd, 127, b"", f"{cmd[0]}: command not found".encode())
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, b"", f"{cmd[0]}: timed out".encode())
    return p


def _err(p, secret=None):
    text = (p.stderr or b"").decode(errors="replace").strip()[-400:] or f"exit status {p.returncode}"
    if secret:
        text = text.replace(secret, "[redacted]")
    return text


def pbkdf():
    return pbkdf_from_help(run(["cryptsetup", "--help"], timeout=30).stdout.decode(errors="replace"))


def _mount_sources(mounts):
    devs = set()
    for mp in mounts:
        p = run(["findmnt", "-n", "-o", "SOURCE", "--target", mp], timeout=15)
        src = p.stdout.decode().strip()
        if p.returncode == 0 and src.startswith("/dev/"):
            devs.add(os.path.realpath(src))
    return devs


def boot_devices():
    return _mount_sources(BOOT_MOUNTS)


def system_disks():
    """Whole disks that hold the running system. Never a format or migration target."""
    return _mount_sources(SYSTEM_MOUNTS)


def cmdline_timeout(default):
    try:
        text = open("/proc/cmdline").read()
    except OSError:
        return default
    match = re.search(r"(?:^|\s)victordata\.timeout=(\d+)", text)
    return int(match.group(1)) if match else default


def check_device_path(device):
    if not isinstance(device, str) or not DEV_RE.match(device) or ".." in device.split("/"):
        raise CryptError("Device path must name one node under /dev, with no '..'.")
    return device


def lsblk():
    p = run(["lsblk", "-J", "-b", "-o", "NAME,PATH,TYPE,FSTYPE,LABEL,PARTLABEL,UUID,SIZE,MODEL,SERIAL,TRAN,RM,MOUNTPOINTS"], timeout=30)
    if p.returncode != 0:
        raise CryptError("lsblk failed: " + _err(p))
    devs = flatten(json.loads(p.stdout.decode()))
    for d in devs:   # early boot: the udev database may still be empty, so probe the device itself
        if d.get("fstype") or d.get("children") or d.get("type") not in ("part", "disk", "loop", "crypt"):
            continue
        b = run(["blkid", "-p", "-o", "export", d.get("path") or ""], timeout=15)
        if b.returncode == 0:
            kv = dict(x.split("=", 1) for x in b.stdout.decode(errors="replace").splitlines() if "=" in x)
            d["fstype"], d["label"], d["uuid"] = kv.get("TYPE"), kv.get("LABEL"), kv.get("UUID")
            d["partlabel"] = d.get("partlabel") or kv.get("PART_ENTRY_NAME")
    return devs


def candidates():
    """Encrypted VICTORDATA partitions, including one on the stick the system booted from.

    Formatting that stick is refused separately. Discovery must still see it, or the boot
    passphrase prompt would never find the data partition that lives beside the live image.
    """
    return encrypted_candidates(lsblk(), ())


def read_state():
    try:
        with open(STATE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def write_state(**d):
    d.setdefault("time", int(time.time()))
    os.makedirs(RUN, exist_ok=True)
    tmp = STATE + ".tmp"
    with open(tmp, "w") as f:
        json.dump(clean_state(d), f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, STATE)


def check_passphrase_on(device, passphrase):
    p = run(["cryptsetup", "open", "--test-passphrase", "--key-file", "-", device], data=passphrase.encode(), timeout=300)
    if p.returncode == 0:
        return True
    if p.returncode == 2:       # cryptsetup: "no permission (bad passphrase)"
        return False
    raise CryptError("cryptsetup could not check the passphrase: " + _err(p))


def open_device(device, passphrase, name=MAPPER):
    """Returns the mapper path, or None for a wrong passphrase."""
    if os.path.exists(f"/dev/mapper/{name}"):
        raise CryptError(f"/dev/mapper/{name} is already open.")
    p = run(open_cmd(device, name), data=passphrase.encode(), timeout=300)
    if p.returncode == 2:
        return None
    if p.returncode != 0:
        raise CryptError("Unlock failed: " + _err(p, passphrase))
    run(["udevadm", "settle", "--timeout=10"], timeout=20)
    return f"/dev/mapper/{name}"


def close_device(name=MAPPER):
    p = run(["cryptsetup", "close", name], timeout=60)
    if p.returncode != 0:
        raise CryptError(f"Could not lock {name}: " + _err(p))


def luks_format(device, passphrase):
    check_passphrase(passphrase)
    p = run(format_cmd(device, pbkdf()), data=passphrase.encode(), timeout=600)
    if p.returncode != 0:
        raise CryptError("luksFormat failed: " + _err(p, passphrase))


def change_passphrase(device, old, new):
    """Replace the passphrase in the same key slot. Both secrets go through pipes, never through files or argv."""
    check_passphrase(new)
    r1, w1 = os.pipe()
    r2, w2 = os.pipe()
    try:
        os.write(w1, old.encode())
        os.close(w1)
        w1 = None
        os.write(w2, new.encode())
        os.close(w2)
        w2 = None
        p = run(["cryptsetup", "luksChangeKey", "--batch-mode", "--pbkdf", pbkdf(), *test_kdf_args(), "--key-file", f"/dev/fd/{r1}",
                 device, f"/dev/fd/{r2}"], pass_fds=(r1, r2), timeout=600)
    finally:
        for fd in (r1, r2, w1, w2):
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
    if p.returncode == 2:
        raise CryptError("The current passphrase is wrong. Nothing was changed.")
    if p.returncode != 0:
        raise CryptError("Changing the passphrase failed: " + _err(p, new))


def dump(device):
    p = run(["cryptsetup", "luksDump", device], timeout=60)
    if p.returncode != 0:
        raise CryptError("luksDump failed: " + _err(p))
    info = {"version": None, "label": None, "uuid": None, "pbkdf": []}
    for line in p.stdout.decode(errors="replace").splitlines():
        k, _, v = line.strip().partition(":")
        v = v.strip()
        if k == "Version" and info["version"] is None:
            info["version"] = v
        elif k == "Label":
            info["label"] = None if v == "(no label)" else v
        elif k == "UUID" and info["uuid"] is None:
            info["uuid"] = v
        elif k == "PBKDF":
            info["pbkdf"].append(v)
    return info


def mounted(path):
    p = run(["lsblk", "-nro", "MOUNTPOINTS", path], timeout=15)
    return any(x.strip() for x in p.stdout.decode().splitlines())


def require_safe_target(device):
    """Refuse anything except the one named block device, and never the running system."""
    check_device_path(device)
    try:
        if not stat.S_ISBLK(os.stat(device).st_mode):
            raise CryptError(f"{device} is not a block device.")
    except FileNotFoundError:
        raise CryptError(f"{device} does not exist.")
    real = os.path.realpath(device)
    if not real.startswith("/dev/"):
        raise CryptError(f"{device} does not resolve under /dev. Nothing was changed.")
    forbidden = boot_devices() | system_disks()
    chain = [real]
    chain += [os.path.realpath(c) for c in run(["lsblk", "-nso", "PATH", real], timeout=15).stdout.decode().split()]
    if any(c in forbidden for c in chain):
        raise CryptError(f"{device} is on the running system or the live boot medium. Refusing. Nothing was changed.")
    if mounted(real):
        raise CryptError(f"{device} is mounted. Unmount it first; nothing was changed.")


# ------------------------------------------------------------------ passphrase input (never echoed, never stored)

def read_secret(prompt, timeout=None, fin=None, fout=None):
    """One line from the terminal without echo. Returns None on timeout or end of input, '' when Enter alone."""
    fin = fin or sys.stdin
    fout = fout or sys.stderr
    fout.write(prompt)
    fout.flush()
    fd = fin.fileno()
    old = None
    if os.isatty(fd):
        old = termios.tcgetattr(fd)
        new = termios.tcgetattr(fd)
        new[3] &= ~termios.ECHO
        termios.tcsetattr(fd, termios.TCSAFLUSH, new)
    try:
        if timeout is not None:
            ready, _, _ = select.select([fd], [], [], timeout)
            if not ready:
                return None
        line = fin.readline()
        if line == "":
            return None
        return line.rstrip("\r\n")
    finally:
        if old is not None:
            termios.tcsetattr(fd, termios.TCSAFLUSH, old)
        fout.write("\n")
        fout.flush()


def passphrase_from_fd(fd):
    """Read a passphrase from an inherited file descriptor (automation/tests). One trailing newline is dropped."""
    chunks = []
    while True:
        b = os.read(fd, 4096)
        if not b:
            break
        chunks.append(b)
        if sum(map(len, chunks)) > MAX_PASSPHRASE + 2:
            raise CryptError("Passphrase input too long.")
    os.close(fd)
    s = b"".join(chunks).decode()
    return s[:-1] if s.endswith("\n") else s


def new_passphrase(args, what="the encrypted VICTORDATA"):
    if getattr(args, "passphrase_fd", None) is not None:
        return check_passphrase(passphrase_from_fd(args.passphrase_fd))
    a = read_secret(f"New passphrase for {what} (at least {MIN_PASSPHRASE} characters): ")
    b = read_secret("Type it again: ")
    return check_passphrase(a or "", b or "")


# ------------------------------------------------------------------ CLI

CYAN, MAGENTA, RESET = "\033[1;36m", "\033[1;35m", "\033[0m"


def pick(args, want_open=None):
    cs = candidates()
    if getattr(args, "device", None):
        real = os.path.realpath(args.device)
        cs = [c for c in cs if os.path.realpath(c["path"] or "") == real]
        if not cs:
            raise CryptError(f"{args.device} is not an encrypted VICTORDATA partition.")
    if want_open is not None:
        cs = [c for c in cs if c["open"] == want_open]
    return cs


def cmd_status(args):
    cs = candidates()
    out = {"encrypted": [], "console": read_state()}
    for c in cs:
        row = dict(c)
        try:
            info = dump(c["path"])
            row.update(luks_version=info["version"], pbkdf=info["pbkdf"])
        except CryptError:
            pass
        out["encrypted"].append(row)
    if args.json:
        print(json.dumps(out))
        return 0
    if not cs:
        print("No encrypted VICTORDATA partition is attached (an unencrypted VICTORDATA, if any, works as before).")
    for c in out["encrypted"]:
        print(f"{c['path']}  {'UNLOCKED as ' + c['mapper'] if c['open'] else 'LOCKED'}  LUKS{c.get('luks_version') or '?'}"
              f"  key derivation: {', '.join(c.get('pbkdf') or ['?'])}  {c['model']} {c['serial']}".rstrip())
    return 0


def post_unlock():
    """Hand over to the edition's storage discovery, which mounts /dev/mapper/victordata like any VICTORDATA."""
    lib = "/usr/local/lib/victorlinux"
    verb = "storage-auto" if os.path.isdir(os.path.join(lib, "victorlib")) else "persist-auto"
    priv = os.path.join(lib, "victor-priv")
    if os.path.exists(priv):
        p = run([priv, verb], timeout=180)
        print((p.stdout or b"").decode().strip() or _err(p))


def unlock_interactive(c, tries, timeout, fin=None, fout=None):
    """Ask up to 'tries' times. Returns 'unlocked', 'skipped', 'timeout' or 'failed'."""
    fout = fout or sys.stderr
    who = " ".join(x for x in (c["model"], c["serial"]) if x)
    for n in range(tries):
        p = read_secret(f"Passphrase for encrypted VICTORDATA on {c['path']}{' (' + who + ')' if who else ''}\n"
                        f"(press Enter to skip and use a temporary session): ", timeout, fin, fout)
        if p is None:
            return "timeout"
        if p == "":
            return "skipped"
        m = open_device(c["path"], p)
        del p
        if m:
            return "unlocked"
        fout.write(f"{MAGENTA}Wrong passphrase.{RESET} {tries - n - 1} attempt(s) left.\n")
        fout.flush()
    return "failed"


def open_console():
    """The physical console, opened only when there is actually a question to ask."""
    for path in ("/dev/tty1", "/dev/console"):
        try:
            fd = os.open(path, os.O_RDWR | os.O_NOCTTY)
        except OSError:
            continue
        return os.fdopen(fd, "r+", buffering=1)
    return None


def cmd_console(args):
    """Boot prompt on the physical console. Never fails the boot.

    If the initramfs hook already recorded a decision in /run, this does not ask again.
    """
    prior = read_state()
    if prior.get("state") in DECIDED and not args.force:
        return 0
    try:
        cs = candidates()
    except CryptError as e:
        print(str(e), file=sys.stderr)
        return 0
    locked = [c for c in cs if not c["open"]]
    if not locked:
        if cs:
            write_state(state="unlocked", device=cs[0]["path"], uuid=cs[0]["uuid"], mapper=cs[0]["mapper"])
        return 0
    if len(cs) > 1:
        write_state(state="ambiguous", message="Several encrypted VICTORDATA drives are attached; unplug the others or "
                                               "run 'sudo victor-datacrypt unlock --device /dev/...'.")
        print("Several encrypted VICTORDATA drives are attached; not guessing. Using a temporary session.", file=sys.stderr)
        return 0
    c = locked[0]
    con = open_console()
    fin = fout = con
    timeout = cmdline_timeout(args.timeout)
    try:
        (fout or sys.stderr).write(f"\n{CYAN}VictorLinux{RESET}: your data partition is {MAGENTA}encrypted{RESET}.\n")
        try:
            res = unlock_interactive(c, args.tries, timeout, fin, fout)
        except CryptError as e:
            (fout or sys.stderr).write(str(e) + "\n")
            res = "failed"
        write_state(state=res, device=c["path"], uuid=c["uuid"], mapper=f"/dev/mapper/{MAPPER}" if res == "unlocked" else None,
                    message={"unlocked": "Encrypted VICTORDATA unlocked.",
                             "skipped": "Passphrase skipped. Temporary session: nothing will be saved.",
                             "timeout": "No passphrase entered. Temporary session: nothing will be saved.",
                             "failed": "Passphrase not accepted. Temporary session: nothing will be saved."}[res])
        (fout or sys.stderr).write({"unlocked": f"{CYAN}Unlocked.{RESET} Your data will be used.\n",
                                    "skipped": "Skipped. Temporary session: nothing will be saved.\n",
                                    "timeout": "No answer. Temporary session: nothing will be saved.\n",
                                    "failed": "Not unlocked. Temporary session: nothing will be saved.\n"}[res])
    finally:
        if con is not None:
            con.close()
    return 0


def cmd_unlock(args):
    cs = pick(args, want_open=False)
    if not cs:
        print("Nothing to unlock: no locked encrypted VICTORDATA partition is attached.")
        return 0
    if len(cs) > 1:
        raise CryptError("Several encrypted VICTORDATA partitions are attached; pick one with --device.")
    if args.passphrase_fd is not None:
        pw = passphrase_from_fd(args.passphrase_fd)
        opened = open_device(cs[0]["path"], pw)
        del pw
        res = "unlocked" if opened else "failed"
    else:
        res = unlock_interactive(cs[0], args.tries, None)
    if res != "unlocked":
        print("Not unlocked; nothing changed.")
        return 1
    write_state(state="unlocked", device=cs[0]["path"], uuid=cs[0]["uuid"], mapper=f"/dev/mapper/{MAPPER}")
    if not args.no_mount:
        post_unlock()
    return 0


def cmd_lock(args):
    cs = pick(args, want_open=True)
    if not cs:
        print("Nothing to lock.")
        return 0
    for c in cs:
        if mounted(c["mapper"]):
            raise CryptError(f"{c['mapper']} is still mounted. Close the apps that use it and unmount it first.")
        close_device(os.path.basename(c["mapper"]))
        print(f"Locked {c['path']}.")
    return 0


def cmd_change(args):
    cs = pick(args)
    if len(cs) != 1:
        raise CryptError("Attach exactly one encrypted VICTORDATA partition, or pick one with --device.")
    dev = cs[0]["path"]
    if args.passphrase_fd is not None:
        if args.new_passphrase_fd is None:
            raise CryptError("--passphrase-fd needs --new-passphrase-fd.")
        old = passphrase_from_fd(args.passphrase_fd)
        new = check_passphrase(passphrase_from_fd(args.new_passphrase_fd))
    else:
        old = read_secret(f"Current passphrase for {dev}: ") or ""
        new = new_passphrase(argparse.Namespace(passphrase_fd=None))
    change_passphrase(dev, old, new)
    print(f"Passphrase changed for {dev}. The old one no longer unlocks it.")
    return 0


def mkfs_and_tree(mapper, tree, uid):
    p = run(["mkfs.ext4", "-q", "-F", "-L", LABEL, "-m", "0", "-E", "lazy_itable_init=1", mapper], timeout=1800)
    if p.returncode != 0:
        raise CryptError("mkfs.ext4 failed: " + _err(p))
    if tree != "arch":
        return
    mp = tempfile.mkdtemp(prefix="victordata-")
    try:
        p = run(["mount", mapper, mp], timeout=60)
        if p.returncode != 0:
            raise CryptError("mount failed: " + _err(p))
        try:
            for s in ARCH_TREE:
                os.makedirs(os.path.join(mp, "victorlinux", s), exist_ok=True)
            for root, _dirs, _files in os.walk(os.path.join(mp, "victorlinux")):
                os.chown(root, uid, uid)
            os.chmod(os.path.join(mp, "victorlinux", "config"), 0o700)
        finally:
            os.sync()
            run(["umount", mp], timeout=60)
    finally:
        os.rmdir(mp)


def cmd_format(args):
    """Turn a NEW, empty data partition into LUKS2 + ext4 VICTORDATA. Called by the stick-creation tools."""
    check_device_path(args.device)
    check_confirmation(args.confirm, args.device)
    require_safe_target(args.device)
    pw = new_passphrase(args)
    name = f"victordata-new-{os.getpid()}"
    luks_format(args.device, pw)
    m = open_device(args.device, pw, name)
    del pw
    if not m:
        raise CryptError("The new container did not accept its passphrase.")
    try:
        mkfs_and_tree(m, args.tree, args.uid)
    finally:
        close_device(name)
    info = dump(args.device)
    print(f"Encrypted VICTORDATA created on {args.device}: LUKS{info['version']}, key derivation {', '.join(info['pbkdf'])}, "
          f"label {info['label']}.")
    return 0


def fs_sizes(device):
    p = run(["dumpe2fs", "-h", device], timeout=60)
    kv = {}
    for line in p.stdout.decode(errors="replace").splitlines():
        k, _, v = line.partition(":")
        kv[k.strip()] = v.strip()
    try:
        bs = int(kv["Block size"])
        return int(kv["Free blocks"]) * bs, int(kv["Block count"]) * bs, bs
    except (KeyError, ValueError):
        raise CryptError(f"{device} does not look like an ext4 filesystem.")


def cmd_migrate(args):
    """Encrypt an EXISTING unencrypted VICTORDATA in place (explicit, separate, needs free space). Back up first."""
    dev = args.device
    check_device_path(dev)
    check_confirmation(args.confirm, dev)
    require_safe_target(dev)
    b = run(["blkid", "-p", "-o", "export", dev], timeout=30)
    kv = dict(x.split("=", 1) for x in b.stdout.decode(errors="replace").splitlines() if "=" in x)
    if kv.get("TYPE") == "crypto_LUKS":
        raise CryptError(f"{dev} is already encrypted.")
    if kv.get("TYPE") != "ext4" or kv.get("LABEL") not in DATA_LABELS:
        raise CryptError(f"{dev} is not an ext4 VICTORDATA/TORIDATA partition; only those can be migrated.")
    p = run(["e2fsck", "-f", "-p", dev], timeout=3600)
    if p.returncode not in (0, 1):
        raise CryptError("The filesystem has errors; repair it (e2fsck) and back it up before migrating. Nothing was changed.")
    free, size, bs = fs_sizes(dev)
    if free < MIGRATE_MIN_FREE + HEADER_MIB * 2**20:
        raise CryptError(f"Not enough free space: the filesystem needs at least {(MIGRATE_MIN_FREE >> 20) + HEADER_MIB} MiB free "
                         "for the encryption header. Free some space first. Nothing was changed.")
    pw = new_passphrase(args)
    target_blocks = (size - HEADER_MIB * 2**20) // bs
    p = run(["resize2fs", dev, str(target_blocks)], timeout=7200)
    if p.returncode != 0:
        raise CryptError("Shrinking the filesystem for the header failed; nothing was encrypted: " + _err(p))
    print(f"Encrypting {dev} in place. Do not unplug the drive or power off. If interrupted, run "
          f"'cryptsetup reencrypt --resume-only {dev}' with the same passphrase.", file=sys.stderr)
    p = run(migrate_cmd(dev, pbkdf()), data=pw.encode(), timeout=None)
    if p.returncode != 0:
        raise CryptError("In-place encryption failed: " + _err(p, pw) + f". Try: cryptsetup reencrypt --resume-only {dev}")
    name = f"victordata-mig-{os.getpid()}"
    m = open_device(dev, pw, name)
    del pw
    if not m:
        raise CryptError("Encrypted, but the passphrase did not open it afterwards. Do not format; get help.")
    try:
        run(["e2fsck", "-f", "-p", m], timeout=3600)
        g = run(["resize2fs", m], timeout=7200)      # grow back into the space the header did not use
        if g.returncode != 0:
            print("Note: could not grow the filesystem afterwards: " + _err(g), file=sys.stderr)
        chk = run(["e2fsck", "-n", m], timeout=3600)
        if chk.returncode != 0:
            raise CryptError("The encrypted filesystem check reported problems; check it before use.")
    finally:
        close_device(name)
    print(f"{dev} is now encrypted (LUKS2). Your files were kept. Next boot will ask for the passphrase.")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="victor-datacrypt", description="Encrypted VICTORDATA (LUKS2) for VictorLinux.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("status", help="show encrypted VICTORDATA partitions (read-only)")
    s.add_argument("--json", action="store_true")
    s = sub.add_parser("console", help="boot prompt on the physical console (used by the boot service)")
    s.add_argument("--timeout", type=int, default=120)
    s.add_argument("--tries", type=int, default=3)
    s.add_argument("--force", action="store_true", help=argparse.SUPPRESS)
    s = sub.add_parser("unlock", help="ask for the passphrase and start using the data partition")
    s.add_argument("--device")
    s.add_argument("--tries", type=int, default=3)
    s.add_argument("--no-mount", action="store_true")
    s.add_argument("--passphrase-fd", type=int, help=argparse.SUPPRESS)
    s = sub.add_parser("lock", help="lock an unlocked, unmounted encrypted VICTORDATA")
    s.add_argument("--device")
    s = sub.add_parser("change-passphrase", help="change the passphrase (needs the current one)")
    s.add_argument("--device")
    s.add_argument("--passphrase-fd", type=int, help=argparse.SUPPRESS)
    s.add_argument("--new-passphrase-fd", type=int, help=argparse.SUPPRESS)
    s = sub.add_parser("format", help="FORMAT a new, empty data partition as encrypted VICTORDATA (erases it)")
    s.add_argument("--device", required=True)
    s.add_argument("--confirm", required=True, help="exactly: ENCRYPT <device>")
    s.add_argument("--passphrase-fd", type=int)
    s.add_argument("--tree", choices=("arch", "none"), default="none")
    s.add_argument("--uid", type=int, default=1000)
    s = sub.add_parser("migrate", help="encrypt an existing unencrypted VICTORDATA in place (back up first)")
    s.add_argument("--device", required=True)
    s.add_argument("--confirm", required=True, help="exactly: ENCRYPT <device>")
    s.add_argument("--passphrase-fd", type=int)
    a = ap.parse_args(argv)
    if os.geteuid() != 0:
        print("victor-datacrypt needs root: run it with sudo.", file=sys.stderr)
        return 2
    fn = {"status": cmd_status, "console": cmd_console, "unlock": cmd_unlock, "lock": cmd_lock,
          "change-passphrase": cmd_change, "format": cmd_format, "migrate": cmd_migrate}[a.cmd]
    try:
        return fn(a)
    except CryptError as e:
        print("ERROR: " + str(e), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nCancelled.", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
