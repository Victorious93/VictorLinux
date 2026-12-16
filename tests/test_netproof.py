"""Offline proof: fixture /proc sampler, nft expiry, and an optional network-namespace check.

The namespace test loads the shipped nftables.conf inside `unshare --net` and skips when that
needs privileges the runner does not have. A skip is not a pass of the physical-hardware gate.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ARCH = ROOT / "airootfs"
DEB = ROOT / "debian-edition/config/includes.chroot_after_packages"
FIXTURE = ROOT / "tests/fixtures/netproof/proc"
CONF = ARCH / "etc/nftables.conf"
sys.path.insert(0, str(ARCH / "usr/local/lib/victorlinux"))
import netproof  # noqa: E402


def users(uid):
    return {0: "root", 1000: "victor"}.get(int(uid), str(uid))


def test_committed_proc_fixture_groups_and_program(tmp_path):
    report = netproof.sample(proc_root=str(FIXTURE), ledger=str(tmp_path / "ledger.json"),
                             now=1_700_000_000, nft_docs=[], users=users)
    assert report["monitor"] == "nft" and report["verdict"] == "internet"
    internet = {(r["peer"], r["port"], r["program"]) for r in report["groups"]["internet"]}
    assert ("1.2.3.4", 443, "curl") in internet
    assert ("8.8.8.8", 53, "") in internet  # IPv4-mapped IPv6, normalized
    assert all(not r["peer"].startswith("127.") and r["peer"] != "::1" for group in report["groups"].values() for r in group)
    lan = {r["peer"] for r in report["groups"]["lan"]}
    assert lan == {"172.16.3.3", "192.168.1.1"}
    assert {r["peer"] for r in report["groups"]["mesh"]} == {"100.64.0.8"}
    assert {r["peer"] for r in report["groups"]["fleet"]} == {"10.1.2.3"}
    assert report["counts"]["inbound"] == 0
    assert report["counts"]["internet"] == 2
    # Kernel documentation example: 010310AC:9C4C is 172.16.3.1, remote 172.16.3.3:6000.
    flows, _ = netproof.parse_proc_net(
        "   2: 010310AC:9C4C 030310AC:1770 01 00000150:00000000 01:00000019 00000000  1000        0 4243 1 0 100 0 0 10 0\n",
        False, "tcp")
    assert flows[0]["local"] == "172.16.3.1" and flows[0]["peer"] == "172.16.3.3"
    assert flows[0]["local_port"] == 40012 and flows[0]["peer_port"] == 6000


def test_loopback_and_mapped_addresses_do_not_inflate_internet():
    assert netproof.classify("127.0.0.1", 443) == "loopback"
    assert netproof.classify("::1", 443) == "loopback"
    assert netproof.classify("::ffff:127.0.0.1", 80) == "loopback"
    assert netproof.parse_proc_ip("0000000000000000FFFF000008080808", True) == "8.8.8.8"
    assert netproof.classify("10.77.0.5", 9) == "lan"
    assert netproof.classify("100.64.0.8", 443) == "mesh"
    assert netproof.classify("100.64.0.8", 19970) == "fleet"
    assert netproof.classify("fd7a:115c:a1e0::1", 22) == "mesh"
    assert netproof.classify("8.8.8.8", 19970) == "internet"
    assert netproof.classify("192.0.2.1", 443) == "internet"


def _nft(direction, elements, timeout=31536000, size=65535):
    elems = []
    for val, expires, packets in elements:
        elems.append({"elem": {"val": {"concat": val}, "expires": expires,
                                "counter": {"packets": packets, "bytes": packets * 60}}})
    return direction, {"nftables": [{"set": {"timeout": timeout, "size": size, "elem": elems}}]}


def test_nft_expires_is_first_seen_and_counter_moves_last_seen(tmp_path):
    now = 1_700_000_000
    docs = [_nft("out", [(["1.2.3.4", "tcp", 443, 1000], 31536000 - 10, 2)]),
            _nft("out", [(["2001:db8::5", "tcp", 443, 1000], 31536000 - 3, 1)])]
    # Also accept the string form nft prints on some versions.
    docs.append(("out", {"nftables": [{"set": {"timeout": 31536000, "elem": [
        {"elem": {"val": "192.168.5.5 . udp . 53 . 1000", "expires": 31536000 - 4,
                  "counter": {"packets": 1, "bytes": 40}}}]}}]}))
    docs.append(_nft("in", [(["203.0.113.9", "tcp", 22, 0], 31536000 - 1, 1)]))
    docs.append(_nft("out", [(["127.0.0.1", "tcp", 80, 1000], 31536000, 9)]))
    ledger = tmp_path / "ledger.json"
    empty = tmp_path / "empty-proc"
    (empty / "net").mkdir(parents=True)
    for name in ("tcp", "tcp6", "udp", "udp6"):
        (empty / "net" / name).write_text("  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n")
    report = netproof.sample(proc_root=str(empty), ledger=str(ledger), now=now, nft_docs=docs, users=users)
    internet = {r["peer"]: r for r in report["groups"]["internet"]}
    assert internet["1.2.3.4"]["first_seen"] == netproof.iso(now - 10)
    assert internet["1.2.3.4"]["last_seen"] == internet["1.2.3.4"]["first_seen"]
    assert internet["1.2.3.4"]["user"] == "victor" and internet["1.2.3.4"]["packets"] == 2
    assert "2001:db8::5" in internet
    assert {r["peer"] for r in report["groups"]["lan"]} == {"192.168.5.5"}
    assert report["public_inbound"] == 1 and report["verdict"] == "internet"
    assert all(r["peer"] != "127.0.0.1" for group in report["groups"].values() for r in group)
    later = [_nft("out", [(["1.2.3.4", "tcp", 443, 1000], 31536000 - 40, 5)])]
    again = netproof.sample(proc_root=str(empty), ledger=str(ledger), now=now + 30, nft_docs=later, users=users)
    row = {r["peer"]: r for r in again["groups"]["internet"]}["1.2.3.4"]
    assert row["first_seen"] == "2023-11-14T22:13:10Z"
    assert row["last_seen"] == netproof.iso(now + 30)
    assert row["packets"] == 5


def test_missing_nft_and_full_set_do_not_claim_offline(tmp_path, monkeypatch):
    empty = tmp_path / "proc"
    (empty / "net").mkdir(parents=True)
    for name in ("tcp", "tcp6", "udp", "udp6"):
        (empty / "net" / name).write_text("")
    monkeypatch.setattr(netproof, "read_nft", lambda run=None: (None, "no such table"))
    report = netproof.sample(proc_root=str(empty), ledger=str(tmp_path / "a.json"), nft_docs=None, users=users)
    assert report["verdict"] == "unknown" and report["monitor"] == "proc-only"
    full = [_nft("out", [(["192.168.0.1", "udp", 53, 1000], 31536000, 1)], size=1)]
    report = netproof.sample(proc_root=str(empty), ledger=str(tmp_path / "b.json"), nft_docs=full, users=users)
    assert report["verdict"] == "unknown" and report["complete"] is False
    assert report["counts"]["lan"] == 1 and report["counts"]["internet"] == 0


def test_local_only_verdict_keeps_groups_apart(tmp_path):
    empty = tmp_path / "proc"
    (empty / "net").mkdir(parents=True)
    for name in ("tcp", "tcp6", "udp", "udp6"):
        (empty / "net" / name).write_text("")
    docs = [_nft("out", [(["10.77.0.20", "tcp", 8080, 1000], 31536000 - 2, 1)]),
            _nft("out", [(["100.64.1.4", "tcp", 22, 1000], 31536000 - 2, 1)]),
            _nft("out", [(["192.168.4.4", "tcp", 19970, 1000], 31536000 - 2, 1)]),
            _nft("in", [(["10.9.9.9", "tcp", 19970, 1000], 31536000 - 2, 1)])]
    report = netproof.sample(proc_root=str(empty), ledger="", now=1_700_000_000, nft_docs=docs, users=users)
    assert report["verdict"] == "local-only"
    assert report["counts"] == {"internet": 0, "lan": 1, "mesh": 1, "fleet": 1, "inbound": 1}
    assert report["groups"]["inbound"][0]["scope"] == "fleet"
    assert "not part of the internet count" in report["verdict_text"]


def test_editions_share_the_sampler_and_the_rules():
    assert (ARCH / "usr/local/lib/victorlinux/netproof.py").read_bytes() == \
        (DEB / "usr/local/lib/victorlinux/netproof.py").read_bytes()
    assert (ARCH / "usr/local/bin/victor-netproof").read_bytes() == (DEB / "usr/local/bin/victor-netproof").read_bytes()
    assert (ARCH / "etc/nftables.conf").read_bytes() == (DEB / "etc/nftables.conf").read_bytes()
    text = CONF.read_text()
    assert "table inet victor_netproof" in text
    assert "add @out4 { ip daddr . meta l4proto . th dport . meta skuid }" in text
    assert 'oifname "lo" return' in text and "timeout 365d" in text
    assert "policy accept" in text.split("table inet victor_netproof", 1)[1]
    html = (ARCH / "usr/local/lib/victorlinux/web/ext/privacy.html").read_text()
    for label in ("Internet", "Local network", "Mesh", "Inbound"):
        assert label in html
    assert "#fff" not in html.lower() and "background:#fff" not in html.lower() and "background: white" not in html.lower()
    js = (ARCH / "usr/local/lib/victorlinux/web/ext/privacy.js").read_text()
    assert "/api/privacy" in js and "Fleet" in js
    service = (ARCH / "etc/systemd/system/victor-netproof.service").read_text()
    assert "victor-netproof sample" in service
    assert "victor-netproof.service" in (ARCH / "root/customize_airootfs.sh.jinja2").read_text()
    assert "victor-netproof.service" in (ROOT / "debian-edition/config/hooks/live/0200-victor-config.hook.chroot").read_text()
    assert (ARCH / "etc/systemd/system/victor-netproof.service").read_bytes() == \
        (DEB / "etc/systemd/system/victor-netproof.service").read_bytes()


def test_control_center_route_reads_the_ledger(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.json"
    netproof.write_ledger(str(ledger), netproof.unknown_report("fixture"))
    monkeypatch.setenv("VICTOR_NETPROOF_LEDGER", str(ledger))
    import cc_ext.privacy as privacy
    status, body = privacy.state(None, {})
    assert status == 200 and body["verdict"] == "unknown" and body["verdict_text"]
    text = netproof.render_text(body)
    assert "Offline is not proven yet." in text and "Loopback is not counted." in text


def test_cli_privacy_verbs(tmp_path, monkeypatch):
    ledger = tmp_path / "ledger.json"
    empty = tmp_path / "proc"
    (empty / "net").mkdir(parents=True)
    for name in ("tcp", "tcp6", "udp", "udp6"):
        (empty / "net" / name).write_text("")
    report = netproof.sample(proc_root=str(empty), ledger=str(ledger), now=1_700_000_000, nft_docs=[], users=users)
    assert report["verdict"] == "offline"
    monkeypatch.setenv("VICTOR_NETPROOF_LEDGER", str(ledger))
    env = dict(os.environ, VICTOR_NETPROOF_LEDGER=str(ledger))
    diag = subprocess.run([sys.executable, str(ARCH / "usr/local/bin/victor-diag"), "privacy", "--json"],
                          capture_output=True, text=True, timeout=60, env=env)
    assert diag.returncode == 0, diag.stderr
    assert json.loads(diag.stdout)["verdict"] == "offline"
    human = subprocess.run([sys.executable, str(ARCH / "usr/local/bin/victor-diag"), "privacy"],
                           capture_output=True, text=True, timeout=60, env=env)
    assert "No TCP, UDP, or other IP destinations since boot" in human.stdout
    lib = str(DEB / "usr/local/lib/victorlinux")
    env["PYTHONPATH"] = lib
    for args in (["diag", "privacy"], ["netproof", "status"]):
        ctl = subprocess.run([sys.executable, str(DEB / "usr/local/bin/victor-ctl"), "--json", *args],
                             capture_output=True, text=True, timeout=60, env=env)
        assert ctl.returncode == 0, ctl.stderr
        assert json.loads(ctl.stdout)["counts"]["internet"] == 0


def _unprivileged(result):
    blob = (result.stderr or "") + (result.stdout or "")
    needles = ("password is required", "a password is required", "Operation not permitted",
               "unshare: unshare failed", "effective uid is not 0", "need to be root")
    return any(n in blob for n in needles)


def test_write_ledger_leaves_an_existing_directory_alone(tmp_path):
    parent = tmp_path / "shared"
    parent.mkdir(mode=0o777)
    os.chmod(parent, 0o777)
    netproof.write_ledger(str(parent / "ledger.json"), netproof.unknown_report("fixture"))
    assert (parent.stat().st_mode & 0o777) == 0o777
    fresh = tmp_path / "run" / "netproof" / "ledger.json"
    saved = os.umask(0o022)
    try:
        netproof.write_ledger(str(fresh), netproof.unknown_report("fixture"))
    finally:
        os.umask(saved)
    assert (fresh.parent.stat().st_mode & 0o777) == 0o755
    assert (fresh.stat().st_mode & 0o777) == 0o644


def test_nft_namespace_records_outbound_and_skips_loopback():
    missing = [tool for tool in ("nft", "unshare", "ip", "sudo") if shutil.which(tool) is None]
    if missing:
        pytest.skip(", ".join(missing) + " not installed")
    # sudo drops the environment, so the probe flag is an argument, not a variable.
    result = subprocess.run(["sudo", "-n", "unshare", "--net", sys.executable, __file__, "--probe", str(CONF)],
                            capture_output=True, text=True, timeout=40)
    if result.returncode != 0 and _unprivileged(result):
        pytest.skip("unprivileged: cannot create a network namespace (" + (result.stderr or result.stdout).strip()[:240] + ")")
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert result.stdout.strip().startswith("OK")


def probe(conf):
    """Run inside a fresh network namespace as root. Prints OK or FAIL."""
    subprocess.run(["nft", "-f", conf], check=True)
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    subprocess.run(["ip", "link", "add", "veth0", "type", "veth", "peer", "name", "veth1"], check=True)
    subprocess.run(["ip", "addr", "add", "10.50.0.1/24", "dev", "veth0"], check=True)
    subprocess.run(["ip", "-6", "addr", "add", "2001:db8:1::1/64", "dev", "veth0", "nodad"], check=True)
    subprocess.run(["ip", "link", "set", "veth0", "up"], check=True)
    subprocess.run(["ip", "link", "set", "veth1", "up"], check=True)
    for dest in ("1.2.3.4", "192.168.8.9", "100.64.0.8", "8.8.8.8"):
        subprocess.run(["ip", "route", "add", dest + "/32", "dev", "veth0"], check=True)
    subprocess.run(["ip", "-6", "route", "add", "2001:db8::5/128", "dev", "veth0"], check=True)
    held = []

    def connect(family, address, port):
        sock = socket.socket(family, socket.SOCK_STREAM)
        sock.settimeout(0.3)
        try:
            sock.connect((address, port))
        except OSError:
            pass
        held.append(sock)

    connect(socket.AF_INET, "127.0.0.1", 9)
    connect(socket.AF_INET6, "::1", 9)
    connect(socket.AF_INET, "1.2.3.4", 443)
    connect(socket.AF_INET, "192.168.8.9", 53)
    connect(socket.AF_INET, "100.64.0.8", 19970)
    udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    udp.sendto(b"hi", ("8.8.8.8", 53))
    held.append(udp)
    connect(socket.AF_INET6, "2001:db8::5", 443)
    if shutil.which("ping"):
        subprocess.run(["ping", "-c", "1", "-W", "1", "1.2.3.4"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    with tempfile.TemporaryDirectory(prefix="victor-netproof-") as directory:
        try:
            report = netproof.sample(proc_root="/proc", ledger=os.path.join(directory, "ledger.json"), users=users)
        finally:
            for sock in held:
                sock.close()
    peers = {r["peer"] for group in report["groups"].values() for r in group}
    problems = []
    if "127.0.0.1" in peers or "::1" in peers:
        problems.append("loopback was counted: " + ", ".join(sorted(peers)))
    internet = {r["peer"] for r in report["groups"]["internet"]}
    if "1.2.3.4" not in internet:
        problems.append("missing 1.2.3.4 in internet: " + json.dumps(report["counts"]))
    if "8.8.8.8" not in internet:
        problems.append("missing udp 8.8.8.8")
    if "2001:db8::5" not in internet:
        problems.append("missing ipv6 destination")
    if report["groups"]["lan"] and {r["peer"] for r in report["groups"]["lan"]} != {"192.168.8.9"}:
        problems.append("lan group " + str(report["groups"]["lan"]))
    elif not report["groups"]["lan"]:
        problems.append("missing lan 192.168.8.9")
    fleet = {r["peer"] for r in report["groups"]["fleet"]}
    if fleet != {"100.64.0.8"}:
        problems.append("fleet group " + str(fleet))
    curl = [r for r in report["groups"]["internet"] if r["peer"] == "1.2.3.4" and r["protocol"] == "tcp"]
    if not curl or not str(curl[0].get("program") or "").startswith("python"):
        problems.append("program not attached: " + json.dumps(curl))
    if curl and curl[0]["first_seen"][:16] != report["generated"][:16]:
        # first seen is within the same minute as this probe; expires resolution is one second
        from datetime import datetime
        seen = datetime.strptime(curl[0]["first_seen"], "%Y-%m-%dT%H:%M:%SZ")
        gen = datetime.strptime(report["generated"], "%Y-%m-%dT%H:%M:%SZ")
        if abs((gen - seen).total_seconds()) > 30:
            problems.append("first seen " + curl[0]["first_seen"] + " vs " + report["generated"])
    if shutil.which("ping"):
        icmp = [r for r in report["groups"]["internet"] if r["protocol"] == "icmp" and r["peer"] == "1.2.3.4"]
        if not icmp:
            problems.append("icmp to 1.2.3.4 was not counted")
    if problems:
        print("FAIL\n" + "\n".join(problems))
        return 1
    print("OK internet={0} lan={1} fleet={2}".format(
        report["counts"]["internet"], report["counts"]["lan"], report["counts"]["fleet"]))
    return 0


if __name__ == "__main__" and len(sys.argv) > 2 and sys.argv[1] == "--probe":
    raise SystemExit(probe(sys.argv[2]))
