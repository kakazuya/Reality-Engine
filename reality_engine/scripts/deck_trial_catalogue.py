#!/usr/bin/env python3
"""Catalogue the 346 trial-read presentations and find every group crossing the held catalogue.

Usage:
  python -I -B reality_engine/scripts/deck_trial_catalogue.py \
      inputs/trial_not_in_catalogue.json inputs/list_msi.json inputs/list_hp.json \
      inputs/companies.csv out/catalogue/trial_catalogue.csv out/catalogue/cross_groups.csv \
      --existing-csv out/deck_catalogue_v2.csv
"""
import argparse
import collections
import csv
import json
import os
import sys

try:
    from reality_engine.scripts import deck_catalogue as dc
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_catalogue as dc

CROSS_FIELDS = [
    "cross_group", "relations", "side", "role", "sha256", "duplicate_group", "duplicate",
    "replaces", "company_name", "isin", "known_at", "exchange", "quarter", "quarter_source",
    "quarter_certain", "fiscal_calendar", "kind", "title",
]


def load_existing_groups(path):
    with open(path, encoding="utf-8", newline="") as f:
        return {r["sha256"]: r["group"] for r in csv.DictReader(f)}


def stabilize_group_ids(rows, existing_groups):
    """Keep existing catalogue group IDs; number trial-only groups after the old maximum."""
    maxnum = 0
    for gid in existing_groups.values():
        if gid.startswith("G") and gid[1:].isdigit():
            maxnum = max(maxnum, int(gid[1:]))
    clusters = collections.defaultdict(list)
    for r in rows:
        clusters[r["group"]].append(r)

    def order_key(gid):
        return (int(gid[1:]) if gid.startswith("G") and gid[1:].isdigit() else 0, gid)

    nextnum = maxnum + 1
    for gid in sorted(clusters, key=order_key):
        members = clusters[gid]
        olds = sorted({existing_groups[r["sha256"]] for r in members
                       if r["sha256"] in existing_groups})
        if olds:
            if len(olds) > 1:
                print("warning: trial rows merge existing groups %s; using %s" %
                      (",".join(olds), olds[0]), file=sys.stderr)
            target = olds[0]
        else:
            target = "G%06d" % nextnum
            nextnum += 1
        for r in members:
            r["group"] = target
    return rows


def cross_groups(rows):
    """Connected components linking held-catalogue and trial rows by duplicate group or replaces."""
    parent = list(range(len(rows)))
    by_sha = {r["sha256"]: i for i, r in enumerate(rows)}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_group = collections.defaultdict(list)
    for i, r in enumerate(rows):
        by_group[r["group"]].append(i)
    for idxs in by_group.values():
        for i in idxs[1:]:
            union(idxs[0], i)
    for i, r in enumerate(rows):
        if r["replaces"] and r["replaces"] in by_sha:
            union(i, by_sha[r["replaces"]])
    comps = collections.defaultdict(list)
    for i in range(len(rows)):
        comps[find(i)].append(i)
    cross = []
    for members in comps.values():
        sides = {rows[i]["_side"] for i in members}
        if sides == {"existing", "trial"}:
            cross.append(members)
    cross.sort(key=lambda m: (min(rows[i]["company_name"] for i in m),
                              min(rows[i]["known_at"] for i in m),
                              min(rows[i]["sha256"] for i in m)))
    return cross


def write_cross_md(path, records, summary):
    lines = [
        "# Groups crossing the held catalogue and the trial catalogue",
        "",
        summary,
        "",
    ]
    for xid, rel_label, recs in records:
        company = recs[0]["company_name"]
        lines.append("## %s - %s - %s" % (xid, company, rel_label))
        for r in recs:
            lines.append("- `%s` | %s | %s | %s | %s | %s | group %s | %s" % (
                r["side"], r["role"], r["sha256"][:12], r["known_at"][:10],
                r["quarter"] or "-", r["kind"], r["duplicate_group"],
                r["title"].replace("|", "/")))
        lines.append("")
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines).rstrip() + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description="Build trial catalogue and cross-list groups.")
    ap.add_argument("trial_json")
    ap.add_argument("list_msi")
    ap.add_argument("list_hp")
    ap.add_argument("companies")
    ap.add_argument("out_csv")
    ap.add_argument("cross_csv")
    ap.add_argument("--existing-csv", default=None,
                    help="optional existing catalogue CSV whose group IDs are preserved")
    ap.add_argument("--filed-years", default=None, help="CSV from deck_fiscal_years.py")
    args = ap.parse_args(argv)

    with open(args.trial_json, encoding="utf-8") as f:
        trial = json.load(f)
    ex_decks = dc.load_decks([args.list_msi, args.list_hp])
    companies = dc.load_companies(args.companies)
    years = dc.load_filed_years(args.filed_years) if args.filed_years else None
    rows = dc.build_rows(ex_decks + trial, companies, years)
    for i, r in enumerate(rows):
        r["_side"] = "existing" if i < len(ex_decks) else "trial"
    dc.assign_groups(rows)
    dc.assign_replaces(rows)

    if args.existing_csv:
        existing_groups = load_existing_groups(args.existing_csv)
        missing = [r["sha256"] for r in rows
                   if r["_side"] == "existing" and r["sha256"] not in existing_groups]
        if missing:
            raise ValueError("existing row missing from %s: %s" % (args.existing_csv, missing[0]))
    else:
        ex_rows = dc.build_rows(ex_decks, companies, years)
        dc.assign_groups(ex_rows)
        existing_groups = {r["sha256"]: r["group"] for r in ex_rows}
    stabilize_group_ids(rows, existing_groups)

    trial_rows = [r for r in rows if r["_side"] == "trial"]
    dc.assign_order(trial_rows)
    dc.write_csv(trial_rows, args.out_csv)

    comps = cross_groups(rows)
    by_sha = {r["sha256"]: r for r in rows}
    replaced_by = collections.defaultdict(list)
    for r in rows:
        if r["replaces"] and r["replaces"] in by_sha:
            replaced_by[r["replaces"]].append(r["sha256"])

    long_rows = []
    md_records = []
    rel_counts = collections.Counter()
    for n, members in enumerate(comps, 1):
        xid = "XG%03d" % n
        recs = [rows[i] for i in members]
        rels = set()
        for r in recs:
            if r["duplicate"] == "yes":
                rels.add("duplicate")
            if r["replaces"]:
                rels.add("revision")
            if replaced_by.get(r["sha256"]):
                rels.add("revision")
        rel_label = "+".join(sorted(rels))
        rel_counts[rel_label] += 1
        group_rows = []
        for r in recs:
            roles = []
            if r["duplicate"] == "yes":
                roles.append("duplicate")
            if r["replaces"]:
                roles.append("revised")
            if replaced_by.get(r["sha256"]):
                roles.append("original")
            rec = {
                "cross_group": xid, "relations": rel_label, "side": r["_side"],
                "role": "+".join(roles) or "linked", "sha256": r["sha256"],
                "duplicate_group": r["group"], "duplicate": r["duplicate"],
                "replaces": r["replaces"], "company_name": r["company_name"],
                "isin": r["isin"], "known_at": r["known_at"], "exchange": r["exchange"],
                "quarter": r["quarter"], "quarter_source": r["quarter_source"],
                "quarter_certain": r["quarter_certain"], "fiscal_calendar": r["fiscal_calendar"],
                "kind": r["kind"], "title": r["title"],
            }
            group_rows.append(rec)
            long_rows.append(rec)
        md_records.append((xid, rel_label, group_rows))

    os.makedirs(os.path.dirname(os.path.abspath(args.cross_csv)) or ".", exist_ok=True)
    with open(args.cross_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=CROSS_FIELDS)
        w.writeheader()
        w.writerows(long_rows)
    cross_md = os.path.splitext(args.cross_csv)[0] + ".md"
    summary = ("Existing rows: %d; trial rows: %d (duplicate with held row: %d; revised with an older "
               "held row: %d); cross-list groups: %d (%d rows; %s)." % (
                   len(ex_decks), len(trial_rows),
                   sum(1 for r in trial_rows if r["duplicate"] == "yes"),
                   sum(1 for r in trial_rows if r["replaces"]),
                   len(comps), len(long_rows),
                   ", ".join("%s=%d" % kv for kv in sorted(rel_counts.items()))))
    write_cross_md(cross_md, md_records, summary)

    print("trial_rows=%d trial_duplicate=%d trial_replaces=%d cross_groups=%d cross_rows=%d" % (
        len(trial_rows), sum(1 for r in trial_rows if r["duplicate"] == "yes"),
        sum(1 for r in trial_rows if r["replaces"]), len(comps), len(long_rows)))
    print(summary)
    for xid, rel_label, recs in md_records:
        print("%s %s [%s]" % (xid, recs[0]["company_name"], rel_label))
        for r in recs:
            print("  %-8s %-20s %s %s q=%s group=%s %s" % (
                r["side"], r["role"], r["sha256"][:8], r["known_at"][:10],
                r["quarter"] or "-", r["duplicate_group"],
                ("replaces=" + r["replaces"][:8]) if r["replaces"] else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
