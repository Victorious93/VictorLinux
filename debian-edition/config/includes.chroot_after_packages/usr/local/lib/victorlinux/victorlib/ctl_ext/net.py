"""victor-ctl net: offline proof - what left this PC since boot, counted by the kernel (see victorlib/netproof.py).

Read-only: it reads /run/victorlinux/netproof/snapshot.json written by the root monitor victor-netproofd and makes no
network connection. If the monitor is not running it says so instead of printing a zero."""
from .. import netproof

NAME = "net"


def register(sp):
    p = sp.add_parser(NAME, help="offline proof: what left this PC since boot (kernel-counted; read-only)")
    p.add_argument("--brief", action="store_true", help="one line")
    p.add_argument("--no-notes", action="store_true", help="leave out the 'How this works' notes")


def handle(a):
    s = netproof.load_summary()
    if getattr(a, "brief", False):
        return s["headline"] + (" - " + s["message"] if s["status"] != "ok" else "")
    if getattr(a, "json", False):
        return s
    return netproof.render_text(s, caveats=not getattr(a, "no_notes", False))
