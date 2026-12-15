"""victor-ctl netproof: the same offline-proof ledger as `victor-ctl diag privacy` and `victor-diag privacy`."""
import netproof

NAME = "netproof"


def register(sp):
    parser = sp.add_parser(NAME, help="offline proof: destinations since boot, with LAN, mesh, and fleet kept out of the internet count")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("status", help="JSON ledger (loopback omitted)")
    sub.add_parser("show", help="same as status")


def handle(args):
    return netproof.read_report()
