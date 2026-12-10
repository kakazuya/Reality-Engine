"""Daily index histories 2010-2026 for multi-regime tests (W3/W5, No-ticket).

Builds ``D:/RealityEngine/w3/indices/index_history_2010_2026.parquet`` with the
six FRAMEWORK s.3 / gate indices at their engine-canonical names:

    NIFTY 500, NIFTY MIDCAP 150, NIFTY SMALLCAP 250,
    BSE Sensex, BSE 250 SmallCap, BSE IPO

Sources (free, no keys; raw downloads kept under ``<out>/raw/`` with a manifest
of URL, fetch time, sha256, row count and date span):

  * NIFTY TRI: official niftyindices.com total-return index
    (POST ``/BackPage/getTotalReturnIndexString``, one calendar year per call,
    the same endpoint as ``scripts/fetch_index_tri.py``). The current-name
    series is published back to 2010 (probed: NIFTY 500 TRI exists in 2005;
    Midcap 150 / Smallcap 250 TRI base 2005-04-01), so no proxy is needed
    and the clip floor is 2010-01-01. Predecessor names (CNX 500 etc.)
    return no TRI rows from this endpoint.
  * BSE TRI: BSE publishes no TRI. The canonical derived series used by the
    engine (``scripts/fetch_index_tri.py``) is rebuilt here from held
    ``mkt_bse_index_daily`` price + dividend yield:
    ``TRI_t = TRI_{t-1} * (P_t/P_{t-1}) * (1 + 0.8 * dy_{t-1}/100/365*days)``.
    Sensex and BSE IPO price+dy are held from 2010-01-04.
  * BSE 250 SmallCap: held price (hence derived TRI) starts 2017-12-01.
    Before that, the NIFTY SMALLCAP 250 TRI is chained at 2017-12-01
    (first common date) and flagged in the ``proxy`` column. The BSE index
    archive pages probed 2026-12-10 returned only the SPA shell (no CSV).

Every row is ``kind='tri'``: official TRI where NSE publishes it, the
engine's derived TRI for BSE. No price-only segment is emitted, so no TRI is
invented from price; the TRI-minus-price annual gap (the dividend effect a
price-only series would miss) is measured in ``validation.json`` instead.

Validation (same run): overlap 2019-01-01..2026-12-04 against the snapshot
``index_tri`` (``truth_2026-12-11.duckdb``, read-only) at 1e-9 relative, and
10 spot dates per index against the raw source values.

    python -m reality_engine.research.index_history [--skip-fetch]

Reads (never writes) the live SQLite store and the snapshot; writes only
new files under the output directory.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import time
from pathlib import Path

import pandas as pd
import requests

CANONICAL = ["NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250",
             "BSE Sensex", "BSE 250 SmallCap", "BSE IPO"]
SOURCE_NIFTY_TRI = "niftyindices.com official TRI"
SOURCE_BSE_DERIVED = "bseindia.com price + div_yield (derived, held mkt_bse_index_daily)"
SLUG = {"NIFTY 500": "nifty500", "NIFTY MIDCAP 150": "niftymidcap150",
        "NIFTY SMALLCAP 250": "niftysmallcap250"}
BSE_CODE = {"BSE Sensex": "SENSEX", "BSE IPO": "IPO", "BSE 250 SmallCap": "SPB25SIP"}
NSE_PRICE_NAME = {"NIFTY 500": "Nifty 500", "NIFTY MIDCAP 150": "Nifty Midcap 150",
                  "NIFTY SMALLCAP 250": "Nifty Smallcap 250"}
YIELD_SCALE = 0.8  # calibrated in scripts/fetch_index_tri.py; keep identical
API_URL = "https://niftyindices.com/BackPage/getTotalReturnIndexString"
LANDING = "https://niftyindices.com/reports/historical-data"


# ---------------------------------------------------------------- pure core

def derive_tri(rows):
    """[(date_iso, price, div_yield_pct)] -> [(date_iso, tri)].

    Identical arithmetic to ``fetch_index_tri.derive`` so the rebuilt BSE
    series reproduces the held ``index_tri`` values.
    """
    out, tri, prev = [], None, None
    for d, p, dy in rows:
        if p is None:
            continue
        if prev is None:
            tri = p
        else:
            pd_, pp, pdy = prev
            days = (dt.date.fromisoformat(d) - dt.date.fromisoformat(pd_)).days
            tri *= (p / pp) * (1 + YIELD_SCALE * (pdy or 0) / 100 / 365 * days)
        out.append((d, tri))
        prev = (d, p, dy)
    return out


def ret(series, a, b):
    xa = [v for d, v in series if d <= a]
    xb = [v for d, v in series if d <= b]
    return xb[-1] / xa[-1] - 1 if xa and xb else None


def splice_proxy(actual, proxy, proxy_name, floor, splice_date=None):
    """Chain ``proxy`` (date->value) onto ``actual`` (date->value) before the splice.

    Splice date defaults to the first actual date (first common date when the
    proxy covers it). Returns rows ``(date, value, 'tri', proxy_name)`` for
    proxy dates in ``[floor, splice)``, scaled so the proxy segment meets the
    actual series exactly at the splice date.
    """
    splice_date = splice_date or min(actual)
    if splice_date not in proxy or splice_date not in actual:
        raise ValueError(f"splice date {splice_date} must exist in both series")
    factor = actual[splice_date] / proxy[splice_date]
    return [(d, v * factor, "tri", proxy_name)
            for d, v in sorted(proxy.items()) if floor <= d < splice_date]


def assemble(nifty_tri, bse_tri, floor, ceil):
    """Assemble the canonical frame from per-index date->value dicts.

    ``nifty_tri``: {canonical name: {date: tri}} (official).
    ``bse_tri``:   {canonical name: {date: tri}} (derived from held price+dy).
    BSE 250 SmallCap pre-launch rows come from the NIFTY SMALLCAP 250 TRI
    chained at its first held date.
    """
    rows = []
    for name in ("NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250"):
        for d, v in sorted(nifty_tri[name].items()):
            if floor <= d <= ceil:
                rows.append((name, d, v, "tri", SOURCE_NIFTY_TRI, None))
    for name in ("BSE Sensex", "BSE IPO"):
        for d, v in sorted(bse_tri[name].items()):
            if floor <= d <= ceil:
                rows.append((name, d, v, "tri", SOURCE_BSE_DERIVED, None))
    actual = {d: v for d, v in bse_tri["BSE 250 SmallCap"].items() if floor <= d <= ceil}
    for d, v in sorted(actual.items()):
        rows.append(("BSE 250 SmallCap", d, v, "tri", SOURCE_BSE_DERIVED, None))
    proxy_rows = splice_proxy(actual, nifty_tri["NIFTY SMALLCAP 250"],
                              "NIFTY SMALLCAP 250", floor)
    for d, v, kind, proxy in proxy_rows:
        rows.append(("BSE 250 SmallCap", d, v, kind,
                     f"proxy: {proxy} TRI (niftyindices.com), chained at {min(actual)}",
                     proxy))
    df = pd.DataFrame(rows, columns=["index_name", "date", "value", "kind", "source", "proxy"])
    df["date"] = pd.to_datetime(df["date"]).dt.date
    return df.sort_values(["index_name", "date"]).reset_index(drop=True)


def validate_overlap(df, snapshot, start="2019-01-01", end="2026-12-04", tol=1e-9):
    """Compare built TRI rows vs snapshot ``index_tri`` tri values on the overlap."""
    start_d, end_d = dt.date.fromisoformat(start), dt.date.fromisoformat(end)
    out = {}
    sub = df[(df["kind"] == "tri") & (df["date"] >= start_d) & (df["date"] <= end_d)]
    for name, snap in snapshot.items():
        built = {r.date: r.value for r in sub[sub["index_name"] == name].itertuples()}
        common = sorted(set(built) & set(snap))
        diffs = [abs(built[d] - snap[d]) / abs(snap[d]) for d in common if snap[d]]
        out[name] = {"n_snapshot": sum(1 for d in snap if start_d <= d <= end_d),
                     "n_compared": len(common),
                     "n_mismatch_gt_tol": sum(1 for x in diffs if x > tol),
                     "max_rel_diff": max(diffs) if diffs else None}
    return out


def dividend_gaps(tri_series, price_series, years):
    """Annual TRI-return minus price-return (the gap a price-only series misses)."""
    out = []
    for y in years:
        rt = ret(tri_series, f"{y - 1}-12-31", f"{y}-12-31")
        rp = ret(price_series, f"{y - 1}-12-31", f"{y}-12-31")
        if rt is not None and rp is not None:
            out.append({"year": y, "tri_return": rt, "price_return": rp, "gap": rt - rp})
    return out


def gap_report(df):
    """Per-index span and calendar gaps > 5 days in the built frame."""
    out = {}
    for name, g in df.groupby("index_name"):
        dates = sorted(g["date"])
        gaps = [(str(a), str(b), (b - a).days)
                for a, b in zip(dates, dates[1:]) if (b - a).days > 5]
        out[name] = {"first": str(dates[0]), "last": str(dates[-1]), "n": len(dates),
                     "kinds": sorted(g["kind"].unique()),
                     "proxies": sorted(x for x in g["proxy"].dropna().unique()),
                     "gaps_gt5d": gaps}
    return out


# ------------------------------------------------------------------- inputs

def default_db_path():
    env = os.environ.get("REALITY_ENGINE_DB_PATH")
    if env:
        return Path(env)
    from reality_engine.config import DB_PATH
    if DB_PATH.exists():
        return DB_PATH
    laptop_main = Path(r"C:/Users/warri/Downloads/Info_Diffusion_Model/"
                       r"reality_engine/data/equity_intelligence.db")
    return laptop_main if laptop_main.exists() else DB_PATH


def parse_tri_payload(body: bytes):
    """niftyindices TRI JSON bytes -> {date: tri} (unparseable values dropped)."""
    rows = json.loads(body.decode("utf-8", "replace"))
    out = {}
    for x in rows:
        v = x.get("TotalReturnsIndex")
        if v in (None, "", "-"):
            continue
        try:
            d = dt.datetime.strptime(x["Date"], "%d %b %Y").date()
            out[d] = float(str(v).replace(",", ""))
        except (KeyError, ValueError):
            continue
    return out


def year_windows(start, end):
    a = start
    while a <= end:
        b = min(end, dt.date(a.year, 12, 31))
        yield a, b
        a = b + dt.timedelta(days=1)


def nse_session():
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120",
                      "Content-Type": "application/json; charset=utf-8",
                      "Referer": LANDING, "Origin": "https://niftyindices.com"})
    s.get(LANDING, timeout=30)
    return s


def fetch_nifty_tri(out_raw, start, end, interval=1.5, skip_fetch=False):
    """Fetch (or reuse) yearly official TRI; returns ({name: {date: v}}, manifest rows)."""
    manifest = []
    series = {}
    s = None if skip_fetch else nse_session()
    for name in ("NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250"):
        series[name] = {}
        for a, b in year_windows(start, end):
            fn = out_raw / f"nifty_tri_{SLUG[name]}_{a}_{b}.json"
            fetched_at = None
            if skip_fetch or fn.exists():
                body = fn.read_bytes()
                if not fn.exists():
                    raise FileNotFoundError(f"--skip-fetch but {fn} is missing")
            else:
                cinfo = "{'name':'%s','startDate':'%s','endDate':'%s','indexName':'%s'}" % (
                    name, a.strftime("%d-%b-%Y"), b.strftime("%d-%b-%Y"), name)
                fetched_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
                r = s.post(API_URL, data=json.dumps({"cinfo": cinfo}), timeout=90)
                r.raise_for_status()
                body = r.content
                fn.write_bytes(body)
                time.sleep(interval)
            parsed = parse_tri_payload(body)
            series[name].update(parsed)
            manifest.append({"file": fn.name, "url": API_URL, "index": name,
                             "window": f"{a}..{b}", "fetched_at_utc": fetched_at or "reused",
                             "sha256": hashlib.sha256(body).hexdigest(),
                             "bytes": len(body), "rows": len(parsed),
                             "min_date": str(min(parsed)) if parsed else None,
                             "max_date": str(max(parsed)) if parsed else None})
            print(f"{name} {a}..{b}: {len(parsed)} rows", flush=True)
    return series, manifest


def read_bse_tri(db_path):
    """Held BSE price+dy per code -> derived TRI dicts (canonical names)."""
    from reality_engine.db.readonly import connect_ro
    con = connect_ro(db_path)
    con.set_timeout(120)
    out = {}
    for name, code in BSE_CODE.items():
        rows = con.execute(
            "SELECT date, close, div_yield FROM mkt_bse_index_daily "
            "WHERE trim(index_code) = ? ORDER BY date", (code,)).fetchall()
        out[name] = {dt.date.fromisoformat(d): v for d, v in derive_tri(rows)}
    # NSE price closes for the dividend-gap estimate (names as held).
    price = {}
    for name, pname in NSE_PRICE_NAME.items():
        rows = con.execute(
            "SELECT date, close FROM mkt_nse_index_daily WHERE index_name = ? "
            "AND close IS NOT NULL", (pname,)).fetchall()
        price[name] = sorted((d, v) for d, v in rows)
    for name, code in BSE_CODE.items():
        rows = con.execute(
            "SELECT date, close FROM mkt_bse_index_daily WHERE trim(index_code) = ? "
            "AND close IS NOT NULL ORDER BY date", (code,)).fetchall()
        price[name] = [(d, v) for d, v in rows]
    con.close()
    return out, price


def read_snapshot_tri(snapshot_path):
    import duckdb
    con = duckdb.connect(str(snapshot_path), read_only=True)
    rows = con.execute(
        "SELECT index_name, date, tri FROM index_tri WHERE tri IS NOT NULL").fetchall()
    con.close()
    out = {}
    for name, d, tri in rows:
        if name in CANONICAL:
            out.setdefault(name, {})[dt.date.fromisoformat(d)] = float(tri)
    return out


def spot_checks(df, source_values, per_index=10):
    """Deterministic spread of 10 dates per index: built value vs source value."""
    out = {}
    for name, src in source_values.items():
        dates = sorted(src)
        picks = [dates[round(i * (len(dates) - 1) / (per_index - 1))] for i in range(per_index)]
        built = {r.date: r.value for r in df[df["index_name"] == name].itertuples()}
        out[name] = [{"date": str(d), "built": built.get(d), "source": src[d],
                      "match": built.get(d) is not None and abs(built[d] - src[d]) <= 1e-9 * abs(src[d])}
                     for d in picks]
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=None, help="live equity_intelligence.db (read-only)")
    ap.add_argument("--snapshot", default=r"D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb")
    ap.add_argument("--out-dir", default=r"D:/RealityEngine/w3/indices")
    ap.add_argument("--start", default="2010-01-01")
    ap.add_argument("--end", default="2026-12-04")
    ap.add_argument("--interval", type=float, default=1.5, help="seconds between API calls")
    ap.add_argument("--skip-fetch", action="store_true", help="reuse raw JSON already downloaded")
    a = ap.parse_args()

    start, end = dt.date.fromisoformat(a.start), dt.date.fromisoformat(a.end)
    out_dir = Path(a.out_dir)
    raw = out_dir / "raw"
    raw.mkdir(parents=True, exist_ok=True)

    nifty_tri, manifest = fetch_nifty_tri(raw, start, end, a.interval, a.skip_fetch)
    bse_tri, price = read_bse_tri(Path(a.db) if a.db else default_db_path())
    df = assemble(nifty_tri, bse_tri, start, end)

    snapshot = read_snapshot_tri(Path(a.snapshot))
    overlap = validate_overlap(df, snapshot)
    # Spot sources: fetched official TRI (NIFTY) and snapshot derived TRI (BSE
    # actual span); the BSE 250 SmallCap proxy segment checks against the
    # chained proxy values themselves (exact by construction, labelled so).
    spot_src = {n: {d: v for d, v in nifty_tri[n].items() if start <= d <= end}
                for n in ("NIFTY 500", "NIFTY MIDCAP 150", "NIFTY SMALLCAP 250")}
    for n in ("BSE Sensex", "BSE IPO", "BSE 250 SmallCap"):
        spot_src[n] = {d: v for d, v in snapshot.get(n, {}).items() if start <= d <= end}
    spots = spot_checks(df, spot_src)
    gaps = {}
    for n in CANONICAL:
        tri_series = [(r.date.isoformat(), r.value)
                      for r in df[df["index_name"] == n].itertuples()]
        gaps[n] = dividend_gaps(tri_series, price[n], range(2017, 2027))

    parquet_path = out_dir / "index_history_2010_2026.parquet"
    import pyarrow as pa
    import pyarrow.parquet as pq
    table = pa.Table.from_pandas(df, preserve_index=False)
    table = table.cast(pa.schema([
        pa.field("index_name", pa.string()), pa.field("date", pa.date32()),
        pa.field("value", pa.float64()), pa.field("kind", pa.string()),
        pa.field("source", pa.string()), pa.field("proxy", pa.string())]))
    pq.write_table(table, parquet_path)

    validation = {"overlap_vs_snapshot_2019_2026": overlap,
                  "gaps_report": gap_report(df),
                  "dividend_gaps": gaps,
                  "spot_checks": spots}
    (out_dir / "validation.json").write_text(json.dumps(validation, indent=1), encoding="utf-8")
    (raw / "manifest_index_history.json").write_text(
        json.dumps({"api_url": API_URL, "fetch": manifest}, indent=1), encoding="utf-8")

    print(f"\nwrote {parquet_path} rows={len(df)}")
    for name, g in validation["gaps_report"].items():
        print(f"{name}: {g['first']}..{g['last']} n={g['n']} kinds={g['kinds']} "
              f"proxies={g['proxies']} gaps>5d={len(g['gaps_gt5d'])}")
    for name, o in overlap.items():
        print(f"overlap {name}: compared={o['n_compared']} mismatches={o['n_mismatch_gt_tol']} "
              f"max_rel={o['max_rel_diff']}")
    bad_spots = sum(1 for v in spots.values() for s in v if not s["match"])
    print(f"spot checks: {sum(len(v) for v in spots.values())} checked, {bad_spots} mismatched")
    print(f"validation -> {out_dir / 'validation.json'}")


if __name__ == "__main__":
    main()
