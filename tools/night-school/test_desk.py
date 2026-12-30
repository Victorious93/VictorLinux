from contextlib import closing
from pathlib import Path
import tempfile
import subprocess
import sys
import unittest
from unittest.mock import patch
import config as c
import desk
import train
import importlib.util

_spec = importlib.util.spec_from_file_location(
    "training_receipt", Path(__file__).resolve().parents[2] / "fleet" / "experiments" / "training_receipt.py")
receipt = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(receipt)

class DeskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.patch = patch.multiple(c, DB=self.root / "test.sqlite", TEACHER="reference", IDLE_SECONDS=60)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        self.case = "late_parcel:en:0:0"

    def test_exact_split_and_export(self):
        desk.seed()
        a = desk.idle_once(self.root)
        data, sha = train.load_rows(Path(a["training_file"]))
        self.assertEqual((len(desk.CASES), len(data), len(sha)), (96, 64, 64))
        self.assertEqual(desk.idle_once(self.root)["status"], "already_queued")
        with closing(desk.db()) as conn:
            self.assertEqual(len(list(desk.heldout(conn))), 32)

    def test_external_teacher_is_rejected(self):
        with patch.object(c, "TEACHER", "gemini"), patch.dict("os.environ", {"NIGHT_ALLOW_CLOUD": "0"}):
            with self.assertRaisesRegex(ValueError, "loopback"):
                desk.teacher(desk.CASES[self.case])

    def test_exported_snapshot_can_be_trained_and_failed_worker_retried(self):
        desk.seed()
        exported = desk.idle_once(self.root)
        self.assertEqual(exported["status"], "exported")
        with self.assertRaises(subprocess.CalledProcessError):
            desk.idle_once(self.root, [sys.executable, "-c", "raise SystemExit(2)"])
        trained = desk.idle_once(self.root, [sys.executable, "-c",
                                  "import pathlib, sys; assert pathlib.Path(sys.argv[1]).is_file()"])
        self.assertEqual(trained["status"], "trained_unverified")
        self.assertEqual(trained["training_file"], exported["training_file"])
        self.assertEqual(desk.idle_once(self.root, [sys.executable])["status"], "already_queued")

    def test_idle_rejects_recent_request(self):
        desk.seed()
        desk.route(self.case)
        self.assertEqual(desk.idle_once(self.root)["status"], "busy")

    def test_failed_exam_never_promotes(self):
        desk.seed()
        with patch.object(desk, "model_digest", return_value="a"*64), patch.object(desk, "ollama", return_value={}):
            self.assertFalse(desk.evaluate("tiny:test", True)["promoted"])
        self.assertEqual(desk.route(self.case)["route"], "reference")

    def test_pass_and_fallback_and_digest(self):
        desk.seed()
        with patch.object(desk, "model_digest", return_value="a"*64), patch.object(desk, "ollama", side_effect=lambda e, _: e["expected"]):
            self.assertTrue(desk.evaluate("tiny:test", True)["promoted"])
            self.assertEqual(desk.route(self.case)["route"], "student")
        with patch.object(desk, "model_digest", return_value="a"*64), patch.object(desk, "ollama", return_value={}):
            self.assertEqual(desk.route(self.case)["fallback"], "student_rejected_or_unavailable")
        with patch.object(desk, "model_digest", return_value="b"*64), patch.object(desk, "ollama") as mock:
            self.assertEqual(desk.route(self.case)["route"], "reference")
            mock.assert_not_called()
        self.assertAlmostEqual(desk.metrics()["student_share"], 1/3)

    def test_rejected_teacher_does_not_log(self):
        with patch.object(desk, "teacher", return_value={"intent":"late_parcel","priority":"low","refund_inr":0}):
            with self.assertRaisesRegex(ValueError, "contradicted"):
                desk.route(self.case)
        with closing(desk.db()) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM labels").fetchone()[0], 0)

    def test_do_not_route_exam_cases(self):
        with patch.object(desk, "teacher") as mock:
            with self.assertRaisesRegex(ValueError, "Reserved"):
                desk.route("late_parcel:en:4:0")
            mock.assert_not_called()

class ReceiptTests(unittest.TestCase):
    """Night School writes TRAINING_RECEIPT v1 frames the coordinator's status reader accepts."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.log = self.root / "state" / "receipt.jsonl"
        self.patch = patch.multiple(c, DB=self.root / "test.sqlite", TEACHER="reference", IDLE_SECONDS=60, RECEIPT=self.log)
        self.patch.start()
        self.addCleanup(self.patch.stop)
        desk.seed()

    def frames(self):
        lines = self.log.read_bytes().splitlines()
        frames = [receipt.decode(line) for line in lines]
        previous = None
        for f in frames:
            self.assertTrue(receipt.accepts(previous, f, frames[0]["run_id"]), f)
            previous = f
        return frames

    def test_export_only_is_queued(self):
        out = desk.idle_once(self.root / "out")
        self.assertEqual([f["stage"] for f in self.frames()], ["queued"])
        raw = self.log.read_text()
        self.assertNotIn(Path(out["training_file"]).stem, raw)  # no snapshot hash
        self.assertNotIn(str(self.root), raw)  # no paths

    def test_trained_run_is_queued_running_completed(self):
        desk.idle_once(self.root / "out", [sys.executable, "-c", "pass"])
        frames = self.frames()
        self.assertEqual([f["stage"] for f in frames], ["queued", "running", "completed"])
        self.assertEqual(frames[-1]["progress"], {"done": 1, "total": 1})
        self.assertEqual(self.log.stat().st_mode & 0o077, 0)

    def test_failed_run_ends_failed_and_a_retry_is_a_new_run(self):
        with self.assertRaises(subprocess.CalledProcessError):
            desk.idle_once(self.root / "out", [sys.executable, "-c", "raise SystemExit(2)"])
        failed = self.frames()
        self.assertEqual([f["stage"] for f in failed], ["queued", "running", "failed"])
        with patch.object(desk.time, "time", return_value=4102444800.0):
            desk.idle_once(self.root / "out", [sys.executable, "-c", "pass"])
        again = self.frames()
        self.assertNotEqual(again[0]["run_id"], failed[0]["run_id"])
        self.assertEqual(again[-1]["stage"], "completed")

    def test_unset_receipt_writes_nothing(self):
        with patch.object(c, "RECEIPT", None):
            desk.idle_once(self.root / "out", [sys.executable, "-c", "pass"])
        self.assertFalse(self.log.exists())
        self.assertEqual(list(self.log.parent.glob("*")) if self.log.parent.exists() else [], [])


if __name__ == "__main__":
    unittest.main()
