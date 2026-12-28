#!/usr/bin/env python3
"""Which held-list presentations we do not hold: twins, gaps, fetch order.

Usage:
  python -I -B reality_engine/scripts/deck_missing.py \
      inputs/filings_without_file.json inputs/list_msi.json inputs/list_hp.json \
      inputs/companies.csv out/missing_presentations.csv
"""
import argparse
import collections
import csv
import datetime
import html
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

try:
    from reality_engine.scripts import deck_catalogue as dc
except ImportError:  # direct script execution with -I
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_catalogue as dc

FIELDS = [
    "key", "exchange", "symbol", "isin", "company_id", "company_isin", "company_name", "sector",
    "link_basis", "open_reason", "known_at", "title", "status", "twin_ref", "twin_group", "keep",
    "fetch", "fetch_order", "fills_gap", "quarter", "quarter_source", "quarter_certain", "url",
]
LINK_FIELDS = [
    "src", "row_id", "exchange", "symbol", "known_at", "name_filed", "filed_isin",
    "linked_company_id", "linked_isin", "company_name", "link_basis", "open_reason",
]
FILING_TEXT = re.compile(
    r"^(?:announcement\s+under\s+regulation|disclosure\s+under|pursuant\s+to|sub:|subject:|dear\s+sir|"
    r"we\s+|please\s+|this\s+is|in\s+continuation|in\s+furtherance|with\s+reference|kindly|enclosed|"
    r"attached|the\s+company|company\s+has|in\s+compliance|the\s+presentation|presentation\b)", re.I)
PRES_RE = re.compile(r"presentation|\bppt\b|\bdeck\b|\bslides?\b", re.I)
MEDIA_RE = re.compile(r"\bpress\s*(?:&|and)\s*media\s+release\b|\bmedia\s+release\b", re.I)


def clean(s):
    return dc.clean(s)


def is_filing_text(name):
    n = clean(name)
    if not n or len(n) > 120:
        return True
    return bool(FILING_TEXT.match(n))


def name_ok(sym, name):
    n = clean(name)
    if not n or len(n) < 3:
        return False
    if sym and n.upper() == str(sym).strip().upper():
        return False
    if is_filing_text(n):
        return False
    if re.match(r"announcement under regulation|disclosure under|pursuant to|investor presentation|earnings presentation", n.lower()):
        return False
    return True


def nkey(s):
    s = clean(s).lower().replace("&", "and")
    s = re.sub(r"[^a-z0-9]", "", s)
    return re.sub(r"(limited|ltd|private|pvt)$", "", s)


def master_name_real(r):
    n = clean(r.get("company_name"))
    if not n or len(n) < 3:
        return False
    if r.get("nse_symbol") and n.upper() == str(r["nse_symbol"]).strip().upper():
        return False
    # ticker slugs such as DFMFOODS / AARVEEDEN are all-caps with no space
    if " " not in n and not any(c.islower() for c in n):
        return False
    return True


def filing_type(title):
    """Status-level title test: presentation-like, not a presentation, or unclear."""
    if dc.classify_kind(title) == "not_presentation":
        return "not_presentation"
    full = clean(title)
    b = dc.body(title)
    if MEDIA_RE.search(b) and not PRES_RE.search(b):
        return "not_presentation"
    if PRES_RE.search(full):
        return "presentation"
    return "unclear"


def quarter_fields(title, date_str, ftype, M=3, cal_doubt=False):
    """Use deck_catalogue's shared calendar-aware quarter function everywhere.

    The missing-queue title class keeps its historical filing-type rule
    (presentation-like rows get a filing-date band) while Dec-year companies use
    the catalogue's M=12 calendar labels.
    """
    if ftype == "not_presentation":
        kind = "not_presentation"
    elif ftype == "presentation":
        kind = "results_presentation"
    else:
        kind = "unclear"
    q, qsrc, certain = dc.quarter_for_title(title, date_str, kind, M, cal_doubt)
    if ftype == "unclear" and qsrc == "filing_date":
        return "", "unclear", "no"
    return q or "", qsrc or "unclear", certain


def load_inputs(missing_path, msi_path, hp_path, companies_path):
    companies = dc.load_companies(companies_path)
    raw_decks = dc.load_decks([msi_path, hp_path])
    held_rows = dc.build_rows(raw_decks, companies)
    with open(missing_path, encoding="utf-8") as f:
        miss = json.load(f)
    return companies, raw_decks, held_rows, miss


def link_companies(companies, raw_decks, held_rows, miss):
    """Build company ids by ISIN, symbol+name agreement and proven earlier symbols."""
    master_real = [r for r in companies if r.get("isin") and not r["isin"].startswith("INE_AUTO")]
    master_by_isin = {r["isin"]: r for r in master_real}
    master_by_sym = collections.defaultdict(list)
    master_by_name = collections.defaultdict(list)
    for r in master_real:
        s = (r.get("nse_symbol") or "").upper()
        if s:
            master_by_sym[s].append(r)
        if master_name_real(r):
            master_by_name[nkey(r["company_name"])].append(r)
    cid_info = {
        r["isin"]: {"cid": r["isin"], "isin": r["isin"], "name": r["company_name"],
                    "sector": r.get("sector", ""), "in_master": True}
        for r in master_real
    }

    records = []
    for j, (d, r) in enumerate(zip(raw_decks, held_rows)):
        raw_company = clean(d.get("company"))
        name = raw_company if d.get("exchange") == "NSE" and name_ok(d.get("symbol"), raw_company) else clean(r["company_name"])
        if not name_ok(d.get("symbol"), name):
            name = clean(d.get("symbol") or name)
        records.append({
            "src": "held", "idx": j, "exchange": d.get("exchange", ""),
            "symbol": (d.get("symbol") or "").upper(), "name": name,
            "filed_isin": (d.get("isin") or "").strip(),
            "canonical_isin": "" if (r.get("isin") or "").startswith("INE_AUTO") else (r.get("isin") or ""),
            "date": str(d.get("known_at"))[:10], "title": clean(d.get("title")),
            "rec": r, "row_id": d.get("sha256") or d.get("key", ""),
        })
    for i, x in enumerate(miss):
        records.append({
            "src": "missing", "idx": i, "exchange": x.get("exchange", ""),
            "symbol": (x.get("symbol") or "").upper(), "name": clean(x.get("company")),
            "filed_isin": (x.get("isin") or "").strip(), "canonical_isin": "",
            "date": str(x.get("known_at"))[:10], "title": clean(x.get("title")),
            "rec": x, "row_id": x.get("key", ""),
        })

    def actual_name(rec):
        nm = rec["name"]
        return nm if name_ok(rec["symbol"], nm) else ""

    # raw old ISIN -> records; held catalogue resolution gives raw old ISIN -> canonical master
    raw_to_cid = {}
    raw_groups = collections.defaultdict(list)
    for rec in records:
        isins = {rec["filed_isin"], rec["canonical_isin"]}
        for isin in isins:
            if isin and isin not in master_by_isin:
                raw_groups[isin].append(rec)
        if rec["src"] == "held" and rec["canonical_isin"] in master_by_isin and rec["filed_isin"] and rec["filed_isin"] != rec["canonical_isin"]:
            raw_to_cid[rec["filed_isin"]] = rec["canonical_isin"]
    raw_basis = {}

    # dates by (sym, name_key) and name_key for chronological earlier-symbol proof
    dated_sym_name = collections.defaultdict(list)
    for rec in records:
        nm = actual_name(rec)
        if nm:
            dated_sym_name[(rec["symbol"], nkey(nm))].append(rec["date"])
            dated_sym_name[(None, nkey(nm))].append(rec["date"])

    for isin, recs in raw_groups.items():
        if isin in raw_to_cid:
            raw_basis[isin] = "held_old_isin_map"
            continue
        pairs = collections.Counter()
        names = collections.Counter()
        for rec in recs:
            nm = actual_name(rec)
            if nm:
                pairs[(rec["symbol"], nkey(nm))] += 1
                names[nm] += 1
        # symbol AND name agree with a real master row
        cands = set()
        for sym, nk in pairs:
            for m in master_by_sym.get(sym, []):
                if master_name_real(m) and nkey(m["company_name"]) == nk:
                    cands.add(m["isin"])
        if len(cands) == 1:
            raw_to_cid[isin] = next(iter(cands))
            raw_basis[isin] = "old_isin_symbol_name_master"
            continue
        if len(cands) > 1:
            raw_to_cid[isin] = None
            raw_basis[isin] = "ambiguous_master_symbol_name"
            continue
        # earlier symbol proof: unique real master name, no same symbol, chronological old->new
        name_cids = set()
        for nm in names:
            name_cids |= {m["isin"] for m in master_by_name.get(nkey(nm), [])}
        if len(name_cids) == 1:
            cid = next(iter(name_cids))
            mr = master_by_isin[cid]
            msym = (mr.get("nse_symbol") or "").upper()
            group_syms = {rec["symbol"] for rec in recs if actual_name(rec)}
            nm = cid_info[cid]["name"]
            nk = nkey(nm)
            old_dates = [rec["date"] for rec in recs if actual_name(rec) and nkey(actual_name(rec)) == nk]
            new_dates = dated_sym_name.get((msym, nk), []) if msym and msym not in group_syms else []
            if old_dates and new_dates and max(old_dates) < min(new_dates):
                raw_to_cid[isin] = cid
                raw_basis[isin] = "earlier_symbol:%s->%s" % (min(group_syms), msym)
                continue
        # own company identity by its filed ISIN
        nm = names.most_common(1)[0][0] if names else ""
        if not nm:
            for rec in recs:
                mt = re.match(r"^(.{3,90}?)\s+-\s+\d{5,6}\s+-", rec["title"])
                if mt and name_ok(rec["symbol"], mt.group(1)):
                    nm = clean(mt.group(1))
                    break
        if not nm:
            for rec in recs:
                if name_ok(rec["symbol"], rec["name"]):
                    nm = clean(rec["name"])
                    break
        cid_info[isin] = {"cid": isin, "isin": isin, "name": nm, "sector": "", "in_master": False}
        raw_to_cid[isin] = isin
        raw_basis[isin] = "own_isin"

    # assign cids to ISIN-bearing records
    for rec in records:
        cid = None
        basis = ""
        isin = rec["canonical_isin"] or rec["filed_isin"]
        if rec["src"] == "held" and rec["canonical_isin"] in master_by_isin:
            cid, basis = rec["canonical_isin"], "master_isin"
        elif rec["filed_isin"] and rec["filed_isin"] in raw_to_cid and raw_to_cid[rec["filed_isin"]] is not None:
            cid, basis = raw_to_cid[rec["filed_isin"]], raw_basis.get(rec["filed_isin"], "old_isin")
        elif isin in master_by_isin:
            cid, basis = isin, "master_isin"
        elif isin in raw_to_cid and raw_to_cid[isin] is not None:
            cid, basis = raw_to_cid[isin], raw_basis.get(isin, "old_isin")
        elif isin and isin in raw_to_cid and raw_to_cid[isin] is None:
            rec["open_reason"] = "old ISIN has ambiguous master symbol/name match"
        rec["cid"] = cid
        rec["basis"] = basis if cid else ""
        if cid and cid_info[cid]["in_master"] and not master_name_real(master_by_isin[cid]):
            nm = actual_name(rec)
            if nm:
                # keep master identity but use the reported full name for display
                cid_info[cid]["display_name"] = nm

    # evidence indexes
    sn_idx = collections.defaultdict(set)
    name_idx = collections.defaultdict(lambda: collections.defaultdict(list))

    def add_ev(sym, name, cid, date):
        if not name_ok(sym, name):
            return
        nk = nkey(name)
        if not nk:
            return
        s = (sym or "").upper()
        sn_idx[(s, nk)].add(cid)
        name_idx[nk][cid].append((s, date))

    for r in master_real:
        if r.get("nse_symbol") and master_name_real(r):
            add_ev(r["nse_symbol"].upper(), r["company_name"], r["isin"], "0000-00-00")
    for rec in records:
        if rec.get("cid"):
            nm = actual_name(rec)
            cid = rec["cid"]
            if cid in master_by_isin:
                mr = master_by_isin[cid]
                if name_ok(rec["symbol"], nm) and master_name_real(mr) and nkey(nm) == nkey(mr["company_name"]):
                    add_ev(rec["symbol"], nm, cid, rec["date"])
            elif nm:
                add_ev(rec["symbol"], nm, cid, rec["date"])

    # resolve no-ISIN records (missing 301 + held 992 blank + 10 INE_AUTO placeholders)
    noisin = [r for r in records if not r.get("cid") and not r.get("open_reason")]
    clusters = collections.defaultdict(list)
    link_stats = collections.Counter()
    for rec in noisin:
        sym, nm = rec["symbol"], rec["name"]
        if not name_ok(sym, nm):
            rec["open_reason"] = "no company name (symbol or opaque filename only)"
            link_stats["open_no_name"] += 1
            continue
        nk = nkey(nm)
        cids = sn_idx.get((sym, nk), set())
        if len(cids) == 1:
            rec["cid"] = next(iter(cids))
            rec["basis"] = "symbol_name_match"
            link_stats["symbol_name_match"] += 1
            continue
        if len(cids) > 1:
            rec["open_reason"] = "symbol+name matches multiple companies"
            link_stats["open_ambiguous"] += 1
            continue
        conflicts = set()
        for m in master_by_sym.get(sym, []):
            if master_name_real(m) and nkey(m["company_name"]) != nk:
                conflicts.add(m["isin"])
        for (s2, nk2), c2 in sn_idx.items():
            if s2 == sym and nk2 != nk:
                conflicts |= (set(c2) - {None})
        if conflicts:
            rec["open_reason"] = "symbol conflicts with known company of another name"
            link_stats["open_conflict"] += 1
            continue
        cids_name = name_idx.get(nk, {})
        if len(cids_name) == 1:
            cid = next(iter(cids_name))
            earlier = [(sy, dt) for sy, dt in cids_name[cid] if sy and sy != sym and (dt == "0000-00-00" or dt <= rec["date"])]
            if earlier:
                rec["cid"] = cid
                rec["basis"] = "earlier_symbol:%s->%s" % (earlier[0][0], sym)
                link_stats["earlier_symbol"] += 1
                continue
        if len(cids_name) > 1:
            rec["open_reason"] = "name matches multiple companies, no symbol agreement"
            link_stats["open_ambiguous"] += 1
            continue
        clusters[(sym, nk)].append(rec)
    for (sym, nk), recs in clusters.items():
        cid = "NOISIN:%s:%s" % (sym, nk)
        nm = collections.Counter(r["name"] for r in recs).most_common(1)[0][0]
        cid_info[cid] = {"cid": cid, "isin": "", "name": nm, "sector": "", "in_master": False}
        for r in recs:
            r["cid"] = cid
            r["basis"] = "symbol_name_cluster"
        link_stats["symbol_name_cluster"] += len(recs)

    # display names for master cids that carry a ticker slug in companies.csv
    for cid, c in cid_info.items():
        if c["in_master"] and not master_name_real(master_by_isin[cid]) and c.get("display_name"):
            c["name"] = c["display_name"]
    for rec in records:
        rec["company_id"] = rec.get("cid") or ""
        info = cid_info.get(rec["company_id"], {}) if rec.get("company_id") else {}
        rec["company_isin"] = info.get("isin", "")
        # Unlinked rows keep the reported name only in name_filed; company is empty.
        rec["company_name"] = info.get("name", "") if info else ""
        rec["sector"] = info.get("sector", "")
        rec["link_basis"] = rec.get("basis", "")
        rec["open_reason"] = rec.get("open_reason", "")
    return cid_info, records, link_stats, raw_basis


def _calendar_plan_for(records, held_rows):
    """Catalogue calendar plan per company: held-row plan, plus plans detected
    from missing records for companies not present in the held catalogue."""
    plan = dc.detect_calendars(held_rows)
    held_keys = set(plan)
    extra_rows = []
    for rec in records:
        cid = rec.get("cid")
        if not cid:
            continue
        if cid in held_keys:
            continue
        if cid.startswith("NOISIN:"):
            hk = "NSE:%s" % rec.get("symbol", "")
            if hk in held_keys:
                continue
        extra_rows.append({
            "_company_key": cid,
            "_cal_ev": dc.calendar_evidence(rec.get("title", "")),
            "_date": datetime.date.fromisoformat(str(rec["date"])[:10]),
        })
    if extra_rows:
        for k, v in dc.detect_calendars(extra_rows).items():
            plan.setdefault(k, v)
    return plan


def assign_status_and_order(records, held_rows, cid_info):
    miss_recs = [r for r in records if r["src"] == "missing"]
    held_recs = [r for r in records if r["src"] == "held"]
    cal_plan = _calendar_plan_for(records, held_rows)
    for rec in miss_recs + held_recs:
        rec["ftype"] = filing_type(rec["title"])
        cid = rec.get("cid")
        plan_key = cid
        if cid and cid.startswith("NOISIN:"):
            hk = "NSE:%s" % rec.get("symbol", "")
            if hk in cal_plan:
                plan_key = hk
        pseudo = {
            "_cal_ev": dc.calendar_evidence(rec["title"]),
            "_date": datetime.date.fromisoformat(str(rec["date"])[:10]),
        }
        if cid and plan_key in cal_plan:
            M, cal_name, doubt = dc.calendar_for_row(cal_plan[plan_key], pseudo)
        else:
            M, cal_name, doubt = 3, "Mar", False
        rec["fiscal_calendar"] = cal_name
        rec["quarter"], rec["quarter_source"], rec["quarter_certain"] = quarter_fields(
            rec["title"], rec["date"], rec["ftype"], M, cal_doubt=doubt)
        if not rec.get("company_id"):
            rec["quarter_certain"] = "no"
    # held presentations by canonical ISIN
    held_by_isin = collections.defaultdict(list)
    for h in held_recs:
        if h["rec"]["kind"] == "not_presentation" or not h["company_isin"]:
            continue
        held_by_isin[h["company_isin"]].append(h)

    def day(rec):
        return datetime.date.fromisoformat(rec["date"])

    def quarter_conflict(a, b):
        return (a["quarter_certain"] == "yes" and b["quarter_certain"] == "yes"
                and a["quarter"] and b["quarter"] and a["quarter"] != b["quarter"])

    # held twins
    twin_n = 0
    for r in miss_recs:
        r["status"] = "missing" if r["ftype"] == "presentation" else r["ftype"]
        if r["ftype"] != "presentation":
            r["status"] = r["ftype"]
            continue
        cands = []
        if r["company_isin"]:
            for h in held_by_isin.get(r["company_isin"], []):
                if h["exchange"] == r["exchange"]:
                    continue
                dd = abs((day(h) - day(r)).days)
                if dd <= 3 and not quarter_conflict(r, h):
                    cands.append((dd, -dc.title_sim(r["title"], h["title"]), h["row_id"], h))
        if cands:
            cands.sort(key=lambda x: (x[0], x[1], x[2]))
            best = cands[0][3]
            r["status"] = "twin"
            r["twin_ref"] = best["row_id"]
            r["twin_group"] = ""
            r["keep"] = ""
            twin_n += 1
    # twin_missing connected components among remaining presentation-like rows
    remaining = [r for r in miss_recs if r["status"] == "missing"]
    parent = {r["idx"]: r["idx"] for r in remaining}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[rb] = ra

    by_isin = collections.defaultdict(list)
    for r in remaining:
        if r["company_isin"]:
            by_isin[r["company_isin"]].append(r)
    for ci, rs in by_isin.items():
        rs.sort(key=lambda x: (x["date"], x["row_id"]))
        for i in range(len(rs)):
            for j in range(i + 1, len(rs)):
                a, b = rs[i], rs[j]
                if a["exchange"] == b["exchange"]:
                    continue
                if abs((day(a) - day(b)).days) > 3:
                    continue
                if quarter_conflict(a, b):
                    continue
                union(a["idx"], b["idx"])
    comps = collections.defaultdict(list)
    for r in remaining:
        comps[find(r["idx"])].append(r)
    multi = [v for v in comps.values() if len(v) > 1]
    multi.sort(key=lambda v: (v[0]["company_isin"], min(r["date"] for r in v), min(r["row_id"] for r in v)))
    for gnum, members in enumerate(multi, 1):
        gid = "TM%05d" % gnum
        members.sort(key=lambda r: (0 if str(r["rec"].get("url") or "").startswith(("http://", "https://")) else 1,
                                    [-ord(c) for c in r["date"]], r["row_id"]))
        keep = members[0]
        for r in members:
            r["status"] = "twin_missing"
            r["twin_group"] = gid
            r["keep"] = "yes" if r is keep else "no"
            r["twin_ref"] = keep["row_id"] if r is not keep else ""
    for r in miss_recs:
        if r["status"] not in ("twin", "twin_missing", "missing", "not_presentation", "unclear"):
            r["status"] = "missing"
        r.setdefault("twin_ref", "")
        r.setdefault("twin_group", "")
        r.setdefault("keep", "")

    # held quarter series and missing company-quarters (exact prior catalogue rule)
    held_q = collections.defaultdict(set)
    held_keys = set()
    for r in held_rows:
        if r["kind"] == "not_presentation" or not r.get("quarter"):
            continue
        key = r["isin"] or ("%s:%s" % (r["exchange"], r["symbol"]))
        held_keys.add(key)
        if dc.valid_quarter(r["quarter"]):
            held_q[key].add(dc.quarter_index(r["quarter"]))
    gap_map = {}
    for key, qs in held_q.items():
        if len(qs) < 4:
            continue
        lo, hi = min(qs), max(qs)
        span = hi - lo + 1
        if span <= 0 or len(qs) / span < 0.5:
            continue
        gaps = {q for q in range(lo, hi + 1) if q not in qs}
        if gaps:
            gap_map[key] = gaps
    gap_total = sum(len(v) for v in gap_map.values())

    def held_key_for(r):
        cid = r.get("company_id")
        if not cid:
            return None
        if cid.startswith("NOISIN:"):
            return "NSE:%s" % r["symbol"]
        info = cid_info.get(cid, {})
        return info.get("isin") or None

    # fetchable rows and fetch_order
    for r in miss_recs:
        r["fetch"] = "no"
        r["fetch_order"] = ""
        r["fills_gap"] = "no"
        hk = held_key_for(r)
        r["_held_key"] = hk
        if r["status"] == "missing" or (r["status"] == "twin_missing" and r["keep"] == "yes"):
            r["fetch"] = "yes"
            if hk and r["quarter"] and dc.valid_quarter(r["quarter"]) and hk in gap_map:
                qi = dc.quarter_index(r["quarter"])
                if qi in gap_map[hk]:
                    r["fills_gap"] = "yes"
            if r["fills_gap"] == "yes":
                tier = 0
            elif not hk or hk not in held_keys:
                tier = 1
            else:
                tier = 2
            r["_tier"] = tier
    fetchable = [r for r in miss_recs if r["fetch"] == "yes"]
    fetchable.sort(key=lambda r: (r["_tier"], -datetime.datetime.fromisoformat(r["rec"]["known_at"]).timestamp(), r["row_id"]))
    for n, r in enumerate(fetchable, 1):
        r["fetch_order"] = n
    return miss_recs, gap_map, gap_total, held_keys


def write_missing_csv(rows, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({
                "key": r["rec"].get("key", ""), "exchange": r["exchange"], "symbol": r["symbol"],
                "isin": r["filed_isin"], "company_id": r["company_id"], "company_isin": r["company_isin"],
                "company_name": r["company_name"], "sector": r["sector"], "link_basis": r["link_basis"],
                "open_reason": r["open_reason"], "known_at": r["rec"].get("known_at", ""), "title": r["title"],
                "status": r["status"], "twin_ref": r["twin_ref"], "twin_group": r["twin_group"],
                "keep": r["keep"], "fetch": r["fetch"], "fetch_order": r["fetch_order"],
                "fills_gap": r["fills_gap"], "quarter": r["quarter"], "quarter_source": r["quarter_source"],
                "quarter_certain": r["quarter_certain"], "url": r["rec"].get("url", ""),
            })


def write_links_csv(records, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=LINK_FIELDS)
        w.writeheader()
        for r in records:
            if r["src"] == "held" and r["rec"].get("isin") and not str(r["rec"].get("isin")).startswith("INE_AUTO"):
                continue  # already had a real ISIN in the catalogue
            if r["src"] == "missing" and not r["open_reason"]:
                continue  # linked rows are in missing_presentations.csv
            w.writerow({
                "src": r["src"], "row_id": r["row_id"], "exchange": r["exchange"], "symbol": r["symbol"],
                "known_at": r["rec"].get("known_at", ""), "name_filed": r["name"],
                "filed_isin": r["filed_isin"], "linked_company_id": r["company_id"],
                "linked_isin": r["company_isin"], "company_name": r["company_name"],
                "link_basis": r["link_basis"], "open_reason": r["open_reason"],
            })


def download_target(url):
    if str(url).startswith(("http://", "https://")):
        return url
    if str(url).startswith("bse:"):
        return "https://www.bseindia.com/xml-data/corpfiling/AttachHis/" + url[4:]
    return ""


def browser_headers(url):
    host = "bseindia.com" if "bseindia.com" in url else "nseindia.com"
    referer = "https://www.bseindia.com/" if host == "bseindia.com" else "https://www.nseindia.com/"
    return {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,application/pdf,*/*;q=0.8",
        "Accept-Language": "en-IN,en;q=0.9",
        "Accept-Encoding": "identity",
        "Referer": referer,
        "Connection": "close",
    }


def fetch_try(rows, n, fetch_dir):
    """Try the top n status=missing addresses, one at a time, >=3s between starts."""
    os.makedirs(fetch_dir, exist_ok=True)
    targets = sorted([r for r in rows if r["status"] == "missing" and r["fetch_order"]],
                     key=lambda r: int(r["fetch_order"]))[:n]
    log = []
    last_start = None
    stopped = None
    for rank, r in enumerate(targets, 1):
        url = download_target(r["rec"].get("url", ""))
        if not url:
            log.append({"rank": rank, "key": r["rec"].get("key", ""), "url": r["rec"].get("url", ""),
                        "http": "", "bytes": 0, "file": "", "result": "no_download_url"})
            continue
        now = time.monotonic()
        if last_start is not None:
            wait = 3.0 - (now - last_start)
            if wait > 0:
                time.sleep(wait)
        last_start = time.monotonic()
        status = ""
        body = b""
        err = ""
        try:
            req = urllib.request.Request(url, headers=browser_headers(url))
            with urllib.request.urlopen(req, timeout=45) as resp:
                status = str(getattr(resp, "status", resp.getcode()))
                body = resp.read()
        except urllib.error.HTTPError as e:
            status = str(e.code)
            err = "HTTP %s %s" % (e.code, e.reason)
        except Exception as e:
            err = "%s: %s" % (type(e).__name__, e)
        fname = ""
        result = "error"
        if status == "200" and body:
            base = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(url.split("?")[0]))[:120] or "file.pdf"
            fname = os.path.join(fetch_dir, "%02d_%s" % (rank, base))
            if not fname.lower().endswith(".pdf") and body[:4] == b"%PDF":
                fname += ".pdf"
            with open(fname, "wb") as f:
                f.write(body)
            result = "saved_pdf" if body[:4] == b"%PDF" else "saved_non_pdf"
        elif status in ("403", "429"):
            result = "refused_%s" % status
            stopped = (rank, url, status, err)
        else:
            result = err or ("HTTP %s" % status if status else "error")
        log.append({"rank": rank, "key": r["rec"].get("key", ""), "url": url, "http": status,
                    "bytes": len(body), "file": fname, "result": result})
        if stopped:
            break
    with open(os.path.join(fetch_dir, "fetch_try_log.csv"), "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["rank", "key", "url", "http", "bytes", "file", "result"])
        w.writeheader()
        w.writerows(log)
    return log, stopped


def main(argv=None):
    ap = argparse.ArgumentParser(description="Classify filings we do not hold and build fetch order.")
    ap.add_argument("missing_json")
    ap.add_argument("list_msi")
    ap.add_argument("list_hp")
    ap.add_argument("companies")
    ap.add_argument("out_csv")
    ap.add_argument("--links-out", default=None)
    ap.add_argument("--fetch-try", type=int, default=0)
    ap.add_argument("--fetch-dir", default=None)
    args = ap.parse_args(argv)
    companies, raw_decks, held_rows, miss = load_inputs(args.missing_json, args.list_msi, args.list_hp, args.companies)
    cid_info, records, link_stats, raw_basis = link_companies(companies, raw_decks, held_rows, miss)
    miss_recs, gap_map, gap_total, held_keys = assign_status_and_order(records, held_rows, cid_info)
    write_missing_csv(miss_recs, args.out_csv)
    if args.links_out:
        write_links_csv(records, args.links_out)

    # summaries
    held_recs = [r for r in records if r["src"] == "held"]
    held_blank = [r for r in held_recs if not r["rec"].get("isin") or str(r["rec"].get("isin")).startswith("INE_AUTO")]
    hb = collections.Counter("linked:" + r["link_basis"].split(":")[0] if r["company_id"] else "open:" + r["open_reason"] for r in held_blank)
    miss_link = collections.Counter()
    for r in miss_recs:
        if r["company_id"]:
            info = cid_info.get(r["company_id"], {})
            if info.get("in_master"):
                miss_link["linked_master"] += 1
            elif r["company_id"].startswith("NOISIN:"):
                miss_link["linked_no_isin_cluster"] += 1
            else:
                miss_link["linked_own_isin"] += 1
        else:
            miss_link["open"] += 1
    print("missing_rows=%d" % len(miss_recs))
    print("held_without_isin=%d %s" % (len(held_blank), dict(hb)))
    print("missing_links=%s" % dict(miss_link))
    print("raw_old_isin_basis=%s" % dict(collections.Counter(v.split(":")[0] if v else "ambiguous" for v in raw_basis.values())))
    print("status=%s" % dict(collections.Counter(r["status"] for r in miss_recs)))
    tm_groups = {r["twin_group"] for r in miss_recs if r["status"] == "twin_missing"}
    print("twin_missing_groups=%d kept=%d" % (len(tm_groups), sum(1 for r in miss_recs if r["status"] == "twin_missing" and r["keep"] == "yes")))
    print("fetchable=%d of_which_status_missing=%d" % (
        sum(1 for r in miss_recs if r["fetch"] == "yes"),
        sum(1 for r in miss_recs if r["fetch"] == "yes" and r["status"] == "missing")))
    print("year," + ",".join(["rows", "twin", "twin_missing", "missing", "not_presentation", "unclear"]))
    years = sorted({r["date"][:4] for r in miss_recs})
    for y in years:
        rs = [r for r in miss_recs if r["date"][:4] == y]
        c = collections.Counter(r["status"] for r in rs)
        print("%s,%d,%d,%d,%d,%d,%d" % (y, len(rs), c["twin"], c["twin_missing"], c["missing"], c["not_presentation"], c["unclear"]))
    filled_missing = {(r["_held_key"], dc.quarter_index(r["quarter"])) for r in miss_recs
                      if r["fetch"] == "yes" and r["status"] == "missing" and r["fills_gap"] == "yes"}
    filled_tm = {(r["_held_key"], dc.quarter_index(r["quarter"])) for r in miss_recs
                 if r["fetch"] == "yes" and r["status"] == "twin_missing" and r["fills_gap"] == "yes"}
    filled = filled_missing | filled_tm
    print("held_missing_quarters=%d gaps_filled_by_fetch=%d (status_missing=%d, twin_missing_keep=%d)" % (
        gap_total, len(filled), len(filled_missing), len(filled_tm)))
    top = sorted([r for r in miss_recs if r["status"] == "missing" and r["fetch_order"]], key=lambda r: int(r["fetch_order"]))[:5]
    for r in top:
        print("top_missing %s %s %s %s" % (r["fetch_order"], r["date"], r["exchange"], r["rec"].get("url", "")[:100]))
    if args.fetch_try:
        fetch_dir = args.fetch_dir or os.path.join(os.path.dirname(os.path.abspath(args.out_csv)), "fetch_try")
        log, stopped = fetch_try(miss_recs, args.fetch_try, fetch_dir)
        saved = [x for x in log if x["result"] in ("saved_pdf", "saved_non_pdf")]
        print("fetch_try attempted=%d saved=%d pdf=%d stopped=%s" % (
            len(log), len(saved), sum(1 for x in saved if x["result"] == "saved_pdf"), stopped))
        for x in log:
            print("fetch %02d http=%s bytes=%d %s %s" % (x["rank"], x["http"], x["bytes"], x["result"], x["url"][:100]))
    return 0


if __name__ == "__main__":
    sys.exit(main())
