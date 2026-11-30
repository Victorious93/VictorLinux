"""Owner-driven portable PC connection workflow. No second scheduler or listener."""
import argparse
import ipaddress
import json
import os
import platform
import re
import selectors
import shlex
import shutil
import subprocess
import time
from pathlib import Path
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

PC_TAGS = {"tag:victorlinux", "tag:victorlinux-pi"}

def pc_dashboard(data):
    """Mesh metadata is discovery only; never advertise verified worker capabilities."""
    connected = data.get("backend") == "Running"
    rows = []
    for peer in data.get("peers", []):
        tags = peer.get("tags") or []
        if not isinstance(tags, list) or not PC_TAGS.intersection(t for t in tags if isinstance(t, str)):
            continue
        ips = []
        for candidate in peer.get("ips") or []:
            try:
                ip = mesh_address(candidate)
            except NodeError:
                continue
            if ip not in ips:
                ips.append(ip)
        target = None
        if connected and peer.get("online") is True:
            for ip in ips:
                try:
                    target = peer_target(data, ip)
                    break
                except NodeError:
                    pass
        rows.append({"name": str(peer.get("name") or "Unnamed peer")[:128],
                     "os": str(peer.get("os") or "unknown")[:64],
                     "online": peer.get("online") is True and connected,
                     "ips": ips, "target": target,
                     "capability": "unverified_mesh_peer"})
    return {"connected": connected, "nodes": rows,
            "note": "Headscale tags and online status are not proof of remote service availability."}

def dashboard_target(data, ip):
    target = peer_target(data, ip)
    rows = pc_dashboard(data)["nodes"]
    if not any(r["target"] == target for r in rows):
        raise NodeError("Select a unique online VictorLinux-tagged peer from the current dashboard")
    return target

def launch_terminal(data, ip, which=shutil.which, spawn=subprocess.Popen):
    target = dashboard_target(data, ip)
    emu = next((which(name) for name in ("xfce4-terminal", "xterm", "foot", "alacritty")
                if which(name)), None)
    if not emu:
        raise NodeError("No terminal emulator available; use victor-node ssh " + target)
    args = ssh_args(target)
    argv = [emu, "-e", shlex.join(args)] if os.path.basename(emu) == "xfce4-terminal" else [emu, "-e", *args]
    spawn(argv, start_new_session=True)
    return {"message": "Terminal launched; SSH host-key and user authentication still must succeed."}

def launch_desktop(which=shutil.which, spawn=subprocess.Popen):
    exe = which("rustdesk")
    if not exe:
        raise NodeError("RustDeskV client is not installed")
    spawn([exe], start_new_session=True)
    return {"message": "RustDesk client launched. Enter the authorized remote ID and verify the private relay."}

def local_hardware():
    def read(path):
        try:
            return Path(path).read_text()[:512].strip()
        except OSError:
            return ""
    ram = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            m = re.fullmatch(r"(MemTotal|MemAvailable):\\s+(\\d+) kB", line)
            if m:
                ram[m[1]] = int(m[2]) * 1024
    except OSError:
        pass
    cpu = ""
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name") and ":" in line:
                cpu = line.split(":", 1)[1].strip()[:128]
                break
    except OSError:
        pass
    gpus = []
    for card in sorted(Path("/sys/class/drm").glob("card[0-9]*")):
        if not re.fullmatch(r"card[0-9]+", card.name):
            continue
        vendor, device = read(card / "device/vendor"), read(card / "device/device")
        vram = read(card / "device/mem_info_vram_total")
        if vendor and device:
            gpus.append({"card": card.name, "vendor_id": vendor, "device_id": device,
                         "vram_bytes": int(vram) if vram.isdecimal() and len(vram) <= 20 else None})
    disk = shutil.disk_usage("/")
    return {"schema": 1, "architecture": platform.machine(), "cpu": cpu,
            "logical_cpus": os.cpu_count(), "ram_total_bytes": ram.get("MemTotal"),
            "ram_available_bytes": ram.get("MemAvailable"), "root_total_bytes": disk.total,
            "root_free_bytes": disk.free, "gpus": gpus[:32],
            "note": "Root capacity may be the live overlay; GPU IDs do not prove AI acceleration."}

def capture_inventory(argv, timeout=20, limit=65536):
    """Read at most limit bytes from a remote peer; kill on timeout or excess."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as p:
        try:
            with selectors.DefaultSelector() as selector:
                selector.register(p.stdout, selectors.EVENT_READ)
                end = time.monotonic() + timeout
                buf = bytearray()
                while True:
                    remaining = end - time.monotonic()
                    if remaining <= 0 or not selector.select(remaining):
                        raise NodeError("Remote inventory timed out")
                    chunk = os.read(p.stdout.fileno(), min(8192, limit + 1 - len(buf)))
                    if not chunk:
                        break
                    buf.extend(chunk)
                    if len(buf) > limit:
                        raise NodeError("Remote inventory exceeded size limit")
                if p.wait(timeout=max(0.1, end - time.monotonic())) != 0:
                    raise NodeError("Remote inventory failed; check SSH key, known host and installed victor-node")
                return bytes(buf)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()

def remote_hardware(data, ip, capture=capture_inventory):
    target = dashboard_target(data, ip)
    args = ssh_args(target)
    args[-1:-1] = ["-o", "BatchMode=yes", "-o", "RequestTTY=no"]
    args += ["/usr/local/bin/victor-node", "hardware"]
    raw = capture(args)
    try:
        inventory = json.loads(raw)
        if not isinstance(inventory, dict) or inventory.get("schema") != 1:
            raise ValueError("schema")
        # Only documented inventory keys; do not expose arbitrary remote data.
        out = {}
        for key in ("architecture", "cpu", "note"):
            value = inventory.get(key)
            if not isinstance(value, str) or len(value) > 512:
                raise ValueError(key)
            out[key] = value
        for key in ("logical_cpus", "ram_total_bytes", "ram_available_bytes", "root_total_bytes", "root_free_bytes"):
            value = inventory.get(key)
            if value is not None and (type(value) is not int or not 0 <= value <= 2**64):
                raise ValueError(key)
            out[key] = value
        rows = inventory.get("gpus")
        if not isinstance(rows, list) or len(rows) > 32:
            raise ValueError("gpus")
        out["gpus"] = []
        for row in rows:
            if not isinstance(row, dict) or any(not isinstance(row.get(k), str) or len(row[k]) > 64 for k in ("card", "vendor_id", "device_id")):
                raise ValueError("gpu")
            vram = row.get("vram_bytes")
            if vram is not None and (type(vram) is not int or not 0 <= vram <= 2**64):
                raise ValueError("vram")
            out["gpus"].append({k: row.get(k) for k in ("card", "vendor_id", "device_id", "vram_bytes")})
        return {"source": "remote_self_report", "ip": target, "hardware": out}
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise NodeError("Remote peer returned an invalid inventory report")

def main(argv=None, run=command):
    ap = argparse.ArgumentParser(prog="victor-node", description="Owner-authorized VictorLinux mesh workstation workflow")
    sub = ap.add_subparsers(dest="action", required=True)
    sub.add_parser("status")
    sub.add_parser("hardware")
    sub.add_parser("dashboard")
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
        if a.action == "hardware":
            print(json.dumps(local_hardware()))
            return 0
        if a.action.startswith("desktop-"):
            run([RUSTDESK, {"desktop-setup": "setup", "desktop-status": "status", "desktop-stop": "disable"}[a.action]])
            return 0
        data = mesh_status(run)
        if a.action == "dashboard":
            print(json.dumps(pc_dashboard(data), indent=2))
        elif a.action == "status":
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
