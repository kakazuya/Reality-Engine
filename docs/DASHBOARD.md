# Dashboard (T-262): start here

A local page on this PC only — `127.0.0.1`, no paid server, no public address,
not installed as autostart.

**Stack:** plain Python (`http.server`, server-rendered HTML/CSS, a little
JavaScript for the index filter) because it needs no new packages, uses little
memory (~40 MB measured), and lets the tables stay dense at both 1366 and
1920 px. Streamlit would have added a heavier runtime and rerun model for no
gain here. The backend is separate typed functions (`reality_engine/dashboard/`),
so agents can call the data without a browser.

## Start and stop

From the repo root of this worktree (`C:/Users/user1/Downloads/IDM-worktrees/dashboard`):

```
python -m reality_engine.dashboard.server --port 8765
```

Open http://127.0.0.1:8765/ — Market is the first tab; `?tab=leads` and
`?tab=record` open the others. Stop with Ctrl+C in that window.
Options: `--db PATH` (store to read), `--drop-dir PATH` (broker drop folder).
Data is cached 10 minutes in memory; restart to force a fresh read.
First load computes the snapshot (~2-3 s on this PC); later loads are ~0.5 s.

## Where each figure comes from

All stores opened read-only (`reality_engine.db.readonly.connect_ro`), bounded
queries, opened from `equity_intelligence.db` (resolved by `--db`,
`$DASHBOARD_DB`, the repo data folder, then the main checkout next to
`IDM-worktrees/` — a fresh worktree carries no data files).

| Block | Source table | As of (checked 23 Dec 2026) |
|---|---|---|
| NSE indexes | `mkt_nse_index_daily` | 2026-12-22 |
| BSE indexes | `mkt_bse_index_daily` | 2026-12-22 |
| FII/DII cash, net ₹ crore/day | `mkt_fii_dii_cash` (Moneycontrol as fed) | 2026-12-22 |
| Market breadth (up/down/flat counts) | `mkt_nse_full_daily` (NSE series EQ, BE) close vs previous close | 2026-12-22 |
| NSE delivery share | `mkt_nse_full_daily` (series EQ, BE) deliverable ÷ traded quantity, share-weighted over all scrips | 2026-12-22 |
| BSE delivery share | `mkt_bse_delivery_daily` deliverable ÷ traded quantity, all scrips, share-weighted | 2026-12-22 |

- `daily_price_delivery` stopped on 23 Oct 2026; breadth and NSE delivery now
  read `mkt_nse_full_daily` (same rows and units on the common days; the old
  table is an incomplete subset earlier in 2026). A test checks both tables
  agree on 5 common days.
- Both delivery shares are the same measure (delivered quantity ÷ traded
  quantity × 100, summed over shares). BSE reads 63-69% and NSE 34-40%: the
  BSE universe has 5,102 scrips with many small high-delivery scrips, so the
  two are labelled by exchange and not comparable as one market number.
- Each index is measured against **its own** last 3 months and 1 year: change,
  position in the window range (0% = low, 100% = high), distance from the
  window high. Trend (3m): ▲ up ≥ +2%, ▼ down ≤ −2%, ■ flat between. A window
  needs a base close within 10 days of its target date; an index restarted
  after a hole (e.g. `BDISB`, `ICBLOT`) shows `—` / short history rather than
  a multi-month figure under a 3-month label.
- Indexes are ordered by use, not alphabet: Main indexes (Nifty 50, Sensex,
  Nifty 500, NIFTY Midcap 100, NIFTY Smallcap 100, India VIX), then sector
  indexes sorted by 3-month change (highest first), then Other indexes folded
  (`<details>`), then Bonds and strategy indexes folded last
  (`market.group_indexes`).
- Amounts in rupees put the minus sign first: `-₹2,534.3 cr`, never
  `₹-2,534.3 cr`.
- Indexes whose feed stopped long ago (72 of 393 held) are folded at the page foot, listed separately
  with their last fed close and date — never as today's figure. Indexes with
  too little history show `—` for that window.
- The fed breadth table (`nse_index_breadth`) has all-zero advance/decline
  counts, so breadth is derived from daily prices and labelled derived.
- **Live prices during market hours are not connected yet** — the page says so
  in a marked place and shows the last fed close with its date. Nothing live
  is invented.

## Tabs

- **Market** — complete as above, with NSE/BSE filter and index search.
- **Leads** — deliberately empty: no tested selection exists yet, so no
  companies are shown. The layout (company, call, expected margin,
  probability, valuation with assumptions, facts one click further) and the
  list of what is still missing are on the tab.
- **Our record** — deliberately empty of results for the same reason; shows
  what real calls will fill, plus the first ingredient: broker files dropped
  (next section).

## Holdings by file drop

Private folder outside the repo: `D:/RealityEngine/private_dashboard/drop`
(created empty). Drop Zerodha and Angel One exports there — holdings,
profit-and-loss, orders (CSV or XLSX) — daily or weekly. Readers
(`reality_engine/dashboard/holdings.py`) map columns tolerantly by synonym
(Instrument/Scrip…, Qty…, Avg cost…, LTP…) and classify the file kind;
unrecognised files report `file not recognised, columns found: ...` and
nothing else. Amounts never go to a log, the repo, a report or a model:
summaries carry only file name, kind and row count. Row-level reads stay in
local memory on this PC.

## For agents (no browser)

```
from reality_engine.dashboard.market import get_market_snapshot, get_index_summary, get_fii_dii, get_breadth, get_delivery_share
from reality_engine.dashboard.holdings import scan_drop_folder  # counts only
```

Each figure carries its source table and as-of date; blocks older than the
freshest index feed carry `behind_since`. JSON: `GET /api/market.json`.

## Checks

- Tests: `python -m pytest reality_engine/tests/test_dashboard.py -q`
  (invented fixture store and invented broker files only).
- 30-figure recompute covering every Market block (index close, day, 3m, 1y,
  3m/1y range, FII/DII, NSE and BSE delivery, breadth), separate SQL straight
  from the source tables: `python -m reality_engine.dashboard.recheck_market`
  (seed 20261223; report in
  `D:/RealityEngine/reports/dashboard_20261223/recheck_30_figures_v2.txt`).
- Screenshots of all three tabs at 1366 and 1920 px, plus that report, in
  `D:/RealityEngine/reports/dashboard_20261223/` (old set `*.png`, new set
  `*_v2.png` beside them).

Number formats (Indian commas, lakh and crore, real minus sign, arrow words) live in one place: `reality_engine/dashboard/format_in.py`.
