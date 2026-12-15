"""Privacy tab: read the offline-proof ledger. The sampler is root; this route only reads the file.

The Control Center listener is still 127.0.0.1, and this route uses the same token and Host checks
as every other /api route. It does not sample, open a port, or contact the network.
"""
import netproof


def state(app, query):
    return 200, netproof.read_report()


ROUTES = {("GET", "/api/privacy"): state}
