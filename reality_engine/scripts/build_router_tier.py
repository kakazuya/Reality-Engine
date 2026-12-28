"""Rebuild tier evidence from per-attempt metered ledger, goal outcomes and frozen ratings."""

import argparse
import csv
import json
import math
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

PRIOR = {"success": 0.5, "points_per_try": 1.0, "minimum": 5}
REFILLS = {
    "codex": 4.35,
    "claudeAgent": 4.35,
    "antigravity": 4.35,
    "antigravity_sv": 4.35,
    "muse": 4.35,
    "opencode": 2.0,
}
# Only a verified first acceptance counts as a first success.
DECIDED = {"first", "returned", "repair", "repair_unknown", "other_repair"}


def rows(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def index(records, key):
    result = {r[key]: r for r in records}
    if len(result) != len(records) or "" in result:
        raise ValueError("duplicate or missing id")
    return result


def goals(ledger, outcomes, ratings):
    """The primary model owns the outcome. Bill every linked attempt once by meter."""
    verdicts = index(outcomes, "goal")
    tiers = index(ratings, "goal")
    grouped = defaultdict(list)
    for row in index(ledger, "job").values():
        if (
            not row["goal"]
            or not row["pool"]
            or row["kind"] not in {"first", "repair", "retry", "review"}
        ):
            raise ValueError("invalid charge")
        grouped[row["goal"]].append(row)
    for goal, attempts in grouped.items():
        if goal not in verdicts or goal not in tiers:
            continue
        status = verdicts[goal]["status"]
        if status not in DECIDED | {"used"}:
            continue
        (primary,) = (r for r in attempts if r["kind"] == "first")
        tier = int(tiers[goal]["tier"])
        if tier not in range(1, 6):
            raise ValueError("invalid tier")
        charges = defaultdict(float)
        for r in attempts:
            points = float(r["points"])
            if not math.isfinite(points) or points <= 0:
                raise ValueError("invalid metered cost")
            charges[r["pool"]] += points
        yield {
            "goal": goal,
            "model": primary["model"],
            "tier": tier,
            "status": status,
            "points": float(primary["points"]),
            "charges": dict(charges),
            "linked": dict(Counter(r["kind"] for r in attempts if r["kind"] != "first")),
        }


def coverage(records):
    counts = Counter()
    for record in records:
        counts.update(record["linked"])
    return {"matched_goals": len(records), "charged_repairs": counts["repair"],
            "charged_reviews": counts["review"], "charged_retries": counts["retry"],
            "unlinked_work": "unknown"}


def build(records, day, source):
    groups = defaultdict(list)
    for row in records:
        groups[row["model"], str(row["tier"])].append(row)
    models = {}
    for (model, tier), group in sorted(groups.items()):
        n = sum(r["status"] in DECIDED for r in group)
        first = sum(r["status"] == "first" for r in group)
        observed = sum(r["points"] for r in group) / len(group)
        thin = n < PRIOR["minimum"]
        models.setdefault(model, {})[tier] = {
            "decided": n,
            "first": first,
            "verdict_used": sum(r["status"] == "used" for r in group),
            "success": PRIOR["success"] if thin else round(first / n, 6),
            "points_per_try": PRIOR["points_per_try"] if thin else round(observed, 8),
            "observed_points": round(observed, 8),
            "prior_only": thin,
        }
    return {
        "version": 1,
        "date": date.fromisoformat(day).isoformat(),
        "source": source,
        "prior": PRIOR,
        "refills": REFILLS,
        "go_month_shares": {"week": 0.5, "five_hour": 0.2},
        "models": models,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ledger", "outcomes", "ratings", "output", "charges"):
        parser.add_argument("--" + name, type=Path, required=True)
    parser.add_argument("--date", required=True)
    parser.add_argument("--source", required=True)
    args = parser.parse_args()
    data = list(goals(rows(args.ledger), rows(args.outcomes), rows(args.ratings)))
    if not data:
        raise ValueError("no matched goals")
    result = build(data, args.date, args.source)
    print(json.dumps(coverage(data)))
    args.charges.write_text(
        json.dumps({r["goal"]: r["charges"] for r in data}), encoding="utf8"
    )
    args.output.write_text(
        json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf8"
    )


if __name__ == "__main__":
    main()
