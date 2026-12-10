"""One rule for "old and new ISIN of one company" (WF-01, 2026-12-08).

An Indian equity ISIN is ``INE`` + 4-character issuer + 2-digit security type + serial + check digit. A split or a
face-value change moves the serial, never the first 7 characters, and the price layer already defines a company as
those 7 (``build_truth_snapshot.py``, ``entity_id``). Matching therefore goes by issuer code and never by symbol: two
companies that used one symbol have different issuer codes and stay apart. Demerged companies get a new issuer code.
"""
from __future__ import annotations

import re

EQUITY_ISIN = re.compile(r"INE[A-Z0-9]{4}[0-9]{2}[A-Z0-9]{2}[0-9]")
EQUITY_ISIN_RE = f"^{EQUITY_ISIN.pattern}$"          # for DuckDB regexp_matches
# The company's current ISIN = the ISIN of its issuer seen latest in symbol_isin_history. Same order in SQL and Python.
CURRENT_ISIN_SQL = (
    "SELECT substr(isin, 1, 7) AS issuer, arg_max(isin, concat_ws('|', last_date, first_date, isin)) AS isin "
    "FROM symbol_isin_history WHERE isin IS NOT NULL GROUP BY 1"
)


def current_isins(rows) -> dict[str, str]:
    """``rows`` of (isin, first_date, last_date) from symbol_isin_history -> {issuer: current ISIN}."""
    best: dict[str, tuple[str, str, str]] = {}
    for isin, first, last in rows:
        if _missing(isin):
            continue
        key = (str(last), str(first), isin)
        if key > best.get(isin[:7], ("", "", "")):
            best[isin[:7]] = key
    return {issuer: key[2] for issuer, key in best.items()}


def isin_bounds(isin: str) -> tuple[str, str]:
    """(low, high) for ``col >= ? AND col <= ?``: every ISIN of the same company, or only ``isin`` if not equity.

    A range, not substr(), so the index on the ISIN column still serves the query.
    """
    text = str(isin or "")
    if EQUITY_ISIN.fullmatch(text):
        return text[:7], text[:7] + "~"
    return text, text


def isin_entity_sql(con) -> str:
    """SELECT (isin, entity_id) mapping every ISIN of a company to it, for the DuckDB snapshot open on ``con``.

    Snapshots built since WF-01 carry the ``isin_entity`` table. Older, frozen snapshots do not, and keep their original
    join (only the ISINs that have price rows), so results computed on them do not change.
    """
    found = con.execute("SELECT 1 FROM information_schema.tables WHERE table_name = 'isin_entity' LIMIT 1").fetchone()
    if found:
        return "SELECT isin, entity_id FROM isin_entity"
    return "SELECT isin, any_value(entity_id) AS entity_id FROM px_daily WHERE isin IS NOT NULL GROUP BY isin"


def isin_entity_windows_sql(con) -> str:
    """SELECT (isin, entity_id, valid_from, valid_to): segment windows per (isin, entity_id).

    Snapshots assembled since T-307 r2 carry ``valid_from``/``valid_to`` on ``isin_entity``
    (the px window of the segment; NULL = open). An ``isin_entity`` without those columns --
    and snapshots with no ``isin_entity`` at all -- fall back to the px_daily window per
    (isin, entity_id), so the time-aware pick works on old snapshots too (there every ISIN
    has one segment, so the pick reduces to the plain map).
    """
    cols = {r[0] for r in con.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'isin_entity'").fetchall()}
    if cols:
        if {"valid_from", "valid_to"} <= cols:
            return "SELECT isin, entity_id, valid_from, valid_to FROM isin_entity"
        has_px = con.execute(
            "SELECT 1 FROM information_schema.tables WHERE table_name = 'px_daily' LIMIT 1").fetchone()
        if not has_px:
            return ("SELECT isin, entity_id, NULL::DATE AS valid_from, NULL::DATE AS valid_to "
                    "FROM isin_entity")
        return ("SELECT i.isin, i.entity_id, w.valid_from, w.valid_to FROM isin_entity i LEFT JOIN ("
                "SELECT isin, entity_id, min(CAST(date AS DATE)) AS valid_from, "
                "max(CAST(date AS DATE)) AS valid_to FROM px_daily GROUP BY isin, entity_id) w "
                "ON w.isin = i.isin AND w.entity_id = i.entity_id")
    return ("SELECT isin, entity_id, min(CAST(date AS DATE)) AS valid_from, "
            "max(CAST(date AS DATE)) AS valid_to FROM px_daily WHERE isin IS NOT NULL "
            "GROUP BY isin, entity_id")


def _as_date(value):
    """date/datetime/str/None -> ``datetime.date`` or None (NaT and blanks count as None)."""
    if value is None:
        return None
    text = str(value).strip()
    if text in ("", "NaT", "NaN", "nan", "None", "null"):
        return None
    date_method = getattr(value, "date", None)
    if callable(date_method):
        try:
            return date_method()
        except Exception:  # noqa: BLE001 - NaT-like values raise on .date() in some pandas versions
            return None
    try:
        from datetime import date as _date
        return _date.fromisoformat(text[:10])
    except ValueError:
        return None


def segment_windows(rows) -> dict:
    """(isin, entity_id, valid_from, valid_to) rows -> {isin: ((valid_from, valid_to, entity_id), ...)}.

    Segments are sorted by (valid_from with NULL first, entity_id); exact duplicates collapse.
    ``valid_from``/``valid_to`` may be dates, datetimes, ISO strings or None (open-ended).
    """
    by_isin: dict[str, set] = {}
    for isin, entity_id, valid_from, valid_to in rows:
        if _missing(isin) or _missing(entity_id):
            continue
        by_isin.setdefault(str(isin), set()).add((entity_id, _as_date(valid_from), _as_date(valid_to)))
    from datetime import date as _date
    return {isin: tuple(sorted(((vf, vt, ent) for ent, vf, vt in segs),
                                key=lambda s: (s[0] or _date.min, s[2])))
            for isin, segs in by_isin.items()}


def _missing(value) -> bool:
    """True for None, NaN, pandas NA/NaT and the empty string (pandas NA has no truth value)."""
    if value is None:
        return True
    try:
        return bool(value != value) or str(value) == ""
    except TypeError:          # pd.NA: comparisons return NA, whose bool() raises
        return True


def entity_for_isin(windows: dict, isin, day, *, dateless: str = "earliest") -> str | None:
    """The segment entity of ``isin`` on ``day`` -- the one time-aware pick (T-307 r2/r3).

    A reused ISIN (two segment entities, disjoint windows) maps to the segment whose window
    holds the day. With disjoint windows that is the segment with the greatest
    ``valid_from <= day``; before the first window that is none, so the first segment wins,
    and in a gap between windows the earlier segment (the one that ended) still has the
    greatest ``valid_from <= day``. An ISIN with one segment always picks it, whatever the
    day -- identical to the date-blind map.

    ``dateless`` says what a missing day means, for rows that carry no usable date at all
    (labels, name lookups): ``"earliest"`` (the r2 panel default) picks the first segment,
    ``"latest"`` picks the last segment. Dateless *labels* (T-307 r3) call this with
    ``day`` = the label's source date when one exists and ``dateless="latest"``: the label
    then lands on the segment whose window holds its source date, else on the latest
    segment -- deterministic, never merge order. Dated rows (filings, trades, events)
    always pass their real date and keep the default.
    """
    if dateless not in ("earliest", "latest"):
        raise ValueError(f"dateless must be 'earliest' or 'latest', got {dateless!r}")
    segs = None if _missing(isin) else windows.get(str(isin))
    if not segs:
        return None
    if len(segs) == 1:
        return segs[0][2]
    when = _as_date(day)
    if when is None:
        return segs[-1][2] if dateless == "latest" else segs[0][2]
    chosen = segs[0][2]
    for valid_from, _valid_to, entity_id in segs:
        if valid_from is None or valid_from <= when:
            chosen = entity_id
        else:
            break
    return chosen
