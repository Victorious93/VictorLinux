# Victorious <Victorious93@users.noreply.github.com>
import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch
import watch


class Nano(unittest.TestCase):
    @patch("watch.subprocess.run")
    def test_direct_only(self, run):
        run.return_value.returncode = 0
        for route, expected in [("dev usb0", True), ("dev usb01", False),
                                ("via 10.0.0.1 dev usb0", False), ("", False)]:
            run.return_value.stdout = route
            self.assertEqual(watch.attached("usb0", "10.0.0.2"), expected)

    @patch("watch.Path.read_text", return_value="victor-nano ssh-ed25519 PIN\n")
    @patch("watch.subprocess.run")
    def test_pin(self, run, read):
        for key in ("OTHER", "PIN"):
            run.return_value.stdout = "10.0.0.2 ssh-ed25519 " + key
            self.assertEqual(watch.verified("10.0.0.2"), key == "PIN")

    @patch("watch.attached", side_effect=[True, True, True, False, True])
    @patch("watch.verified", side_effect=[False, True, True])
    @patch("watch.subprocess.run")
    def test_once_per_attachment(self, run, verify, attached):
        opened = False
        for count in (0, 1, 1, 1, 2):
            opened = watch.tick(opened, "usb0", "owner", "10.0.0.2")
            self.assertEqual(run.call_count, count)

    def test_reject_options(self):
        for args in (["-V", "pi"], ["owner", "-V"], ["owner", "a;id"]):
            result = subprocess.run(["sh", str(Path(__file__).with_name("connect.sh")), *args])
            self.assertEqual(result.returncode, 2)
