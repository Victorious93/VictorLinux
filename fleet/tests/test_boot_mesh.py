"""Boot policy tests exercise both the opt-in gate and the saved-state boundary."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

FLEET = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(FLEET))
sys.path.insert(0, str(FLEET.parent / "airootfs/usr/local/lib/victorlinux"))
from victorfleet import boot_mesh
import victormesh as mesh

class BootMeshTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name).resolve()
        self.settings = self.folder / "settings.json"
        self.store_dir = self.folder / "tailscaled"
        self.store_dir.mkdir()
        self.state = self.store_dir / "tailscaled.state"
        self.raw = dict(mesh.DEFAULTS, control_url="https://headscale.example.test", hostname="pc-one",
                        tag=mesh.tag_for(mesh.edition()))
        self.paths = {"persistent": True, "dir": str(self.folder), "settings": str(self.settings),
                      "state": "/var/lib/victorlinux/mesh/tailscaled.state",
                      "state_store_dir": str(self.store_dir), "state_store": str(self.state)}
        self.state.write_text("fixture")
        self.state.chmod(0o600)
        self.write_settings()

    def write_settings(self):
        self.settings.write_text(json.dumps(self.raw))
        self.settings.chmod(0o644)

    def read(self):
        return boot_mesh.read_saved(self.paths, mesh, root_uid=os.getuid())

    def test_explicit_unambiguous_boot_flag(self):
        for no in ("", "boot=live", "victor.mesh-reconnect=0", "victor.mesh-reconnect",
                   "victor.mesh-reconnect=1 victor.mesh-reconnect=0",
                   "victor.mesh-reconnect=1 victor.mesh-reconnect=1",
                   "other=victor.mesh-reconnect=1"):
            self.assertFalse(boot_mesh.opted_in(no), no)
        self.assertTrue(boot_mesh.opted_in("boot=live victor.mesh-reconnect=1 quiet"))

    def test_valid_identity_and_settings(self):
        self.assertEqual(self.read(), self.raw)
        self.paths["persistent"] = False
        with self.assertRaises(boot_mesh.BootPolicyError):
            self.read()

    def test_no_saved_remote_services(self):
        for k in mesh.TOGGLES:
            self.raw[k] = True
            self.write_settings()
            with self.assertRaises(boot_mesh.BootPolicyError):
                self.read()
            self.raw[k] = False

    def test_invalid_url_hostname_tag_and_type(self):
        for k, value in (("control_url", "http://192.168.1.1"), ("control_url", "https://host/"),
                         ("hostname", "bad name"), ("tag", "tag:other"), ("ssh", 0)):
            old = self.raw[k]
            self.raw[k] = value
            self.write_settings()
            with self.assertRaises((boot_mesh.BootPolicyError, mesh.MeshError)):
                self.read()
            self.raw[k] = old

    def test_identity_mode_and_symlinks(self):
        self.state.chmod(0o644)
        with self.assertRaises(boot_mesh.BootPolicyError):
            self.read()
        self.state.unlink()
        self.state.symlink_to(self.settings)
        with self.assertRaises(boot_mesh.BootPolicyError):
            self.read()
        self.state.unlink()
        self.state.write_text("fixture")
        self.state.chmod(0o600)
        self.settings.unlink()
        self.settings.symlink_to(self.state)
        with self.assertRaises(OSError):
            self.read()

    def test_oversized_settings_and_unsafe_path(self):
        self.settings.write_bytes(b" " * (boot_mesh.MAX_SETTINGS + 1))
        with self.assertRaises(boot_mesh.BootPolicyError):
            self.read()
        self.paths["dir"] = str(self.folder) + "/bad %n"
        with self.assertRaises(boot_mesh.BootPolicyError):
            self.read()

    def test_legacy_identity_file_is_still_accepted(self):
        self.state.unlink()
        legacy = self.folder / "tailscaled.state"
        legacy.write_text("legacy")
        legacy.chmod(0o600)
        self.assertEqual(self.read(), self.raw)

if __name__ == "__main__":
    unittest.main()

