"""Debian model picker RAM-fit labels: this PC's facts fed into the estimate shared with the Arch edition."""
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
LIB = os.path.join(HERE, "..", "config", "includes.chroot_after_packages", "usr", "local", "lib", "victorlinux")
ARCH_LIB = os.path.join(HERE, "..", "..", "airootfs", "usr", "local", "lib", "victorlinux")
sys.path.insert(0, LIB)
from victorlib import fit, hw, llama, models  # noqa: E402

G = 2 ** 30


def write_gguf(path, size):
    """A sparse file of `size` bytes with the GGUF v3 header the estimate reads."""
    def s(x):
        b = x.encode()
        return struct.pack("<Q", len(b)) + b
    kv = [s("general.architecture") + struct.pack("<I", 8) + s("llama")]
    for suffix, val in ((".block_count", 32), (".attention.head_count", 32), (".attention.head_count_kv", 32),
                        (".embedding_length", 4096), (".context_length", 4096)):
        kv.append(s("llama" + suffix) + struct.pack("<I", 4) + struct.pack("<I", val))
    with open(path, "wb") as f:
        f.write(b"GGUF" + struct.pack("<I", 3) + struct.pack("<Q", 0) + struct.pack("<Q", len(kv)) + b"".join(kv))
        f.truncate(size)


class Report(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir = d.name

    def model(self, name, size):
        write_gguf(os.path.join(self.dir, name), size)
        return {"name": name, "size": size}

    def report(self, listed, ram=16 * G, cards=(), devices=(), backend="auto", running=False):
        with mock.patch.object(llama, "load_config", return_value={"ctx": 2048, "backend": backend}), \
                mock.patch.object(llama, "is_running", return_value=running), \
                mock.patch.object(hw, "llama_devices", return_value={"devices": list(devices)}), \
                mock.patch.object(hw, "sysfs_vram", return_value=list(cards)), \
                mock.patch.object(hw, "nvidia_smi", return_value=[]), \
                mock.patch.object(fit, "mem_info", return_value={"available": ram}), \
                mock.patch.object(fit, "data_path", return_value=self.dir), \
                mock.patch.object(models, "list_models", return_value=listed):
            return fit.report()

    def test_cpu_labels_follow_available_ram(self):
        r = self.report([self.model("small.gguf", G), self.model("huge.gguf", 32 * G)])
        self.assertEqual(r["backend"], "cpu")
        small, huge = r["models"]
        self.assertEqual((small["name"], small["label"], small["wont_fit"]), ("small.gguf", "Fits", False))
        self.assertTrue(huge["wont_fit"])
        self.assertIn("more memory than is available", huge["warning"])

    def test_dedicated_card_is_judged_against_free_vram(self):
        rx = {"id": "Vulkan0", "name": "AMD Radeon RX 6800 XT", "total_mib": 16368, "free_mib": 16000}
        card = {"card": "card1", "vram_total": 16 * G, "vram_used": 12 * G}
        r = self.report([self.model("mid.gguf", 6 * G)], ram=64 * G, cards=[card], devices=[rx])
        row = r["models"][0]
        self.assertEqual(r["backend"], "vulkan")
        self.assertTrue(row["gpu"])
        self.assertTrue(row["wont_fit"])                        # 6 GiB of weights, 4 GiB of VRAM free
        self.assertEqual(row["spills_to"], "CPU / system RAM")

    def test_small_carve_out_is_shared_memory_not_vram(self):
        igpu = {"id": "Vulkan0", "name": "AMD Radeon Graphics", "total_mib": 8000, "free_mib": 8000}
        card = {"card": "card0", "vram_total": G // 2, "vram_used": 0}
        row = self.report([self.model("m.gguf", 4 * G)], cards=[card], devices=[igpu])["models"][0]
        self.assertFalse(row["gpu"])
        self.assertEqual((row["memory"], row["label"]), ("available system RAM", "Fits"))

    def test_projectors_are_skipped_and_damaged_files_never_warn(self):
        with open(os.path.join(self.dir, "bad.gguf"), "wb") as f:
            f.write(b"not a model")
        listed = [self.model("mmproj-x.gguf", G), {"name": "bad.gguf", "size": 11}]
        rows = self.report(listed)["models"]
        self.assertEqual([(r["name"], r["label"], r["wont_fit"]) for r in rows], [("bad.gguf", "Fit unknown", False)])

    def test_note_says_when_a_loaded_model_is_using_memory(self):
        self.assertNotIn("loaded now", self.report([])["note"])
        self.assertIn("loaded now", self.report([], running=True)["note"])


class ImageLayout(unittest.TestCase):
    """The image has no Arch tree: the build must copy the shared modules next to victorlib."""

    def test_build_copies_the_shared_modules_and_they_import_alone(self):
        with open(os.path.join(HERE, "..", "build.sh")) as f:
            self.assertIn("for f in modelmem.py modelfit.py; do", f.read())
        with tempfile.TemporaryDirectory() as d:
            shutil.copytree(os.path.join(LIB, "victorlib"), os.path.join(d, "victorlib"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            for name in ("modelmem.py", "modelfit.py"):
                shutil.copy(os.path.join(ARCH_LIB, name), d)
            code = "import sys; sys.path.insert(0, sys.argv[1]); from victorlib import fit; print(fit.modelfit.__file__)"
            p = subprocess.run([sys.executable, "-I", "-B", "-c", code, d], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(p.stdout.strip().startswith(d), p.stdout)


if __name__ == "__main__":
    unittest.main()
