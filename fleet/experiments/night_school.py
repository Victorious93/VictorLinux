"""Offline Night School preview: export fixtures and score exact checklists."""

import argparse
import json
import sys

VERSION = "checklist-preview-v1"
MAX_BYTES = 64 * 1024

# Each tuple is (case id, family, synthetic note, expected action phrases).
TRAIN = (
    ("lab-01", "electronics", "Pick up resistors and test the LED. The cable is already packed.", ("pick up resistors", "test the LED")),
    ("lab-02", "electronics", "Check the battery. Don't change the wiring.", ("check the battery",)),
    ("desk-01", "workspace", "Before tomorrow: clear the desk and label the drawer.", ("clear the desk", "label the drawer")),
    ("desk-02", "workspace", "The lamp works. Move the chair and sort the cables.", ("move the chair", "sort the cables")),
    ("garden-01", "garden", "Water the seedlings. The tools are clean.", ("water the seedlings",)),
    ("garden-02", "garden", "Fill the watering can first. Then sweep the patio.", ("fill the watering can", "sweep the patio")),
)
EXAM = (
    ("move-01", "moving", "We still need to book the van and label the boxes. Don't hire a driver.", ("book the van", "label the boxes")),
    ("move-02", "moving", "The moving truck is booked; measure the doorway before Saturday.", ("measure the doorway",)),
    ("move-03", "moving", "Nothing left to pack. The keys have already been returned.", ()),
    ("picnic-01", "picnic", "Pack the blanket and wash the apples. The cups are already in the basket.", ("pack the blanket", "wash the apples")),
    ("picnic-02", "picnic", "Don't bring plates. Fill the water bottles instead.", ("fill the water bottles",)),
    ("picnic-03", "picnic", "The cooler is already packed. No one needs to pick up ice.", ()),
)


def export(cases, *, labels=False):
    for case_id, family, note, checklist in cases:
        row = {"id": case_id, "family": family, "note": note}
        if labels:
            row["checklist"] = checklist
        print(json.dumps(row))


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def read_predictions(raw):
    if len(raw) > MAX_BYTES:
        raise ValueError("Too much input")
    allowed = {case_id for case_id, *_ in EXAM}
    predictions = {}
    for line in raw.decode("utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line, object_pairs_hook=unique_object)
        if not isinstance(row, dict) or row.keys() != {"id", "checklist"}:
            raise ValueError("Unexpected fields")
        case_id, checklist = row["id"], row["checklist"]
        if not isinstance(case_id, str) or case_id not in allowed or case_id in predictions:
            raise ValueError("Unknown or duplicate case")
        if checklist is not None and (
            not isinstance(checklist, list) or len(checklist) > 16
            or any(not isinstance(item, str) or len(item) > 120 or not item.strip()
                   for item in checklist)
        ):
            raise ValueError("Invalid checklist")
        predictions[case_id] = checklist
    return predictions


def normalized(items):
    return sorted(" ".join(item.split()).casefold() for item in items)


def score(predictions):
    report = {
        "fixture_version": VERSION,
        "preview_only": True,
        "correct": 0,
        "total": len(EXAM),
        "missing": len(EXAM) - len(predictions),
        "invalid_output": 0,
        "families": {},
    }
    for case_id, family, _, expected in EXAM:
        counts = report["families"].setdefault(family, {"correct": 0, "total": 0})
        counts["total"] += 1
        if case_id not in predictions:
            continue
        checklist = predictions[case_id]
        if checklist is None:
            report["invalid_output"] += 1
        elif normalized(checklist) == normalized(expected):
            report["correct"] += 1
            counts["correct"] += 1
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("train", "exam-prompts", "score"))
    command = parser.parse_args().command
    if command == "train":
        export(TRAIN, labels=True)
    elif command == "exam-prompts":
        export(EXAM)
    else:
        try:
            predictions = read_predictions(sys.stdin.buffer.read(MAX_BYTES + 1))
        except (ValueError, RecursionError):
            print("Invalid prediction JSONL; check case IDs, fields, and size.", file=sys.stderr)
            return 2
        print(json.dumps(score(predictions), sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
