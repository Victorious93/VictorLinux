"""Victorious <Victorious93@users.noreply.github.com> — opt-in Linux desktop helper."""
import argparse
import ipaddress
from pathlib import Path
import re
import subprocess
import time


def attached(interface, address):
    result = subprocess.run(["ip", "-4", "route", "get", address],
                            capture_output=True, text=True, check=False)
    fields = result.stdout.split()
    return (result.returncode == 0 and "via" not in fields and
            "dev" in fields and fields[fields.index("dev")+1:][:1] == [interface])


def verified(address):
    # Public host keys only. Never authenticate a user in the background.
    try:
        scan = subprocess.run(["ssh-keyscan", "-T", "3", "-t", "ed25519", address],
                              capture_output=True, text=True, timeout=5)
        pins = (Path.home() / ".ssh/nano_hosts").read_text().splitlines()
    except (OSError, subprocess.TimeoutExpired):
        return False
    return any(len(parts) == 3 and parts[:2] == [address, "ssh-ed25519"]
               and "victor-nano ssh-ed25519 " + parts[2] in pins
               for parts in map(str.split, scan.stdout.splitlines()))


def tick(opened, interface, user, address):
    if not attached(interface, address):
        return False
    if not opened and verified(address):
        script = Path(__file__).resolve().with_name("connect.sh")
        subprocess.run(["x-terminal-emulator", "-e", "sh", str(script), user, address],
                       check=True)
        return True
    return opened


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("interface")
    parser.add_argument("user")
    parser.add_argument("address", type=ipaddress.IPv4Address)
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z_][a-zA-Z0-9_-]*", args.user):
        parser.error("Invalid user")
    opened = False
    while True:
        opened = tick(opened, args.interface, args.user, str(args.address))
        time.sleep(3)


if __name__ == "__main__":
    main()
