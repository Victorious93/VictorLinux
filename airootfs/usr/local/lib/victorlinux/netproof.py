"""Offline proof: distinct non-loopback destinations since the proof table was loaded.

The kernel records them in the nftables table ``inet victor_netproof`` (dynamic sets,
365 day timeout, per-element counters). ``expires`` counts down from insertion and is
not refreshed, so it is the first-seen time at one-second resolution. A root sampler
merges that with /proc so each row can name the program. Loopback is dropped.
LAN, mesh, and fleet each stay in their own group so they do not inflate the
internet count.

``proc_root`` is injectable. Tests point it at a fixture tree; the booted system
uses /proc. Nothing here dials out, downloads, or opens a listening port.
"""
import ipaddress
import json
import os
import pwd
import subprocess
import tempfile
import time
from datetime import datetime, timezone

TABLE = "victor_netproof"
FAMILY = "inet"
TIMEOUT = 365 * 24 * 60 * 60
LEDGER = "/run/victorlinux/netproof/ledger.json"
FLEET_PORT = 19970  # fleet coordinator default; a public address on this port is still internet
VERSION = 1

# Tailscale ranges used by Victorious Mesh (see fleet/victorfleet/node.py).
MESH_NETS = (
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("fd7a:115c:a1e0::/48"),
)
LAN_NETS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)
GROUPS = ("internet", "lan", "mesh", "fleet", "inbound")
PROTO_NUM = {1: "icmp", 6: "tcp", 17: "udp", 58: "ipv6-icmp"}
# (set name, direction, has port)
SETS = (
    ("out4", "out", True),
    ("out6", "out", True),
    ("out4other", "out", False),
    ("out6other", "out", False),
    ("in4", "in", True),
    ("in6", "in", True),
    ("in4other", "in", False),
    ("in6other", "in", False),
)
TCP_LISTEN = 0x0A
TCP_SYN_SENT = 0x02
TCP_SYN_RECV = 0x03

LIMITS = (
    "Loopback is not counted.",
    "Local network, mesh, and fleet are separate groups. They are not part of the internet count.",
    "TCP and UDP rows use destination, protocol, port, and user. ICMP and other protocols have no port.",
    "First seen comes from the nftables expiry, to one second. Last seen moves when a later sample sees more packets or the socket is still open.",
    "Reloading the firewall clears these sets. The count is since the table was loaded, which is boot unless nftables was reloaded.",
    "Mesh means the Tailscale ranges 100.64.0.0/10 and fd7a:115c:a1e0::/48. An ISP using 100.64.0.0/10 can appear as mesh. Public destinations beyond that still count as internet.",
    "Fleet means TCP or UDP port 19970 on a local or mesh address. That port on a public address counts as internet.",
)


def ledger_path():
    return os.environ.get("VICTOR_NETPROOF_LEDGER") or LEDGER


def iso(ts):
    if isinstance(ts, str):
        return ts
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(ts)))


def normalize_ip(text):
    """Return a canonical address. IPv4-mapped IPv6 collapses to IPv4."""
    addr = ipaddress.ip_address(str(text).strip())
    mapped = getattr(addr, "ipv4_mapped", None)
    if mapped is not None:
        addr = mapped
    return addr


def _nonpublic(addr):
    if addr.is_loopback or addr.is_link_local or addr.is_multicast or addr.is_unspecified:
        return True
    if any(addr in net for net in MESH_NETS):
        return True
    if any(addr in net for net in LAN_NETS):
        return True
    return False


def classify(ip, port):
    """``loopback`` (ignored), ``lan``, ``mesh``, ``fleet``, ``internet``, or None."""
    try:
        addr = normalize_ip(ip)
    except ValueError:
        return None
    if addr.is_unspecified:
        return None
    if addr.is_loopback:
        return "loopback"
    try:
        port_n = int(port) if port is not None else None
    except (TypeError, ValueError):
        port_n = None
    if port_n == FLEET_PORT and _nonpublic(addr):
        return "fleet"
    if any(addr in net for net in MESH_NETS):
        return "mesh"
    if addr.is_multicast or addr.is_link_local or any(addr in net for net in LAN_NETS):
        return "lan"
    if addr.version == 4 and int(addr) == 0xFFFFFFFF:
        return "lan"
    return "internet"


def parse_proc_ip(hexip, ipv6):
    raw = bytes.fromhex(hexip)
    if not ipv6:
        return str(ipaddress.IPv4Address(int.from_bytes(raw[::-1], "big")))
    words = [raw[i:i + 4][::-1] for i in range(0, 16, 4)]
    return str(normalize_ip(ipaddress.IPv6Address(b"".join(words))))


def parse_proc_net(text, ipv6, proto):
    """Rows of /proc/net/{tcp,tcp6,udp,udp6}. Listeners are returned separately."""
    flows, listeners = [], []
    for line in text.splitlines():
        parts = line.split()
        if len(parts) < 10 or parts[0] in ("sl",) or "local_address" in line:
            continue
        if not parts[0].endswith(":"):
            continue
        try:
            local, remote, state_s = parts[1], parts[2], parts[3]
            uid = int(parts[7])
            inode = parts[9]
            lip, lport_h = local.split(":")
            rip, rport_h = remote.split(":")
            local_ip = parse_proc_ip(lip, ipv6)
            local_port = int(lport_h, 16)
            remote_ip = parse_proc_ip(rip, ipv6)
            remote_port = int(rport_h, 16)
            state = int(state_s, 16)
        except (ValueError, IndexError):
            continue
        if state == TCP_LISTEN or _zero(remote_ip):
            listeners.append({"proto": proto, "port": local_port, "uid": uid, "inode": inode,
                              "local": local_ip})
            continue
        flows.append({
            "local": local_ip, "local_port": local_port, "peer": remote_ip, "peer_port": remote_port,
            "state": state, "uid": uid, "inode": inode, "proto": proto,
        })
    return flows, listeners


def _zero(ip):
    try:
        return normalize_ip(ip).is_unspecified
    except ValueError:
        return True


def map_sockets(proc_root):
    """inode string -> {pid, program, uid} via /proc/<pid>/fd socket:[inode] links."""
    found = {}
    try:
        names = os.listdir(proc_root)
    except OSError:
        return found
    for pid in names:
        if not pid.isdigit():
            continue
        base = os.path.join(proc_root, pid)
        fd_dir = os.path.join(base, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        program = _program(base)
        uid = _proc_uid(base)
        for fd in fds:
            try:
                target = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if target.startswith("socket:[") and target.endswith("]"):
                found[target[8:-1]] = {"pid": int(pid), "program": program, "uid": uid}
    return found


def _program(base):
    exe = os.path.join(base, "exe")
    try:
        target = os.readlink(exe)
    except OSError:
        target = ""
    name = os.path.basename(target) if target else ""
    if not name or name.endswith(" (deleted)"):
        name = ""
    if not name:
        try:
            with open(os.path.join(base, "comm"), encoding="utf-8", errors="replace") as f:
                name = f.read().strip()
        except OSError:
            name = ""
    return name[:64]


def _proc_uid(base):
    try:
        with open(os.path.join(base, "status"), encoding="utf-8", errors="replace") as f:
            for line in f:
                if line.startswith("Uid:"):
                    return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass
    return None


def scan_proc(proc_root, users):
    """Current TCP/UDP flows with program names. Direction uses SYN state, else a local listener."""
    sockets = map_sockets(proc_root)
    raw_flows, listeners = [], []
    for name, ipv6, proto in (("tcp", False, "tcp"), ("tcp6", True, "tcp"),
                              ("udp", False, "udp"), ("udp6", True, "udp")):
        path = os.path.join(proc_root, "net", name)
        try:
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
        except OSError:
            continue
        flows, ears = parse_proc_net(text, ipv6, proto)
        raw_flows.extend(flows)
        listeners.extend(ears)
    listen_ports = {(e["proto"], e["port"]) for e in listeners}
    listen_by = {}
    for ear in listeners:
        info = sockets.get(ear["inode"]) or {}
        uid = ear["uid"]
        key = (ear["proto"], ear["port"], uid)
        if key not in listen_by:
            listen_by[key] = {"program": info.get("program") or "", "pid": info.get("pid"), "uid": uid}
    flows = []
    for row in raw_flows:
        scope = classify(row["peer"], row["peer_port"])
        if scope in (None, "loopback"):
            continue
        if row["state"] == TCP_SYN_SENT:
            direction = "out"
        elif row["state"] == TCP_SYN_RECV:
            direction = "in"
        elif (row["proto"], row["local_port"]) in listen_ports:
            direction = "in"
        else:
            direction = "out"
        info = sockets.get(row["inode"]) or {}
        # Outbound: the service is the remote port. Inbound: the service is the local port.
        port = row["local_port"] if direction == "in" else row["peer_port"]
        peer_scope = classify(row["peer"], port)
        if peer_scope in (None, "loopback"):
            continue
        flows.append({
            "direction": direction,
            "peer": str(normalize_ip(row["peer"])),
            "protocol": row["proto"],
            "port": port,
            "uid": row["uid"],
            "user": users(row["uid"]),
            "program": info.get("program") or "",
            "pid": info.get("pid"),
            "scope": peer_scope,
            "live": True,
            "packets": None,
            "bytes": None,
            "source": "proc",
        })
    return flows, listen_by


def _val_parts(val):
    if isinstance(val, dict) and "concat" in val:
        return list(val["concat"])
    if isinstance(val, list):
        return list(val)
    if isinstance(val, str):
        # nft text form separates concat fields with " . ", which an IPv4 address must not be split on.
        return [p.strip() for p in val.split(" . ")]
    return None


def _proto_name(value):
    if isinstance(value, int):
        return PROTO_NUM.get(value, str(value))
    text = str(value).strip().lower()
    if text.isdigit():
        return PROTO_NUM.get(int(text), text)
    return text


def parse_nft_document(doc, direction, now):
    """One ``nft -j list set`` document. Returns (flows, full)."""
    flows, full = [], False
    for item in doc.get("nftables") or []:
        body = item.get("set")
        if not body:
            continue
        timeout = int(body.get("timeout") or TIMEOUT)
        size = int(body.get("size") or 0)
        elems = body.get("elem") or []
        if size and len(elems) >= size:
            full = True
        for el in elems:
            row = el.get("elem", el) if isinstance(el, dict) else None
            if not isinstance(row, dict):
                continue
            parts = _val_parts(row.get("val"))
            if not parts or len(parts) < 3:
                continue
            try:
                peer = str(normalize_ip(parts[0]))
                proto = _proto_name(parts[1])
                if len(parts) >= 4:
                    port = int(parts[2])
                    uid = int(parts[3])
                else:
                    port = None
                    uid = int(parts[2])
            except (ValueError, TypeError):
                continue
            expires = row.get("expires")
            try:
                expires = int(expires) if expires is not None else timeout
            except (TypeError, ValueError):
                expires = timeout
            if timeout and expires > timeout * 2:
                expires //= 1000
            age = max(0, timeout - min(expires, timeout))
            counter = row.get("counter") or {}
            flows.append({
                "direction": direction,
                "peer": peer,
                "protocol": proto,
                "port": port,
                "uid": uid,
                "packets": counter.get("packets"),
                "bytes": counter.get("bytes"),
                "first_seen": now - age,
                "source": "nft",
            })
    return flows, full


def _key(row):
    return (row["direction"], row["peer"], row["protocol"], row.get("port"), row["uid"])


def _boot_id(proc_root):
    try:
        with open(os.path.join(proc_root, "sys", "kernel", "random", "boot_id"), encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


def read_nft(run=None):
    """Return (documents, error). documents is a list of (direction, json) or None."""
    run = run or subprocess.run
    docs = []
    for name, direction, _port in SETS:
        try:
            result = run(["nft", "-j", "list", "set", FAMILY, TABLE, name],
                         capture_output=True, text=True, timeout=8)
        except (OSError, subprocess.SubprocessError) as exc:
            return None, f"{type(exc).__name__}: {exc}"
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "nft failed").strip()
            return None, err
        try:
            docs.append((direction, json.loads(result.stdout)))
        except ValueError as exc:
            return None, f"nft JSON: {exc}"
    return docs, ""


def default_user(uid):
    try:
        return pwd.getpwuid(int(uid)).pw_name
    except (KeyError, ValueError, OverflowError):
        return str(uid)


def sample(proc_root="/proc", ledger=None, now=None, nft_docs=None, users=None, previous=None):
    """Merge nft and /proc into a report and, when ``ledger`` is set, write it.

    Pass ``nft_docs`` as a list of (direction, document) to avoid calling nft.
    Pass ``nft_docs=[]`` for an empty but readable table. Leave it None to read the live table.
    """
    now = time.time() if now is None else float(now)
    users = users or default_user
    ledger = ledger_path() if ledger is None else ledger
    if previous is None and ledger:
        previous = _load(ledger)
    boot = _boot_id(proc_root)
    if previous and boot and previous.get("boot_id") and previous.get("boot_id") != boot:
        previous = None
    monitor, detail, nft_flows, full = _collect_nft(nft_docs, now)
    proc_flows, listeners = scan_proc(proc_root, users)
    rows = _merge(nft_flows, proc_flows, listeners, users, previous, now)
    report = _report(rows, monitor, detail, full, now, boot)
    if ledger:
        write_ledger(ledger, report)
    return report


def _collect_nft(nft_docs, now):
    if nft_docs is None:
        nft_docs, err = read_nft()
        if nft_docs is None:
            return ("proc-only",
                    "The nftables proof table could not be read (" + err + "). "
                    "Live sockets are listed, and that is not proof of silence since boot.",
                    [], False)
    flows, full = [], False
    for direction, doc in nft_docs:
        parsed, is_full = parse_nft_document(doc, direction, now)
        flows.extend(parsed)
        full = full or is_full
    detail = ("Counted from inet victor_netproof since the table was loaded "
              "(normally boot; a firewall reload clears it).")
    if full:
        detail += " A proof set is full, so some destinations may be missing."
    return "nft", detail, flows, full


def _merge(nft_flows, proc_flows, listeners, users, previous, now):
    prev = {}
    if previous:
        for group in GROUPS:
            for row in previous.get("groups", {}).get(group) or []:
                prev[_key(row)] = row
    merged = {}
    for src in nft_flows:
        scope = classify(src["peer"], src["port"])
        if scope in (None, "loopback"):
            continue
        src = dict(src)
        src["scope"] = scope
        src["user"] = users(src["uid"])
        src["program"] = ""
        src["pid"] = None
        src["live"] = False
        merged[_key(src)] = src
    for src in proc_flows:
        key = _key(src)
        have = merged.get(key)
        if have is None:
            src = dict(src)
            src["first_seen"] = now
            merged[key] = src
            continue
        have["live"] = True
        if src.get("program"):
            have["program"] = src["program"]
            have["pid"] = src.get("pid")
        if have.get("user") in (None, ""):
            have["user"] = src.get("user") or users(have["uid"])
    for row in merged.values():
        if row["direction"] == "in" and not row.get("program"):
            ear = listeners.get((row["protocol"], row.get("port"), row["uid"]))
            if ear is None:
                matches = [info for (proto, port, _uid), info in listeners.items()
                           if proto == row["protocol"] and port == row.get("port")]
                ear = matches[0] if len(matches) == 1 else None
            if ear:
                row["program"] = ear.get("program") or ""
                row["pid"] = ear.get("pid")
        old = prev.get(_key(row))
        if old:
            if not row.get("program"):
                row["program"] = old.get("program") or ""
                row["pid"] = old.get("pid")
            grew = _num(row.get("packets")) > _num(old.get("packets"))
            if grew or row.get("live"):
                row["last_seen"] = now
            else:
                row["last_seen"] = _parse_time(old.get("last_seen"), row.get("first_seen", now))
            # nft first-seen wins; a proc-only row keeps the earlier stamp
            if row.get("source") != "nft":
                earlier = _parse_time(old.get("first_seen"), row.get("first_seen", now))
                row["first_seen"] = min(earlier, row.get("first_seen", now))
        else:
            row["last_seen"] = row.get("first_seen", now)
    return list(merged.values())


def _num(value):
    try:
        return int(value)
    except (TypeError, ValueError):
        return -1


def _parse_time(value, fallback):
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            parsed = datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            return float(fallback)
    return float(fallback)


def _report(rows, monitor, detail, full, now, boot):
    groups = {name: [] for name in GROUPS}
    for row in rows:
        item = _public_row(row)
        if row["direction"] == "in":
            groups["inbound"].append(item)
        else:
            groups[row["scope"]].append(item)
    for name in groups:
        groups[name].sort(key=lambda r: (r["peer"], r["protocol"], r["port"] or 0, r["uid"]))
    counts = {name: len(groups[name]) for name in GROUPS}
    public_in = sum(1 for row in groups["inbound"] if row["scope"] == "internet")
    complete = monitor == "nft" and not full
    verdict, text = _verdict(counts, public_in, monitor, complete)
    return {
        "version": VERSION,
        "generated": iso(now),
        "boot_id": boot,
        "monitor": monitor,
        "monitor_detail": detail,
        "complete": complete,
        "verdict": verdict,
        "verdict_text": text,
        "counts": counts,
        "public_inbound": public_in,
        "groups": groups,
        "limits": list(LIMITS),
    }


def _public_row(row):
    return {
        "direction": row["direction"],
        "peer": row["peer"],
        "protocol": row["protocol"],
        "port": row.get("port"),
        "uid": row["uid"],
        "user": row.get("user") or str(row["uid"]),
        "program": row.get("program") or "",
        "pid": row.get("pid"),
        "scope": row["scope"],
        "first_seen": iso(row["first_seen"]),
        "last_seen": iso(row["last_seen"]),
        "packets": row.get("packets"),
        "bytes": row.get("bytes"),
        "live": bool(row.get("live")),
    }


def _verdict(counts, public_in, monitor, complete):
    internet = counts["internet"] > 0 or public_in > 0
    local = counts["lan"] or counts["mesh"] or counts["fleet"] or (
        counts["inbound"] > public_in)
    if internet:
        if counts["internet"] and public_in:
            text = (f"Internet traffic has been seen since boot "
                    f"({counts['internet']} outbound, {public_in} inbound from public addresses).")
        elif public_in:
            text = (f"Inbound attempts from the internet have been seen since boot ({public_in}). "
                    "Outbound internet destinations: 0.")
        else:
            text = f"Internet traffic has been seen since boot ({counts['internet']} outbound)."
        return "internet", text
    if monitor != "nft" or not complete:
        return "unknown", (
            "This is not proof the machine has been silent. "
            + ("The proof table was not read." if monitor != "nft"
               else "A proof set is full, so the count may be missing destinations."))
    if local:
        return "local-only", (
            "No internet since boot. Local network, mesh, or fleet traffic is listed on its own "
            "and is not part of the internet count.")
    return "offline", "No TCP, UDP, or other IP destinations since boot. Loopback is not counted."


def _load(path):
    try:
        with open(path, encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and data.get("version") == VERSION:
        return data
    return None


def write_ledger(path, report):
    directory = os.path.dirname(path) or "."
    # mode applies only to directories this call creates. Never chmod an existing parent:
    # a ledger path under /tmp would otherwise remove the sticky write bit for everyone else.
    os.makedirs(directory, mode=0o755, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=directory, prefix=".ledger.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(report, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp, 0o644)
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def read_report(path=None):
    path = ledger_path() if path is None else path
    data = _load(path)
    if data:
        return data
    return unknown_report(
        "The proof sampler has not written a ledger yet. On a booted system, victor-netproof runs at boot "
        "and writes /run/victorlinux/netproof/ledger.json. Until that file exists, nothing here is proof.")


def unknown_report(detail):
    return {
        "version": VERSION,
        "generated": None,
        "boot_id": "",
        "monitor": "unavailable",
        "monitor_detail": detail,
        "complete": False,
        "verdict": "unknown",
        "verdict_text": "Offline is not proven yet.",
        "counts": {name: 0 for name in GROUPS},
        "public_inbound": 0,
        "groups": {name: [] for name in GROUPS},
        "limits": list(LIMITS),
    }


def summary_line(report=None):
    report = read_report() if report is None else report
    counts = report["counts"]
    return (f"Offline proof: {report['verdict_text']} "
            f"Internet {counts['internet']}, local {counts['lan']}, mesh {counts['mesh']}, "
            f"fleet {counts['fleet']}, inbound {counts['inbound']}.")


def render_text(report):
    lines = [
        report["verdict_text"],
        report.get("monitor_detail") or "",
        (f"Internet {report['counts']['internet']}   Local network {report['counts']['lan']}   "
         f"Mesh {report['counts']['mesh']}   Fleet {report['counts']['fleet']}   "
         f"Inbound {report['counts']['inbound']}"),
        "",
    ]
    labels = {"internet": "Internet", "lan": "Local network", "mesh": "Mesh",
              "fleet": "Fleet", "inbound": "Inbound"}
    for name in GROUPS:
        rows = report["groups"].get(name) or []
        lines.append(f"{labels[name]} ({len(rows)})")
        if not rows:
            lines.append("  none")
            lines.append("")
            continue
        shown = rows[:500]
        lines.append("  " + "  ".join(
            ("Destination", "Protocol", "Port", "User", "Program", "First seen", "Last seen")))
        for row in shown:
            port = "-" if row.get("port") is None else str(row["port"])
            lines.append("  " + "  ".join((
                row["peer"], row["protocol"], port, row.get("user") or "",
                row.get("program") or "-", row.get("first_seen") or "", row.get("last_seen") or "")))
        if len(rows) > len(shown):
            lines.append(f"  showing {len(shown)} of {len(rows)}")
        lines.append("")
    lines.append("Limits:")
    for item in report.get("limits") or []:
        lines.append("  - " + item)
    lines.append("")
    return "\n".join(lines)


def dumps(report):
    return json.dumps(report, indent=2, sort_keys=True) + "\n"
