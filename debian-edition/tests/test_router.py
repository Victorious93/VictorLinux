"""Read-only OpenWrt router status (victorrouter.py, victor-router, the Tk tab), against a fake ubus server on 127.0.0.1."""
import ast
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

BASE = pathlib.Path(__file__).resolve().parents[1]
INC = BASE / "config" / "includes.chroot_after_packages"
LIB = INC / "usr" / "local" / "lib" / "victorlinux"
CLI = INC / "usr" / "local" / "bin" / "victor-router"
sys.path.insert(0, str(LIB))
import victorrouter as vr  # noqa: E402

SID = "a" * 32
ANSWERS = {
    ("system", "board"): {"model": "Linksys MX5500", "release": {"distribution": "OpenWrt", "version": "24.10.0"}},
    ("system", "info"): {"uptime": 93784, "memory": {"total": 512000000, "free": 300000000}},
    ("network.interface", "dump"): {"interface": [
        {"interface": "lan", "up": True, "proto": "static", "ipv4-address": [{"address": "192.168.1.1", "mask": 24}]},
        {"interface": "wan", "up": True, "proto": "dhcp", "ipv4-address": [{"address": "203.0.113.7", "mask": 24}]}]},
    ("luci-rpc", "getDHCPLeases"): {"dhcp_leases": [
        {"hostname": "victorlinux", "ipaddr": "192.168.1.20", "macaddr": "aa:bb:cc:dd:ee:01"},
        {"hostname": "", "ipaddr": "192.168.1.30", "macaddr": "aa:bb:cc:dd:ee:02"}]},
    ("iwinfo", "devices"): {"devices": ["phy0-ap0", "bad;name"]},
    ("iwinfo", "info"): {"ssid": "Home"},
    ("iwinfo", "assoclist"): {"results": [{"mac": "x"}, {"mac": "y"}]},
}


class FakeUbus(http.server.BaseHTTPRequestHandler):
    calls, password = [], "long router password"

    def log_message(self, *a):
        pass

    def do_POST(self):
        if self.path != "/ubus":
            self.send_response(404)
            self.end_headers()
            return
        msg = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sess, obj, method, args = msg["params"]
        FakeUbus.calls.append((obj, method))
        if obj == "session":
            ok = args == {"username": "victorlinux", "password": FakeUbus.password}
            result = [0, {"ubus_rpc_session": SID}] if ok else [6]
        elif sess != SID:
            result = [6]
        else:
            result = [0, ANSWERS[(obj, method)]]
        body = json.dumps({"jsonrpc": "2.0", "id": 1, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def make_cert(d, cn="OpenWrt"):
    key, crt = d / f"{cn}.key", d / f"{cn}.crt"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt),
                    "-days", "2", "-subj", f"/CN={cn}"], check=True, capture_output=True)
    der = subprocess.run(["openssl", "x509", "-in", str(crt), "-outform", "der"], check=True, capture_output=True).stdout
    return key, crt, vr.fingerprint(der)


class ServerMixin:
    def start(self, tls=True, cn="OpenWrt"):
        FakeUbus.calls = []
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeUbus)
        fp = None
        if tls:
            key, crt, fp = make_cert(self.d, cn)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(str(crt), str(key))
            srv.socket = ctx.wrap_socket(srv.socket, server_side=True)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        return f"{'https' if tls else 'http'}://127.0.0.1:{srv.server_address[1]}", fp


class ValidationTests(unittest.TestCase):
    def test_urls(self):
        self.assertEqual(vr.normalize_url("192.168.1.1"), "https://192.168.1.1")
        self.assertEqual(vr.normalize_url("https://192.168.1.1/"), "https://192.168.1.1")
        self.assertEqual(vr.normalize_url("http://openwrt.lan:8080"), "http://openwrt.lan:8080")
        for bad in ("", "ftp://192.168.1.1", "http://203.0.113.7", "http://93.184.216.34", "http://100.64.1.1", "https://root@192.168.1.1", "https://192.168.1.1/cgi-bin/luci",
                    "https://192.168.1.1?x=1", "https://192.168.1.1:99999"):
            with self.assertRaises(vr.RouterError, msg=bad):
                vr.normalize_url(bad)

    def test_users(self):
        self.assertEqual(vr.valid_user("victorlinux"), "victorlinux")
        for bad in ("", "root", "a b", "x" * 33, "../x"):
            with self.assertRaises(vr.RouterError):
                vr.valid_user(bad)

    def test_only_read_calls_leave_the_pc(self):
        c = vr.Client("https://192.168.1.1", connect=lambda: self.fail("must not connect"))
        for obj, method in (("uci", "set"), ("system", "reboot"), ("file", "exec"), ("network.interface", "down")):
            with self.assertRaises(vr.RouterError):
                c.rpc(SID, obj, method)

    def test_acl_grants_exactly_the_read_calls(self):
        acl = json.loads(vr.acl_json())
        self.assertEqual(list(acl), [vr.ACL_NAME])
        self.assertEqual(acl[vr.ACL_NAME]["read"], {"ubus": vr.READ_CALLS})
        self.assertNotIn("write", acl[vr.ACL_NAME])
        steps = vr.router_steps()
        self.assertIn(f"list read '{vr.ACL_NAME}'", steps)
        self.assertNotIn("list write", steps)

    def test_summarize(self):
        st = vr.summarize(ANSWERS[("system", "board")], ANSWERS[("system", "info")], ANSWERS[("network.interface", "dump")],
                          ANSWERS[("luci-rpc", "getDHCPLeases")], [{"device": "phy0-ap0", "ssid": "Home", "clients": 2}])
        self.assertEqual(st["model"], "Linksys MX5500")
        self.assertEqual(st["firmware"], "OpenWrt 24.10.0")
        self.assertEqual(st["internet"], {"up": True, "interface": "wan", "address": "203.0.113.7/24", "proto": "dhcp"})
        self.assertEqual([d["name"] for d in st["devices"]], ["victorlinux", ""])


@unittest.skipUnless(shutil.which("openssl"), "openssl not available")
class LiveFakeRouterTests(ServerMixin, unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)

    def test_status_over_https_with_the_pin(self):
        url, fp = self.start()
        st = vr.read_status(vr.Client(url, pin=fp), "victorlinux", FakeUbus.password)
        self.assertEqual(st["wifi"], [{"device": "phy0-ap0", "ssid": "Home", "clients": 2}])   # bad device name skipped
        self.assertEqual(len(st["devices"]), 2)
        self.assertTrue(all(obj != "uci" for obj, _ in FakeUbus.calls))

    def test_changed_certificate_refused_before_the_password_is_sent(self):
        url, fp = self.start()
        _, _, other = make_cert(self.d, cn="Elsewhere")
        with self.assertRaises(vr.RouterError) as e:
            vr.read_status(vr.Client(url, pin=other), "victorlinux", FakeUbus.password)
        self.assertIn("not the one you confirmed", str(e.exception))
        self.assertEqual(FakeUbus.calls, [])

    def test_wrong_password(self):
        url, fp = self.start()
        with self.assertRaises(vr.RouterError) as e:
            vr.read_status(vr.Client(url, pin=fp), "victorlinux", "nope")
        self.assertIn("did not accept", str(e.exception))
        self.assertNotIn("nope", str(e.exception))

    def test_plain_http_on_the_local_network(self):
        url, _ = self.start(tls=False)
        st = vr.read_status(vr.Client(url), "victorlinux", FakeUbus.password)
        self.assertTrue(st["internet"]["up"])

    def test_cli_setup_status_forget(self):
        url, fp = self.start()
        home = self.d / "data"
        env = dict(os.environ, VICTOR_LIB=str(LIB), VICTOR_ROUTER_DIR=str(home))
        run = lambda *a, stdin="": subprocess.run([sys.executable, "-I", str(CLI), "--json", *a], input=stdin,
                                                  capture_output=True, text=True, env=env)
        r = run("fingerprint", "--url", url)
        self.assertEqual(json.loads(r.stdout)["fingerprint"], fp)
        r = run("setup", "--url", url, "--user", "victorlinux", "--fingerprint", "00:11", "--password-stdin",
                stdin=FakeUbus.password + "\n")
        self.assertIn("changed since you compared", json.loads(r.stdout)["error"])
        self.assertFalse((home / "secrets/router.json").exists())
        r = run("setup", "--url", url, "--user", "victorlinux", "--fingerprint", fp.lower(), "--password-stdin",
                stdin=FakeUbus.password + "\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        saved = home / "secrets/router.json"
        self.assertEqual(stat.S_IMODE(saved.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE((home / "secrets").stat().st_mode), 0o700)
        self.assertEqual(json.loads(saved.read_text())["pin"], fp)
        self.assertNotIn(FakeUbus.password, r.stdout)
        r = run("status")
        self.assertEqual(json.loads(r.stdout)["status"]["model"], "Linksys MX5500")
        r = run("forget")
        self.assertTrue(json.loads(r.stdout)["ok"])
        self.assertFalse(saved.exists())
        self.assertIn("No router is set up", json.loads(run("status").stdout)["error"])


class ShippedTests(unittest.TestCase):
    def test_tools_parse(self):
        for p in (CLI, LIB / "victorrouter.py", LIB / "victorlib/tk_ext/router.py"):
            ast.parse(p.read_text())
        self.assertTrue(os.access(CLI, os.X_OK))

    def test_no_root_helper_and_no_write_calls(self):
        self.assertNotIn("router", (INC / "etc/sudoers.d/victor-priv").read_text())
        src = (LIB / "victorrouter.py").read_text()
        for word in ('"uci"', '"set"', '"exec"', "reboot"):
            self.assertNotIn(word, src)


if __name__ == "__main__":
    unittest.main()
