"""Safe router changes (victorrouter_change.py, victor-router change/keep/undo), against a fake rpcd on 127.0.0.1.

The fake copies rpcd's uci.c rules that the safety depends on: `uci set` stages per login session, `uci apply` with
rollback refuses while another change waits, `confirm`/`rollback` only from the session that applied, and the timer
puts the old files back. It is a model of rpcd, not rpcd: nothing here ran against a real router.
"""
import copy
import http.server
import json
import os
import pathlib
import shutil
import ssl
import stat
import subprocess
import sys
import tempfile
import threading
import unittest

import test_router as tr

vr, LIB, CLI = tr.vr, tr.LIB, tr.CLI
sys.path.insert(0, str(LIB))
import victorrouter_change as vc  # noqa: E402

SID_A, SID_B = "a" * 32, "b" * 32
PASSWORD = "long router password"
SECRET_WIFI_KEY = "wifi-secret-must-not-leave"
SECRET_WG_KEY = "wg-private-key-must-not-leave"
WIRELESS = {
    "radio0": {".type": "wifi-device", ".index": 0, "band": "2g", "channel": "1"},
    "radio1": {".type": "wifi-device", ".index": 1, "band": "5g", "disabled": "0"},
    "default_radio0": {".type": "wifi-iface", ".index": 2, "device": "radio0", "mode": "ap", "ssid": "Home",
                       "key": SECRET_WIFI_KEY, "encryption": "sae"},
    "guest": {".type": "wifi-iface", ".index": 3, "device": "radio1", "mode": "ap", "ssid": "Guest\x07",
              "disabled": "1", "key": SECRET_WIFI_KEY},
}
NETWORK = {
    "loopback": {".type": "interface", ".index": 0, "proto": "static"},
    "lan": {".type": "interface", ".index": 1, "proto": "static", "ipaddr": "192.168.1.1"},
    "wan": {".type": "interface", ".index": 2, "proto": "dhcp"},
    "wg0": {".type": "interface", ".index": 3, "proto": "wireguard", "private_key": SECRET_WG_KEY},
    "wgpeer": {".type": "wireguard_wg0", ".index": 4, "public_key": "x"},
    "bad-name": {".type": "interface", ".index": 5, "proto": "wireguard"},
}


class FakeRpcd(http.server.BaseHTTPRequestHandler):
    lock = threading.Lock()

    @classmethod
    def reset(cls, may_change=True):
        cls.committed = {"wireless": copy.deepcopy(WIRELESS), "network": copy.deepcopy(NETWORK)}
        cls.staged, cls.snapshot, cls.apply_sid, cls.calls, cls.timeouts = {}, None, None, [], []
        cls.may_change, cls.drop_apply, cls.next_sid = may_change, False, [SID_A, SID_B]

    @classmethod
    def expire(cls):
        """What rpcd's timer does when nobody confirmed."""
        with cls.lock:
            if cls.apply_sid:
                cls.committed, cls.snapshot, cls.apply_sid = cls.snapshot, None, None

    def log_message(self, *a):
        pass

    def answer(self, result):
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sid, obj, method, args = msg["params"]
        with FakeRpcd.lock:
            FakeRpcd.calls.append((obj, method, copy.deepcopy(args)))
            result = self.handle_call(sid, obj, method, args)
        if result is None:          # connection cut before the answer (the change still happened)
            self.close_connection = True
            return
        self.answer(result)

    def handle_call(self, sid, obj, method, args):
        C = FakeRpcd
        if obj == "session":
            ok = args == {"username": "victorlinux", "password": PASSWORD}
            return [0, {"ubus_rpc_session": C.next_sid.pop(0) if len(C.next_sid) > 1 else C.next_sid[0]}] if ok else [6]
        if obj == "system":
            return [0, {"model": "Linksys MX5500"}]
        if obj != "uci":
            return [3]
        if not C.may_change:
            return [6]
        cfg = args.get("config")
        if method == "get":
            return [0, {"values": copy.deepcopy(C.committed[cfg])}]
        if method == "set":
            C.staged.setdefault(sid, {}).setdefault(cfg, {}).setdefault(args["section"], {}).update(args["values"])
            return [0]
        if method == "revert":
            C.staged.get(sid, {}).pop(cfg, None)
            return [0]
        if method == "apply":
            if C.apply_sid and args.get("rollback"):
                return [6]
            todo = C.staged.pop(sid, {})
            if not todo:
                return [5]
            C.timeouts.append(args.get("timeout"))
            C.snapshot = copy.deepcopy(C.committed)
            for c, secs in todo.items():
                for s, vals in secs.items():
                    C.committed[c][s].update(vals)
            if args.get("rollback"):
                C.apply_sid = sid
            return None if C.drop_apply else [0]
        if method in ("confirm", "rollback"):
            if not C.apply_sid:
                return [5]
            if C.apply_sid != sid:
                return [6]
            if method == "rollback":
                C.committed = C.snapshot
            C.snapshot, C.apply_sid = None, None
            return [0]
        return [3]


@unittest.skipUnless(shutil.which("openssl"), "openssl not available")
class ChangeTests(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)
        self.base = str(self.d / "data")
        FakeRpcd.reset()
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeRpcd)
        key, crt, self.fp = tr.make_cert(self.d)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(crt), str(key))
        srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"https://127.0.0.1:{srv.server_address[1]}"

    def client(self, pin=None):
        return vc.ChangeClient(self.url, pin=pin or self.fp)

    def client_for(self, _pending):
        return self.client()

    def sent(self, method):
        return [a for o, m, a in FakeRpcd.calls if o == "uci" and m == method]

    def test_switches_list_wifi_and_vpn_only_and_no_secrets(self):
        items = vc.list_switches(self.client(), "victorlinux", PASSWORD)
        self.assertEqual([s["id"] for s in items],
                         ["wifi-radio:radio0", "wifi-radio:radio1", "wifi-net:default_radio0", "wifi-net:guest", "vpn:wg0"])
        self.assertEqual([s["on"] for s in items], [True, True, True, False, True])
        self.assertEqual(items[0]["label"], "Wi-Fi radio radio0 (2.4 GHz)")
        self.assertIn('"Guest"', items[3]["label"])                    # control character dropped
        dump = json.dumps(items)
        for secret in (SECRET_WIFI_KEY, SECRET_WG_KEY, "192.168.1.1"):
            self.assertNotIn(secret, dump)
        self.assertEqual(self.sent("set"), [])

    def test_change_applies_with_the_routers_two_minute_undo_then_keep(self):
        r = vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-net:guest", True, now=1000)
        self.assertEqual(self.sent("set"), [{"config": "wireless", "section": "guest", "values": {"disabled": "0"}}])
        self.assertEqual(self.sent("apply"), [{"rollback": True, "timeout": 120}])
        self.assertEqual(r["pending"]["seconds_left"], 120)
        self.assertNotIn("sid", json.dumps(r))
        self.assertEqual(FakeRpcd.committed["wireless"]["guest"]["disabled"], "0")
        path = pathlib.Path(vc.pending_path(self.base))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        k = vc.keep(self.base, self.client_for, now=1050)
        self.assertTrue(k["kept"])
        self.assertIsNone(FakeRpcd.apply_sid)
        self.assertEqual(FakeRpcd.committed["wireless"]["guest"]["disabled"], "0")
        self.assertFalse(path.exists())
        # confirm went from the session that applied
        confirm = [(o, m) for o, m, _ in FakeRpcd.calls].index(("uci", "confirm"))
        self.assertEqual(confirm, len(FakeRpcd.calls) - 1)

    def test_not_kept_means_the_router_puts_it_back(self):
        vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "vpn:wg0", False, now=1000)
        self.assertEqual(FakeRpcd.committed["network"]["wg0"]["disabled"], "1")
        FakeRpcd.expire()
        self.assertNotIn("disabled", FakeRpcd.committed["network"]["wg0"])
        with self.assertRaises(vr.RouterError) as e:          # PC clock still inside the window
            vc.keep(self.base, self.client_for, now=1100)
        self.assertIn("already put the old setting back", str(e.exception))
        self.assertIsNone(vc.load_pending(self.base, now=1100))

    def test_keep_after_two_minutes_sends_nothing(self):
        vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "vpn:wg0", False, now=1000)
        before = len(FakeRpcd.calls)
        with self.assertRaises(vr.RouterError) as e:
            vc.keep(self.base, self.client_for, now=1121)
        self.assertIn("No router change is waiting", str(e.exception))
        self.assertEqual(len(FakeRpcd.calls), before)

    def test_undo_now(self):
        vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-radio:radio1", False, now=1000)
        self.assertEqual(FakeRpcd.committed["wireless"]["radio1"]["disabled"], "1")
        r = vc.undo(self.base, self.client_for, now=1010)
        self.assertTrue(r["undone"])
        self.assertEqual(FakeRpcd.committed["wireless"]["radio1"]["disabled"], "0")
        self.assertIsNone(vc.load_pending(self.base, now=1010))

    def test_one_change_at_a_time(self):
        vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-net:guest", True, now=1000)
        before = len(FakeRpcd.calls)
        with self.assertRaises(vr.RouterError) as e:
            vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "vpn:wg0", False, now=1010)
        self.assertIn("waiting for Keep or Undo", str(e.exception))
        self.assertEqual(len(FakeRpcd.calls), before)

    def test_router_refuses_while_another_change_waits_there(self):
        FakeRpcd.apply_sid, FakeRpcd.snapshot = "c" * 32, copy.deepcopy(FakeRpcd.committed)   # e.g. LuCI
        with self.assertRaises(vr.RouterError) as e:
            vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-net:guest", True, now=1000)
        self.assertIn("another change may be waiting", str(e.exception))
        self.assertEqual(self.sent("revert"), [{"config": "wireless"}])
        self.assertFalse(any(FakeRpcd.staged.values()))
        self.assertIsNone(vc.load_pending(self.base, now=1000))

    def test_refused_before_anything_is_sent(self):
        for sw, on in (("vpn:lan", False), ("vpn:wan", False), ("wifi-net:../x", True), ("firewall:wan", False),
                       ("vpn:loopback", False)):
            FakeRpcd.calls = []
            with self.assertRaises(vr.RouterError, msg=sw):
                vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, sw, on, now=1000)
            self.assertEqual(FakeRpcd.calls, [], sw)

    def test_not_a_switch_on_the_router(self):
        for sw in ("vpn:wgpeer", "wifi-net:radio0", "vpn:nothere"):
            with self.assertRaises(vr.RouterError, msg=sw):
                vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, sw, False, now=1000)
        with self.assertRaises(vr.RouterError) as e:
            vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-net:default_radio0", True, now=1000)
        self.assertIn("already on", str(e.exception))
        self.assertEqual(self.sent("set"), [])

    def test_plain_http_or_no_pin_stays_read_only(self):
        for c in (vc.ChangeClient("http://127.0.0.1:9"), vc.ChangeClient(self.url, pin=None)):
            with self.assertRaises(vr.RouterError) as e:
                vc.apply_change(c, "victorlinux", PASSWORD, self.base, "wifi-net:guest", True, now=1000)
            self.assertIn("need https://", str(e.exception))
        self.assertEqual(FakeRpcd.calls, [])

    def test_account_without_the_change_step(self):
        FakeRpcd.may_change = False
        with self.assertRaises(vr.RouterError) as e:
            vc.list_switches(self.client(), "victorlinux", PASSWORD)
        self.assertIn("acl --changes", str(e.exception))

    def test_answer_lost_after_apply_still_waits_for_keep(self):
        FakeRpcd.drop_apply = True
        r = vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-radio:radio0", False, now=1000)
        self.assertTrue(r["pending"]["uncertain"])
        self.assertIn("could not tell", r["message"])
        self.assertTrue(vc.keep(self.base, self.client_for, now=1030)["kept"])

    def test_changed_certificate_blocks_keep(self):
        vc.apply_change(self.client(), "victorlinux", PASSWORD, self.base, "wifi-net:guest", True, now=1000)
        _, _, other = tr.make_cert(self.d, cn="Elsewhere")
        before = len(FakeRpcd.calls)
        with self.assertRaises(vr.RouterError):
            vc.keep(self.base, lambda p: vc.ChangeClient(self.url, pin=other), now=1010)
        self.assertEqual(len(FakeRpcd.calls), before)

    def test_cli_flow(self):
        home = self.d / "data"
        vr.save_config(str(home), self.url, "victorlinux", PASSWORD, self.fp)
        env = dict(os.environ, VICTOR_LIB=str(LIB), VICTOR_ROUTER_DIR=str(home))
        run = lambda *a: json.loads(subprocess.run([sys.executable, "-I", str(CLI), "--json", *a], capture_output=True,
                                                   text=True, env=env, stdin=subprocess.DEVNULL).stdout)
        r = run("switches")
        self.assertEqual(len(r["switches"]), 5)
        self.assertIsNone(r["pending"])
        r = run("change", "wifi-net:guest", "on")                       # no --yes and no terminal: refused
        self.assertIn("Not confirmed", r["error"])
        self.assertEqual(self.sent("set"), [])
        r = run("change", "wifi-net:guest", "on", "--yes")
        self.assertTrue(r["ok"], r)
        self.assertTrue(0 < run("pending")["pending"]["seconds_left"] <= 120)
        self.assertNotIn(SID_A, json.dumps(run("pending")))
        self.assertTrue(run("keep")["kept"])
        self.assertIsNone(run("pending")["pending"])
        r = run("change", "vpn:wg0", "off", "--yes")
        self.assertTrue(run("undo")["undone"])
        self.assertNotIn("disabled", FakeRpcd.committed["network"]["wg0"])
        self.assertIn("victorlinux-change", run("acl", "--changes")["steps"])


class ShippedTests(unittest.TestCase):
    def test_change_acl_is_exactly_what_the_pc_sends(self):
        acl = json.loads(vc.change_acl_json())[vc.CHANGE_ACL_NAME]
        self.assertEqual(acl["read"], {"ubus": {"uci": ["get"]}, "uci": ["wireless", "network"]})
        self.assertEqual(acl["write"], {"ubus": {"uci": ["set", "revert", "apply", "confirm", "rollback"]},
                                        "uci": ["wireless", "network"]})
        self.assertEqual(vc.ChangeClient.ALLOWED["uci"], ["get", "set", "revert", "apply", "confirm", "rollback"])
        self.assertEqual(vr.Client.ALLOWED, vr.READ_CALLS)          # the status client stays read-only
        self.assertNotIn("uci", vr.READ_CALLS)
        steps = vc.change_steps()
        self.assertIn("list write 'victorlinux-change'", steps)
        self.assertNotIn("root", steps.replace("ssh root@", ""))

    def test_never_commits_and_every_apply_has_rollback(self):
        src = (LIB / "victorrouter_change.py").read_text()
        self.assertNotIn('"commit"', src)
        self.assertEqual(src.count('"apply", {'), 1)
        self.assertIn('"apply", {"rollback": True, "timeout": UNDO_SECONDS}', src)
        self.assertEqual(vc.UNDO_SECONDS, 120)

    def test_tab_asks_first_and_offers_keep_and_undo(self):
        tab = (LIB / "victorlib/tk_ext/router.py").read_text()
        for text in ('"Show switches"', '"Turn on"', '"Turn off"', '"Keep change"', '"Undo now"', "askyesno",
                     "after 2 minutes unless you press Keep", '"acl", "--changes"'):
            self.assertIn(text, tab)
        # The tab passes --yes only from change(), right after its own question.
        self.assertEqual(tab.count('"--yes"'), 1)
        self.assertLess(tab.index("askyesno"), tab.index('"--yes"'))

    def test_read_client_refuses_change_calls(self):
        c = vr.Client("https://192.168.1.1", connect=lambda: self.fail("must not connect"))
        for method in ("get", "set", "apply", "confirm"):
            with self.assertRaises(vr.RouterError):
                c.rpc(SID_A, "uci", method)


if __name__ == "__main__":
    unittest.main()
