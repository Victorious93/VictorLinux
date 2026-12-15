"""Offline proof: an honest, kernel-counted record of what left this PC (and what tried to reach it) since boot.

Design (one module, identical in both editions; stdlib only, so the Control Center, victor-ctl and the Tk tab share it):

* The kernel counts. A small nftables table (RULES below) sees every NEW connection leaving through a non-loopback
  interface and every NEW connection arriving from a non-loopback interface. It only counts: it never drops, rejects,
  redirects or changes a packet, and it sends nothing anywhere.
* Counts are connections (first packet of each flow, answered or not), itemised by destination, protocol, port,
  local user and interface. The kernel also stores when each destination was first seen.
* A root monitor (victor-netproofd) re-reads the counters every few seconds, adds a last-seen time and a best-effort
  program name from the socket table, and writes /run/victorlinux/netproof/snapshot.json for the unprivileged readers.
* Names are never looked up: showing a destination must not itself touch the network, so no reverse DNS.
* Readers never show a comforting zero when the monitor is not running or the rules are missing: they say so.
"""
import ipaddress
import json
import os
import socket
import subprocess
import sys
import time

TABLE = "victor_netproof"
RUN_DIR = "/run/victorlinux/netproof"
SNAPSHOT = RUN_DIR + "/snapshot.json"
STALE_AFTER = 15            # seconds without a fresh snapshot = monitor stopped
SET_TIMEOUT = 365 * 86400   # element timeout in RULES; first-seen = timeout - expires
VERSION = 1
POLL = 2.0
MAX_PROCS = 2048

RULES = """\
# VictorLinux offline proof: observation only. Counts new connections; never drops or changes a packet.
table inet victor_netproof {
  counter out_new { }
  counter out_other { }
  counter in_new { }
  set out4  { typeof ip daddr . meta l4proto . th dport . meta skuid . meta oifname; flags dynamic, timeout; timeout 365d; size 2048; counter; }
  set out6  { typeof ip6 daddr . meta l4proto . th dport . meta skuid . meta oifname; flags dynamic, timeout; timeout 365d; size 2048; counter; }
  set out4o { typeof ip daddr . meta l4proto . meta skuid . meta oifname; flags dynamic, timeout; timeout 365d; size 512; counter; }
  set out6o { typeof ip6 daddr . meta l4proto . meta skuid . meta oifname; flags dynamic, timeout; timeout 365d; size 512; counter; }
  set in4   { typeof meta iifname . ip saddr . meta l4proto . th dport; flags dynamic, timeout; timeout 365d; size 1024; counter; }
  set in6   { typeof meta iifname . ip6 saddr . meta l4proto . th dport; flags dynamic, timeout; timeout 365d; size 1024; counter; }
  chain out {
    type filter hook output priority -150; policy accept;
    oifname "lo" return
    ct state new ct status != confirmed counter name "out_new"
    ct state new ct status != confirmed meta l4proto != { tcp, udp } counter name "out_other"
    ct state new ct status != confirmed meta nfproto ipv4 meta l4proto { tcp, udp } add @out4 { ip daddr . meta l4proto . th dport . meta skuid . meta oifname counter }
    ct state new ct status != confirmed meta nfproto ipv6 meta l4proto { tcp, udp } add @out6 { ip6 daddr . meta l4proto . th dport . meta skuid . meta oifname counter }
    ct state new ct status != confirmed meta nfproto ipv4 meta l4proto != { tcp, udp } add @out4o { ip daddr . meta l4proto . meta skuid . meta oifname counter }
    ct state new ct status != confirmed meta nfproto ipv6 meta l4proto != { tcp, udp } add @out6o { ip6 daddr . meta l4proto . meta skuid . meta oifname counter }
  }
  chain in {
    type filter hook input priority -150; policy accept;
    iifname "lo" return
    ct state new ct status != confirmed counter name "in_new"
    ct state new ct status != confirmed meta nfproto ipv4 meta l4proto { tcp, udp } add @in4 { meta iifname . ip saddr . meta l4proto . th dport counter }
    ct state new ct status != confirmed meta nfproto ipv6 meta l4proto { tcp, udp } add @in6 { meta iifname . ip6 saddr . meta l4proto . th dport counter }
  }
}
"""

PORT_HINTS = {
    ("udp", 53): "DNS", ("tcp", 53): "DNS", ("tcp", 853): "DNS over TLS", ("udp", 67): "DHCP", ("udp", 68): "DHCP",
    ("udp", 123): "NTP (clock sync)", ("udp", 5353): "mDNS (local discovery)", ("udp", 1900): "SSDP (local discovery)",
    ("tcp", 80): "HTTP", ("tcp", 443): "HTTPS", ("udp", 443): "QUIC", ("tcp", 22): "SSH", ("udp", 41641): "Tailscale",
    ("udp", 3478): "STUN",
}
PROGRAM_HINTS = {
    "tailscaled": "Victorious Mesh (owner-enabled)", "rustdesk": "RustDeskV remote access (owner-enabled)",
    "NetworkManager": "network setup", "systemd-timesyncd": "clock sync", "systemd-resolved": "DNS",
}
MESH_NETS = [ipaddress.ip_network("100.64.0.0/10"), ipaddress.ip_network("fd7a:115c:a1e0::/48")]


# ---------------------------------------------------------------- classification
def classify(addr, iface=""):
    """'loopback' | 'mesh' | 'lan' | 'internet' for a destination (outbound) or a source (inbound) address."""
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return "internet"      # unknown must never be hidden as local
    if ip.is_loopback:
        return "loopback"
    if str(iface).startswith("tailscale") or any(ip in n for n in MESH_NETS if n.version == ip.version):
        return "mesh"
    if ip.is_private or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        return "lan"
    return "internet"


def service_hint(proto, port):
    return PORT_HINTS.get((str(proto), port), "")


def program_hint(name):
    return PROGRAM_HINTS.get(name, "")


# ---------------------------------------------------------------- nftables JSON -> entries
def _items(obj):
    return obj.get("nftables", []) if isinstance(obj, dict) else []


def parse_kernel(obj, now=None):
    """nft -j list table inet victor_netproof -> {present, counters, entries}. Pure."""
    now = time.time() if now is None else now
    out = {"present": False, "counters": {}, "entries": []}
    for it in _items(obj):
        if "table" in it and it["table"].get("name") == TABLE:
            out["present"] = True
        c = it.get("counter")
        if c and c.get("table") == TABLE:
            out["counters"][c["name"]] = int(c.get("packets", 0))
        s = it.get("set")
        if not s or s.get("table") != TABLE:
            continue
        name = s["name"]
        for el in s.get("elem", []) or []:
            el = el.get("elem", el)
            val = el.get("val")
            if isinstance(val, dict) and "concat" in val:
                val = val["concat"]
            if not isinstance(val, list):
                continue
            count = int((el.get("counter") or {}).get("packets", 0))
            exp = el.get("expires")
            first = int(now - (SET_TIMEOUT - exp)) if isinstance(exp, (int, float)) else None
            try:
                e = _entry(name, val)
            except (IndexError, ValueError, TypeError):
                continue
            e.update(count=count, first_seen=first)
            out["entries"].append(e)
    return out


def _entry(name, v):
    d = {"dir": "in" if name.startswith("in") else "out", "family": 6 if name.endswith("6") or name.endswith("6o") else 4}
    if name in ("out4", "out6"):
        d.update(addr=v[0], proto=str(v[1]), port=int(v[2]), uid=int(v[3]), iface=str(v[4]))
    elif name in ("out4o", "out6o"):
        d.update(addr=v[0], proto=str(v[1]), port=None, uid=int(v[2]), iface=str(v[3]))
    elif name in ("in4", "in6"):
        d.update(iface=str(v[0]), addr=v[1], proto=str(v[2]), port=int(v[3]), uid=None)
    else:
        raise ValueError(name)
    return d


# ---------------------------------------------------------------- socket table (best-effort program names)
def _hex_addr(h):
    raw = bytes.fromhex(h)
    if len(raw) == 4:
        raw = raw[::-1] if sys.byteorder == "little" else raw
        return socket.inet_ntoa(raw)
    words = [raw[i:i + 4] for i in range(0, 16, 4)]
    if sys.byteorder == "little":
        words = [w[::-1] for w in words]
    a = ipaddress.IPv6Address(b"".join(words))
    return str(a.ipv4_mapped or a)


def socket_table(procroot="/proc"):
    """Sockets with a real, non-loopback remote end: [{proto, addr, port, uid, inode}]. TCP LISTEN is skipped."""
    rows = []
    for fn, proto in (("tcp", "tcp"), ("tcp6", "tcp"), ("udp", "udp"), ("udp6", "udp")):
        try:
            with open(os.path.join(procroot, "net", fn)) as f:
                lines = f.read().splitlines()[1:]
        except OSError:
            continue
        for ln in lines:
            p = ln.split()
            try:
                if len(p) < 10:
                    continue
                rem, st = p[2], p[3]
                if proto == "tcp" and st == "0A":
                    continue
                ra, rp = rem.split(":")
                addr, port = _hex_addr(ra), int(rp, 16)
                if port == 0 or ipaddress.ip_address(addr).is_unspecified or ipaddress.ip_address(addr).is_loopback:
                    continue
                rows.append({"proto": proto, "addr": addr, "port": port, "uid": int(p[7]), "inode": int(p[9])})
            except (ValueError, IndexError):
                continue
    return rows


def inode_owners(inodes, procroot="/proc"):
    """{inode: program name} for the sockets we can see (needs root to see other users' processes)."""
    want, found = set(inodes), {}
    if not want:
        return found
    try:
        pids = [d for d in os.listdir(procroot) if d.isdigit()]
    except OSError:
        return found
    for pid in pids:
        if len(found) == len(want):
            break
        base = os.path.join(procroot, pid)
        try:
            fds = os.listdir(os.path.join(base, "fd"))
        except OSError:
            continue
        for fd in fds:
            try:
                tgt = os.readlink(os.path.join(base, "fd", fd))
            except OSError:
                continue
            if tgt.startswith("socket:[") and int(tgt[8:-1]) in want:
                found[int(tgt[8:-1])] = _prog_name(base)
    return found


def _prog_name(base):
    comm = ""
    try:
        with open(os.path.join(base, "comm")) as f:
            comm = f.read().strip()
    except OSError:
        pass
    try:
        exe = os.path.basename(os.readlink(os.path.join(base, "exe")))
    except OSError:
        exe = ""
    return (exe if len(comm) >= 15 and exe else comm or exe or "unknown")[:48]


# ---------------------------------------------------------------- monitor (root)
def _run(args, stdin=None, timeout=15):
    try:
        return subprocess.run(args, input=stdin, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(args, 127, "", str(e))


class Monitor:
    """Reads the kernel counters and the socket table. run/clock/procroot are injectable for tests."""

    def __init__(self, run=_run, clock=time.time, procroot="/proc", nft="nft"):
        self.run, self.clock, self.procroot, self.nft = run, clock, procroot, nft
        self.last_count, self.last_seen, self.procs, self.resets = {}, {}, {}, []
        self.counting_since = None
        self.was_present = False
        self.counters = {}
        self.error = ""

    def boot_time(self):
        try:
            with open(os.path.join(self.procroot, "uptime")) as f:
                return self.clock() - float(f.read().split()[0])
        except (OSError, ValueError, IndexError):
            return None

    def read_kernel(self):
        r = self.run([self.nft, "-j", "list", "table", "inet", TABLE])
        if r.returncode != 0:
            return {"present": False, "counters": {}, "entries": []}
        try:
            return parse_kernel(json.loads(r.stdout), self.clock())
        except ValueError:
            return {"present": False, "counters": {}, "entries": []}

    def ensure_rules(self):
        """Load RULES once if the table is missing (never reloads an existing table: that would zero the counts)."""
        k = self.read_kernel()
        if k["present"]:
            return k
        r = self.run([self.nft, "-f", "-"], stdin=RULES)
        if r.returncode != 0:
            self.error = (r.stderr or r.stdout).strip()[:300]
            return k
        self.error = ""
        self.counting_since = self.clock()
        return self.read_kernel()

    def adopt(self, prev):
        """Keep last-seen/program data across a monitor restart within the same boot."""
        if not isinstance(prev, dict) or prev.get("version") != VERSION:
            return
        bt = self.boot_time()
        if bt is None or abs((prev.get("boot_time") or 0) - bt) > 30 or not prev.get("table_present"):
            return
        self.counting_since = prev.get("counting_since")
        self.resets = list(prev.get("resets", []))[-20:]
        self.procs = dict(prev.get("procs", {}))
        self.was_present = True
        for e in prev.get("entries", []):
            k = entry_key(e)
            self.last_count[k] = e.get("count", 0)
            self.last_seen[k] = e.get("last_seen")

    def sample_procs(self, now):
        rows = socket_table(self.procroot)
        owners = inode_owners({r["inode"] for r in rows}, self.procroot)
        for r in rows:
            name = owners.get(r["inode"])
            if not name:
                continue
            k = "|".join((r["proto"], r["addr"], str(r["port"]), str(r["uid"])))
            p = self.procs.setdefault(k, {"names": [], "first_seen": now})
            if name not in p["names"] and len(p["names"]) < 4:
                p["names"].append(name)
            p["last_seen"] = now
        if len(self.procs) > MAX_PROCS:
            for k in sorted(self.procs, key=lambda x: self.procs[x].get("last_seen", 0))[:len(self.procs) - MAX_PROCS]:
                del self.procs[k]

    def snapshot(self, load_rules=True):
        now = self.clock()
        k = self.ensure_rules() if load_rules else self.read_kernel()
        if self.was_present and not k["present"]:
            self.resets.append({"at": now, "note": "The counting rules disappeared (firewall reloaded?). Counts before this time are lost."})
            self.last_count.clear(); self.last_seen.clear()
            if len(self.resets) > 20:
                self.resets = self.resets[-20:]
        if k["present"] and not self.was_present and self.counting_since is None:
            self.counting_since = now
        self.was_present = k["present"]
        if k["present"]:
            for e in k["entries"]:
                key = entry_key(e)
                prev = self.last_count.get(key)
                if prev is None:
                    self.last_seen[key] = e["first_seen"] if e["count"] == 1 else self.last_seen.get(key)
                elif e["count"] > prev:
                    self.last_seen[key] = now
                self.last_count[key] = e["count"]
                e["last_seen"] = self.last_seen.get(key)
            if self.counters and (k["counters"].get("out_new", 0) < self.counters.get("out_new", 0)):
                self.resets.append({"at": now, "note": "Counters went backwards (rules reloaded). Counts before this time are lost."})
            self.counters = dict(k["counters"])
            try:
                self.sample_procs(now)
            except Exception:  # noqa: BLE001 - program names are best effort; never break the counts
                pass
        return {"version": VERSION, "written": now, "boot_time": self.boot_time(), "counting_since": self.counting_since,
                "table_present": k["present"], "counters": k["counters"], "entries": k["entries"],
                "procs": self.procs, "resets": self.resets, "error": self.error}


def entry_key(e):
    return "|".join(str(e.get(x)) for x in ("dir", "addr", "proto", "port", "uid", "iface"))


def write_snapshot(snap, path=SNAPSHOT):
    os.makedirs(os.path.dirname(path), mode=0o755, exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(snap, f)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def read_snapshot(path=None):
    """Dev/test override: VICTOR_NETPROOF_SNAPSHOT (the root monitor always passes the real path explicitly)."""
    path = path or os.environ.get("VICTOR_NETPROOF_SNAPSHOT") or SNAPSHOT
    try:
        with open(path) as f:
            s = json.load(f)
        return s if isinstance(s, dict) and s.get("version") == VERSION else None
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------- summary for the UIs
def _user(uid):
    if uid is None:
        return ""
    try:
        import pwd
        return pwd.getpwuid(uid).pw_name
    except (ImportError, KeyError):
        return str(uid)


def _row(e, procs):
    names = []
    p = procs.get("|".join((e["proto"], e["addr"], str(e["port"]), str(e["uid"])))) if e["dir"] == "out" and e["port"] is not None else None
    if p:
        names = list(p.get("names", []))
    return {"addr": e["addr"], "proto": e["proto"], "port": e["port"], "service": service_hint(e["proto"], e["port"]) if e["port"] else "",
            "uid": e["uid"], "user": _user(e["uid"]), "iface": e["iface"], "count": e["count"],
            "first_seen": e["first_seen"], "last_seen": e.get("last_seen"), "programs": names,
            "program_note": "; ".join(sorted({program_hint(n) for n in names if program_hint(n)}))}


def summarize(snap, now=None):
    """Snapshot (or None) -> the structure every UI renders. Never reports a zero it cannot stand behind."""
    now = time.time() if now is None else now
    base = {"status": "unavailable", "verdict": "unknown", "headline": "", "message": "", "age_s": None, "totals": {},
            "outbound": {"internet": [], "mesh": [], "lan": []}, "inbound": {"internet": [], "mesh": [], "lan": []},
            "not_itemised": 0, "resets": [], "since_boot_s": None, "counting_since": None, "caveats": CAVEATS}
    if not snap:
        base.update(headline="Not measuring", message="The offline-proof monitor is not running, so nothing is being counted. "
                    "Start it with: sudo systemctl start victor-netproof")
        return base
    age = now - snap.get("written", 0)
    base["age_s"] = round(age, 1)
    bt = snap.get("boot_time")
    base["since_boot_s"] = int(now - bt) if bt else None
    base["counting_since"] = snap.get("counting_since")
    base["resets"] = snap.get("resets", [])
    if age > STALE_AFTER:
        base.update(status="stale", headline="Not measuring", message=f"The monitor last reported {int(age)} s ago and may have stopped. These numbers are out of date.")
        return base
    if not snap.get("table_present"):
        base.update(status="not_counting", headline="Not measuring", message="The counting rules are not loaded, so nothing is being measured."
                    + ((" " + snap["error"]) if snap.get("error") else ""))
        return base
    procs = snap.get("procs", {})
    tot = {"internet": 0, "mesh": 0, "lan": 0}
    inn = {"internet": 0, "mesh": 0, "lan": 0}
    itemised = 0
    for e in snap.get("entries", []):
        grp = classify(e["addr"], e.get("iface", ""))
        if grp == "loopback":
            continue
        row = _row(e, procs)
        if e["dir"] == "out":
            tot[grp] += e["count"]; itemised += e["count"]
            base["outbound"][grp].append(row)
        else:
            inn[grp] += e["count"]
            base["inbound"][grp].append(row)
    for side in (base["outbound"], base["inbound"]):
        for rows in side.values():
            rows.sort(key=lambda r: (-r["count"], r["addr"]))
    out_new = snap.get("counters", {}).get("out_new", 0)
    base["not_itemised"] = max(0, out_new - itemised)
    in_new = snap.get("counters", {}).get("in_new", 0)
    base["totals"] = {"internet": tot["internet"], "mesh": tot["mesh"], "lan": tot["lan"], "outbound_all": out_new,
                      "inbound_internet": inn["internet"], "inbound_mesh": inn["mesh"], "inbound_lan": inn["lan"],
                      "inbound_all": in_new}
    base["status"] = "ok"
    if tot["internet"]:
        n = tot["internet"]
        base.update(verdict="traffic", headline=f"{n} connection attempt{'s' if n != 1 else ''} to the internet since boot",
                    message="Each one is listed below with its destination, program and time.")
    elif base["not_itemised"]:
        base.update(verdict="unknown", headline="0 itemised internet connections, but some could not be itemised",
                    message=f"{base['not_itemised']} outbound connection(s) were counted but not itemised (rule table full or no owning socket), so they could be internet.")
    else:
        base.update(verdict="clean", headline="0 connection attempts to the internet since boot",
                    message="The kernel counter has not seen this PC try to reach any internet address." if not (tot["lan"] or tot["mesh"])
                    else "Only local-network or mesh traffic was seen; see below.")
    return base


CAVEATS = [
    "Counts are new connections (the first packet of each flow, answered or not) seen by the kernel on non-loopback interfaces. Loopback traffic is never counted.",
    "Counting starts when the monitor loads its rules during boot; anything before that moment is not covered.",
    "Program names are best effort from a 2-second socket sample: very short connections show no program. Counts, destinations, users, ports and first-seen times come from the kernel and are complete.",
    "Destinations are shown as addresses only. Nothing is looked up, so viewing this page makes no network connection.",
    "Traffic that other devices send through this PC is not counted here (this PC does not forward packets).",
    "Owner-enabled features (API, fleet, Mesh, RustDeskV, hotspot) are counted too, in their own groups, so the internet number stays truthful.",
]


# ---------------------------------------------------------------- plain-text view (CLI and Tk)
def fmt_time(t):
    return time.strftime("%H:%M:%S", time.localtime(t)) if t else "-"


def _dur(s):
    if s is None:
        return "?"
    h, rem = divmod(int(s), 3600)
    m, sec = divmod(rem, 60)
    return f"{h}h{m:02d}m" if h else f"{m}m{sec:02d}s"


def _table(rows, cols):
    if not rows:
        return ["  (none)"]
    data = [[c[0] for c in cols]] + [[c[1](r) for c in cols] for r in rows]
    w = [max(len(str(x[i])) for x in data) for i in range(len(cols))]
    return ["  " + "  ".join(str(x[i]).ljust(w[i]) for i in range(len(cols))).rstrip() for x in data]


def _dest(r):
    return f"{r['addr']}:{r['port']}" if r["port"] is not None else r["addr"]


OUT_COLS = [("DESTINATION", _dest), ("PROTO", lambda r: r["proto"]), ("SERVICE", lambda r: r["service"]),
            ("PROGRAM", lambda r: ",".join(r["programs"]) or "(not captured)"), ("USER", lambda r: r["user"]),
            ("VIA", lambda r: r["iface"]), ("COUNT", lambda r: r["count"]), ("FIRST", lambda r: fmt_time(r["first_seen"])),
            ("LAST", lambda r: fmt_time(r["last_seen"]))]
IN_COLS = [("FROM", lambda r: r["addr"]), ("TO PORT", lambda r: f"{r['proto']}/{r['port']}"), ("SERVICE", lambda r: r["service"]),
           ("VIA", lambda r: r["iface"]), ("COUNT", lambda r: r["count"]), ("FIRST", lambda r: fmt_time(r["first_seen"])),
           ("LAST", lambda r: fmt_time(r["last_seen"]))]
TITLES = {"internet": "INTERNET", "mesh": "VICTORIOUS MESH (tailscale)", "lan": "LOCAL NETWORK"}


def render_text(s, caveats=True):
    lines = ["VictorLinux offline proof", "=" * 25]
    up = _dur(s["since_boot_s"])
    if s["status"] != "ok":
        lines += [f"STATUS: {s['headline'].upper()}", s["message"], ""]
        if caveats:
            lines += ["How this works:"] + ["- " + c for c in s["caveats"]]
        return "\n".join(lines)
    lines += [f"{s['headline']}  (up {up}, counting since {fmt_time(s['counting_since'])}, updated {s['age_s']:.0f}s ago)", s["message"], ""]
    for r in s["resets"]:
        lines.append(f"! {fmt_time(r['at'])}: {r['note']}")
    t = s["totals"]
    lines.append(f"Outbound connection attempts: internet {t['internet']}, mesh {t['mesh']}, local network {t['lan']}"
                 + (f", not itemised {s['not_itemised']}" if s["not_itemised"] else ""))
    for g in ("internet", "mesh", "lan"):
        lines += ["", f"OUTBOUND - {TITLES[g]} ({t[g]})"] + _table(s["outbound"][g], OUT_COLS)
    lines += ["", f"INBOUND (other devices reaching this PC): internet {t['inbound_internet']}, mesh {t['inbound_mesh']}, local network {t['inbound_lan']}"]
    for g in ("internet", "mesh", "lan"):
        if s["inbound"][g]:
            lines += [f"  from {TITLES[g].lower()}:"] + _table(s["inbound"][g], IN_COLS)
    notes = sorted({f"{n}: {r['program_note']}" for g in s["outbound"].values() for r in g for n in r["programs"] if r["program_note"]})
    if notes:
        lines += ["", "Program notes:"] + ["  " + n for n in notes]
    if caveats:
        lines += ["", "How this works:"] + ["- " + c for c in s["caveats"]]
    return "\n".join(lines)


# ---------------------------------------------------------------- command line (victor-diag net / victor-ctl net)
def load_summary(path=None, now=None):
    """Summary from the monitor's snapshot. Root with no monitor running may ask the kernel directly."""
    snap = read_snapshot(path)
    if snap is None and hasattr(os, "geteuid") and os.geteuid() == 0:
        snap = Monitor().snapshot(load_rules=False)
    return summarize(snap, now)


def exit_code(s):
    """0 = measured and nothing reached the internet; 1 = internet connection attempts were seen; 2 = not measuring/unknown."""
    if s["status"] != "ok" or s["verdict"] == "unknown":
        return 2
    return 1 if s["verdict"] == "traffic" else 0


def cli_main(argv, prog="victor-diag net", out=print, path=None):
    import argparse
    ap = argparse.ArgumentParser(prog=prog, description="Show what left this PC since boot, counted by the kernel. "
                                 "Exit status: 0 nothing reached the internet, 1 internet connection attempts seen, 2 not measuring.")
    ap.add_argument("--json", action="store_true", help="machine-readable summary")
    ap.add_argument("--brief", action="store_true", help="one line")
    ap.add_argument("--no-notes", action="store_true", help="leave out the 'How this works' notes")
    ap.add_argument("--watch", nargs="?", type=float, const=2.0, metavar="SECONDS", help="refresh until Ctrl-C")
    a = ap.parse_args(argv)

    def once():
        s = load_summary(path)
        if a.json:
            out(json.dumps(s, indent=2))
        elif a.brief:
            out(s["headline"] + (" - " + s["message"] if s["status"] != "ok" else ""))
        else:
            out(render_text(s, caveats=not a.no_notes))
        return exit_code(s)

    if not a.watch:
        return once()
    try:
        while True:
            out("\x1b[2J\x1b[H", end="") if out is print else None
            code = once()
            time.sleep(max(1.0, a.watch))
    except KeyboardInterrupt:
        return code
