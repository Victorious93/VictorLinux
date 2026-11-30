"""Owner-driven portable PC connection workflow. No second scheduler or listener."""
import argparse
import ipaddress
import json
import subprocess
import sys

MESH = "/usr/local/bin/victor-mesh"
RUSTDESK = "/usr/local/bin/victor-rustdeskv"
SSH = "/usr/bin/ssh"
NETWORKS = (ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48"))

class NodeError(RuntimeError):
    pass

def command(argv, capture=False):
    result = subprocess.run(argv, text=True, capture_output=capture, timeout=30 if capture else None)
    if result.returncode:
        raise NodeError("Command failed: " + argv[0] + " (exit " + str(result.returncode) + ")")
    return result.stdout if capture else None

def mesh_status(run=command):
    data = json.loads(run([MESH, "--json", "status"], capture=True))
    if not isinstance(data, dict) or not isinstance(data.get("peers"), list):
        raise NodeError("Invalid mesh status")
    return data

def mesh_address(value):
    try:
        addr = ipaddress.ip_address(value)
    except (ValueError, TypeError):
        raise NodeError("Use the exact mesh IP, not a hostname or a LAN address")
    if not any(addr in net for net in NETWORKS):
        raise NodeError("Address is outside the supported mesh ranges")
    return str(addr)

def summary(data):
    return {"installed": bool(data.get("installed")), "joined": bool(data.get("joined")),
            "connected": data.get("backend") == "Running",
            "identity_persistent": bool(data.get("state_persistent")),
            "hostname": data.get("hostname"), "mesh_ips": data.get("mesh_ips", []),
            "ssh_requested": bool((data.get("toggles") or {}).get("ssh")),
            "ssh_verified": False, "desktop_verified": False,
            "peer_count": len(data["peers"]),
            "note": "Network visibility is not proof of remote service availability."}

def peer_target(data, value):
    ip = mesh_address(value)
    if data.get("backend") != "Running":
        raise NodeError("Connect this machine to the mesh first")
    matches = [p for p in data["peers"] if any(
        _same_address(x, ip) for x in p.get("ips", []))]
    if len(matches) != 1 or not matches[0].get("online"):
        raise NodeError("No unique online peer matches that mesh IP")
    return ip

def _same_address(a, b):
    try:
        return mesh_address(a) == b
    except NodeError:
        return False

def ssh_args(ip):
    return [SSH, "-o", "StrictHostKeyChecking=yes", "-o", "PasswordAuthentication=no",
            "-o", "KbdInteractiveAuthentication=no", "-o", "ForwardAgent=no",
            "-o", "ClearAllForwardings=yes", "-o", "ConnectTimeout=10", "victor@" + ip]

def main(argv=None, run=command):
    ap = argparse.ArgumentParser(prog="victor-node", description="Owner-authorized VictorLinux mesh workstation workflow")
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("peers")
    j = sub.add_parser("enroll"); j.add_argument("--url", required=True); j.add_argument("--name", required=True)
    sub.add_parser("reconnect")
    sub.add_parser("disconnect")
    sub.add_parser("enable-ssh")
    sub.add_parser("disable-ssh")
    sub.add_parser("desktop-setup")
    sub.add_parser("desktop-status")
    sub.add_parser("desktop-stop")
    s = sub.add_parser("ssh"); s.add_argument("ip")
    a = ap.parse_args(argv)
    try:
        if a.action.startswith("desktop-"):
            run([RUSTDESK, {"desktop-setup": "setup", "desktop-status": "status", "desktop-stop": "disable"}[a.action]])
            return 0
        data = mesh_status(run)
        if a.action == "status":
            print(json.dumps(summary(data), indent=2))
        elif a.action == "peers":
            print(json.dumps({"connected": data.get("backend") == "Running",
                              "peers": data["peers"],
                              "note": "Mesh peers, not verified VictorLinux compute workers."}, indent=2))
        elif a.action == "enroll":
            if data.get("joined"):
                raise NodeError("Already enrolled. Reconnect instead; use victor-mesh leave deliberately to replace identity")
            # Existing Mesh helper handles validation and hidden key prompt.
            run([MESH, "join", "--url", a.url, "--name", a.name])
        elif a.action == "reconnect":
            if not data.get("joined"):
                raise NodeError("Enroll first")
            run([MESH, "up"])
        elif a.action == "disconnect":
            run([MESH, "down"])
            print("Mesh disconnected. RustDeskV is separate; use desktop-stop to disable that host.")
        elif a.action in ("enable-ssh", "disable-ssh"):
            if not data.get("joined"):
                raise NodeError("Enroll first")
            run([MESH, "set", "ssh", "on" if a.action == "enable-ssh" else "off"])
            if a.action == "enable-ssh":
                print("SSH requested; verify authorized keys, actual listener and connectivity before trusting it.")
        elif a.action == "ssh":
            run(ssh_args(peer_target(data, a.ip)))
        return 0
    except (NodeError, OSError, ValueError, subprocess.TimeoutExpired) as exc:
        print("ERROR: " + str(exc), file=sys.stderr)
        return 2

if __name__ == "__main__":
    sys.exit(main())
