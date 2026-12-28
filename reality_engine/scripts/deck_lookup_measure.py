"""Measure evidence retrieval on the three graded deck trials. Never run an answering model."""
from __future__ import annotations

import argparse
import csv
import json
from contextlib import closing
from pathlib import Path
from statistics import mean
from time import perf_counter

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts import deck_answer_store as store

TRIALS = {"held": ("grades.csv",), "held2": ("grades.csv",), "held3": ("grades_1_50.csv", "grades_51_100.csv")}


def cases(root: Path, trial: str):
    folder = root / "followup" / trial
    grades = {}
    for name in TRIALS[trial]:
        with (folder / name).open(encoding="utf-8-sig", newline="") as f:
            for row in csv.DictReader(f):
                grades[int(row["n"])] = int(row["key_page"])
    questions = json.loads((folder / "questions_only.json").read_text(encoding="utf-8-sig"))
    if len(questions) != 100 or {int(q["n"]) for q in questions} != set(grades) or len(grades) != 100:
        raise ValueError(f"{trial}: expected 100 questions and matching grades")
    for q in questions:
        yield q, grades[int(q["n"])]


def measure(root: Path, trial: str, fact_pages: int = 5):
    slides, chars, missed = [], [], []
    elapsed = []
    with closing(connect_ro(root / (trial + "_run") / (trial + ".db"))) as db:
        for q, key in cases(root, trial):
            start = perf_counter()
            evidence = store.evidence(db, q["question"], q["sha"], fact_pages=fact_pages)
            elapsed.append((perf_counter() - start) * 1000)
            slides.append(len(evidence["pages"]))
            chars.append(len(json.dumps(evidence, ensure_ascii=False)))
            if key not in evidence["pages"]:
                missed.append(q["n"])
    return len(slides) - len(missed), mean(slides), mean(chars), mean(elapsed), max(elapsed), missed


def report(trial, width, result):
    hits, slides, chars, ms, slowest, missed = result
    print(f"{trial:6} fact top {width}: {hits}/100 {slides:.2f} slides {chars:.0f} chars "
          f"{ms:.2f} ms (max {slowest:.2f})  missing {missed}")


def splits(root: Path):
    """Choose the smallest fact shortlist maximising key hits on the two training sets."""
    results = {t: {k: measure(root, t, k) for k in range(1, 6)} for t in TRIALS}
    for test in TRIALS:
        train = [t for t in TRIALS if t != test]
        width = max(range(1, 6), key=lambda k: sum(results[t][k][0] for t in train))
        report(test, width, results[test][width])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--splits", action="store_true", help="hold out each trial in turn for shortlist selection")
    args = parser.parse_args()
    if args.splits:
        splits(args.root)
    else:
        for trial in TRIALS:
            report(trial, 5, measure(args.root, trial))
