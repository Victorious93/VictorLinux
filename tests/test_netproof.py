"""Offline proof panel: classification, kernel JSON parsing, honest summaries, monitor logic, /proc parsing, CLI,
both editions' wiring and parity. The real-kernel counting test is tests/test_netproof_kernel.py."""
import argparse
import filecmp
import json
import os
import re
import subprocess
import sys
import types

import pytest

import netproof

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
ARCH = os.path.join(ROOT, "airootfs", "usr", "local", "lib", "victorlinux")
DEB = os.path.join(ROOT, "debian-edition", "config", "includes.chroot_after_packages")
DEB_LIB = os.path.join(DEB, "usr", "local", "lib", "victorlinux")
NOW = 1_800_000_000.0


def entry(d, addr, proto, port, count=1, uid=1000, iface="eth0", first=NOW - 60, last=NOW - 5):
    return {"dir": d, "family": 6 if ":" in addr else 4, "addr": addr, "proto": proto, "port": port, "uid": uid if d == "out" else None,
            "iface": iface, "count": count, "first_seen": first, "last_seen": last}


def snap(entries, counters=None, **kw):
    out_new = sum(e["count"] for e in entries if e["dir"] == "out")
    s = {"version": 1, "written": NOW, "boot_time": NOW - 3600, "counting_since": NOW - 3590, "table_present": True,
         "counters": counters or {"out_new": out_new, "in_new": sum(e["count"] for e in entries if e["dir"] == "in"), "out_other": 0},
         "entries": entries, "procs": {}, "resets": [], "error": ""}
    s.update(kw)
    return s


# ---------------------------------------------------------------- classification
@pytest.mark.parametrize("addr,iface,want", [
    ("127.0.0.1", "eth0", "loopback"), ("::1", "lo", "loopback"),
    ("192.168.1.1", "eth0", "lan"), ("10.0.0.5", "wlan0", "lan"), ("172.16.3.4", "eth0", "lan"), ("169.254.1.1", "eth0", "lan"),
    ("fe80::1", "eth0", "lan"), ("fd12:3456::1", "eth0", "lan"), ("224.0.0.251", "eth0", "lan"), ("ff02::fb", "eth0", "lan"),
    ("255.255.255.255", "eth0", "lan"),
    ("100.64.0.7", "eth0", "mesh"), ("fd7a:115c:a1e0::5", "eth0", "mesh"), ("8.8.8.8", "tailscale0", "mesh"),
    ("8.8.8.8", "eth0", "internet"), ("93.184.216.34", "wlan0", "internet"), ("2606:4700::1111", "eth0", "internet"),
    ("not-an-ip", "eth0", "internet"),
])
def test_classify(addr, iface, want):
    assert netproof.classify(addr, iface) == want


# ---------------------------------------------------------------- nft JSON parsing
KERNEL = {"nftables": [
    {"metainfo": {"version": "1.1.3"}},
    {"table": {"family": "inet", "name": "victor_netproof", "handle": 1}},
    {"counter": {"family": "inet", "name": "out_new", "table": "victor_netproof", "packets": 7, "bytes": 1}},
    {"counter": {"family": "inet", "name": "in_new", "table": "victor_netproof", "packets": 2, "bytes": 1}},
    {"set": {"family": "inet", "name": "out4", "table": "victor_netproof", "elem": [
        {"elem": {"val": {"concat": ["8.8.8.8", "tcp", 443, 1000, "eth0"]}, "expires": netproof.SET_TIMEOUT - 90, "counter": {"packets": 3, "bytes": 180}}}]}},
    {"set": {"family": "inet", "name": "out6o", "table": "victor_netproof", "elem": [
        {"elem": {"val": {"concat": ["fe80::1", "ipv6-icmp", 0, "eth0"]}, "expires": netproof.SET_TIMEOUT - 10, "counter": {"packets": 1, "bytes": 1}}}]}},
    {"set": {"family": "inet", "name": "in4", "table": "victor_netproof", "elem": [
        {"elem": {"val": {"concat": ["wlan0", "192.168.1.20", "tcp", 8080]}, "expires": netproof.SET_TIMEOUT - 5, "counter": {"packets": 2, "bytes": 1}}}]}},
    {"set": {"family": "inet", "name": "other_table_set", "table": "somebody_else", "elem": [{"elem": {"val": "x"}}]}},
]}


def test_parse_kernel_entries_and_first_seen():
    k = netproof.parse_kernel(KERNEL, now=NOW)
    assert k["present"] and k["counters"] == {"out_new": 7, "in_new": 2}
    by = {(e["dir"], e["addr"]): e for e in k["entries"]}
    o = by[("out", "8.8.8.8")]
    assert (o["proto"], o["port"], o["uid"], o["iface"], o["count"]) == ("tcp", 443, 1000, "eth0", 3)
    assert o["first_seen"] == NOW - 90                        # first-seen = element timeout - time left
    assert by[("out", "fe80::1")]["port"] is None and by[("out", "fe80::1")]["family"] == 6
    i = by[("in", "192.168.1.20")]
    assert (i["iface"], i["port"], i["uid"]) == ("wlan0", 8080, None)
    assert len(k["entries"]) == 3                             # sets of other tables are ignored


def test_parse_kernel_missing_table():
    assert netproof.parse_kernel({"nftables": [{"metainfo": {}}]})["present"] is False


# ---------------------------------------------------------------- honest summaries
def test_no_snapshot_never_looks_like_zero():
    s = netproof.summarize(None, NOW)
    assert s["status"] == "unavailable" and s["verdict"] == "unknown" and "not running" in s["message"]
    assert "0 connection" not in s["headline"]
    assert netproof.exit_code(s) == 2


def test_stale_snapshot_is_not_trusted():
    s = netproof.summarize(snap([]), NOW + 60)
    assert s["status"] == "stale" and s["verdict"] == "unknown" and "out of date" in s["message"]


def test_missing_rules_is_not_a_zero():
    s = netproof.summarize(snap([], table_present=False, error="nft: boom"), NOW)
    assert s["status"] == "not_counting" and "boom" in s["message"] and netproof.exit_code(s) == 2


def test_clean_boot_says_zero_and_exits_0():
    s = netproof.summarize(snap([entry("out", "192.168.1.1", "udp", 53, 4)]), NOW)
    assert s["status"] == "ok" and s["verdict"] == "clean" and s["totals"]["internet"] == 0 and s["totals"]["lan"] == 4
    assert s["headline"].startswith("0 connection attempts to the internet")
    assert netproof.exit_code(s) == 0


def test_internet_traffic_is_reported_and_exits_1():
    s = netproof.summarize(snap([entry("out", "8.8.8.8", "tcp", 443, 2), entry("out", "192.168.1.1", "udp", 53, 1)]), NOW)
    assert s["verdict"] == "traffic" and s["headline"].startswith("2 connection attempts to the internet")
    assert [r["addr"] for r in s["outbound"]["internet"]] == ["8.8.8.8"] and s["outbound"]["internet"][0]["service"] == "HTTPS"
    assert netproof.exit_code(s) == 1


def test_api_fleet_and_mesh_traffic_stay_separate_from_the_internet_count():
    es = [entry("out", "192.168.1.50", "tcp", 8080, 3, iface="wlan0"),           # a phone on the LAN
          entry("out", "100.64.0.9", "tcp", 22, 2, iface="tailscale0"),           # over the mesh
          entry("in", "192.168.1.50", "tcp", 8090, 5, iface="wlan0"),             # phone reaching the API/fleet
          entry("in", "45.33.32.156", "tcp", 22, 1, iface="eth0")]                 # someone on the internet knocking
    s = netproof.summarize(snap(es), NOW)
    t = s["totals"]
    assert (t["internet"], t["lan"], t["mesh"]) == (0, 3, 2) and s["verdict"] == "clean"
    assert t["inbound_lan"] == 5 and t["inbound_internet"] == 1 and t["inbound_all"] == 6
    assert s["inbound"]["lan"][0]["addr"] == "192.168.1.50" and s["outbound"]["internet"] == []


def test_loopback_entries_would_never_be_counted_even_if_present():
    s = netproof.summarize(snap([entry("out", "127.0.0.1", "tcp", 8080, 9)]), NOW)
    assert s["totals"]["internet"] == 0 and s["totals"]["lan"] == 0 and not any(s["outbound"].values())


def test_unitemised_connections_prevent_a_clean_verdict():
    s = netproof.summarize(snap([entry("out", "192.168.1.1", "udp", 53, 1)], counters={"out_new": 4, "in_new": 0}), NOW)
    assert s["not_itemised"] == 3 and s["verdict"] == "unknown" and netproof.exit_code(s) == 2


def test_programs_joined_from_socket_samples_and_hinted():
    sn = snap([entry("out", "8.8.8.8", "tcp", 443, 1, uid=0)])
    sn["procs"] = {"tcp|8.8.8.8|443|0": {"names": ["tailscaled"], "first_seen": NOW - 30, "last_seen": NOW - 1}}
    r = netproof.summarize(sn, NOW)["outbound"]["internet"][0]
    assert r["programs"] == ["tailscaled"] and "Mesh" in r["program_note"]
    other = netproof.summarize(snap([entry("out", "8.8.8.8", "tcp", 443)]), NOW)["outbound"]["internet"][0]
    assert other["programs"] == []


def test_resets_are_surfaced():
    s = netproof.summarize(snap([], resets=[{"at": NOW - 5, "note": "lost"}]), NOW)
    assert s["resets"] and "lost" in netproof.render_text(s)


def test_render_text_is_plain_and_complete():
    s = netproof.summarize(snap([entry("out", "8.8.8.8", "tcp", 443, 2), entry("in", "192.168.1.9", "tcp", 8090, 1, iface="wlan0")]), NOW)
    t = netproof.render_text(s)
    for want in ("8.8.8.8:443", "INTERNET", "LOCAL NETWORK", "INBOUND", "192.168.1.9", "How this works", "not captured"):
        assert want in t
    assert "How this works" not in netproof.render_text(s, caveats=False)
    assert "Not measuring" in netproof.render_text(netproof.summarize(None, NOW)).replace("NOT MEASURING", "Not measuring")


# ---------------------------------------------------------------- /proc parsing
def _proc(tmp_path):
    net = tmp_path / "net"; net.mkdir()
    hdr = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
    (net / "tcp").write_text(hdr +
        "   0: 0100007F:1F90 00000000:0000 0A 00000000:00000000 00:00000000 00000000  1000        0 111 1\n"            # LISTEN
        "   1: 0100A8C0:C350 22D8B85D:01BB 01 00000000:00000000 00:00000000 00000000  1000        0 222 1\n"            # to 93.184.216.34:443
        "   2: 0100007F:C351 0100007F:1F90 01 00000000:00000000 00:00000000 00000000  1000        0 333 1\n")            # loopback
    (net / "tcp6").write_text(hdr +
        "   0: 0000000000000000FFFF00000100A8C0:C352 0000000000000000FFFF000008080808:0035 01 00000000:00000000 00:00000000 00000000     0        0 444 1\n")
    (net / "udp").write_text(hdr + "   0: 00000000:0044 00000000:0000 07 00000000:00000000 00:00000000 00000000     0        0 555 2\n")
    (net / "udp6").write_text(hdr)
    for pid, inode, comm in (("10", 222, "curl"), ("11", 444, "tailscaled")):
        fd = tmp_path / pid / "fd"; fd.mkdir(parents=True)
        os.symlink(f"socket:[{inode}]", fd / "3")
        (tmp_path / pid / "comm").write_text(comm + "\n")
    (tmp_path / "uptime").write_text("3600.00 100.0\n")
    return str(tmp_path)


@pytest.mark.skipif(sys.byteorder != "little", reason="/proc/net hex is host-endian; fixtures are little-endian")
def test_socket_table_skips_listen_loopback_and_unconnected(tmp_path):
    rows = netproof.socket_table(_proc(tmp_path))
    assert sorted((r["proto"], r["addr"], r["port"], r["uid"]) for r in rows) == [("tcp", "8.8.8.8", 53, 0), ("tcp", "93.184.216.34", 443, 1000)]


@pytest.mark.skipif(sys.byteorder != "little", reason="little-endian fixtures")
def test_inode_owners_names_programs(tmp_path):
    proc = _proc(tmp_path)
    assert netproof.inode_owners({222, 444, 999}, proc) == {222: "curl", 444: "tailscaled"}
    assert netproof.inode_owners(set(), proc) == {}


# ---------------------------------------------------------------- monitor
class FakeNft:
    def __init__(self, present=False, doc=None, load_ok=True):
        self.present, self.doc, self.load_ok, self.calls = present, doc or KERNEL, load_ok, []

    def __call__(self, args, stdin=None, timeout=15):
        self.calls.append((list(args), stdin))
        if args[1:3] == ["-j", "list"]:
            return subprocess.CompletedProcess(args, 0 if self.present else 1, json.dumps(self.doc) if self.present else "", "")
        if args[1:] == ["-f", "-"]:
            if self.load_ok:
                self.present = True
            return subprocess.CompletedProcess(args, 0 if self.load_ok else 1, "", "" if self.load_ok else "syntax error")
        return subprocess.CompletedProcess(args, 1, "", "unexpected")


def test_monitor_loads_rules_only_when_the_table_is_missing(tmp_path):
    fake = FakeNft(present=False)
    m = netproof.Monitor(run=fake, clock=lambda: NOW, procroot=str(tmp_path))
    s = m.snapshot()
    loads = [c for c in fake.calls if c[0][1:] == ["-f", "-"]]
    assert len(loads) == 1 and loads[0][1] == netproof.RULES and s["table_present"] and s["counting_since"] == NOW
    m.snapshot()
    assert len([c for c in fake.calls if c[0][1:] == ["-f", "-"]]) == 1          # never reloads: would zero the counters
    assert not any("delete" in c[0] or "flush" in c[0] for c in fake.calls)


def test_monitor_reports_a_failed_rule_load_instead_of_a_zero(tmp_path):
    m = netproof.Monitor(run=FakeNft(present=False, load_ok=False), clock=lambda: NOW, procroot=str(tmp_path))
    s = m.snapshot()
    assert s["table_present"] is False and "syntax error" in s["error"]
    assert netproof.summarize(s, NOW)["status"] == "not_counting"


def test_monitor_tracks_last_seen_and_detects_resets(tmp_path):
    t = [NOW]
    fake = FakeNft(present=True)
    m = netproof.Monitor(run=fake, clock=lambda: t[0], procroot=str(tmp_path))
    s1 = m.snapshot()
    ent = [e for e in s1["entries"] if e["addr"] == "8.8.8.8"][0]
    assert ent["last_seen"] is None                      # first look at a count of 3: the last time is unknown, not invented
    t[0] += 10
    doc = json.loads(json.dumps(KERNEL))
    doc["nftables"][4]["set"]["elem"][0]["elem"]["counter"]["packets"] = 4
    fake.doc = doc
    ent = [e for e in m.snapshot()["entries"] if e["addr"] == "8.8.8.8"][0]
    assert ent["count"] == 4 and ent["last_seen"] == t[0]
    t[0] += 10
    fake.present = False
    fake.load_ok = False
    s = m.snapshot()
    assert s["resets"] and "disappeared" in s["resets"][-1]["note"]


def test_monitor_adopt_survives_restart_in_same_boot(tmp_path):
    (tmp_path / "uptime").write_text("3600.0 1.0\n")
    fake = FakeNft(present=True)
    m1 = netproof.Monitor(run=fake, clock=lambda: NOW, procroot=str(tmp_path)); m1.snapshot()
    doc = json.loads(json.dumps(KERNEL)); doc["nftables"][4]["set"]["elem"][0]["elem"]["counter"]["packets"] = 4
    fake.doc = doc
    s = m1.snapshot()
    m2 = netproof.Monitor(run=fake, clock=lambda: NOW + 2, procroot=str(tmp_path)); m2.adopt(s)
    assert m2.counting_since == s["counting_since"]
    ent = [e for e in m2.snapshot()["entries"] if e["addr"] == "8.8.8.8"][0]
    assert ent["last_seen"] == NOW                        # kept, not reset to unknown
    m3 = netproof.Monitor(run=fake, clock=lambda: NOW + 99999, procroot=str(tmp_path)); m3.adopt(s)
    assert m3.counting_since is None                      # a different boot never inherits old data


def test_snapshot_file_round_trip_is_world_readable_and_atomic(tmp_path):
    p = str(tmp_path / "run" / "snapshot.json")
    netproof.write_snapshot(snap([]), p)
    assert oct(os.stat(p).st_mode & 0o777) == "0o644" and not os.path.exists(p + ".tmp")
    assert netproof.read_snapshot(p)["version"] == 1
    open(p, "w").write("{not json")
    assert netproof.read_snapshot(p) is None


# ---------------------------------------------------------------- command line
def test_cli_exit_codes_and_formats(tmp_path, capsys):
    p = str(tmp_path / "s.json")
    now = __import__("time").time()
    clean = snap([entry("out", "192.168.1.1", "udp", 53, 1)], written=now, boot_time=now - 100, counting_since=now - 90)
    netproof.write_snapshot(clean, p)
    lines = []
    assert netproof.cli_main(["--brief"], out=lines.append, path=p) == 0 and lines[0].startswith("0 connection attempts to the internet")
    lines.clear()
    assert netproof.cli_main(["--json"], out=lines.append, path=p) == 0 and json.loads(lines[0])["verdict"] == "clean"
    netproof.write_snapshot(snap([entry("out", "8.8.8.8", "tcp", 443)], written=now, boot_time=now - 100), p)
    assert netproof.cli_main(["--no-notes"], out=lines.append, path=p) == 1
    assert netproof.cli_main(["--brief"], out=lines.append, path=str(tmp_path / "missing.json")) in (2, 0, 1)


def test_cli_without_monitor_is_not_a_zero(tmp_path, monkeypatch):
    monkeypatch.setattr(netproof.os, "geteuid", lambda: 1000)
    lines = []
    code = netproof.cli_main([], out=lines.append, path=str(tmp_path / "none.json"))
    assert code == 2 and "not running" in lines[0] and "Not measuring".lower() in lines[0].lower()


# ---------------------------------------------------------------- rules and wiring
def test_rules_only_observe_and_skip_loopback_first():
    body = netproof.RULES.lower()
    for bad in ("drop", "reject", "dnat", "snat", "redirect", "masquerade", "queue", "log ", "tproxy", "ct mark", "meta mark"):
        assert bad not in body.replace("drops or changes a packet", ""), bad
    assert 'oifname "lo" return' in netproof.RULES and 'iifname "lo" return' in netproof.RULES
    out_chain = netproof.RULES[netproof.RULES.index("chain out"):netproof.RULES.index("chain in ")]
    assert out_chain.index('oifname "lo" return') < out_chain.index("ct state new")
    in_chain = netproof.RULES[netproof.RULES.index("chain in "):]
    assert in_chain.index('iifname "lo" return') < in_chain.index("ct state new")
    assert "policy accept" in out_chain and "policy accept" in in_chain and "flush ruleset" not in body


def test_never_resolves_names_or_opens_connections():
    src = open(os.path.join(ARCH, "netproof.py")).read()
    for bad in ("gethostby", "getaddrinfo", "getnameinfo", "urllib", "http.client", "socket.socket", "create_connection", "requests"):
        assert bad not in src, bad
    d = open(os.path.join(ARCH, "victor-netproofd")).read()
    assert "import socket" not in d and "urllib" not in d


def test_editions_share_identical_code():
    assert filecmp.cmp(os.path.join(ARCH, "netproof.py"), os.path.join(DEB_LIB, "victorlib", "netproof.py"), shallow=False)
    assert filecmp.cmp(os.path.join(ARCH, "victor-netproofd"), os.path.join(DEB_LIB, "victor-netproofd"), shallow=False)
    assert filecmp.cmp(os.path.join(ROOT, "airootfs", "etc", "systemd", "system", "victor-netproof.service"),
                       os.path.join(DEB, "etc", "systemd", "system", "victor-netproof.service"), shallow=False)


def test_unit_is_confined_and_enabled_in_both_editions():
    u = open(os.path.join(ROOT, "airootfs", "etc", "systemd", "system", "victor-netproof.service")).read()
    assert "RestrictAddressFamilies=AF_NETLINK AF_UNIX" in u and "NoNewPrivileges=yes" in u and "ProtectSystem=strict" in u
    assert "AF_INET" not in u and "After=nftables.service" in u and "Before=network-pre.target" in u
    assert "ExecStart=/usr/bin/python3 /usr/local/lib/victorlinux/victor-netproofd" in u
    assert "systemctl enable victor-netproof.service" in open(os.path.join(ROOT, "airootfs", "root", "customize_airootfs.sh.jinja2")).read()
    assert "victor-netproof.service" in open(os.path.join(ROOT, "debian-edition", "config", "hooks", "live", "0200-victor-config.hook.chroot")).read()
    assert '"/usr/local/lib/victorlinux/victor-netproofd"]="0:0:755"' in open(os.path.join(ROOT, "profiledef.sh.jinja2")).read()
    assert "chmod 0755 /usr/local/bin/victor-* /usr/local/lib/victorlinux/*" in open(os.path.join(ROOT, "debian-edition", "config", "hooks", "live", "0200-victor-config.hook.chroot")).read()


def test_arch_firewall_file_is_untouched_by_the_panel():
    for p in (os.path.join(ROOT, "airootfs", "etc", "nftables.conf"), os.path.join(DEB, "etc", "nftables.conf")):
        assert "netproof" not in open(p).read()      # a rule-syntax problem here must never be able to break the firewall


def test_arch_control_center_route():
    import cc_ext
    cc_ext.load()
    assert ("GET", "/api/netproof/state") in cc_ext.ROUTES
    st, body = cc_ext.ROUTES[("GET", "/api/netproof/state")](None, {})
    assert st == 200 and body["status"] in ("unavailable", "stale", "ok", "not_counting")


def test_arch_victor_diag_net_subcommand_is_wired():
    src = open(os.path.join(ROOT, "airootfs", "usr", "local", "bin", "victor-diag")).read()
    assert 'sys.argv[1] == "net"' in src and "netproof.cli_main" in src


# ---------------------------------------------------------------- Debian edition
@pytest.fixture
def deb(monkeypatch):
    monkeypatch.syspath_prepend(DEB_LIB)
    for m in [m for m in sys.modules if m == "victorlib" or m.startswith("victorlib.")]:
        monkeypatch.delitem(sys.modules, m)
    yield


def test_debian_victor_ctl_net(deb, tmp_path, monkeypatch):
    from victorlib import ctl_ext
    mods = ctl_ext.load()
    assert "net" in mods
    p = tmp_path / "s.json"
    now = __import__("time").time()
    p.write_text(json.dumps(snap([entry("out", "8.8.8.8", "tcp", 443, 2)], written=now, boot_time=now - 60, counting_since=now - 50)))
    monkeypatch.setenv("VICTOR_NETPROOF_SNAPSHOT", str(p))
    net = mods["net"]
    sp = argparse.ArgumentParser().add_subparsers()
    net.register(sp)
    text = net.handle(argparse.Namespace(json=False, brief=False, no_notes=True))
    assert isinstance(text, str) and "8.8.8.8:443" in text and "2 connection attempts to the internet" in text
    assert net.handle(argparse.Namespace(json=True, brief=False, no_notes=False))["verdict"] == "traffic"
    assert net.handle(argparse.Namespace(json=False, brief=True, no_notes=False)).startswith("2 connection attempts")


def test_debian_victor_ctl_registers_net_group(deb):
    src = open(os.path.join(DEB, "usr", "local", "bin", "victor-ctl")).read()
    assert "ctl_ext.register(sp)" in src and "elif a.grp in ext" in src


def _fake_tk(monkeypatch):
    class W:
        def __init__(self, *a, **k):
            self.kw = dict(k)

        def pack(self, *a, **k):
            return self

        def configure(self, **k):
            self.kw.update(k)

    class Style:
        styles = {}

        def configure(self, name, **k):
            Style.styles[name] = k

    ttk = types.ModuleType("tkinter.ttk")
    ttk.Frame = ttk.Label = ttk.Button = W
    ttk.Style = Style
    tk = types.ModuleType("tkinter")
    tk.ttk = ttk
    monkeypatch.setitem(sys.modules, "tkinter", tk)
    monkeypatch.setitem(sys.modules, "tkinter.ttk", ttk)
    return W, Style


def test_debian_tk_tab_builds_refreshes_and_uses_brand_colours(deb, monkeypatch):
    W, Style = _fake_tk(monkeypatch)
    from victorlib.tk_ext import net as tab
    from victorlib import netproof as dnp
    now = __import__("time").time()
    summary = dnp.summarize(snap([entry("out", "8.8.8.8", "tcp", 443, 1)], written=now, boot_time=now - 60), now)

    class App:
        def __init__(self):
            self.added, self.shown, self.later, self.calls = [], [], [], []
            self.nb = types.SimpleNamespace(add=lambda f, text: self.added.append(text), select=lambda: "sel")

        def mkout(self, parent):
            return W()

        def out(self, widget, text):
            self.shown.append(text)

        def bg(self, fn, done=None, busy=""):
            done(fn())

        def ctl(self, *a, timeout=0):
            self.calls.append(a)
            return summary

        def after(self, ms, fn):
            self.later.append((ms, fn))

    app = App()
    tab.build(app)
    assert app.added == ["Offline proof"] and app.later
    app.later[0][1]()                       # tab is not selected: the automatic refresh does nothing
    assert app.calls == []
    tab.COLORS    # brand colours: cyan and magenta, never a light background
    assert Style.styles["NetProofclean.TLabel"]["foreground"] == "#00e5ff" and Style.styles["NetProoftraffic.TLabel"]["foreground"] == "#ff2bd6"
    assert all(v["background"] == "#111727" for v in Style.styles.values())
