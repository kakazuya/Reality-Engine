"""Read-only name regression and seeded generalization check."""
import csv
import json
import random
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

from reality_engine.scripts.call_ask import _NameIndex, _literal, _words
from reality_engine.scripts.call_turns import connect_ro

GOLDEN = Path(__file__).parents[1] / "tests/golden"


def fixed():
    first = json.loads((GOLDEN / "call_names.json").read_text())
    for case in first:
        source = case["source"]
        case["kind"] = "B" if "(brand)" in source else "T" if "(typo)" in source else "N"
    with (GOLDEN / "names_20280611.csv").open(encoding="utf-8-sig", newline="") as f:
        second = list(csv.DictReader(f))
    return first, second


def draw(index, excluded):
    pool = sorted(sid for sid, name in index.current.items()
                  if len(_words(name)) >= 2 and index.isins.get(sid)
                  and not excluded.intersection(index.isins[sid]))
    for sid in random.Random(20280612).sample(pool, 300):
        words = _words(index.current[sid])
        for kind, typed in (("first_two", " ".join(words[:2])),
                            ("short", " ".join(w[:5] for w in words))):
            yield dict(typed=typed, isin=min(index.isins[sid]), kind=kind)


def score(label, cases, index, counts):
    groups = defaultdict(lambda: Counter(wrong=0, covered=0, single=0, choices=0, none=0))
    for case in cases:
        q = case["typed"]
        ids, _, single = index.ranked(q, counts)
        totals = groups[case["kind"]]
        totals["queries"] += 1
        totals["single" if single else "choices" if ids else "none"] += 1
        hit = any(case["isin"] in index.isins.get(sid, ()) for sid in ids[:8])
        totals["covered"] += int(hit)
        if single and (not hit or case.get("choices")):
            totals["wrong"] += 1
            print("WRONG", label, q, case["isin"], index.current[ids[0]])
        elif not hit:
            print("miss", label, q, case["isin"])
    for kind, totals in sorted(groups.items()):
        print(label, kind, dict(totals))
    return groups


def audit(path):
    first, second = fixed()
    with closing(connect_ro(path)) as db:
        index = _NameIndex(db.execute("SELECT * FROM alias"))
        counts = dict(db.execute("SELECT company_id,count(*) FROM call_company WHERE sure=1 GROUP BY company_id"))
    excluded = {c["isin"] for c in first + second} | set(index.brands.values())
    for isin in excluded:
        ids = {r["company_id"] for r in index.codes.get(isin.casefold(), []) if r["kind"] == "isin"}
        if len(ids) != 1:
            raise ValueError(f"unknown or ambiguous ISIN in fixed cases or aliases: {isin}")
    results = [score("review2", first, index, counts), score("review3", second, index, counts),
               score("draw", draw(index, excluded), index, counts)]
    multiplicity = Counter(_literal(n) for n in index.current.values())
    errors = shared = 0
    for sid in counts:
        name = index.current[sid]
        ids, _, single = index.ranked(name, counts)
        shared += int(not single)
        if sid not in ids or single != (multiplicity[_literal(name)] == 1):
            errors += 1
            print("full name error", sid, name)
    print("held", len(counts), "shared", shared, "errors", errors)
    return (len(first) == len(second) == 200 and not errors
            and all(not t["wrong"] for result in results for t in result.values())
            and all(result["N"]["covered"] * 100 >= 97 * result["N"]["queries"] for result in results[:2]))


if __name__ == "__main__":
    import sys
    sys.exit(0 if audit(sys.argv[1]) else 1)
