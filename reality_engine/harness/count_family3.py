"""Count third-family signals. Only the pinned development cut and cash extract.

python -B -m reality_engine.harness.count_family3 > counts.json
No path for scoring, booking, ledger writes, full snapshots or final runs.
"""
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import date
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd

from . import signals_f3 as rules, step5, step5_data
from .data import Calendar, ROOT, file_sha256

DEV_HASH = "218363b9de4508039f4032275c043eb44ad8ad06d7288d1f8a53c292eeda067a"
CASH = Path("D:/RealityEngine/experiments/astra15_family3_20261226/flows.json")
CASH_HASH = "56afdff06ff402ee152feb96666e5b9fe348a95f16db92b9c4694a9759f0c42a"


PLAN_HASH = "4bc6f55549fddbc8f8b8fc03b3c6b5111b5e549a8eb29a74ad2ad54910a3fd23"


def verify_plan(path=ROOT / "tasks/backtests/STEP5_FAMILY3_preregistration.md"):
    if hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() != PLAN_HASH:
        raise ValueError("third-family protocol changed")


def cash(path, digest):
    if file_sha256(path) != digest:
        raise ValueError("cash digest mismatch")
    out = {}
    for stamp, fii, dii in json.loads(path.read_bytes()):
        day = date.fromisoformat(stamp)
        if day in out or not 2019 <= day.year < 2026:
            raise ValueError("duplicate date or outside pre-2026 flow window")
        out[day] = fii, dii
    return out


def project(c, start, end):
    """The database emits one floor bit, never a quote or price series."""
    if not date(2019, 1, 1) <= start <= end <= step5.DEV_END:
        raise ValueError("outside pre-2026 feature window")
    return c.execute("""
        WITH raw AS (
          SELECT entity_id,isin,date,'NSE' exch,close FROM px_nse WHERE date BETWEEN $1 AND $2
          UNION ALL
          SELECT entity_id,isin,date,'BSE' exch,close FROM px_bse WHERE date BETWEEN $1 AND $2
        ), gate AS (
          SELECT entity_id,isin,date,exch,
                 count(*)=1 AND bool_and(isfinite(close) AND close>=10) AS floor_ok
          FROM raw GROUP BY ALL
        )
        SELECT p.entity_id,p.isin,p.date,p.value_inr,coalesce(g.floor_ok,false) AS floor_ok,
          CASE WHEN ((p.exch='NSE' AND p.segment IN ('EQ','SM','ST'))
                   OR (p.exch='BSE' AND p.segment IN ('A','B','X','M')))
                   AND p.deliverable_qty>0 THEN p.delivery_pct END AS pct
        FROM px_daily p JOIN security_master s ON p.isin=s.isin AND p.entity_id=s.issuer
        LEFT JOIN gate g ON p.entity_id=g.entity_id AND p.isin=g.isin AND p.date=g.date AND p.exch=g.exch
        WHERE p.date BETWEEN $1 AND $2
    """, [start, end]).df()


def weekly(value):
    valid = np.where(np.isfinite(value) & (value >= 0), value, np.nan)
    out = np.full_like(valid, np.nan)
    for i in range(5, len(valid)):
        out[i] = valid[i-5:i].mean(axis=0)
    return out


def window(days, value, breaks):
    valid = (np.isfinite(value) & (value >= 0)).all(axis=0)
    pause = any((b - a).days > 30 for a, b in zip(days, days[1:]))
    return valid & ~breaks[1:].any(axis=0) & (not pause)


def features(c, cal, price_breaks):
    """Compact masks for shared u10cr_covered. Only retain the necessary warm-up."""
    days = np.array(cal.days, dtype="datetime64[D]")
    master = c.execute("SELECT DISTINCT isin,issuer FROM security_master WHERE issuer IS NOT NULL").fetchall()
    entities = sorted({e for _, e in master})
    isins = sorted({s for s, _ in master})
    shape = len(days), len(entities)
    p = SimpleNamespace(days=days, entities=entities, isins=isins, quarantine=set(),
                        raw=np.zeros(shape, dtype=np.int8), isin_code=np.full(shape, -1, dtype=np.int32))
    if ("substrate_quarantine",) in c.execute("SHOW TABLES").fetchall():
        p.quarantine = {s for s, in c.execute("SELECT isin FROM substrate_quarantine").fetchall()}
    value = np.full(shape, np.nan)
    pct = np.full(shape, np.nan)
    index = pd.Index(days)
    companies, securities = pd.Index(entities), pd.Index(isins)
    for start in range(0, len(days), 55):
        batch = cal.days[start:start + 55]
        df = project(c, batch[0], batch[-1])
        if df.duplicated(["entity_id", "date"]).any():
            raise ValueError("ambiguous issuer session")
        i = index.get_indexer(df.date.to_numpy(dtype="datetime64[D]"))
        j = companies.get_indexer(df.entity_id)
        code = securities.get_indexer(df["isin"])
        if (j < 0).any() or (code < 0).any():
            raise ValueError("unmapped issuer")
        keep = i >= 0
        ij = i[keep], j[keep]
        p.isin_code[ij] = code[keep]
        # Shared gate compares raw >= 10. Encode only the result of that comparison.
        p.raw[ij] = df.floor_ok.to_numpy()[keep] * 10
        value[ij] = df.value_inr.to_numpy()[keep]
        pct[ij] = df.pct.to_numpy(dtype=float, na_value=np.nan)[keep]
    del df
    p.weekly_avg5 = weekly(value)
    universes = step5_data.u10cr_covered(c, p)
    del p.weekly_avg5, p.raw
    p.value, p.pct = value, pct
    p.breaks = np.zeros(shape, dtype=bool)
    p.split = np.zeros(shape, dtype=bool)
    p.col = {e: j for j, e in enumerate(entities)}
    for entity, dates in price_breaks.breaks.items():
        for d in dates:
            i = bisect_left(cal.days, d)
            if i < len(days) and entity in p.col:
                p.breaks[i, p.col[entity]] = True
    for entity, d in step5.split_ex_sessions(c):
        i = bisect_left(cal.days, d)
        if i < len(days) and cal.days[i] == d and entity in p.col:
            p.split[i, p.col[entity]] = True
    return p, universes


def scan(cal, p, universes, results, flows):
    days = cal.days
    events = {(card, u): [] for card in rules.HORIZONS for u in ("covered", "all")}
    audit = defaultdict(Counter)
    for i, day in enumerate(days):
        if day < step5.DATA_START:
            continue
        if i < 24:
            raise ValueError("missing warm-up")
        if days[i - 1] not in flows:
            audit[day.year]["missing_flow_day"] += 1
        active = rules.flow_on(days, i, flows)
        # All five cards need liquidity today. Restrict the work before rolling windows.
        cols = np.flatnonzero(universes["all"][i])
        if not len(cols):
            continue
        recent = slice(i - 24, i + 1)
        v, pct, br = p.value[recent, cols], p.pct[recent, cols], p.breaks[recent, cols]
        ok = window(days[i-20:i+1], v[4:], br[4:])
        long_ok = window(days[i-24:i+1], v, br)
        adtv = v[4:-1].mean(axis=0)
        audit[day.year]["incomplete_or_broken_21"] += int((~ok).sum())
        audit[day.year]["incomplete_or_broken_25"] += int((~long_ok).sum())
        for card in rules.HORIZONS:
            if card == "H08_v2":
                if not active:
                    continue
                eligible = cols[ok]
            elif card in results:
                hits = results[card].get(i)
                if not hits:
                    continue
                eligible = [j for j in cols[ok] if p.entities[j] in hits]
                eligible.sort(key=lambda j: (-hits[p.entities[j]], p.isins[p.isin_code[i, j]]))
            else:
                first = 0 if card == "H03_v2" else 4
                score = rules.delivery(card, v[first:], pct[first:])
                good = long_ok if first == 0 else ok
                ranked = np.flatnonzero(good & np.isfinite(score) & ~p.split[i, cols])
                eligible = cols[sorted(ranked, key=lambda k: (-score[k], p.isins[p.isin_code[i, cols[k]]]))]
            for u in ("covered", "all"):
                selected = [int(j) for j in eligible if universes[u][i, j]]
                if not selected:
                    continue
                if card == "H08_v2":
                    names = [p.isins[p.isin_code[i, j]] for j in selected]
                    order = rules.basket(adtv[np.searchsorted(cols, selected)], names)
                    events[card, u].append((i, tuple(selected[k] for k in order)))
                else:
                    events[card, u].extend((i, (j,)) for j in selected)
    return events, dict(audit)


def main():
    verify_plan()
    flows = cash(CASH, CASH_HASH)
    spec = step5_data.load_inputs(ROOT / "tasks/backtests/STEP5_INPUTS_F2.json")["development"]
    if spec["sha256"] != DEV_HASH:
        raise ValueError("unregistered development cut")
    with step5_data.DevelopmentFile(spec["path"], DEV_HASH) as db:
        c = db.connection
        c.execute("SET threads=1; SET memory_limit='350MB'; SET max_temp_directory_size='0B'")
        normal = Calendar.normal_sessions(r[0] for r in c.execute("""
            SELECT DISTINCT date FROM index_tri WHERE index_name='NIFTY 50'
            AND date BETWEEN '2019-01-01' AND '2025-12-31'""").fetchall())
        results, filing_audit = rules.result_signals(c, normal)
        offset = bisect_left(normal.days, step5.DATA_START) - 24
        if offset < 0 or normal.days[-1] != step5.DEV_END:
            raise ValueError("incomplete development calendar")
        cal = Calendar(normal.days[offset:])
        results = {card: {i - offset: group for i, group in entries.items() if i >= offset}
                   for card, entries in results.items()}
        p, universes = features(c, cal, db.price_breaks)
    events, audit = scan(cal, p, universes, results, flows)
    out = dict(plan=PLAN_HASH, development=DEV_HASH, flows=CASH_HASH, trials=rules.TRIALS,
               coverage={k: v for k, v in universes.items() if k not in ("all", "covered")},
               signals=audit, filings=filing_audit, variants={})
    for (card, universe), hits in events.items():
        prefix = "U2" if card in ("H03_v2", "H05_v2") else "U"
        out["variants"][f"{card}|{prefix}_10cr_{universe}|{rules.HORIZONS[card]}"] = rules.count(cal, card, hits)
    # Dates and audit keys may be Python dates or integer years. Canonicalise
    # them before sorting so DuckDB group order cannot change the digest.
    plain = json.loads(json.dumps(out, default=str, allow_nan=False))
    print(json.dumps(plain, sort_keys=True, indent=2))


if __name__ == "__main__":
    main()
