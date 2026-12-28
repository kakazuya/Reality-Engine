"""Step 5 signals. Everything read for a signal is dated on or before it.

``build`` returns, per variant: ``signals`` as ``(i, j, score, pool_key)``,
``pools`` (the eligible cells a placebo may draw from) and ``excluded`` counts
``{year: {reason: issuer_days}}`` over the universe on the signal dates.
"""
from collections import Counter, defaultdict

import numpy as np
import pandas as pd

from . import step5
from .data import as_date

def window_masks(panel, sessions, *, u2=False):
    """``{reason: session x issuer mask}``; the vector form of ``Panel.window_exclusion``."""
    shape = panel.close.shape
    days = panel.calendar.days
    index = {d: i for i, d in enumerate(days)}
    short = np.zeros(shape, dtype=bool)
    short[:sessions - 1] = True
    breaks = np.zeros(shape, dtype=bool)
    pause = np.zeros(shape, dtype=bool)
    for j, entity in enumerate(panel.entities):
        for b in panel.breaks.get(entity, ()):
            # break in (first, t]
            i = int(np.searchsorted(panel.days, np.datetime64(b)))
            breaks[i:i + sessions - 1, j] = True
        for d_prev, d_curr in panel.pauses.get(entity, ()):
            start, stop = index[as_date(d_curr)], index[as_date(d_prev)] + sessions
            pause[start:max(start, stop), j] = True
    out = {"short_history": short, "price_break": breaks, "trading_pause_gt30d": pause}
    if u2:
        bad = ((panel.isin_code >= 0) & ~panel.u2).astype(float)
        out["u2_segment"] = pd.DataFrame(bad).rolling(sessions, min_periods=1).sum().to_numpy() > 0
    return out


class _Variant:
    def __init__(self):
        self.signals, self.pools, self.excluded = [], {}, defaultdict(Counter)


def _eligible(panel, universe, sessions, dates, *, u2, excluded):
    """Universe cells on ``dates`` whose full feature window is usable; counts the rest."""
    ok = universe.copy()
    if u2:
        ok &= panel.u2
        for i in dates:
            excluded[panel.calendar.days[i].year]["u2_segment_on_signal_day"] += int(
                (universe[i] & ~panel.u2[i]).sum())
    for reason, mask in window_masks(panel, sessions, u2=u2).items():
        hit = ok & mask
        for i in dates:
            excluded[panel.calendar.days[i].year][reason] += int(hit[i].sum())
        ok &= ~mask
    return ok


def month_ends(panel):
    days = panel.calendar.days
    return [i for i, d in enumerate(days)
            if i + 1 == len(days) or days[i + 1].month != d.month]


def _scored_dates(panel):
    return [i for i, d in enumerate(panel.calendar.days) if d >= step5.DATA_START]


def _rolling(matrix, n, how, *, shift=0, min_periods=None):
    roll = pd.DataFrame(matrix).rolling(n, min_periods=n if min_periods is None else min_periods)
    out = getattr(roll, how)()
    return (out.shift(shift) if shift else out).to_numpy()


def _split_days(panel, ex_sessions):
    mask = np.zeros(panel.close.shape, dtype=bool)
    index = {d: i for i, d in enumerate(panel.calendar.days)}
    for entity, day in ex_sessions:
        if entity in panel.col and day in index:
            mask[index[day], panel.col[entity]] = True
    return mask


def _universe(universes, name):
    return universes["covered" if name.endswith("covered") else "all"]


def cmf20(panel, weight):
    spread = panel.adj_high - panel.adj_low
    flow = np.divide((panel.adj_close - panel.adj_low) - (panel.adj_high - panel.adj_close), spread,
                     out=np.zeros(spread.shape), where=spread > 0)
    flow[~(np.isfinite(panel.adj_close) & np.isfinite(panel.adj_high) & np.isfinite(panel.adj_low))] = np.nan
    w = panel.adj_volume if weight == "total" else panel.deliverable_qty / panel.cum_price_factor
    w = np.where(np.isfinite(w) & (w >= 0), w, np.nan)
    total = _rolling(w, 20, "sum")
    return np.divide(_rolling(flow * w, 20, "sum"), total,
                     out=np.full(total.shape, np.nan), where=total > 0)


def h03(card_id, panel, universes, connection):
    dates = [i for i in month_ends(panel) if panel.calendar.days[i] >= step5.DATA_START]
    splits = _split_days(panel, step5.split_ex_sessions(connection))
    features = {w: cmf20(panel, w) for w in ("total", "delivery")}
    out = {}
    for vid, s in step5.variants(card_id):
        v = out[vid] = _Variant()
        ok = _eligible(panel, _universe(universes, s["universe"]),
                       step5.lookback_sessions(card_id, s), dates, u2=True, excluded=v.excluded)
        base = features[s["volume_weight"]]
        if s["signal_form"] == "level":
            value, floor = base, 0.20
        else:
            value = base - np.vstack([np.full((20, base.shape[1]), np.nan), base[:-20]])
            floor = 0.0
        for i in dates:
            year = panel.calendar.days[i].year
            v.excluded[year]["split_ex_date"] += int((ok[i] & splits[i]).sum())
            v.excluded[year]["missing_observation"] += int((ok[i] & ~splits[i] & ~np.isfinite(value[i])).sum())
            cells = np.flatnonzero(ok[i] & ~splits[i] & np.isfinite(value[i]))
            if not len(cells):
                continue
            v.pools[i] = [(i, j) for j in cells]
            cut = np.quantile(value[i, cells], 0.9)
            for j in cells:
                if value[i, j] >= cut and base[i, j] > floor:
                    v.signals.append((i, int(j), float(value[i, j]), i))
    return out


def _terciles(adtv, cells):
    order = cells[np.argsort(adtv[cells], kind="stable")]
    return [part for part in np.array_split(order, 3)]


def h04(card_id, panel, universes, connection):
    dates = [i for i in month_ends(panel) if panel.calendar.days[i] >= step5.DATA_START]
    close = np.where(panel.close > 0, panel.close, np.nan)
    out = {}
    for vid, s in step5.variants(card_id):
        v = out[vid] = _Variant()
        h = s["horizon"]
        if s["formation"] == "matched":
            width, skip = h, 5
        else:
            width, skip = (21, 0) if h == 30 else (252, 21)
        ok = _eligible(panel, _universe(universes, s["universe"]),
                       step5.lookback_sessions(card_id, s), dates, u2=False, excluded=v.excluded)
        for i in dates:
            if i - skip - width < 0:
                continue
            value = close[i - skip] / close[i - skip - width] - 1
            year = panel.calendar.days[i].year
            v.excluded[year]["missing_formation_endpoint"] += int((ok[i] & ~np.isfinite(value)).sum())
            cells = np.flatnonzero(ok[i] & np.isfinite(value) & np.isfinite(panel.adtv20[i]))
            for t, part in enumerate(_terciles(panel.adtv20[i], cells)):
                if not len(part):
                    continue
                v.pools[(i, t)] = [(i, int(j)) for j in part]
                rank = pd.Series(value[part]).rank(pct=True).to_numpy()
                for j, r in zip(part, rank):
                    if r >= 0.9:
                        v.signals.append((i, int(j), float(r), (i, t)))
    return out


def _delivery_median(panel):
    """Median delivery % of the U2 sessions in ``[t-60, t-1]``; needs 40."""
    pct = np.where(panel.u2, panel.delivery_pct, np.nan)
    return _rolling(pct, 60, "median", shift=1, min_periods=40)


def _cooldown(signals, sessions):
    """Keep a signal only if no kept one of the same issuer is within ``sessions``."""
    last, kept = {}, []
    for row in sorted(signals):
        i, j = row[0], row[1]
        if j not in last or i - last[j] > sessions:
            kept.append(row)
            last[j] = i
    return kept


def h05(card_id, panel, universes, connection):
    dates = _scored_dates(panel)
    splits = _split_days(panel, step5.split_ex_sessions(connection))
    qty = panel.deliverable_qty / panel.cum_price_factor
    qty = np.where(panel.u2 & np.isfinite(qty) & (qty > 0), qty, np.nan)
    ratio = qty / _rolling(qty, 20, "mean", shift=1)
    previous = np.vstack([np.full((1, qty.shape[1]), np.nan), panel.adj_close[:-1]])
    confirm = (panel.adj_close > previous) & (panel.delivery_pct > _delivery_median(panel))
    out, cache = {}, {}
    for vid, s in step5.variants(card_id):
        v = out[vid] = _Variant()
        name = s["universe"]
        if name not in cache:
            excluded = defaultdict(Counter)
            ok = _eligible(panel, _universe(universes, name), 61, dates, u2=True, excluded=excluded)
            for i in dates:
                year = panel.calendar.days[i].year
                excluded[year]["split_ex_date"] += int((ok[i] & splits[i]).sum())
                excluded[year]["no_prior_20_delivery"] += int((ok[i] & ~np.isfinite(ratio[i])).sum())
            ok &= ~splits & np.isfinite(ratio)
            pools = defaultdict(list)
            for i in dates:
                pools[panel.calendar.days[i].strftime("%Y-%m")].extend(
                    (i, int(j)) for j in np.flatnonzero(ok[i]))
            cache[name] = ok, pools, excluded
        ok, v.pools, v.excluded = cache[name]
        hit = ok & confirm & (ratio >= s["spike_threshold"])
        found = [(int(i), int(j), float(ratio[i, j]), panel.calendar.days[i].strftime("%Y-%m"))
                 for i, j in zip(*np.nonzero(hit)) if i >= dates[0]]
        v.signals = _cooldown(found, s["horizon"])
    return out


def symbol_day_rows(connection, table, column, series=None):
    """``[(date, issuer, value)]`` of an NSE symbol table; ambiguous symbols are refused.

    ``series``: keep only these; a table without the column is refused.
    """
    where = ""
    if series:
        if "series" not in {r[0] for r in connection.execute(f"DESCRIBE {table}").fetchall()}:
            raise ValueError(f"{table} has no series column: the {'/'.join(series)} rule cannot apply")
        where = "WHERE c.series IN (%s)" % ",".join(f"'{s}'" for s in series)
    return connection.execute(f"""
        WITH x AS (
          SELECT DISTINCT c.date AS d, c.symbol, c."{column}" AS v, s.issuer
          FROM {table} c
          LEFT JOIN symbol_isin_history h ON h.exchange='NSE' AND h.symbol=c.symbol
            AND cast(c.date AS VARCHAR) BETWEEN cast(h.first_date AS VARCHAR)
                                            AND cast(h.last_date AS VARCHAR)
          LEFT JOIN security_master s ON s.isin=h.isin
          {where})
        SELECT d, CASE WHEN count(DISTINCT issuer)=1 THEN min(issuer) END, v
        FROM x GROUP BY d, symbol, v""").fetchall()


def band_map(connection, series=None):
    """``{(issuer, date): band text}``; conflicting bands on one day are ``None``."""
    out = {}
    for day, issuer, band in symbol_day_rows(connection, "price_bands", "band", series):
        if issuer is None:
            continue
        key = issuer, as_date(day)
        text = None if band is None else str(band).strip()
        out[key] = text if out.get(key, text) == text else None
    return out


H07_SERIES = ("EQ", "SM")
H07_BANDS = (10, 20, 40, float("inf"))


def _band_percent(text):
    """A known band as a number (``inf``: no band); ``None``: unreadable."""
    if str(text).strip().lower() == "no band":
        return float("inf")
    try:
        value = float(text)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _files_missing(panel, connection):
    """Sessions on which the circuit or the band table holds no row at all."""
    held = []
    for table in ("circuit_hits", "price_bands"):
        held.append({as_date(r[0]) for r in connection.execute(f"SELECT DISTINCT date FROM {table}").fetchall()})
    return {i for i, d in enumerate(panel.calendar.days) if d not in held[0] or d not in held[1]}


def h07(card_id, panel, universes, connection):
    """NSE only, for signals and controls alike: an NSE EQ/SM price row with its
    own known band. A session without either file is unknown: no signal and no
    control. Where NSE lists both sides for a symbol and day, the loaded table
    keeps the side listed last."""
    index = {d: i for i, d in enumerate(panel.calendar.days)}
    dates = _scored_dates(panel)
    bands = band_map(connection, H07_SERIES)
    unknown = _files_missing(panel, connection)
    hits, unmapped = defaultdict(set), Counter()
    circuit = set()
    for day, issuer, side in symbol_day_rows(connection, "circuit_hits", "high_low", H07_SERIES):
        d = as_date(day)
        i = index.get(d)
        if i is None or d < step5.DATA_START:
            continue
        if issuer is None or issuer not in panel.col:
            unmapped[d.year] += 1
            continue
        hits[str(side).strip().upper()].add((i, panel.col[issuer]))
        circuit.add((i, panel.col[issuer]))
    median = _delivery_median(panel)
    high = panel.u2 & (panel.delivery_pct > median)
    # Per cell: 0 no band row, 1 conflicting or unreadable, 2 five or two percent, 3 usable.
    state = np.zeros(panel.close.shape, dtype=np.int8)
    for (issuer, day), band in bands.items():
        if issuer in panel.col and day in index:
            percent = _band_percent(band)
            state[index[day], panel.col[issuer]] = (
                2 if percent in (2, 5) else 3 if percent in H07_BANDS else 1)
    out, cache = {}, {}
    for vid, s in step5.variants(card_id):
        s = {"high_low": "L", "delivery_filter": "all", **s}
        v = out[vid] = _Variant()
        delivery = s["delivery_filter"] == "high_delivery"
        key = s["universe"], delivery
        if key not in cache:
            excluded = defaultdict(Counter)
            ok = _eligible(panel, _universe(universes, s["universe"]),
                           step5.lookback_sessions(card_id, s), dates, u2=delivery, excluded=excluded)
            pools, tercile_of = {}, {}
            for i in dates:
                year = panel.calendar.days[i].year
                excluded[year]["unmapped_or_ambiguous_symbol"] = unmapped[year]
                if i in unknown:
                    excluded[year]["sessions_without_circuit_or_band_file"] += 1
                    continue
                nse = ok[i] & panel.nse_eq[i]
                excluded[year]["not_nse_eq_sm"] += int((ok[i] & ~panel.nse_eq[i]).sum())
                for code, reason in enumerate(("no_price_band", "conflicting_or_unreadable_band",
                                               "excluded_band_5_or_2")):
                    excluded[year][reason] += int((nse & (state[i] == code)).sum())
                cells = np.flatnonzero(nse & (state[i] == 3) & np.isfinite(panel.adtv20[i]))
                for t, part in enumerate(_terciles(panel.adtv20[i], cells)):
                    for j in map(int, part):
                        # Control match: same day, same turnover third, same price band.
                        group = (i, t, str(bands[panel.entities[j], panel.calendar.days[i]]))
                        tercile_of[i, j] = group
                        if (i, j) not in circuit and (not delivery or high[i, j]):
                            pools.setdefault(group, []).append((i, j))
            cache[key] = tercile_of, pools, excluded
        tercile_of, v.pools, v.excluded = cache[key]
        found = [(i, j, 0.0, tercile_of[i, j]) for i, j in sorted(hits[s["high_low"]])
                 if (i, j) in tercile_of and (not delivery or high[i, j])]
        v.signals = _cooldown(found, s["horizon"])
    return out


BUILDERS = {"H03": h03, "H04": h04, "H05": h05, "H07": h07, "H09": h07}


def build(card_id, panel, universes, connection):
    return BUILDERS[step5.card_family(card_id)](card_id, panel, universes, connection)
