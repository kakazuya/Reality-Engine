"""Deterministic second-order calculation engine over the side SQLite store.

Operations: trend, delta, growth_yoy, growth_qoq, cagr, guidance_vs_actual, quarter_diff,
peer_compare, peer_rank, derived_ratio, derived_share.  Every response carries status, formula, value,
unit, reason, restatements, warnings and full provenance in `inputs`.

Hard rules enforced here:
- Only rows whose printed measure is approved with `match=same` enter a calculation.
- Any label whose source is `deck_default` (period, basis, scale) is ignored; calculations fail closed as
  `not_comparable` with a `deck_default_ignored` diagnostic.  No response returns `answered_with_deck_default`.
- Sign-convention names such as "(Increase)/Decrease in inventories" fail closed as `sign_convention_unverified`.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter, defaultdict
from decimal import Decimal, InvalidOperation, localcontext

from reality_engine.scripts.deck_measure_map import clean as clean_measure
from reality_engine.scripts.deck_measure_map import map_name
from reality_engine.scripts.deck_second_order import align, measures, periods, store, units

NOT_COMPARABLE = "not_comparable"
NOT_IN_PRESENTATIONS = "not_in_presentations"
ANSWERED = "answered"

ABSENCE_REASONS = {"measure_absent", "period_absent", "fewer_than_two_periods", "no_fact",
                   "period_not_alignable", "no_fact_by_as_of", "no_decks_filed_by_as_of",
                   "fewer_than_two_peers", "fewer_than_two_decks", "measure_or_period_absent",
                   "no_pre_period_guidance", "no_post_period_actual"}


def _measure_allowed(row: dict) -> bool:
    """Approved `same` rows only; growth never enters; percent/margin/quantity/per_share stay separated."""
    if row.get("measure_allowed") != 1:
        return False
    fk = str(row.get("figure_kind") or "").strip().lower()
    if fk == "growth":
        return False
    ufam = str(row.get("unit_family") or "").strip().lower()
    mk = measures.classify_measure_kind(
        row.get("metric_raw"),
        unit_raw=row.get("unit_raw") or "",
        currency_raw=row.get("currency_raw") or "",
        figure_kind=fk,
        unit_family=ufam,
        amount_raw=row.get("amount_raw") or "",
        measure_id=row.get("measure_id") or "",
    )
    if mk == "growth":
        return False
    if fk == "percent" or mk in ("margin", "percent"):
        return ufam in ("percent", "ratio", "bps")
    return fk in ("", "none", "level")


def _pit_hidden_reason(row: dict, as_of: str | None) -> str | None:
    """Rejection reason when a row is not PIT-visible at as_of (None when visible / no cutoff)."""
    if as_of is None:
        return None
    fdate = row.get("filed_date")
    if not fdate or store.normalize_timestamp(fdate) is None:
        return "filed_date_missing"
    if not store.deck_known_by(fdate, as_of):
        return "after_as_of"
    if row.get("replaced_by") and store.is_deck_superseded(row, as_of):
        return "superseded_by_replacement"
    return None


def _fmt(d) -> str:
    if d is None:
        return "None"
    if not isinstance(d, Decimal):
        d = Decimal(str(d))
    s = format(d, "f")
    if "." in s:
        s = s.rstrip("0").rstrip(".")
    return s or "0"


def _response(operation: str, status: str, *, formula: str = "", value=None, unit=None, reason: str = "",
              detail: str = "", restatements=None, warnings=None, inputs=None, diagnostics=None, **extra) -> dict:
    out = {
        "status": status,
        "operation": operation,
        "formula": formula,
        "value": value,
        "unit": unit,
        "reason": reason,
        "detail": detail,
        "restatements": list(restatements or []),
        "warnings": list(warnings or []),
        "inputs": list(inputs or []),
        "diagnostics": list(diagnostics or []),
        "uses_deck_default": False,
    }
    out.update(extra)
    return out


def _not_comparable(operation: str, reason: str, *, detail: str = "", inputs=None, conflicts=None,
                    restatements=None, warnings=None, diagnostics=None, formula: str = "", value=None, unit=None,
                    **extra) -> dict:
    return _response(operation, NOT_COMPARABLE, formula=formula, value=value, unit=unit, reason=reason,
                     detail=detail, restatements=restatements, warnings=warnings, inputs=inputs,
                     diagnostics=diagnostics, conflicts=conflicts if conflicts is not None else [reason], **extra)


def _record_diagnostics(rows_or_views) -> tuple[list[dict], list[str]]:
    diags, warnings = [], []
    seen = set()
    for item in rows_or_views:
        if isinstance(item, align.FactView):
            row = item.row
            fields = list(item.deck_default_ignored_fields)
        else:
            row = item
            fields = align.row_uses_deck_default_fields(row)
        for fld in fields:
            key = (row.get("sha256"), row.get("page"), fld)
            if key in seen:
                continue
            seen.add(key)
            diags.append({"code": "deck_default_ignored", "field": fld, "deck_sha256": row.get("sha256"),
                          "page": row.get("page"), "metric": row.get("metric_raw")})
            msg = f"deck_default_ignored:{fld}"
            if msg not in warnings:
                warnings.append(msg)
    return diags, warnings


# ------------------------------------------------------------------ measure queries and slot selection

def resolve_measure_query(conn: sqlite3.Connection, measure) -> dict:
    text = str(measure or "").strip()
    if not text:
        return {"kind": "empty", "raw": text}
    has_approved = False
    try:
        row = conn.execute("SELECT COUNT(*) FROM approved_measure").fetchone()
        has_approved = bool(row and row[0] > 0)
    except sqlite3.OperationalError:
        has_approved = False
    if has_approved:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        hit = None
        candidates = ["E:" + measures.exact_key(text)]
        clean_key = clean_measure(text)
        if clean_key:
            candidates.append("C:" + clean_key)
        for key in candidates:
            hit = cur.execute("SELECT * FROM approved_measure WHERE printed_key=?", (key,)).fetchone()
            if hit is not None:
                break
        if hit is not None:
            hit = dict(hit)
            if hit.get("match") != "same" or not hit.get("measure_id"):
                return {"kind": "blocked", "reason": measures.block_reason(hit), "entry": hit, "raw": text}
            return {"kind": "id", "measure_id": hit["measure_id"],
                    "unit_family": hit.get("unit_family") or None, "raw": text}
        mid, fam, how = map_name(text)
        if mid:
            return {"kind": "id", "measure_id": mid, "unit_family": fam or None, "raw": text}
        rows = store.query(
            conn, "SELECT DISTINCT measure_id, unit_family FROM labeled_fact "
                  "WHERE measure_id=? AND measure_allowed=1 "
                  "AND (figure_kind IS NULL OR (lower(figure_kind) != 'growth' AND "
                  "(lower(figure_kind) != 'percent' OR lower(unit_family) IN ('percent','ratio','bps')))) LIMIT 2", (text,))
        if rows:
            return {"kind": "id", "measure_id": rows[0]["measure_id"],
                    "unit_family": rows[0].get("unit_family") or None, "raw": text}
        return {"kind": "name", "name": store.norm_label(text), "raw": text}
    # Fallback when the side DB was built without the approved list (stores populated from deck_measure_map).
    mid, fam, how = map_name(text)
    if how == "not_a_measure":
        return {"kind": "blocked", "reason": "not_a_measure",
                "entry": {"match": "not_a_measure", "measure_id": "", "unit_family": "", "note": how},
                "raw": text}
    if mid:
        return {"kind": "id", "measure_id": mid, "unit_family": fam or None, "raw": text}
    rows = store.query(conn, "SELECT DISTINCT measure_id, unit_family FROM labeled_fact WHERE measure_id=? LIMIT 2",
                       (text,))
    if rows:
        return {"kind": "id", "measure_id": rows[0]["measure_id"],
                "unit_family": rows[0].get("unit_family") or None, "raw": text}
    return {"kind": "name", "name": store.norm_label(text), "raw": text}


def _row_matches_measure(row: dict, mq: dict) -> bool:
    if mq["kind"] == "id":
        return (row.get("measure_id") or "") == mq["measure_id"]
    if mq["kind"] == "name":
        return store.norm_label(row.get("metric_raw")) == mq["name"]
    return False


def _labels_match(view: align.FactView, *, basis=None, scope_kind=None, scope_name=None, nature=None) -> bool:
    if nature is not None and view.nature != str(nature).lower():
        return False
    if basis is not None and view.basis != align.norm_basis(basis):
        return False
    if scope_kind is not None or scope_name is not None:
        if not view.scope_valid:
            return False
        if scope_kind is not None and view.scope_kind != store.normalize_scope_kind(scope_kind):
            return False
        if scope_name is not None and view.scope_name != store.norm_label(scope_name):
            return False
    return True


def _approved_table(conn: sqlite3.Connection) -> bool:
    try:
        row = conn.execute("SELECT COUNT(*) FROM approved_measure").fetchone()
        return bool(row and row[0] > 0)
    except sqlite3.OperationalError:
        return False


def _measure_blocked_response(conn: sqlite3.Connection, operation: str, isins: list[str], mq: dict,
                              as_of: str | None = None) -> dict:
    entry = mq.get("entry") or {}
    reason = mq.get("reason") or "measure_not_same"
    rows = store.fetch_facts(conn, isins=isins, as_of=as_of) if isins else []
    if as_of is not None:
        rows = [r for r in rows if _pit_hidden_reason(r, as_of) is None]
    match_id = entry.get("measure_id") or ""
    name_key = store.norm_label(entry.get("printed_name") or mq.get("raw"))
    candidates = []
    for r in rows:
        if (match_id and (r.get("measure_id") or "") == match_id) or store.norm_label(r.get("metric_raw")) == name_key:
            if not r.get("is_doubtful"):
                candidates.append(r)
    inputs = [align.provenance(r, role="blocked_measure", excluded_reason=reason) for r in candidates[:10]]
    detail = (f"approved measure match is {entry.get('match')!r}; only match=same names enter a calculation"
              + (f" (note: {entry.get('note')})" if entry.get("note") else ""))
    diag = [{"code": reason, "measure_match": entry.get("match"), "measure_id": entry.get("measure_id"),
             "printed_name": entry.get("printed_name"), "note": entry.get("note")}]
    return _not_comparable(operation, reason, detail=detail, inputs=inputs, diagnostics=diag,
                           warnings=[f"measure_{entry.get('match')}_not_comparable"] if entry.get("match") else [])


def _search_context(conn: sqlite3.Connection, isins: list[str], *, searched_shas: list[str] | None = None,
                    as_of: str | None = None) -> tuple[list[dict], list[dict]]:
    if searched_shas is None:
        decks = store.fetch_decks(conn, isins=isins, as_of=as_of)
    elif searched_shas:
        decks = store.fetch_decks(conn, shas=searched_shas, as_of=as_of)
    else:
        decks = []
    shas = [d["sha256"] for d in decks]
    searched_decks = [{
        "sha256": d.get("sha256"), "isin": d.get("isin"), "company_name": d.get("company_name"),
        "symbol": d.get("symbol"), "filed_date": d.get("filed_date"), "deck_header": d.get("deck_header"),
    } for d in decks]
    searched_pages: list[dict] = []
    if shas:
        marks = ",".join("?" * len(shas))
        pt = store.query(conn, f"SELECT sha256, page, slide_heading, read_source FROM page_text "
                               f"WHERE sha256 IN ({marks}) ORDER BY sha256, page", shas)
        seen = set()
        for r in pt:
            seen.add((r["sha256"], r["page"]))
            searched_pages.append({**r, "index": "page_text"})
        fp = store.query(conn, f"SELECT DISTINCT sha256, page, slide_heading, read_source FROM labeled_fact "
                               f"WHERE sha256 IN ({marks}) ORDER BY sha256, page", shas)
        for r in fp:
            if (r["sha256"], r["page"]) not in seen:
                searched_pages.append({**r, "index": "fact"})
    searched_pages.sort(key=lambda r: (r.get("sha256") or "", r.get("page") or 0))
    return searched_decks, searched_pages


def _nearest_support(conn: sqlite3.Connection, isins: list[str], mq: dict, *, as_of: str | None = None,
                     extra: list[tuple[dict, str]] | None = None, limit: int = 8) -> list[dict]:
    out: list[dict] = []
    seen = set()
    for row, why in (extra or []):
        key = (row.get("sha256"), row.get("page"), row.get("id"), row.get("metric_raw"))
        if key in seen:
            continue
        seen.add(key)
        out.append({"kind": "fact", "why": why, "substituted": False,
                    "fact": align.provenance(row, excluded_reason=why)})
    if mq.get("kind") in ("id", "name") and len(out) < limit and isins:
        rows = store.fetch_facts(conn, isins=isins, as_of=as_of)
        for row in rows:
            if len(out) >= limit:
                break
            if not _row_matches_measure(row, mq):
                continue
            if as_of and (not row.get("filed_date") or not store.deck_known_by(row.get("filed_date"), as_of)):
                continue
            if row.get("is_doubtful"):
                why = "doubtful scan figure"
            elif not _measure_allowed(row):
                why = f"measure match {row.get('measure_match')!r} is not approved same"
            elif align.is_deck_default(row.get("period_source")):
                why = "period label came only from deck_default (ignored)"
            elif align.is_deck_default(row.get("basis_source")):
                why = "basis label came only from deck_default (ignored)"
            elif align.is_deck_default(row.get("scale_source")):
                why = "scale label came only from deck_default (ignored)"
            else:
                why = "same measure"
            key = (row.get("sha256"), row.get("page"), row.get("id"), row.get("metric_raw"))
            if key in seen:
                continue
            seen.add(key)
            out.append({"kind": "fact", "why": why, "substituted": False,
                        "fact": align.provenance(row, excluded_reason=why)})
    if isins:
        decks = store.fetch_decks(conn, isins=isins, as_of=as_of)
        shas = [d["sha256"] for d in decks]
        search_text = mq.get("raw") or (mq.get("entry") or {}).get("printed_name") or ""
        for hit in store.search_page_text(conn, shas, search_text, limit=4):
            out.append({"kind": "page_text", "why": "page text mentions searched measure",
                        "substituted": False, **hit})
    return out[:limit + 4]


def _not_found_response(conn: sqlite3.Connection, operation: str, isins: list[str], mq: dict | None, *,
                        reason: str, detail: str = "", searched_shas: list[str] | None = None,
                        as_of: str | None = None, extra_support: list[tuple[dict, str]] | None = None,
                        diagnostics=None, warnings=None, include_nearest: bool = True) -> dict:
    searched_decks, searched_pages = _search_context(conn, isins, searched_shas=searched_shas, as_of=as_of)
    nearest = []
    if include_nearest and mq is not None:
        nearest = _nearest_support(conn, isins, mq, as_of=as_of, extra=extra_support)
    return _response(operation, NOT_IN_PRESENTATIONS, reason=reason, detail=detail,
                     restatements=[], warnings=warnings, inputs=[], diagnostics=diagnostics,
                     searched_decks=searched_decks, searched_pages=searched_pages, nearest_support=nearest)


def _unused_marker():
    return None


def _finalize_group(group: dict) -> dict:
    if "view" not in group:
        view = align.normalize_fact(group["winner"])
        group["view"] = view
        group["restatements"] = align.restatements_for(view, group.get("earlier", []))
        ws = list(group.get("warnings") or [])
        ws += [r["message"] for r in group["restatements"]]
        group["warnings"] = ws
    return group


def _collect_slot(rows: list[dict], *, isin: str, mq: dict, spec: dict, basis=None, scope_kind=None,
                  scope_name=None, nature=None, as_of=None, filed_before=None, filed_after=None) -> dict:
    """Collect and PIT-select facts for one (isin, measure, period, optional labels) slot."""
    measure_rows_all = [r for r in rows if (r.get("isin") or "") == (isin or "") and _row_matches_measure(r, mq)]
    # Future decks (and superseded decks whose replacement was filed <= as_of) are filtered BEFORE any
    # deck_default/doubtful/blocked/filtered classification so they cannot leak into diagnostics or inputs.
    pre_rejected: list[dict] = []
    measure_rows: list[dict] = []
    for r in measure_rows_all:
        reason = _pit_hidden_reason(r, as_of)
        if reason:
            pre_rejected.append({"row": r, "reason": reason})
        else:
            measure_rows.append(r)
    period_rows = [r for r in measure_rows if periods.period_matches(r, spec)]
    # Deck-default period rows can never match a period; keep them for diagnostics only.
    period_deck_default = []
    for r in measure_rows:
        if align.is_deck_default(r.get("period_source")):
            v = align.normalize_fact(r)
            if _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                period_deck_default.append(r)
    doubtful = []
    live = []
    for r in period_rows:
        if r.get("is_doubtful"):
            v = align.normalize_fact(r)
            if _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                doubtful.append(r)
        else:
            live.append(r)
    blocked = [r for r in live if not _measure_allowed(r)]
    allowed = [r for r in live if _measure_allowed(r)]
    passed = []
    filtered = []
    for r in allowed:
        v = align.normalize_fact(r)
        if _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
            passed.append(r)
        else:
            reason = align.filter_mismatch_reason(v, basis=basis, scope_kind=scope_kind,
                                                  scope_name=scope_name, nature=nature)
            filtered.append({"row": r, "reason": reason or "label_filter_mismatch", "view": v})
    if nature is not None:
        # nature filter is mandatory in _labels_match; if a row has explicit nature None, reason above is handled.
        pass
    pit = align.pit_groups(passed, as_of=as_of, filed_before=filed_before, filed_after=filed_after)
    conflicting_groups = [g for g in pit["groups"] if g.get("conflict")]
    groups = []
    # Discard only groups that actually conflicted; unrelated clean profiles remain usable.
    for g in pit["groups"]:
        if g.get("conflict"):
            continue
        _finalize_group(g)
        groups.append(g)
    unalignable = []
    if not period_rows:
        for r in measure_rows:
            if periods.normalize_period_type(r.get("period_type")) in periods.UNALIGNABLE_TYPES:
                v = align.normalize_fact(r)
                if _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                    unalignable.append(r)
    return {
        "groups": groups, "conflicting_groups": conflicting_groups,
        "doubtful": doubtful, "blocked_measure": blocked, "filtered": filtered,
        "rejected": pre_rejected + list(pit["rejected"]), "period_deck_default": period_deck_default,
        "measure_rows": measure_rows, "period_rows": period_rows, "unalignable": unalignable, "spec": spec,
    }


def _provenance_list(items, *, role=None, excluded_reason=None, limit: int = 12) -> list[dict]:
    out = []
    for item in items[:limit]:
        if isinstance(item, align.FactView):
            out.append(align.provenance(item.row, item, role=role, excluded_reason=excluded_reason))
        elif isinstance(item, dict) and "row" in item:
            v = item.get("view") or align.normalize_fact(item["row"])
            out.append(align.provenance(item["row"], v, role=role,
                                        excluded_reason=excluded_reason or item.get("reason")))
        else:
            out.append(align.provenance(item, role=role, excluded_reason=excluded_reason))
    return out


def _slot_failure_response(conn: sqlite3.Connection, operation: str, slot: dict, isins: list[str], mq: dict | None, *,
                           as_of=None, searched_shas=None) -> dict:
    spec = slot["spec"]
    # 0. Same-deck conflicting facts -> fail closed with all conflicting rows.
    if slot.get("conflicting_groups") and not slot.get("groups"):
        conflicting = []
        seen = set()
        for group in slot["conflicting_groups"]:
            for row in group.get("conflicting") or [group.get("winner")]:
                if row is None:
                    continue
                key = (row.get("sha256"), row.get("page"), row.get("id"), row.get("metric_raw"),
                       row.get("amount_raw"), row.get("scope_name"))
                if key not in seen:
                    seen.add(key)
                    conflicting.append(row)
        return _not_comparable(
            operation, "ambiguous_same_deck_facts",
            detail="conflicting facts for the same measure/period/labels in one deck; refusing to pick a page silently",
            inputs=_provenance_list(conflicting, excluded_reason="ambiguous_same_deck_facts",
                                    limit=max(1, len(conflicting))),
            conflicts=["ambiguous_same_deck_facts"], warnings=["ambiguous_same_deck_facts"])
    # 1 deck-default period ignored
    if slot["period_deck_default"] and not slot["groups"]:
        rows = slot["period_deck_default"][:10]
        diag, warn = _record_diagnostics(rows)
        return _not_comparable(operation, "missing_explicit_period",
                               detail="period label source is deck_default and was ignored",
                               inputs=_provenance_list(rows, excluded_reason="missing_explicit_period"),
                               diagnostics=diag, warnings=warn)
    # 2 doubtful scan figure
    if slot["doubtful"] and not slot["groups"]:
        rows = slot["doubtful"][:10]
        return _not_comparable(operation, "doubtful_scan_figure",
                               detail="only candidate fact is an unsettled doubtful scan figure",
                               inputs=_provenance_list(rows, excluded_reason="doubtful_scan_figure"),
                               warnings=["doubtful_scan_figure"])
    # 3 label filter conflict
    if slot["filtered"] and not slot["groups"]:
        first_reason = slot["filtered"][0]["reason"]
        # Prefer explicit deck_default diagnostic when basis deck_default caused the filter mismatch.
        if first_reason == "missing_explicit_basis":
            rows = [f["row"] for f in slot["filtered"] if f["reason"] == "missing_explicit_basis"]
            diag, warn = _record_diagnostics(rows)
            return _not_comparable(operation, "missing_explicit_basis",
                                   detail="basis label source is deck_default and was ignored",
                                   inputs=_provenance_list(slot["filtered"], excluded_reason="missing_explicit_basis"),
                                   diagnostics=diag, warnings=warn)
        return _not_comparable(operation, first_reason,
                               detail=f"facts exist but label filters exclude them ({first_reason})",
                               inputs=_provenance_list(slot["filtered"], excluded_reason=first_reason))
    # 4 unapproved measure rows
    if slot["blocked_measure"] and not slot["groups"]:
        rows = slot["blocked_measure"][:10]
        first = rows[0]
        entry = {"match": first.get("measure_match"), "measure_id": first.get("measure_id"),
                 "note": first.get("measure_note"), "printed_name": first.get("metric_raw")}
        reason = measures.block_reason(entry) or "measure_not_same"
        diag = [{"code": reason, "measure_match": first.get("measure_match"),
                 "measure_id": first.get("measure_id"), "note": first.get("measure_note")}]
        return _not_comparable(operation, reason,
                               detail="printed measure match is not approved same; near/own rows never enter a calculation",
                               inputs=_provenance_list(rows, excluded_reason=reason), diagnostics=diag)
    # 5 rejected rows (filing date / PIT constraints)
    if slot["rejected"] and not slot["groups"]:
        reasons = [x["reason"] for x in slot["rejected"]]
        if all(r == "after_as_of" for r in reasons):
            return _not_found_response(conn, operation, isins, mq, reason="no_decks_filed_by_as_of",
                                       detail="facts exist only in decks filed after as_of", as_of=as_of,
                                       searched_shas=searched_shas)
        if all(r == "filed_date_missing" for r in reasons):
            rows = [x["row"] for x in slot["rejected"]][:10]
            return _not_comparable(operation, "filed_date_missing",
                                   detail="deck filing date is missing; PIT ordering is impossible",
                                   inputs=_provenance_list(rows, excluded_reason="filed_date_missing"))
        if any(r == "not_filed_before_period_end" for r in reasons):
            return _not_found_response(conn, operation, isins, mq, reason="no_pre_period_guidance",
                                       detail="guidance/projection facts are not from a deck filed before period close",
                                       as_of=as_of, searched_shas=searched_shas)
        if any(r == "not_filed_on_or_after_period_end" for r in reasons):
            return _not_found_response(conn, operation, isins, mq, reason="no_post_period_actual",
                                       detail="actual facts are not from a deck filed on/after period close",
                                       as_of=as_of, searched_shas=searched_shas)
        return _not_found_response(conn, operation, isins, mq, reason="no_eligible_deck",
                                   detail=f"no eligible deck after PIT constraints: {sorted(set(reasons))}",
                                   as_of=as_of, searched_shas=searched_shas)
    # 6 measure absent / period absent / unalignable period
    if not slot["measure_rows"]:
        return _not_found_response(conn, operation, isins, mq, reason="measure_absent",
                                   detail=f"measure not found for {spec.get('label') or spec}", as_of=as_of,
                                   searched_shas=searched_shas)
    if not slot["period_rows"]:
        if slot.get("unalignable"):
            rows = slot["unalignable"][:10]
            return _not_comparable(operation, "period_not_alignable",
                                   detail="period label is year_label or span and is never aligned as a normal period",
                                   inputs=_provenance_list(rows, excluded_reason="period_not_alignable"),
                                   warnings=["period_not_alignable"])
        return _not_found_response(conn, operation, isins, mq, reason="period_absent",
                                   detail=f"period {spec.get('label') or spec.get('end')} not found for the measure",
                                   as_of=as_of, searched_shas=searched_shas)
    # period_rows exist but nothing usable
    return _not_found_response(conn, operation, isins, mq, reason="measure_or_period_absent",
                               detail=f"no usable labelled fact for period {spec.get('label') or spec.get('end')}",
                               as_of=as_of, searched_shas=searched_shas)


def _check_sign_sensitive(operation: str, items: list[dict]) -> dict | None:
    """Fail closed when a selected row carries a printed sign-convention measure."""
    rows = [it["view"].row for it in items if it.get("view") and it["view"].row.get("sign_sensitive")]
    if not rows:
        return None
    return _not_comparable(
        operation, "sign_convention_unverified",
        detail="printed sign convention (e.g. (Increase)/Decrease in inventories) must be checked before cross-deck comparison",
        inputs=_provenance_list(rows, excluded_reason="sign_convention_unverified"),
        warnings=["sign_convention_unverified"])


def _side_company_conflicts(passed: list[dict]) -> list[list[dict]]:
    """Same-deck company-scope conflicts among rows already eligible under the query's label filters."""
    records = []
    for item in passed:
        v = item["view"]
        if store.normalize_scope_kind(v.scope_kind) != "company":
            continue
        records.append({
            "bucket": (v.measure_key, v.measure_kind, v.measure_family or v.unit_family or "", v.period_type or "",
                       v.period_end or "", v.nature or ""),
            "scope_name": align.canonical_company_scope_name(item["row"]),
            "basis": v.basis or "",
            "value_key": align.fact_value_key(item["row"]),
            "item": item,
        })
    return align.company_conflict_groups(records)


# ------------------------------------------------------------------ series resolution

def _group_profile(group: dict) -> tuple:
    v = group["view"]
    scope_kind = v.scope_kind or ""
    # Keep differently named printed company scopes ("NSDL Payments Bank" vs "NSDL") distinct,
    # while treating the company's own entity name ("Adani Power Limited") as company total.
    scope_name = align.canonical_company_scope_name(group["winner"])
    return (v.measure_key, v.measure_kind, v.measure_family or v.unit_family or "",
            v.dimension or "", v.nature or "", v.basis or "", scope_kind, scope_name)


def _align_views(views: list[align.FactView], *, fx_rates=None, entity_mode: str = "same",
                 period_mode: str = "type_only", allow_unmapped_peer: bool = False, check_measure: bool = True,
                 check_unit: bool = True, check_scope: bool = True, allow_part_whole_scope: bool = False,
                 allow_nature_pair: bool = False) -> dict:
    new_views = list(views)
    conflicts: list[str] = []
    details: dict[str, str] = {}
    fx_infos: list[dict] = []
    if check_unit and new_views:
        money_view = next((v for v in new_views if v.dimension in ("money", "money_per_unit") and v.currency), None)
        if money_view is not None:
            target = money_view.currency
            for i, v in enumerate(new_views):
                if v.error or v.dimension not in ("money", "money_per_unit"):
                    continue
                if v.currency != target:
                    conv, info, err = align.apply_fx_view(v, target, fx_rates)
                    if err:
                        if err not in conflicts:
                            conflicts.append(err)
                            details.setdefault(err, f"cannot convert {v.currency} to {target} without explicit FX rate")
                    else:
                        new_views[i] = conv
                        if info:
                            fx_infos.append(info)
    if new_views:
        base = new_views[0]
        if base.error and base.error not in conflicts:
            conflicts.append(base.error)
        for other in new_views[1:]:
            res = align.check_pair(
                base, other, entity_mode=entity_mode, period_mode=period_mode,
                allow_unmapped_peer=allow_unmapped_peer, check_measure=check_measure,
                check_unit=check_unit, check_scope=check_scope,
                allow_part_whole_scope=allow_part_whole_scope, allow_nature_pair=allow_nature_pair)
            for c in res["conflicts"]:
                if c not in conflicts:
                    conflicts.append(c)
                    if c in res["details"]:
                        details[c] = res["details"][c]
    return {"views": new_views, "conflicts": conflicts, "details": details, "fx": fx_infos}


def _series_from_common(conn: sqlite3.Connection, operation: str, rows: list[dict], *, isin: str, mq: dict,
                        specs: list[dict], basis, scope_kind, scope_name, nature, as_of, fx_rates,
                        searched_shas=None) -> dict:
    slots = []
    for spec in specs:
        slot = _collect_slot(rows, isin=isin, mq=mq, spec=spec, basis=basis, scope_kind=scope_kind,
                             scope_name=scope_name, nature=nature, as_of=as_of)
        if not slot["groups"]:
            return {"ok": False, "response": _slot_failure_response(
                conn, operation, slot, [isin], mq, as_of=as_of, searched_shas=searched_shas)}
        slots.append(slot)
    profile_maps = []
    ambiguity_warnings = []
    for slot in slots:
        pm = {}
        for g in slot["groups"]:
            p = _group_profile(g)
            if p in pm:
                existing = pm[p]
                if (store.deck_timestamp_sort_key(g["winner"].get("filed_date")),
                        g["winner"].get("sha256") or "", int(g["winner"].get("page") or 0)) > (
                        store.deck_timestamp_sort_key(existing["winner"].get("filed_date")),
                        existing["winner"].get("sha256") or "", int(existing["winner"].get("page") or 0)):
                    pm[p] = g
                ambiguity_warnings.append("duplicate_profile_group")
            else:
                pm[p] = g
        profile_maps.append(pm)
    common = set.intersection(*[set(pm) for pm in profile_maps]) if profile_maps else set()
    if not common:
        reps = [pm[sorted(pm, key=lambda p: repr(p))[0]] for pm in profile_maps]
        views = [g["view"] for g in reps]
        al = _align_views(views, fx_rates=fx_rates, entity_mode="same", period_mode="type_only")
        conflicts = list(al["conflicts"])
        reason = conflicts[0] if conflicts else "ambiguous_alignment"
        return {"ok": False, "response": _not_comparable(
            operation, reason, detail="facts exist but do not align across periods",
            inputs=_provenance_list([{"row": g["winner"], "view": v} for g, v in zip(reps, al["views"])]),
            conflicts=conflicts or [reason], warnings=ambiguity_warnings)}
    if len(common) > 1:
        chosen_entries = []
        for pm in profile_maps:
            for p in sorted(common, key=lambda x: repr(x)):
                chosen_entries.append({"row": pm[p]["winner"], "view": pm[p]["view"]})
        return {"ok": False, "response": _not_comparable(
            operation, "ambiguous_alignment",
            detail=f"{len(common)} alignment profiles match across all periods; specify basis, scope and nature",
            inputs=_provenance_list(chosen_entries), conflicts=["ambiguous_alignment"])}
    chosen_profile = next(iter(common))
    chosen = [pm[chosen_profile] for pm in profile_maps]
    views = [g["view"] for g in chosen]
    for g, v in zip(chosen, views):
        if v.error:
            diag, warn = _record_diagnostics([v])
            return {"ok": False, "response": _not_comparable(
                operation, v.error, detail=v.error_detail or "",
                inputs=_provenance_list(chosen, excluded_reason=v.error), diagnostics=diag, warnings=warn + ambiguity_warnings)}
    al = _align_views(views, fx_rates=fx_rates, entity_mode="same", period_mode="type_only")
    if al["conflicts"]:
        reason = al["conflicts"][0]
        diag, warn = _record_diagnostics(al["views"])
        diag2, warn2 = _record_diagnostics(chosen)
        seen = {json.dumps(d, sort_keys=True, default=str) for d in diag}
        for d in diag2:
            if json.dumps(d, sort_keys=True, default=str) not in seen:
                diag.append(d)
        for w in warn2:
            if w not in warn:
                warn.append(w)
        return {"ok": False, "response": _not_comparable(
            operation, reason, detail=al["details"].get(reason, ""), conflicts=al["conflicts"],
            inputs=_provenance_list([{"row": g["winner"], "view": v} for g, v in zip(chosen, al["views"])]),
            diagnostics=diag, warnings=warn + ambiguity_warnings)}
    entries = []
    for spec, g, v in zip(specs, chosen, al["views"]):
        entries.append({"spec": spec, "group": g, "view": v,
                        "restatements": g.get("restatements", []), "warnings": list(g.get("warnings") or [])})
    entries.sort(key=lambda e: (e["view"].period_end or "", e["spec"].get("end") or ""))
    warnings = list(ambiguity_warnings)
    restatements = []
    for e in entries:
        warnings += [w for w in e["warnings"] if w not in warnings]
        restatements += e["restatements"]
    diag, dwarn = _record_diagnostics([e["view"] for e in entries])
    for w in dwarn:
        if w not in warnings:
            warnings.append(w)
    for info in al.get("fx") or []:
        warnings.append(f"fx_converted:{info['from_currency']}/{info['to_currency']}={info['rate']}")
    return {"ok": True, "entries": entries, "restatements": restatements, "warnings": warnings,
            "diagnostics": diag, "fx": al["fx"]}


def _resolve_periodic_measures(conn, operation, rows, *, isin, mq, periods_arg, basis, scope_kind, scope_name,
                               nature, as_of, fx_rates) -> dict:
    if periods_arg is None:
        m_rows = [r for r in rows if (r.get("isin") or "") == (isin or "") and _row_matches_measure(r, mq)]
        keys = {}
        for r in m_rows:
            if _pit_hidden_reason(r, as_of):
                continue
            if r.get("is_doubtful") or not _measure_allowed(r):
                continue
            v = align.normalize_fact(r)
            if not align.is_deck_default(r.get("period_source")) and _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature) and v.period_alignable:
                keys.setdefault((v.period_type, v.period_end), {
                    "type": v.period_type, "start": v.period_start, "end": v.period_end,
                    "label": periods.period_label(v.period_type, v.period_start, v.period_end)})
        specs = sorted(keys.values(), key=lambda s: (s["end"] or "", s["type"] or ""))
        if not specs:
            # Diagnose with a synthetic slot built from measure rows.
            spec = {"type": None, "start": None, "end": "0000-00-00", "label": "all"}
            slot = _collect_slot(rows, isin=isin, mq=mq, spec=spec, basis=basis, scope_kind=scope_kind,
                                 scope_name=scope_name, nature=nature, as_of=as_of)
            # Force failure classification from measure rows (period_rows empty).
            if slot["period_deck_default"]:
                diag, warn = _record_diagnostics(slot["period_deck_default"][:10])
                return {"ok": False, "response": _not_comparable(
                    operation, "missing_explicit_period", detail="period label source is deck_default and was ignored",
                    inputs=_provenance_list(slot["period_deck_default"], excluded_reason="missing_explicit_period"),
                    diagnostics=diag, warnings=warn)}
            if slot["rejected"] and all(x["reason"] == "after_as_of" for x in slot["rejected"]):
                return {"ok": False, "response": _not_found_response(
                    conn, operation, [isin], mq, reason="no_decks_filed_by_as_of",
                    detail="facts exist only in decks filed after as_of", as_of=as_of)}
            if not slot["measure_rows"]:
                return {"ok": False, "response": _not_found_response(
                    conn, operation, [isin], mq, reason="measure_absent")}
            unal = []
            for r in slot["measure_rows"]:
                if periods.normalize_period_type(r.get("period_type")) in periods.UNALIGNABLE_TYPES:
                    v = align.normalize_fact(r)
                    if _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                        unal.append(r)
            if unal:
                return {"ok": False, "response": _not_comparable(
                    operation, "period_not_alignable",
                    detail="period label is year_label or span and is never aligned as a normal period",
                    inputs=_provenance_list(unal, excluded_reason="period_not_alignable"),
                    warnings=["period_not_alignable"])}
            return {"ok": False, "response": _not_found_response(
                conn, operation, [isin], mq, reason="period_absent",
                detail="no alignable period found for measure")}
    else:
        raw_specs = periods_arg.split(",") if isinstance(periods_arg, str) else list(periods_arg)
        raw_specs = [p.strip() for p in raw_specs if str(p).strip()]
        if not raw_specs:
            return {"ok": False, "response": _not_comparable(operation, "period_spec_invalid",
                                                             detail="no periods supplied")}
        specs = []
        for p in raw_specs:
            try:
                specs.append(periods.parse_period_spec(p))
            except ValueError as exc:
                return {"ok": False, "response": _not_comparable(operation, "period_spec_invalid", detail=str(exc))}
    if operation in ("growth_yoy", "growth_qoq") and len(specs) != 2:
        return {"ok": False, "response": _not_comparable(
            operation, "period_count_mismatch", detail=f"{operation} needs exactly two periods, got {len(specs)}")}
    if len(specs) < 2:
        return {"ok": False, "response": _not_comparable(
            operation, "fewer_than_two_periods", detail=f"{operation} needs at least two periods")}
    return {"ok": True, "specs": specs}


def _prepare_periodic(conn, operation, *, isin, measure, periods_arg, basis, scope_kind, scope_name, nature,
                      as_of, fx_rates) -> dict:
    isin_c = store.resolve_isin_argument(conn, isin)
    mq = resolve_measure_query(conn, measure)
    if mq["kind"] == "empty":
        return {"ok": False, "response": _not_comparable(operation, "measure_missing", detail="measure is empty")}
    if mq["kind"] == "blocked":
        return {"ok": False, "response": _measure_blocked_response(conn, operation, [isin_c], mq, as_of=as_of)}
    decks = store.fetch_decks(conn, isins=[isin_c], as_of=as_of)
    shas = [d["sha256"] for d in decks]
    if len(decks) < 2:
        return {"ok": False, "response": _not_found_response(
            conn, operation, [isin_c], mq, reason="fewer_than_two_decks",
            detail=f"{isin_c} has {len(decks)} deck(s) filed <= as_of; second-order trends need at least two presentations",
            as_of=as_of, searched_shas=shas)}
    rows = store.fetch_facts(conn, isins=[isin_c], as_of=as_of)
    spec_res = _resolve_periodic_measures(
        conn, operation, rows, isin=isin_c, mq=mq, periods_arg=periods_arg, basis=basis,
        scope_kind=scope_kind, scope_name=scope_name, nature=nature, as_of=as_of, fx_rates=fx_rates)
    if not spec_res["ok"]:
        return spec_res
    series = _series_from_common(
        conn, operation, rows, isin=isin_c, mq=mq, specs=spec_res["specs"], basis=basis,
        scope_kind=scope_kind, scope_name=scope_name, nature=nature, as_of=as_of, fx_rates=fx_rates,
        searched_shas=shas)
    if not series["ok"]:
        return series
    return {"ok": True, "isin": isin_c, "mq": mq, "series": series}


def _series_inputs(entries: list[dict], *, roles: list[str] | None = None) -> list[dict]:
    out = []
    for i, e in enumerate(entries):
        role = roles[i] if roles and i < len(roles) else "period"
        out.append(align.provenance(e["group"]["winner"], e["view"], role=role))
    return out


def _delta_unit(unit: str | None, family: str | None) -> tuple[str | None, str | None]:
    if unit == "%" or family == "percent":
        return "pp", "percent_measure_change_in_pp"
    return unit, None


def _check_series_period_types(operation: str, entries: list[dict]) -> dict | None:
    types = {e["view"].period_type for e in entries}
    if len(types) > 1 or any(t not in periods.ALIGNABLE_TYPES for t in types):
        return _not_comparable(
            operation, "period_type_mismatch",
            detail=f"period types differ across operands: {sorted(str(t) for t in types)}",
            inputs=_series_inputs(entries))
    return None


# ------------------------------------------------------------------ public periodic operations

def trend(conn: sqlite3.Connection, *, isin, measure, periods_arg=None, periods_list=None, basis=None,
          scope_kind=None, scope_name=None, nature="actual", as_of=None, fx_rates=None) -> dict:
    periods_arg = periods_arg if periods_arg is not None else periods_list
    prep = _prepare_periodic(conn, "trend", isin=isin, measure=measure, periods_arg=periods_arg, basis=basis,
                             scope_kind=scope_kind, scope_name=scope_name, nature=nature, as_of=as_of,
                             fx_rates=fx_rates)
    if not prep["ok"]:
        return prep["response"]
    series = prep["series"]
    entries = series["entries"]
    conflict = _check_series_period_types("trend", entries)
    if conflict:
        return conflict
    ss = _check_sign_sensitive("trend", entries)
    if ss:
        return ss
    series_out = []
    for e in entries:
        v = e["view"]
        row = e["group"]["winner"]
        series_out.append({
            "period": periods.period_label(v.period_type, v.period_start, v.period_end),
            "period_type": v.period_type, "period_start": v.period_start, "period_end": v.period_end,
            "value": v.value, "unit": v.unit, "isin": prep["isin"], "deck_sha256": row.get("sha256"),
            "filed_date": row.get("filed_date"), "page": row.get("page"),
        })
    changes = []
    for i in range(1, len(entries)):
        a, b = entries[i - 1]["view"], entries[i]["view"]
        delta = b.value - a.value
        if b.unit == "%" or b.unit_family == "percent":
            changes.append({"from": series_out[i - 1]["period"], "to": series_out[i]["period"],
                            "delta": delta, "delta_unit": "pp", "growth_pct": None})
        else:
            growth = (delta / a.value * Decimal(100)) if a.value not in (0, None) else None
            changes.append({"from": series_out[i - 1]["period"], "to": series_out[i]["period"],
                            "delta": delta, "delta_unit": b.unit, "growth_pct": growth})
    last = entries[-1]["view"]
    formula = f"{measure} ({last.unit}) trend: " + ", ".join(
        f"{s['period']} = {_fmt(s['value'])} {s['unit']}" for s in series_out)
    warnings = list(series["warnings"])
    return _response(
        "trend", ANSWERED, formula=formula, value=last.value, unit=last.unit,
        restatements=series["restatements"], warnings=warnings,
        inputs=_series_inputs(entries, roles=[f"period_{i + 1}" for i in range(len(entries))]),
        diagnostics=series["diagnostics"], series=series_out, changes=changes)


def delta(conn: sqlite3.Connection, *, isin, measure, periods_arg=None, periods_list=None, basis=None,
          scope_kind=None, scope_name=None, nature="actual", as_of=None, fx_rates=None) -> dict:
    periods_arg = periods_arg if periods_arg is not None else periods_list
    prep = _prepare_periodic(conn, "delta", isin=isin, measure=measure, periods_arg=periods_arg, basis=basis,
                             scope_kind=scope_kind, scope_name=scope_name, nature=nature, as_of=as_of,
                             fx_rates=fx_rates)
    if not prep["ok"]:
        return prep["response"]
    entries = prep["series"]["entries"]
    conflict = _check_series_period_types("delta", entries)
    if conflict:
        return conflict
    ss = _check_sign_sensitive("delta", entries)
    if ss:
        return ss
    first, last = entries[0], entries[-1]
    a, b = first["view"], last["view"]
    delta_val = b.value - a.value
    out_unit, warn = _delta_unit(b.unit, b.unit_family)
    p1 = periods.period_label(a.period_type, a.period_start, a.period_end)
    p2 = periods.period_label(b.period_type, b.period_start, b.period_end)
    formula = f"{measure}: {p2} {_fmt(b.value)} {b.unit} - {p1} {_fmt(a.value)} {a.unit} = {_fmt(delta_val)} {out_unit}"
    warnings = list(prep["series"]["warnings"])
    if warn and warn not in warnings:
        warnings.append(warn)
    if len(entries) > 2 and "using_first_and_last_period" not in warnings:
        warnings.append("using_first_and_last_period")
    return _response(
        "delta", ANSWERED, formula=formula, value=delta_val, unit=out_unit,
        restatements=prep["series"]["restatements"], warnings=warnings,
        inputs=_series_inputs(entries, roles=["base" if i == 0 else ("latest" if i == len(entries) - 1 else "period")
                                              for i in range(len(entries))]),
        diagnostics=prep["series"]["diagnostics"], from_period=p1, to_period=p2,
        absolute_delta=delta_val)


def _growth(conn: sqlite3.Connection, operation: str, *, isin, measure, periods_arg=None, periods_list=None,
            basis=None, scope_kind=None, scope_name=None, nature="actual", as_of=None, fx_rates=None) -> dict:
    periods_arg = periods_arg if periods_arg is not None else periods_list
    prep = _prepare_periodic(conn, operation, isin=isin, measure=measure, periods_arg=periods_arg, basis=basis,
                             scope_kind=scope_kind, scope_name=scope_name, nature=nature, as_of=as_of,
                             fx_rates=fx_rates)
    if not prep["ok"]:
        return prep["response"]
    entries = prep["series"]["entries"]
    if len(entries) != 2:
        return _not_comparable(operation, "period_count_mismatch",
                               detail=f"{operation} needs exactly two periods, got {len(entries)}",
                               inputs=_series_inputs(entries))
    first, last = entries[0], entries[-1]
    a, b = first["view"], last["view"]
    if a.value is None or b.value is None:
        return _not_comparable(operation, "normalization_error", detail="normalised value missing",
                               inputs=_series_inputs(entries))
    conflict = _check_series_period_types(operation, entries)
    if conflict:
        return conflict
    ss = _check_sign_sensitive(operation, entries)
    if ss:
        return ss
    months = periods.months_between(a.period_end, b.period_end)
    if operation == "growth_yoy":
        if months != 12:
            return _not_comparable(operation, "period_gap_mismatch",
                                   detail=f"YoY periods must be 12 months apart; got {months} months",
                                   conflicts=["period_gap_mismatch"], inputs=_series_inputs(entries))
    else:
        if a.period_type != "quarter" or b.period_type != "quarter" or months != 3:
            return _not_comparable(operation, "period_gap_mismatch",
                                   detail=f"QoQ needs consecutive quarters 3 months apart; got {a.period_type}/{b.period_type}, {months} months",
                                   conflicts=["period_gap_mismatch"], inputs=_series_inputs(entries))
    p1 = periods.period_label(a.period_type, a.period_start, a.period_end)
    p2 = periods.period_label(b.period_type, b.period_start, b.period_end)
    warnings = list(prep["series"]["warnings"])
    is_percent_measure = b.unit == "%" or b.unit_family == "percent"
    # Negative base (and non-positive base for percentage growth) makes percentage growth undefined/inverted.
    if a.value < 0 or (is_percent_measure and a.value == 0):
        delta_val = b.value - a.value
        why = "negative base" if a.value < 0 else "zero base for percentage growth"
        formula = (f"{measure}: ({p2} {_fmt(b.value)} {b.unit} - {p1} {_fmt(a.value)} {a.unit}) / "
                   f"{_fmt(a.value)} {a.unit} * 100 undefined ({why}); absolute delta = {_fmt(delta_val)} {b.unit}")
        return _not_comparable(
            operation, "undefined_math",
            detail=f"{operation} percentage growth is undefined with a {why}",
            formula=formula, inputs=_series_inputs(entries, roles=["base", "latest"]),
            restatements=prep["series"]["restatements"],
            warnings=warnings + ["undefined_math", "negative_base_growth"],
            diagnostics=prep["series"]["diagnostics"],
            absolute_delta=delta_val, base_period=p1, latest_period=p2)
    if is_percent_measure:
        val = b.value - a.value
        if "percent_measure_change_in_pp" not in warnings:
            warnings.append("percent_measure_change_in_pp")
        formula = f"{measure}: {p2} {_fmt(b.value)}% - {p1} {_fmt(a.value)}% = {_fmt(val)} pp"
        return _response(operation, ANSWERED, formula=formula, value=val, unit="pp",
                         restatements=prep["series"]["restatements"], warnings=warnings,
                         inputs=_series_inputs(entries, roles=["base", "latest"]),
                         diagnostics=prep["series"]["diagnostics"], base_period=p1, latest_period=p2,
                         absolute_delta=val)
    if a.value == 0:
        formula = f"{measure}: ({_fmt(b.value)} {b.unit} - 0 {a.unit}) / 0 * 100 undefined (zero base)"
        return _not_comparable(
            operation, "zero_denominator", detail="base period value is zero", formula=formula,
            inputs=_series_inputs(entries, roles=["base", "latest"]),
            restatements=prep["series"]["restatements"], warnings=warnings + ["zero_denominator"],
            diagnostics=prep["series"]["diagnostics"],
            absolute_delta=b.value - a.value, base_period=p1, latest_period=p2)
    growth = (b.value - a.value) / a.value * Decimal(100)
    formula = f"{measure}: ({p2} {_fmt(b.value)} {b.unit} - {p1} {_fmt(a.value)} {a.unit}) / {_fmt(a.value)} {a.unit} * 100 = {_fmt(growth)}%"
    return _response(operation, ANSWERED, formula=formula, value=growth, unit="%",
                     restatements=prep["series"]["restatements"], warnings=warnings,
                     inputs=_series_inputs(entries, roles=["base", "latest"]),
                     diagnostics=prep["series"]["diagnostics"], base_period=p1, latest_period=p2,
                     absolute_delta=b.value - a.value)


def growth_yoy(conn: sqlite3.Connection, **kwargs) -> dict:
    return _growth(conn, "growth_yoy", **kwargs)


def growth_qoq(conn: sqlite3.Connection, **kwargs) -> dict:
    return _growth(conn, "growth_qoq", **kwargs)


def cagr(conn: sqlite3.Connection, *, isin, measure, periods_arg=None, periods_list=None, basis=None,
         scope_kind=None, scope_name=None, nature="actual", as_of=None, fx_rates=None) -> dict:
    periods_arg = periods_arg if periods_arg is not None else periods_list
    prep = _prepare_periodic(conn, "cagr", isin=isin, measure=measure, periods_arg=periods_arg, basis=basis,
                             scope_kind=scope_kind, scope_name=scope_name, nature=nature, as_of=as_of,
                             fx_rates=fx_rates)
    if not prep["ok"]:
        return prep["response"]
    entries = prep["series"]["entries"]
    conflict = _check_series_period_types("cagr", entries)
    if conflict:
        return conflict
    ss = _check_sign_sensitive("cagr", entries)
    if ss:
        return ss
    first, last = entries[0], entries[-1]
    a, b = first["view"], last["view"]
    if a.value is None or b.value is None:
        return _not_comparable("cagr", "normalization_error", detail="normalised value missing",
                               inputs=_series_inputs(entries))
    p1 = periods.period_label(a.period_type, a.period_start, a.period_end)
    p2 = periods.period_label(b.period_type, b.period_start, b.period_end)
    months = periods.months_between(a.period_end, b.period_end)
    warnings = list(prep["series"]["warnings"])
    if months <= 0:
        return _not_comparable("cagr", "undefined_math", detail="CAGR needs positive elapsed time",
                               formula=f"{measure} {p1} -> {p2}: undefined (non-positive elapsed period)",
                               inputs=_series_inputs(entries, roles=["base", "latest"]),
                               restatements=prep["series"]["restatements"], warnings=warnings + ["undefined_math"],
                               diagnostics=prep["series"]["diagnostics"])
    years = Decimal(months) / Decimal(12)
    delta_val = b.value - a.value
    if a.value <= 0 or b.value <= 0:
        formula = (f"{measure} {p1} {_fmt(a.value)} {a.unit} -> {p2} {_fmt(b.value)} {b.unit}: "
                   f"absolute delta = {_fmt(delta_val)} {b.unit}; CAGR undefined (positive base and ending value required)")
        return _not_comparable(
            "cagr", "undefined_math",
            detail="CAGR requires positive base and ending values; absolute delta reported instead",
            formula=formula, inputs=_series_inputs(entries, roles=["base", "latest"]),
            restatements=prep["series"]["restatements"], diagnostics=prep["series"]["diagnostics"],
            warnings=warnings + ["undefined_math", "cagr_undefined"], absolute_delta=delta_val,
            base_period=p1, latest_period=p2, years=years)
    with localcontext() as ctx:
        ctx.prec = units.PREC
        ratio = b.value / a.value
        try:
            growth = ratio ** (Decimal(1) / years)
        except InvalidOperation:
            growth = (ratio.ln() / years).exp()
        cagr_pct = (growth - Decimal(1)) * Decimal(100)
    formula = (f"{measure}: (({p2} {_fmt(b.value)} {b.unit} / {p1} {_fmt(a.value)} {a.unit}) ^ (1 / {_fmt(years)} years) - 1) * 100 = {_fmt(cagr_pct)}%")
    return _response("cagr", ANSWERED, formula=formula, value=cagr_pct, unit="%",
                     restatements=prep["series"]["restatements"], warnings=warnings,
                     inputs=_series_inputs(entries, roles=["base", "latest"]),
                     diagnostics=prep["series"]["diagnostics"], base_period=p1, latest_period=p2,
                     years=years, absolute_delta=delta_val)


# ------------------------------------------------------------------ guidance vs actual

def guidance_vs_actual(conn: sqlite3.Connection, *, isin, measure, period, basis=None, scope_kind=None,
                       scope_name=None, as_of=None, fx_rates=None) -> dict:
    operation = "guidance_vs_actual"
    isin_c = store.resolve_isin_argument(conn, isin)
    mq = resolve_measure_query(conn, measure)
    if mq["kind"] == "empty":
        return _not_comparable(operation, "measure_missing", detail="measure is empty")
    if mq["kind"] == "blocked":
        return _measure_blocked_response(conn, operation, [isin_c], mq, as_of=as_of)
    try:
        spec = periods.parse_period_spec(period)
    except ValueError as exc:
        return _not_comparable(operation, "period_spec_invalid", detail=str(exc))
    if not spec.get("end"):
        return _not_comparable(operation, "period_spec_invalid", detail="guidance_vs_actual needs a period end")
    decks = store.fetch_decks(conn, isins=[isin_c], as_of=as_of)
    shas = [d["sha256"] for d in decks]
    if len(decks) < 2:
        return _not_found_response(conn, operation, [isin_c], mq, reason="fewer_than_two_decks",
                                   detail=f"{isin_c} has {len(decks)} deck(s) filed <= as_of",
                                   as_of=as_of, searched_shas=shas)
    rows = store.fetch_facts(conn, isins=[isin_c], as_of=as_of)
    if as_of is not None:
        rows = [r for r in rows if _pit_hidden_reason(r, as_of) is None]
    measure_rows = [r for r in rows if (r.get("isin") or "") == (isin_c or "") and _row_matches_measure(r, mq)]
    period_rows = [r for r in measure_rows if periods.period_matches(r, spec)]
    if not period_rows:
        if not measure_rows:
            return _not_found_response(conn, operation, [isin_c], mq, reason="measure_absent", as_of=as_of)
        unal = [r for r in measure_rows if periods.normalize_period_type(r.get("period_type")) in periods.UNALIGNABLE_TYPES]
        if unal:
            return _not_comparable(operation, "period_not_alignable",
                                   detail="period label is year_label or span and is never aligned as a normal period",
                                   inputs=_provenance_list(unal, excluded_reason="period_not_alignable"),
                                   warnings=["period_not_alignable"])
        dd = [r for r in measure_rows if align.is_deck_default(r.get("period_source"))]
        if dd:
            diag, warn = _record_diagnostics(dd[:10])
            return _not_comparable(operation, "missing_explicit_period",
                                   detail="period label source is deck_default and was ignored",
                                   inputs=_provenance_list(dd, excluded_reason="missing_explicit_period"),
                                   diagnostics=diag, warnings=warn)
        return _not_found_response(conn, operation, [isin_c], mq, reason="period_absent",
                                   detail=f"period {spec.get('label')} not found for the measure", as_of=as_of)
    period_end = spec["end"]
    # Split quality gates.
    doubtful = [r for r in period_rows if r.get("is_doubtful")]
    live = [r for r in period_rows if not r.get("is_doubtful")]
    blocked = [r for r in live if not _measure_allowed(r)]
    allowed = [r for r in live if _measure_allowed(r)]
    if not allowed:
        if blocked:
            first = blocked[0]
            entry = {"match": first.get("measure_match"), "measure_id": first.get("measure_id"),
                     "note": first.get("measure_note"), "printed_name": first.get("metric_raw")}
            reason = measures.block_reason(entry) or "measure_not_same"
            return _not_comparable(operation, reason, detail="measure match is not approved same",
                                   inputs=_provenance_list(blocked[:10], excluded_reason=reason),
                                   diagnostics=[{"code": reason, "measure_match": first.get("measure_match"),
                                                 "note": first.get("measure_note")}])
        if doubtful:
            return _not_comparable(operation, "doubtful_scan_figure",
                                   detail="only doubtful scan figures match the requested period",
                                   inputs=_provenance_list(doubtful[:10], excluded_reason="doubtful_scan_figure"),
                                   warnings=["doubtful_scan_figure"])
        return _not_found_response(conn, operation, [isin_c], mq, reason="period_absent", as_of=as_of)

    # Label-filter helper for basis/scope (nature is fixed per side).
    def side_filter(rows_side):
        passed, filtered = [], []
        for r in rows_side:
            v = align.normalize_fact(r)
            ok = True
            if basis is not None and v.basis != align.norm_basis(basis):
                ok = False
            if scope_kind is not None and (not v.scope_valid or v.scope_kind != store.normalize_scope_kind(scope_kind)):
                ok = False
            if scope_name is not None and v.scope_name != store.norm_label(scope_name):
                ok = False
            if ok:
                passed.append(r)
            else:
                reason = align.filter_mismatch_reason(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name)
                filtered.append({"row": r, "reason": reason or "label_filter_mismatch", "view": v})
        return passed, filtered

    guidance_all = [r for r in allowed if (r.get("nature") or "").lower() == "guidance"]
    projection_rows = [r for r in allowed if (r.get("nature") or "").lower() == "projection"]
    actual_all = [r for r in allowed if (r.get("nature") or "").lower() == "actual"]
    adjusted_rows = [r for r in allowed if (r.get("nature") or "").lower() == "adjusted"]

    guidance_pre_filter, guidance_filtered = side_filter(guidance_all)
    # Eligible company guidance: ends_after_filing true OR filed_date < period_end; filed_date required.
    guidance_eligible, guidance_late, guidance_nofiling = [], [], []
    for r in guidance_pre_filter:
        fdate = store.normalize_filed_date(r.get("filed_date"))
        if not fdate:
            guidance_nofiling.append(r)
            continue
        if bool(r.get("ends_after_filing")) or fdate < period_end:
            guidance_eligible.append(r)
        else:
            guidance_late.append(r)

    if not guidance_eligible:
        extra = [(r, "third-party projection is not company guidance") for r in projection_rows[:4]]
        extra += [(r, "guidance printed after period end") for r in guidance_late[:4]]
        if guidance_filtered and not guidance_eligible:
            # Explicit guidance exists but optional labels exclude it.
            first_reason = guidance_filtered[0]["reason"]
            extra += [(f["row"], first_reason) for f in guidance_filtered[:4]]
            if any(f["reason"] == "missing_explicit_basis" for f in guidance_filtered):
                diag, warn = _record_diagnostics([f["row"] for f in guidance_filtered])
                return _not_comparable(operation, "missing_explicit_basis",
                                       detail="basis label source is deck_default and was ignored",
                                       inputs=_provenance_list(guidance_filtered, excluded_reason="missing_explicit_basis"),
                                       diagnostics=diag, warnings=warn)
            if not projection_rows and not guidance_late:
                return _not_comparable(operation, first_reason,
                                       detail="guidance facts exist but optional label filters exclude them",
                                       inputs=_provenance_list(guidance_filtered, excluded_reason=first_reason))
        if guidance_nofiling and not projection_rows and not guidance_late:
            return _not_comparable(operation, "filed_date_missing",
                                   detail="guidance deck has no filing date",
                                   inputs=_provenance_list(guidance_nofiling, excluded_reason="filed_date_missing"))
        return _not_found_response(
            conn, operation, [isin_c], mq, reason="no_pre_period_guidance",
            detail="no company guidance printed before period close was found"
                   + ("; third-party projection is never substituted" if projection_rows else ""),
            as_of=as_of, extra_support=extra)

    actual_pre_filter, actual_filtered = side_filter(actual_all)
    actual_eligible, actual_pre_close = [], []
    for r in actual_pre_filter:
        fdate = store.normalize_filed_date(r.get("filed_date"))
        if fdate and fdate >= period_end:
            actual_eligible.append(r)
        else:
            actual_pre_close.append(r)

    if not actual_eligible:
        if actual_filtered and not actual_eligible:
            first_reason = actual_filtered[0]["reason"]
            if any(f["reason"] == "missing_explicit_basis" for f in actual_filtered):
                diag, warn = _record_diagnostics([f["row"] for f in actual_filtered])
                return _not_comparable(operation, "missing_explicit_basis",
                                       detail="basis label source is deck_default and was ignored",
                                       inputs=_provenance_list(actual_filtered, excluded_reason="missing_explicit_basis"),
                                       diagnostics=diag, warnings=warn)
            if not actual_pre_close and not adjusted_rows:
                return _not_comparable(operation, first_reason,
                                       detail="actual facts exist but optional label filters exclude them",
                                       inputs=_provenance_list(actual_filtered, excluded_reason=first_reason))
        if actual_pre_close and not adjusted_rows:
            return _not_found_response(
                conn, operation, [isin_c], mq, reason="no_post_period_actual",
                detail="only actual facts filed before period close were found",
                as_of=as_of, extra_support=[(r, "actual printed before period close") for r in actual_pre_close[:5]])
        if adjusted_rows and not actual_pre_close:
            return _not_comparable(
                operation, "nature_mismatch",
                detail="only adjusted figures exist; guidance_vs_actual pairs against unadjusted actual",
                inputs=_provenance_list(adjusted_rows[:10], excluded_reason="nature_mismatch"),
                warnings=["nature_mismatch"])
        return _not_found_response(conn, operation, [isin_c], mq, reason="no_post_period_actual",
                                   detail="no actual printed on/after period close was found", as_of=as_of)

    g_pit = align.pit_groups(guidance_eligible, as_of=as_of)
    a_pit = align.pit_groups(actual_eligible, as_of=as_of)
    g_conflict = align.pit_conflict_rows(g_pit)
    a_conflict = align.pit_conflict_rows(a_pit)
    if g_conflict or a_conflict:
        conflicting = g_conflict + [r for r in a_conflict if r not in g_conflict]
        return _not_comparable(
            operation, "ambiguous_same_deck_facts",
            detail="conflicting guidance/actual facts for the same measure/period/labels in one deck",
            inputs=_provenance_list(conflicting, excluded_reason="ambiguous_same_deck_facts",
                                    limit=max(1, len(conflicting))),
            conflicts=["ambiguous_same_deck_facts"], warnings=["ambiguous_same_deck_facts"])
    g_groups = [_finalize_group(g) for g in g_pit["groups"] if not g.get("conflict")]
    a_groups = [_finalize_group(g) for g in a_pit["groups"] if not g.get("conflict")]
    if not g_groups:
        reasons = sorted({x["reason"] for x in g_pit["rejected"]})
        if all(r == "after_as_of" for r in reasons):
            return _not_found_response(conn, operation, [isin_c], mq, reason="no_decks_filed_by_as_of", as_of=as_of)
        return _not_comparable(operation, "no_pre_period_guidance", detail=f"guidance rows rejected: {reasons}",
                               inputs=_provenance_list([x["row"] for x in g_pit["rejected"][:10]],
                                                       excluded_reason="no_pre_period_guidance"))
    if not a_groups:
        reasons = sorted({x["reason"] for x in a_pit["rejected"]})
        if all(r == "after_as_of" for r in reasons):
            return _not_found_response(conn, operation, [isin_c], mq, reason="no_decks_filed_by_as_of", as_of=as_of)
        return _not_found_response(conn, operation, [isin_c], mq, reason="no_post_period_actual",
                                   detail=f"actual rows rejected: {reasons}", as_of=as_of)

    def check_g_pair(gv: align.FactView, av: align.FactView) -> dict:
        conflicts, details, gv2, av2, fx_infos = [], {}, gv, av, []
        if gv.error:
            conflicts.append(gv.error)
        if av.error:
            conflicts.append(av.error)
        if not gv.error and not av.error and gv.dimension in ("money", "money_per_unit") and av.dimension in ("money", "money_per_unit"):
            if gv.currency != av.currency:
                target = gv.currency or av.currency
                if target:
                    if gv.currency != target:
                        conv, info, err = align.apply_fx_view(gv, target, fx_rates)
                        if err:
                            conflicts.append(err)
                        else:
                            gv2 = conv
                            if info:
                                fx_infos.append(info)
                    if av.currency != target:
                        conv, info, err = align.apply_fx_view(av, target, fx_rates)
                        if err:
                            conflicts.append(err)
                        else:
                            av2 = conv
                            if info:
                                fx_infos.append(info)
        res = align.check_pair(gv2, av2, entity_mode="same", period_mode="equal", allow_nature_pair=True)
        for c in res["conflicts"]:
            if c not in conflicts:
                conflicts.append(c)
                if c in res["details"]:
                    details[c] = res["details"][c]
        return {"conflicts": conflicts, "details": details, "g_view": gv2, "a_view": av2, "fx": fx_infos}

    compatible = []
    all_pairs = []
    for g in g_groups:
        for a in a_groups:
            res = check_g_pair(g["view"], a["view"])
            all_pairs.append((g, a, res))
            if not res["conflicts"]:
                compatible.append((g, a, res))
    if len(compatible) > 1:
        entries = []
        for g in g_groups:
            entries.append({"row": g["winner"], "view": g["view"]})
        for a in a_groups:
            entries.append({"row": a["winner"], "view": a["view"]})
        return _not_comparable(operation, "ambiguous_alignment",
                               detail=f"{len(compatible)} guidance/actual label profiles align; specify basis and scope",
                               inputs=_provenance_list(entries), conflicts=["ambiguous_alignment"])
    if not compatible:
        g, a, res = all_pairs[0]
        reason = res["conflicts"][0] if res["conflicts"] else "ambiguous_alignment"
        diag, warn = _record_diagnostics([g["view"], a["view"]])
        entries = [{"row": g["winner"], "view": res["g_view"]}, {"row": a["winner"], "view": res["a_view"]}]
        if len(g_groups) > 1 or len(a_groups) > 1:
            entries = [{"row": x["winner"], "view": x["view"]} for x in g_groups] + [{"row": x["winner"], "view": x["view"]} for x in a_groups]
        return _not_comparable(operation, reason, detail=res["details"].get(reason, ""),
                               conflicts=res["conflicts"] or [reason],
                               inputs=_provenance_list(entries, excluded_reason=reason if reason.startswith("missing_explicit") else None),
                               diagnostics=diag, warnings=warn)
    g, a, res = compatible[0]
    gv, av = res["g_view"], res["a_view"]
    if gv.error or av.error:
        err = gv.error or av.error
        diag, warn = _record_diagnostics([gv, av])
        return _not_comparable(operation, err, detail=gv.error_detail or av.error_detail or "",
                               inputs=_provenance_list([{"row": g["winner"], "view": gv}, {"row": a["winner"], "view": av}]),
                               diagnostics=diag, warnings=warn)
    ss = _check_sign_sensitive(operation, [{"view": gv}, {"view": av}])
    if ss:
        return ss
    restatements = list(g.get("restatements", [])) + list(a.get("restatements", []))
    warnings = []
    for w in list(g.get("warnings") or []) + list(a.get("warnings") or []):
        if w not in warnings:
            warnings.append(w)
    if gv.dimension in ("money", "money_per_unit") and av.dimension in ("money", "money_per_unit") and gv.currency != av.currency and res["fx"]:
        for info in res["fx"]:
            warnings.append(f"fx_converted:{info['from_currency']}/{info['to_currency']}={info['rate']}")
    p_label = periods.period_label(gv.period_type, gv.period_start, gv.period_end)
    variance = av.value - gv.value
    unit_out, pct_warn = _delta_unit(av.unit, av.unit_family)
    if pct_warn and pct_warn not in warnings:
        warnings.append(pct_warn)
    if gv.value == 0:
        beat_pct = None
        warnings.append("undefined_math:guidance_zero")
    else:
        with localcontext() as ctx:
            ctx.prec = units.PREC
            beat_pct = variance / abs(gv.value) * Decimal(100)
    if variance > 0:
        outcome = "beat"
    elif variance < 0:
        outcome = "miss"
    else:
        outcome = "met"
    g_metric = g["group"]["winner"].get("metric_raw") if "group" in g else g["winner"].get("metric_raw")
    a_metric = a["group"]["winner"].get("metric_raw") if "group" in a else a["winner"].get("metric_raw")
    formula = (f"{measure} {p_label}: actual {_fmt(av.value)} {av.unit} - guidance {_fmt(gv.value)} {gv.unit} "
               f"= {_fmt(variance)} {unit_out}")
    if beat_pct is not None:
        formula += f"; variance = {_fmt(beat_pct)}% of guidance ({outcome})"
    else:
        formula += f"; beat/miss % undefined (guidance is zero); outcome {outcome}"
    inputs = [
        align.provenance(g["winner"], gv, role="guidance", side="guidance"),
        align.provenance(a["winner"], av, role="actual", side="actual"),
    ]
    diag, dwarn = _record_diagnostics([gv, av])
    for w in dwarn:
        if w not in warnings:
            warnings.append(w)
    sides = {
        "guidance": {"value": gv.value, "unit": gv.unit, "period": p_label, "nature": gv.nature,
                     "deck_sha256": g["winner"].get("sha256"), "filed_date": g["winner"].get("filed_date"),
                     "page": g["winner"].get("page"), "metric_raw": g_metric},
        "actual": {"value": av.value, "unit": av.unit, "period": p_label, "nature": av.nature,
                   "deck_sha256": a["winner"].get("sha256"), "filed_date": a["winner"].get("filed_date"),
                   "page": a["winner"].get("page"), "metric_raw": a_metric},
    }
    return _response(
        operation, ANSWERED, formula=formula, value=variance, unit=unit_out,
        restatements=restatements, warnings=warnings, inputs=inputs, diagnostics=diag,
        variance=variance, beat_miss_pct=beat_pct, outcome=outcome,
        sides=sides, period=p_label, period_end=period_end)


# ------------------------------------------------------------------ quarter diff

def _find_deck(conn: sqlite3.Connection, ref, as_of: str | None = None) -> tuple[dict | None, str | None]:
    s = str(ref or "").strip().lower()
    if not s:
        return None, "empty reference"
    rows = store.fetch_decks(conn, shas=[s], as_of=as_of)
    if rows:
        return rows[0], None
    if 6 <= len(s) < 64:
        cur = conn.cursor()
        cur.row_factory = sqlite3.Row
        cand = [str(r[0]) for r in cur.execute(
            "SELECT sha256 FROM deck WHERE sha256 LIKE ? ORDER BY sha256 LIMIT 4", (s + "%",)).fetchall()]
        got = store.fetch_decks(conn, shas=cand, as_of=as_of) if cand else []
        if as_of is not None:
            got = [d for d in got if d.get("filed_date") and store.deck_known_by(d["filed_date"], as_of)]
        if len(got) == 1:
            return got[0], None
        if len(got) > 1:
            return None, "ambiguous sha prefix"
    return None, "deck not found"


def _text_diff(conn: sqlite3.Connection, sha_a: str, sha_b: str) -> dict:
    def pages(sha):
        return store.query(conn, "SELECT page, slide_heading, read_source, text FROM page_text WHERE sha256=? ORDER BY page", (sha,))

    pa, pb = pages(sha_a), pages(sha_b)
    if not pa and not pb:
        return {"text_diffs": [], "pages_only_in_a": [], "pages_only_in_b": []}

    def by_heading(rows):
        d = defaultdict(list)
        empty = []
        for r in rows:
            heading = (r.get("slide_heading") or "").strip()
            if heading:
                d[heading].append(r)
            else:
                empty.append(r)
        return d, empty

    ha, ea = by_heading(pa)
    hb, eb = by_heading(pb)

    def lines_of(rows):
        out = []
        for r in rows:
            for ln in str(r.get("text") or "").splitlines():
                s = " ".join(ln.split())
                if len(s) >= 4 and re.search(r"[A-Za-z]", s) and s not in out:
                    out.append(s)
        return out

    diffs = []
    for heading in sorted(set(ha) & set(hb)):
        la, lb = lines_of(ha[heading]), lines_of(hb[heading])
        sa, sb = set(la), set(lb)
        only_a = [x for x in la if x not in sb][:15]
        only_b = [x for x in lb if x not in sa][:15]
        if only_a or only_b:
            diffs.append({
                "slide_heading": heading,
                "a_page": ha[heading][0].get("page"), "b_page": hb[heading][0].get("page"),
                "only_a": only_a, "only_b": only_b,
            })
    only_a_headings = sorted(set(ha) - set(hb))
    only_b_headings = sorted(set(hb) - set(ha))

    def page_summary(rows):
        return [{"page": r.get("page"), "slide_heading": r.get("slide_heading"),
                 "snippet": " ".join(str(r.get("text") or "").split())[:240]} for r in rows[:10]]

    pages_only_a = page_summary([r for h in only_a_headings for r in ha[h]] + ea)
    pages_only_b = page_summary([r for h in only_b_headings for r in hb[h]] + eb)
    return {"text_diffs": diffs[:20], "pages_only_in_a": pages_only_a, "pages_only_in_b": pages_only_b}


def quarter_diff(conn: sqlite3.Connection, *, isin=None, deck_a=None, deck_b=None, measure=None, basis=None,
                 scope_kind=None, scope_name=None, nature="actual", text_query=None, as_of=None,
                 fx_rates=None) -> dict:
    operation = "quarter_diff"
    da = db = None
    if deck_a:
        da, err = _find_deck(conn, deck_a, as_of=as_of)
        if da is None:
            return _not_found_response(conn, operation, [store.resolve_isin_argument(conn, isin)] if isin else [],
                                       resolve_measure_query(conn, measure) if measure else None,
                                       reason="deck_not_found", detail=f"deck_a: {err}", as_of=as_of)
    if deck_b:
        db, err = _find_deck(conn, deck_b, as_of=as_of)
        if db is None:
            return _not_found_response(conn, operation, [store.resolve_isin_argument(conn, isin)] if isin else [],
                                       resolve_measure_query(conn, measure) if measure else None,
                                       reason="deck_not_found", detail=f"deck_b: {err}", as_of=as_of)
    if isin is None:
        if da and db and da.get("isin") and da.get("isin") == db.get("isin"):
            isin_c = da["isin"]
        elif da and da.get("isin"):
            isin_c = da["isin"]
        else:
            return _not_comparable(operation, "isin_required", detail="quarter_diff needs isin or two decks with an ISIN")
    else:
        isin_c = store.resolve_isin_argument(conn, isin)
    if da is None and db is None:
        decks = store.fetch_decks(conn, isins=[isin_c], as_of=as_of)
        if len(decks) < 2:
            return _not_found_response(
                conn, operation, [isin_c], resolve_measure_query(conn, measure) if measure else None,
                reason="fewer_than_two_decks", detail=f"{isin_c} has {len(decks)} deck(s) filed <= as_of",
                as_of=as_of, searched_shas=[d["sha256"] for d in decks])
        da, db = decks[-2], decks[-1]
    elif da is None or db is None:
        given = da or db
        decks = store.fetch_decks(conn, isins=[given.get("isin") or isin_c], as_of=as_of)
        others = [d for d in decks if d["sha256"] != given["sha256"]]
        if not others:
            return _not_found_response(conn, operation, [isin_c],
                                       resolve_measure_query(conn, measure) if measure else None,
                                       reason="fewer_than_two_decks", detail="no second deck for comparison",
                                       as_of=as_of, searched_shas=[d["sha256"] for d in decks])
        if da is None:
            da = others[-1]
        else:
            db = others[-1]
    sha_a, sha_b = da["sha256"], db["sha256"]
    if sha_a == sha_b:
        return _not_comparable(operation, "same_deck", detail="deck_a and deck_b are the same deck")
    for d in (da, db):
        if d.get("isin") and d["isin"] != isin_c:
            return _not_comparable(operation, "entity_mismatch",
                                   detail=f"deck {d['sha256'][:12]} belongs to {d['isin']}, not {isin_c}")
    mq = resolve_measure_query(conn, measure) if measure else None
    if mq and mq["kind"] == "blocked":
        return _measure_blocked_response(conn, operation, [isin_c], mq, as_of=as_of)
    rows = store.fetch_facts(conn, shas=[sha_a, sha_b], as_of=as_of)
    rows_a = [r for r in rows if r["sha256"] == sha_a]
    rows_b = [r for r in rows if r["sha256"] == sha_b]
    text = _text_diff(conn, sha_a, sha_b)
    text_hits = []
    if text_query:
        hits = store.search_page_text(conn, [sha_a, sha_b], text_query, limit=8)
        for h in hits:
            side = "a" if h["sha256"] == sha_a else "b"
            text_hits.append({**h, "deck": side})
    base_extra = {
        "deck_a": {"sha256": sha_a, "filed_date": da.get("filed_date"), "deck_header": da.get("deck_header")},
        "deck_b": {"sha256": sha_b, "filed_date": db.get("filed_date"), "deck_header": db.get("deck_header")},
    }

    def split_side(side_rows, spec_filter=None):
        rows_side = side_rows
        if mq is not None:
            rows_side = [r for r in rows_side if _row_matches_measure(r, mq)]
        if not rows_side:
            return None, "measure_absent", []
        doubtful = [r for r in rows_side if r.get("is_doubtful")]
        live = [r for r in rows_side if not r.get("is_doubtful")]
        blocked = [r for r in live if not _measure_allowed(r)]
        allowed = [r for r in live if _measure_allowed(r)]
        if not allowed:
            if blocked:
                return None, "measure_not_same", blocked
            if doubtful:
                return None, "doubtful_scan_figure", doubtful
            return None, "measure_absent", []
        passed, filtered = [], []
        for r in allowed:
            v = align.normalize_fact(r)
            if _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                passed.append({"row": r, "view": v})
            else:
                reason = align.filter_mismatch_reason(v, basis=basis, scope_kind=scope_kind,
                                                      scope_name=scope_name, nature=nature)
                filtered.append({"row": r, "view": v, "reason": reason or "label_filter_mismatch"})
        if not passed:
            if doubtful:
                return None, "doubtful_scan_figure", doubtful
            if filtered:
                return None, filtered[0]["reason"], filtered
            return None, "measure_absent", []
        return {"passed": passed, "filtered": filtered, "blocked": blocked, "doubtful": doubtful}, None, []

    if measure:
        res_a, err_a, ev_a = split_side(rows_a)
        res_b, err_b, ev_b = split_side(rows_b)
        if err_a or err_b:
            side, err, ev = ("a", err_a, ev_a) if err_a else ("b", err_b, ev_b)
            if err in ("measure_absent",):
                return _not_found_response(conn, operation, [isin_c], mq, reason="measure_absent",
                                           detail=f"measure not found in deck {side} ({base_extra['deck_' + side]['sha256'][:12]})",
                                           searched_shas=[sha_a, sha_b], as_of=as_of)
            diag, warn = _record_diagnostics(ev[:10]) if ev else ([], [])
            reason = err
            if err in ("doubtful_scan_figure", "measure_not_same", "basis_missing", "basis_mismatch",
                       "missing_explicit_basis", "missing_explicit_period", "missing_explicit_scale",
                       "scope_missing", "scope_mismatch", "nature_missing", "nature_mismatch",
                       "period_not_alignable", "filed_date_missing") or err in {
                       r for r in [(ev[0].get("reason") if ev and isinstance(ev[0], dict) and "reason" in ev[0] else None)] if r}:
                return _not_comparable(
                    operation, reason, detail=f"deck {side} facts cannot be aligned ({reason})",
                    inputs=_provenance_list(ev[:10] if ev else [], excluded_reason=reason),
                    diagnostics=diag, warnings=warn)
            return _not_comparable(operation, reason, detail=f"deck {side}: {reason}",
                                   inputs=_provenance_list(ev[:10] if ev else [], excluded_reason=reason))
        # Sign-sensitive printed measures fail closed before any period/profile selection.
        ss = _check_sign_sensitive(operation, [{"view": it["view"]} for it in res_a["passed"] + res_b["passed"]])
        if ss:
            return ss
        # Same-deck company-scope conflicts must fail closed with ALL conflicting rows.
        side_conflicts = _side_company_conflicts(res_a["passed"]) + _side_company_conflicts(res_b["passed"])
        if side_conflicts:
            entries = []
            for group in side_conflicts:
                for item in group:
                    entries.append({"row": item["row"], "view": item["view"]})
            return _not_comparable(
                operation, "ambiguous_same_deck_facts",
                detail="conflicting company-scope facts for the same measure/period in one deck; refusing to pick a page silently",
                inputs=_provenance_list(entries, excluded_reason="ambiguous_same_deck_facts", limit=max(1, len(entries))),
                conflicts=["ambiguous_same_deck_facts"], warnings=["ambiguous_same_deck_facts"])

        # choose representative per profile in each deck
        def group_profiles(passed):
            pm = {}
            for item in passed:
                v = item["view"]
                scope_kind_v = v.scope_kind or ""
                scope_name_v = v.scope_name or ""
                key = (v.measure_key, v.measure_family or v.unit_family or "", v.nature or "", v.basis or "",
                       scope_kind_v, scope_name_v, v.period_type or "", v.period_end or "")
                if key in pm:
                    old = pm[key]
                    if (item["row"].get("page") or 0, item["row"].get("id") or 0) > (old["row"].get("page") or 0, old["row"].get("id") or 0):
                        pm[key] = item
                else:
                    pm[key] = item
            return pm

        pma, pmb = group_profiles(res_a["passed"]), group_profiles(res_b["passed"])
        compatible, all_pairs = [], []
        for pa_key in sorted(pma, key=lambda x: repr(x)):
            for pb_key in sorted(pmb, key=lambda x: repr(x)):
                ia, ib = pma[pa_key], pmb[pb_key]
                cv, dv = ia["view"], ib["view"]
                if cv.error or dv.error:
                    res = {"conflicts": [cv.error or dv.error], "details": {}, "a_view": cv, "b_view": dv, "fx": []}
                else:
                    al = _align_views([cv, dv], fx_rates=fx_rates, entity_mode="same", period_mode="type_only")
                    res = {"conflicts": al["conflicts"], "details": al["details"],
                           "a_view": al["views"][0], "b_view": al["views"][1], "fx": al["fx"]}
                all_pairs.append((ia, ib, res))
                if not res["conflicts"]:
                    compatible.append((ia, ib, res))
        if len(compatible) > 1:
            return _not_comparable(operation, "ambiguous_alignment",
                                   detail=f"{len(compatible)} label profiles match across the two decks",
                                   inputs=_provenance_list([x for p in all_pairs for x in ({"row": p[0]["row"], "view": p[0]["view"]},
                                                                                           {"row": p[1]["row"], "view": p[1]["view"]})]),
                                   conflicts=["ambiguous_alignment"])
        if not compatible:
            ia, ib, res = all_pairs[0]
            reason = res["conflicts"][0] if res["conflicts"] else "ambiguous_alignment"
            diag, warn = _record_diagnostics([res["a_view"], res["b_view"]])
            return _not_comparable(
                operation, reason, detail=res["details"].get(reason, ""),
                conflicts=res["conflicts"] or [reason],
                inputs=_provenance_list([{"row": ia["row"], "view": res["a_view"]},
                                         {"row": ib["row"], "view": res["b_view"]}], excluded_reason=reason),
                diagnostics=diag, warnings=warn)
        ia, ib, res = compatible[0]
        av, bv = res["a_view"], res["b_view"]
        if av.value is None or bv.value is None:
            return _not_comparable(operation, "normalization_error", detail="normalised value missing",
                                   inputs=_provenance_list([{"row": ia["row"], "view": av}, {"row": ib["row"], "view": bv}]))
        ss = _check_sign_sensitive(operation, [{"view": av}, {"view": bv}])
        if ss:
            return ss
        delta_val = bv.value - av.value
        out_unit, warn = _delta_unit(bv.unit, bv.unit_family)
        warnings = ["duplicate_profile_group"] if False else []
        if warn and warn not in warnings:
            warnings.append(warn)
        growth_pct = None
        if av.value == 0:
            warnings.append("undefined_math:base_zero")
        else:
            growth_pct = delta_val / abs(av.value) * Decimal(100)
        pa_label = periods.period_label(av.period_type, av.period_start, av.period_end)
        pb_label = periods.period_label(bv.period_type, bv.period_start, bv.period_end)
        metric_label = ia["row"].get("metric_raw") or ib["row"].get("metric_raw")
        formula = (f"{metric_label}: deck B {pb_label} {_fmt(bv.value)} {bv.unit} - deck A {pa_label} "
                   f"{_fmt(av.value)} {av.unit} = {_fmt(delta_val)} {out_unit}")
        item = {
            "metric_raw": metric_label, "measure_id": ia["row"].get("measure_id"),
            "period_a": pa_label, "period_b": pb_label, "value_a": av.value, "value_b": bv.value,
            "unit_a": av.unit, "unit_b": bv.unit, "delta": delta_val, "delta_unit": out_unit,
            "growth_pct": growth_pct, "formula": formula,
        }
        inputs = [
            align.provenance(ia["row"], av, role="deck_a", side="a"),
            align.provenance(ib["row"], bv, role="deck_b", side="b"),
        ]
        diag, dwarn = _record_diagnostics([av, bv])
        for w in dwarn:
            if w not in warnings:
                warnings.append(w)
        for info in res.get("fx") or []:
            warnings.append(f"fx_converted:{info['from_currency']}/{info['to_currency']}={info['rate']}")
        return _response(operation, ANSWERED, formula=formula, value=delta_val, unit=out_unit,
                         restatements=[], warnings=warnings, inputs=inputs, diagnostics=diag,
                         matched=[item], added=[], dropped=[], excluded=[],
                         text_diffs=text["text_diffs"], pages_only_in_a=text["pages_only_in_a"],
                         pages_only_in_b=text["pages_only_in_b"], text_hits=text_hits, **base_extra)

    # No measure filter: compare all approved-same measures across the two decks.
    warnings: list[str] = []
    res_a, err_a, ev_a = split_side(rows_a)
    res_b, err_b, ev_b = split_side(rows_b)
    if err_a or err_b:
        if (err_a == "measure_absent" and err_b == "measure_absent") or (err_a == "measure_absent" and res_b is None) or (err_b == "measure_absent" and res_a is None):
            # only one deck lacks usable facts; build from the other if possible
            pass
    warnings_blocked = []
    blocked_total = 0

    def facts_by_key(side_rows, side_label):
        nonlocal blocked_total
        eligible = []
        for r in side_rows:
            if r.get("is_doubtful"):
                continue
            v = align.normalize_fact(r)
            if not _measure_allowed(r):
                blocked_total += 1
                continue
            if not _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                continue
            eligible.append({"row": r, "view": v, "side": side_label})
        # Same-deck company-scope conflicts (differing scope_name, or differing values within one basis /
        # a mixed missing+explicit basis for the same scope_name) are excluded with ALL conflicting rows.
        # Explicit consolidated vs explicit standalone with the same scope_name stays clean.
        records = []
        for it in eligible:
            v = it["view"]
            if store.normalize_scope_kind(v.scope_kind) != "company":
                continue
            records.append({
                "bucket": (v.measure_key, v.measure_family or v.unit_family or "", v.period_type or "",
                           v.period_end or "", v.nature or ""),
                "scope_name": v.scope_name or "",
                "basis": v.basis or "",
                "value_key": align.fact_value_key(it["row"]),
                "item": it,
            })
        company_conflicts = align.company_conflict_groups(records)
        conflict_ids = {id(it) for group in company_conflicts for it in group}
        items_by_key = {}
        for it in eligible:
            if id(it) in conflict_ids:
                continue
            v = it["view"]
            sk = v.scope_kind or ""
            sn = v.scope_name or ""
            # period_type is part of the identity: FY25 and Q3/Q4 quarter periods are different keys.
            key = (v.measure_key, v.basis or "", sk, sn, v.nature or "", v.period_type)
            items_by_key.setdefault(key, []).append({**it, "key": key})
        grouped = {}
        conflicts = []
        for k, group_items in items_by_key.items():
            if len(group_items) == 1:
                grouped[k] = group_items[0]
                continue
            period_ends = {it["view"].period_end for it in group_items}
            value_keys = {align.fact_value_key(it["row"]) for it in group_items}
            scope_names = {store.norm_label(it["row"].get("scope_name")) for it in group_items}
            if len(period_ends) > 1 or len(value_keys) > 1 or len(scope_names) > 1:
                conflicts.append((k, group_items))
            else:
                grouped[k] = max(group_items, key=lambda it: (it["row"].get("page") or 0, it["row"].get("id") or 0))
        return grouped, conflicts, company_conflicts

    ka, conflicts_a, company_a = facts_by_key(rows_a, "a") if res_a is not None else facts_by_key(rows_a, "a")
    kb, conflicts_b, company_b = facts_by_key(rows_b, "b") if res_b is not None else facts_by_key(rows_b, "b")
    if blocked_total and "non_same_measures_skipped" not in warnings:
        warnings.append("non_same_measures_skipped")
    matched, excluded = [], []
    for side_label, company_groups in (("a", company_a), ("b", company_b)):
        for items in company_groups:
            excluded.append({
                "metric_raw": items[0]["row"].get("metric_raw"),
                "measure_id": items[0]["row"].get("measure_id"),
                "reason": "ambiguous_same_deck_facts",
                "detail": "conflicting company-scope rows in one deck for the same period; refusing to pick by page order",
                "conflicts": ["ambiguous_same_deck_facts"],
                "inputs": _provenance_list(
                    [{"row": it["row"], "view": it["view"]} for it in items],
                    excluded_reason="ambiguous_same_deck_facts", limit=max(1, len(items))),
            })
    for side_label, conflict_list in (("a", conflicts_a), ("b", conflicts_b)):
        for key, items in conflict_list:
            excluded.append({
                "metric_raw": items[0]["row"].get("metric_raw"),
                "measure_id": items[0]["row"].get("measure_id"),
                "reason": "ambiguous_same_deck_facts",
                "detail": "conflicting rows in one deck for the same period type/scope; refusing to pick by page order",
                "conflicts": ["ambiguous_same_deck_facts"],
                "inputs": _provenance_list(
                    [{"row": it["row"], "view": it["view"]} for it in items],
                    excluded_reason="ambiguous_same_deck_facts", limit=max(1, len(items))),
            })
    for key in sorted(set(ka) & set(kb), key=lambda x: repr(x)):
        ia, ib = ka[key], kb[key]
        av, bv = ia["view"], ib["view"]
        if av.error or bv.error:
            reason = av.error or bv.error
            excluded.append({"measure": ia["row"].get("metric_raw"), "reason": reason,
                             "inputs": _provenance_list([{"row": ia["row"], "view": av},
                                                         {"row": ib["row"], "view": bv}], excluded_reason=reason)})
            continue
        if av.period_type in periods.UNALIGNABLE_TYPES or bv.period_type in periods.UNALIGNABLE_TYPES or not av.period_alignable or not bv.period_alignable:
            reason = "missing_explicit_period" if (align.is_deck_default(ia["row"].get("period_source")) or align.is_deck_default(ib["row"].get("period_source"))) else "period_type_mismatch"
            excluded.append({"measure": ia["row"].get("metric_raw"), "reason": reason,
                             "inputs": _provenance_list([{"row": ia["row"], "view": av},
                                                         {"row": ib["row"], "view": bv}], excluded_reason=reason)})
            continue
        al = _align_views([av, bv], fx_rates=fx_rates, entity_mode="same", period_mode="type_only")
        if al["conflicts"]:
            reason = al["conflicts"][0]
            excluded.append({"measure": ia["row"].get("metric_raw"), "reason": reason,
                             "conflicts": al["conflicts"],
                             "inputs": _provenance_list([{"row": ia["row"], "view": al["views"][0]},
                                                         {"row": ib["row"], "view": al["views"][1]}], excluded_reason=reason)})
            continue
        av2, bv2 = al["views"]
        ss = _check_sign_sensitive(operation, [{"view": av2}, {"view": bv2}])
        if ss:
            # Fail closed for this measure only; unaffected measures stay in matched/added/dropped.
            excluded.append({
                "metric_raw": ia["row"].get("metric_raw"),
                "measure_id": ia["row"].get("measure_id"),
                "reason": "sign_convention_unverified",
                "detail": ss.get("detail", ""),
                "conflicts": ["sign_convention_unverified"],
                "inputs": _provenance_list(
                    [{"row": ia["row"], "view": av2}, {"row": ib["row"], "view": bv2}],
                    excluded_reason="sign_convention_unverified"),
            })
            continue
        delta_val = bv2.value - av2.value
        out_unit, _ = _delta_unit(bv2.unit, bv2.unit_family)
        growth = (delta_val / abs(av2.value) * Decimal(100)) if av2.value not in (0, None) else None
        pa_label = periods.period_label(av2.period_type, av2.period_start, av2.period_end)
        pb_label = periods.period_label(bv2.period_type, bv2.period_start, bv2.period_end)
        matched.append({
            "metric_raw": ia["row"].get("metric_raw"), "measure_id": ia["row"].get("measure_id"),
            "scope_kind": av2.scope_kind, "scope_name": av2.scope_name, "basis": av2.basis,
            "nature": av2.nature, "period_a": pa_label, "period_b": pb_label,
            "value_a": av2.value, "value_b": bv2.value, "unit": bv2.unit,
            "delta": delta_val, "delta_unit": out_unit, "growth_pct": growth,
            "inputs": [align.provenance(ia["row"], av2, role="deck_a", side="a"),
                       align.provenance(ib["row"], bv2, role="deck_b", side="b")],
        })

    def summary(it):
        v = it["view"]
        return {
            "metric_raw": it["row"].get("metric_raw"), "measure_id": it["row"].get("measure_id"),
            "value": v.value, "unit": v.unit, "period": periods.period_label(v.period_type, v.period_start, v.period_end),
            "basis": v.basis, "scope_kind": v.scope_kind, "scope_name": v.scope_name, "nature": v.nature,
            "deck_sha256": it["row"].get("sha256"), "page": it["row"].get("page"),
            "provenance": align.provenance(it["row"], v),
        }

    added = [summary(kb[k]) for k in sorted(set(kb) - set(ka), key=lambda x: repr(x))]
    dropped = [summary(ka[k]) for k in sorted(set(ka) - set(kb), key=lambda x: repr(x))]
    if not matched and not added and not dropped:
        sign_excl = [e for e in excluded if e.get("reason") == "sign_convention_unverified"]
        if sign_excl:
            sign_inputs = []
            for e in sign_excl:
                sign_inputs.extend(e.get("inputs") or [])
            return _not_comparable(
                operation, "sign_convention_unverified",
                detail="printed sign convention (e.g. (Increase)/Decrease in inventories) must be checked before cross-deck comparison",
                inputs=sign_inputs, warnings=["sign_convention_unverified"], excluded=excluded,
                text_diffs=text["text_diffs"], pages_only_in_a=text["pages_only_in_a"],
                pages_only_in_b=text["pages_only_in_b"], text_hits=text_hits, **base_extra)
    if not matched and not added and not dropped and not excluded and not text["text_diffs"] and not text["pages_only_in_a"] and not text["pages_only_in_b"] and not text_hits:
        return _not_found_response(conn, operation, [isin_c], mq, reason="measure_or_period_absent",
                                   detail="no approved-same facts or text changes found in the two decks",
                                   searched_shas=[sha_a, sha_b], as_of=as_of)
    flat_inputs = []
    for m in matched:
        flat_inputs += m["inputs"]
    if not flat_inputs:
        # include added/dropped provenance so operands remain visible
        for it in list(added)[:5] + list(dropped)[:5]:
            p = dict(it["provenance"])
            flat_inputs.append(p)
    formula = (f"quarter_diff {da.get('deck_header') or sha_a[:12]} ({da.get('filed_date')}) -> "
               f"{db.get('deck_header') or sha_b[:12]} ({db.get('filed_date')}): "
               f"{len(matched)} matched, {len(added)} added, {len(dropped)} dropped, {len(excluded)} excluded")
    if not matched and not added and not dropped and not excluded:
        formula += "; text differences only"
    return _response(operation, ANSWERED, formula=formula, value=matched, unit=None,
                     restatements=[], warnings=warnings, inputs=flat_inputs,
                     diagnostics=[], matched=matched, added=added, dropped=dropped, excluded=excluded,
                     text_diffs=text["text_diffs"], pages_only_in_a=text["pages_only_in_a"],
                     pages_only_in_b=text["pages_only_in_b"], text_hits=text_hits, **base_extra)


# ------------------------------------------------------------------ peer compare / rank

def _pair_with_fx(a: align.FactView, b: align.FactView, *, fx_rates=None, entity_mode="peer",
                  period_mode="type_only", check_measure=True, check_unit=True, check_scope=True,
                  allow_unmapped_peer=False, allow_part_whole_scope=False) -> dict:
    conflicts, details = [], {}
    a2, b2, fx_infos = a, b, []
    for v in (a, b):
        if v.error and v.error not in conflicts:
            conflicts.append(v.error)
    if not conflicts and check_unit:
        money_a = a.dimension in ("money", "money_per_unit") and a.currency
        money_b = b.dimension in ("money", "money_per_unit") and b.currency
        if money_a and money_b and a.currency != b.currency:
            target = a.currency
            if fx_rates:
                a2, info_a, err_a = align.apply_fx_view(a, target, fx_rates)
                b2, info_b, err_b = align.apply_fx_view(b, target, fx_rates)
                if err_a:
                    conflicts.append(err_a)
                if err_b and err_b not in conflicts:
                    conflicts.append(err_b)
                if info_b:
                    fx_infos.append(info_b)
                if info_a:
                    fx_infos.append(info_a)
            else:
                conflicts.append("currency_mismatch")
    res = align.check_pair(a2, b2, entity_mode=entity_mode, period_mode=period_mode,
                           allow_unmapped_peer=allow_unmapped_peer, check_measure=check_measure,
                           check_unit=check_unit, check_scope=check_scope,
                           allow_part_whole_scope=allow_part_whole_scope)
    for c in res["conflicts"]:
        if c not in conflicts:
            conflicts.append(c)
            if c in res["details"]:
                details[c] = res["details"][c]
    return {"conflicts": conflicts, "details": details, "a_view": a2, "b_view": b2, "fx": fx_infos}


def _peer_excluded_entry(isin: str, company_name: str | None, reason: str, *, detail: str = "",
                         rows: list[dict] | None = None, views: list[align.FactView] | None = None,
                         diagnostics: list[dict] | None = None) -> dict:
    inputs = []
    if views:
        for v in views:
            inputs.append(align.provenance(v.row, v, excluded_reason=reason))
    elif rows:
        for r in rows:
            inputs.append(align.provenance(r, excluded_reason=reason))
    return {"isin": isin, "company_name": company_name, "reason": reason, "detail": detail,
            "inputs": inputs, "diagnostics": list(diagnostics or [])}


def _peer_from_slot(rows: list[dict], isin: str, mq: dict, slot: dict, *, basis, scope_kind, scope_name,
                    nature, latest_mode: bool) -> dict:
    """Excluded entry when a peer has no PIT groups for its slot."""
    if slot.get("conflicting_groups"):
        conflicting = []
        seen = set()
        for group in slot["conflicting_groups"]:
            for row in group.get("conflicting") or [group.get("winner")]:
                if row is None:
                    continue
                key = (row.get("sha256"), row.get("page"), row.get("id"), row.get("metric_raw"),
                       row.get("amount_raw"), row.get("scope_name"))
                if key not in seen:
                    seen.add(key)
                    conflicting.append(row)
        return _peer_excluded_entry(
            isin, conflicting[0].get("company_name") if conflicting else None, "ambiguous_same_deck_facts",
            detail="conflicting facts for the same measure/period/labels in one deck",
            rows=conflicting)
    if slot["blocked_measure"]:
        r = slot["blocked_measure"][0]
        entry = {"match": r.get("measure_match"), "measure_id": r.get("measure_id"),
                 "note": r.get("measure_note"), "printed_name": r.get("metric_raw")}
        reason = measures.block_reason(entry) or "measure_not_same"
        return _peer_excluded_entry(isin, r.get("company_name"), reason, detail="measure match is not approved same",
                                    rows=slot["blocked_measure"],
                                    diagnostics=[{"code": reason, "measure_match": r.get("measure_match")}])
    if slot["period_deck_default"]:
        diag, _ = _record_diagnostics(slot["period_deck_default"][:4])
        return _peer_excluded_entry(isin, slot["period_deck_default"][0].get("company_name"),
                                    "missing_explicit_period",
                                    detail="period label source is deck_default and was ignored",
                                    rows=slot["period_deck_default"], diagnostics=diag)
    if slot["doubtful"]:
        return _peer_excluded_entry(isin, slot["doubtful"][0].get("company_name"), "doubtful_scan_figure",
                                    detail="only doubtful scan figure matches", rows=slot["doubtful"])
    if slot["filtered"]:
        reason = slot["filtered"][0]["reason"]
        rows_f = [f["row"] for f in slot["filtered"]]
        diag, _ = _record_diagnostics(rows_f) if reason == "missing_explicit_basis" else ([], [])
        return _peer_excluded_entry(isin, rows_f[0].get("company_name"), reason,
                                    detail="facts exist but optional label filters exclude them",
                                    rows=rows_f, diagnostics=diag)
    if slot["rejected"]:
        reasons = [x["reason"] for x in slot["rejected"]]
        if all(r == "after_as_of" for r in reasons):
            return _peer_excluded_entry(isin, slot["rejected"][0]["row"].get("company_name"), "no_fact_by_as_of",
                                        detail="facts exist only in decks filed after as_of", rows=[])
        if all(r == "filed_date_missing" for r in reasons):
            return _peer_excluded_entry(isin, slot["rejected"][0]["row"].get("company_name"), "filed_date_missing",
                                        detail="deck filing date missing", rows=[x["row"] for x in slot["rejected"]])
        return _peer_excluded_entry(isin, slot["rejected"][0]["row"].get("company_name"), reasons[0],
                                    detail=f"rows rejected by PIT constraints: {sorted(set(reasons))}",
                                    rows=[x["row"] for x in slot["rejected"]])
    if not slot["measure_rows"]:
        return _peer_excluded_entry(isin, None, "measure_absent", detail="measure not found for peer")
    if not slot["period_rows"]:
        if slot.get("unalignable"):
            return _peer_excluded_entry(isin, slot["unalignable"][0].get("company_name"), "period_not_alignable",
                                        detail="period label is year_label/span and not alignable",
                                        rows=slot["unalignable"])
        # include nearest same-measure row provenance as input
        return _peer_excluded_entry(isin, slot["measure_rows"][0].get("company_name"), "period_absent",
                                    detail="requested period/latest period not found for peer",
                                    rows=slot["measure_rows"][:2])
    return _peer_excluded_entry(isin, slot["period_rows"][0].get("company_name"), "measure_or_period_absent",
                                detail="no usable labelled fact for peer", rows=slot["period_rows"][:2])


def _peer_no_spec_entry(rows: list[dict], isin: str, mq: dict, *, basis, scope_kind, scope_name, nature,
                        only_fy: bool, as_of) -> dict:
    if as_of is not None:
        rows = [r for r in rows if _pit_hidden_reason(r, as_of) is None]
    m_rows = [r for r in rows if (r.get("isin") or "") == (isin or "") and _row_matches_measure(r, mq)]
    if not m_rows:
        return _peer_excluded_entry(isin, None, "measure_absent", detail="measure not found for peer")
    doubtful, blocked, filtered, unalignable, deckdef = [], [], [], [], []
    label_ok = []
    for r in m_rows:
        v = align.normalize_fact(r)
        if not _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
            if not r.get("is_doubtful") and _measure_allowed(r):
                filtered.append(r)
            continue
        if r.get("is_doubtful"):
            doubtful.append(r)
            continue
        if not _measure_allowed(r):
            blocked.append(r)
            continue
        if align.is_deck_default(r.get("period_source")):
            deckdef.append(r)
            continue
        if v.period_type in periods.UNALIGNABLE_TYPES:
            unalignable.append(r)
            continue
        label_ok.append(r)
    if blocked:
        r = blocked[0]
        entry = {"match": r.get("measure_match"), "measure_id": r.get("measure_id"),
                 "note": r.get("measure_note"), "printed_name": r.get("metric_raw")}
        reason = measures.block_reason(entry) or "measure_not_same"
        return _peer_excluded_entry(isin, r.get("company_name"), reason, detail="measure match is not approved same",
                                    rows=blocked)
    if deckdef:
        diag, _ = _record_diagnostics(deckdef[:4])
        return _peer_excluded_entry(isin, deckdef[0].get("company_name"), "missing_explicit_period",
                                    detail="period label source is deck_default and was ignored",
                                    rows=deckdef, diagnostics=diag)
    if doubtful:
        return _peer_excluded_entry(isin, doubtful[0].get("company_name"), "doubtful_scan_figure",
                                    detail="only doubtful scan figure matches", rows=doubtful)
    if filtered:
        reason = align.filter_mismatch_reason(align.normalize_fact(filtered[0]), basis=basis, scope_kind=scope_kind,
                                              scope_name=scope_name, nature=nature) or "label_filter_mismatch"
        diag, _ = _record_diagnostics(filtered[:4]) if reason == "missing_explicit_basis" else ([], [])
        return _peer_excluded_entry(isin, filtered[0].get("company_name"), reason,
                                    detail="facts exist but label filters exclude them", rows=filtered, diagnostics=diag)
    if unalignable and not label_ok:
        return _peer_excluded_entry(isin, unalignable[0].get("company_name"), "period_not_alignable",
                                    detail="period label is year_label/span and not alignable", rows=unalignable)
    return _peer_excluded_entry(isin, m_rows[0].get("company_name"), "period_absent",
                                detail="no requested/latest period found for peer", rows=m_rows[:2])


def _peer(conn: sqlite3.Connection, operation: str, *, isins, measure, period=None, basis=None, scope_kind=None,
          scope_name=None, nature="actual", as_of=None, fx_rates=None, allow_latest_fy=False,
          rank: bool = False) -> dict:
    raw_isins = isins if isinstance(isins, (list, tuple)) else [isins]
    resolved = []
    for val in raw_isins:
        ci = store.resolve_isin_argument(conn, val)
        if ci not in resolved:
            resolved.append(ci)
    if len(resolved) < 2:
        mq = resolve_measure_query(conn, measure)
        return _not_found_response(conn, operation, resolved, mq if mq["kind"] != "blocked" else None,
                                   reason="fewer_than_two_peers",
                                   detail="peer comparison needs at least two distinct ISINs", as_of=as_of)
    mq = resolve_measure_query(conn, measure)
    if mq["kind"] == "empty":
        return _not_comparable(operation, "measure_missing", detail="measure is empty")
    if mq["kind"] == "blocked":
        return _measure_blocked_response(conn, operation, resolved, mq, as_of=as_of)
    decks_all = store.fetch_decks(conn, isins=resolved, as_of=as_of)
    if len(decks_all) < 2:
        return _not_found_response(conn, operation, resolved, mq, reason="fewer_than_two_decks",
                                   detail="fewer than two decks across the requested peers",
                                   as_of=as_of, searched_shas=[d["sha256"] for d in decks_all])
    rows = store.fetch_facts(conn, isins=resolved, as_of=as_of)
    latest_mode = period is None or (isinstance(period, str) and period.strip().lower() in ("latest", "latest_fy", "latest fy"))
    only_fy = isinstance(period, str) and period.strip().lower() in ("latest_fy", "latest fy")
    specs_by_peer: dict[str, dict | None] = {}
    if not latest_mode:
        try:
            spec = periods.parse_period_spec(period)
        except ValueError as exc:
            return _not_comparable(operation, "period_spec_invalid", detail=str(exc))
        for ci in resolved:
            specs_by_peer[ci] = spec
    else:
        for ci in resolved:
            cand = []
            for r in rows:
                if (r.get("isin") or "") != ci or not _row_matches_measure(r, mq):
                    continue
                if _pit_hidden_reason(r, as_of):
                    continue
                if r.get("is_doubtful") or not _measure_allowed(r):
                    continue
                v = align.normalize_fact(r)
                if align.is_deck_default(r.get("period_source")):
                    continue
                if not _labels_match(v, basis=basis, scope_kind=scope_kind, scope_name=scope_name, nature=nature):
                    continue
                if only_fy and v.period_type != "year":
                    continue
                if v.period_alignable:
                    cand.append(v)
            if cand:
                best_end = max(v.period_end for v in cand)
                at_end = [v for v in cand if v.period_end == best_end]
                priority = {"year": 0, "nine_months": 1, "half": 2, "quarter": 3, "point": 4}
                chosen_type = sorted({v.period_type for v in at_end}, key=lambda t: priority.get(t, 9))[0]
                chosen_v = next(v for v in at_end if v.period_type == chosen_type)
                specs_by_peer[ci] = {
                    "type": chosen_v.period_type, "start": chosen_v.period_start, "end": chosen_v.period_end,
                    "label": periods.period_label(chosen_v.period_type, chosen_v.period_start, chosen_v.period_end)}
            else:
                specs_by_peer[ci] = None
    excluded: list[dict] = []
    candidates = []
    for ci in resolved:
        spec = specs_by_peer.get(ci)
        if spec is None:
            excluded.append(_peer_no_spec_entry(rows, ci, mq, basis=basis, scope_kind=scope_kind,
                                                scope_name=scope_name, nature=nature, only_fy=only_fy, as_of=as_of))
            continue
        slot = _collect_slot(rows, isin=ci, mq=mq, spec=spec, basis=basis, scope_kind=scope_kind,
                             scope_name=scope_name, nature=nature, as_of=as_of)
        if not slot["groups"]:
            excluded.append(_peer_from_slot(rows, ci, mq, slot, basis=basis, scope_kind=scope_kind,
                                            scope_name=scope_name, nature=nature, latest_mode=latest_mode))
            continue
        candidates.append({"isin": ci, "spec": spec, "slot": slot})

    def return_not_found(reason: str, detail: str = "", extra_support=None):
        resp = _not_found_response(conn, operation, resolved, mq, reason=reason, detail=detail,
                                   as_of=as_of, extra_support=extra_support)
        resp["excluded"] = excluded
        return resp

    if len(candidates) < 2:
        conflict_excl = [e for e in excluded if e["reason"] not in ABSENCE_REASONS]
        if conflict_excl:
            e = conflict_excl[0]
            inputs = []
            for c in candidates:
                g = c["slot"]["groups"][0]
                inputs.append(align.provenance(g["winner"], g["view"], role="peer"))
            inputs += e["inputs"]
            diag = list(e.get("diagnostics") or [])
            return _not_comparable(operation, e["reason"], detail=e.get("detail", ""), inputs=inputs,
                                   diagnostics=diag, excluded=excluded)
        return return_not_found("fewer_than_two_comparable_peers",
                                detail="fewer than two peers have usable facts for the requested measure/period")
    # Choose a common alignment profile.
    profile_peers: dict[tuple, dict[str, dict]] = defaultdict(dict)
    for c in candidates:
        pm = {}
        for g in c["slot"]["groups"]:
            p = _group_profile(g)
            if p in pm:
                old = pm[p]
                if (g["winner"].get("page") or 0, g["winner"].get("id") or 0) > (old["winner"].get("page") or 0, old["winner"].get("id") or 0):
                    pm[p] = g
            else:
                pm[p] = g
        c["profile_groups"] = pm
        for p, g in pm.items():
            profile_peers[p][c["isin"]] = g
    viable = {p: m for p, m in profile_peers.items() if len(m) >= 2}
    if not viable:
        # No shared profile: report the closest conflict across peers' first candidate groups.
        reps = []
        for c in candidates:
            p = sorted(c["profile_groups"], key=lambda x: repr(x))[0]
            reps.append((c, c["profile_groups"][p]))
        ref_c, ref_g = reps[0]
        conflicts_all = []
        details_all = {}
        for c, g in reps[1:]:
            res = _pair_with_fx(ref_g["view"], g["view"], fx_rates=fx_rates, entity_mode="peer", period_mode="type_only")
            for x in res["conflicts"]:
                if x not in conflicts_all:
                    conflicts_all.append(x)
                    if x in res["details"]:
                        details_all[x] = res["details"][x]
        if not conflicts_all:
            conflicts_all = ["ambiguous_alignment"]
        reason = conflicts_all[0]
        diag, warn = _record_diagnostics([g["view"] for _, g in reps])
        return _not_comparable(operation, reason, detail=details_all.get(reason, ""),
                               conflicts=conflicts_all,
                               inputs=_provenance_list([{"row": g["winner"], "view": g["view"]} for _, g in reps]),
                               diagnostics=diag, warnings=warn, excluded=excluded)
    max_count = max(len(m) for m in viable.values())
    tied = [p for p, m in viable.items() if len(m) == max_count]
    if len(tied) > 1:
        entries = []
        for p in tied:
            for g in profile_peers[p].values():
                entries.append({"row": g["winner"], "view": g["view"]})
        return _not_comparable(operation, "ambiguous_alignment",
                               detail="more than one label profile aligns an equal number of peers",
                               inputs=_provenance_list(entries), conflicts=["ambiguous_alignment"], excluded=excluded)
    chosen_profile = tied[0]
    chosen: list[dict] = []
    ref_group = next(iter(profile_peers[chosen_profile].values()))
    for c in candidates:
        ci = c["isin"]
        if ci in profile_peers[chosen_profile]:
            g = profile_peers[chosen_profile][ci]
            chosen.append({"isin": ci, "spec": c["spec"], "group": g, "view": g["view"]})
        else:
            p_best = sorted(c["profile_groups"], key=lambda x: repr(x))[0]
            g = c["profile_groups"][p_best]
            res = _pair_with_fx(ref_group["view"], g["view"], fx_rates=fx_rates, entity_mode="peer", period_mode="type_only")
            reason = res["conflicts"][0] if res["conflicts"] else "alignment_mismatch"
            excluded.append(_peer_excluded_entry(
                ci, g["winner"].get("company_name"), reason,
                detail=res["details"].get(reason, "peer's label profile does not match the ranked peers"),
                views=[res["b_view"]], diagnostics=_record_diagnostics([g["view"]])[0]))

    def fail_with_excluded_if_needed(remaining: list[dict], reason_candidates: list[str], base_inputs: list[dict]):
        if len(remaining) < 2:
            reason = next((r for r in reason_candidates if r not in ABSENCE_REASONS), None)
            if reason:
                return _not_comparable(operation, reason,
                                       detail="fewer than two peers remain comparable after exclusions",
                                       inputs=base_inputs, excluded=excluded,
                                       diagnostics=_record_diagnostics([x["view"] for x in chosen])[0])
            return return_not_found("fewer_than_two_comparable_peers",
                                    detail="fewer than two peers remain comparable")
        return None

    # View errors -> exclude peer or fail.
    kept = []
    for item in chosen:
        v = item["view"]
        if v.error:
            diag, _ = _record_diagnostics([v])
            excluded.append(_peer_excluded_entry(item["isin"], v.row.get("company_name"), v.error,
                                                 detail=v.error_detail or "", views=[v], diagnostics=diag))
        else:
            kept.append(item)
    if len(kept) < 2:
        all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
        return fail_with_excluded_if_needed(kept, [excluded[-1]["reason"]] if excluded else [], all_inputs) or _not_comparable(
            operation, excluded[-1]["reason"] if excluded else "ambiguous_alignment",
            inputs=all_inputs, excluded=excluded)
    chosen = kept

    # Period types must agree.
    type_counts = Counter(x["view"].period_type for x in chosen)
    top_type = sorted(type_counts, key=lambda t: (-type_counts[t], str(t)))[0]
    kept_types = []
    for x in chosen:
        if x["view"].period_type != top_type:
            excluded.append(_peer_excluded_entry(x["isin"], x["view"].row.get("company_name"), "period_type_mismatch",
                                                 detail=f"period type {x['view'].period_type!r} vs peer group {top_type!r}",
                                                 views=[x["view"]]))
        else:
            kept_types.append(x)
    if len(kept_types) < 2:
        all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
        return _not_comparable(operation, "period_type_mismatch",
                               detail="peer periods do not share a common period type",
                               inputs=all_inputs, excluded=excluded)
    chosen = kept_types

    # Fiscal-year / period-end offset check.
    ends = Counter(x["view"].period_end for x in chosen)
    ref_end = sorted(ends, key=lambda e: (-ends[e], e))[0]
    kept_period = []
    offset_reasons = []
    for x in chosen:
        end = x["view"].period_end
        try:
            months = abs(periods.months_between(end, ref_end))
        except ValueError:
            months = 999
        if months == 0:
            kept_period.append(x)
        elif months <= 3:
            kept_period.append(x)
            # warning added later
        elif allow_latest_fy and all(y["view"].period_type == "year" for y in chosen):
            kept_period.append(x)
            x["_fy_allowed"] = True
        else:
            excluded.append(_peer_excluded_entry(
                x["isin"], x["view"].row.get("company_name"), "fiscal_year_offset",
                detail=f"period end {end} differs from peer reference {ref_end} by {months} months (> 1 quarter)",
                views=[x["view"]]))
            offset_reasons.append("fiscal_year_offset")
    if len(kept_period) < 2:
        all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
        return _not_comparable(operation, offset_reasons[0] if offset_reasons else "period_end_mismatch",
                               detail="peer fiscal-year offset exceeds one quarter and latest-FY alignment is not allowed",
                               inputs=all_inputs, excluded=excluded)
    chosen = kept_period
    period_warnings = []
    for x in chosen:
        end = x["view"].period_end
        months = abs(periods.months_between(end, ref_end))
        if months > 0:
            if x.get("_fy_allowed"):
                period_warnings.append(f"latest_fy_offset_allowed:{x['isin']}:{months}m")
            else:
                period_warnings.append(f"period_end_offset:{x['isin']}:{months}m")

    # Currency cohort / FX conversion.
    money_items = [x for x in chosen if x["view"].dimension in ("money", "money_per_unit")]
    fx_warnings = []
    if money_items:
        cur_counts = Counter(x["view"].currency for x in money_items)
        max_cur_count = max(cur_counts.values())
        top_curs = [c for c, n in cur_counts.items() if n == max_cur_count]
        if fx_rates:
            target_cur = sorted(top_curs, key=str)[0]
            kept_cur = []
            for x in chosen:
                v = x["view"]
                if v.dimension in ("money", "money_per_unit") and v.currency != target_cur:
                    conv, info, err = align.apply_fx_view(v, target_cur, fx_rates)
                    if err:
                        excluded.append(_peer_excluded_entry(x["isin"], v.row.get("company_name"), err,
                                                             detail=f"cannot convert {v.currency} to {target_cur}",
                                                             views=[v]))
                        continue
                    x = {**x, "view": conv}
                    if info:
                        fx_warnings.append(f"fx_converted:{x['isin']}:{info['from_currency']}/{info['to_currency']}={info['rate']}")
                kept_cur.append(x)
            if len(kept_cur) < 2:
                all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
                return _not_comparable(operation, "currency_mismatch", detail="cross-currency peers need an explicit FX rate",
                                       inputs=all_inputs, excluded=excluded)
            chosen = kept_cur
        elif len(top_curs) > 1 or max_cur_count < 2:
            all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
            return _not_comparable(operation, "currency_mismatch",
                                   detail="peers report in different currencies; supply an explicit FX rate",
                                   inputs=all_inputs, excluded=excluded)
        else:
            target_cur = top_curs[0]
            kept_cur = []
            for x in chosen:
                v = x["view"]
                if v.dimension in ("money", "money_per_unit") and v.currency != target_cur:
                    excluded.append(_peer_excluded_entry(x["isin"], v.row.get("company_name"), "currency_mismatch",
                                                         detail=f"currency {v.currency} vs ranked peers {target_cur}",
                                                         views=[v]))
                else:
                    kept_cur.append(x)
            if len(kept_cur) < 2:
                all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
                return _not_comparable(operation, "currency_mismatch",
                                       detail="fewer than two peers share a currency", inputs=all_inputs, excluded=excluded)
            chosen = kept_cur

    # Unit dimension/unit cohort.
    unit_key = lambda x: (x["view"].unit_family, x["view"].dimension, x["view"].unit)
    ucounts = Counter(unit_key(x) for x in chosen)
    umax = max(ucounts.values())
    utops = [k for k, n in ucounts.items() if n == umax]
    if len(utops) > 1 or umax < 2:
        if umax < 2 or len(utops) > 1:
            all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
            reason = "currency_mismatch" if len({x["view"].currency for x in chosen if x["view"].currency}) > 1 else "unit_family_mismatch"
            return _not_comparable(operation, reason,
                                   detail="peers do not share a common unit/dimension cohort",
                                   inputs=all_inputs, excluded=excluded)
    chosen_unit_key = utops[0]
    kept_units = []
    for x in chosen:
        if unit_key(x) == chosen_unit_key:
            kept_units.append(x)
        else:
            reason = "unit_family_mismatch" if (x["view"].dimension != chosen_unit_key[1] or x["view"].unit_family != chosen_unit_key[0]) else "unit_mismatch"
            excluded.append(_peer_excluded_entry(x["isin"], x["view"].row.get("company_name"), reason,
                                                 detail=f"unit {x['view'].unit} does not match peer unit {chosen_unit_key[2]}",
                                                 views=[x["view"]]))
    if len(kept_units) < 2:
        all_inputs = _provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen])
        return _not_comparable(operation, "unit_family_mismatch",
                               detail="fewer than two peers share a unit family/dimension",
                               inputs=all_inputs, excluded=excluded)
    chosen = kept_units

    # Final six-dimension check (should be clean; guards profile gaps).
    ref = chosen[0]["view"]
    final_conflicts = []
    final_details = {}
    for x in chosen[1:]:
        res = _pair_with_fx(ref, x["view"], fx_rates=fx_rates, entity_mode="peer", period_mode="type_only",
                            check_measure=True, check_unit=True, check_scope=True)
        for c in res["conflicts"]:
            if c not in final_conflicts:
                final_conflicts.append(c)
                if c in res["details"]:
                    final_details[c] = res["details"][c]
    if final_conflicts:
        diag, warn = _record_diagnostics([x["view"] for x in chosen])
        return _not_comparable(operation, final_conflicts[0], detail=final_details.get(final_conflicts[0], ""),
                               conflicts=final_conflicts,
                               inputs=_provenance_list([{"row": x["group"]["winner"], "view": x["view"]} for x in chosen]),
                               diagnostics=diag, warnings=warn, excluded=excluded)
    ss = _check_sign_sensitive(operation, chosen)
    if ss:
        ss["excluded"] = excluded
        return ss

    restatements = []
    warnings = list(period_warnings) + list(fx_warnings)
    for x in chosen:
        restatements += x["group"].get("restatements", [])
        for w in list(x["group"].get("warnings") or []) + [r["message"] for r in x["group"].get("restatements", [])]:
            if w not in warnings:
                warnings.append(w)
    for e in excluded:
        # expose diagnostics from deck-default exclusions as top-level diagnostics too
        pass
    diag, dwarn = _record_diagnostics([x["view"] for x in chosen] + [e for e in excluded])
    for d in diag:
        if d not in warnings:
            pass
    for w in dwarn:
        if w not in warnings:
            warnings.append(w)
    ranked = sorted(chosen, key=lambda x: (-x["view"].value, x["isin"]))
    ranking = []
    for idx, x in enumerate(ranked, 1):
        v = x["view"]
        ranking.append({
            "rank": idx, "isin": x["isin"], "company_name": v.row.get("company_name"),
            "value": v.value, "unit": v.unit,
            "period": periods.period_label(v.period_type, v.period_start, v.period_end),
            "period_type": v.period_type, "period_end": v.period_end,
            "nature": v.nature, "basis": v.basis, "scope_kind": v.scope_kind, "scope_name": v.scope_name,
            "metric_raw": v.row.get("metric_raw"), "measure_id": v.row.get("measure_id"),
            "deck_sha256": v.row.get("sha256"), "filed_date": v.row.get("filed_date"),
            "page": v.row.get("page"),
        })
    inputs = [align.provenance(x["group"]["winner"], x["view"], role=f"peer_rank_{i + 1}")
              for i, x in enumerate(ranked)]
    formula = (f"{operation} {measure} ({ranked[0]['view'].unit}): " +
               "; ".join(f"{i + 1}. {x['isin']} = {_fmt(x['view'].value)} {x['view'].unit}"
                         for i, x in enumerate(ranked)))
    if excluded:
        formula += "; excluded: " + ", ".join(f"{e['isin']}({e['reason']})" for e in excluded)
    values = {x["isin"]: x["view"].value for x in ranked}
    if rank:
        value_out = ranked[0]["view"].value
        unit_out = ranked[0]["view"].unit
        extra = {"top": ranking[0], "ranking": ranking, "excluded": excluded, "values": values}
    else:
        value_out = values
        unit_out = ranked[0]["view"].unit
        extra = {"ranking": ranking, "excluded": excluded, "values": values}
    return _response(operation, ANSWERED, formula=formula, value=value_out, unit=unit_out,
                     restatements=restatements, warnings=warnings, inputs=inputs, diagnostics=diag,
                     **extra)


def peer_compare(conn: sqlite3.Connection, **kwargs) -> dict:
    return _peer(conn, "peer_compare", rank=False, **kwargs)


def peer_rank(conn: sqlite3.Connection, **kwargs) -> dict:
    return _peer(conn, "peer_rank", rank=True, **kwargs)


# ------------------------------------------------------------------ derived ratio / share

def _operand_parts(operand: dict) -> tuple:
    return (operand.get("isin"), operand.get("measure"), operand.get("period"), operand.get("basis"),
            operand.get("scope_kind"), operand.get("scope_name"), operand.get("nature", "actual"))


def _ratio_algebra(num_v: align.FactView, den_v: align.FactView, *, share: bool, scale: Decimal,
                   fx_rates=None) -> dict:
    conflicts: list[str] = []
    details: dict[str, str] = {}
    nv, dv = num_v, den_v
    if nv.error:
        conflicts.append(nv.error)
    if dv.error:
        conflicts.append(dv.error)
    # FX conversion if both money-ish and currencies differ.
    if not conflicts:
        n_moneyish = nv.dimension in ("money", "money_per_unit")
        d_moneyish = dv.dimension in ("money", "money_per_unit")
        if n_moneyish and d_moneyish and nv.currency != dv.currency:
            target = nv.currency or dv.currency
            if not fx_rates or not target:
                conflicts.append("currency_mismatch")
                details["currency_mismatch"] = f"{nv.currency} vs {dv.currency} without explicit FX rate"
            else:
                if nv.currency != target:
                    nv, _, err = align.apply_fx_view(nv, target, fx_rates)
                    if err:
                        conflicts.append(err)
                if dv.currency != target:
                    dv, _, err = align.apply_fx_view(dv, target, fx_rates)
                    if err:
                        conflicts.append(err)
    if conflicts:
        return {"conflicts": conflicts, "details": details, "views": (nv, dv), "value": None, "unit": None,
                "math_error": None}
    # Determine result unit.
    if share:
        if nv.unit != dv.unit or nv.dimension != dv.dimension:
            conflicts.append("unit_family_mismatch")
            details["unit_family_mismatch"] = f"{nv.unit} vs {dv.unit}"
            return {"conflicts": conflicts, "details": details, "views": (nv, dv), "value": None, "unit": "%",
                    "math_error": None}
        unit_out = "%"
        multiplier = Decimal(100)
    else:
        if nv.unit == dv.unit:
            unit_out = "x"
        else:
            if nv.dimension == dv.dimension:
                conflicts.append("unit_mismatch")
                details["unit_mismatch"] = f"{nv.unit} vs {dv.unit}"
                return {"conflicts": conflicts, "details": details, "views": (nv, dv), "value": None, "unit": None,
                        "math_error": None}
            moneyish = {"money", "money_per_unit"}
            percentish = {"percent_ratio", "ratio"}
            if (nv.dimension in moneyish and dv.dimension in percentish | moneyish) or (
                    dv.dimension in moneyish and nv.dimension in percentish | moneyish):
                conflicts.append("unit_family_mismatch")
                details["unit_family_mismatch"] = f"{nv.unit} vs {dv.unit}"
                return {"conflicts": conflicts, "details": details, "views": (nv, dv), "value": None, "unit": None,
                        "math_error": None}
            unit_out = f"{nv.unit} per {dv.unit}"
        multiplier = Decimal(1)
    if dv.value is None or nv.value is None:
        conflicts.append("normalization_error")
        return {"conflicts": conflicts, "details": details, "views": (nv, dv), "value": None, "unit": unit_out,
                "math_error": None}
    if dv.value == 0:
        return {"conflicts": [], "details": details, "views": (nv, dv), "value": None, "unit": unit_out,
                "math_error": "zero_denominator"}
    with localcontext() as ctx:
        ctx.prec = units.PREC
        val = nv.value / dv.value * multiplier
        if not share:
            val = val * scale
    return {"conflicts": [], "details": details, "views": (nv, dv), "value": val, "unit": unit_out,
            "math_error": None}


def _derived(conn: sqlite3.Connection, operation: str, *, numerator, denominator, share: bool = False,
             scale=1, as_of=None, fx_rates=None, allow_different_periods: bool = False,
             allow_cross_company: bool = False) -> dict:
    if not isinstance(numerator, dict) or not isinstance(denominator, dict):
        return _not_comparable(operation, "operand_invalid", detail="numerator and denominator must be dicts")
    n_isin_raw, n_measure, n_period, n_basis, n_sk, n_sn, n_nature = _operand_parts(numerator)
    d_isin_raw, d_measure, d_period, d_basis, d_sk, d_sn, d_nature = _operand_parts(denominator)
    for name, val in (("numerator", (n_isin_raw, n_measure, n_period)), ("denominator", (d_isin_raw, d_measure, d_period))):
        if not val[0] or not val[1] or not val[2]:
            return _not_comparable(operation, "operand_invalid", detail=f"{name} needs isin, measure and period")
    n_isin = store.resolve_isin_argument(conn, n_isin_raw)
    d_isin = store.resolve_isin_argument(conn, d_isin_raw)
    n_mq = resolve_measure_query(conn, n_measure)
    d_mq = resolve_measure_query(conn, d_measure)
    for mq, label_side in ((n_mq, "numerator"), (d_mq, "denominator")):
        if mq["kind"] == "empty":
            return _not_comparable(operation, "measure_missing", detail=f"{label_side} measure is empty")
        if mq["kind"] == "blocked":
            return _measure_blocked_response(conn, operation, [n_isin] if label_side == "numerator" else [d_isin], mq,
                                             as_of=as_of)
    try:
        n_spec = periods.parse_period_spec(n_period)
    except ValueError as exc:
        return _not_comparable(operation, "period_spec_invalid", detail=f"numerator: {exc}")
    try:
        d_spec = periods.parse_period_spec(d_period)
    except ValueError as exc:
        return _not_comparable(operation, "period_spec_invalid", detail=f"denominator: {exc}")
    try:
        scale_d = units.parse_decimal(scale)
        if scale_d is None:
            raise ValueError("scale is not a number")
    except ValueError as exc:
        return _not_comparable(operation, "operand_invalid", detail=f"scale: {exc}")
    isins = list(dict.fromkeys([n_isin, d_isin]))
    rows = store.fetch_facts(conn, isins=isins, as_of=as_of)

    def slot_for(isin, mq, spec, basis, sk, sn, nature, side):
        slot = _collect_slot(rows, isin=isin, mq=mq, spec=spec, basis=basis, scope_kind=sk,
                             scope_name=sn, nature=nature, as_of=as_of)
        if not slot["groups"]:
            return None, _slot_failure_response(conn, operation, slot, [isin], mq, as_of=as_of)
        return slot, None

    n_slot, n_fail = slot_for(n_isin, n_mq, n_spec, n_basis, n_sk, n_sn, n_nature, "numerator")
    if n_fail:
        return n_fail
    d_slot, d_fail = slot_for(d_isin, d_mq, d_spec, d_basis, d_sk, d_sn, d_nature, "denominator")
    if d_fail:
        return d_fail
    n_groups = n_slot["groups"]
    d_groups = d_slot["groups"]
    compatible = []
    all_pairs = []
    for ng in n_groups:
        for dg in d_groups:
            nv, dv = ng["view"], dg["view"]
            if nv.error or dv.error:
                conflicts = [nv.error or dv.error]
                details = {}
                pair_views = (nv, dv)
                fx = []
            else:
                p_mode = "ignore" if allow_different_periods else "equal"
                res = align.check_pair(nv, dv, entity_mode=("any" if allow_cross_company else "same"),
                                       period_mode=p_mode, check_measure=False, check_unit=False,
                                       check_scope=True, allow_part_whole_scope=share)
                conflicts = list(res["conflicts"])
                details = dict(res["details"])
                # FX-aware algebra (uses raw views; converts currency itself)
                alg = _ratio_algebra(nv, dv, share=share, scale=scale_d, fx_rates=fx_rates)
                for c in alg["conflicts"]:
                    if c not in conflicts:
                        conflicts.append(c)
                        if c in alg["details"]:
                            details[c] = alg["details"][c]
                pair_views = alg["views"]
                fx = [v.fx for v in pair_views if v.fx]
            entry = {"ng": ng, "dg": dg, "conflicts": conflicts, "details": details,
                     "views": pair_views, "fx": fx, "algebra": None}
            if not conflicts:
                entry["algebra"] = _ratio_algebra(pair_views[0], pair_views[1], share=share, scale=scale_d,
                                                  fx_rates=None)
            all_pairs.append(entry)
            if not conflicts:
                compatible.append(entry)
    if not compatible:
        first = all_pairs[0]
        conflicts = first["conflicts"] or ["ambiguous_alignment"]
        reason = conflicts[0]
        entries = []
        for ng in n_groups:
            entries.append({"row": ng["winner"], "view": ng["view"]})
        for dg in d_groups:
            entries.append({"row": dg["winner"], "view": dg["view"]})
        diag, warn = _record_diagnostics([ng["view"] for ng in n_groups] + [dg["view"] for dg in d_groups])
        return _not_comparable(operation, reason, detail=first["details"].get(reason, ""),
                               conflicts=conflicts, inputs=_provenance_list(entries),
                               diagnostics=diag, warnings=warn)
    if len(compatible) > 1:
        entries = []
        for ng in n_groups:
            entries.append({"row": ng["winner"], "view": ng["view"]})
        for dg in d_groups:
            entries.append({"row": dg["winner"], "view": dg["view"]})
        return _not_comparable(operation, "ambiguous_alignment",
                               detail=f"{len(compatible)} numerator/denominator label profiles align; specify basis, scope and nature",
                               conflicts=["ambiguous_alignment"], inputs=_provenance_list(entries))
    chosen = compatible[0]
    ng, dg = chosen["ng"], chosen["dg"]
    nv, dv = chosen["views"]
    alg = chosen["algebra"]
    if alg is None:
        alg = _ratio_algebra(nv, dv, share=share, scale=scale_d, fx_rates=None)
    nv, dv = alg["views"]
    if nv.value is None or dv.value is None:
        diag, warn = _record_diagnostics([nv, dv])
        return _not_comparable(operation, nv.error or dv.error or "normalization_error",
                               detail=nv.error_detail or dv.error_detail or "",
                               inputs=_provenance_list([{"row": ng["winner"], "view": nv},
                                                        {"row": dg["winner"], "view": dv}]),
                               diagnostics=diag, warnings=warn)
    ss = _check_sign_sensitive(operation, [{"view": nv}, {"view": dv}])
    if ss:
        return ss
    restatements = list(ng.get("restatements", [])) + list(dg.get("restatements", []))
    warnings = []
    for w in list(ng.get("warnings") or []) + list(dg.get("warnings") or []) + \
            [r["message"] for r in restatements]:
        if w not in warnings:
            warnings.append(w)
    if allow_different_periods and (nv.period_type != dv.period_type or nv.period_end != dv.period_end):
        warnings.append("different_periods")
    if share and nv.scope_kind != dv.scope_kind:
        warnings.append("part_whole_scope")
    if chosen["fx"]:
        for info in chosen["fx"]:
            warnings.append(f"fx_converted:{info['from_currency']}/{info['to_currency']}={info['rate']}")
    n_label = periods.period_label(nv.period_type, nv.period_start, nv.period_end)
    d_label = periods.period_label(dv.period_type, dv.period_start, dv.period_end)
    n_name = ng["winner"].get("metric_raw") or n_measure
    d_name = dg["winner"].get("metric_raw") or d_measure
    if alg["math_error"] == "zero_denominator":
        formula = f"{n_name} {_fmt(nv.value)} {nv.unit} / {d_name} 0 {dv.unit} undefined (zero denominator)"
        return _not_comparable(
            operation, "zero_denominator", detail="denominator value is zero", formula=formula,
            inputs=[align.provenance(ng["winner"], nv, role="numerator"),
                    align.provenance(dg["winner"], dv, role="denominator")],
            restatements=restatements, warnings=warnings + ["zero_denominator"])
    value = alg["value"]
    unit_out = alg["unit"]
    if share:
        formula = (f"{n_name} ({n_label}) {_fmt(nv.value)} {nv.unit} / {d_name} ({d_label}) {_fmt(dv.value)} {dv.unit} "
                   f"* 100 = {_fmt(value)} {unit_out}")
    else:
        scale_txt = f" * {_fmt(scale_d)}" if scale_d != Decimal(1) else ""
        formula = (f"{n_name} ({n_label}) {_fmt(nv.value)} {nv.unit} / {d_name} ({d_label}) {_fmt(dv.value)} {dv.unit}"
                   f"{scale_txt} = {_fmt(value)} {unit_out}")
    inputs = [align.provenance(ng["winner"], nv, role="numerator"),
              align.provenance(dg["winner"], dv, role="denominator")]
    diag, dwarn = _record_diagnostics([nv, dv])
    for w in dwarn:
        if w not in warnings:
            warnings.append(w)
    extra = {}
    if share and nv.scope_kind != dv.scope_kind:
        extra["scope_relation"] = "part_of_total"
    return _response(
        operation, ANSWERED, formula=formula, value=value, unit=unit_out,
        restatements=restatements, warnings=warnings, inputs=inputs, diagnostics=diag,
        numerator={"value": nv.value, "unit": nv.unit, "period": n_label, "metric_raw": n_name},
        denominator={"value": dv.value, "unit": dv.unit, "period": d_label, "metric_raw": d_name}, **extra)


def derived_ratio(conn: sqlite3.Connection, **kwargs) -> dict:
    return _derived(conn, "derived_ratio", share=False, **kwargs)


def derived_share(conn: sqlite3.Connection, **kwargs) -> dict:
    return _derived(conn, "derived_share", share=True, **kwargs)
