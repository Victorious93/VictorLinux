"""Read-only Training Center status (GET /v1/training/receipt).

Unit checks of the receipt-log reader, and the real HTTPS worker API with simulated phones
enrolled through the pairing secret. No phone, trainer, GPU or Night School run was used.
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from simworker import SimWorker  # noqa: E402
from victorfleet import training_status  # noqa: E402
from victorfleet.server import FleetService  # noqa: E402

FLEET = Path(__file__).resolve().parents[1]


def frame(stage, revision, progress=None, run="synthetic-abc123"):
    return json.dumps({"version": 1, "synthetic": True, "run_id": run, "revision": revision,
                       "stage": stage, "progress": progress}, separators=(",", ":"), sort_keys=True)


class ReaderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.log = Path(self.tmp.name) / "receipt.jsonl"

    def write(self, *lines):
        self.log.write_text("".join(line + "\n" for line in lines), encoding="ascii")

    def read(self, path=None):
        return training_status.status(str(path or self.log), 1000)

    def test_validator_is_the_shared_contract_copy(self):
        self.assertEqual((FLEET / "victorfleet" / "training_receipt.py").read_bytes(),
                         (FLEET / "experiments" / "training_receipt.py").read_bytes())

    def test_off_until_configured(self):
        self.assertEqual(training_status.status(None, 5), {"version": 1, "configured": False, "receipt": None, "read_ms": 5})
        self.assertFalse(training_status.status("", 5)["configured"])

    def test_missing_log_is_no_receipt_yet(self):
        out = self.read()
        self.assertEqual((out["configured"], out["receipt"], out["reason"]), (True, None, "no_receipt_yet"))

    def test_empty_log_is_no_receipt_yet(self):
        self.log.write_text("\n\n")
        self.assertEqual(self.read()["reason"], "no_receipt_yet")

    def test_latest_accepted_frame_of_the_newest_run(self):
        self.write(frame("queued", 1), frame("running", 2, {"done": 2, "total": 5}), frame("completed", 3, {"done": 5, "total": 5}))
        out = self.read()
        self.assertEqual(out["receipt"]["stage"], "completed")
        self.assertEqual(out["receipt"]["revision"], 3)
        self.assertIn("updated_ms", out)
        self.assertEqual(set(out), {"version", "configured", "receipt", "read_ms", "updated_ms"})
        self.assertEqual(set(out["receipt"]), {"version", "synthetic", "run_id", "revision", "stage", "progress"})

    def test_an_older_run_earlier_in_the_log_is_ignored(self):
        self.write(frame("queued", 1, run="synthetic-old"), frame("failed", 2, run="synthetic-old"), frame("queued", 1, run="synthetic-new"))
        out = self.read()
        self.assertEqual((out["receipt"]["run_id"], out["receipt"]["stage"]), ("synthetic-new", "queued"))

    def test_any_bad_line_fails_closed(self):
        for bad in ('{"stage":"running"}', "not json", frame("running", 2)[:-1] + ',"note":"private text"}',
                    json.dumps({"version": 1, "synthetic": False, "run_id": "synthetic-x", "revision": 1, "stage": "queued", "progress": None})):
            with self.subTest(bad=bad):
                self.write(frame("queued", 1), bad)
                out = self.read()
                self.assertEqual((out["receipt"], out["reason"]), (None, "invalid"))

    def test_a_regressing_sequence_fails_closed(self):
        for lines in ((frame("completed", 3, {"done": 1, "total": 1}), frame("running", 4)),
                      (frame("running", 2), frame("queued", 1)),
                      (frame("running", 2, {"done": 3, "total": 5}), frame("running", 3, {"done": 1, "total": 5}))):
            with self.subTest(lines=lines):
                self.write(*lines)
                self.assertEqual(self.read()["reason"], "invalid")

    def test_link_folder_and_large_file_are_refused(self):
        self.write(frame("queued", 1))
        link = Path(self.tmp.name) / "link.jsonl"
        link.symlink_to(self.log)
        self.assertEqual(self.read(link)["reason"], "unreadable")
        self.assertEqual(self.read(self.tmp.name)["reason"], "unreadable")
        self.log.write_bytes(b" " * (training_status.MAX_LOG_BYTES + 1))
        self.assertEqual(self.read()["reason"], "too_large")

    def test_reader_has_no_write_or_control_path(self):
        src = (FLEET / "victorfleet" / "training_status.py").read_text()
        for bad in ("O_WRONLY", "O_RDWR", "O_CREAT", "subprocess", "os.remove", "unlink", "socket", "urllib"):
            self.assertNotIn(bad, src)


class RouteTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="fleet-training-")
        self.log = os.path.join(self.dir, "receipt.jsonl")

    def service(self, path):
        svc = FleetService(self.dir, {"port": 0, "plan_approval": False, "training_receipt_path": path}).start()
        self.addCleanup(svc.stop)
        return svc

    def phone(self, svc):
        w = SimWorker("127.0.0.1", svc.port, svc.fingerprint, "phone")
        status, body = w.enroll(svc.pairing_payload()["pairing_secret"])
        self.assertEqual(status, 200, body)
        return w

    def test_paired_phone_reads_the_receipt(self):
        with open(self.log, "w") as f:
            f.write(frame("queued", 1) + "\n" + frame("running", 2) + "\n")
        svc = self.service(self.log)
        status, out, _ = self.phone(svc).req("GET", "/v1/training/receipt")
        self.assertEqual(status, 200, out)
        self.assertEqual((out["configured"], out["receipt"]["stage"]), (True, "running"))
        self.assertNotIn(self.dir, json.dumps(out))

    def test_off_by_default(self):
        svc = self.service(None)
        status, out, _ = self.phone(svc).req("GET", "/v1/training/receipt")
        self.assertEqual((status, out["configured"], out["receipt"]), (200, False, None))

    def test_unpaired_caller_is_refused(self):
        svc = self.service(self.log)
        w = SimWorker("127.0.0.1", svc.port, svc.fingerprint, "stranger")
        status, out, _ = w.req("GET", "/v1/training/receipt")
        self.assertEqual(status, 401, out)

    def test_post_is_not_a_route(self):
        svc = self.service(self.log)
        status, _, _ = self.phone(svc).req("POST", "/v1/training/receipt", {})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()
