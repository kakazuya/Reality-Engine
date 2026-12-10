# Index histories 2010-2026 (W3/W5 multi-regime tests)

Daily series for the five FRAMEWORK section 3 indices plus NIFTY 500 (the
strategy gate), built so strategies can be tested on 2016-2020 (the 2018
small-cap fall, the 2020 crash) instead of only 2021+. This is the
"index histories" input named in the 10 Dec next step (`tasks/STATE.md`
T-275 bullet) and the standing note in `docs/research/TRIAL_SYNTHESIS.md`.

Deliverable: `D:/RealityEngine/w3/indices/index_history_2010_2026.parquet`
(25,179 rows; columns `index_name, date, value, kind, source, proxy`).
Builder: `reality_engine/research/index_history.py`; tests:
`reality_engine/tests/test_index_history.py`. Raw downloads and the
validation summary live beside the parquet (`raw/`, `validation.json`).
Nothing live was written: the SQLite store and the snapshot were read-only.

## What was already held (inventory, 2026-12-10)

Live `equity_intelligence.db` (`reality_engine/data/` on the laptop main)
and snapshot `truth_2026-12-11.duckdb` hold identical `index_tri`:
row counts, spans and sources match exactly.

| Table | Index | Kind | First | Last | Rows | Gaps > 5 days |
|---|---|---|---|---|---|---|
| `index_tri` | BSE Sensex | derived TRI | 2010-01-04 | 2026-12-04 | 4,194 | 2014-10-01..07, 2026-11-03..11 |
| `index_tri` | BSE IPO | derived TRI | 2010-01-04 | 2026-12-04 | 4,194 | same two |
| `index_tri` | BSE 250 SmallCap | derived TRI | 2017-12-01 | 2026-12-04 | 2,227 | 2026-11-03..11 |
| `index_tri` | NIFTY 500 / MIDCAP 150 / SMALLCAP 250 (+50) | official TRI | 2019-01-01 | 2026-12-04 | 1,950 each | 2026-10-16..11-11 (26 d) |
| `mkt_nse_index_daily` | Nifty 500 | price | 2015-11-09 | 2026-12-04 | 2,729 | 2023-04-05..12 in price table |
| `mkt_nse_index_daily` | Nifty Midcap 150 / Smallcap 250 | price | 2016-04-01 | 2026-12-04 | 2,633 each | same |
| `mkt_nse_index_daily` | CNX 500 (parsed) | price | 2013-02-08 | 2015-11-06 | 664 | 2014-10-01..07 |
| `mkt_nse_index_daily` | S&P CNX 500 + CNX Midcap / CNX Smallcap | price | 2012-02-21 | 2013-02-07 / 2015-11-06 | 241 / 905 | 2014-10-01..07 for CNX Midcap/Smallcap; none for S&P CNX 500 |
| `mkt_bse_index_daily` | SENSEX, IPO (code `IPO`) | price + div_yield | 2010-01-04 | 2026-12-04 | 4,194 | same two gaps |

So TRI was the binding gap: official NIFTY TRI only from 2019, BSE 250
SmallCap nothing before 2017-12-01. Price series reach 2015/2016 (NSE
current names) and 2010 (BSE), but price misses dividends (below).

## Sources and method

| Index (canonical) | Built kind | Source | Proxy |
|---|---|---|---|
| NIFTY 500 | `tri` | niftyindices.com official TRI | none |
| NIFTY MIDCAP 150 | `tri` | niftyindices.com official TRI | none |
| NIFTY SMALLCAP 250 | `tri` | niftyindices.com official TRI | none |
| BSE Sensex | `tri` | held BSE price + div_yield, derived (engine method) | none |
| BSE IPO | `tri` | held BSE price + div_yield, derived (engine method) | none |
| BSE 250 SmallCap | `tri` | derived from 2017-12-01; NIFTY SMALLCAP 250 TRI before | `NIFTY SMALLCAP 250` |

- **NIFTY TRI (official, fetched).** POST
  `https://niftyindices.com/BackPage/getTotalReturnIndexString` (one
  calendar year per call, 1.5 s apart; landing page
  `https://niftyindices.com/reports/historical-data`), the same endpoint
  as `reality_engine/scripts/fetch_index_tri.py`, which previously fetched
  only from 2019. Probed 2026-12-10: the current-name series returns rows
  for 2010 (252 rows in 2010 per index), and further back — NIFTY 500 TRI
  exists in 2005; Midcap 150 / Smallcap 250 TRI base is 2005-04-01
  (1000.00). The build clips at the required 2010-01-01 floor.
  Predecessor names (`CNX 500`, `S&P CNX 500`, `CNX Midcap`,
  `CNX Smallcap`) return no TRI rows from this endpoint, so no CNX splice
  is needed for NIFTY 500. 51 yearly JSON files in `raw/`
  (`nifty_tri_<slug>_<start>_<end>.json`) plus `raw/manifest_index_history.json`
  (URL, `fetched_at_utc` — `reused` in the shipped manifest, sha256, bytes, rows, date span per file),
  plus 13 `probe_*.json` scouting responses in `raw/` (not in the manifest, not used by the builder).
- **BSE TRI (derived, engine-canonical).** BSE publishes no TRI. The
  engine's derived series is rebuilt from held `mkt_bse_index_daily`
  (price close + daily dividend yield):
  `TRI_t = TRI_{t-1} * (P_t/P_{t-1}) * (1 + 0.8 * dy_{t-1}/100/365*days)`,
  Seeded at the first held price; `days` is the calendar gap to the previous held row; a null `div_yield` counts as 0 and null-price rows are skipped; codes SENSEX / IPO / SPB25SIP in `mkt_bse_index_daily` (builder `index_history.py:62,72-90`).
  scale calibrated on the NSE indices in `fetch_index_tri.py`. BSE index
  archive pages were probed (`bseindia.com/indices/Bseindexarchieve.aspx`
  and the equity price-history page): both return only the SPA shell
  (16,612 bytes, no downloadable archive), so no free BSE archive series
  was obtained; the held price+dy derivation is the published engine
  method and reproduces the snapshot exactly (below).
- **BSE 250 SmallCap pre-2017 (proxy splice).** Held BSE price and derived
  TRI start 2017-12-01. Earlier rows chain the NIFTY SMALLCAP 250 TRI at
  that first common date: `proxy_t * TRI_BSE(2017-12-01)/TRI_proxy(2017-12-01)`,
  1,967 rows, 2010-01-04..2017-11-30, `proxy='NIFTY SMALLCAP 250'`,
  `kind='tri'`. This is a different small-cap universe (NSE vs BSE
  constituents); treat pre-2017 BSE 250 SmallCap levels as an NSE-smallcap
  stand-in, exact only in return shape at the splice.

Every emitted row is `kind='tri'`; no price-only segment is emitted and no
TRI was invented from price. The last built date is 2026-12-04, matching
the snapshot's last date.

## Built series

| Index | First | Last | Rows | Kind | Proxy rows | Splice |
|---|---|---|---|---|---|---|
| NIFTY 500 | 2010-01-04 | 2026-12-04 | 4,199 | tri (official) | 0 | — |
| NIFTY MIDCAP 150 | 2010-01-04 | 2026-12-04 | 4,199 | tri (official) | 0 | — |
| NIFTY SMALLCAP 250 | 2010-01-04 | 2026-12-04 | 4,199 | tri (official) | 0 | — |
| BSE Sensex | 2010-01-04 | 2026-12-04 | 4,194 | tri (derived) | 0 | — |
| BSE IPO | 2010-01-04 | 2026-12-04 | 4,194 | tri (derived) | 0 | — |
| BSE 250 SmallCap | 2010-01-04 | 2026-12-04 | 4,194 | tri (derived + proxy) | 1,967 | 2017-12-01 |

Gaps > 5 calendar days in the built file: NIFTY indices one
(2014-10-01..07, holiday cluster); each BSE index two (the same 2014
cluster plus held-price gap 2026-11-03..11). The snapshot's NIFTY
2026-10-16..11-11 gap is filled by the fresh fetch. No duplicate
(index, date) rows; no nulls in `index_name`/`date`/`value`/`kind`/`source` (`proxy` is null except on the 1,967 proxy rows).

## Dividend-yield gap (what a price-only series would miss)

Annual TRI return minus price return, built TRI vs held price closes
(NSE `mkt_nse_index_daily`; BSE `mkt_bse_index_daily`), 2017-2026
(2026 to 2026-12-04; BSE 250 SmallCap from 2018 — its price starts
2017-12-01). Full per-year table in `validation.json`.

| Index | Mean gap/yr | Min | Max |
|---|---|---|---|
| NIFTY 500 | 1.23% | 0.89% | 1.74% |
| NIFTY MIDCAP 150 | 0.93% | 0.61% | 1.39% |
| NIFTY SMALLCAP 250 | 0.96% | 0.54% | 1.39% |
| BSE Sensex | 1.03% | 0.82% | 1.32% |
| BSE 250 SmallCap | 0.86% | 0.50% | 1.58% |
| BSE IPO | 0.37% | 0.07% | 0.75% |

A price-only backtest over 2016-2020 would understate these indices by
about 0.4-1.3% per year in geometric terms ((1+TRI return)/(1+price return)-1; arithmetic return-point gaps reach 1.74% in 2017). That is why the NIFTY build uses official TRI
(not the held price) and why BSE uses the scaled-yield derivation.

## Validation

- **Overlap vs snapshot (the pass bar).** 2019-01-01..2026-12-04 against
  snapshot `index_tri.tri` (`truth_2026-12-11.duckdb`, read-only):
  relative difference exactly 0.0 on every compared row — NIFTY indices
  1,950 rows each, BSE indices 1,961 rows each, 0 mismatches at 1e-9
  for all six. (BSE rows include the held 2019-01-01 sessions; NIFTY
  official TRI begins 2019-01-01 in both.)
- **Spot checks.** 10 spread dates per index (60 total) against source
  values: all match (`validation.json: spot_checks`). Independent of the
  builder, the probe responses printed live during scouting agree with
  the parquet, e.g. NIFTY 500 TRI 2010-01-04 = 5846.16 and 2010-12-31 =
  6679.12; NIFTY MIDCAP 150 2010-01-04 = 2501.62; NIFTY SMALLCAP 250
  2010-01-04 = 2832.33, 2016-01-01 = 5392.79. Crash-window sanity:
  NIFTY SMALLCAP 250 TRI 2020-02-19 = 6283.88, 2020-03-23 = 3649.74,
  2020-12-31 = 7440.28.
- **Tests.** `pytest reality_engine/tests/test_index_history.py` (5 tests:
  hand-computed derived-TRI arithmetic, splice chaining/continuity,
  assembly labels, overlap flagging, payload parsing) — all pass, no
  network or live store.

## Rebuild

```
python -m reality_engine.research.index_history            # fetch + build + validate
python -m reality_engine.research.index_history --skip-fetch  # reuse raw/*.json
```

Defaults read the live store via `reality_engine.db.readonly.connect_ro`
(`--db` / `REALITY_ENGINE_DB_PATH` override) and the snapshot at
`D:/RealityEngine/rebuild_2026-12/truth_2026-12-11.duckdb` (`--snapshot`).
Writes only under `--out-dir` (default `D:/RealityEngine/w3/indices/`).

## Caveats

- NIFTY back-history is the official current-name restated series: it
  embeds methodology/constituent changes as published. It is the same
  series the engine already uses from 2019 (overlap is exact).
- BSE TRI is derived, not official: the 0.8 yield scale is calibrated,
  with measured annual error vs official NSE TRI of at most ~0.4% in
  `fetch_index_tri.py --check`. BSE levels will differ slightly from any
  future official BSE TRI.
- BSE 250 SmallCap before 2017-12-01 is a stated NSE proxy (above), not
  BSE data. The held CNX Smallcap price (2012-02-21..2015-11-06) could
  proxy 2012-2015 only, and in price (not TRI) terms, so the TRI proxy
  was preferred for a continuous 2010 start.
- `date` is a calendar date with trading-day rows only; >5-day calendar
  gaps listed above are holidays or the held BSE November 2026 gap.
