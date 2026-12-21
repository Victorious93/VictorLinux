"""Stdlib unittest coverage for the Debian finetune CLI and shared modules."""
import json
import os
import subprocess
import sys
import tempfile
import unittest

LIB = os.path.join(os.path.dirname(__file__), "..", "config", "includes.chroot_after_packages",
                   "usr", "local", "lib", "victorlinux")
CTL = os.path.join(os.path.dirname(__file__), "..", "config", "includes.chroot_after_packages",
                   "usr", "local", "bin", "victor-ctl")
sys.path.insert(0, LIB)

import finetune_dataset as dataset  # noqa: E402
import finetune_export as export  # noqa: E402
import finetune_job as job  # noqa: E402
import finetune_presets as presets  # noqa: E402
import training_receipt as receipt  # noqa: E402

FACTS = {
    "ram_total": 16 * 2**30,
    "ram_available": 14 * 2**30,
    "vram_total": 16 * 2**30,
    "vram_free": 15 * 2**30,
    "gpu_vendor": "amd",
    "gpu_name": "AMD Radeon RX 6800 XT",
    "gfx": "gfx1030",
    "backend": "rocm",
    "disk_free": 80 * 2**30,
    "hsa_override": "10.3.0",
}
HOST_FLAGS = [
    "--vram-total-mib", "16384", "--vram-free-mib", "15360",
    "--ram-total-mib", "16384", "--ram-available-mib", "14336",
    "--disk-free-mib", "81920", "--backend", "rocm",
]


def write_jsonl(path, rows):
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            f.write(json.dumps(row) + "\n")
    return path


class DatasetTests(unittest.TestCase):
    def test_chat_and_secret_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_jsonl(os.path.join(tmp, "chat.jsonl"), [{
                "messages": [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
            }])
            report = dataset.validate_jsonl(path)
            self.assertTrue(report["ok"])
            self.assertEqual(report["format"], "chat")
            leak = write_jsonl(os.path.join(tmp, "leak.jsonl"), [{
                "messages": [
                    {"role": "user", "content": "key ghp_" + ("Z" * 24)},
                    {"role": "assistant", "content": "no"},
                ]
            }])
            with self.assertRaises(dataset.DatasetError) as cm:
                dataset.validate_jsonl(leak)
            self.assertNotIn("ghp_" + ("Z" * 24), str(cm.exception))


class PresetTests(unittest.TestCase):
    def test_all_tiers_preflight(self):
        for tier in presets.TIERS:
            report = presets.preflight(tier, facts=FACTS)
            self.assertTrue(report["ok"], tier)

    def test_cuda_blocked(self):
        with self.assertRaises(presets.PreflightError):
            presets.preflight("3B-4B", facts=dict(FACTS, backend="cuda", gpu_vendor="nvidia"))


class JobAndExportTests(unittest.TestCase):
    def test_dry_run_receipt_and_register(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds = write_jsonl(os.path.join(tmp, "train.jsonl"), [{
                "messages": [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
            }])
            out = os.path.join(tmp, "run")
            result = job.run_job(ds, "0.5B-1.5B", out, dry_run=True, host_facts=FACTS)
            self.assertTrue(result["ok"])
            with open(os.path.join(out, "receipt.jsonl"), "rb") as fh:
                frames = [receipt.decode(line) for line in fh.read().splitlines() if line]
            self.assertEqual(frames[0]["stage"], "queued")
            self.assertEqual(frames[-1]["stage"], "completed")
            prev = None
            for frame in frames:
                self.assertTrue(receipt.accepts(prev, frame, result["run_id"]))
                prev = frame
            gguf = os.path.join(tmp, "m-Q4_K_M.gguf")
            exported = export.export_gguf(gguf, quant="Q4_K_M", dry_run=True, library_path=os.path.join(tmp, "library.json"))
            self.assertTrue(exported["registered"])
            self.assertFalse(exported["promoted"])
            with self.assertRaises(export.ExportError):
                export.export_gguf(gguf, quant="Q4_K_M", dry_run=True, library_path=os.path.join(tmp, "library.json"))


class CtlTests(unittest.TestCase):
    def test_victor_ctl_finetune_dry_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            ds = write_jsonl(os.path.join(tmp, "chat.jsonl"), [{
                "messages": [{"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]
            }])
            data = os.path.join(tmp, "data")
            os.makedirs(os.path.join(data, "settings"))
            os.symlink(data, os.path.join(tmp, "root"))
            env = dict(os.environ, VICTOR_RUN=tmp, VICTOR_DATA=data, PYTHONPATH=LIB)
            r = subprocess.run(
                [sys.executable, CTL, "--json", "finetune", "dataset", "validate", ds],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(json.loads(r.stdout)["format"], "chat")
            out = os.path.join(tmp, "run")
            r = subprocess.run(
                [sys.executable, CTL, "--json", "finetune", "train", "--dataset", ds, "--tier", "3B-4B",
                 "--output", out, "--dry-run", *HOST_FLAGS],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertTrue(json.loads(r.stdout)["ok"])
            gguf = os.path.join(tmp, "out-Q8_0.gguf")
            r = subprocess.run(
                [sys.executable, CTL, "--json", "finetune", "export", "--out", gguf, "--quant", "Q8_0",
                 "--dry-run", "--library", os.path.join(data, "settings", "library.json")],
                env=env, capture_output=True, text=True, timeout=60,
            )
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(json.loads(r.stdout)["promoted"])


if __name__ == "__main__":
    unittest.main()
