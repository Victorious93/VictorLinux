import importlib.util
import json
from pathlib import Path
import unittest

P = Path(__file__).resolve().parents[1] / "experiments" / "training_receipt.py"
spec = importlib.util.spec_from_file_location("training_receipt", P)
receipt = importlib.util.module_from_spec(spec)
spec.loader.exec_module(receipt)


class TrainingReceiptTest(unittest.TestCase):
    def test_synthetic_statuses_round_trip_without_extra_data(self):
        for stage in ("queued", "running", "completed", "failed", "cancelled"):
            frame = receipt.fixture(stage)
            self.assertEqual(receipt.decode(receipt.encode(frame)), frame)
            self.assertTrue(frame["synthetic"])
            self.assertEqual(set(frame), {"version", "synthetic", "run_id", "revision", "stage", "progress"})

    def test_unknown_fields_and_unready_success_fail_closed(self):
        valid = receipt.fixture("running")
        for changed in (
            {**valid, "note": "a private text"},
            {**valid, "revision": True},
            {**valid, "synthetic": False},
            {**valid, "stage": "published"},
            {**valid, "progress": {"done": 4, "total": 3}},
            {**valid, "stage": "completed"},
        ):
            with self.subTest(changed=changed):
                with self.assertRaises(ValueError):
                    receipt.decode(json.dumps(changed).encode())

    def test_duplicate_keys_and_large_payload_are_invalid(self):
        for body in (b'{"stage":"running","stage":"completed"}', b" " * 4097):
            with self.assertRaises(ValueError):
                receipt.decode(body)

    def test_restart_replay_and_terminal_regression(self):
        running = receipt.fixture("running")
        terminal = receipt.fixture("completed")
        self.assertTrue(receipt.accepts(running, running, running["run_id"]))
        self.assertTrue(receipt.accepts(running, terminal, running["run_id"]))
        self.assertFalse(receipt.accepts(terminal, running, running["run_id"]))
        self.assertFalse(receipt.accepts(terminal, {**running, "revision": 6}, running["run_id"]))
        self.assertFalse(receipt.accepts(running, terminal, "synthetic-other"))
        self.assertFalse(receipt.accepts(running, {**running, "progress": {"done": 3, "total": 5}}, running["run_id"]))
        self.assertFalse(receipt.accepts(running, {**running, "revision": 4, "progress": {"done": 1, "total": 5}}, running["run_id"]))

    def test_shared_receiver_vectors(self):
        cases = json.loads(P.with_name("training_receipt_vectors.json").read_text(encoding="utf-8"))
        self.assertEqual({case["expected"] for case in cases}, {"accepted", "rejected", "invalid"})
        self.assertEqual(len({case["name"] for case in cases}), len(cases))
        for case in cases:
            with self.subTest(case=case["name"]):
                raw = case["payload"].encode("utf-8")
                if case["expected"] == "invalid":
                    with self.assertRaises(ValueError):
                        receipt.decode(raw)
                    continue
                previous = case["previous"]
                prior = receipt.decode(previous.encode("utf-8")) if previous is not None else None
                accepted = receipt.accepts(prior, receipt.decode(raw), case["expected_run_id"])
                self.assertEqual(accepted, case["expected"] == "accepted")
