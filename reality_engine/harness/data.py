"""Snapshot-only data access; no live database imports or connections.

The diffusion study's session indexing and lagged-information convention are
retained. No forward-filled quote is ever an executable trade price.
"""
from bisect import bisect_right
from collections import defaultdict
import csv
from datetime import date, datetime, timedelta, timezone
import hashlib
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SNAPSHOT = ROOT / "reality_engine/data/snapshots/truth_2026-10-19.duckdb"
EVIDENCE_START = date(2021, 1, 1)
EVIDENCE_END = date(2025, 12, 31)
PRICE_BREAK_REQUIRED_COLUMNS = ("entity_id", "trade_date", "factor", "kind")
PRICE_BREAK_ADJUST_COLUMNS = ("adj_open", "adj_high", "adj_low", "adj_close", "tr_close", "tr_open")


IST = timezone(timedelta(hours=5, minutes=30))


def as_ist(value):
    """A timezone-aware time in IST: the one conversion used everywhere. Naive is refused."""
    stamp = value if isinstance(value, datetime) else datetime.fromisoformat(str(value))
    if stamp.tzinfo is None:
        raise ValueError(f"Naive timestamp refused: {value!r}")
    return stamp.astimezone(IST)


def as_date(value):
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


def file_sha256(path, chunk_size=1 << 20):
    """Return lowercase SHA-256 hex digest of an existing regular file."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError(f"File not found: {p}")
    digest = hashlib.sha256()
    with p.open("rb") as fh:
        for chunk in iter(lambda: fh.read(chunk_size), b""):
            digest.update(chunk)
    return digest.hexdigest()


class PriceBreaks:
    """Point-in-time demerger/rights adjustment factors and unadjusted break flags.

    Factor rows apply strictly before ``trade_date`` (``day < trade_date``).
    Break rows never adjust prices (their ``factor`` column may be empty) and
    instead mark windows crossing ``trade_date`` for exclusion.
    """

    def __init__(self, factors=None, breaks=None, *, source_path=None, sha256=None, row_count=0):
        self.factors = {
            entity: tuple(sorted((as_date(d), float(f)) for d, f in rows))
            for entity, rows in (factors or {}).items()
        }
        self.breaks = {
            entity: tuple(sorted({as_date(d) for d in dates}))
            for entity, dates in (breaks or {}).items()
        }
        self.source_path = str(source_path) if source_path is not None else None
        self.sha256 = sha256
        self.row_count = int(row_count)
        self.factor_row_count = sum(len(rows) for rows in self.factors.values())
        self.break_row_count = sum(len(dates) for dates in self.breaks.values())

    @classmethod
    def from_csv(cls, path):
        p = Path(path)
        if not p.is_file():
            raise FileNotFoundError(f"Price breaks file not found: {p}")
        sha = file_sha256(p)
        with p.open("r", encoding="utf-8-sig", newline="") as fh:
            reader = csv.DictReader(fh)
            headers = set(reader.fieldnames or ())
            missing = [c for c in PRICE_BREAK_REQUIRED_COLUMNS if c not in headers]
            if missing:
                raise ValueError(f"price_breaks CSV missing required columns: {missing}")
            return cls.from_rows(reader, source_path=p.resolve(), sha256=sha)

    @classmethod
    def from_table(cls, connection, *, source_path=None, sha256=None):
        """Read the snapshot's own ``price_break`` table (breaks only; replaces the CSV)."""
        have = {r[0] for r in connection.execute('DESCRIBE "price_break"').fetchall()}
        missing = [c for c in PRICE_BREAK_REQUIRED_COLUMNS if c not in have]
        if missing:
            raise ValueError(f"price_break table missing required columns: {missing}")
        found = connection.execute(
            "SELECT entity_id,trade_date,factor,kind FROM price_break ORDER BY 1,2").fetchall()
        rows = [dict(zip(PRICE_BREAK_REQUIRED_COLUMNS,
                         ("" if v is None else str(v) for v in row))) for row in found]
        # Factor rows are already inside the adjusted prices: only breaks are taken.
        rows = [r for r in rows if r["kind"].strip().lower() == "break"]
        return cls.from_rows(rows, source_path=source_path, sha256=sha256)

    @classmethod
    def from_rows(cls, rows, *, source_path=None, sha256=None):
        factors = defaultdict(list)
        breaks = defaultdict(list)
        row_count = 0
        for row in rows:
            row_count += 1
            entity_id = (row.get("entity_id") or "").strip()
            if not entity_id:
                raise ValueError(f"price_breaks row {row_count}: missing entity_id")
            trade_date = as_date((row.get("trade_date") or "").strip())
            kind = (row.get("kind") or "").strip().lower()
            if kind == "break":
                breaks[entity_id].append(trade_date)
                continue
            factor_raw = (row.get("factor") or "").strip()
            if not factor_raw:
                raise ValueError(f"price_breaks row {row_count} ({entity_id} {trade_date} {kind}): empty factor")
            factor = float(factor_raw)
            if not math.isfinite(factor) or factor <= 0:
                raise ValueError(
                    f"price_breaks row {row_count} ({entity_id} {trade_date} {kind}): invalid factor {factor!r}"
                )
            factors[entity_id].append((trade_date, factor))
        return cls(factors=factors, breaks=breaks, source_path=source_path, sha256=sha256, row_count=row_count)

    def multiplier(self, entity_id, day):
        """Product of non-break factors for ``entity_id`` strictly after ``day``."""
        d = as_date(day)
        out = 1.0
        for trade_date, factor in self.factors.get(entity_id, ()):
            if d < trade_date:
                out *= factor
        return out

    def has_break(self, entity_id, start_date, end_date, *, include_start=False):
        """Return True iff a ``break`` trade_date lies in ``(start, end]`` (or ``[start, end]``)."""
        s = as_date(start_date)
        e = as_date(end_date)
        if e < s:
            return False
        for b in self.breaks.get(entity_id, ()):
            if (s <= b <= e) if include_start else (s < b <= e):
                return True
        return False


def find_trading_pauses(traded_dates, max_gap_days=30):
    """Return consecutive traded-date pairs whose calendar gap is strictly ``> max_gap_days``."""
    days = sorted({as_date(d) for d in traded_dates})
    return [
        (days[i - 1], days[i])
        for i in range(1, len(days))
        if (days[i] - days[i - 1]).days > max_gap_days
    ]


def has_trading_pause(pauses, start_date, end_date):
    """Return True iff a whole pause gap lies inside ``[start_date, end_date]``."""
    s = as_date(start_date)
    e = as_date(end_date)
    if e < s:
        return False
    for d_prev, d_curr in pauses:
        if s <= d_prev and d_curr <= e:
            return True
    return False


def apply_price_breaks_frame(frame, price_breaks):
    """Apply non-break cumulative price factors to adjusted/TR columns strictly before ``trade_date``.

    Leaves ``raw_close``, ``close``, ``adj_volume``, ``deliverable_qty``, and turnover untouched.
    Returns a copy of ``frame``.
    """
    import numpy as np
    import pandas as pd

    out = frame.copy()
    if price_breaks is None or out.empty or not price_breaks.factors:
        return out
    cols = [c for c in PRICE_BREAK_ADJUST_COLUMNS if c in out.columns]
    if not cols:
        return out
    dates = pd.to_datetime(out["date"]).to_numpy(dtype="datetime64[D]")
    entities = out["entity_id"]
    affected = entities.isin(price_breaks.factors)
    if not affected.any():
        return out
    mult = np.ones(len(out), dtype=float)
    affected_idx = np.flatnonzero(affected.to_numpy())
    entity_arr = entities.to_numpy()[affected_idx]
    by_entity = defaultdict(list)
    for pos, eid in zip(affected_idx, entity_arr):
        by_entity[eid].append(pos)
    for entity_id, positions in by_entity.items():
        idx = np.asarray(positions, dtype=np.intp)
        ent_dates = dates[idx]
        ent_mult = np.ones(len(idx), dtype=float)
        for trade_date, factor in price_breaks.factors[entity_id]:
            ent_mult[ent_dates < np.datetime64(trade_date)] *= factor
        mult[idx] = ent_mult
    for col in cols:
        out[col] = out[col].to_numpy(dtype=float) * mult
    return out


class Snapshot:
    """Read-only snapshot with its price breaks.

    A snapshot holding a ``price_break`` table has its factors already inside
    the adjusted prices: only the table's breaks are used and no CSV is read,
    so nothing is adjusted twice. Older snapshots need the CSV.
    """

    def __init__(self, path=SNAPSHOT, price_breaks_path=None, *,
                 sha256=None, price_breaks_sha256=None):
        import duckdb
        self.path = Path(path).resolve()
        if not self.path.is_file():
            raise FileNotFoundError(f"Snapshot file not found: {self.path}")
        digest = None
        if sha256 is not None:
            digest = file_sha256(self.path)
            if digest != sha256.lower():
                raise ValueError(f"Snapshot SHA-256 differs from the fixed one: {self.path}")
        self.price_breaks_path = None
        self.price_breaks = None
        self.price_breaks_sha256 = None
        self.connection = duckdb.connect(str(self.path), read_only=True)
        try:
            tables = {r[0] for r in self.connection.execute("SHOW TABLES").fetchall()}
            if "price_break" in tables:
                digest = digest or file_sha256(self.path)
                self.price_breaks = PriceBreaks.from_table(
                    self.connection, source_path=f"{self.path}#price_break", sha256=digest)
                self.price_breaks_path = self.path
            elif price_breaks_path is not None:
                pb_path = Path(price_breaks_path).resolve()
                if not pb_path.is_file():
                    raise FileNotFoundError(f"Price breaks file not found: {pb_path}")
                self.price_breaks = PriceBreaks.from_csv(pb_path)
                if price_breaks_sha256 is not None and self.price_breaks.sha256 != price_breaks_sha256.lower():
                    raise ValueError(f"Price-break file SHA-256 differs from the fixed one: {pb_path}")
                self.price_breaks_path = pb_path
            if self.price_breaks is not None:
                self.price_breaks_sha256 = self.price_breaks.sha256
        except Exception:
            self.connection.close()
            raise

    def describe(self, table):
        tables = {r[0] for r in self.connection.execute("SHOW TABLES").fetchall()}
        if table not in tables:
            raise ValueError(f"Absent snapshot table: {table}")
        return self.connection.execute(f'DESCRIBE "{table}"').fetchall()

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()


class Calendar:
    def __init__(self, dates):
        self.days = tuple(sorted(set(map(as_date, dates))))

    @classmethod
    def normal_sessions(cls, dates):
        """Predeclared weekday-only research calendar; omit special weekends.

        Entry, liquidity windows, horizons and B5 all use this same calendar.
        This deliberately omits genuine Saturday budget/drill sessions too.
        """
        return cls(d for d in map(as_date, dates) if d.weekday() < 5)

    def next_session(self, trigger):
        """Strictly next exchange session after the trigger's IST calendar date.

        Intraday filings also wait until the following session. Weekend filings
        enter Monday, with no extra artificial day's delay.
        """
        i = bisect_right(self.days, as_date(trigger))
        return self.days[i] if i < len(self.days) else None

    def offset(self, day, n):
        i = bisect_right(self.days, as_date(day)) - 1
        if i < 0 or self.days[i] != as_date(day):
            return None
        j = i + n
        return self.days[j] if 0 <= j < len(self.days) else None


def price_asof(quotes, day):
    """Last observed (date, price) at or before day; valuation only."""
    days = sorted(quotes)
    i = bisect_right(days, as_date(day)) - 1
    return (days[i], quotes[days[i]]) if i >= 0 else (None, None)
