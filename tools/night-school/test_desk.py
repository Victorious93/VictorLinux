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

if __name__ == "__main__":
    unittest.main()
