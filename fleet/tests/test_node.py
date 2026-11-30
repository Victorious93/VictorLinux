import contextlib
import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from victorfleet import node, install_preflight

class NodeTests(unittest.TestCase):
    def setUp(self):
        self.data = {"installed": True, "joined": True, "backend": "Running", "state_persistent": True,
                     "mesh_ips": ["100.64.0.1"], "toggles": {"ssh": True},
                     "peers": [{"name": "pc2", "online": True, "ips": ["100.64.0.2", "fd7a:115c:a1e0::2"]},
                               {"name": "pc3", "online": False, "ips": ["100.64.0.3"]}]}
        self.calls = []

    def run_command(self, argv, capture=False):
        self.calls.append(argv)
        if capture:
            return json.dumps(self.data)

    def invoke(self, *args):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return node.main(args, run=self.run_command)

    def test_status_no_remote_service_claim(self):
        s = node.summary(self.data)
        self.assertTrue(s["connected"])
        self.assertTrue(s["ssh_requested"])
        self.assertFalse(s["ssh_verified"])
        self.assertFalse(s["desktop_verified"])
        self.assertEqual(self.invoke("status"), 0)
        self.assertEqual(len(self.calls), 1)

    def test_enrollment_never_replaces_identity(self):
        self.assertEqual(self.invoke("enroll", "--url", "https://mesh.example", "--name", "pc2"), 2)
        self.assertEqual(len(self.calls), 1)
        self.data["joined"] = False
        self.assertEqual(self.invoke("enroll", "--url", "https://mesh.example", "--name", "pc2"), 0)
        self.assertEqual(self.calls[-1], [node.MESH, "join", "--url", "https://mesh.example", "--name", "pc2"])

    def test_reconnect_and_disconnect_are_explicit(self):
        self.assertEqual(self.invoke("reconnect"), 0)
        self.assertEqual(self.calls[-1], [node.MESH, "up"])
        self.assertEqual(self.invoke("disconnect"), 0)
        self.assertEqual(self.calls[-1], [node.MESH, "down"])
        self.assertEqual(self.invoke("enable-ssh"), 0)
        self.assertEqual(self.calls[-1], [node.MESH, "set", "ssh", "on"])

    def test_exact_online_peer_and_pinned_ssh(self):
        for ip in ("100.64.0.3", "100.64.0.9", "192.168.1.2", "-oProxyCommand=bad", "pc2"):
            self.assertEqual(self.invoke("ssh", "--", ip), 2)
            self.assertNotIn(node.SSH, [c[0] for c in self.calls])
        for ip in ("100.64.0.2", "fd7a:115c:a1e0::2"):
            self.assertEqual(self.invoke("ssh", ip), 0)
            self.assertIn("StrictHostKeyChecking=yes", self.calls[-1])
            self.assertIn("PasswordAuthentication=no", self.calls[-1])
            self.assertEqual(self.calls[-1][-1], "victor@" + ip)
        self.data["backend"] = "Stopped"
        self.assertEqual(self.invoke("ssh", "100.64.0.2"), 2)

    def test_desktop_does_not_implicitly_enable_mesh_or_ssh(self):
        self.assertEqual(self.invoke("desktop-setup"), 0)
        self.assertEqual(self.calls, [[node.RUSTDESK, "setup"]])
        self.assertEqual(self.invoke("desktop-stop"), 0)
        self.assertEqual(self.calls[-1], [node.RUSTDESK, "disable"])

    def test_preflight_does_not_approve_any_disk(self):
        fixture = [{"type":"disk","path":"/dev/sda","children":[{"type":"part","fstype":"ext4","mountpoints":["/"]}]},
                   {"type":"disk","path":"/dev/sdb","children":[{"type":"part","fstype":"ext4","mountpoints":[None]}]},
                   {"type":"loop","path":"/dev/loop0"}]
        rows = install_preflight.describe(fixture)
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["status"], "in_use")
        self.assertEqual(rows[1]["status"], "not_validated_for_install")
        self.assertTrue(all(not r["install_allowed"] for r in rows))
        def run(argv, **kwargs):
            self.assertEqual(argv[0], "lsblk")
            self.assertIn("--json", argv)
            return subprocess.CompletedProcess(argv, 0, json.dumps({"blockdevices":fixture}), "")
        self.assertEqual(install_preflight.inventory(run), fixture)

if __name__ == "__main__":
    unittest.main()
