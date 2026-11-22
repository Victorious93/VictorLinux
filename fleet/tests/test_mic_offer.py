"""Microphone offer over fleet messaging: delivered to ONE phone over the pinned, authenticated channel; the secret
is held in memory only (never in SQLite, the WAL, the events log or any file); expiry, revocation, reserved topics."""
import json, os, secrets, sys, time, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.dirname(__file__))
from test_fleet import Base                                  # noqa: E402
from victorfleet.protocol import ProtocolError, validate_mic_offer  # noqa: E402
from victorfleet.scheduler import Coordinator                # noqa: E402

SECRET = secrets.token_hex(32)
SPKI = "ab" * 32


def offer(provider="droidcommand", secret=SECRET, exp=None, host="192.168.1.20"):
    return ";".join(["vmic1", host, "47821", "sess1", secret, "pc1", "nord1", provider, SPKI, str(int(exp or time.time() + 600))])


def free_port():
    import socket
    with socket.socket() as k:
        k.bind(("127.0.0.1", 0))
        return k.getsockname()[1]


def socket_hostname_ok(v):
    return v if v and len(v) <= 48 else None


def secrets_on_disk(root, needle):
    hits = []
    for dp, _d, files in os.walk(root):
        for f in files:
            try:
                if needle.encode() in open(os.path.join(dp, f), "rb").read():
                    hits.append(os.path.join(dp, f))
            except OSError:
                pass
    return hits


class TestMicOffer(Base):
    def admin(self, body):
        from victorfleet.cli import UnixConn
        c = UnixConn(self.svc.sock_path)
        c.request("POST", "/mic-offer", json.dumps(body), {"Content-Type": "application/json"})
        r = c.getresponse(); return r.status, json.loads(r.read() or b"{}")

    def msgs(self, w):
        return [m for m in w.exchange()[1]["messages"] if m["type"] == "node_message"]

    def test_offer_reaches_only_the_target_phone_over_the_real_channel(self):
        a, b = self.worker("a"), self.worker("b")
        st, r = self.admin({"device": a.device_id, "offer": offer()})
        self.assertEqual(st, 200, r)
        self.assertEqual(self.msgs(b), [])
        m = self.msgs(a)[0]
        self.assertEqual((m["sender"], m["payload"]["from_device"], m["payload"]["topic"]), ("coordinator", "coordinator", "victor.mic.offer"))
        self.assertEqual(m["payload"]["body"]["offer"], offer(exp=int(m["payload"]["body"]["offer"].split(";")[-1])))

    def test_secret_is_never_written_anywhere_and_never_echoed(self):
        a = self.worker("a")
        st, r = self.admin({"device": a.device_id, "offer": offer()})
        self.assertNotIn(SECRET, json.dumps(r))
        self.msgs(a)
        ev = json.dumps([dict(x) for x in self.svc.store.q("SELECT * FROM events")])
        self.assertNotIn(SECRET, ev); self.assertIn("secret_message", ev)
        self.assertEqual([r["body"] for r in self.svc.store.q("SELECT body FROM outbox") if SECRET in r["body"]], [])
        self.svc.store.db.execute("PRAGMA wal_checkpoint(FULL)")
        self.assertEqual(secrets_on_disk(self.dir, SECRET), [], "the secret must not be on disk in any form")

    def test_redelivered_until_acked_then_gone(self):
        a = self.worker("a")
        self.admin({"device": a.device_id, "offer": offer()})
        def raw(acks):                                           # SimWorker.exchange auto-acks, so control acks explicitly
            st, body, _ = a.req("POST", "/v1/exchange", {"messages": [], "acks": acks, "wait_s": 0})
            self.assertEqual(st, 200)
            return [m for m in body["messages"] if m["type"] == "node_message"]
        first = raw([]); self.assertEqual(len(first), 1)
        self.assertEqual(len(raw([])), 1)                         # not acked: redelivered (at-least-once)
        self.assertEqual(raw([first[0]["msg_id"]]), [])           # acked: gone from the coordinator
        self.assertEqual(raw([]), [])

    def test_expires_if_never_delivered(self):
        a = self.worker("a")
        self.admin({"device": a.device_id, "offer": offer(), "ttl_s": 10})
        self.clock.off += 11
        self.assertEqual(self.msgs(a), [])

    def test_newer_offer_replaces_older(self):
        a = self.worker("a")
        self.admin({"device": a.device_id, "offer": offer(secret="11" * 32)})
        self.admin({"device": a.device_id, "offer": offer(secret="22" * 32)})
        got = self.msgs(a)
        self.assertEqual(len(got), 1); self.assertIn("22" * 32, got[0]["payload"]["body"]["offer"])

    def test_a_phone_cannot_forge_a_reserved_topic_to_a_peer(self):
        a, b = self.worker("a"), self.worker("b")
        res = a.exchange([a.msg("node_message", {"to_device": b.device_id, "topic": "victor.mic.offer", "body": {"offer": offer()}})])[1]["results"][0]
        self.assertFalse(res["ok"]); self.assertEqual(res["error"]["code"], "bad_request")
        self.assertEqual(self.msgs(b), [])
        a.exchange([a.msg("node_message", {"to_device": b.device_id, "topic": "hint", "body": {}})])     # ordinary topics still relay
        self.assertEqual(len(self.msgs(b)), 1)

    def test_rejections(self):
        a = self.worker("a")
        for bad, why in ((offer(provider="keyboard"), "keyboard"), (offer(exp=time.time() - 5), "expired"), ("vmic1;x", "vmic1"),
                         (offer(secret="zz" * 32), "secret"), (offer(host=""), "host"), ("vmic1;a;1\nb", "line")):
            st, r = self.admin({"device": a.device_id, "offer": bad})
            self.assertNotEqual(st, 200, why)
            self.assertNotIn(SECRET, json.dumps(r))
        self.assertEqual(self.admin({"device": "dev-nope", "offer": offer()})[0] != 200, True)
        self.assertEqual(self.msgs(a), [])

    def test_revoked_phone_loses_its_pending_offer_and_cannot_receive_new_ones(self):
        a = self.worker("a")
        self.admin({"device": a.device_id, "offer": offer()})
        self.coord.revoke_device(a.device_id)
        self.assertEqual(self.coord.drain(a.device_id), [])
        self.assertNotEqual(self.admin({"device": a.device_id, "offer": offer()})[0], 200)

    def test_coordinator_restart_drops_pending_secrets_on_purpose(self):
        a = self.worker("a")
        self.admin({"device": a.device_id, "offer": offer()})
        self.assertEqual(len(Coordinator(self.svc.store, clock=self.clock).drain(a.device_id)), 0)

    def test_victor_mic_serve_sends_the_offer_over_fleet_and_never_prints_it(self):
        import subprocess
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        a = self.worker("a")
        env = dict(os.environ, VICTOR_FLEET_DIR=self.dir, VICTORFLEET_LIB=os.path.join(root, "fleet"),
                   XDG_CONFIG_HOME=self.dir, XDG_RUNTIME_DIR=self.dir, PYTHONPATH="")
        r = subprocess.run([sys.executable, os.path.join(root, "airootfs/usr/local/bin/victor-mic"), "serve", "--bind", "127.0.0.1", "--port", str(free_port()),
                            "--tls-dir", os.path.join(self.dir, "mic-tls"), "--offer", "Nord:nord1:droidcommand", "--fleet-device", a.device_id,
                            "--seconds", "1"], capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("vmic1", r.stdout + r.stderr)             # the offer (and its secret) is not printed anywhere
        self.assertIn("queued for phone", r.stdout)
        m = self.msgs(a)
        self.assertEqual(len(m), 1)
        fields = m[0]["payload"]["body"]["offer"].split(";")
        self.assertEqual((fields[0], fields[5], fields[6], fields[7]), ("vmic1", socket_hostname_ok(fields[5]), "nord1", "droidcommand"))
        self.assertEqual(secrets_on_disk(self.dir, fields[4]), [])

    def test_victor_mic_refuses_the_keyboard_provider_for_fleet_delivery(self):
        import subprocess
        root = os.path.join(os.path.dirname(__file__), "..", "..")
        a = self.worker("a")
        env = dict(os.environ, VICTOR_FLEET_DIR=self.dir, VICTORFLEET_LIB=os.path.join(root, "fleet"), XDG_CONFIG_HOME=self.dir, XDG_RUNTIME_DIR=self.dir, PYTHONPATH="")
        r = subprocess.run([sys.executable, os.path.join(root, "airootfs/usr/local/bin/victor-mic"), "serve", "--bind", "127.0.0.1", "--port", str(free_port()),
                            "--tls-dir", os.path.join(self.dir, "mic-tls"), "--offer", "Nord:nord1:keyboard", "--fleet-device", a.device_id, "--seconds", "1"],
                           capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual(r.returncode, 2); self.assertIn("keyboard", r.stderr); self.assertNotIn("vmic1", r.stdout + r.stderr)
        self.assertEqual(self.msgs(a), [])

    def test_validator_returns_only_non_secret_fields(self):
        info = validate_mic_offer(offer())
        self.assertNotIn(SECRET, json.dumps(info)); self.assertEqual((info["port"], info["provider"], info["pc_id"]), (47821, "droidcommand", "pc1"))


if __name__ == "__main__":
    unittest.main()
