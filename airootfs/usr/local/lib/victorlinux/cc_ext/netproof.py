"""Offline proof tab (Arch): what left this PC since boot, counted by the kernel (see netproof.py).

Read-only. The numbers come from /run/victorlinux/netproof/snapshot.json, written by the root monitor victor-netproofd,
so this module needs no privileges and makes no network connection. When the monitor is not running the route says so
instead of showing a zero."""
import netproof


def state(app, q):
    return 200, netproof.summarize(netproof.read_snapshot())


ROUTES = {("GET", "/api/netproof/state"): state}
