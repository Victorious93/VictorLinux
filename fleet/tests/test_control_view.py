"""Fleet Control Center view helpers used by both editions. No coordinator process."""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from victorfleet import control_view as cv  # noqa: E402


class ControlViewTests(unittest.TestCase):
    def test_linux_prefix_without_platform_still_classifies(self):
        device = {"capabilities": {"operations": {"linux.hardware": {"available": True, "granted": True}}}}
        self.assertEqual(cv.classify_enrolled_device(device), cv.NODE_LINUX)

    def test_mesh_online_is_not_ready(self):
        peer = cv.mesh_peer_view({"name": "pc", "online": True, "os": "linux", "ips": ["100.64.0.8"]})
        self.assertFalse(peer["ready"])
        self.assertEqual(peer["node_type"], cv.NODE_MESH)

    def test_redact_pairing_secret(self):
        clean = cv.redact_secrets({"pairing_secret": "abc", "ok": True})
        self.assertNotIn("pairing_secret", clean)
        self.assertTrue(clean["ok"])


if __name__ == "__main__":
    unittest.main()
