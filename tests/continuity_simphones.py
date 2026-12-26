"""Browser-test helper: simulated phones for the Control Center Continuity tab.

Talks to the coordinator that the Control Center started (VICTOR_FLEET_DIR/admin.sock) and enrolls simulated
phones over the real pinned TLS worker API. Prints device ids only, never pairing secrets or credentials.
Not a phone: it proves the coordinator and the Control Center, not Android.

  continuity_simphones.py pair NAME [NAME...]        enroll simulated phones, print {name: device_id}
  continuity_simphones.py ask DEVICE_ID DIR CAP      submit a Continuity request as that phone
  continuity_simphones.py state DEVICE_ID REQ_ID     read a Continuity request state
"""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "fleet"))
sys.path.insert(0, str(ROOT / "fleet" / "tests"))

from simworker import SimWorker  # noqa: E402
from victorfleet.cli import UnixConn  # noqa: E402

STATE = Path(os.environ["VICTOR_SIMPHONE_STATE"])
SOCK = os.path.join(os.environ["VICTOR_FLEET_DIR"], "admin.sock")


def admin(method, path, body=None):
    c = UnixConn(SOCK)
    try:
        c.request(method, path, json.dumps(body) if body is not None else None, {"Content-Type": "application/json"})
        r = c.getresponse()
        return r.status, json.loads(r.read() or b"{}")
    finally:
        c.close()


def load():
    return json.loads(STATE.read_text()) if STATE.exists() else {}


def phone_for(dev):
    info = load()[dev]
    _, st = admin("GET", "/status")
    host, port = st["bind"].rsplit(":", 1)
    w = SimWorker(host, int(port), st["fingerprint_sha256"], info["name"])
    w.device_id, w.token = dev, info["token"]
    return w


def main(argv):
    cmd = argv[0]
    if cmd == "pair":
        saved = load()
        out = {}
        _, st = admin("GET", "/status")
        host, port = st["bind"].rsplit(":", 1)
        for name in argv[1:]:
            _, p = admin("POST", "/pair", {"ttl_s": 600})
            w = SimWorker(host, int(port), st["fingerprint_sha256"], name)
            status, body = w.enroll(p["pairing_secret"])
            if status != 200:
                print(json.dumps({"error": "enroll failed", "status": status}))
                return 1
            saved[w.device_id] = {"name": name, "token": w.token}
            out[name] = w.device_id
        STATE.write_text(json.dumps(saved))
        os.chmod(STATE, 0o600)
        print(json.dumps(out))
        return 0
    if cmd == "ask":
        w = phone_for(argv[1])
        status, out, _ = w.req("POST", "/v1/continuity/request", {"direction": argv[2], "capability": argv[3]})
        print(json.dumps({"status": status, "allowed": out.get("allowed"), "request_id": out.get("request_id"),
                          "reason": out.get("reason")}))
        return 0
    if cmd == "state":
        w = phone_for(argv[1])
        status, out, _ = w.req("GET", "/v1/continuity/requests/" + argv[2])
        print(json.dumps({"status": status, "state": out.get("state")}))
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
