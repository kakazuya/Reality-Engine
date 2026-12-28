#!/usr/bin/env python3
"""Financial years of companies whose year does not (or did not) start in April, from filed results.

Usage:
  python -I -B reality_engine/scripts/deck_fiscal_years.py out/fiscal_years_not_march.csv [--db results_xbrl.db]

Every accepted year of a listed company is written, its April-March years too, so that a
change of year end is visible. See docs/DECK_CATALOGUE.md for what is accepted.
"""
import argparse
import collections
import csv
import datetime
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from reality_engine.db.readonly import connect_ro  # noqa: E402

FIELDS = ["isin", "symbol", "fy_start", "fy_end", "filings", "example_file"]
DAY = datetime.timedelta(days=1)
QUERY = """SELECT i.isin, f.symbol, f.fy_start, f.fy_end, COUNT(*), MAX(f.file)
FROM filings f JOIN filings_isin i ON i.file = f.file
WHERE i.isin <> '' AND f.fy_start <> '' AND f.fy_end <> ''
GROUP BY 1, 2, 3, 4"""


def months_of(start, end):
    """Length in months of a year made of whole months ending in a quarter month, else 0."""
    try:
        s, e = datetime.date.fromisoformat(start), datetime.date.fromisoformat(end)
    except ValueError:
        return 0
    if s.day != 1 or (e + DAY).day != 1 or e.month % 3:
        return 0
    return (e.year - s.year) * 12 + e.month - s.month + 1


def accepted(years):
    """years: {(fy_start, fy_end): filings} of one company. Returns the real ones.

    A real year is 9 to 18 months. One that is not 12 months (a change of year end) has a
    year before and a year after it. A 12-month year touching no other is kept only if it
    starts in the same month as one that does, or is all the company has, filed twice.
    """
    spans = {(s, e): months_of(s, e) for s, e in years}
    spans = {k: n for k, n in spans.items() if 9 <= n <= 18}
    starts = {datetime.date.fromisoformat(s) for s, _ in spans}
    ends = {datetime.date.fromisoformat(e) for _, e in spans}
    joined, lone = set(), set()
    for (s, e), n in spans.items():
        before = datetime.date.fromisoformat(s) - DAY in ends
        after = datetime.date.fromisoformat(e) + DAY in starts
        if (before and after) if n != 12 else (before or after):
            joined.add((s, e))
        elif n == 12:
            lone.add((s, e))
    months = {s[5:7] for s, _ in joined}
    for k in lone:
        if k[0][5:7] in months or (len(spans) == 1 and years[k] >= 2):
            joined.add(k)
    return sorted(joined)


def rows_from(records):
    """records: (isin, symbol, fy_start, fy_end, filings, example_file) from the store."""
    bycompany = collections.defaultdict(dict)
    for isin, symbol, start, end, filings, example in records:
        item = bycompany[isin].setdefault((start, end), [0, "", ""])
        item[0] += filings
        item[1], item[2] = max(item[1], symbol or ""), max(item[2], example or "")
    out = []
    for isin, years in sorted(bycompany.items()):
        real = accepted({k: v[0] for k, v in years.items()})
        if all(start[5:7] == "04" for start, _ in real):
            continue
        for start, end in real:
            filings, symbol, example = years[(start, end)]
            out.append(dict(zip(FIELDS, (isin, symbol, start, end, filings, example))))
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Renew the list of non-March financial years.")
    ap.add_argument("out_csv")
    ap.add_argument("--db", default=os.path.join(ROOT, "reality_engine", "data", "results_xbrl.db"))
    args = ap.parse_args(argv)
    con = connect_ro(args.db)
    try:
        rows = rows_from(con.execute(QUERY))
    finally:
        con.close()
    with open(args.out_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(rows)
    print("companies=%d years=%d" % (len({r["isin"] for r in rows}), len(rows)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
