"""Leave one parent out. Screen observed choices, never invent historical eligibility."""

from __future__ import annotations

import argparse
import csv
from pathlib import Path

if __package__:
    from . import build_router_tier as bt
    from . import router_tier as rt
else:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import build_router_tier as bt
    import router_tier as rt


def replay(records):
    for case in records:
        peers = [x for x in records if x["goal"] != case["goal"]]
        table = bt.build(peers, "2026-12-23", "leave-one-goal-out")
        tier, model = case["tier"], case["model"]
        cells = {
            m: tiers[str(tier)]
            for m, tiers in table["models"].items()
            if str(tier) in tiers
        }
        own = cells.get(model, {})
        n = own.get("decided", 0)
        for damage, floor in rt.FLOOR.items():
            candidates = [
                m
                for m, r in cells.items()
                if not r["prior_only"] and r["success"] >= floor
            ]
            if n < bt.PRIOR["minimum"]:
                reason = "too few"
            elif own["success"] < floor:
                reason = "underkill"
            elif any(
                cells[m]["points_per_try"] < own["points_per_try"] for m in candidates
            ):
                reason = "possible overkill"
            else:
                reason = "keep"
            yield {
                "goal": case["goal"],
                "tier": tier,
                "damage": damage,
                "actual": model,
                "peers": n,
                "reason": reason,
                "qualifying_models": len(candidates),
                "shadow": model if reason in ("too few", "keep") else "needs review",
                "actual_status": case["status"],
            }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("ledger", "outcomes", "ratings", "output"):
        parser.add_argument("--" + name, type=Path, required=True)
    args = parser.parse_args()
    records = list(
        bt.goals(bt.rows(args.ledger), bt.rows(args.outcomes), bt.rows(args.ratings))
    )
    print(bt.coverage(records))
    results = list(replay(records))
    with args.output.open("w", encoding="utf8", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=list(results[0]))
        writer.writeheader()
        writer.writerows(results)


if __name__ == "__main__":
    main()
