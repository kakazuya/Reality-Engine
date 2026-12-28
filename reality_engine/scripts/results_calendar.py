"""Results calendar builder and daily refresher for an equity cohort.

Reads ``board_meetings``, ``master_companies``, ``security_master``,
``symbol_isin_history`` and ``isin_rekey_log`` from ``equity_intelligence.db``
(and optionally prior-year fallbacks from ``results_xbrl.db`` and
``bse_announcements.db``) strictly via ``reality_engine.db.readonly.connect_ro``.

Only ``refresh --fetch-nse`` opens a writable connection, and only to call
``fetch_board_meetings.fetch`` for ``[-10d, +90d]`` before building.

Usage:
    python -B -m reality_engine.scripts.results_calendar build --out DIR
    python -B -m reality_engine.scripts.results_calendar refresh --out DIR
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import math
import os
import re
import sqlite3
import sys
from bisect import bisect_left
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from reality_engine.config import DATA_DIR, DB_PATH  # noqa: E402
from reality_engine.db.readonly import connect_ro  # noqa: E402
from reality_engine.scripts.board_meeting_isin import (  # noqa: E402
    BoardMeetingIsinResolver,
    clean_isin,
    iso_day,
    valid_isin,
)
from reality_engine.research import first_release as fr  # noqa: E402
from reality_engine.research import freshness  # noqa: E402

DEFAULT_COHORT = Path(r"D:\RealityEngine\experiments\cohort_10cr_20261224.csv")
DEFAULT_PERIOD_END = "2026-12-31"
DEFAULT_XBRL_DB = DATA_DIR / "results_xbrl.db"
DEFAULT_BSE_DB = DATA_DIR / "bse_announcements.db"
STALE_DAYS_THRESHOLD = 3
EXCHANGE_CALENDAR = DATA_DIR / "exchange_calendar.json"
YEARS_HELD = 6  # how far back the expected window looks

CSV_COLUMNS = [
    "isin",
    "symbol",
    "company_name",
    "avg_daily_value_inr",
    "period_end",
    "status",
    "calendar_date",
    "weekday",
    "date_source",
    "match_method",
    "matched_isin",
    "intimated_at",
    "prior_year_date",
    "is_rescheduled",
    "earlier_dates",
    "purpose",
    "note",
    "first_public_at",
    "reaction_start",
    "release_source",
    "release_state",
    "date_kind",
    "window_earliest",
    "window_latest",
    "moved_from",
    "seal_by",
]

ISSUER_PREFIX_RE = re.compile(r"^IN[EF][A-Z0-9]{4}$")

RESULTS_RE = re.compile(
    r"financial\s+result|unaudited\b.*\bresult|audited\b.*\bresult|"
    r"quarterly\b.*\bresult|half[\s-]?yearly\b.*\bresult|"
    r"standalone\b.*\bresult|consolidated\b.*\bresult",
    re.IGNORECASE,
)

# Period-end phrase guards: block delayed prior-quarter notices that land inside
# the target reporting window without naming the target quarter-end phrase.
_OTHER_END_PATTERNS: dict[int, re.Pattern[str]] = {
    3: re.compile(
        r"\bmar(?:ch)?[\s.,/-]*31(?:st|nd|rd|th)?\b|\b31(?:st|nd|rd|th)?[\s.,/-]*mar(?:ch)?\b|"
        r"(?:ended|ending)\s+(?:on\s+)?mar(?:ch)?\b|\b31[.\-/]03\b|\b03[.\-/]31\b",
        re.IGNORECASE,
    ),
    6: re.compile(
        r"\bjune?[\s.,/-]*30(?:st|nd|rd|th)?\b|\b30(?:st|nd|rd|th)?[\s.,/-]*june?\b|"
        r"(?:ended|ending)\s+(?:on\s+)?june?\b|\b30[.\-/]06\b|\b06[.\-/]30\b",
        re.IGNORECASE,
    ),
    9: re.compile(
        r"\bsep(?:t(?:ember)?)?[\s.,/-]*30(?:st|nd|rd|th)?\b|\b30(?:st|nd|rd|th)?[\s.,/-]*sep(?:t(?:ember)?)?\b|"
        r"(?:ended|ending)\s+(?:on\s+)?sep(?:t(?:ember)?)?\b|\b30[.\-/]09\b|\b09[.\-/]30\b",
        re.IGNORECASE,
    ),
    12: re.compile(
        r"\bdec(?:ember)?[\s.,/-]*31(?:st|nd|rd|th)?\b|\b31(?:st|nd|rd|th)?[\s.,/-]*dec(?:ember)?\b|"
        r"(?:ended|ending)\s+(?:on\s+)?dec(?:ember)?\b|\b31[.\-/]12\b|\b12[.\-/]31\b",
        re.IGNORECASE,
    ),
}


def shift_one_year(day_str: str, years: int = 1) -> str:
    """The same weekday nearest to the same calendar day, `years` later."""
    d = dt.date.fromisoformat(day_str[:10])
    same_day = _shift_year_by(d, years)
    return (same_day + dt.timedelta(days=(d.weekday() - same_day.weekday() + 3) % 7 - 3)).isoformat()


def _shift_year_by(day: dt.date, delta: int) -> dt.date:
    try:
        return day.replace(year=day.year + delta)
    except ValueError:
        return dt.date(day.year + delta, 2, 28)


def _load_sessions(path: Path = EXCHANGE_CALENDAR) -> list[dt.date]:
    return sorted(dt.date.fromisoformat(d) for d in json.loads(Path(path).read_text(encoding="utf-8"))["sessions"])


def _meeting_day(day_str: str, sessions: list[dt.date]) -> str:
    """A guess must be a day a board could meet: a trading day or a Saturday (the earlier one on a tie)."""
    d = dt.date.fromisoformat(day_str)
    if d.weekday() == 5 or d in sessions or not sessions[0] <= d <= sessions[-1]:
        return day_str
    saturday = d + dt.timedelta(days=(5 - d.weekday() + 3) % 7 - 3)
    near = [saturday, *sessions[max(bisect_left(sessions, d) - 1, 0): bisect_left(sessions, d) + 1]]
    return min(near, key=lambda x: (abs((x - d).days), x)).isoformat()


def _seal_by(day_str: str, sessions: list[dt.date]) -> str:
    """The last trading-day close before `day_str`; empty outside the exchange calendar."""
    d = dt.date.fromisoformat(day_str)
    i = bisect_left(sessions, d)
    if not i or d > sessions[-1] + dt.timedelta(days=1):
        return ""
    return dt.datetime.combine(sessions[i - 1], fr.CLOSE_TIME, tzinfo=fr.IST).isoformat()


def _month_end(year: int, month: int) -> dt.date:
    nxt = dt.date(year + (month == 12), 1 if month == 12 else month + 1, 1)
    return nxt - dt.timedelta(days=1)


def reporting_window(period_end: dt.date) -> tuple[str, str]:
    """Return (start, end) ISO dates covering the 3 calendar months after period_end."""
    start = period_end + dt.timedelta(days=1)
    end_month = ((period_end.month - 1 + 3) % 12) + 1
    end_year = period_end.year + ((period_end.month - 1 + 3) // 12)
    end = _month_end(end_year, end_month)
    return start.isoformat(), end.isoformat()


def _clean_desc(text: object, limit: int = 240) -> str:
    s = " ".join(str(text or "").split())
    if len(s) <= limit:
        return s
    return s[: limit - 3].rstrip() + "..."


def _is_results_notice(purpose: object, description: object) -> bool:
    return bool(RESULTS_RE.search(f"{purpose or ''} {description or ''}"))


def _is_wrong_period(purpose: object, description: object, target_month: int) -> bool:
    """True when the text names another quarter-end and not the target one.

    "quarter ended X" and "Q2 FY27" decide first; bare dates decide only without them, so a
    September notice that also mentions 31 December stays a September notice.
    """
    text = f"{purpose or ''} {description or ''}"
    named = {end.month for end in fr.parse_period_ends(text)}
    if not named:
        named = {m for m, pat in _OTHER_END_PATTERNS.items() if pat.search(text)}
    return bool(named) and target_month not in named


def _purpose_rank(purpose: object) -> int:
    p = str(purpose or "").strip().lower()
    if "financial results" in p:
        return 2
    if "result" in p:
        return 1
    return 0


def _weekday_name(day_str: str) -> str:
    if not day_str:
        return ""
    return dt.date.fromisoformat(day_str).strftime("%A")


def _issuer_prefix(isin: str) -> str | None:
    if valid_isin(isin) and ISSUER_PREFIX_RE.fullmatch(isin[:7]):
        return isin[:7]
    return None


def _load_cohort(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    liquid_group = path.resolve() == DEFAULT_COHORT.resolve()
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        if not reader.fieldnames or "isin" not in reader.fieldnames:
            raise ValueError(f"Cohort CSV missing 'isin' column: {path}")
        for raw in reader:
            isin = clean_isin(raw.get("isin"))
            if not isin:
                raise ValueError(f"Invalid ISIN in cohort CSV: {raw!r}")
            if isin in seen:
                raise ValueError(f"Duplicate ISIN in cohort CSV: {isin}")
            seen.add(isin)
            sym = str(raw.get("s") or raw.get("symbol") or "").strip()
            val_raw = raw.get("v") or raw.get("avg_daily_value_inr") or ""
            try:
                val = float(val_raw) if str(val_raw).strip() else ""
            except ValueError:
                val = str(val_raw).strip()
            if liquid_group and (not isinstance(val, float) or not math.isfinite(val) or val < 100_000_000):
                raise ValueError(f"Invalid or below-floor turnover in January cohort: {isin}")
            rows.append({"isin": isin, "symbol": sym, "avg_daily_value_inr": val})
    if not rows:
        raise ValueError(f"Cohort CSV is empty: {path}")
    return rows


def _pick_notice(notices: list[dict[str, Any]]) -> dict[str, Any]:
    """Select the authoritative notice for a company in one window.

    Chooses latest ``intimated_at`` (tie-break: ``Financial Results`` purpose over
    generic ``Board Meeting Intimation``, then latest ``meeting_date``). Keeps the
    winning notice's ``meeting_date`` and ``intimated_at`` while surfacing the most
    informative ``Financial Results`` purpose/description on that same meeting_date.
    """
    winner = max(
        notices,
        key=lambda r: (r["intimated_at"] or "", _purpose_rank(r["purpose"]), r["meeting_date"]),
    )
    chosen_date = winner["meeting_date"]
    distinct_dates = sorted({r["meeting_date"] for r in notices})
    earlier = [d for d in distinct_dates if d != chosen_date]

    purpose = winner["purpose"]
    description = winner["description"]
    attachment = winner["attachment"]
    if _purpose_rank(purpose) == 0:
        same_day_fr = [r for r in notices if r["meeting_date"] == chosen_date and _purpose_rank(r["purpose"]) > 0]
        if same_day_fr:
            best_fr = max(same_day_fr, key=lambda r: (r["intimated_at"] or "", _purpose_rank(r["purpose"])))
            purpose = best_fr["purpose"]
            description = best_fr["description"]
            attachment = best_fr["attachment"] or attachment

    return {
        "meeting_date": chosen_date,
        "intimated_at": winner["intimated_at"],
        "purpose": purpose,
        "description": _clean_desc(description),
        "attachment": attachment,
        "match_method": winner["match_method"],
        "matched_isin": winner["matched_isin"],
        "is_rescheduled": bool(earlier),
        "earlier_dates": "|".join(earlier),
        "notice_count": len(notices),
    }


def _resolve_isin_to_cohort(
    cand_isin: str | None,
    isin_lookup: dict[str, tuple[str, str]],
    unique_prefix: dict[str, str],
) -> tuple[str, str] | None:
    if not cand_isin:
        return None
    hit = isin_lookup.get(cand_isin)
    if hit:
        return hit
    pfx = _issuer_prefix(cand_isin)
    if pfx and pfx in unique_prefix:
        return (unique_prefix[pfx], "issuer_prefix")
    return None


def _earliest_listing_date(c_isin: str, company_isins: dict[str, set[str]], resolver: BoardMeetingIsinResolver) -> str:
    dates: list[str] = []
    search_isins = [c_isin] + sorted(company_isins.get(c_isin, set()) - {c_isin})
    for scope in ([c_isin], search_isins[1:]):
        for i in scope:
            for sec in resolver._security_by_isin.get(i, ()):
                for key in ("first_trade", "nse_listing_date"):
                    d = iso_day(sec.get(key))
                    if d:
                        dates.append(d)
            for _, _, fday, _ in resolver._sih_by_isin.get(i, ()):
                if fday:
                    dates.append(fday)
        if dates:
            break
    return min(dates) if dates else ""


def _read_metadata(
    cohort_isins: list[str],
    company_isins: dict[str, set[str]],
    resolver: BoardMeetingIsinResolver,
) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Return (symbols, names, unique_bse_code_to_cohort_isin)."""
    symbols: dict[str, str] = {}
    names: dict[str, str] = {}
    bse_owners: dict[str, set[str]] = defaultdict(set)
    has_nse_listing_col = "nse_listing_date" in resolver._columns("security_master")
    listing_by_isin: dict[str, str] = {}
    if has_nse_listing_col:
        for raw_isin, nse_ld in resolver.conn.execute(
            "SELECT isin, nse_listing_date FROM security_master WHERE nse_listing_date IS NOT NULL"
        ):
            ci = clean_isin(raw_isin)
            d = iso_day(nse_ld)
            if ci and d:
                listing_by_isin[ci] = d
                for rec in resolver._security_by_isin.get(ci, ()):
                    rec.setdefault("nse_listing_date", d)

    for c_isin in cohort_isins:
        related = company_isins.get(c_isin, {c_isin})
        master = resolver._master_by_isin.get(c_isin)
        sym = (master or {}).get("nse_symbol", "")
        name = (master or {}).get("name", "")
        if master and master.get("bse_code"):
            bse_owners[master["bse_code"].strip()].add(c_isin)
        for other in sorted(related):
            m2 = resolver._master_by_isin.get(other)
            if m2:
                if not sym and m2.get("nse_symbol"):
                    sym = m2["nse_symbol"]
                if not name and m2.get("name"):
                    name = m2["name"]
                if m2.get("bse_code"):
                    bse_owners[m2["bse_code"].strip()].add(c_isin)
            for sec in resolver._security_by_isin.get(other, ()):
                if not sym and sec.get("nse_symbol"):
                    sym = sec["nse_symbol"]
                if not name and sec.get("name"):
                    name = sec["name"]
                if sec.get("bse_code"):
                    bse_owners[sec["bse_code"].strip()].add(c_isin)
        if sym:
            symbols[c_isin] = sym
        if name:
            names[c_isin] = name

    unique_bse = {code: next(iter(owners)) for code, owners in bse_owners.items() if code and len(owners) == 1}
    return symbols, names, unique_bse


def _fetch_bm_notices(
    con: sqlite3.Connection,
    resolver: BoardMeetingIsinResolver,
    isin_lookup: dict[str, tuple[str, str]],
    unique_prefix: dict[str, str],
    win_start: str,
    win_end: str,
    target_month: int,
    cutoff: dt.datetime,
) -> dict[str, list[dict[str, Any]]]:
    by_company: dict[str, list[dict[str, Any]]] = defaultdict(list)
    sql = (
        "SELECT symbol, isin, idx, meeting_date, purpose, description, intimated_at, attachment "
        "FROM board_meetings WHERE meeting_date >= ? AND meeting_date <= ?"
    )
    for symbol, raw_isin, idx, meeting_date, purpose, desc, intimated_at, attachment in con.execute(
        sql, (win_start, win_end)
    ):
        if not _is_results_notice(purpose, desc):
            continue
        if _is_wrong_period(purpose, desc, target_month):
            continue
        try:
            stamp, precision = fr.parse_ist(intimated_at)
        except ValueError:
            continue
        if precision != "second" or stamp is None or stamp > cutoff:
            continue
        cleaned = clean_isin(raw_isin)
        used_null_resolver = False
        if cleaned is None:
            day = iso_day(intimated_at) or iso_day(meeting_date)
            cleaned = resolver.resolve(None, symbol, day, idx)
            if cleaned is None:
                continue
            used_null_resolver = True
        hit = _resolve_isin_to_cohort(cleaned, isin_lookup, unique_prefix)
        if hit is None:
            continue
        c_isin, method = hit
        if used_null_resolver:
            method = "sih_null_isin_resolved"
        by_company[c_isin].append(
            {
                "symbol": str(symbol or "").strip(),
                "meeting_date": str(meeting_date or "")[:10],
                "purpose": str(purpose or "").strip(),
                "description": str(desc or "").strip(),
                "intimated_at": str(intimated_at or "").strip(),
                "attachment": str(attachment or "").strip(),
                "match_method": method,
                "matched_isin": cleaned,
            }
        )
    return by_company


def _fetch_xbrl_prior(
    xbrl_path: Path,
    prior_period_end: dt.date,
    prior_win_start: str,
    prior_win_end: str,
    isin_lookup: dict[str, tuple[str, str]],
    unique_prefix: dict[str, str],
    needed: set[str],
) -> dict[str, dict[str, str]]:
    if not needed or not xbrl_path.exists():
        return {}
    pe_lo = (prior_period_end - dt.timedelta(days=5)).isoformat()
    pe_hi = (prior_period_end + dt.timedelta(days=5)).isoformat()
    con = connect_ro(xbrl_path, timeout_s=120)
    try:
        has_fi = (
            con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='filings_isin'").fetchone()
            is not None
        )
        if has_fi:
            sql = (
                "SELECT COALESCE(fi.isin, f.isin), f.board_meeting, f.broadcast_ts "
                "FROM filings f LEFT JOIN filings_isin fi ON fi.file = f.file "
                "WHERE f.period_end BETWEEN ? AND ?"
            )
        else:
            sql = "SELECT isin, board_meeting, broadcast_ts FROM filings WHERE period_end BETWEEN ? AND ?"
        cands: dict[str, list[tuple[int, str, str, str, str]]] = defaultdict(list)
        for raw_isin, bm, bts in con.execute(sql, (pe_lo, pe_hi)):
            ci = clean_isin(raw_isin)
            if not ci:
                continue
            hit = _resolve_isin_to_cohort(ci, isin_lookup, unique_prefix)
            if hit is None or hit[0] not in needed:
                continue
            c_isin, method = hit
            bm_day = iso_day(bm)
            bts_day = iso_day(bts)
            if bm_day and prior_win_start <= bm_day <= prior_win_end:
                cands[c_isin].append((1, str(bts or ""), bm_day, method, ci))
            elif bts_day and prior_win_start <= bts_day <= prior_win_end:
                cands[c_isin].append((0, str(bts or ""), bts_day, method, ci))
    finally:
        con.close()

    out: dict[str, dict[str, str]] = {}
    for c_isin, items in cands.items():
        # Prefer rows with valid board_meeting date, then earliest broadcast_ts? Use latest
        # board_meeting-backed row so revised/consolidated rows reflect the meeting date.
        best = max(items, key=lambda t: (t[0], t[1]))
        out[c_isin] = {"prior_year_date": best[2], "match_method": best[3], "matched_isin": best[4]}
    return out


def _fetch_bse_prior(
    bse_path: Path,
    prior_win_start: str,
    prior_win_end: str,
    target_month: int,
    unique_bse: dict[str, str],
    needed: set[str],
) -> dict[str, dict[str, str]]:
    if not needed or not bse_path.exists():
        return {}
    con = connect_ro(bse_path, timeout_s=120)
    try:
        # Always bound DT_TM to use idx_ann_dt_tm; never scan NEWS_DT.
        sql = (
            "SELECT SCRIP_CD, DT_TM, NEWSSUB, HEADLINE "
            "FROM ann WHERE DT_TM BETWEEN ? AND ? AND SUBCATNAME LIKE '%Financial Results%'"
        )
        cands: dict[str, list[tuple[str, str]]] = defaultdict(list)
        for scrip_cd, dt_tm, newssub, headline in con.execute(
            sql, (prior_win_start, prior_win_end + "T23:59:59.999")
        ):
            code = str(scrip_cd or "").strip()
            c_isin = unique_bse.get(code)
            if not c_isin or c_isin not in needed:
                continue
            if _is_wrong_period(newssub, headline, target_month):
                continue
            day = iso_day(dt_tm)
            if not day:
                continue
            cands[c_isin].append((str(dt_tm or ""), day))
    finally:
        con.close()

    out: dict[str, dict[str, str]] = {}
    for c_isin, items in cands.items():
        # Earliest qualifying Financial Results filing avoids later corrigenda.
        best = min(items, key=lambda t: t[0])
        out[c_isin] = {"prior_year_date": best[1], "match_method": "bse_code", "matched_isin": c_isin}
    return out


def _bucket_for_date(day_str: str, period_end: dt.date) -> str:
    if not day_str:
        return "unscheduled"
    d = dt.date.fromisoformat(day_str)
    if period_end.month == 12:
        if d.month == 1 and d.day <= 14:
            return "Jan 1-14"
        if d.month == 1:
            return "Jan 15-31"
        if d.month == 2 and d.day <= 14:
            return "Feb 1-14"
        return "Feb 15+"
    start = period_end + dt.timedelta(days=1)
    offset = (d - start).days
    if offset < 14:
        return "Days 1-14"
    if offset < 31:
        return "Days 15-31"
    if offset < 45:
        return "Days 32-45"
    return "Days 46+"


def _compute_stale_warning(bm_max_intimated_at: str, as_of_date: dt.date) -> bool:
    day = iso_day(bm_max_intimated_at)
    if not day:
        return True
    return not 0 <= (as_of_date - dt.date.fromisoformat(day)).days <= STALE_DAYS_THRESHOLD


def _append_note(note: str, extra: str) -> str:
    if not note:
        return extra
    if extra in note:
        return note
    return f"{note}; {extra}"


def _load_release_table(path: Path | None, fresh_at: dt.datetime | None = None) -> tuple[dict | None, str]:
    """(table, why not). An absent, empty or stale table is pending, never an answer."""
    try:
        table = fr.load_table(path, fresh_at=fresh_at)
    except (FileNotFoundError, freshness.Stale) as exc:
        return None, str(exc)
    return (table, "") if table else (None, f"release table has no rows: {path or fr.TABLE_PATH}")


def _table_data_through(path: Path | None) -> str | None:
    summary = Path(path or fr.TABLE_PATH).parent / "summary.json"
    return json.loads(summary.read_text(encoding="utf-8")).get("data_through") if summary.exists() else None


def _apply_first_release(
    row: dict[str, Any], table: dict, isins: list[str], period_end: str, as_of_str: str
) -> None:
    """`usable` is proven and releases the row; any other state is only shown."""
    found = None
    for isin in isins:
        found = fr.release_window(isin, period_end, as_of=as_of_str, table=table)
        if found:
            break
        quarter = table.get((isin, dt.date.fromisoformat(period_end)))
        if quarter and quarter["state"] == "none":
            # Empty evidence under one ISIN cannot clear a linked ISIN's filing.
            row["release_state"] = "none"
    if not found:
        return
    public_by = found["public_by"].isoformat()
    row["release_state"] = found["state"]
    row["first_public_at"] = public_by
    row["reaction_start"] = found["reaction_start"].isoformat() if found.get("reaction_start") else ""
    row["release_source"] = found.get("public_by_source") or ""
    row["seal_by"] = ""  # the figures are certainly out: nothing can be sealed now
    if found["state"] != "usable":
        row["note"] = _append_note(row["note"], f"release_state={found['state']}, not proven")
        return
    row["status"] = "released"
    row["date_source"] = "first_release"
    row["calendar_date"] = public_by[:10]
    row["weekday"] = _weekday_name(public_by[:10])
    row["window_earliest"] = row["window_latest"] = row["moved_from"] = ""


def _prior_year_dates(
    years: int,
    pe_date: dt.date,
    con: sqlite3.Connection,
    resolver: BoardMeetingIsinResolver,
    isin_lookup: dict[str, tuple[str, str]],
    unique_prefix: dict[str, str],
    xbrl_db_path: Path | None,
    bse_db_path: Path | None,
    unique_bse: dict[str, str],
    needed: set[str],
    cutoff: dt.datetime,
) -> tuple[dict[str, list], dict[str, dict], dict[str, dict]]:
    """Notices, XBRL and BSE dates of the same quarter `years` earlier, each source only for the rest."""
    prior_end_date = _shift_year_by(pe_date, -years)
    start, end = reporting_window(prior_end_date)
    notices = _fetch_bm_notices(con, resolver, isin_lookup, unique_prefix, start, end, pe_date.month, cutoff)
    left = needed - set(notices)
    xbrl = (
        _fetch_xbrl_prior(Path(xbrl_db_path), prior_end_date, start, end, isin_lookup, unique_prefix, left)
        if xbrl_db_path is not None else {}
    )
    left -= set(xbrl)
    bse = (
        _fetch_bse_prior(Path(bse_db_path), start, end, pe_date.month, unique_bse, left)
        if bse_db_path is not None else {}
    )
    return notices, xbrl, bse


def build_calendar(
    *,
    cohort_path: Path = DEFAULT_COHORT,
    period_end: str = DEFAULT_PERIOD_END,
    db_path: Path = DB_PATH,
    xbrl_db_path: Path | None = None,
    bse_db_path: Path | None = None,
    as_of: str | None = None,
    release_table_path: Path | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Build the results calendar rows and summary dict using read-only DB connections."""
    cohort = _load_cohort(Path(cohort_path))
    pe_date = dt.date.fromisoformat(period_end)
    prior_pe_date = _shift_year_by(pe_date, -1)
    target_start, target_end = reporting_window(pe_date)
    prior_start, prior_end = reporting_window(prior_pe_date)
    as_of_str = as_of or dt.datetime.now().isoformat(timespec="seconds")
    as_of_date = dt.date.fromisoformat(iso_day(as_of_str) or dt.date.today().isoformat())

    cutoff, _ = fr.parse_ist(as_of_str)
    if cutoff is None:
        raise ValueError("missing calendar cutoff")

    # a run for today refuses a stale release table; a replay (`as_of`) reads what it is given
    release_table, release_note = _load_release_table(release_table_path, None if as_of else dt.datetime.now())
    release_check_status = (
        "active_first_release" if release_table is not None else "pending_first_release_table"
    )
    sessions = _load_sessions()

    cohort_isins = [c["isin"] for c in cohort]

    con = connect_ro(Path(db_path), timeout_s=30)
    try:
        resolver = BoardMeetingIsinResolver(con)
        resolver._load()
        isin_lookup: dict[str, tuple[str, str]] = {}
        chain_owners: dict[str, set[str]] = defaultdict(set)
        prefix_owners: dict[str, set[str]] = defaultdict(set)
        company_isins: dict[str, set[str]] = {}
        for c_isin in cohort_isins:
            isin_lookup[c_isin] = (c_isin, "direct_isin")
            related = resolver._company_isins(c_isin)
            company_isins[c_isin] = set(related)
            for other in related:
                if other != c_isin:
                    chain_owners[other].add(c_isin)
            pfx = _issuer_prefix(c_isin)
            if pfx:
                prefix_owners[pfx].add(c_isin)
        for other, owners in chain_owners.items():
            if other not in isin_lookup and len(owners) == 1:
                isin_lookup[other] = (next(iter(owners)), "isin_chain")
        unique_prefix = {
            pfx: next(iter(owners)) for pfx, owners in prefix_owners.items() if len(owners) == 1
        }
        symbols, names, unique_bse = _read_metadata(cohort_isins, company_isins, resolver)

        bm_max_row = con.execute("SELECT MAX(intimated_at) FROM board_meetings").fetchone()
        bm_max_intimated_at = str(bm_max_row[0] or "") if bm_max_row else ""

        target_notices = _fetch_bm_notices(
            con, resolver, isin_lookup, unique_prefix, target_start, target_end, pe_date.month, cutoff
        )
        history = [
            _prior_year_dates(
                years, pe_date, con, resolver, isin_lookup, unique_prefix,
                xbrl_db_path, bse_db_path, unique_bse, set(cohort_isins), cutoff,
            )
            for years in range(1, YEARS_HELD + 1)
        ]
        earliest_map = {
            c_isin: _earliest_listing_date(c_isin, company_isins, resolver) for c_isin in cohort_isins
        }
    finally:
        con.close()

    prior_notices, xbrl_prior, bse_prior = history[0]
    shifted: dict[str, list[str]] = defaultdict(list)
    for years, (notices, xbrl, bse) in enumerate(history, start=1):
        for c_isin in cohort_isins:
            if c_isin in notices:
                day = _pick_notice(notices[c_isin])["meeting_date"]
            else:
                day = (xbrl.get(c_isin) or bse.get(c_isin) or {}).get("prior_year_date")
            if day:
                shifted[c_isin].append(_meeting_day(shift_one_year(day, years), sessions))

    rows: list[dict[str, Any]] = []
    for item in cohort:
        c_isin = item["isin"]
        sym = symbols.get(c_isin) or item["symbol"]
        name = names.get(c_isin, "")
        val = item["avg_daily_value_inr"]

        if c_isin in target_notices:
            picked = _pick_notice(target_notices[c_isin])
            cal_date = picked["meeting_date"]
            row = {
                "isin": c_isin,
                "symbol": sym or target_notices[c_isin][0]["symbol"],
                "company_name": name,
                "avg_daily_value_inr": val,
                "period_end": period_end,
                "status": "announced",
                "calendar_date": cal_date,
                "weekday": _weekday_name(cal_date),
                "date_source": "board_meetings",
                "match_method": picked["match_method"],
                "matched_isin": picked["matched_isin"],
                "intimated_at": picked["intimated_at"],
                "prior_year_date": "",
                "is_rescheduled": "True" if picked["is_rescheduled"] else "False",
                "earlier_dates": picked["earlier_dates"],
                "purpose": picked["purpose"],
                "note": picked["description"],
            }
        elif c_isin in prior_notices:
            picked = _pick_notice(prior_notices[c_isin])
            py_date = picked["meeting_date"]
            cal_date = shift_one_year(py_date)
            row = {
                "isin": c_isin,
                "symbol": sym or prior_notices[c_isin][0]["symbol"],
                "company_name": name,
                "avg_daily_value_inr": val,
                "period_end": period_end,
                "status": "expected, not announced",
                "calendar_date": cal_date,
                "weekday": _weekday_name(cal_date),
                "date_source": "prior_board_meetings",
                "match_method": picked["match_method"],
                "matched_isin": picked["matched_isin"],
                "intimated_at": "",
                "prior_year_date": py_date,
                "is_rescheduled": "False",
                "earlier_dates": "",
                "purpose": picked["purpose"],
                "note": f"projected from prior-year meeting {py_date}",
            }
        elif c_isin in xbrl_prior:
            info = xbrl_prior[c_isin]
            py_date = info["prior_year_date"]
            cal_date = shift_one_year(py_date)
            row = {
                "isin": c_isin,
                "symbol": sym,
                "company_name": name,
                "avg_daily_value_inr": val,
                "period_end": period_end,
                "status": "expected, not announced",
                "calendar_date": cal_date,
                "weekday": _weekday_name(cal_date),
                "date_source": "prior_results_xbrl",
                "match_method": info["match_method"],
                "matched_isin": info["matched_isin"],
                "intimated_at": "",
                "prior_year_date": py_date,
                "is_rescheduled": "False",
                "earlier_dates": "",
                "purpose": "Financial Results",
                "note": f"projected from prior-year XBRL filing {py_date}",
            }
        elif c_isin in bse_prior:
            info = bse_prior[c_isin]
            py_date = info["prior_year_date"]
            cal_date = shift_one_year(py_date)
            row = {
                "isin": c_isin,
                "symbol": sym,
                "company_name": name,
                "avg_daily_value_inr": val,
                "period_end": period_end,
                "status": "expected, not announced",
                "calendar_date": cal_date,
                "weekday": _weekday_name(cal_date),
                "date_source": "prior_bse_announcements",
                "match_method": info["match_method"],
                "matched_isin": info["matched_isin"],
                "intimated_at": "",
                "prior_year_date": py_date,
                "is_rescheduled": "False",
                "earlier_dates": "",
                "purpose": "Financial Results",
                "note": f"projected from prior-year BSE filing {py_date}",
            }
        else:
            earliest = earliest_map.get(c_isin, "")
            note = (
                f"listed after prior Q3 window ({earliest})"
                if earliest and earliest >= prior_start
                else "no prior Oct-Dec result in stores"
            )
            row = {
                "isin": c_isin,
                "symbol": sym,
                "company_name": name,
                "avg_daily_value_inr": val,
                "period_end": period_end,
                "status": "unscheduled_no_prior",
                "calendar_date": "",
                "weekday": "",
                "date_source": "none",
                "match_method": "",
                "matched_isin": "",
                "intimated_at": "",
                "prior_year_date": "",
                "is_rescheduled": "False",
                "earlier_dates": "",
                "purpose": "",
                "note": note,
            }
        for column in ("first_public_at", "reaction_start", "release_source", "release_state",
                       "date_kind", "window_earliest", "window_latest", "moved_from", "seal_by"):
            row[column] = ""
        if row["status"] == "announced":
            row["date_kind"] = "announced"
            row["window_earliest"] = row["window_latest"] = row["calendar_date"]
        elif row["calendar_date"]:
            row["date_kind"] = "expected"
            guess = row["calendar_date"]
            moved = _meeting_day(guess, sessions)
            if moved != guess:
                row.update(calendar_date=moved, weekday=_weekday_name(moved), moved_from=guess)
                row["note"] = _append_note(row["note"], f"moved from {_weekday_name(guess)} {guess}")
            row["window_earliest"] = min([moved, *shifted[c_isin]])
            row["window_latest"] = max([moved, *shifted[c_isin]])
        if row["window_earliest"]:
            row["seal_by"] = _seal_by(row["window_earliest"], sessions)
        if release_table is not None:
            isins = [c_isin, *sorted(company_isins[c_isin] - {c_isin})]
            _apply_first_release(row, release_table, isins, period_end, as_of_str)
        rows.append(row)

    rows.sort(key=lambda r: (r["calendar_date"] == "", r["calendar_date"], r["isin"]))

    status_counts = Counter(r["status"] for r in rows)
    source_counts = Counter(r["date_source"] for r in rows)
    method_counts = Counter(r["match_method"] or "none" for r in rows)
    bucket_order = (
        ["Jan 1-14", "Jan 15-31", "Feb 1-14", "Feb 15+", "unscheduled"]
        if pe_date.month == 12
        else ["Days 1-14", "Days 15-31", "Days 32-45", "Days 46+", "unscheduled"]
    )
    bucket_counts_raw = Counter(_bucket_for_date(r["calendar_date"], pe_date) for r in rows)
    weekly_buckets = {k: bucket_counts_raw.get(k, 0) for k in bucket_order}

    summary: dict[str, Any] = {
        "cohort_size": len(rows),
        "period_end": period_end,
        "target_window": [target_start, target_end],
        "prior_window": [prior_start, prior_end],
        "as_of": as_of_str,
        "built_at": dt.datetime.now().isoformat(timespec="seconds"),
        "bm_max_intimated_at": bm_max_intimated_at,
        "stale_warning": _compute_stale_warning(bm_max_intimated_at, as_of_date),
        "counts_by_status": dict(sorted(status_counts.items())),
        "counts_by_date_source": dict(sorted(source_counts.items())),
        "counts_by_match_method": dict(sorted(method_counts.items())),
        "weekly_buckets": weekly_buckets,
        "release_check_status": release_check_status,
        "release_check_note": release_note,
        "release_data_through": _table_data_through(release_table_path) if release_table is not None else None,
        "release_states": dict(sorted(Counter(r["release_state"] for r in rows if r["release_state"]).items())),
        "release_table_latest_evidence": max(
            (r["known_at"].isoformat() for r in (release_table or {}).values() if r.get("known_at")), default=""
        ),
    }
    return rows, summary


def _render_summary_md(rows: list[dict[str, Any]], summary: dict[str, Any]) -> str:
    as_of_date = dt.date.fromisoformat(iso_day(summary["as_of"]) or dt.date.today().isoformat())
    next_14_end = (as_of_date + dt.timedelta(days=14)).isoformat()
    next_14_start = as_of_date.isoformat()
    next_14_ann = sum(
        1 for r in rows if r["status"] == "announced" and next_14_start <= r["calendar_date"] <= next_14_end
    )
    next_14_exp = sum(
        1 for r in rows if r["status"] == "expected, not announced" and next_14_start <= r["calendar_date"] <= next_14_end
    )
    earliest_ann = [r for r in rows if r["status"] == "announced"][:12]

    lines = [
        f"# Results Calendar Summary (`period_end={summary['period_end']}`)",
        "",
        f"- Built: `{summary['built_at']}` | As of: `{summary['as_of']}` | Cohort: `{summary['cohort_size']}`",
        f"- Latest `board_meetings.intimated_at`: `{summary['bm_max_intimated_at'] or 'none'}` | Stale warning: `{summary['stale_warning']}`",
        f"- Release check status: `{summary['release_check_status']}`",
        f"- Next 14 days (`{next_14_start}` .. `{next_14_end}`): **{next_14_ann}** announced, **{next_14_exp}** expected",
        "",
        "## Status Counts",
        "| Status | Count |",
        "| --- | ---: |",
    ]
    for k, v in summary["counts_by_status"].items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## Date Source", "| Source | Count |", "| --- | ---: |"]
    for k, v in summary["counts_by_date_source"].items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## Match Method", "| Method | Count |", "| --- | ---: |"]
    for k, v in summary["counts_by_match_method"].items():
        lines.append(f"| {k} | {v} |")
    if summary["release_check_note"]:
        lines.append(f"\nRelease check pending: {summary['release_check_note']}")
    lines.append(f"\nLatest release evidence in the table: `{summary['release_table_latest_evidence'] or 'none'}`")
    lines += ["", "## Release States", "| State | Count |", "| --- | ---: |"]
    for k, v in summary["release_states"].items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## Date Buckets", "| Bucket | Count |", "| --- | ---: |"]
    for k, v in summary["weekly_buckets"].items():
        lines.append(f"| {k} | {v} |")
    lines += ["", "## Earliest Announced", "| Date | Day | Symbol | ISIN | Intimated At |", "| --- | --- | --- | --- | --- |"]
    for r in earliest_ann:
        lines.append(f"| {r['calendar_date']} | {r['weekday']} | {r['symbol']} | {r['isin']} | {r['intimated_at']} |")
    if not earliest_ann:
        lines.append("| (none) | | | | |")
    return "\n".join(lines) + "\n"


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def _atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=CSV_COLUMNS)
        w.writeheader()
        w.writerows(rows)
    os.replace(tmp, path)


def write_artifacts(out_dir: Path, rows: list[dict[str, Any]], summary: dict[str, Any]) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    _atomic_write_csv(out_dir / "calendar.csv", rows)
    _atomic_write_text(out_dir / "calendar_summary.json", json.dumps(summary, indent=2) + "\n")
    _atomic_write_text(out_dir / "calendar_summary.md", _render_summary_md(rows, summary))


def _read_prev_calendar(path: Path) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    out: dict[str, dict[str, str]] = {}
    with path.open("r", encoding="utf-8", newline="") as fh:
        for row in csv.DictReader(fh):
            isin = str(row.get("isin") or "").strip()
            if isin:
                out[isin] = row
    return out


def refresh_calendar(
    *,
    cohort_path: Path = DEFAULT_COHORT,
    period_end: str = DEFAULT_PERIOD_END,
    db_path: Path = DB_PATH,
    xbrl_db_path: Path | None = None,
    bse_db_path: Path | None = None,
    out_dir: Path,
    as_of: str | None = None,
    fetch_nse: bool = False,
    release_table_path: Path | None = None,
) -> dict[str, Any]:
    """Build atomically into out_dir, diff against prior calendar.csv, and log one JSONL line."""
    as_of_str = as_of or dt.datetime.now().isoformat(timespec="seconds")
    as_of_date = dt.date.fromisoformat(iso_day(as_of_str) or dt.date.today().isoformat())

    if fetch_nse:
        from reality_engine.scripts import fetch_board_meetings

        wdb = sqlite3.connect(Path(db_path), timeout=600)
        try:
            wdb.executescript(fetch_board_meetings.DDL)
            fetch_board_meetings.fetch(
                wdb,
                as_of_date - dt.timedelta(days=10),
                as_of_date + dt.timedelta(days=90),
            )
        finally:
            wdb.close()

    out_path = Path(out_dir)
    prev = _read_prev_calendar(out_path / "calendar.csv")

    rows, summary = build_calendar(
        cohort_path=cohort_path,
        period_end=period_end,
        db_path=db_path,
        xbrl_db_path=xbrl_db_path,
        bse_db_path=bse_db_path,
        as_of=as_of,
        release_table_path=release_table_path,
    )
    if not as_of:
        if summary["release_check_status"] != "active_first_release":
            raise freshness.Stale("release table absent, empty or stale")
        if summary["stale_warning"]:
            raise freshness.Stale("board meeting notices are stale")
    write_artifacts(out_path, rows, summary)

    curr = {r["isin"]: r for r in rows}
    newly_announced: list[str] = []
    date_changed: list[str] = []
    dropped_notices: list[str] = []
    if prev:
        for isin, r in sorted(curr.items()):
            p = prev.get(isin)
            if r["status"] == "announced" and (not p or p.get("status") != "announced"):
                newly_announced.append(isin)
            if p and p.get("calendar_date", "") != r["calendar_date"]:
                date_changed.append(isin)
        for isin, p in sorted(prev.items()):
            c = curr.get(isin)
            if p.get("status") == "announced" and (not c or c["status"] != "announced"):
                dropped_notices.append(isin)

    log_entry = {
        "as_of": as_of_str,
        "bm_max_intimated_at": summary["bm_max_intimated_at"],
        "stale_warning": summary["stale_warning"],
        "counts_by_status": summary["counts_by_status"],
        "newly_announced": newly_announced,
        "date_changed": date_changed,
        "dropped_notices": dropped_notices,
    }
    log_path = out_path / "refresh_log.jsonl"
    with log_path.open("a", encoding="utf-8", newline="\n") as fh:
        fh.write(json.dumps(log_entry) + "\n")
    return log_entry


def _optional_db(arg: str | None, default: Path) -> Path | None:
    if arg is None:
        return default if default.exists() else None
    if str(arg).strip().lower() in ("", "none"):
        return None
    p = Path(arg)
    return p if p.exists() else None


def _add_common_args(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--cohort", type=Path, default=DEFAULT_COHORT)
    ap.add_argument("--period-end", default=DEFAULT_PERIOD_END)
    ap.add_argument("--db", type=Path, default=DB_PATH)
    ap.add_argument("--xbrl-db", default=None)
    ap.add_argument("--bse-db", default=None)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--as-of", default=None)
    ap.add_argument("--release-table", type=Path, default=None, help="default: the current first_release table")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Build or refresh the equity results calendar.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_build = sub.add_parser("build", help="Build calendar artifacts into --out.")
    _add_common_args(p_build)

    p_refresh = sub.add_parser("refresh", help="Atomically refresh calendar artifacts and append refresh_log.jsonl.")
    _add_common_args(p_refresh)
    p_refresh.add_argument("--fetch-nse", action="store_true", help="Refresh board_meetings (-10..+90d) from NSE first.")

    args = ap.parse_args(argv)
    xbrl_db = _optional_db(args.xbrl_db, DEFAULT_XBRL_DB)
    bse_db = _optional_db(args.bse_db, DEFAULT_BSE_DB)

    if args.cmd == "build":
        rows, summary = build_calendar(
            cohort_path=args.cohort,
            period_end=args.period_end,
            db_path=args.db,
            xbrl_db_path=xbrl_db,
            bse_db_path=bse_db,
            as_of=args.as_of,
            release_table_path=args.release_table,
        )
        write_artifacts(args.out, rows, summary)
        print(json.dumps({"cohort_size": summary["cohort_size"], "counts_by_status": summary["counts_by_status"], "stale_warning": summary["stale_warning"], "release_check_status": summary["release_check_status"], "release_states": summary["release_states"]}))
    else:
        entry = refresh_calendar(
            cohort_path=args.cohort,
            period_end=args.period_end,
            db_path=args.db,
            xbrl_db_path=xbrl_db,
            bse_db_path=bse_db,
            out_dir=args.out,
            as_of=args.as_of,
            fetch_nse=args.fetch_nse,
            release_table_path=args.release_table,
        )
        print(json.dumps(entry))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
