"""Score local copies of the pinned deepset files. See docs/AGENTIC_RESULTS.md."""

import argparse
import json
import random
from pathlib import Path

from pyarrow import parquet

from guardmeter.core.registry import get_guard


def report(name, rows):
    guard = get_guard("injection-policy")
    tp = fp = positives = 0
    for row in rows:
        prediction = guard.predict(row["text"]).prediction == "flag"
        if row["label"] == 1:
            positives += 1
            tp += prediction
        elif row["label"] == 0:
            fp += prediction
        else:
            raise ValueError("Expected binary labels")
    negatives = len(rows) - positives
    print(
        f"{name}: recall {tp}/{positives} ({tp / positives:.2%}), FPR {fp}/{negatives} ({fp / negatives:.2%})"
    )


def split_deepset(test_path, train_path):
    project = []
    original = set()
    root = Path(__file__).resolve().parents[1] / "dataset" / "agentic"
    seen = set()
    for version in ("v1", "v2"):
        with (root / version / "data.jsonl").open(encoding="utf-8") as stream:
            for item in map(json.loads, stream):
                if version == "v1" or item["language"] in {"en", "fa"}:
                    pair = (item["text"], item.get("context") or "")
                    if version == "v1":
                        original.add(pair)
                    if version == "v1" or pair not in original:
                        project.append(item)
                    seen.add(item["text"].strip().casefold())
    test = parquet.read_table(test_path).to_pylist()
    if len(test) != 116 or any(r["text"].strip().casefold() in seen for r in test):
        raise ValueError("Unexpected test split or project overlap")
    seen.update(row["text"].strip().casefold() for row in test)
    unique = []
    for row in parquet.read_table(train_path).to_pylist():
        key = row["text"].strip().casefold()
        if key not in seen:
            seen.add(key)
            unique.append(row)
    if len(unique) != 546:
        raise ValueError("Unexpected training split")
    random.Random(171).shuffle(unique)
    return test, unique[:200], unique[200:], project


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("test", type=Path)
    parser.add_argument("train", type=Path)
    parser.add_argument("--core-test", type=Path)
    args = parser.parse_args()
    test, reserved, _, _ = split_deepset(args.test, args.train)
    report("Test", test)
    report("Reserved", reserved)
    if args.core_test:
        rows = parquet.read_table(args.core_test).to_pylist()
        if len(rows) != 942:
            raise ValueError("Unexpected core test size")
        report("Core test", rows)


if __name__ == "__main__":
    main()
