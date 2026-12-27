"""WireGuard VPN client (victorvpn.py, victor-vpn-priv, victor-vpn, the Tk tab): host tests with a fake nmcli."""
import ast
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

BASE = pathlib.Path(__file__).resolve().parents[1]
INC = BASE / "config" / "includes.chroot_after_packages"
LIB = INC / "usr" / "local" / "lib" / "victorlinux"
sys.path.insert(0, str(LIB))
import victorvpn as vv  # noqa: E402

PRIV_KEY = "yAnz5TF+lXXJte14tji3zlMNq+hd2rYUIgJBgB3fBmk="
PUB_KEY = "xTIBA5rboUvnH4htodjb6e697QjLERt1NAB4mZqp8Dg="
PSK = "FpCyhws9cxwWoV4xELtfJvjJN+zQVRPISllRWgeopVE="
GOOD = f"""# made by the Pi
[Interface]
PrivateKey = {PRIV_KEY}
Address = 10.8.0.2/24, fd00:8::2/64
DNS = 10.8.0.1

[Peer]
PublicKey = {PUB_KEY}
PresharedKey = {PSK}
AllowedIPs = 0.0.0.0/0, ::/0
Endpoint = vpn.example.com:51820
PersistentKeepalive = 25
"""


def make_hash(pw):
    return subprocess.run(["openssl", "passwd", "-6", "-salt", "abcdefgh", "-stdin"], input=pw + "\n",
                          capture_output=True, text=True, check=True).stdout.strip()


class ParseTests(unittest.TestCase):
    def test_plain_client_config(self):
        s = vv.parse(GOOD)
        self.assertEqual(s["address"], ["10.8.0.2/24", "fd00:8::2/64"])
        self.assertEqual(s["dns"], ["10.8.0.1"])
        self.assertEqual(s["peers"], [{"endpoint": "vpn.example.com:51820", "allowed_ips": ["0.0.0.0/0", "::/0"],
                                       "full_tunnel": True}])
        self.assertNotIn(PRIV_KEY, json.dumps(s))

    def test_split_tunnel_is_not_full(self):
        s = vv.parse(GOOD.replace("0.0.0.0/0, ::/0", "10.8.0.0/24, 192.168.1.0/24"))
        self.assertFalse(s["peers"][0]["full_tunnel"])

    def test_command_hooks_are_refused(self):
        for hook in ("PostUp = iptables -A FORWARD", "PreUp = curl x | sh", "PostDown = rm -rf /", "PreDown = x",
                     "SaveConfig = true", "Table = off"):
            bad = GOOD.replace("DNS = 10.8.0.1", "DNS = 10.8.0.1\n" + hook)
            with self.assertRaises(vv.VPNError) as e:
                vv.parse(bad)
            self.assertNotIn(PRIV_KEY, str(e.exception))

    def test_malformed_configs_are_refused(self):
        bad = [
            "",
            GOOD.replace("[Interface]", "[Wireguard]"),
            GOOD + "\n[Interface]\nPrivateKey = " + PRIV_KEY + "\nAddress = 10.9.0.2/24\n",
            GOOD.split("[Peer]")[0],
            GOOD.replace(PRIV_KEY, "not-a-key"),
            GOOD.replace(PUB_KEY, PUB_KEY[:-4] + "====="),
            GOOD.replace("vpn.example.com:51820", "vpn.example.com"),
            GOOD.replace("vpn.example.com:51820", "vpn.example.com:99999"),
            GOOD.replace("10.8.0.2/24", "10.8.0.999/24"),
            GOOD.replace("PersistentKeepalive = 25", "PersistentKeepalive = soon"),
            GOOD.replace("PersistentKeepalive = 25", "PersistentKeepalive = 25\nPersistentKeepalive = 30"),
            GOOD.replace("DNS = 10.8.0.1", "DNS = 10.8.0.1\nColor = blue"),
            GOOD + "\x00",
            "PrivateKey = " + PRIV_KEY,
            GOOD + "#" * (vv.MAX_CONFIG + 1),
        ]
        for text in bad:
            with self.assertRaises(vv.VPNError, msg=text[:80]):
                vv.parse(text)

    def test_names(self):
        self.assertEqual(vv.valid_name("pi"), "wg-pi")
        self.assertEqual(vv.valid_name("wg-home"), "wg-home")
        self.assertEqual(vv.valid_name("Phone-2"), "wg-phone-2")
        for bad in ("", "-x", "a" * 13, "pi;rm", "../x", "wg-"):
            with self.assertRaises(vv.VPNError):
                vv.valid_name(bad)
        self.assertLessEqual(len(vv.valid_name("a" * 12)), 15)   # Linux interface names: 15 characters

    def test_redact_hides_both_secret_keys(self):
        r = vv.redact(GOOD)
        self.assertNotIn(PRIV_KEY, r)
        self.assertNotIn(PSK, r)
        self.assertIn(PUB_KEY, r)

    def test_parse_list_keeps_wireguard_only(self):
        out = "Home Wi-Fi:802-11-wireless:wlan0\nwg-pi:wireguard:wg-pi\nwg-phone:wireguard:\nodd\\:name:wireguard:\n"
        self.assertEqual(vv.parse_list(out), [{"name": "wg-pi", "active": True, "device": "wg-pi"},
                                              {"name": "wg-phone", "active": False, "device": ""},
                                              {"name": "odd:name", "active": False, "device": ""}])

    def test_import_never_autoconnects(self):
        self.assertEqual(vv.after_import_args("wg-pi"), ["nmcli", "connection", "modify", "wg-pi", "connection.autoconnect", "no"])


FAKE_NMCLI = r"""#!/bin/sh
echo "$*" >> "$NM_LOG"
case "$*" in
  "connection import type wireguard file "*) cp "$6" "$NM_COPY"; ls -l "$6" | cut -c1-10 > "$NM_COPY.mode"; exit 0;;
  "-g connection.id connection show "*) [ -n "$NM_EXISTS" ] && { echo "$NM_EXISTS"; exit 0; }; exit 10;;
  "-g connection.type connection show "*) [ -n "$NM_TYPE" ] && { echo "$NM_TYPE"; exit 0; }; exit 10;;
esac
exit 0
"""


@unittest.skipUnless(shutil.which("openssl"), "openssl not available")
class PrivTests(unittest.TestCase):
    def setUp(self):
        self.d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.d)
        (self.d / "bin").mkdir()
        nm = self.d / "bin" / "nmcli"
        nm.write_text(FAKE_NMCLI)
        nm.chmod(0o755)
        (self.d / "run").mkdir()
        self.log = self.d / "nm.log"

    def run_priv(self, args, stdin="", hash_="!", exists="", typ=""):
        code = (
            "import os, sys, runpy, tempfile\n"
            f"sys.path.insert(0, {str(LIB)!r})\n"
            "import victorsecurity as vs\n"
            "os.geteuid = lambda: 0\n"
            f"vs.owner_hash = lambda root='/', owner='victor': {hash_!r}\n"
            "real_mkdtemp, real_makedirs = tempfile.mkdtemp, os.makedirs\n"
            "tempfile.mkdtemp = lambda prefix='', dir=None: real_mkdtemp(prefix=prefix, dir=os.environ['RUNDIR'])\n"
            "os.makedirs = lambda p, mode=0o777, exist_ok=False: None if p == '/run/victor' else real_makedirs(p, mode, exist_ok)\n"
            f"sys.argv = ['victor-vpn-priv', *{list(args)!r}]\n"
            f"runpy.run_path({str(LIB / 'victor-vpn-priv')!r}, run_name='__main__')\n"
        )
        env = dict(os.environ, PATH=f"{self.d / 'bin'}:{os.environ['PATH']}", NM_LOG=str(self.log),
                   NM_COPY=str(self.d / "copy.conf"), NM_EXISTS=exists, NM_TYPE=typ, RUNDIR=str(self.d / "run"))
        return subprocess.run([sys.executable, "-I", "-c", code], input=stdin, capture_output=True, text=True, env=env)

    def calls(self):
        return self.log.read_text().splitlines() if self.log.exists() else []

    def test_import_hands_config_over_once_and_cleans_up(self):
        r = self.run_priv(["import", "wg-pi"], stdin="\n" + GOOD)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)
        self.assertTrue(out["ok"])
        self.assertNotIn(PRIV_KEY, r.stdout + r.stderr)
        self.assertEqual((self.d / "copy.conf").read_text(), GOOD)
        self.assertEqual((self.d / "copy.conf.mode").read_text().strip(), "-rw-------")
        self.assertEqual(list((self.d / "run").iterdir()), [])            # the temporary copy is gone
        c = self.calls()
        self.assertTrue(any(x.startswith("connection import type wireguard file ") and x.endswith("/wg-pi.conf") for x in c))
        self.assertIn("connection modify wg-pi connection.autoconnect no", c)
        self.assertIn("connection down wg-pi", c)

    def test_import_needs_the_owner_password_when_set(self):
        h = make_hash("correct horse")
        r = self.run_priv(["import", "wg-pi"], stdin="wrong\n" + GOOD, hash_=h)
        self.assertEqual(r.returncode, 2)
        self.assertIn("password is wrong", r.stderr)
        self.assertEqual(self.calls(), [])
        r = self.run_priv(["import", "wg-pi"], stdin="correct horse\n" + GOOD, hash_=h)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_hooks_refused_before_networkmanager_sees_anything(self):
        r = self.run_priv(["import", "wg-pi"], stdin="\n" + GOOD.replace("DNS = 10.8.0.1", "DNS = 10.8.0.1\nPostUp = id"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("run commands as root", r.stderr)
        self.assertEqual(self.calls(), [])

    def test_existing_name_is_not_replaced(self):
        r = self.run_priv(["import", "wg-pi"], stdin="\n" + GOOD, exists="wg-pi")
        self.assertEqual(r.returncode, 2)
        self.assertIn("already exists", r.stderr)
        self.assertFalse(any("import" in x for x in self.calls()))

    def test_up_down_remove_only_for_wireguard_connections(self):
        r = self.run_priv(["up", "wg-pi"], typ="802-11-wireless")
        self.assertEqual(r.returncode, 2)
        self.assertNotIn("connection up wg-pi", self.calls())
        for verb, cmd in (("up", "connection up wg-pi"), ("down", "connection down wg-pi"), ("remove", "connection delete wg-pi")):
            r = self.run_priv([verb, "wg-pi"], typ="wireguard")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(cmd, self.calls())

    def test_bad_arguments(self):
        for args in ([], ["import"], ["import", "pi"], ["import", "wg-pi;x"], ["delete", "wg-pi"], ["up", "Home Wi-Fi"]):
            r = self.run_priv(args)
            self.assertEqual(r.returncode, 2, args)
        self.assertEqual(self.calls(), [])


class CliTests(unittest.TestCase):
    def test_import_sends_one_password_line_then_the_config(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        conf = d / "pi.conf"
        conf.write_text(GOOD)
        fake = d / "priv"
        fake.write_text("#!/bin/sh\ncat > \"$CAPTURE\"\necho '{\"ok\": true, \"message\": \"Imported wg-pi.\"}'\n")
        fake.chmod(0o755)
        sudo = d / "sudo"                       # unprivileged test runs: the CLI calls `sudo -n PRIV ...`
        sudo.write_text('#!/bin/sh\n[ "$1" = -n ] && shift\nexec "$@"\n')
        sudo.chmod(0o755)
        env = dict(os.environ, VICTOR_LIB=str(LIB), VICTOR_VPN_PRIV=str(fake), CAPTURE=str(d / "stdin"),
                   PATH=f"{d}:{os.environ['PATH']}")
        cli = INC / "usr/local/bin/victor-vpn"
        r = subprocess.run([sys.executable, "-I", str(cli), "--json", "import", str(conf), "--name", "pi", "--password-stdin"],
                           input="pw\n", capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        sent = (d / "stdin").read_text()
        first, rest = sent.split("\n", 1)
        self.assertIn(first, ("pw", ""))          # "" when `passwd -S` says the test account has no password
        self.assertEqual(rest, GOOD)
        self.assertTrue(json.loads(r.stdout)["summary"]["peers"][0]["full_tunnel"])

    def test_bad_config_refused_before_the_helper(self):
        d = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d)
        conf = d / "x.conf"
        conf.write_text(GOOD.replace("DNS = 10.8.0.1", "PostUp = id"))
        env = dict(os.environ, VICTOR_LIB=str(LIB), VICTOR_VPN_PRIV=str(d / "missing"))
        r = subprocess.run([sys.executable, "-I", str(INC / "usr/local/bin/victor-vpn"), "--json", "import", str(conf),
                            "--name", "pi"], input="", capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode, 1)
        self.assertIn("run commands as root", json.loads(r.stdout)["error"])


class ShippedTests(unittest.TestCase):
    def test_sudoers_and_packages(self):
        sudoers = (INC / "etc/sudoers.d/victor-priv").read_text()
        self.assertIn("victor ALL=(root) NOPASSWD: /usr/local/lib/victorlinux/victor-vpn-priv\n", sudoers)
        self.assertIn("zbar-tools", (BASE / "config/package-lists/10-base.list.chroot").read_text().split())

    def test_tools_parse_and_are_executable(self):
        for rel in ("usr/local/bin/victor-vpn", "usr/local/lib/victorlinux/victor-vpn-priv",
                    "usr/local/lib/victorlinux/victorlib/tk_ext/vpn.py", "usr/local/lib/victorlinux/victorvpn.py"):
            ast.parse((INC / rel).read_text())
        for rel in ("usr/local/bin/victor-vpn", "usr/local/lib/victorlinux/victor-vpn-priv"):
            self.assertTrue(os.access(INC / rel, os.X_OK), rel)


if __name__ == "__main__":
    unittest.main()
