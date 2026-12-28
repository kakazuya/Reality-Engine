"""Six-dimension alignment, PIT selection and restatement checks for deck facts.

Hard rule: any label whose source is `deck_default` is ignored (treated as unresolved) and never used in
alignment or arithmetic.  Missing explicit labels fail closed as `not_comparable`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from reality_engine.scripts.deck_second_order import measures, store, units
from reality_engine.scripts.deck_second_order.periods import (
    ALIGNABLE_TYPES,
    UNALIGNABLE_TYPES,
    period_from_row,
    period_label,
)
from reality_engine.scripts.deck_second_order.store import norm_label, normalize_scope_kind

VALID_SCOPE_KINDS = {"company", "segment", "geography", "product", "channel", "subsidiary", "plant"}
NATURES = ("actual", "guidance", "projection", "adjusted")
RESTATEMENT_PCT = Decimal("0.5")


def _norm_source(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower()
    return s or None


def norm_basis(value) -> str | None:
    if value is None:
        return None
    s = str(value).strip().lower()
    return s if s in ("consolidated", "standalone") else None


def is_deck_default(value) -> bool:
    return _norm_source(value) == "deck_default"


@dataclass
class FactView:
    row: dict
    value: Decimal | None = None
    unit: str | None = None
    factor: Decimal | None = None
    currency: str | None = None
    unit_family: str | None = None
    measure_family: str | None = None
    dimension: str | None = None
    error: str | None = None
    error_detail: str | None = None
    measure_key: tuple = ("name", "")
    norm_name: str = ""
    period: dict = field(default_factory=dict)
    period_type: str | None = None
    period_start: str | None = None
    period_end: str | None = None
    period_alignable: bool = False
    period_source: str | None = None
    basis: str | None = None
    basis_source: str | None = None
    scope_kind: str | None = None
    scope_valid: bool = False
    scope_name: str = ""
    nature: str | None = None
    deck_default_ignored_fields: list = field(default_factory=list)
    fx: dict | None = None
    isin: str | None = None
    measure_match: str | None = None
    figure_kind: str | None = None
    measure_kind: str = "unknown"


def raw_measure_key(row: dict) -> tuple:
    mid = str(row.get("measure_id") or "").strip()
    if mid:
        return ("id", mid)
    return ("name", norm_label(row.get("metric_raw")))


def raw_period(row: dict) -> dict:
    """Effective period after ignoring a deck_default period label."""
    if is_deck_default(row.get("period_source")):
        return {"type": None, "start": None, "end": None, "alignable": False, "label": "",
                "ignored_deck_default": True}
    p = period_from_row(row)
    p["ignored_deck_default"] = False
    return p


def normalize_fact(row: dict) -> FactView:
    """Build the normalised view used by alignment and arithmetic for one joined labeled_fact+deck row."""
    ignored = []
    if is_deck_default(row.get("period_source")):
        ignored.append("period")
    if is_deck_default(row.get("basis_source")):
        ignored.append("basis")
    if is_deck_default(row.get("scale_source")):
        ignored.append("scale")

    period = raw_period(row)
    ptype = period.get("type")
    basis = None if is_deck_default(row.get("basis_source")) else norm_basis(row.get("basis"))
    basis_source = _norm_source(row.get("basis_source"))
    scope_kind = normalize_scope_kind(row.get("scope_kind"))
    scope_valid = bool(scope_kind in VALID_SCOPE_KINDS)
    scope_name = norm_label(row.get("scope_name"))
    nature = _norm_source(row.get("nature"))
    if nature not in NATURES:
        nature = None
    measure_match = _norm_source(row.get("measure_match"))
    row_family = (row.get("unit_family") or "").strip().lower() or None
    view = FactView(
        row=row, isin=(row.get("isin") or None), period=period, period_type=ptype if ptype in ALIGNABLE_TYPES else ptype,
        period_start=period.get("start"), period_end=period.get("end"),
        period_alignable=bool(period.get("alignable")), period_source=_norm_source(row.get("period_source")),
        basis=basis, basis_source=basis_source, scope_kind=scope_kind, scope_valid=scope_valid,
        scope_name=scope_name, nature=nature, deck_default_ignored_fields=ignored,
        measure_match=measure_match, measure_family=row_family if row_family else None,
        figure_kind=str(row.get("figure_kind") or "").strip().lower() or None,
    )
    view.norm_name = norm_label(row.get("metric_raw"))
    view.measure_key = raw_measure_key(row)

    # Scale label source deck_default is ignored: without an explicit printed unit this fails closed.
    unit_raw = str(row.get("unit_raw") or "").strip()
    scale_source = _norm_source(row.get("scale_source"))
    scale_value = None if scale_source == "deck_default" else (row.get("scale_value") or "")
    effective_unit = unit_raw or str(scale_value or "").strip()

    amount_dec = units.parse_decimal(row.get("amount_dec"))
    if amount_dec is None:
        amount_dec = units.parse_decimal(row.get("amount_raw"))

    row_currency = str(row.get("currency_raw") or "").strip()
    deck_currency = row.get("default_currency")
    currency_hint = row_currency or deck_currency

    if scale_source == "deck_default" and not unit_raw:
        view.error = "missing_explicit_scale"
        view.error_detail = "scale label source is deck_default and no explicit row unit exists"
    else:
        try:
            norm = units.normalize_value(
                amount_dec, effective_unit, family=row_family,
                amount_raw=str(row.get("amount_raw") or ""),
                currency_hint=currency_hint,
                strict_currency_hint=bool(row_currency),
            )
            view.value = norm["value"]
            view.unit = norm["unit"]
            view.factor = norm["factor"]
            view.currency = norm["currency"]
            view.unit_family = norm["unit_family"]
            view.dimension = norm["dimension"]
            if not view.measure_family:
                view.measure_family = view.unit_family
        except units.UnitError as exc:
            code = {"currency_conflict": "currency_mismatch"}.get(exc.code, exc.code)
            view.error = code
            view.error_detail = str(exc)
            if not view.measure_family and row_family:
                view.measure_family = row_family
    if not view.measure_family:
        view.measure_family = view.unit_family
    view.measure_kind = measures.classify_measure_kind(
        row.get("metric_raw"),
        unit_raw=effective_unit,
        currency_raw=row_currency or (view.currency or ""),
        figure_kind=view.figure_kind or "",
        unit_family=view.unit_family or view.measure_family or "",
        dimension=view.dimension or "",
        amount_raw=row.get("amount_raw") or "",
        measure_id=row.get("measure_id") or "",
    )
    return view


def row_uses_deck_default_fields(row: dict) -> list[str]:
    fields = []
    for name, col in (("period", "period_source"), ("basis", "basis_source"), ("scale", "scale_source")):
        if is_deck_default(row.get(col)):
            fields.append(name)
    return fields


def _period_base(row: dict):
    raw = row.get("period_base")
    if raw is None or raw == "":
        return None
    if isinstance(raw, (dict, list)):
        return raw
    try:
        return json.loads(raw)
    except (ValueError, TypeError):
        return str(raw)


def provenance(row: dict, view: FactView | None = None, *, role: str | None = None, side: str | None = None,
               excluded_reason: str | None = None) -> dict:
    """Full provenance record for one operand / conflicting input."""
    view = view or normalize_fact(row)
    p = view.period if view else raw_period(row)
    period_key = period_label(p.get("type"), p.get("start"), p.get("end")) if p.get("type") and p.get("end") else ""
    eff_unit_family = view.unit_family or (row.get("unit_family") or None)
    out = {
        "isin": row.get("isin"),
        "company_name": row.get("company_name"),
        "symbol": row.get("symbol"),
        "deck_sha256": row.get("sha256"),
        "filed_date": row.get("filed_date"),
        "deck_header": row.get("deck_header"),
        "source_path": row.get("source_path"),
        "page": row.get("page"),
        "slide_heading": row.get("slide_heading"),
        "read_source": row.get("read_source"),
        # raw printed fields
        "metric": row.get("metric_raw"),
        "metric_raw": row.get("metric_raw"),
        "measure_id": row.get("measure_id") or "",
        "unit_family": eff_unit_family,
        "measure_match": row.get("measure_match"),
        "measure_note": row.get("measure_note"),
        "sign_sensitive": bool(row.get("sign_sensitive")),
        "amount": row.get("amount_raw"),
        "amount_raw": row.get("amount_raw"),
        "amount_dec": row.get("amount_dec"),
        "unit": row.get("unit_raw"),
        "unit_raw": row.get("unit_raw"),
        "currency": row.get("currency_raw"),
        "currency_raw": row.get("currency_raw"),
        "period": row.get("period_raw"),
        "period_raw": row.get("period_raw"),
        "period_type": p.get("type"),
        "period_start": p.get("start"),
        "period_end": p.get("end"),
        "period_key": period_key,
        "period_base": _period_base(row),
        "period_source": row.get("period_source"),
        "basis": view.basis,
        "basis_source": view.basis_source,
        "basis_filing_date": row.get("basis_filing_date"),
        "scope_kind": view.scope_kind,
        "scope_name": view.scope_name,
        "scope_source": row.get("scope_source"),
        "nature": view.nature,
        "nature_source": row.get("nature_source"),
        "figure_kind": row.get("figure_kind"),
        "measure_kind": view.measure_kind,
        "scale_value": None if is_deck_default(row.get("scale_source")) else row.get("scale_value"),
        "scale_source": row.get("scale_source"),
        "ends_after_filing": bool(row.get("ends_after_filing")),
        "is_not_a_fact": bool(row.get("is_not_a_fact")),
        "is_doubtful": bool(row.get("is_doubtful")),
        "not_a_fact_reason": row.get("not_a_fact_reason"),
        "qualifiers": row.get("qualifiers"),
        "label_sources": {
            "period": row.get("period_source"),
            "basis": row.get("basis_source"),
            "scope": row.get("scope_source"),
            "nature": row.get("nature_source"),
            "scale": row.get("scale_source"),
        },
        "normalized_value": str(view.value) if view.value is not None else None,
        "normalized_unit": view.unit,
        "scale_factor": str(view.factor) if view.factor is not None else None,
        "currency": view.currency or units.normalize_currency(row.get("currency_raw") or row.get("default_currency")),
        "dimension": view.dimension,
        "normalization_error": view.error,
        "normalization_error_detail": view.error_detail,
        "uses_deck_default": False,
        "deck_default_ignored_fields": list(view.deck_default_ignored_fields),
        "fx": view.fx,
    }
    if role is not None:
        out["role"] = role
    if side is not None:
        out["side"] = side
    if excluded_reason is not None:
        out["excluded_reason"] = excluded_reason
    return out


def check_pair(a: FactView, b: FactView, *, entity_mode: str = "same", period_mode: str = "equal",
               allow_unmapped_peer: bool = False, check_measure: bool = True, check_unit: bool = True,
               check_scope: bool = True, allow_part_whole_scope: bool = False,
               allow_nature_pair: bool = False) -> dict:
    """Check all six alignment dimensions between two normalised facts; returns {conflicts, details}."""
    conflicts: list[str] = []
    details: dict[str, str] = {}

    def add(code: str, detail: str = ""):
        if code not in conflicts:
            conflicts.append(code)
            if detail:
                details[code] = detail

    # 1 entity
    if entity_mode != "any":
        if not a.isin or not b.isin:
            add("entity_missing")
        elif entity_mode == "same" and a.isin != b.isin:
            add("entity_mismatch")
        elif entity_mode == "peer" and a.isin == b.isin:
            add("entity_not_distinct")

    # 2 measure
    if check_measure:
        if a.measure_match != "same" or b.measure_match != "same":
            add("measure_not_same")
        if a.measure_key != b.measure_key:
            add("measure_mismatch")
        elif a.measure_key[0] == "name" and entity_mode == "peer" and not allow_unmapped_peer:
            add("unmapped_measure_across_peers")
        if not a.measure_family or not b.measure_family:
            add("unit_family_missing")
        elif a.measure_family != b.measure_family:
            add("unit_family_mismatch")
        if a.measure_kind != b.measure_kind:
            add("measure_kind_mismatch", f"{a.measure_kind} vs {b.measure_kind}")

    # 3 nature
    if allow_nature_pair:
        if a.nature == "guidance" and b.nature == "actual":
            pass
        elif a.nature is None or b.nature is None:
            add("nature_missing")
        else:
            add("nature_mismatch", f"{a.nature} vs {b.nature}")
    else:
        if a.nature is None or b.nature is None:
            add("nature_missing")
        elif a.nature != b.nature:
            add("nature_mismatch", f"{a.nature} vs {b.nature}")

    # 4 basis
    for side, v in (("a", a), ("b", b)):
        if v.basis is None:
            if v.basis_source == "deck_default":
                add("missing_explicit_basis", f"{side}: deck_default ignored")
            else:
                add("basis_missing", f"{side}: basis not stated")
    if a.basis is not None and b.basis is not None and a.basis != b.basis:
        add("basis_mismatch", f"{a.basis} vs {b.basis}")

    # 5 scope
    if check_scope:
        for v in (a, b):
            if not v.scope_valid:
                add("scope_missing", f"scope kind {v.scope_kind!r}")
        if a.scope_valid and b.scope_valid:
            if a.scope_kind != b.scope_kind:
                if allow_part_whole_scope and a.scope_kind != "company" and b.scope_kind == "company":
                    details["scope_relation"] = "part_of_total"
                else:
                    add("scope_mismatch", f"{a.scope_kind} vs {b.scope_kind}")
            elif a.scope_kind != "company":
                if not a.scope_name or not b.scope_name:
                    add("scope_missing", "scope name missing")
                elif a.scope_name != b.scope_name:
                    add("scope_mismatch", f"{a.scope_name} vs {b.scope_name}")

    # 6a period
    if period_mode != "ignore":
        for v in (a, b):
            if not v.period_alignable:
                if v.period_source == "deck_default":
                    add("missing_explicit_period", "period label source is deck_default and was ignored")
                elif v.period_type in UNALIGNABLE_TYPES:
                    add("period_type_mismatch", f"period type {v.period_type!r} is not alignable")
                elif v.period_type is None and v.period_end is None:
                    add("period_missing", "period not resolved")
                else:
                    add("period_type_mismatch",
                        f"period {v.period_type!r} is not alignable" if v.period_type else "period missing")
        if a.period_alignable and b.period_alignable:
            if a.period_type != b.period_type:
                add("period_type_mismatch", f"{a.period_type} vs {b.period_type}")
            elif period_mode == "equal" and a.period_end != b.period_end:
                add("period_end_mismatch", f"{a.period_end} vs {b.period_end}")

    # 6b unit
    if check_unit:
        for v in (a, b):
            if v.error:
                add(v.error)
        if not a.error and not b.error:
            if a.measure_kind != b.measure_kind:
                add("measure_kind_mismatch", f"{a.measure_kind} vs {b.measure_kind}")
            if a.unit_family != b.unit_family:
                add("unit_family_mismatch", f"{a.unit_family} vs {b.unit_family}")
            if (a.currency or None) != (b.currency or None):
                add("currency_mismatch", f"{a.currency} vs {b.currency}")
            elif a.dimension != b.dimension:
                add("unit_mismatch", f"{a.dimension} vs {b.dimension}")
            elif a.unit != b.unit:
                add("unit_mismatch", f"{a.unit} vs {b.unit}")
    return {"conflicts": conflicts, "details": details}


def apply_fx_view(view: FactView, target_currency: str, fx_rates) -> tuple[FactView, dict | None, str | None]:
    """Convert a money/money_per_unit view to target currency with an explicit rate. Returns (view, info, error)."""
    if view.error or view.value is None:
        return view, None, view.error or "normalization_error"
    if view.dimension not in ("money", "money_per_unit") or not view.currency:
        return view, None, None
    if view.currency == target_currency:
        return view, None, None
    fx = units.parse_fx_rates(fx_rates)
    rate = units.lookup_fx(fx, view.currency, target_currency)
    new_value = units.convert_money(view.value, view.currency, target_currency, fx)
    if new_value is None or rate is None:
        return view, None, "currency_mismatch"
    old_unit = view.unit
    if " per " in (old_unit or ""):
        den = old_unit.split(" per ", 1)[1]
        new_unit = f"{units.canonical_money_unit(target_currency)} per {den}"
    else:
        new_unit = units.canonical_money_unit(target_currency)
    info = {
        "from_currency": view.currency, "to_currency": target_currency, "rate": str(rate),
        "original_value": str(view.value), "original_unit": view.unit,
        "converted_value": str(new_value), "converted_unit": new_unit,
    }
    new_view = replace(view, value=new_value, currency=target_currency, unit=new_unit, fx=info)
    return new_view, info, None


def canonical_company_scope_name(row: dict) -> str:
    """Return '' when a company-scoped row's scope_name is just the issuer's own legal name/symbol.

    Differently named printed company scopes (e.g. 'NSDL Payments Bank' vs 'NSDL') stay distinct so
    cross-entity conflicts still fail closed.
    """
    scope_kind = normalize_scope_kind(row.get("scope_kind"))
    raw = norm_label(row.get("scope_name"))
    if not raw:
        return ""
    if scope_kind == "company" and measures.is_company_entity_name(
        row.get("scope_name"), row.get("company_name"), row.get("symbol")
    ):
        return ""
    return raw


def pit_key(row: dict) -> tuple:
    ptype = row.get("period_type") if not is_deck_default(row.get("period_source")) else None
    scope_kind = normalize_scope_kind(row.get("scope_kind"))
    # Keep non-empty scope_name distinct for non-issuer scopes ("NSDL Payments Bank" vs "NSDL"),
    # while canonicalizing the company's own entity name (e.g. "Adani Power Limited") as company total.
    scope_name = canonical_company_scope_name(row)
    basis = None if is_deck_default(row.get("basis_source")) else norm_basis(row.get("basis"))
    nature = _norm_source(row.get("nature"))
    return (
        row.get("isin") or "",
        row.get("measure_id") or "",
        "" if row.get("measure_id") else norm_label(row.get("metric_raw")),
        (row.get("unit_family") or "").strip().lower(),
        ptype, row.get("period_end") or "",
        basis or "", scope_kind or "", scope_name, nature or "",
    )


def fact_value_key(row: dict) -> tuple:
    """Normalized value identity for same-deck conflict checks."""
    view = normalize_fact(row)
    if view.error or view.value is None:
        return ("raw", str(row.get("amount_raw") or ""), str(row.get("unit_raw") or ""),
                str(row.get("currency_raw") or ""))
    return ("norm", view.value, view.unit, view.currency)


def pit_conflict_rows(pit_result: dict) -> list[dict]:
    """All conflicting rows from PIT groups that failed closed as ambiguous_same_deck_facts."""
    rows, seen = [], set()
    for group in pit_result.get("groups", []):
        if not group.get("conflict"):
            continue
        for row in group.get("conflicting") or [group.get("winner")]:
            if row is None:
                continue
            key = (row.get("sha256"), row.get("page"), row.get("id"), row.get("metric_raw"),
                   row.get("amount_raw"), row.get("scope_name"))
            if key not in seen:
                seen.add(key)
                rows.append(row)
    return rows


def company_conflict_groups(records: list[dict]) -> list[list]:
    """Same-deck company-scope conflicts among records already sharing a deck/measure/period bucket.

    Each record carries ``bucket`` (deck+isin+measure+unit_family+period+nature; basis and scope_name
    excluded), ``scope_name`` (normalised), ``basis`` (explicit basis or '' when missing/deck_default),
    ``value_key`` and ``item``.  Cross-``scope_name`` clashes are basis-independent.  Value clashes are
    only flagged within one explicit basis (or between a missing basis and an explicit basis for the same
    scope_name); explicit consolidated vs explicit standalone with the same scope_name is a legitimate
    pair of profiles and is never a conflict.
    """
    buckets: dict[tuple, list[dict]] = {}
    for rec in records:
        buckets.setdefault(rec["bucket"], []).append(rec)
    conflicts: list[list] = []
    for recs in buckets.values():
        if len(recs) < 2:
            continue
        scope_names = {r["scope_name"] for r in recs if r["scope_name"]}
        if len(scope_names) > 1:
            conflicts.append([r["item"] for r in recs])
            continue
        # At most one non-empty company scope_name (possibly alongside empty ''): evaluate basis clashes across all recs.
        by_basis: dict[str, list[dict]] = {}
        for r in recs:
            by_basis.setdefault(r["basis"], []).append(r)
        for basis_val, sub in by_basis.items():
            if len(sub) > 1 and len({r["value_key"] for r in sub}) > 1:
                # Same basis (including all-missing ''): differing values in one deck/period conflict independently per basis.
                conflicts.append([r["item"] for r in sub])
        missing = by_basis.get("", [])
        explicit_bases = [b for b in by_basis if b]
        explicit = [r for r in recs if r["basis"]]
        if missing and explicit and len({r["value_key"] for r in missing + explicit}) > 1:
            # If the deck has both explicit consolidated and standalone profiles, keep those explicit profiles clean
            # and flag only the unstated-basis rows; if only one explicit basis exists, flag missing + explicit together.
            flagged = missing if len(explicit_bases) > 1 else (missing + explicit)
            conflicts.append([r["item"] for r in flagged])
    return conflicts


def _filed_ok(row: dict) -> tuple[str | None, str | None]:
    raw = row.get("filed_date")
    if not raw:
        return None, "filed_date_missing"
    canon = store.normalize_timestamp(raw)
    if not canon:
        return None, "filed_date_missing"
    return canon, None


def pit_groups(rows: list[dict], *, as_of: str | None = None, filed_before: str | None = None,
               filed_after: str | None = None) -> dict:
    """Group rows by PIT identity, choose the latest deck <= as_of per group, and list earlier-deck rows."""
    fb = date.fromisoformat(str(filed_before)[:10]).isoformat() if filed_before else None
    fa = date.fromisoformat(str(filed_after)[:10]).isoformat() if filed_after else None
    groups_map: dict[tuple, list[dict]] = {}
    rejected: list[dict] = []
    accepted_rows: list[dict] = []
    for row in rows:
        fdate, err = _filed_ok(row)
        if err:
            rejected.append({"row": row, "reason": err})
            continue
        if as_of and not store.deck_known_by(fdate, as_of):
            rejected.append({"row": row, "reason": "after_as_of"})
            continue
        fdate_day = store.normalize_filed_date(fdate)
        if fb and not (fdate_day < fb):
            rejected.append({"row": row, "reason": "not_filed_before_period_end"})
            continue
        if fa and fdate_day < fa:
            rejected.append({"row": row, "reason": "not_filed_on_or_after_period_end"})
            continue
        if is_deck_default(row.get("period_source")):
            rejected.append({"row": row, "reason": "missing_explicit_period"})
            continue
        if not row.get("period_type") or not row.get("period_end"):
            rejected.append({"row": row, "reason": "period_missing"})
            continue
        accepted_rows.append(row)
        groups_map.setdefault(pit_key(row), []).append(row)
    # Same-deck company-scope conflict: differently named company scopes for one deck/period/measure
    # conflict regardless of basis; value conflicts are basis-aware (consolidated vs standalone with the
    # same scope_name is a legitimate profile pair, never a same-deck conflict).
    conflict_records = []
    for row in accepted_rows:
        if normalize_scope_kind(row.get("scope_kind")) != "company":
            continue
        bucket_key = (
            row.get("isin") or "", row.get("measure_id") or "",
            "" if row.get("measure_id") else norm_label(row.get("metric_raw")),
            (row.get("unit_family") or "").strip().lower(),
            row.get("period_type") or "", row.get("period_end") or "",
            store.normalize_timestamp(row.get("filed_date")) or "", row.get("sha256") or "",
            _norm_source(row.get("nature")) or "",
        )
        row_basis = None if is_deck_default(row.get("basis_source")) else norm_basis(row.get("basis"))
        conflict_records.append({
            "bucket": bucket_key,
            "scope_name": norm_label(row.get("scope_name")),
            "basis": row_basis or "",
            "value_key": fact_value_key(row),
            "item": row,
        })
    conflict_rows_by_deck_key: dict[tuple, list[dict]] = {}
    for conflict in company_conflict_groups(conflict_records):
        for r in conflict:
            conflict_rows_by_deck_key[((r.get("sha256") or ""), pit_key(r))] = conflict
    groups = []
    for key in sorted(groups_map, key=lambda k: tuple(str(x) for x in k)):
        items = groups_map[key]
        # Group by deck (filed_date, sha256); latest deck wins.
        by_deck: dict[tuple, list[dict]] = {}
        for row in items:
            by_deck.setdefault((store.normalize_timestamp(row.get("filed_date")) or "", row.get("sha256") or ""), []).append(row)
        ordered_decks = sorted(by_deck, key=lambda k: (store.deck_timestamp_sort_key(k[0]), k[1]))
        latest_key = ordered_decks[-1]
        latest_rows = sorted(by_deck[latest_key], key=lambda r: (int(r.get("page") or 0), int(r.get("id") or 0)))
        winner = latest_rows[-1]
        warnings = []
        conflict = None
        conflicting_rows: list[dict] = []
        latest_sha = latest_key[1]
        if (latest_sha, key) in conflict_rows_by_deck_key:
            conflict = "ambiguous_same_deck_facts"
            conflicting_rows = list(conflict_rows_by_deck_key[(latest_sha, key)])
        if len(latest_rows) > 1:
            warnings.append("multiple_facts_same_deck")
            scope_names = {norm_label(r.get("scope_name")) for r in latest_rows}
            value_keys = {fact_value_key(r) for r in latest_rows}
            if len(scope_names) > 1 or len(value_keys) > 1:
                conflict = "ambiguous_same_deck_facts"
                # Return ALL rows in the conflicting latest-deck set (and any company bucket rows).
                merged = list(latest_rows)
                seen_ids = {id(r) for r in merged}
                for r in conflicting_rows:
                    if id(r) not in seen_ids:
                        merged.append(r)
                conflicting_rows = merged
        earlier = []
        for deck_key in ordered_decks[:-1]:
            deck_rows = sorted(by_deck[deck_key], key=lambda r: (int(r.get("page") or 0), int(r.get("id") or 0)))
            earlier.append(deck_rows[-1])
        earlier.reverse()  # closest earlier deck first
        group = {"key": key, "winner": winner, "earlier": earlier, "warnings": warnings}
        if conflict:
            group["conflict"] = conflict
            group["conflicting"] = conflicting_rows
        groups.append(group)
    return {"groups": groups, "rejected": rejected}


def restatements_for(winner_view: FactView, earlier_rows: list[dict]) -> list[dict]:
    """Restatement notes when an earlier deck printed a value differing by more than 0.5%."""
    out = []
    if winner_view.error or winner_view.value is None:
        return out
    for earlier_row in earlier_rows:
        ev = normalize_fact(earlier_row)
        if ev.error or ev.value is None:
            continue
        if ev.unit != winner_view.unit or (ev.currency or None) != (winner_view.currency or None):
            continue
        old, new = ev.value, winner_view.value
        if old == 0:
            if new == 0:
                continue
            diff_pct = None
            significant = True
        else:
            diff_pct = abs(new - old) / abs(old) * Decimal(100)
            significant = diff_pct > RESTATEMENT_PCT
        if not significant:
            continue
        msg = (f"restatement: {winner_view.row.get('metric_raw')} {period_label(winner_view.period_type, winner_view.period_start, winner_view.period_end)} "
               f"was {old} {ev.unit or ''} in deck {str(earlier_row.get('sha256') or '')[:12]} filed {earlier_row.get('filed_date')} "
               f"(p.{earlier_row.get('page')}), latest deck {str(winner_view.row.get('sha256') or '')[:12]} filed "
               f"{winner_view.row.get('filed_date')} (p.{winner_view.row.get('page')}) prints {new} {winner_view.unit or ''}")
        out.append({
            "type": "restatement",
            "metric_raw": winner_view.row.get("metric_raw"),
            "period_type": winner_view.period_type,
            "period_end": winner_view.period_end,
            "period_key": period_label(winner_view.period_type, winner_view.period_start, winner_view.period_end),
            "old_value": old, "old_unit": ev.unit, "old_deck_sha256": earlier_row.get("sha256"),
            "old_filed_date": earlier_row.get("filed_date"), "old_page": earlier_row.get("page"),
            "new_value": new, "new_unit": winner_view.unit, "new_deck_sha256": winner_view.row.get("sha256"),
            "new_filed_date": winner_view.row.get("filed_date"), "new_page": winner_view.row.get("page"),
            "diff_pct": diff_pct, "message": msg,
        })
    return out


def profile_of(group: dict) -> tuple:
    """Alignment profile used to match facts across periods/peers (period end excluded)."""
    row = group["winner"]
    view = group.get("view") or normalize_fact(row)
    scope_kind = view.scope_kind or ""
    scope_name = "" if scope_kind in ("", "company") else view.scope_name
    family = view.measure_family or view.unit_family or ""
    basis = view.basis or ""
    return (view.measure_key, family, view.nature or "", basis, scope_kind, scope_name)


def scope_filter_matches(view: FactView, scope_kind: str | None, scope_name: str | None) -> bool:
    if scope_kind is not None:
        want = normalize_scope_kind(scope_kind)
        if view.scope_kind != want:
            return False
    if scope_name is not None:
        if norm_label(scope_name) != view.scope_name:
            return False
    return True


def filter_mismatch_reason(view: FactView, *, basis=None, scope_kind=None, scope_name=None, nature=None) -> str | None:
    """Which optional label filter excluded a row (for not_comparable diagnosis)."""
    if nature is not None and view.nature != str(nature).lower():
        return "missing_explicit_nature" if view.nature is None else "nature_mismatch"
    if basis is not None and view.basis != norm_basis(basis):
        if view.basis is None:
            return "missing_explicit_basis" if view.basis_source == "deck_default" else "basis_missing"
        return "basis_mismatch"
    if scope_kind is not None or scope_name is not None:
        if not view.scope_valid:
            return "scope_missing"
        if not scope_filter_matches(view, scope_kind, scope_name):
            return "scope_mismatch"
    return None
