import json
from pathlib import Path
import subprocess
import sys

import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "experiments/night_school.py"


def run(command, payload=None):
    return subprocess.run(
        [sys.executable, str(SCRIPT), command], input=payload,
        capture_output=True, text=True, timeout=10,
    )


def rows(command):
    result = run(command)
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return [json.loads(line) for line in result.stdout.splitlines()]


def score(predictions):
    result = run("score", "\n".join(map(json.dumps, predictions)) + "\n")
    if result.returncode != 0:
        raise AssertionError(result.stderr)
    return json.loads(result.stdout)


class NightSchoolPreviewTest(unittest.TestCase):
    def test_exports_do_not_leak_answers_or_overlap(self):
        exam = rows("exam-prompts")
        train = rows("train")
        assert len(train) >= 6 and len(exam) >= 4
        assert all(set(row) == {"id", "family", "note", "checklist"} for row in train)
        assert all(set(row) == {"id", "family", "note"} for row in exam)
        for key in ("id", "family", "note"):
            assert {r[key] for r in train}.isdisjoint(r[key] for r in exam)
        assert len({row["id"] for row in train + exam}) == len(train + exam)


    def test_exact_scoring_handles_order_and_case(self):
        exam = rows("exam-prompts")
        assert exam[0]["id"] == "move-01"
        report = score([{"id": "move-01", "checklist": ["label the boxes", " BOOK THE VAN "]}])
        assert report["correct"] == 1
        assert report["missing"] == len(exam) - 1
        assert report["total"] == len(exam)
        assert report["preview_only"] is True
        assert report["families"]["moving"] == {"correct": 1, "total": 3}

    def test_wrong_items_are_not_credited(self):
        for items in (
            ["book the van", "label the boxes", "hire a driver"],
            ["book the van", "label the boxes", "book the van"],
            ["book the van"],
        ):
            with self.subTest(items=items):
                report = score([{"id": "move-01", "checklist": items}])
                self.assertEqual(report["correct"], 0)
                self.assertEqual(report["invalid_output"], 0)

    def test_null_marks_model_failure_and_counts_against_score(self):
        exam = rows("exam-prompts")
        report = score([{"id": "move-01", "checklist": None}])
        self.assertEqual(report["invalid_output"], 1)
        self.assertEqual(report["correct"], 0)
        self.assertEqual(report["missing"], len(exam) - 1)

    def test_invalid_input_has_no_report_or_echo(self):
        for payload in (
            '{"id":"move-01","checklist":[]}\n{"id":"move-01","checklist":null}\n',
            '{"id":"not-in-exam","checklist":[]}\n',
            '{"id":"move-01","id":"move-02","checklist":[]}\n',
            '{"id":"move-01","checklist":"book the van"}\n',
            '{"id":"move-01","checklist":[],"debug":"private input"}\n',
            '{"id":"move-01","checklist":["' + 'a' * 70000 + '"]}\n',
        ):
            with self.subTest(size=len(payload)):
                result = run("score", payload)
                self.assertEqual(result.returncode, 2)
                self.assertEqual(result.stdout, "")
                self.assertIn("Invalid prediction JSONL", result.stderr)
                self.assertNotIn("private input", result.stderr)
