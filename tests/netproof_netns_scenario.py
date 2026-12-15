"""Runs INSIDE a throw-away network namespace (see test_netproof_kernel.py). Loads the real RULES into the real kernel,
generates traffic over a veth pair and prints the monitor's snapshot as JSON. Never touches the host's network."""
import json
import os
import socket
import subprocess
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "airootfs", "usr", "local", "lib", "victorlinux"))
import netproof  # noqa: E402


def sh(*a, check=True):
    return subprocess.run(a, check=check, capture_output=True, text=True)


def tcp(host, port, timeout=0.2):
    s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET)
    s.settimeout(timeout)
    try:
        s.connect((host, port))
    except OSError:
        pass
    s.close()


def main():
    nft = os.environ.get("NFT", "nft")
    sh("ip", "link", "add", "v0", "type", "veth", "peer", "name", "v1")
    sh("ip", "link", "set", "lo", "up"); sh("ip", "link", "set", "v0", "up")
    sh("ip", "addr", "add", "10.9.0.1/24", "dev", "v0")
    sh("ip", "route", "add", "8.8.8.8/32", "via", "10.9.0.2")
    peer = subprocess.Popen(["unshare", "-n", "sleep", "60"])
    try:
        time.sleep(0.5)
        sh("ip", "link", "set", "v1", "netns", str(peer.pid))
        ns = ["nsenter", "-t", str(peer.pid), "-n"]
        sh(*ns, "ip", "link", "set", "lo", "up"); sh(*ns, "ip", "link", "set", "v1", "up")
        sh(*ns, "ip", "addr", "add", "10.9.0.2/24", "dev", "v1")
        mon = netproof.Monitor(nft=nft)
        snap0 = mon.snapshot()
        assert snap0["table_present"], snap0.get("error")
        for _ in range(2):
            tcp("127.0.0.1", 9)                      # loopback: must not count
        tcp("10.9.0.1", 9)                           # own LAN address is routed over lo: must not count
        tcp("10.9.0.2", 443, 2.4)                    # SYN is retransmitted while we wait: still ONE flow
        tcp("10.9.0.2", 443); tcp("10.9.0.2", 443)   # two more flows to the same destination
        tcp("8.8.8.8", 443); tcp("8.8.8.8", 443)     # "internet" (never leaves this namespace)
        u = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        u.sendto(b"x", ("8.8.8.8", 53)); u.sendto(b"x", ("8.8.8.8", 53))   # one UDP flow, two packets
        u.sendto(b"x", ("10.9.0.2", 5353))
        sh("ping", "-c", "1", "-W", "1", "10.9.0.2", check=False)            # ICMP (other protocol)
        for _ in range(2):                           # inbound attempts from the peer to a closed port
            sh(*ns, sys.executable, "-c", "import socket;s=socket.socket();s.settimeout(.3)\ntry: s.connect(('10.9.0.1',8080))\nexcept OSError: pass")
        time.sleep(0.3)
        snap = mon.snapshot()
        print(json.dumps({"first": snap0, "snap": snap, "summary": netproof.summarize(snap, snap["written"])}))
    finally:
        peer.terminate(); peer.wait()


main()
