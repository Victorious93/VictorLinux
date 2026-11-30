"""PC fleet UI policy and inventory tests (no real SSH or GUI launched)."""
import json
import os
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import node

class DashboardTests(unittest.TestCase):
    def setUp(self):
        self.data = {"backend": "Running", "peers": [
            {"name": "PC 1", "os": "linux", "online": True, "ips": ["100.64.0.2"], "tags": ["tag:victorlinux"]},
            {"name": "Pi", "os": "linux", "online": False, "ips": ["100.64.0.3"], "tags": ["tag:victorlinux-pi"]},
            {"name": "phone", "os": "android", "online": True, "ips": ["100.64.0.4"], "tags": []}]}
        self.calls = []

    def test_filters_tags_and_does_not_claim_capabilities(self):
        rows = node.pc_dashboard(self.data)["nodes"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["target"], "100.64.0.2")
        self.assertIsNone(rows[1]["target"])
        self.assertEqual(rows[0]["capability"], "unverified_mesh_peer")

    def test_rejects_offline_untagged_unknown_and_duplicate(self):
        for value in ("100.64.0.3", "100.64.0.4", "100.64.0.9", "127.0.0.1", "-oProxyCommand=bad"):
            with self.assertRaises(node.NodeError):
                node.dashboard_target(self.data, value)
        self.data["peers"].append({"online": True, "ips": ["100.64.0.2"], "tags": ["tag:victorlinux"]})
        with self.assertRaises(node.NodeError):
            node.dashboard_target(self.data, "100.64.0.2")

    def test_terminal_uses_strict_ssh_with_fixed_arguments(self):
        def spawn(argv, **kwargs):
            self.calls.append(argv)
        node.launch_terminal(self.data, "100.64.0.2", lambda name: "/usr/bin/xterm" if name == "xterm" else None, spawn)
        self.assertEqual(len(self.calls), 1)
        self.assertIn("StrictHostKeyChecking=yes", self.calls[0])
        self.assertEqual(self.calls[0][-1], "victor@100.64.0.2")

    def test_desktop_launch_does_not_auto_connect(self):
        node.launch_desktop(lambda _: "/usr/bin/rustdesk", lambda argv, **kw: self.calls.append(argv))
        self.assertEqual(self.calls, [["/usr/bin/rustdesk"]])

    def test_inventory_requires_fixed_remote_command_and_schema(self):
        def capture(argv):
            self.calls.append(argv)
            return json.dumps(node.local_hardware()).encode()
        report = node.remote_hardware(self.data, "100.64.0.2", capture)
        self.assertEqual(report["source"], "remote_self_report")
        self.assertEqual(self.calls[0][-2:], ["/usr/local/bin/victor-node", "hardware"])
        self.assertIn("BatchMode=yes", self.calls[0])
        for raw in (b"{}", b"not json", b'{"schema":1,"architecture":[]}'):
            with self.assertRaises(node.NodeError):
                node.remote_hardware(self.data, "100.64.0.2", lambda _: raw)

    def test_capture_rejects_overflow_and_timeout(self):
        self.assertEqual(node.capture_inventory([sys.executable, "-c", "print('ok')"]), b"ok\n")
        with self.assertRaises(node.NodeError):
            node.capture_inventory([sys.executable, "-c", "print('x'*5000)"], limit=100)
        with self.assertRaises(node.NodeError):
            node.capture_inventory([sys.executable, "-c", "import time; time.sleep(2)"], timeout=0.1)

if __name__ == "__main__":
    unittest.main()
