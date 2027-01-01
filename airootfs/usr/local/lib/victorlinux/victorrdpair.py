#!/usr/bin/env python3
"""rustdeskv: run RustDeskV from a command line, and pair your own devices.

Works on a Linux PC (with or without a screen) and in Termux on an Android phone. Standard library only.

  rustdeskv status                     what this device is and what it is set up to do
  rustdeskv server                     show the server this device uses
  rustdeskv server set HOST KEY [--relay HOST]
                                       use your own server (PC: sudo; phone: remembered for pairing codes)
  rustdeskv id                         show this device's RustDeskV ID
  rustdeskv id set ID                  phone only: remember the ID that the app shows
  rustdeskv password                   PC: choose the password others need to control this computer
  rustdeskv host on|off                PC: let paired devices reach this computer, or stop
  rustdeskv code --name NAME           print this device's pairing code (it holds no password)
  rustdeskv pair CODE                  pair with another device, after you confirm it
  rustdeskv list                       paired devices
  rustdeskv unpair NAME|ID             remove a paired device
  rustdeskv lock off                   PC: stop limiting this computer to paired devices
  rustdeskv connect NAME|ID [--terminal|--files]
                                       open a session (the picture opens in the app, not in the terminal)

Pairing is done on each device: run `code` on one, `pair` on the other, then the other way round.
On a PC run `sudo rustdeskv pair CODE` so that only paired devices can control that computer.
A pairing limits WHO may try; the password still decides who gets in. A device ID is reported by the
connecting device, so it is not proof of identity. After you remove a device you no longer trust,
change the password too.
"""
import base64
import binascii
import contextlib
import getpass
import json
import os
import re
import secrets
import shutil
import subprocess
import sys

PREFIX = "RDV1."
APP_ID = "com.victorious.rustdeskv"          # Android package of the RustDeskV app
UNIT = "rustdesk"                            # systemd unit of the Linux package
PROG = os.environ.get("RUSTDESKV_PROG", "rustdeskv")   # VictorLinux runs this as `victor-rustdeskv`
MIN_VERSION = (1, 5, 3)                      # first version we checked for ID whitelisting
MIN_PASSWORD = 10
NONE_PAIRED = "none-paired-"                 # whitelist entry that keeps an emptied list closed

ID_RE = re.compile(r"(?:[0-9]{6,16}|[A-Za-z][A-Za-z0-9_-]{5,15})\Z")   # no '*', no leading '-'
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,31}\Z")
HOST_RE = re.compile(r"[A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?(:[0-9]{1,5})?\Z")
KEY_RE = re.compile(r"[A-Za-z0-9+/]{43}=\Z")                            # 32-byte Ed25519 public key


class Failure(Exception):
    pass


# ---------------------------------------------------------------- where we are

def is_phone():
    return "com.termux" in os.environ.get("PREFIX", "")


def is_root():
    return hasattr(os, "geteuid") and os.geteuid() == 0


def victorlinux_tool():
    return shutil.which("victor-rustdeskv")


def run(argv, **kw):
    try:
        return subprocess.run(argv, capture_output=True, text=True, timeout=60, **kw)
    except FileNotFoundError:
        raise Failure(f"{argv[0]} is not installed")
    except subprocess.TimeoutExpired:
        raise Failure(f"{argv[0]} did not answer")


def need_pc(what):
    if is_phone():
        raise Failure(f"{what} is set in the RustDeskV app on a phone; Termux cannot change the app.")


def need_root(what):
    if not is_root():
        raise Failure(f"{what} needs administrator rights. Run the same command with sudo.")


def need_terminal(what):
    """Pairing and unlocking are the owner's own decision, so a script or an agent cannot confirm them."""
    if not sys.stdin.isatty():
        raise Failure(f"{what} must be confirmed by you in a terminal.")


def confirm(question):
    return input(question + " [y/N] ").strip().lower() in ("y", "yes")


# ---------------------------------------------------------------- saved state (no secrets)

def home():
    """The owner's home, also under sudo, so that `connect` later sees what `sudo pair` saved."""
    user = os.environ.get("SUDO_USER")
    if is_root() and user and user != "root":
        path = os.path.expanduser("~" + user)
        if not path.startswith("~"):
            return path
    return os.path.expanduser("~")


def state_path():
    return os.environ.get("RUSTDESKV_STATE") or os.path.join(home(), ".config", "rustdeskv-cli", "state.json")


@contextlib.contextmanager
def as_owner():
    """Under sudo, touch the owner's files with the owner's rights, so a link placed there cannot be abused."""
    uid, gid = os.environ.get("SUDO_UID"), os.environ.get("SUDO_GID")
    if not (is_root() and uid and gid and not os.environ.get("RUSTDESKV_STATE")):
        yield
        return
    old_uid, old_gid = os.geteuid(), os.getegid()
    os.setegid(int(gid))
    os.seteuid(int(uid))
    try:
        yield
    finally:
        os.seteuid(old_uid)
        os.setegid(old_gid)


def load_state():
    try:
        with as_owner(), open(state_path()) as f:
            data = json.load(f)
    except FileNotFoundError:
        data = {}
    except (OSError, ValueError) as e:
        raise Failure(f"cannot read {state_path()}: {e}")
    if not isinstance(data, dict):
        raise Failure(f"{state_path()} is damaged")
    data.setdefault("paired", {})
    data.setdefault("server", {})
    data.setdefault("id", "")
    return data


def save_state(data):
    path = state_path()
    tmp = path + ".tmp"
    with as_owner():
        os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, path)


# ---------------------------------------------------------------- the RustDeskV program (PC)

def rustdesk(*args, stdin=None):
    r = run(["rustdesk", *args], input=stdin)
    out = r.stdout.strip()
    if r.returncode != 0 or "administrative privileges required" in out or "Settings are disabled" in out:
        raise Failure(f"RustDeskV refused: {out or r.stderr.strip() or 'no reason given'}")
    return out


def version():
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", rustdesk("--version"))
    return tuple(int(x) for x in m.groups()) if m else (0, 0, 0)


def get_option(key):
    out = rustdesk("--option", key)
    if "\n" in out:
        raise Failure(f"could not read the {key} setting")
    return out


def set_option(key, value):
    rustdesk("--option", key, value)
    if get_option(key) != value:
        start = "victor-rustdeskv setup" if victorlinux_tool() else f"sudo {PROG} host on"
        raise Failure(f"RustDeskV did not keep the {key} setting. Is the service running? ({start})")


def whitelist():
    return [x.strip() for x in get_option("id-whitelist").split(",") if x.strip()]


def set_whitelist(ids):
    set_option("id-whitelist", ",".join(ids))


def lock_to(peer):
    """Add one ID to the allowed list, keeping entries the owner added by hand."""
    if version() < MIN_VERSION:
        raise Failure("this RustDeskV is too old to limit connections by ID (needs 1.5.3 or newer)")
    ids = [x for x in whitelist() if not x.startswith(NONE_PAIRED)]
    if peer not in ids:
        ids.append(peer)
    set_whitelist(ids)


def drop_from_lock(peer):
    """Remove one ID. An emptied list would admit every ID again, so it keeps a random entry instead."""
    ids = whitelist()
    if peer not in ids:
        return False
    ids = [x for x in ids if x != peer]
    set_whitelist(ids or [NONE_PAIRED + secrets.token_hex(12)])
    return True


# ---------------------------------------------------------------- server and codes

def check_server(host, key, relay):
    for label, value in (("server", host), ("relay", relay)):
        if not HOST_RE.match(value):
            raise Failure(f"{label} must be a name or IPv4 address, optionally with :port")
        bare = value.split(":")[0].lower().rstrip(".")
        if bare == "rustdesk.com" or bare.endswith(".rustdesk.com"):
            raise Failure("RustDesk's public servers are not used. Give your own server.")
    if not KEY_RE.match(key):
        raise Failure("the key is your server's public key (44 characters ending in =)")


def same_server(a, b):
    def plain(value):
        value = value.lower()
        return value[:-len(":21116")] if value.endswith(":21116") else value
    return plain(a) == plain(b)


def my_server(state):
    """(server, relay, key) this device uses. Empty strings when unknown."""
    if not is_phone() and is_root() and shutil.which("rustdesk"):
        return (get_option("custom-rendezvous-server"), get_option("relay-server"), get_option("key"))
    s = state["server"]
    return (s.get("s", ""), s.get("r", ""), s.get("k", ""))


def my_id(state):
    if is_phone():
        return state["id"]
    out = rustdesk("--get-id") if shutil.which("rustdesk") else ""
    return out.replace(" ", "") if ID_RE.match(out.replace(" ", "")) else ""


def make_code(name, ident, server, relay, key):
    body = json.dumps({"n": name, "i": ident, "s": server, "r": relay, "k": key}, separators=(",", ":"))
    return PREFIX + base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")


def read_code(code):
    """A code comes from outside this device, so every field is checked."""
    code = code.strip()
    if not code.startswith(PREFIX) or len(code) > 2048:
        raise Failure("that is not a RustDeskV pairing code")
    body = code[len(PREFIX):]
    try:
        data = json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)).decode())
        name, ident, server, relay, key = (data[k] for k in ("n", "i", "s", "r", "k"))
    except (binascii.Error, ValueError, KeyError, TypeError):
        raise Failure("the pairing code is damaged")
    if not all(isinstance(x, str) for x in (name, ident, server, relay, key)):
        raise Failure("the pairing code is damaged")
    if not NAME_RE.match(name) or not ID_RE.match(ident):
        raise Failure("the pairing code holds a bad name or ID")
    if server or key or relay:
        check_server(server, key, relay or server)
    return {"name": name, "id": ident, "server": server, "relay": relay, "key": key}


# ---------------------------------------------------------------- commands

def cmd_status(args, state):
    print("This device:", "Android phone (Termux)" if is_phone() else "Linux computer")
    if is_phone():
        print("  RustDeskV ID:", state["id"] or f"not recorded ({PROG} id set ID)")
        print("  Screen sharing and control are switched on in the app. A command line cannot grant them.")
    elif shutil.which("rustdesk"):
        print("  RustDeskV:", ".".join(map(str, version())))
        print("  RustDeskV ID:", my_id(state) or "not available yet")
        if shutil.which("systemctl"):
            unit = "victor-rustdeskv" if victorlinux_tool() else UNIT
            print("  host service:", run(["systemctl", "is-active", unit]).stdout.strip() or "unknown")
        if is_root():
            ids = whitelist()
            locked = [x for x in ids if not x.startswith(NONE_PAIRED)]
            print("  who may try to control this computer:",
                  "anyone with the password" if not ids else ", ".join(locked) or "nobody")
        else:
            print("  (run with sudo to see who may control this computer)")
    else:
        print("  RustDeskV is not installed")
    server = my_server(state)[0]
    print("  server:", server or "not set")
    print("  paired devices:", len(state["paired"]))
    return 0


def cmd_server(args, state):
    if not args:
        server, relay, key = my_server(state)
        print("server:", server or "not set")
        print("relay: ", relay or "same as server" if server else "not set")
        print("key:   ", key or "not set")
        return 0
    relay = ""
    if len(args) == 5 and args[3] == "--relay":
        relay, args = args[4], args[:3]
    if len(args) != 3 or args[0] != "set":
        raise Failure(f"usage: {PROG} server set HOST KEY [--relay HOST]")
    host, key = args[1], args[2]
    relay = relay or host
    check_server(host, key, relay)
    if is_phone():
        print("Remembered for pairing codes. Also enter it in the app: Settings > ID/Relay server")
        print("(or scan the server's QR code there). Termux cannot change the app.")
    else:
        if victorlinux_tool():
            raise Failure("on VictorLinux use victor-rustdeskv server on, or edit "
                          "/etc/victorlinux/rustdeskv-relay.conf")
        need_root("Changing the server")
        for option, value in (("custom-rendezvous-server", host), ("relay-server", relay), ("key", key),
                              ("api-server", "")):
            set_option(option, value)
        print("This computer now uses", host)
    state["server"] = {"s": host, "r": relay, "k": key}
    save_state(state)
    return 0


def cmd_id(args, state):
    if not args:
        ident = my_id(state)
        if not ident:
            raise Failure(f"no ID yet. On a phone: {PROG} id set ID (the app shows it)")
        print(ident)
        return 0
    if len(args) != 2 or args[0] != "set":
        raise Failure(f"usage: {PROG} id set ID")
    if not is_phone():
        raise Failure("a computer reports its own ID; there is nothing to set")
    ident = args[1].replace(" ", "")
    if not ID_RE.match(ident):
        raise Failure("that is not a RustDeskV ID")
    state["id"] = ident
    save_state(state)
    print("Saved.")
    return 0


def cmd_password(args, state):
    need_pc("The password")
    if victorlinux_tool():
        return subprocess.call([victorlinux_tool(), "setup"])
    need_root("Setting the password")
    need_terminal("A new password")
    password = getpass.getpass(f"New password ({MIN_PASSWORD}+ characters): ")
    if getpass.getpass("Repeat password: ") != password:
        raise Failure("the two entries differ; nothing was changed")
    if len(password) < MIN_PASSWORD or len(set(password)) < 4 or password.startswith("-") or not password.isprintable():
        raise Failure(f"use at least {MIN_PASSWORD} characters that are hard to guess, not starting with '-'")
    # RustDesk's own command takes the password as an argument, so it is briefly visible in the process list.
    r = run(["rustdesk", "--password", password])
    if r.returncode != 0 or "Done" not in r.stdout:
        raise Failure(f"RustDeskV did not accept the password. Is the service running? (sudo {PROG} host on)")
    print("Password set.")
    return 0


def cmd_host(args, state):
    if args not in (["on"], ["off"]):
        raise Failure(f"usage: {PROG} host on|off")
    need_pc("Screen sharing")
    if victorlinux_tool():
        return subprocess.call([victorlinux_tool(), "setup" if args == ["on"] else "disable"])
    need_root("Starting or stopping the host")
    r = run(["systemctl", "enable" if args == ["on"] else "disable", "--now", UNIT])
    if r.returncode != 0:
        raise Failure(r.stderr.strip() or "systemctl failed")
    print(f"Host is on. Set a password: sudo {PROG} password" if args == ["on"] else "Host is off.")
    return 0


def cmd_code(args, state):
    if len(args) != 2 or args[0] != "--name" or not NAME_RE.match(args[1]):
        raise Failure(f"usage: {PROG} code --name NAME (letters, digits, . _ -, no spaces)")
    ident = my_id(state)
    if not ident:
        raise Failure(f"no ID yet. On a phone: {PROG} id set ID (the app shows it)")
    server, relay, key = my_server(state)
    if server:
        check_server(server, key, relay or server)
    else:
        print("Note: no server is recorded here, so the code carries none "
              "(PC: run with sudo to include it).", file=sys.stderr)
        relay = key = ""
    print(make_code(args[1], ident, server, relay, key))
    return 0


def cmd_pair(args, state):
    if len(args) != 1:
        raise Failure(f"usage: {PROG} pair CODE")
    need_terminal("Pairing")
    peer = read_code(args[0])
    server, _, key = my_server(state)
    if server and peer["server"] and not (same_server(server, peer["server"]) and key == peer["key"]):
        raise Failure(f"that device uses another server ({peer['server']}). Both must use the same server and key.")
    old = state["paired"].get(peer["name"])
    if old and old["id"] != peer["id"]:
        raise Failure(f"{peer['name']} is already paired with another ID; remove it first")
    can_lock = not is_phone() and is_root() and shutil.which("rustdesk")
    print(f"Device: {peer['name']}\nID:     {peer['id']}\nServer: {peer['server'] or 'not given'}")
    if can_lock:
        print("After this, only paired devices (and IDs already on your list) may try to control this computer.")
    if not confirm("Pair with this device?"):
        print("Nothing was changed.")
        return 1
    if can_lock:
        lock_to(peer["id"])
    state["paired"][peer["name"]] = {"id": peer["id"], "server": peer["server"]}
    save_state(state)
    print(f"Paired with {peer['name']}.")
    if not server and peer["server"]:
        print("This device has no server recorded. If it is yours, set it:\n"
              f"  {PROG} server set {peer['server']} {peer['key']} --relay {peer['relay'] or peer['server']}")
    if is_phone():
        print(f"To let only paired devices control this phone, add {peer['id']} in the app under "
              "Settings > ID whitelisting.")
    elif not can_lock:
        print(f"To let only paired devices control THIS computer, run: sudo {PROG} pair {args[0]}")
    return 0


def find(state, wanted):
    if wanted in state["paired"]:
        return wanted, state["paired"][wanted]["id"]
    for name, device in state["paired"].items():
        if device["id"] == wanted:
            return name, wanted
    return None, None


def cmd_list(args, state):
    allowed = whitelist() if not is_phone() and is_root() and shutil.which("rustdesk") else []
    for name, device in sorted(state["paired"].items()):
        note = "  may control this computer" if device["id"] in allowed else ""
        print(f"{name:<24} {device['id']}{note}")
    known = {d["id"] for d in state["paired"].values()}
    others = [x for x in allowed if x not in known and not x.startswith(NONE_PAIRED)]
    for ident in others:
        print(f"{'(added in the app)':<24} {ident}  may control this computer")
    if not state["paired"] and not others:
        print("No paired devices.")
    return 0


def cmd_unpair(args, state):
    if len(args) != 1:
        raise Failure(f"usage: {PROG} unpair NAME|ID")
    name, ident = find(state, args[0])
    ident = ident or (args[0] if ID_RE.match(args[0]) else None)
    if not ident:
        raise Failure("no such paired device")
    unlocked = False
    if not is_phone() and shutil.which("rustdesk"):
        # Removing the name but leaving the ID allowed would only look like a removal.
        need_root("Removing a device from a computer")
        unlocked = drop_from_lock(ident)
    if not name and not unlocked:
        raise Failure("no such paired device")
    if name:
        del state["paired"][name]
        save_state(state)
    print("Removed", name or ident)
    if is_phone():
        print(f"Also remove {ident} in the app under Settings > ID whitelisting.")
    print("A session that is already open stays open; close it in RustDeskV.")
    print("If you no longer trust that device, change the password too.")
    return 0


def cmd_lock(args, state):
    if args != ["off"]:
        raise Failure(f"usage: {PROG} lock off")
    need_pc("ID whitelisting")
    need_root("Unlocking")
    need_terminal("Unlocking")
    if not confirm("Let any ID try the password on this computer again?"):
        print("Nothing was changed.")
        return 1
    set_whitelist([])
    print("Unlocked. The password is now the only limit.")
    return 0


def cmd_connect(args, state):
    modes = {"--terminal": "terminal", "--files": "file-transfer"}
    picked = [a for a in args if a in modes]
    names = [a for a in args if a not in modes]
    if len(names) != 1 or len(picked) > 1:
        raise Failure(f"usage: {PROG} connect NAME|ID [--terminal|--files]")
    _, ident = find(state, names[0])
    # Only a number is taken as an unpaired ID, so a mistyped name never turns into a connection to a stranger.
    ident = ident or (names[0] if names[0].isdigit() and ID_RE.match(names[0]) else None)
    if not ident:
        raise Failure("no such paired device")
    mode = modes[picked[0]] if picked else ""
    if is_phone():
        # The ID goes in the path: a link's host part is lower-cased, which would break a custom ID.
        link = f"rustdesk://{mode or 'connect'}/{ident}"
        r = run(["am", "start", "-a", "android.intent.action.VIEW", "-d", link, "-p", APP_ID])
        if r.returncode != 0 or any(line.startswith("Error") for line in (r.stdout + r.stderr).splitlines()):
            raise Failure("could not open RustDeskV. Is it installed? Is Termux on screen?")
        print("Opening in RustDeskV.")
        return 0
    if not (os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY")):
        raise Failure("this computer has no screen, and RustDeskV has no text-only viewer. "
                      "Connect from a device with a screen, or use SSH.")
    if not shutil.which("rustdesk"):
        raise Failure("RustDeskV is not installed")
    flag = "--" + mode if mode else "--connect"
    subprocess.Popen(["rustdesk", flag, ident], start_new_session=True)
    print("Opening in RustDeskV.")
    return 0


COMMANDS = {"status": cmd_status, "server": cmd_server, "id": cmd_id, "password": cmd_password,
            "host": cmd_host, "code": cmd_code, "pair": cmd_pair, "list": cmd_list, "unpair": cmd_unpair,
            "lock": cmd_lock, "connect": cmd_connect}
NO_ARGUMENTS = ("status", "password", "list")


def main(argv):
    if not argv or argv[0] in ("-h", "--help", "help"):
        print(__doc__)
        return 0
    command, args = argv[0], argv[1:]
    if command not in COMMANDS or (args and command in NO_ARGUMENTS):
        print(__doc__, file=sys.stderr)
        return 2
    try:
        return COMMANDS[command](args, load_state())
    except Failure as e:
        print(f"{PROG}:", e, file=sys.stderr)
        return 1
    except (EOFError, KeyboardInterrupt):
        print(f"\nStopped; check `{PROG} list` and `{PROG} status`.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
