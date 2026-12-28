"""Step 5 inputs: the development file, the sealed full file, the universe.

``tasks/backtests/STEP5_INPUTS.json`` names both files. A development runner
opens ``development`` only (written by ``cut_snapshot``: nothing after 2025 is
in it). The full file is opened only by the final run, after the permission is
spent.
"""
from collections import defaultdict
import json
from pathlib import Path

import numpy as np

from .adapter import Panel
from .data import ROOT, PriceBreaks, Snapshot, as_date, file_sha256
from .ledger import INPUTS as LEDGER_INPUTS, LEDGER, consume_reservation

INPUTS = LEDGER_INPUTS
MIN_WEEKLY_VALUE_INR = 100_000_000.0
MIN_RAW_CLOSE = 10.0
ISIN_CHANGE_GAP_DAYS = 30
DEV_END = as_date("2025-12-31")
# Existence by exchange publication time only; our fetch or read time plays no part.
DOCUMENTS = {
    "call": ("cc_docs", "isin",
             "status='ok' AND known_at_precision='second'"),
    "annual_report": ("ar_docs", "isin",
                      "status='done' AND filed_at_source IN ('bse_ar_api','bse_feed','bse_ar_filename_dmy') "
                      "AND coalesce(known_at_precision,'unknown')<>'unknown'"),
    "results": ("results_filings", "trading_isin",
                "status='ok' AND same_issuer=1 AND known_at_precision='second'"),
}


def load_inputs(path=INPUTS, *, root=ROOT):
    spec = json.loads(Path(path).read_text(encoding="utf-8"))
    for key in ("development", "full", "price_breaks"):
        if key in spec:
            spec[key]["path"] = Path(root) / spec[key]["path"]
    return spec


class DevelopmentFile:
    """The cut file, read-only, with its own price-break rows."""

    def __init__(self, path, sha256):
        import duckdb
        self.path = Path(path).resolve()
        if file_sha256(self.path) != sha256.lower():
            raise ValueError(f"Development file differs from the named one: {self.path}")
        self.connection = duckdb.connect(str(self.path), read_only=True)
        columns = ("entity_id", "trade_date", "factor", "kind")
        rows = self.connection.execute(f"SELECT {','.join(columns)} FROM price_break_rows").fetchall()
        self.price_breaks = PriceBreaks.from_rows(
            [dict(zip(columns, ("" if v is None else str(v) for v in row))) for row in rows],
            source_path=f"{self.path}#price_break_rows", sha256=sha256.lower())
        self.price_breaks_sha256 = sha256.lower()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.connection.close()


def open_development(path=INPUTS, *, root=ROOT):
    """``(snapshot, spec)`` of the development file; no other file is opened."""
    spec = load_inputs(path, root=root)
    snapshot = DevelopmentFile(spec["development"]["path"], spec["development"]["sha256"])
    spec["cut_date"] = DEV_END.isoformat()
    return snapshot, spec


def open_full(card_id, seal_id, path=INPUTS, *, root=ROOT, ledger_path=LEDGER, **sealed):
    """The full file for one card's one final run. The permission is spent first."""
    consume_reservation(card_id, seal_id, ledger_path=ledger_path, inputs_path=path, **sealed)
    spec = load_inputs(path, root=root)
    named = spec.get("price_breaks", {})  # only for a file without its own table
    snapshot = Snapshot(spec["full"]["path"], named.get("path"), sha256=spec["full"]["sha256"],
                        price_breaks_sha256=named.get("sha256"))
    spec["cut_date"] = as_date(spec["data_end"]).isoformat()
    return snapshot, spec


def load_panel(snapshot, spec):
    """The panel up to ``spec['cut_date']`` (31 Dec 2025 without a reservation)."""
    if snapshot.price_breaks is None:
        raise ValueError("No price breaks: neither a price_break table nor the named file")
    end = spec.get("cut_date", DEV_END.isoformat())
    return Panel(snapshot.connection, price_breaks=snapshot.price_breaks, end_date=end)


def _issuer_links(connection):
    """``(company_of_isin, predecessors, ambiguous, live)``: dated, directed links.

    Same master issuer is one company; an ISIN absent from the master belongs
    to none, so nothing is inherited through it. Another company becomes a predecessor
    when one exchange symbol moved from its ISIN to the new one within
    ``ISIN_CHANGE_GAP_DAYS`` without overlap. A link counts from its date until
    a LATER second successor or predecessor makes it ambiguous; what was known
    before that date does not change. ``predecessors[new]``: ``(old, since, until)``.
    ``live[isin]``: the ``(first, last)`` ranges in which it traded.
    """
    master = dict(connection.execute("SELECT isin,issuer FROM security_master").fetchall())
    history = connection.execute("""
        SELECT exchange,symbol,isin,first_date,last_date FROM symbol_isin_history
        ORDER BY exchange,symbol,first_date""").fetchall()

    key = master.get

    links, live = {}, defaultdict(list)
    previous = None
    for exchange, symbol, isin, first, last in history:
        live[isin].append((as_date(first), as_date(last)))
        if previous and previous[:2] == (exchange, symbol):
            old, new = key(previous[2]), key(isin)
            gap = (as_date(first) - as_date(previous[3])).days
            if old and new and old != new and 0 < gap <= ISIN_CHANGE_GAP_DAYS:
                pair = (old, new)
                links[pair] = min(links.get(pair, as_date(first)), as_date(first))
        previous = (exchange, symbol, isin, last)
    predecessors, ambiguous = defaultdict(list), 0
    for (old, new), since in links.items():
        rivals = [d for (o, n), d in links.items()
                  if (o, n) != (old, new) and (o == old or n == new or (o, n) == (new, old))]
        until = min(rivals) if rivals else None
        if until is not None:
            ambiguous += 1
        if until is None or until > since:
            predecessors[new].append((old, since, until))
    return key, dict(predecessors), ambiguous, dict(live)


def _ancestors(company, predecessors):
    """Every predecessor with the dates between which its documents count here."""
    out, seen = [], {company}
    stack = [(company, as_date("1900-01-01"), None)]
    while stack:
        current, floor, ceiling = stack.pop()
        for old, since, until in predecessors.get(current, ()):
            if old not in seen:
                seen.add(old)
                start = max(floor, since)
                stop = min((d for d in (ceiling, until) if d is not None), default=None)
                out.append((old, start, stop))
                stack.append((old, start, stop))
    return out


def _live_mask(days, ranges):
    mask = np.zeros(len(days), dtype=bool)
    for first, last in ranges:
        mask |= (days >= np.datetime64(first)) & (days <= np.datetime64(last))
    return mask


def _unproven(connection, table, proven):
    """``{year: documents}`` left out for no proven time or status."""
    tables = {r[0] for r in connection.execute("SHOW TABLES").fetchall()}
    if "unproven_counts" in tables:
        found = connection.execute(
            "SELECT year, sum(n) FROM unproven_counts WHERE source_table=? GROUP BY 1", [table]).fetchall()
    else:
        found = connection.execute(
            f"SELECT coalesce(cast(year(known_at_utc) AS VARCHAR),'unknown'), count(*) FROM {table} "
            f"WHERE NOT coalesce(({proven}) AND known_at_utc IS NOT NULL, false) GROUP BY 1").fetchall()
    return {(year if year == "unknown" else int(year)): int(n) for year, n in found}


def u10cr_covered(connection, panel):
    """``U_10cr_covered`` and ``U_10cr_all`` as session x issuer masks, with counts.

    On session ``t``: raw close at least Rs 10; the five sessions before ``t``
    average at least Rs 10 crore traded; not quarantined. ``covered`` also needs
    a call, an annual report and results all public by ``t`` 23:59:59 IST and
    held in the snapshot. Counts are companies and issuer-days per year and reason.
    """
    of_isin, predecessors, ambiguous, live = _issuer_links(connection)
    history = [_ancestors(entity, predecessors) for entity in panel.entities]
    stamps = panel.days.astype("datetime64[s]") + np.timedelta64(18 * 3600 + 29 * 60 + 59, "s")
    code_of = {isin: n for n, isin in enumerate(panel.isins)}
    public = {}
    unproven = {}
    for name, (table, isin_column, proven) in DOCUMENTS.items():
        first = defaultdict(dict)  # company -> {isin filed under: first known}
        for isin, known in connection.execute(
                f"SELECT {isin_column}, min(known_at_utc) FROM {table} "
                f"WHERE {proven} AND known_at_utc IS NOT NULL AND {isin_column} IS NOT NULL "
                f"GROUP BY 1").fetchall():
            if of_isin(isin):
                first[of_isin(isin)][isin] = np.datetime64(known, "s")
        seen = np.zeros((len(panel.days), len(panel.entities)), dtype=bool)
        for j, entity in enumerate(panel.entities):
            sources = [(entity, None, None), *history[j]]
            for company, since, until in sources:
                for isin, stamp in first.get(company, {}).items():
                    found = stamps > stamp
                    # A second ISIN live beside the traded one is another security:
                    # the shared issuer code alone is no proof.
                    beside = _live_mask(panel.days, live.get(isin, ()))
                    if isin in code_of:
                        beside &= panel.isin_code[:, j] != code_of[isin]
                    found &= ~beside
                    if since is not None:
                        found &= panel.days >= np.datetime64(since)
                    if until is not None:
                        found &= panel.days < np.datetime64(until)
                    seen[:, j] |= found
        public[name] = seen
        unproven[name] = _unproven(connection, table, proven)

    finite_raw = np.isfinite(panel.raw)
    price_ok = finite_raw & (panel.raw >= MIN_RAW_CLOSE)
    has_week = np.isfinite(panel.weekly_avg5)
    liquid_value = has_week & (panel.weekly_avg5 >= MIN_WEEKLY_VALUE_INR)
    quarantined = np.zeros(panel.raw.shape, dtype=bool)
    if panel.quarantine:
        bad = np.array([isin in panel.quarantine for isin in panel.isins])
        quarantined = (panel.isin_code >= 0) & bad[np.maximum(panel.isin_code, 0)]
    traded = panel.isin_code >= 0
    everything = traded & price_ok & liquid_value & ~quarantined
    covered = everything & public["call"] & public["annual_report"] & public["results"]
    reasons = {
        "raw_close_below_10_or_missing": traded & ~price_ok,
        "incomplete_5_day_window": traded & price_ok & ~has_week,
        "weekly_value_below_10cr": traded & price_ok & has_week & ~liquid_value,
        "quarantined": traded & price_ok & liquid_value & quarantined,
        "no_call": everything & ~public["call"],
        "no_annual_report": everything & ~public["annual_report"],
        "no_results": everything & ~public["results"],
        "passing_U_10cr_all": everything,
        "passing_U_10cr_covered": covered,
    }
    years = panel.days.astype("datetime64[Y]").astype(int) + 1970
    counts, issuer_days = defaultdict(dict), defaultdict(dict)
    for year in sorted(set(years.tolist())):
        rows = years == year
        for reason, mask in reasons.items():
            counts[year][reason] = int(mask[rows].any(axis=0).sum())
            issuer_days[year][reason] = int(mask[rows].sum())
    return {"covered": covered, "all": everything,
            "companies_by_year": dict(counts),
            "issuer_days_by_year": dict(issuer_days),
            "ambiguous_company_links": ambiguous,
            "documents_without_proven_time_or_status": unproven,
            "label": "rebuilt from publication dates"}
