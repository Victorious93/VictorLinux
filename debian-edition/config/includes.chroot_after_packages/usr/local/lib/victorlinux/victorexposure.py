"""Find listeners that put ADB or an admin interface where the public internet could reach it.

Reads the listening sockets of THIS machine (`ss`), classifies each bind address and flags known sensitive ports.
It cannot see your router, NAT or firewall: a wildcard bind behind a closed firewall may be fine, a bind on a
public address never is. It changes nothing and prints no payloads."""
from __future__ import annotations

import ipaddress
import re
import subprocess
from dataclasses import dataclass

# port -> (what it is, severity when reachable beyond this machine's own network)
SENSITIVE = {
    5555: ("adb over TCP (can run commands on the phone)", "bad"),
    5037: ("adb server (no authentication at all)", "bad"),
    8472: ("VictorInput admin interface", "bad"),
    8473: ("VictorInput phone-keyboard receiver", "warn"),
    18099: ("VictorLinux security backend API", "bad"),
    47821: ("VictorLinux phone-microphone receiver (VMIC1)", "warn"),
    21118: ("RustDesk direct-IP access port", "warn"),
    21114: ("RustDesk server API / admin console", "bad"),
    8188: ("ComfyUI", "bad"), 7860: ("image-generation web UI", "bad"), 18081: ("llama-server", "bad"), 18082: ("embedding server", "bad"),
}


@dataclass
class Listener:
    proto: str
    addr: str
    port: int


@dataclass
class Finding:
    severity: str            # bad | warn
    port: int
    addr: str
    scope: str               # wildcard | public
    what: str
    fix: str


def parse_ss(text: str) -> list[Listener]:
    """Parse `ss -H -lntu` output (header optional). Handles [v6]:port, *:port and zone suffixes like 127.0.0.53%lo:53."""
    out: list[Listener] = []
    for line in text.splitlines():
        f = line.split()
        if len(f) < 5 or f[0] not in ("tcp", "udp"):
            continue
        host, _, port = f[4].rpartition(":")
        if not port.isdigit() or not host:
            continue
        addr = host.strip("[]").split("%")[0] or "*"
        out.append(Listener(f[0], addr, int(port)))
    return out


PRIVATE_NETS = [ipaddress.ip_network(n) for n in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",       # RFC 1918
    "169.254.0.0/16", "fe80::/10",                          # link-local
    "100.64.0.0/10",                                        # CGNAT (Tailscale / Headscale)
    "fc00::/7")]                                            # IPv6 unique local


def scope_of(addr: str) -> str:
    """loopback | private | wildcard | public. 'private' is ONLY the ranges above. Python's is_private also accepts
    documentation and benchmarking ranges, which must not be mistaken for a LAN."""
    if addr in ("*", "0.0.0.0", "::", ""):
        return "wildcard"
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return "public"                      # unknown form: assume the worst
    if getattr(ip, "ipv4_mapped", None):
        ip = ip.ipv4_mapped
    if ip.is_loopback:
        return "loopback"
    return "private" if any(ip in n for n in PRIVATE_NETS if n.version == ip.version) else "public"


def analyse(listeners: list[Listener]) -> list[Finding]:
    found: dict[tuple[int, str], Finding] = {}
    for l in listeners:
        info = SENSITIVE.get(l.port)
        if not info:
            continue
        sc = scope_of(l.addr)
        if sc not in ("wildcard", "public"):
            continue
        what, sev = info
        if sc == "public":
            sev = "bad"                       # a public address is never acceptable for these
        fix = ("Bind it to 127.0.0.1, or to your LAN/VPN address only, and keep the port closed on the router."
               if sc == "wildcard" else "Stop it listening on a public address; use a VPN (WireGuard/Tailscale/Headscale) instead.")
        found.setdefault((l.port, sc), Finding(sev, l.port, l.addr, sc, what, fix))
    return sorted(found.values(), key=lambda x: (x.severity != "bad", x.port))


def read_listeners(run=None) -> list[Listener]:
    run = run or (lambda argv: subprocess.run(argv, capture_output=True, text=True, timeout=10))
    return parse_ss(run(["ss", "-H", "-lntu"]).stdout)


def report(findings: list[Finding]) -> str:
    if not findings:
        return "No ADB or admin listener is bound to a public or wildcard address on this machine.\n(This cannot see your router or firewall.)"
    lines = []
    for f in findings:
        lines.append(f"[{f.severity.upper()}] {f.what} listens on {f.addr}:{f.port} ({f.scope}). {f.fix}")
    lines.append("(This cannot see your router or firewall; a wildcard bind behind a closed firewall may be acceptable, a public bind is not.)")
    return "\n".join(lines)
