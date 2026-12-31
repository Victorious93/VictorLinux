"""Unit tests for the RustDesk stick: settings, access policy, identity on the stick and the on-screen wording."""
import base64
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.join(HERE, "..")
sys.path.insert(0, os.path.join(ROOT, "..", "debian-edition", "config", "includes.chroot_after_packages",
                                "usr", "local", "lib", "victorlinux"))


def load(name, *parts):
    loader = SourceFileLoader(name, os.path.join(ROOT, "rootfs", *parts))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    loader.exec_module(module)
    return module


stick = load("stick", "usr", "local", "lib", "rustdesk-stick", "stick.py")
screen = load("stick_screen", "usr", "local", "bin", "rustdesk-stick-screen")
rv = stick.rv
KEY = base64.b64encode(bytes(range(32))).decode()
PW = "correct-horse-battery"


class Config(unittest.TestCase):
    def test_shipped_file_is_empty_and_valid(self):
        with open(os.path.join(ROOT, "rustdesk-stick.conf"), "rb") as f:
            raw = f.read()
        self.assertIn(b"\r\n", raw)                                      # readable in Windows Notepad
        self.assertEqual(stick.parse_config(raw.decode()), {k: "" for k in stick.KEYS})

    def test_windows_editing(self):
        cfg = stick.parse_config(f"\ufeffserver = rd.example.org\r\nkey = {KEY}\r\npassword = a#b=c d-long-enough\r\n")
        self.assertEqual(cfg["server"], "rd.example.org")
        self.assertEqual(cfg["password"], "a#b=c d-long-enough")

    def test_bad_settings_are_refused(self):
        for text in ("nonsense", "colour = red", "server = bad host", "server = 192.0.2.1",
                     "server = 192.0.2.1\nkey = secret", f"key = {KEY}", "relay = 192.0.2.1",
                     "password = short", "password = password", "wifi_password = longenough",
                     "wifi_name = home\nwifi_password = short"):
            with self.subTest(text=text), self.assertRaises(rv.SetupError):
                stick.parse_config(text)

    def test_error_text_never_holds_the_password(self):
        with self.assertRaises(rv.SetupError) as e:
            stick.parse_config("password = hunter2")
        self.assertNotIn("hunter2", str(e.exception))

    def test_missing_and_binary_files(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(stick.load_config(os.path.join(d, "none"))["password"], "")
            path = os.path.join(d, "bad")
            with open(path, "wb") as f:
                f.write(b"\xff\xfe\x00")
            with self.assertRaises(rv.SetupError):
                stick.load_config(path)


class Policy(unittest.TestCase):
    def test_permanent_password_only(self):
        toml = stick.options_toml(stick.parse_config(""))
        self.assertIn("verification-method = 'use-permanent-password'", toml)
        self.assertIn("approve-mode = 'password'", toml)
        self.assertNotIn("custom-rendezvous-server", toml)

    def test_own_server(self):
        toml = stick.options_toml(stick.parse_config(f"server = 192.0.2.7:21116\nkey = {KEY}"))
        self.assertIn("custom-rendezvous-server = '192.0.2.7:21116'", toml)
        self.assertIn(f"key = '{KEY}'", toml)
        self.assertNotIn("relay-server", toml)

    def test_generated_password(self):
        a, b = stick.new_password(), stick.new_password()
        self.assertNotEqual(a, b)
        rv.validate_password(a)

    def test_wifi_keyfile(self):
        text = stick.wifi_keyfile("Home;Net", "pa;ss\\word1")
        self.assertIn("ssid=72;111;109;101;59;78;101;116;", text)
        self.assertIn("psk=pa\\;ss\\\\word1", text)
        self.assertNotIn("wifi-security", stick.wifi_keyfile("Open", ""))

    def fake(self, answers):
        def rd(*args):
            return subprocess.CompletedProcess(args, 0, answers(args), "")
        return mock.patch.object(stick, "rd", rd)

    def test_apply_reads_every_setting_back(self):
        store = {}

        def answers(args):
            if args[0] == "--password":
                return "Done!\n"
            if args[0] == "--get-id":
                return "123456789\n"
            if len(args) == 3:
                store[args[1]] = args[2]
                return ""
            return store.get(args[1], "") + "\n"

        with self.fake(answers):
            self.assertEqual(stick.apply_policy(stick.parse_config(""), PW, stick.time.time() + 5), "123456789")
        self.assertEqual(store["approve-mode"], "password")

    def test_apply_fails_closed(self):
        with mock.patch.object(stick.time, "sleep"), self.fake(lambda args: f"no {PW}\n"), \
                self.assertRaises(rv.SetupError) as e:
            stick.apply_policy(stick.parse_config(""), PW, stick.time.time() + 0.2)
        self.assertNotIn(PW, str(e.exception))
        with mock.patch.object(stick.time, "sleep"), \
                self.fake(lambda args: "Done!" if args[0] == "--password" else "other"), \
                self.assertRaises(RuntimeError):
            stick.apply_policy(stick.parse_config(""), PW, stick.time.time() + 0.2)

    def test_problem_stops_rustdesk(self):
        calls, states = [], []
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, stick.CONF_NAME), "w") as f:
                f.write("password = short\n")
            with mock.patch.object(stick, "MEDIUM", d), \
                    mock.patch.object(stick, "run", lambda cmd, timeout=0: calls.append(cmd)), \
                    mock.patch.object(stick, "write_status", lambda state, *a, **k: states.append(state)):
                self.assertEqual(stick.main(), 1)
        self.assertEqual(calls, [["systemctl", "stop", "rustdesk.service"]])
        self.assertEqual(states[-1], "problem")


class Identity(unittest.TestCase):
    def test_saved_and_restored(self):
        with tempfile.TemporaryDirectory() as d:
            medium, etc = os.path.join(d, "medium"), os.path.join(d, "machine-id")
            os.makedirs(medium)
            root_cfg, user_cfg = os.path.join(d, "root"), os.path.join(d, "user")
            os.makedirs(root_cfg)
            with open(etc, "w") as f:
                f.write("a" * 32 + "\n")
            with open(os.path.join(root_cfg, "RustDesk.toml"), "w") as f:
                f.write("enc_id = 'x'\nkey_pair = [[1], [2]]\n")
            ok = subprocess.CompletedProcess([], 0, "", "")
            written = []
            with mock.patch.object(stick, "MACHINE_ID", etc), mock.patch.object(stick, "ROOT_CFG", root_cfg), \
                    mock.patch.object(stick, "USER_CFG", user_cfg), mock.patch.object(stick, "run", lambda c, timeout=0: ok), \
                    mock.patch.object(stick, "write_private", lambda p, data, owner=None: written.append((p, owner))):
                self.assertFalse(stick.restore_identity(medium))
                self.assertTrue(stick.save_identity(medium))
                with open(etc, "w") as f:
                    f.write("b" * 32 + "\n")
                self.assertTrue(stick.restore_identity(medium))
            with open(etc) as f:
                self.assertEqual(f.read(), "a" * 32 + "\n")
            self.assertEqual([o for _, o in written], [None, "remote"])

    def test_read_only_medium(self):
        fail = subprocess.CompletedProcess([], 32, "", "")
        with mock.patch.object(stick, "identity_toml", lambda: b"x"), mock.patch.object(stick, "run", lambda c, timeout=0: fail), \
                tempfile.TemporaryDirectory() as d, mock.patch.object(stick, "MACHINE_ID", __file__):
            self.assertFalse(stick.save_identity(d))


class Screen(unittest.TestCase):
    def test_wording_follows_the_real_service_state(self):
        on = {"state": "on", "id": "1", "password": "", "server": "s", "message": ""}
        self.assertEqual(screen.view(on, True, True)[0], "REMOTE ACCESS IS ON")
        self.assertEqual(screen.view(on, False, True)[0], "REMOTE ACCESS IS OFF")
        self.assertIn("No network", screen.view(on, True, False)[3])
        self.assertIn("stick.conf", screen.view(on, True, True)[2][1][1])
        self.assertEqual(screen.view({"state": "problem", "message": "m"}, False, True)[0], "REMOTE ACCESS IS OFF")
        self.assertEqual(screen.view(json.loads('{"state": "starting"}'), False, True)[0], "STARTING REMOTE ACCESS")


if __name__ == "__main__":
    unittest.main()
