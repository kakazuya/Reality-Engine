"""Market data for the dashboard: typed, read-only, every figure sourced.

Each block carries its source table and 'as of' date; a block whose last row
is older than the freshest index feed is marked 'behind since' that date, so
an old number is never shown as today's. Nothing here writes to a store.
"""
from __future__ import annotations

import calendar
import os
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path

from reality_engine.db.readonly import connect_ro

INDEX_TABLES = {
    "NSE": ("mkt_nse_index_daily", "index_name", None),
    "BSE": ("mkt_bse_index_daily", "index_name", "index_code"),
}
LIVE_NOTE = (
    "Live prices during market hours are not connected yet. "
    "Everything below is the last fed close, with its date on each block."
)
# NSE full daily bhavcopy (fed to 22 Dec 2026) is the live source for NSE
# prices and delivery; daily_price_delivery stopped on 23 Oct 2026.
NSE_PRICE_TABLE = "mkt_nse_full_daily"
NSE_SERIES = "('EQ', 'BE')"
# A window base older than the target date by more than this many calendar
# days is a gap in the feed (e.g. a restarted index), never a 3m/1y base.
MAX_BASE_LAG_DAYS = 10

TOP_INDEXES = [
    ("NSE", "Nifty 50"),
    ("BSE", "SENSEX"),
    ("NSE", "Nifty 500"),
    ("NSE", "NIFTY Midcap 100"),
    ("NSE", "NIFTY Smallcap 100"),
    ("NSE", "India VIX"),
]
BOND_CODES = {"GOI10", "GOI48", "GOI5Y", "BDISB", "ICBLOT"}
BOND_WORDS = ("g-sec", "gsec", "bond", "1d rate", "goi")
STRATEGY_WORDS = ("leverage", "inverse", "futures", "arbitrage", "2x", "1x")
SECTOR_NAMES = {
    # NSE sector / industry indexes
    "nifty auto", "nifty bank", "nifty capital goods", "nifty capital markets",
    "nifty cement", "nifty chemicals", "nifty commercial & transport services",
    "nifty commodities", "nifty construction", "nifty consumer durables",
    "nifty consumer services", "nifty energy", "nifty fmcg",
    "nifty financial services", "nifty financial services 25/50",
    "nifty financial services ex-bank", "nifty healthcare index", "nifty housing",
    "nifty housing finance", "nifty hospitals", "nifty it", "nifty insurance",
    "nifty media", "nifty metal", "nifty nbfc", "nifty oil & gas", "nifty pharma",
    "nifty power", "nifty private bank", "nifty psu bank", "nifty realty",
    "nifty services sector", "nifty sugar & ethanol", "nifty telecommunications",
    "nifty transportation & logistics", "nifty india defence",
    "nifty india digital", "nifty india manufacturing", "nifty india consumption",
    "nifty india infrastructure & logistics", "nifty india internet",
    "nifty india railways psu", "nifty india tourism", "nifty infrastructure",
    "nifty retail", "nifty rural", "nifty mobility",
    "nifty ev & new age automotive", "nifty non-cyclical consumer",
    "nifty india new age consumption",
    "nifty small finance banks & microfinance institutions",
    "nifty reits & invits", "nifty reits & invits 90:10", "nifty reits & realty",
    "nifty midsmall healthcare", "nifty midsmall it & telecom",
    "nifty midsmall financial services", "nifty midsmall india consumption",
    "nifty500 healthcare",
    # BSE sector / industry indexes (feed names are codes)
    "auto", "bankex", "bse cd", "bse cg", "bse hc", "bse it", "bsefmc",
    "finser", "teck", "telcom", "utils", "power", "metal", "oilgas",
    "realty", "insure", "infra", "mfg", "condis", "energy", "bshfin",
    "bshosp", "powene", "psubnk", "bsepsu", "bsepbi", "bseser",
}


def subtract_months(day: date, months: int) -> date:
    total = (day.year * 12 + (day.month - 1)) - months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    last = calendar.monthrange(year, month)[1]
    return date(year, month, min(day.day, last))


def _pct(new: float | None, old: float | None) -> float | None:
    if new is None or old is None or old == 0:
        return None
    return (new / old - 1.0) * 100.0


@dataclass
class BlockSource:
    table: str
    as_of: str | None
    behind_since: str | None = None
    note: str = ""


@dataclass
class WindowStats:
    change_pct: float | None
    base_date: str | None
    range_position_pct: float | None  # 0 = at window low, 100 = at window high
    from_high_pct: float | None
    from_low_pct: float | None
    observations: int


@dataclass
class IndexRow:
    exchange: str
    name: str
    code: str | None
    as_of: str
    close: float | None
    day_change_pct: float | None
    trend_3m: str  # 'up' | 'down' | 'flat' | 'short history' | 'stopped'
    window_3m: WindowStats
    window_1y: WindowStats
    source_table: str
    stopped: bool = False


@dataclass
class FiiRow:
    date: str
    fii_net_cr: float | None
    dii_net_cr: float | None


@dataclass
class BreadthRow:
    date: str
    advances: int
    declines: int
    unchanged: int


@dataclass
class DeliveryRow:
    date: str
    delivery_share_pct: float | None
    companies: int


@dataclass
class IndexGroup:
    key: str                  # main | sectors | rest | bonds_strategy
    title: str
    folded: bool
    rows: list[IndexRow]


@dataclass
class MarketSnapshot:
    indexes: list[IndexRow]
    fii_dii: list[FiiRow]
    breadth: list[BreadthRow]
    delivery_nse: list[DeliveryRow]
    delivery_bse: list[DeliveryRow]
    sources: dict[str, BlockSource] = field(default_factory=dict)
    live_note: str = LIVE_NOTE
    generated_on: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def resolve_db_path(explicit: str | Path | None = None) -> Path:
    """Find equity_intelligence.db: explicit arg, $DASHBOARD_DB, repo data
    folder, then the main checkout next to the IDM-worktrees folder (a fresh
    worktree does not carry the multi-GB data files)."""
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.environ.get("DASHBOARD_DB"):
        candidates.append(Path(os.environ["DASHBOARD_DB"]))
    here = Path(__file__).resolve()
    repo_root = here.parents[2]
    candidates.append(repo_root / "reality_engine" / "data" / "equity_intelligence.db")
    candidates.append(
        repo_root.parent.parent / "Info_Diffusion_Model" / "reality_engine"
        / "data" / "equity_intelligence.db"
    )
    candidates.append(
        repo_root.parent / "Info_Diffusion_Model" / "reality_engine"
        / "data" / "equity_intelligence.db"
    )
    for cand in candidates:
        if cand.exists():
            return cand
    raise FileNotFoundError(
        "equity_intelligence.db not found; pass --db or set DASHBOARD_DB. "
        f"Tried: {[str(c) for c in candidates]}"
    )


def _window(series: list[tuple], months: int) -> WindowStats:
    """series: ascending (date_str, high, low, close) covering >= months.

    A base close more than MAX_BASE_LAG_DAYS before the target date means
    the feed has a hole across the window start (a restarted index), so the
    change is not a 3m/1y change and is reported as missing.
    """
    if not series:
        return WindowStats(None, None, None, None, None, 0)
    last_date = date.fromisoformat(series[-1][0])
    target_date = subtract_months(last_date, months)
    target = target_date.isoformat()
    base = series[0]
    for row in series:
        if row[0] <= target:
            base = row
        else:
            break
    lag_days = (target_date - date.fromisoformat(base[0])).days
    enough = series[0][0] <= target and lag_days <= MAX_BASE_LAG_DAYS
    win = [r for r in series if r[0] > target] or series[-1:]
    highs = [r[1] for r in win if r[1] is not None]
    lows = [r[2] for r in win if r[2] is not None]
    hi = max(highs) if highs else None
    lo = min(lows) if lows else None
    close = series[-1][3]
    pos = None
    if hi is not None and lo is not None and hi > lo and close is not None:
        pos = (close - lo) / (hi - lo) * 100.0
    return WindowStats(
        change_pct=_pct(close, base[3]) if enough else None,
        base_date=base[0] if enough else None,
        range_position_pct=pos,
        from_high_pct=_pct(close, hi),
        from_low_pct=_pct(close, lo),
        observations=len(win),
    )


def _trend(w3: WindowStats, stopped: bool) -> str:
    if stopped:
        return "stopped"
    if w3.change_pct is None:
        return "short history"
    if w3.change_pct >= 2.0:
        return "up"
    if w3.change_pct <= -2.0:
        return "down"
    return "flat"


def _index_rows(con, exchange: str, table: str, code_col: str | None) -> list[IndexRow]:
    max_date = con.execute(f"SELECT MAX(date) FROM {table}").fetchone()[0]
    if max_date is None:
        return []
    cutoff = subtract_months(date.fromisoformat(max_date), 13).isoformat()
    cols = "date, index_name, high, low, close" + (", index_code" if code_col else "")
    series_by_name: dict[str, list[tuple]] = {}
    codes: dict[str, str | None] = {}
    for row in con.execute(
        f"SELECT {cols} FROM {table} WHERE date >= ? ORDER BY index_name, date",
        (cutoff,),
    ):
        name = row[1].strip()
        series_by_name.setdefault(name, []).append((row[0], row[2], row[3], row[4]))
        if code_col:
            codes[name] = (row[5] or "").strip() or None
    out: list[IndexRow] = []
    for name, series in series_by_name.items():
        last = series[-1]
        prev = series[-2][3] if len(series) > 1 else None
        w3 = _window(series, 3)
        out.append(IndexRow(
            exchange=exchange, name=name, code=codes.get(name),
            as_of=last[0], close=last[3],
            day_change_pct=_pct(last[3], prev),
            trend_3m=_trend(w3, stopped=False),
            window_3m=w3, window_1y=_window(series, 12),
            source_table=table,
        ))
    # Names absent from the recent window: show last fed close, marked stopped.
    seen_live = set(series_by_name)
    all_names = [r[0] for r in con.execute(
        f"SELECT DISTINCT index_name FROM {table}").fetchall()]
    for stored_name in all_names:
        raw_name = stored_name.strip()
        if raw_name in seen_live:
            continue
        last = con.execute(
            f"SELECT date, close{', index_code' if code_col else ''} FROM {table} "
            "WHERE index_name = ? ORDER BY date DESC LIMIT 1",
            (stored_name,),
        ).fetchone()
        if last is None:
            continue
        empty = WindowStats(None, None, None, None, None, 0)
        out.append(IndexRow(
            exchange=exchange, name=raw_name,
            code=((last[2] or "").strip() or None) if code_col else None,
            as_of=last[0], close=last[1], day_change_pct=None,
            trend_3m="stopped", window_3m=empty, window_1y=empty,
            source_table=table, stopped=True,
        ))
    out.sort(key=lambda r: (r.stopped, r.name.lower()))
    return out


def get_index_summary(db_path: str | Path | None = None) -> list[IndexRow]:
    """Every NSE and BSE index held, each against its own 3-month and 1-year
    window (change, position in range, distance from high and low)."""
    con = connect_ro(resolve_db_path(db_path), timeout_s=30)
    try:
        rows: list[IndexRow] = []
        for exchange, (table, _name, code_col) in INDEX_TABLES.items():
            rows.extend(_index_rows(con, exchange, table, code_col))
        return rows
    finally:
        con.close()


def _is_bond(row: IndexRow) -> bool:
    name = row.name.lower()
    code = (row.code or "").upper()
    return code in BOND_CODES or any(w in name for w in BOND_WORDS)


def _is_strategy(row: IndexRow) -> bool:
    name = row.name.lower()
    if _is_bond(row):
        return False
    return name.startswith("spb") or any(w in name for w in STRATEGY_WORDS)


def _is_sector(row: IndexRow) -> bool:
    return row.name.lower() in SECTOR_NAMES


def group_indexes(rows: list[IndexRow]) -> list[IndexGroup]:
    """Order live indexes by use, not alphabetically.

    Main indexes first in fixed order (Nifty 50, Sensex, Nifty 500, midcap,
    smallcap, India VIX), then sector indexes sorted by 3-month change
    (highest first, missing last), then the remaining indexes folded, and
    bonds and strategy indexes last. Every live row appears exactly once.
    """
    live = [r for r in rows if not r.stopped]
    by_key = {(r.exchange, r.name): r for r in live}
    used: set[int] = set()
    main: list[IndexRow] = []
    for exch, name in TOP_INDEXES:
        row = by_key.get((exch, name))
        if row is not None and id(row) not in used:
            main.append(row)
            used.add(id(row))
    bonds, strategy, sectors, rest = [], [], [], []
    for r in live:
        if id(r) in used:
            continue
        if _is_bond(r):
            bonds.append(r)
        elif _is_strategy(r):
            strategy.append(r)
        elif _is_sector(r):
            sectors.append(r)
        else:
            rest.append(r)
    sectors.sort(key=lambda r: (
        r.window_3m.change_pct is None,
        -(r.window_3m.change_pct or 0.0),
        r.exchange,
        r.name.lower(),
    ))
    rest.sort(key=lambda r: (r.exchange, r.name.lower()))
    bonds.sort(key=lambda r: (r.exchange, r.name.lower()))
    strategy.sort(key=lambda r: (r.exchange, r.name.lower()))
    groups = [
        IndexGroup("main", "Main indexes", False, main),
        IndexGroup("sectors", "Sector indexes — best 3-month change first", False, sectors),
        IndexGroup("rest", "Other indexes", True, rest),
    ]
    if bonds or strategy:
        groups.append(IndexGroup(
            "bonds_strategy", "Bonds and strategy indexes", True, bonds + strategy))
    return [g for g in groups if g.rows]


def _table_max(con, table: str) -> str | None:
    try:
        return con.execute(f"SELECT MAX(date) FROM {table}").fetchone()[0]
    except Exception:
        return None


def get_fii_dii(db_path: str | Path | None = None, days: int = 10) -> list[FiiRow]:
    """Last `days` trading rows of daily FII/DII net cash (Rs crore)."""
    con = connect_ro(resolve_db_path(db_path), timeout_s=30)
    try:
        rows = con.execute(
            "SELECT date, fii_net_cr, dii_net_cr FROM mkt_fii_dii_cash "
            "ORDER BY date DESC LIMIT ?",
            (int(days),),
        ).fetchall()
        return [FiiRow(r[0], r[1], r[2]) for r in rows]
    finally:
        con.close()


def get_breadth(db_path: str | Path | None = None, days: int = 5) -> list[BreadthRow]:
    """Daily advances/declines derived from close vs previous close in
    mkt_nse_full_daily (NSE series EQ and BE; the fed breadth table's counts
    are all zero). daily_price_delivery stopped on 23 Oct 2026."""
    con = connect_ro(resolve_db_path(db_path), timeout_s=30)
    try:
        dates = [r[0] for r in con.execute(
            f"SELECT DISTINCT date FROM {NSE_PRICE_TABLE} "
            "ORDER BY date DESC LIMIT ?", (int(days),)).fetchall()]
        out = []
        for d in dates:
            adv, dec, unc = con.execute(
                "SELECT "
                "SUM(CASE WHEN prev_close IS NOT NULL AND close > prev_close THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN prev_close IS NOT NULL AND close < prev_close THEN 1 ELSE 0 END), "
                "SUM(CASE WHEN prev_close IS NOT NULL AND close = prev_close THEN 1 ELSE 0 END) "
                f"FROM {NSE_PRICE_TABLE} WHERE date = ? AND series IN {NSE_SERIES}", (d,),
            ).fetchone()
            out.append(BreadthRow(d, int(adv or 0), int(dec or 0), int(unc or 0)))
        return out
    finally:
        con.close()


def get_delivery_share(db_path: str | Path | None = None, days: int = 5) -> dict:
    """Delivery share (deliverable / traded quantity) per day, both exchanges.
    NSE uses mkt_nse_full_daily (series EQ and BE, share-weighted over all
    scrips reported that day); BSE uses mkt_bse_delivery_daily."""
    con = connect_ro(resolve_db_path(db_path), timeout_s=30)
    try:
        dates = [r[0] for r in con.execute(
            f"SELECT DISTINCT date FROM {NSE_PRICE_TABLE} ORDER BY date DESC LIMIT ?",
            (int(days),)).fetchall()]
        price_rows = []
        for d in dates:
            r = con.execute(
                "SELECT date, SUM(deliverable_qty), SUM(volume), COUNT(*) "
                f"FROM {NSE_PRICE_TABLE} WHERE date = ? AND series IN {NSE_SERIES}", (d,),
            ).fetchone()
            price_rows.append(DeliveryRow(
                r[0], (r[1]/r[2]*100.0) if r[1] is not None and r[2] else None, int(r[3] or 0)))
        bse_rows = [
            DeliveryRow(r[0], (r[1]/r[2]*100.0) if r[1] is not None and r[2] else None, int(r[3] or 0))
            for r in con.execute(
                "SELECT date, SUM(deliverable_qty), SUM(volume), COUNT(*) "
                "FROM mkt_bse_delivery_daily GROUP BY date ORDER BY date DESC LIMIT ?",
                (int(days),),
            ).fetchall()
        ]
        return {"mkt_nse_full_daily": price_rows, "mkt_bse_delivery_daily": bse_rows}
    finally:
        con.close()


def _source(con, key: str, table: str, freshest: str | None, note: str = "") -> BlockSource:
    as_of = _table_max(con, table)
    behind = as_of if (as_of and freshest and as_of < freshest) else None
    return BlockSource(table=table, as_of=as_of, behind_since=behind, note=note)


def get_market_snapshot(
    db_path: str | Path | None = None, today: date | None = None
) -> MarketSnapshot:
    """The whole Market tab in one read-only pass, with per-block freshness."""
    path = resolve_db_path(db_path)
    con = connect_ro(path, timeout_s=30)
    try:
        freshest = max(
            (m for m in (_table_max(con, "mkt_nse_index_daily"),
                         _table_max(con, "mkt_bse_index_daily")) if m),
            default=None,
        )
        sources = {
            "NSE indexes": _source(con, "nse", "mkt_nse_index_daily", freshest),
            "BSE indexes": _source(con, "bse", "mkt_bse_index_daily", freshest),
            "FII/DII cash": _source(con, "fii", "mkt_fii_dii_cash", freshest,
                                    "Moneycontrol figures as fed."),
            "Market breadth": _source(con, "breadth", NSE_PRICE_TABLE, freshest,
                                      "Derived: NSE shares (series EQ, BE) closing up/down vs previous close."),
            "NSE delivery share": _source(con, "nse_deliv", NSE_PRICE_TABLE, freshest,
                                          "Delivered quantity as a share of traded quantity, NSE all scrips (EQ, BE), share-weighted."),
            "BSE delivery share": _source(con, "bse_deliv", "mkt_bse_delivery_daily",
                                          freshest,
                                          "Delivered quantity as a share of traded quantity, BSE all scrips, share-weighted."),
        }
    finally:
        con.close()
    indexes = get_index_summary(path)
    delivery = get_delivery_share(path)
    return MarketSnapshot(
        indexes=indexes,
        fii_dii=get_fii_dii(path),
        breadth=get_breadth(path),
        delivery_nse=delivery["mkt_nse_full_daily"],
        delivery_bse=delivery["mkt_bse_delivery_daily"],
        sources=sources,
        generated_on=(today or date.today()).isoformat(),
    )
