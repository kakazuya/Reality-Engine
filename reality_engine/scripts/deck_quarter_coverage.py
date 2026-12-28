#!/usr/bin/env python3
"""Company-quarter coverage from the held catalogue plus fetched fetch-ledger rows.

Writes one CSV row per company-quarter with status held / fetched /
still_missing / no_presentation_found and prints a <=40-line summary.
"""
import argparse
import collections
import csv
import datetime
import os
import sqlite3
import sys

try:
    from reality_engine.scripts import deck_catalogue as dc
    from reality_engine.scripts import deck_missing as dm
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_catalogue as dc
    import deck_missing as dm

FIELDS = [
    "company_key", "company_isin", "company_name", "symbol", "quarter", "quarter_index",
    "status", "held", "fetched", "still_missing", "no_presentation_found",
    "held_rows", "fetched_rows", "fetched_uploaded", "fetched_same_as",
    "fetchable_rows", "pending_rows", "skipped_title_rows", "non_slide_rows",
    "old_2099_gap", "v2_gap", "notes",
]
PENDING_RESULTS = {"", "paused", "uploading", "retry"}


def label_from_index(qi, M=3):
    """Label a quarter index with the company's fiscal calendar (CY for Dec year-end)."""
    qn = qi % 4 or 4
    yy = (qi - qn) // 4
    suffix = "CY" if int(M) == 12 else "FY"
    return "Q%d%s%02d" % (qn, suffix, yy % 100)


def qlabel(qi, fiscal_calendar="Mar"):
    return label_from_index(qi, _cal_month(fiscal_calendar))


def _cal_month(name):
    if isinstance(name, int):
        return name if name in (3, 6, 9, 12) else 3
    n = str(name or "Mar").strip().lower()
    return {"dec": 12, "jun": 6, "sep": 9, "sept": 9, "mar": 3}.get(n, 3)


def read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def company_key(row):
    return row.get("isin") or ("%s:%s" % (row.get("exchange", ""), row.get("symbol", "")))


def held_quarters(rows, calendar_map=None, normalize_baseline=False, labels=None, unmapped=None):
    """(key -> set of quarter indices), (key -> count of presentation rows), names."""
    qs = collections.defaultdict(set)
    counts = collections.Counter()
    names = {}
    for r in rows:
        k = company_key(r)
        q = r.get("quarter") or ""
        M = (calendar_map or {}).get(k, 3)
        if r.get("kind") == "not_presentation":
            continue
        if normalize_baseline and calendar_map and M != 3:
            # Baseline CSV has pre-calendar-fix quarters; recompute non-Mar rows
            # with the same catalogue calendar function used for v2 and missing rows.
            kind = r.get("kind") or dc.classify_kind(r.get("title", ""))
            q, _, _ = dc.quarter_for_title(r.get("title", ""), r.get("known_at", ""), kind, M)
        if not q:
            if unmapped is not None:
                unmapped.append({"source": "catalogue", "key": r.get("sha256", ""),
                                 "company": k, "quarter": raw_quarter(r),
                                 "reason": "missing_or_unclear_quarter"})
            continue
        if not dc.valid_quarter(q):
            if unmapped is not None:
                unmapped.append({"source": "catalogue", "key": r.get("sha256", ""),
                                 "company": k, "quarter": q,
                                 "reason": "invalid_quarter"})
            continue
        qi = dc.quarter_index(q)
        counts[(k, qi)] += 1
        qs[k].add(qi)
        names.setdefault(k, (r.get("company_name", ""), r.get("isin", ""), r.get("symbol", "")))
        if labels is not None:
            labels.setdefault((k, qi), q)
    return qs, counts, names


def raw_quarter(row):
    return str(row.get("quarter") or row.get("known_at") or "")


def gap_map_from_quarters(qs):
    gaps = {}
    for k, qset in qs.items():
        if len(qset) < 4:
            continue
        lo, hi = min(qset), max(qset)
        span = hi - lo + 1
        if span <= 0 or len(qset) / span < 0.5:
            continue
        miss = {q for q in range(lo, hi + 1) if q not in qset}
        if miss:
            gaps[k] = miss
    return gaps


def coverage(catalogue_path, baseline_catalogue_path, missing_path, ledger_path, companies_path,
             out_csv, summary_path=None):
    v2_rows = read_csv(catalogue_path)
    old_rows = read_csv(baseline_catalogue_path) if baseline_catalogue_path and os.path.exists(baseline_catalogue_path) else []
    companies = read_csv(companies_path)
    by_isin = {c["isin"]: c for c in companies if c.get("isin")}
    by_sym = {c["nse_symbol"].upper(): c for c in companies if c.get("nse_symbol")}
    by_code = {str(c["bse_code"]): c for c in companies if c.get("bse_code")}

    calendar_map = {}
    for r in v2_rows:
        k = company_key(r)
        if k:
            calendar_map[k] = _cal_month(r.get("fiscal_calendar"))
    pair_labels = {}
    unmapped = []
    h_v2, counts_v2, names = held_quarters(v2_rows, labels=pair_labels, unmapped=unmapped)
    h_old, _, names_old = held_quarters(old_rows, calendar_map, normalize_baseline=True,
                                        labels=pair_labels, unmapped=unmapped)
    g_v2 = gap_map_from_quarters(h_v2)
    g_old = gap_map_from_quarters(h_old)
    old_pairs = {(k, q) for k, qs in g_old.items() for q in qs}
    v2_pairs = {(k, q) for k, qs in g_v2.items() for q in qs}

    missing_all = read_csv(missing_path)
    m_info = {}
    for r in missing_all:
        ci = r.get("company_isin")
        if ci and r.get("company_name"):
            m_info.setdefault(ci, (r.get("company_name", ""), ci, r.get("symbol", "")))

    # company metadata lookup for names/ISIN/symbol: never guess a company from
    # symbol/scrip alone; unresolved rows stay empty.
    def info_for(k):
        if k in names:
            return names[k]
        if k in m_info:
            return m_info[k]
        if ":" in k:
            ex, sym = k.split(":", 1)
            return "", "", sym
        if k in names_old:
            return names_old[k]
        c = by_isin.get(k)
        if c:
            return c.get("company_name", ""), k, c.get("nse_symbol", "")
        return "", "", ""

    # missing rows and ledger snapshot
    missing = [r for r in missing_all if r.get("fetch") == "yes"]
    m_by_key = {r["key"]: r for r in missing}
    c = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(ledger_path).replace("\\", "/"), uri=True, timeout=60)
    c.row_factory = sqlite3.Row
    ledger = {r["key"]: dict(r) for r in c.execute("SELECT * FROM ledger")}
    c.close()

    # Normalize every missing row's quarter with the catalogue calendar function
    # (same company calendar as v2; Mar default for companies not in the catalogue).
    def missing_quarter(r):
        ci = r.get("company_isin")
        M = calendar_map.get(ci, 3) if ci else 3
        ftype = dm.filing_type(r.get("title", ""))
        try:
            q, _, _ = dm.quarter_fields(r.get("title", ""), r.get("known_at", ""), ftype, M)
        except Exception:
            return r.get("quarter", "")
        return q

    for r in missing_all:
        r["_quarter"] = missing_quarter(r)

    # map each missing fetchable row to its gap pair (company_isin, quarter index)
    pair_rows = collections.defaultdict(list)
    for r in missing:
        ci, q = r.get("company_isin"), r.get("_quarter")
        if not ci:
            unmapped.append({"source": "missing", "key": r.get("key", ""),
                             "company": r.get("symbol", ""), "quarter": q or "",
                             "reason": "missing_company_isin"})
            continue
        if not q or not dc.valid_quarter(q):
            unmapped.append({"source": "missing", "key": r.get("key", ""), "company": ci,
                             "quarter": q or "", "reason": "missing_or_unclear_quarter"})
            continue
        pair = (ci, dc.quarter_index(q))
        pair_rows[pair].append(r)
        pair_labels.setdefault(pair, q)

    fetched_uploaded = collections.Counter()
    fetched_same_as = collections.Counter()
    fetched_uploaded_pairs = set()
    fetched_same_pairs = set()
    uploaded_rows = 0
    same_as_rows = 0
    for key, lr in ledger.items():
        mr = m_by_key.get(key)
        if not mr:
            continue
        if lr.get("result") not in ("uploaded", "same_as") or lr.get("slide_like") != "yes":
            continue
        ci, q = mr.get("company_isin"), mr.get("_quarter")
        if not ci or not q or not dc.valid_quarter(q):
            continue
        pair = (ci, dc.quarter_index(q))
        if lr["result"] == "uploaded":
            fetched_uploaded[pair] += 1
            fetched_uploaded_pairs.add(pair)
            uploaded_rows += 1
        else:
            fetched_same_as[pair] += 1
            fetched_same_pairs.add(pair)
            same_as_rows += 1

    # every held/gap/fetched/missing pair is a coverage row; nothing vanishes silently
    rows_by_pair = {}
    all_pairs = set()
    for r in v2_rows:
        if r.get("kind") == "not_presentation" or not r.get("quarter") or not dc.valid_quarter(r["quarter"]):
            continue
        all_pairs.add((company_key(r), dc.quarter_index(r["quarter"])))
    all_pairs |= old_pairs | v2_pairs | set(pair_rows.keys()) | set(fetched_uploaded.keys()) | set(fetched_same_as.keys())

    for pair in all_pairs:
        k, qi = pair
        held_n = counts_v2.get(pair, 0)
        up_n = fetched_uploaded.get(pair, 0)
        same_n = fetched_same_as.get(pair, 0)
        fetched_n = up_n + same_n
        candidates = pair_rows.get(pair, [])
        pending_n = 0
        skipped_n = 0
        nonslide_n = 0
        failed_n = 0
        for mr in candidates:
            lr = ledger.get(mr["key"])
            res = lr.get("result") if lr else None
            if res is None or res in PENDING_RESULTS:
                pending_n += 1
            elif res == "skipped_title":
                skipped_n += 1
            elif res == "uploaded" and lr.get("slide_like") != "yes":
                nonslide_n += 1
            elif res == "same_as" and lr.get("slide_like") != "yes":
                nonslide_n += 1
            elif res in ("invalid_pdf", "http_404", "http_410", "drive_conflict", "verify_failed"):
                failed_n += 1
            # other uploaded/same_as slide rows are counted in fetched_n
        if held_n > 0:
            status = "held"
        elif fetched_n > 0:
            status = "fetched"
        elif pending_n > 0:
            status = "still_missing"
        else:
            status = "no_presentation_found"
        notes = []
        if pair in old_pairs:
            notes.append("old_2099")
        if pair in v2_pairs:
            notes.append("v2_gap")
        if fetched_n > 0 and held_n > 0:
            notes.append("also_fetched")
        if pending_n == 0 and fetched_n == 0 and held_n == 0:
            if skipped_n:
                notes.append("all_skipped_title")
            elif nonslide_n:
                notes.append("non_slide_only")
            elif failed_n:
                notes.append("fetch_failed")
            elif not candidates:
                notes.append("no_filing")
        nm, cisin, sym = info_for(k)
        qlabel_here = pair_labels.get(pair) or label_from_index(qi, calendar_map.get(k, 3))
        row = {
            "company_key": k, "company_isin": cisin or (k if k.startswith("INE") else ""),
            "company_name": nm, "symbol": sym,
            "quarter": qlabel_here, "quarter_index": qi, "status": status,
            "held": 1 if held_n > 0 else 0, "fetched": 1 if fetched_n > 0 else 0,
            "still_missing": 1 if status == "still_missing" else 0,
            "no_presentation_found": 1 if status == "no_presentation_found" else 0,
            "held_rows": held_n, "fetched_rows": fetched_n,
            "fetched_uploaded": up_n, "fetched_same_as": same_n,
            "fetchable_rows": len(candidates), "pending_rows": pending_n,
            "skipped_title_rows": skipped_n, "non_slide_rows": nonslide_n,
            "old_2099_gap": 1 if pair in old_pairs else 0,
            "v2_gap": 1 if pair in v2_pairs else 0,
            "notes": ";".join(notes),
        }
        rows_by_pair[pair] = row

    out_rows = sorted(rows_by_pair.values(),
                      key=lambda r: (r["company_name"].lower(), r["quarter_index"], r["company_key"]))
    parent = os.path.dirname(os.path.abspath(out_csv))
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(out_csv, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS)
        w.writeheader()
        w.writerows(out_rows)
    unmapped_path = out_csv + ".unmapped.csv"
    with open(unmapped_path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["source", "key", "company", "quarter", "reason"])
        w.writeheader()
        w.writerows(unmapped)

    def summarize_set(pairs):
        c = collections.Counter(rows_by_pair[p]["status"] for p in pairs if p in rows_by_pair)
        return c

    stats = {
        "rows": len(out_rows), "companies": len({r["company_key"] for r in out_rows}),
        "status": dict(collections.Counter(r["status"] for r in out_rows)),
        "rows_in": len(out_rows) + len(unmapped), "rows_out": len(out_rows),
        "unmapped_rows": len(unmapped), "unmapped_path": unmapped_path,
        "old_total": len(old_pairs), "old_status": dict(summarize_set(old_pairs)),
        "v2_total": len(v2_pairs), "v2_status": dict(summarize_set(v2_pairs)),
        "fetched_uploaded_rows": uploaded_rows, "fetched_uploaded_pairs": len(fetched_uploaded_pairs),
        "fetched_same_as_rows": same_as_rows, "fetched_same_pairs": len(fetched_same_pairs),
    }

    def line_set(label, total, st):
        filled = st.get("held", 0) + st.get("fetched", 0)
        return ("%s: %d total; filled=%d (held=%d, fetched=%d), still_missing=%d, "
                "no_presentation_found=%d" % (
                    label, total, filled, st.get("held", 0), st.get("fetched", 0),
                    st.get("still_missing", 0), st.get("no_presentation_found", 0)))

    summary = [
        "Company-quarter coverage snapshot %s" % datetime.datetime.now().isoformat(timespec="seconds"),
        "rows=%d companies=%d; table status: %s" % (
            stats["rows"], stats["companies"],
            ", ".join("%s=%d" % kv for kv in sorted(stats["status"].items()))),
        line_set("Original 2,099 gaps (baseline catalogue)", len(old_pairs), stats["old_status"]),
        line_set("Current v2-catalogue gaps", len(v2_pairs), stats["v2_status"]),
        "Fetched slide rows used: uploaded=%d (%d company-quarters), same_as=%d (%d company-quarters)" % (
            uploaded_rows, len(fetched_uploaded_pairs), same_as_rows, len(fetched_same_pairs)),
        "Rows reconciled: rows_in=%d = rows_out=%d + unmapped=%d (%s)" % (
            stats["rows_in"], stats["rows_out"], stats["unmapped_rows"], unmapped_path),
        "Status definitions: held=current v2 catalogue has a presentation; fetched=no held row but ledger "
        "uploaded/same_as slide row for that company-quarter; still_missing=no held/fetched and at least "
        "one fetchable ledger row still pending; no_presentation_found=no held/fetched and no pending "
        "filing (no filing in queue, all titles skipped, non-slide only, or failed).",
        "CSV: %s" % out_csv,
    ]
    if summary_path:
        with open(summary_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(summary) + "\n")
    return out_rows, summary, stats


def main(argv=None):
    w = r"C:\RE\Western"
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--catalogue", default=os.path.join(w, r"out\deck_catalogue_v2.csv"))
    ap.add_argument("--baseline-catalogue", default=os.path.join(w, r"out\deck_catalogue.csv"))
    ap.add_argument("--missing", default=os.path.join(w, r"out\missing_presentations.csv"))
    ap.add_argument("--ledger", default=os.path.join(w, r"out\fetch_missing\ledger.db"))
    ap.add_argument("--companies", default=os.path.join(w, r"inputs\companies.csv"))
    ap.add_argument("--out", default=os.path.join(w, r"out\company_quarter_coverage.csv"))
    ap.add_argument("--summary-out", default=os.path.join(w, r"out\company_quarter_coverage_summary.txt"))
    args = ap.parse_args(argv)
    rows, summary, stats = coverage(
        args.catalogue, args.baseline_catalogue, args.missing, args.ledger, args.companies,
        args.out, args.summary_out)
    for line in summary:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
