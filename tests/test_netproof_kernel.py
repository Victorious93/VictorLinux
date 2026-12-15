"""Offline proof against the REAL kernel: the exact RULES text is loaded with real nft inside a throw-away network
namespace, real connections are made over a veth pair, and the counts are checked. Skipped when nft, unshare or
network namespaces are unavailable (needs root, or unprivileged user namespaces)."""
import json
import os
import shutil
import subprocess
import sys

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
SCENARIO = os.path.join(HERE, "netproof_netns_scenario.py")
NFT = os.environ.get("NFT") or shutil.which("nft") or ""


def _unshare_prefix():
    if not NFT or not shutil.which("unshare") or not shutil.which("ip"):
        return None
    for pre in (["unshare", "-n"] if os.geteuid() == 0 else None, ["unshare", "-rn"]):
        if not pre:
            continue
        try:
            r = subprocess.run(pre + ["sh", "-c", NFT + " add table inet vl_probe && " + NFT + " delete table inet vl_probe"],
                               capture_output=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            continue
        if r.returncode == 0:
            return pre
    return None


PREFIX = _unshare_prefix()
if os.environ.get("VICTOR_REQUIRE_KERNEL_TEST") and PREFIX is None:   # CI must really run this, never skip it
    raise RuntimeError("VICTOR_REQUIRE_KERNEL_TEST is set but nft or network namespaces are unavailable")
pytestmark = pytest.mark.skipif(PREFIX is None, reason="needs nft plus a usable network namespace")


@pytest.fixture(scope="module")
def result():
    env = dict(os.environ, NFT=NFT)
    r = subprocess.run(PREFIX + [sys.executable, SCENARIO], capture_output=True, text=True, timeout=300, env=env)
    assert r.returncode == 0, r.stderr[-2000:]
    return json.loads(r.stdout.strip().splitlines()[-1])


def rows(res, grp):
    return {(r["addr"], r["proto"], r["port"]): r for r in res["summary"]["outbound"][grp]}


def test_rules_load_and_start_at_zero(result):
    f = result["first"]
    assert f["table_present"] and f["counters"].get("out_new") == 0 and f["entries"] == []


def test_loopback_never_counts(result):
    s = result["summary"]
    every = [r for g in s["outbound"].values() for r in g]
    assert not [r for r in every if r["addr"].startswith("127.")]
    assert not [r for r in every if r["addr"] == "10.9.0.1"]     # own address is routed over lo


def test_each_flow_counts_once_even_with_retransmits(result):
    lan = rows(result, "lan")
    assert lan[("10.9.0.2", "tcp", 443)]["count"] == 3      # 3 connects (the first retransmitted its SYN)
    assert lan[("10.9.0.2", "udp", 5353)]["count"] == 1


def test_internet_is_separate_and_udp_flow_is_one(result):
    net = rows(result, "internet")
    assert net[("8.8.8.8", "tcp", 443)]["count"] == 2
    assert net[("8.8.8.8", "udp", 53)]["count"] == 1        # two datagrams, one flow
    assert result["summary"]["totals"]["internet"] == 3
    assert result["summary"]["verdict"] == "traffic"
    r = net[("8.8.8.8", "tcp", 443)]
    assert r["iface"] == "v0" and r["service"] == "HTTPS" and r["first_seen"] and r["user"] != ""


def test_totals_add_up_nothing_hidden(result):
    s = result["summary"]
    assert s["not_itemised"] == 0
    assert s["totals"]["outbound_all"] == s["totals"]["internet"] + s["totals"]["lan"] + s["totals"]["mesh"]


def test_inbound_is_counted_apart_from_outbound(result):
    s = result["summary"]
    inn = {(r["addr"], r["port"]): r for r in s["inbound"]["lan"]}
    assert inn[("10.9.0.2", 8080)]["count"] == 2 and inn[("10.9.0.2", 8080)]["iface"] == "v0"
    assert s["totals"]["inbound_lan"] >= 2
