"""One ISIN rule for board-meeting rows (daily runner, old loader, one-time fix).

A value is stored as ``isin`` only when it is a valid ISIN (shape and Luhn check
digit).  For SME rows the exchange field is a running number, so the ISIN comes
from the company that carried the NSE symbol on the day of the notice.  The
notice day must lie in a dated ``symbol_isin_history`` window of the symbol, or
at most 45 days after the symbol's newest window end with no other company
holding the symbol since.  Other dated sources (BSE windows of the same ISIN,
``isin_rekey_log`` and a same-company predecessor whose window covers the day)
can show that a candidate ISIN did not exist yet on that day; then the unique
predecessor is taken, otherwise NULL.
"""

from __future__ import annotations

import datetime as dt
import re
import sqlite3
from collections import defaultdict, deque

ISIN_RE = re.compile(r"^[A-Z]{2}[A-Z0-9]{9}[0-9]$")
_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
GRACE_DAYS = 45


def valid_isin(value: object) -> bool:
    """True only for a 12-character uppercase ISIN whose check digit is right."""
    if not isinstance(value, str) or len(value) != 12 or not ISIN_RE.fullmatch(value):
        return False
    digits = "".join(str(ord(ch) - 55) if ch.isalpha() else ch for ch in value)
    total = 0
    for i, ch in enumerate(reversed(digits)):
        digit = ord(ch) - 48
        if i % 2:
            digit *= 2
            if digit > 9:
                digit -= 9
        total += digit
    return total % 10 == 0


def clean_isin(value: object) -> str | None:
    """The stripped value when it is a valid ISIN, else None."""
    if not isinstance(value, str):
        return None
    text = value.strip()
    return text if valid_isin(text) else None


def iso_day(value: object) -> str:
    """YYYY-MM-DD text for a date, datetime or ISO-ish string; empty when absent."""
    if isinstance(value, dt.datetime):
        return value.date().isoformat()
    if isinstance(value, dt.date):
        return value.isoformat()
    text = str(value or "").strip()
    return text[:10] if _DAY_RE.fullmatch(text[:10]) else ""


def _norm_name(value: object) -> str:
    return " ".join(str(value or "").strip().casefold().split())


def _clean_text(value: object) -> str:
    text = str(value or "").strip()
    return "" if text.lower() in ("", "none", "null", "nan", "-") else text


class BoardMeetingIsinResolver:
    """Resolve board-meeting rows against one SQLite connection (read-only is fine)."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._has: dict[str, bool] = {}
        self._columns_cache: dict[str, set[str]] = {}
        self._loaded = False
        self._sih_by_isin: dict[str, list[tuple[str, str, str, str]]] = defaultdict(list)
        self._sih_by_ex_symbol: dict[tuple[str, str], list[tuple[str, str, str]]] = defaultdict(list)
        self._master_rows: list[dict[str, str]] = []
        self._master_by_isin: dict[str, dict[str, str]] = {}
        self._master_by_nse: dict[str, set[str]] = defaultdict(set)
        self._master_by_bse_code: dict[str, set[str]] = defaultdict(set)
        self._master_by_name: dict[str, set[str]] = defaultdict(set)
        self._security_rows: list[dict[str, str]] = []
        self._security_by_isin: dict[str, list[dict[str, str]]] = defaultdict(list)
        self._security_by_issuer: dict[str, set[str]] = defaultdict(set)
        self._security_by_bse_code: dict[str, set[str]] = defaultdict(set)
        self._security_by_bse_symbol: dict[str, set[str]] = defaultdict(set)
        self._security_by_name: dict[str, set[str]] = defaultdict(set)
        self._security_by_nse: dict[str, set[str]] = defaultdict(set)
        self._rekey_new_to_old: dict[str, set[str]] = defaultdict(set)
        self._rekey_new_dated: dict[str, list[tuple[str, str]]] = defaultdict(list)
        self._rekey_old_to_new: dict[str, set[str]] = defaultdict(set)
        self._company_cache: dict[str, set[str]] = {}
        self._pred_cache: dict[str, tuple[str, ...]] = {}

    def _table(self, name: str) -> bool:
        if name not in self._has:
            row = self.conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
            ).fetchone()
            self._has[name] = row is not None
        return self._has[name]

    def _columns(self, name: str) -> set[str]:
        if name not in self._columns_cache:
            if not self._table(name):
                self._columns_cache[name] = set()
            else:
                self._columns_cache[name] = {
                    str(row[1]) for row in self.conn.execute(f"PRAGMA table_info({name})")
                }
        return self._columns_cache[name]

    def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True

        cols = self._columns("symbol_isin_history")
        if {"exchange", "symbol", "isin", "first_date", "last_date"} <= cols:
            for exchange, symbol, isin, first, last in self.conn.execute(
                "SELECT exchange, symbol, isin, first_date, last_date FROM symbol_isin_history"
            ):
                clean = clean_isin(isin)
                if clean is None:
                    continue
                ex = _clean_text(exchange).upper()
                sym = _clean_text(symbol)
                fday = iso_day(first)
                lday = iso_day(last)
                self._sih_by_isin[clean].append((ex, sym, fday, lday))
                self._sih_by_ex_symbol[(ex, sym)].append((clean, fday, lday))

        cols = self._columns("master_companies")
        if "isin" in cols:
            picked = [c for c in ("isin", "nse_symbol", "bse_code", "company_name") if c in cols]
            for values in self.conn.execute(f"SELECT {', '.join(picked)} FROM master_companies"):
                raw = dict(zip(picked, values, strict=True))
                isin = clean_isin(raw.get("isin"))
                if isin is None:
                    continue
                rec = {
                    "isin": isin,
                    "nse_symbol": _clean_text(raw.get("nse_symbol")),
                    "bse_code": _clean_text(raw.get("bse_code")),
                    "name": _clean_text(raw.get("company_name")),
                }
                self._master_rows.append(rec)
                self._master_by_isin.setdefault(isin, rec)
                if rec["nse_symbol"]:
                    self._master_by_nse[rec["nse_symbol"]].add(isin)
                if rec["bse_code"]:
                    self._master_by_bse_code[rec["bse_code"]].add(isin)
                norm = _norm_name(rec["name"])
                if norm:
                    self._master_by_name[norm].add(isin)

        cols = self._columns("security_master")
        if "isin" in cols:
            picked = [
                c
                for c in (
                    "isin",
                    "issuer",
                    "name",
                    "nse_symbol",
                    "bse_code",
                    "bse_symbol",
                    "first_trade",
                    "last_trade",
                    "last_seen_nse",
                    "last_seen_bse",
                )
                if c in cols
            ]
            for values in self.conn.execute(f"SELECT {', '.join(picked)} FROM security_master"):
                raw = dict(zip(picked, values, strict=True))
                isin = clean_isin(raw.get("isin"))
                if isin is None:
                    continue
                rec = {
                    "isin": isin,
                    "issuer": _clean_text(raw.get("issuer")),
                    "name": _clean_text(raw.get("name")),
                    "nse_symbol": _clean_text(raw.get("nse_symbol")),
                    "bse_code": _clean_text(raw.get("bse_code")),
                    "bse_symbol": _clean_text(raw.get("bse_symbol")),
                    "first_trade": iso_day(raw.get("first_trade")),
                    "last_trade": iso_day(raw.get("last_trade")),
                    "last_seen_nse": iso_day(raw.get("last_seen_nse")),
                    "last_seen_bse": iso_day(raw.get("last_seen_bse")),
                }
                self._security_rows.append(rec)
                self._security_by_isin[isin].append(rec)
                if rec["issuer"]:
                    self._security_by_issuer[rec["issuer"]].add(isin)
                if rec["bse_code"]:
                    self._security_by_bse_code[rec["bse_code"]].add(isin)
                if rec["bse_symbol"]:
                    self._security_by_bse_symbol[rec["bse_symbol"]].add(isin)
                if rec["nse_symbol"]:
                    self._security_by_nse[rec["nse_symbol"]].add(isin)
                norm = _norm_name(rec["name"])
                if norm:
                    self._security_by_name[norm].add(isin)

        cols = self._columns("isin_rekey_log")
        if {"old_isin", "new_isin"} <= cols:
            picked = [c for c in ("old_isin", "new_isin", "ts") if c in cols]
            for values in self.conn.execute(f"SELECT {', '.join(picked)} FROM isin_rekey_log"):
                raw = dict(zip(picked, values, strict=True))
                old = clean_isin(raw.get("old_isin"))
                new = clean_isin(raw.get("new_isin"))
                if old is None or new is None or old == new:
                    continue
                ts_day = iso_day(raw.get("ts"))
                self._rekey_new_to_old[new].add(old)
                self._rekey_old_to_new[old].add(new)
                self._rekey_new_dated[new].append((old, ts_day))

    def _symbol_windows(self, symbol: str) -> list[tuple[str, str, str]]:
        self._load()
        return list(self._sih_by_ex_symbol.get(("NSE", symbol), ()))

    def _isin_windows(self, isin: str) -> list[tuple[str, str, str, str]]:
        self._load()
        return list(self._sih_by_isin.get(isin, ()))

    def _company_isins(self, isin: str) -> set[str]:
        self._load()
        if isin in self._company_cache:
            return self._company_cache[isin]
        found = {isin}
        queue = deque([isin])
        seen: set[str] = set()
        issuers: set[str] = set()
        bse_codes: set[str] = set()
        bse_symbols: set[str] = set()
        names: set[str] = set()
        sih_bse_symbols: set[str] = set()
        while queue:
            cur = queue.popleft()
            if cur in seen:
                continue
            seen.add(cur)
            master = self._master_by_isin.get(cur)
            if master:
                if master["bse_code"]:
                    bse_codes.add(master["bse_code"])
                norm = _norm_name(master["name"])
                if norm:
                    names.add(norm)
            for rec in self._security_by_isin.get(cur, ()):
                if rec["issuer"]:
                    issuers.add(rec["issuer"])
                if rec["bse_code"]:
                    bse_codes.add(rec["bse_code"])
                if rec["bse_symbol"]:
                    bse_symbols.add(rec["bse_symbol"])
                norm = _norm_name(rec["name"])
                if norm:
                    names.add(norm)
            for ex, sym, _, _ in self._sih_by_isin.get(cur, ()):
                if ex == "BSE" and sym:
                    sih_bse_symbols.add(sym)
            linked = set()
            for key in issuers:
                linked.update(self._security_by_issuer.get(key, ()))
            for key in bse_codes:
                linked.update(self._security_by_bse_code.get(key, ()))
                linked.update(self._master_by_bse_code.get(key, ()))
            for key in bse_symbols:
                linked.update(self._security_by_bse_symbol.get(key, ()))
            for key in names:
                linked.update(self._security_by_name.get(key, ()))
                linked.update(self._master_by_name.get(key, ()))
            for key in sih_bse_symbols:
                linked.update(i for i, _, _ in self._sih_by_ex_symbol.get(("BSE", key), ()))
            linked.update(self._rekey_old_to_new.get(cur, ()))
            linked.update(self._rekey_new_to_old.get(cur, ()))
            for other in sorted(linked):
                if other not in found:
                    found.add(other)
                    queue.append(other)
        self._company_cache[isin] = found
        return found

    def _earliest(self, isin: str) -> str:
        dates = [first for _, _, first, last in self._isin_windows(isin) if first and last]
        return min(dates) if dates else ""

    def _same_company(self, first: str, second: str) -> bool:
        """Same company code in the ISIN (INE002A) or a link the sources prove (rekey, issuer, BSE code, name)."""
        return first[:7] == second[:7] or second in self._company_isins(first)

    def _own_security(self, cand: str, other: str | None, symbol: str, day: str) -> bool:
        """The dated match is a security of its own (DVR, partly paid), not a later ISIN of `other`: BSE names it
        on the day as well, or `other` trades on NSE under another symbol on the day."""
        def on_day(isin: str, exchange: str) -> set[str]:
            return {
                str(sym) for ex, sym, first, last in self._isin_windows(isin)
                if ex == exchange and first and last and first <= day <= last
            }
        return bool(on_day(cand, "BSE")) or bool(other and on_day(other, "NSE") - {symbol})

    def _other_covers(self, value: str | None, candidates: set[str], day: str) -> bool:
        """A dated window on any exchange names another ISIN of this ticker or company on the day itself."""
        if value is None:
            return False
        known = candidates | self._company_isins(value)
        for cand in candidates:
            known |= self._company_isins(cand)
        return any(
            first and last and first <= day <= last
            for other in known - {value}
            for _, _, first, last in self._isin_windows(other)
        )

    def _predecessors(self, isin: str) -> tuple[str, ...]:
        self._load()
        if isin in self._pred_cache:
            return self._pred_cache[isin]
        rekey_olds = set(self._rekey_new_to_old.get(isin, ()))
        cand_earliest = self._earliest(isin)
        preds: set[str] = set()
        for other in self._company_isins(isin):
            if other == isin:
                continue
            if other in rekey_olds:
                preds.add(other)
                continue
            other_earliest = self._earliest(other)
            if not other_earliest:
                continue
            if not cand_earliest or other_earliest < cand_earliest:
                preds.add(other)
        preds.update(rekey_olds)
        result = tuple(sorted(preds))
        self._pred_cache[isin] = result
        return result

    def _is_contradicted(self, isin: str, day: str, *, include_bse: bool = True) -> bool:
        """True when other dated sources say this ISIN did not exist yet on day."""
        if include_bse:
            bse_windows = [
                (first, last)
                for ex, _, first, last in self._isin_windows(isin)
                if ex == "BSE" and first and last
            ]
            if bse_windows and min(first for first, _ in bse_windows) > day:
                return True
        for old, ts_day in self._rekey_new_dated.get(isin, ()):
            if old != isin and ts_day and day < ts_day:
                return True
        for pred in self._predecessors(isin):
            for _, _, first, last in self._isin_windows(pred):
                if first and last and first <= day <= last:
                    return True
        return False

    def _other_company_has_symbol(self, symbol: str, isin: str, newest_end: str) -> bool:
        self._load()
        same_company = self._company_isins(isin)
        for other in self._master_by_nse.get(symbol, ()):
            if other != isin and other not in same_company:
                return True
        for other in self._security_by_nse.get(symbol, ()):
            if other == isin or other in same_company:
                continue
            last_dates: list[str] = []
            for rec in self._security_by_isin.get(other, ()):
                for key in ("last_trade", "last_seen_nse", "last_seen_bse"):
                    if rec[key]:
                        last_dates.append(rec[key])
            for i, _, last in self._symbol_windows(symbol):
                if i == other and last:
                    last_dates.append(last)
            if last_dates and max(last_dates) <= newest_end:
                continue
            return True
        for other, _, last in self._symbol_windows(symbol):
            if other == isin or other in same_company:
                continue
            if last and last > newest_end:
                return True
        return False

    def _contradiction_result(
        self, isin: str, day: str, base_reason: str, *, include_bse: bool = True
    ) -> tuple[str | None, str]:
        if not self._is_contradicted(isin, day, include_bse=include_bse):
            return isin, base_reason
        preds = self._predecessors(isin)
        if len(preds) == 1:
            return preds[0], "matched_predecessor"
        if not preds:
            return None, "contradicted"
        return None, "ambiguous_predecessor"

    def resolve_detail_without_contradiction(
        self, raw_isin: object, symbol: object, day: object, idx: object
    ) -> tuple[str | None, str]:
        """Point-2 dated assignment only; used to see what the contradiction check changed."""
        result, reason, _ = self._resolve(raw_isin, symbol, day, idx, check_contradiction=False)
        return result, reason

    def resolve_detail(self, raw_isin: object, symbol: object, day: object, idx: object) -> tuple[str | None, str]:
        """(stored ISIN or None, reason code)."""
        result, reason, _ = self._resolve(raw_isin, symbol, day, idx, check_contradiction=True)
        return result, reason

    def _resolve(
        self,
        raw_isin: object,
        symbol: object,
        day: object,
        idx: object,
        *,
        check_contradiction: bool,
    ) -> tuple[str | None, str, bool]:
        raw = clean_isin(raw_isin)
        if raw is not None:
            return raw, "filed", False
        if str(idx or "").strip().lower() != "sme":
            return None, "invalid_exchange_isin", False
        symbol_text = str(symbol or "").strip()
        notice_day = iso_day(day)
        row = self._symbol_windows(symbol_text)
        sih_all = {(isin, first, last) for isin, first, last in row}
        dated_windows = [
            (isin, first, last)
            for isin, first, last in sih_all
            if first and last and first <= last
        ]
        master = set(self._master_by_nse.get(symbol_text, ())) if symbol_text else set()
        security = set(self._security_by_nse.get(symbol_text, ())) if symbol_text else set()
        all_candidates = {isin for isin, _, _ in sih_all} | master | security
        if not all_candidates:
            return None, "no_match", False
        if not notice_day:
            return None, "no_date", False

        covering = {
            isin for isin, first, last in dated_windows if first <= notice_day <= last
        }
        if covering:
            if len(covering) > 1:
                return None, "ambiguous_date", False
            cand = next(iter(covering))
            if check_contradiction:
                value, reason = self._contradiction_result(
                    cand, notice_day, "matched_date", include_bse=False
                )
                if value != cand and self._own_security(cand, value, symbol_text, notice_day):
                    return cand, "matched_date", False
                return value, reason, value != cand or reason != "matched_date"
            return cand, "matched_date", False

        if dated_windows:
            newest_end = max(last for _, _, last in dated_windows)
            if notice_day > newest_end:
                try:
                    age = (
                        dt.date.fromisoformat(notice_day) - dt.date.fromisoformat(newest_end)
                    ).days
                except ValueError:
                    age = None
                if age is not None and 0 < age <= GRACE_DAYS:
                    newest = {isin for isin, _, last in dated_windows if last == newest_end}
                    if len(newest) == 1:
                        cand = next(iter(newest))
                        if not self._other_company_has_symbol(symbol_text, cand, newest_end):
                            if check_contradiction:
                                value, reason = self._contradiction_result(
                                    cand, notice_day, "matched_recent", include_bse=False
                                )
                                return value, reason, value != cand or reason != "matched_recent"
                            return cand, "matched_recent", False

        # From here on no dated record names the company on that day. An earlier ISIN is projected only for a ticker
        # that, as far as every source knows, has always belonged to one company; else nothing is given.
        first_isin, *others = sorted(all_candidates)
        if not all(self._same_company(first_isin, other) for other in others):
            return None, "issuer_changed", False

        if len(all_candidates) == 1:
            cand = next(iter(all_candidates))
            if check_contradiction and self._is_contradicted(cand, notice_day):
                value, reason = self._contradiction_result(cand, notice_day, "")
                if self._other_covers(value, all_candidates, notice_day):
                    return None, "ambiguous_predecessor", True
                return value, reason, True
            if not dated_windows:
                reason = "no_dated_evidence"
            elif all(first and first > notice_day for _, first, _ in dated_windows):
                reason = "window_starts_later"
            else:
                reason = "outside_window"
            return None, reason, False

        if check_contradiction:
            outcomes = []
            for cand in sorted(all_candidates):
                if self._is_contradicted(cand, notice_day):
                    preds = self._predecessors(cand)
                    if len(preds) == 1:
                        outcomes.append((preds[0], "matched_predecessor"))
                    elif not preds:
                        outcomes.append((None, "contradicted"))
                    else:
                        outcomes.append((None, "ambiguous_predecessor"))
            if outcomes:
                values = {value for value, _ in outcomes}
                if len(values) == 1:
                    value = next(iter(values))
                    if value is None:
                        reasons = {reason for _, reason in outcomes}
                        if "ambiguous_predecessor" in reasons:
                            return None, "ambiguous_predecessor", True
                        return None, "contradicted", True
                    if self._other_covers(value, all_candidates, notice_day):
                        return None, "ambiguous_predecessor", True
                    return value, "matched_predecessor", True
                return None, "ambiguous", True
        if dated_windows and all(first > notice_day for _, first, _ in dated_windows):
            return None, "window_starts_later", False
        return None, "ambiguous", False

    def resolve(self, raw_isin: object, symbol: object, day: object, idx: object) -> str | None:
        return self.resolve_detail(raw_isin, symbol, day, idx)[0]
