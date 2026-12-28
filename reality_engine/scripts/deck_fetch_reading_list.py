#!/usr/bin/env python3
"""Turn uploaded fetch-ledger rows into runner-format reading-list rows.

Rerunnable: existing rows in the output list are kept; each run appends only new
eligible keys/sha256 values.  Excludes same_as, non-slide files, exact shas and
duplicate groups already on either laptop list, in the trial, in held2/held3 or
in the exam set. Revised presentations are kept alongside their held originals
with replaces set; plain duplicates keep one keeper (newest date first).
"""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import os
import re
import sqlite3
import sys

try:
    from reality_engine.scripts import deck_catalogue as dc
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_catalogue as dc

DEFAULT_WESTERN = r"C:\RE\Western"
DEFAULT_DECK_FULL = r"C:\RE\deck_full"
DEFAULT_EXAM = r"C:\RE\deck_exam"
DEFAULT_HELD2 = r"C:\RE\deck_held2"
DEFAULT_HELD3 = r"C:\RE\deck_held3"
EXPECTED_MINIMUMS = {"exam": 227, "held2": 32, "held3": 32}
SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
RUNNER_KEYS = ["key", "exchange", "source_id", "symbol", "scrip", "isin", "isin_source",
               "company", "known_at", "title", "url", "sha256", "drive", "size", "filings",
               "replaces"]


class ExclusionError(ValueError):
    pass


def _read_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _read_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def _path_category(path):
    p = str(path or "").replace("\\", "/").lower()
    for token, cat in (("deck_exam", "exam"), ("deck_held2", "held2"), ("deck_held3", "held3"),
                       ("trial", "trial")):
        if token in p:
            return cat
    return ""


def _validate_file(path, label):
    if not path or not str(path).strip():
        raise ExclusionError("%s exclusion path is empty" % label)
    if not os.path.isfile(path):
        raise ExclusionError("%s exclusion file missing: %s" % (label, path))
    if os.path.getsize(path) == 0:
        raise ExclusionError("%s exclusion file is empty: %s" % (label, path))


def collect_exclusions(list_paths, sha_json_paths, sha_object_json_paths, catalog_paths,
                       expected_minimums=None):
    """Validate every configured exclusion file and collect excluded/protected shas+groups."""
    expected = EXPECTED_MINIMUMS if expected_minimums is None else expected_minimums
    excluded = set()
    protected = set()
    sha_groups = collections.defaultdict(set)
    cat_shas = collections.defaultdict(set)

    def add_sha(sha, path, protect):
        if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
            raise ExclusionError("exclusion file has invalid sha256 (need 64 hex digits): %s" % path)
        sha = sha.lower()
        excluded.add(sha)
        if protect:
            protected.add(sha)
        cat = _path_category(path)
        if cat in ("exam", "held2", "held3"):
            cat_shas[cat].add(sha)
        return sha

    for p in list_paths:
        _validate_file(p, "list")
        try:
            obj = _read_json(p)
        except Exception as e:
            raise ExclusionError("exclusion list unreadable: %s (%s)" % (p, e))
        if not isinstance(obj, dict) or not isinstance(obj.get("decks"), list):
            raise ExclusionError("exclusion list malformed (needs decks list): %s" % p)
        if not obj["decks"]:
            raise ExclusionError("exclusion list has no rows: %s" % p)
        protect = _path_category(p) in ("exam", "held2", "held3")
        for d in obj["decks"]:
            if not isinstance(d, dict) or not d.get("sha256"):
                raise ExclusionError("exclusion list row has no sha256: %s" % p)
            add_sha(d["sha256"], p, protect)

    for p in sha_json_paths:
        _validate_file(p, "sha-json")
        try:
            obj = _read_json(p)
        except Exception as e:
            raise ExclusionError("exclusion sha file unreadable: %s (%s)" % (p, e))
        if not isinstance(obj, list) or not obj:
            raise ExclusionError("exclusion sha file has no rows: %s" % p)
        protect = _path_category(p) in ("exam", "held2", "held3")
        for s in obj:
            add_sha(s, p, protect)

    for p in sha_object_json_paths:
        _validate_file(p, "trial-json")
        try:
            obj = _read_json(p)
        except Exception as e:
            raise ExclusionError("exclusion trial file unreadable: %s (%s)" % (p, e))
        if isinstance(obj, dict):
            obj = obj.get("decks")
        if not isinstance(obj, list) or not obj:
            raise ExclusionError("exclusion trial file has no rows: %s" % p)
        for d in obj:
            if not isinstance(d, dict) or not d.get("sha256"):
                raise ExclusionError("exclusion trial row has no sha256: %s" % p)
            add_sha(d["sha256"], p, True)

    for p in catalog_paths:
        _validate_file(p, "catalogue")
        rows = _read_csv(p)
        if not rows:
            raise ExclusionError("exclusion catalogue has no rows: %s" % p)
        protect = _path_category(p) == "trial"
        for r in rows:
            if not r.get("sha256"):
                raise ExclusionError("exclusion catalogue row has no sha256: %s" % p)
            norm = add_sha(r["sha256"], p, protect)
            if r.get("group"):
                sha_groups[norm].add(r["group"])

    excluded_groups = set()
    for s in excluded:
        excluded_groups.update(sha_groups.get(s, ()))
    protected_groups = set()
    for s in protected:
        protected_groups.update(sha_groups.get(s, ()))
    for cat, minimum in expected.items():
        got = len(cat_shas.get(cat, set()))
        if got < int(minimum):
            raise ExclusionError("exclusion set %s has %d shas, expected at least %d" %
                                 (cat, got, int(minimum)))
    return excluded, excluded_groups, sha_groups, protected, protected_groups


def load_context_decks(catalog_paths, companies):
    """Reconstruct deck records for catalogue rows so duplicate rules run on them."""
    by_isin = {c["isin"]: c for c in companies if c.get("isin")}
    seen = set()
    decks = []
    for p in catalog_paths:
        if not p or not os.path.exists(p):
            continue
        for r in _read_csv(p):
            sha = (r.get("sha256") or "").strip().lower()
            if not sha or sha in seen:
                continue
            seen.add(sha)
            master = by_isin.get(r.get("isin") or "") or {}
            decks.append({
                "sha256": sha, "key": "CAT:" + sha[:16],
                "exchange": r.get("exchange", ""), "symbol": r.get("symbol", ""),
                "scrip": master.get("bse_code") or None,
                "isin": r.get("isin") or None, "isin_source": None,
                "company": r.get("company_name", ""), "known_at": r.get("known_at", ""),
                "title": r.get("title", ""), "url": "",
                "_orig_group": r.get("group", ""),
            })
    return decks


def load_companies(path):
    return _read_csv(path)


def relative_drive(path):
    p = str(path or "").replace("\\", "/")
    for pref in ("gdrive_neo:InfoDiffusion_archive/", "gdrive:InfoDiffusion_archive/",
                 "InfoDiffusion_archive/"):
        if p.startswith(pref):
            return p[len(pref):]
    return p.lstrip("/")


def make_runner_row(raw, miss, ledger_row):
    """Build exactly the runner's deck-list format from the original filing."""
    isin = (miss.get("company_isin") or raw.get("isin") or None)
    raw_isin = raw.get("isin") or None
    isin_source = raw.get("isin_source")
    if isin and isin != raw_isin:
        isin_source = "master_companies"
    url = raw.get("url") or ""
    return {
        "key": raw.get("key") or ledger_row["key"],
        "exchange": raw.get("exchange") or ledger_row.get("exchange"),
        "source_id": raw.get("source_id"),
        "symbol": raw.get("symbol"),
        "scrip": raw.get("scrip"),
        "isin": isin,
        "isin_source": isin_source,
        "company": raw.get("company"),
        "known_at": raw.get("known_at") or ledger_row.get("known_at"),
        "title": raw.get("title") or ledger_row.get("title"),
        "url": url,
        "sha256": ledger_row["sha256"],
        "drive": relative_drive(ledger_row.get("drive_path")),
        "size": int(ledger_row.get("bytes") or 0),
        "filings": [{"key": raw.get("key") or ledger_row["key"],
                     "exchange": raw.get("exchange") or ledger_row.get("exchange"),
                     "url": url, "known_at": raw.get("known_at") or ledger_row.get("known_at")}],
        "replaces": "",
    }


def _read_existing(out_path):
    if not out_path or not os.path.exists(out_path):
        return None
    try:
        obj = _read_json(out_path)
        if isinstance(obj, dict) and isinstance(obj.get("decks"), list):
            return obj
    except Exception:
        return None
    return None


def _rank_for_keeper(row, ledger_by_key, miss_by_key):
    """Prefer a gap-filler, then newer filing date, then more pages, then key."""
    kr = ledger_by_key.get(row["key"], {})
    mr = miss_by_key.get(row["key"], {})
    try:
        ts = datetime.datetime.fromisoformat(str(row.get("known_at") or "")[:19]).timestamp()
    except Exception:
        ts = 0.0
    return (0 if mr.get("fills_gap") == "yes" else 1,
            -ts, -int(kr.get("pages") or 0), row["key"])


def build_reading_list(ledger_path, missing_path, filings_path, companies_path,
                       catalogue_paths, list_paths, sha_json_paths, sha_object_json_paths,
                       out_path, base_list_path=None, expected_minimums=None):
    # Validate every exclusion source before touching the output file.
    excluded, excluded_groups, sha_groups, protected_shas, protected_groups = collect_exclusions(
        list_paths, sha_json_paths, sha_object_json_paths, catalogue_paths, expected_minimums)
    companies = load_companies(companies_path)
    master = {c["isin"]: c for c in companies if c.get("isin")}
    raw_by_key = {r["key"]: r for r in _read_json(filings_path)}
    miss_by_key = {r["key"]: r for r in _read_csv(missing_path)}

    c = sqlite3.connect("file:%s?mode=ro" % os.path.abspath(ledger_path).replace("\\", "/"), uri=True, timeout=60)
    c.row_factory = sqlite3.Row
    ledger_all = [dict(r) for r in c.execute("SELECT * FROM ledger")]
    c.close()
    ledger_by_key = {r["key"]: r for r in ledger_all}
    uploaded = [r for r in ledger_all if r.get("result") == "uploaded"]
    skipped = collections.Counter()

    existing_obj = _read_existing(out_path)
    existing_decks = existing_obj["decks"] if existing_obj else []
    existing_keys = {d.get("key") for d in existing_decks}
    existing_shas = {d.get("sha256") for d in existing_decks}
    if not existing_decks:
        for r in ledger_all:
            if r.get("result") == "same_as":
                skipped["same_as"] += 1

    # Build candidate runner rows and mark obvious skips; keep all uploaded slide-like
    # non-excluded rows as potential fetched members for duplicate/revision grouping.
    fetched_entries = []
    for r in uploaded:
        key, sha = r["key"], r.get("sha256")
        raw = raw_by_key.get(key)
        miss = miss_by_key.get(key)
        if not raw or not miss or not sha:
            skipped["missing_metadata"] += 1
            continue
        if r.get("slide_like") != "yes":
            skipped["non_slide"] += 1
            continue
        row = make_runner_row(raw, miss, r)
        if sha in excluded:
            skipped["excluded_sha"] += 1
            continue
        if key in existing_keys or sha in existing_shas:
            skipped["already_listed"] += 1
            continue
        fetched_entries.append(row)

    context_decks = load_context_decks(catalogue_paths, companies)
    context_shas = {d["sha256"] for d in context_decks}
    orig_group = {d["sha256"]: d.get("_orig_group", "") for d in context_decks}
    fetched_shas_all = {x["sha256"] for x in fetched_entries}
    fetched_decks = [r for r in uploaded if r.get("result") == "uploaded"
                     and r.get("sha256") in fetched_shas_all]
    already_out = []
    for d in existing_decks:
        lr = ledger_by_key.get(d.get("key"))
        if lr and lr.get("result") == "uploaded" and lr.get("sha256") == d.get("sha256"):
            already_out.append(lr)
    group_ledger = list({r["key"]: r for r in fetched_decks + already_out}.values())
    group_ledger_shas = {r["sha256"] for r in group_ledger if r["sha256"] not in excluded}

    new_rows = []
    drop_to_keep = {}
    if group_ledger:
        combined_decks = list(context_decks)
        present = {d["sha256"] for d in combined_decks}
        for r in group_ledger:
            raw = raw_by_key.get(r["key"])
            miss = miss_by_key.get(r["key"])
            if not raw or not miss:
                continue
            if r["sha256"] in excluded or r["sha256"] in present:
                continue
            present.add(r["sha256"])
            d = dict(raw)
            d["sha256"] = r["sha256"]
            d["isin"] = miss.get("company_isin") or raw.get("isin") or None
            d["_ledger_key"] = r["key"]
            d["_orig_group"] = ""
            combined_decks.append(d)
        rows = dc.build_rows(combined_decks, companies)
        for i, x in enumerate(rows):
            x["_idx"] = i
        dc.assign_groups(rows)
        dc.assign_replaces(rows)
        row_by_sha = {x["sha256"]: x for x in rows}
        clusters = collections.defaultdict(list)
        for x in rows:
            clusters[x["group"]].append(x)
        candidate_by_sha = {row["sha256"]: row for row in fetched_entries}
        candidate_by_key = {row["key"]: row for row in fetched_entries}
        keeper_shas = set()
        keep_both_shas = set()

        def context_keeper(cms):
            prot = [m for m in cms if (m["sha256"] in protected_shas)
                    or (orig_group.get(m["sha256"], "") in protected_groups)]
            pool = prot or cms
            return sorted(pool, key=lambda m: (m.get("known_at", ""), m["sha256"]))[-1]["sha256"]

        for gid, members in clusters.items():
            c_members = [m for m in members if m["sha256"] in context_shas]
            f_members = [m for m in members if m["sha256"] in group_ledger_shas]
            if not f_members:
                continue
            protected_context_shas = {
                m["sha256"] for m in c_members
                if (m["sha256"] in protected_shas) or (orig_group.get(m["sha256"], "") in protected_groups)}
            protected_present = bool(protected_context_shas)
            if protected_present:
                # A revision of a held+protected presentation is kept (the protected
                # original stays in place); plain fetched duplicates stay skipped.
                context_replaces = {m.get("replaces") for m in c_members if m.get("replaces")}
                ctx_keep = context_keeper(c_members)
                for m in f_members:
                    if m["sha256"] in existing_shas:
                        continue
                    cand = candidate_by_sha.get(m["sha256"]) or candidate_by_key.get(m["sha256"])
                    if not cand:
                        continue
                    is_revision = bool(m.get("replaces")) and (
                        m.get("replaces") in protected_context_shas
                        or m.get("replaces") in context_shas)
                    is_original_of_context_rev = m["sha256"] in context_replaces
                    if is_revision or is_original_of_context_rev:
                        cand["replaces"] = m.get("replaces") or ""
                        keep_both_shas.add(m["sha256"])
                    else:
                        skipped["duplicate_group_protected"] += 1
                        drop_to_keep[m["sha256"]] = ctx_keep
                continue
            if c_members:
                # Ordinary held/trial-group context. Keep a revision of a held original,
                # or a fetched original of a held revision; skip plain duplicates.
                context_shas_here = {m["sha256"] for m in c_members}
                context_replaces = {m.get("replaces") for m in c_members if m.get("replaces")}
                ctx_keep = context_keeper(c_members)
                for m in f_members:
                    if m["sha256"] in existing_shas:
                        continue
                    cand = candidate_by_sha.get(m["sha256"])
                    if not cand:
                        continue
                    is_revision = bool(m.get("replaces")) and (
                        m.get("replaces") in context_shas_here or m.get("replaces") in group_ledger_shas)
                    is_original_of_context_rev = m["sha256"] in context_replaces
                    if is_revision or is_original_of_context_rev:
                        cand["replaces"] = m.get("replaces") or ""
                        keep_both_shas.add(m["sha256"])
                    else:
                        skipped["duplicate_group_existing"] += 1
                        drop_to_keep[m["sha256"]] = ctx_keep
                continue
            # fetched-only duplicate group (includes existing output rows)
            existing_here = [m for m in f_members if m["sha256"] in existing_shas]
            rev_edges = [m for m in f_members if m.get("replaces") in group_ledger_shas]
            if rev_edges:
                # Keep every revision, but still drop plain duplicate copies of the
                # original to one keeper; revision replaces pointers are remapped.
                rev_ids = {m["sha256"] for m in rev_edges}
                nonrev = [m for m in f_members if m["sha256"] not in rev_ids]
                existing_nonrev = [m for m in nonrev if m["sha256"] in existing_shas]
                new_nonrev = [m for m in nonrev if m["sha256"] not in existing_shas]
                if existing_nonrev:
                    kept = sorted(existing_nonrev,
                                  key=lambda m: (m.get("known_at", ""), m["sha256"]))[-1]["sha256"]
                    for m in new_nonrev:
                        skipped["duplicate_existing_output"] += 1
                        drop_to_keep[m["sha256"]] = kept
                elif new_nonrev:
                    ranked = sorted(new_nonrev, key=lambda m: _rank_for_keeper(
                        candidate_by_sha.get(m["sha256"], {"key": m["sha256"], "known_at": m.get("known_at", "")}),
                        ledger_by_key, miss_by_key))
                    keep = ranked[0]
                    keeper_shas.add(keep["sha256"])
                    for m in ranked[1:]:
                        if candidate_by_sha.get(m["sha256"]):
                            skipped["duplicate_fetched"] += 1
                        drop_to_keep[m["sha256"]] = keep["sha256"]
                for m in rev_edges:
                    if m["sha256"] in existing_shas:
                        continue
                    cand = candidate_by_sha.get(m["sha256"])
                    if cand:
                        cand["replaces"] = m.get("replaces") or ""
                        keep_both_shas.add(m["sha256"])
                continue
            if existing_here:
                kept_existing = sorted(existing_here,
                                       key=lambda m: (m.get("known_at", ""), m["sha256"]))[-1]["sha256"]
                for m in f_members:
                    if m["sha256"] not in existing_shas:
                        skipped["duplicate_existing_output"] += 1
                        drop_to_keep[m["sha256"]] = kept_existing
                continue
            ranked = sorted(f_members, key=lambda m: _rank_for_keeper(
                candidate_by_sha.get(m["sha256"], {"key": m["sha256"], "known_at": m.get("known_at", "")}),
                ledger_by_key, miss_by_key))
            keep = ranked[0]
            for m in ranked:
                if m is keep:
                    keeper_shas.add(keep["sha256"])
                else:
                    if candidate_by_sha.get(m["sha256"]):
                        skipped["duplicate_fetched"] += 1
                    drop_to_keep[m["sha256"]] = keep["sha256"]
        chosen_keys = set()
        for row in sorted(fetched_entries, key=lambda r: _rank_for_keeper(r, ledger_by_key, miss_by_key)):
            if row["sha256"] not in keeper_shas and row["sha256"] not in keep_both_shas:
                continue
            if row["sha256"] in chosen_keys:
                skipped["duplicate_sha"] += 1
                continue
            chosen_keys.add(row["sha256"])
            combined = row_by_sha.get(row["sha256"])
            if combined is not None and combined.get("replaces"):
                row["replaces"] = combined["replaces"]
            new_rows.append(row)

    def resolve_kept(sha):
        seen = set()
        while sha in drop_to_keep and sha not in seen:
            seen.add(sha)
            sha = drop_to_keep[sha]
        return sha

    for row in new_rows:
        if row.get("replaces"):
            row["replaces"] = resolve_kept(row["replaces"])
    for row in existing_decks:
        if row.get("replaces"):
            row["replaces"] = resolve_kept(row["replaces"])
    new_rows.sort(key=lambda r: (r.get("known_at") or "", r.get("key") or ""), reverse=True)

    base_done = []
    if base_list_path and os.path.exists(base_list_path):
        try:
            b = _read_json(base_list_path)
            base_done = b.get("done_text") or []
        except Exception:
            pass
    existing_done = existing_obj.get("done_text") if existing_obj else []
    done_text = existing_done or base_done
    now = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    if new_rows or not os.path.exists(out_path):
        out = {"built": now, "done_text": done_text, "decks": existing_decks + new_rows}
        parent = os.path.dirname(os.path.abspath(out_path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        tmp = out_path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(out, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, out_path)
    summary = {
        "ledger_rows": len(ledger_all), "uploaded": len(uploaded),
        "existing_rows": len(existing_decks), "new_rows": len(new_rows),
        "total_rows": len(existing_decks) + len(new_rows),
        "skipped": dict(skipped),
    }
    return summary


def main(argv=None):
    w = DEFAULT_WESTERN
    full = DEFAULT_DECK_FULL
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--ledger", default=os.path.join(w, r"out\fetch_missing\ledger.db"))
    ap.add_argument("--missing", default=os.path.join(w, r"out\missing_presentations.csv"))
    ap.add_argument("--filings", default=os.path.join(w, r"inputs\filings_without_file.json"))
    ap.add_argument("--companies", default=os.path.join(w, r"inputs\companies.csv"))
    ap.add_argument("--catalogue", action="append", default=None,
                    help="catalogue CSV(s) for duplicate groups/context (default v2 + trial)")
    ap.add_argument("--list", action="append", default=None, help="runner list JSON(s) to exclude")
    ap.add_argument("--sha-json", action="append", default=None, help="JSON list of excluded shas")
    ap.add_argument("--trial-json", action="append", default=None, help="trial presentation JSON(s)")
    ap.add_argument("--out", default=os.path.join(w, r"out\fetched_reading_list.json"))
    ap.add_argument("--base-list", default=os.path.join(full, "list_hp.json"))
    args = ap.parse_args(argv)

    catalogues = args.catalogue or [
        os.path.join(w, r"out\deck_catalogue_v2.csv"),
        os.path.join(w, r"out\catalogue\trial_catalogue.csv"),
    ]
    list_paths = args.list or [
        os.path.join(w, r"inputs\list_msi.json"), os.path.join(w, r"inputs\list_hp.json"),
        os.path.join(full, "list_hp.json"), os.path.join(full, "list_hp.before_exam.json"),
        os.path.join(full, "list_hp.before_held2.json"),
        os.path.join(DEFAULT_HELD2, "list_hp.json"), os.path.join(DEFAULT_EXAM, "list_hp.json"),
        os.path.join(DEFAULT_HELD3, "list_hp.json"),
    ]
    sha_jsons = args.sha_json or [
        os.path.join(DEFAULT_EXAM, "shas.json"), os.path.join(DEFAULT_HELD2, "shas.json"),
        os.path.join(DEFAULT_HELD3, "shas.json"),
    ]
    trial_jsons = args.trial_json or [os.path.join(w, r"inputs\trial_not_in_catalogue.json")]
    try:
        summary = build_reading_list(
            args.ledger, args.missing, args.filings, args.companies, catalogues,
            list_paths, sha_jsons, trial_jsons, args.out, args.base_list)
    except ExclusionError as e:
        print("ExclusionError: %s" % e, file=sys.stderr)
        return 2
    print(json.dumps(summary, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
