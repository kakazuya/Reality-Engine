# Strategy clean-room recomputation (T-293)

Clean-room reimplementation of locked candidate v1 ("W3-0115" in the
ledger): `reality_engine/research/strategy_cleanroom.py`, built only
from the written brief in
`D:/RealityEngine/objective/briefs/T-293_cleanroom.md`, `tasks/OBJECTIVE.md`
§2, `tasks/FRAMEWORK.md` §§2–3, the money/universe/tax/engine-v2/engine-v3
sections of `docs/research/FACTOR_LOOP.md`, and the data (snapshot
`px_daily`/`index_tri`/`tax_rules`, panel parquet, insider-feature
parquet). The forbidden engine/checker files were not opened, read,
grepped, diffed or imported. The real ledger and live stores were not
written; the snapshot is opened read-only.

Round 2 fixes two conventions in words (no code was read for them):
**(A) NO LEVERAGE** — a buy executes only for the value cash on hand
can pay including its fee; cash never goes negative; each day all
sells (proceeds net of fee and of the tax charged by that sale)
settle before any buy; if cash is short the day's planned buys are
scaled down pro rata (same factor for all names) and a scaled-away
remainder carries unfilled like any other unfilled quantity.
**(B) TAX BASIS** — realised gain = quantity × (sell price − buy
price); fees are neither added to cost basis nor deducted from
proceeds. (A) and (B) are now the primary reading; the round-1
literal run (no cash constraint, gross-of-fees tax) is kept as a
secondary row below.

Run:

```powershell
$env:PYTHONPATH='.'
python -m reality_engine.research.strategy_cleanroom run `
  --snapshot <truth_2026-12-08.duckdb> --panel <forward_panel.parquet> `
  --features <insider_features_truth_2026-12-08.parquet> --out result.json
```

Tests (hand-computed two-stock staged book incl. pro-rata cash
scaling, FY tax refund, ADV20):

```powershell
python -m pytest -q reality_engine/tests/test_strategy_cleanroom.py
```

## Primary result (rules A + B)

Capital Rs 1 crore, top-20 equal weight by `buy_to_prior_holding_3m`,
daily NIFTY 500/200-day gate, staged fills at 2% of previous-session
traded value over at most 10 sessions, 0.15% a side, FIFO FY tax
gross of fees, cash-limited pro-rata buys, cash never negative
(observed minimum Rs 0).

| Window | CAGR | Sharpe | Max DD | Final NAV (Rs) |
|---|---|---|---|---|
| Learn 2021–2023 | +38.3394% | 2.0470 | −14.2457% | 2,64,33,980 |
| Check 2024–2025 | +18.2388% | 1.0961 | −12.1128% | 3,69,47,314 |
| Prove 2021–2025 | +29.8956% | 1.6688 | −14.2457% | 3,69,47,314 |

Costs Rs 18,25,218.84; tax Rs 59,08,308.68; orders 1,710 (935 buys,
775 sells); executed slices 4,195; dropped buys 536
(Rs 4,97,81,340 of buy value dropped); forced sells 5. All five
indices beaten in all three windows: `passes_all_five=True`.

## Secondary row: round-1 literal reading (no cash constraint)

Prove CAGR +32.3810%, Sharpe 1.7125, max DD −15.3690%, final NAV
Rs 4,06,17,322; costs Rs 20,17,629.43; tax Rs 66,73,280.08;
orders 1,717; slices 2,653; dropped buys 4; forced sells 6;
cash minimum −Rs 41,72,330. Learn +42.3228%/2.0998/−15.3690%,
check +18.8126%/1.1030/−12.1675%. This is the run the brief's
literal text produces when staged buys are allowed to overdraw.

## Comparison with the engine ledger row (W3-0115, prove)

Engine row: CAGR +30.2338%, Sharpe 1.6977, max DD −14.2258%,
costs Rs 18,82,123.62, tax Rs 57,59,907.81, 1,663 orders,
222 dropped buys (Rs 76,96,483 dropped), 3 forced sells,
3,999 trades, 1,239 return observations, final NAV
Rs 3,76,98,275 (1,240 sessions; my session and return counts match).

| Metric (prove) | Primary (A+B) | Engine | Difference | Tolerance | Breach? |
|---|---|---|---|---|---|
| CAGR | +29.8956% | +30.2338% | −0.3382 pp | 0.05 pp | yes |
| Sharpe | 1.6688 | 1.6977 | −0.0289 | 0.005 | yes |
| Max DD | −14.2457% | −14.2258% | −0.0199 pp (deeper) | 0.05 pp | **no** |
| Costs (Rs) | 18,25,219 | 18,82,124 | −56,905 | 100 | yes |
| Tax (Rs) | 59,08,309 | 57,59,908 | +148,401 | 100 | yes |
| Orders | 1,710 | 1,663 | +47 | — | — |
| Dropped buys | 536 (Rs 4.98 cr) | 222 (Rs 0.77 cr) | +314 | — | — |
| Slices/trades | 4,195 | 3,999 | +196 | — | — |

(Round-1 literal diffs were CAGR +2.1472 pp, Sharpe +0.0148,
DD −1.1432 pp, costs +Rs 1,35,506, tax +Rs 9,13,372.)

## Decisions where the rules were ambiguous

Primary = rules (A)+(B) plus the most literal reading elsewhere.
Variant effects are prove-window changes from the primary, measured
by flipping one decision at a time.

1. **Price series.** The snapshot has no total-return open column.
   Primary: execution at `tr_open = adj_open × cum_div_factor`,
   valuation at `tr_close` (both from `px_daily`); verified
   `adj_close = close × cum_price_factor` and
   `tr_close = adj_close × cum_div_factor` hold on every row.
   Variant `adj`: CAGR −0.653 pp, Sharpe −0.030, tax −Rs 2.00 lakh
   vs primary — moves tax toward the engine, everything else away.
2. **ADV20 (own computation).** Primary: last 20 *valid* sessions of
   the name (value_inr finite and > 0) up to and including the signal
   date, mean over the valid count, at least 15 valid sessions,
   threshold Rs 50 lakh. Variants divide-by-20 and
   last-20-market-sessions give identical selections (every selected
   name has 20 valid sessions in the window).
3. **Raw price test.** `px_daily.close` on the exact signal date
   ≥ Rs 10; a name with no px row that date is ineligible.
4. **Ranking ties.** Feature descending, tie-break `entity_id`
   ascending. No material ties occurred.
5. **First signal and window edges.** Primary includes the
   2020-12-31 month-end signal because its trades execute on the
   first January 2021 session; the path starts 2021-01-01 with
   Rs 1 crore cash. Variant first-signal-in-window: CAGR −0.075 pp,
   Sharpe +0.021, orders −30. No fills after 2025-12-31; no final
   liquidation; final NAV is cash plus holdings at the last session.
6. **Targets.** Equal weight = NAV at the signal close ÷ number
   selected, per-name cap 10% × ADV20 at the signal; capped-off
   money stays in cash and is not redistributed. Gate re-entry
   keeps 1/N of the *stored* list; variant renormalise-over-
   survivors is identical (stored names always still passed).
7. **Order quantity.** Primary: quantity fixed from the event-close
   price; the remaining *quantity* carries between sessions.
   Variants: size at first exec open (CAGR +1.095 pp, Sharpe +0.050,
   tax +Rs 1.56 lakh, orders 2,447 — overshoots CAGR/tax);
   remaining-value orders (CAGR −0.047 pp, slices 4,938,
   orders 2,439).
8. **Cash funding — RESOLVED BY RULE (A).** No leverage: planned buy
   fills for a session are participation-capped first; after that
   session's sells settle (net of fee and sale tax), if cash cannot
   pay the planned buys including fees, every planned buy is scaled
   by the one pro-rata factor `cash / planned-cost`, remainders
   carry unfilled and the session counts. Cash never goes negative
   (observed minimum Rs 0; final cash Rs 10,583). The round-1
   literal reading (buys fill regardless of cash) is the secondary
   row above: +2.4856 pp CAGR and +Rs 58,005 costs vs the primary.
   Measured variants under (A): sequential (greedy entity-order)
   cash allocation (see Attribution), opening-cash-only funding
   (round 1: far too strict), mixed fill order (see Attribution).
9. **Session counting.** Primary: an order's session count advances
   every market session (1,240 sessions, matching the ledger).
   Variant counting only sessions where the name has a px row:
   identical money results; forced-sell count 3 vs 5.
10. **Order replacement.** A new desired portfolio (monthly signal
    or gate flip) recomputes each name's delta against current
    holdings. Same-side pending orders are resized with session
    count and forced state carried over; opposite-side orders are
    cancelled and replaced; zero delta cancels. A gate-off decision
    cancels pending buys and sells what is held; monthly signals
    while the gate is off only update the stored target list.
11. **Gate.** Trailing 200-session mean of `index_tri.tri` for
    NIFTY 500 including the decision close; full window required,
    gate on until then; one close below ⇒ sell at next session
    open, one close at/above ⇒ re-enter at next open. Variant
    counting SMA windows only from 2020-09-01: identical flips
    (no flip differs in 2021 H1; trailing windows coincide after).
12. **Participation cap.** Per session at most
    2% × the name's previous-session `value_inr` (its own previous
    px row), valued at that session's exec price. After 10 sessions
    unfilled buys are dropped; unfilled sells are forced out
    unlimited at the next session's open.
13. **Missing prices.** NAV carries the last `tr_close` for held
    names with no row that session. Two held names never trade
    again (INE939D after 2021-04-09, INE974H after 2021-05-17);
    primary carries them at their last price and their sell orders
    can never fill. Variant valuing missing-price holdings at 0
    (round-1 measurement): Sharpe −0.147 — the engine Sharpe is
    near the carry-last-price reading, so primary stands.
14. **Fractions.** Fractional shares throughout; no lot rounding.
15. **Costs and tax timing.** Cost 0.15% per slice deducted from
    cash at the slice. Under rule (A) sells settle before buys, so
    each sale's tax is deducted at that sale before any buy is
    sized. Variant deducting the session's tax after all fills:
    CAGR +0.014 pp, tax +Rs 3,541 vs primary — and it breaks
    never-negative cash intraday, so it is not rule (A).
16. **Tax basis — RESOLVED BY RULE (B).** Realised gain =
    qty × (sell exec price − lot buy exec price), gross of fees:
    buy fees are not added to lot cost and sell fees are not
    deducted from proceeds (fees still reduce cash). The round-1
    alternative (fees in basis, both sides) lowered tax by
    Rs 2.63 lakh under sequential cash allocation; under the
    primary it is superseded by rule (B) and not used.
17. **Holding period.** Long-term iff `(sale − buy).days > 365`.
    Variant ≥365: identical (no sale lands exactly on day 365).
18. **Tax pooling.** Fragments pool per fiscal year (1 Apr–31 Mar)
    by bucket × rate regime in force on the sale date
    (`tax_rules`): losses net inside their bucket first, a loss
    pool offsets the latest other-regime gain pools first, excess
    short-term loss then offsets long-term gains of the same FY
    before the exemption, long-term losses never offset
    short-term gains, and the long-term exemption is the largest
    cap in force that FY consumed chronologically. No cess.
19. **Metrics.** Years = `(end − start).days / 365.25` (prove:
    1,825/365.25 = 4.9966, matching the ledger); CAGR from the last
    NAV/tri value before the window; daily returns between
    successive observations *inside* the window (boundary return
    excluded; prove n=1,239 matches the ledger); Sharpe =
    mean/std (ddof=1) × √252, rf 0; max drawdown including the
    pre-window baseline point. An index is beaten only with higher
    CAGR, higher Sharpe and no deeper drawdown in learn, check
    and prove.
20. **Order/trade counting.** One order per (name, side, creation);
    same-side resizes are not new orders; one executed slice = one
    session fill of an order. Primary: 1,710 orders, 4,195 slices.
    Sequential cash allocation: 1,711 orders, 2,547 slices (cash-
    starved buys record no slice on zero-fill days). Value-basis
    orders: 2,439 orders, 4,938 slices. Engine: 1,663 orders,
    3,999 trades. Pro-rata scaling brings the slice count closest
    to the engine's trade count; the exact counting convention
    (what counts as an order on resize, whether zero-fill attempts
    count as trades) is still not written down.

## Attribution: what remains, and the measured effect of each remaining ambiguity

Residual is primary (A+B) minus engine. Each variant flips one
remaining ambiguity from the primary; effects are the variant's
change from the primary.

| Residual (primary − engine) | Value |
|---|---|
| CAGR | −0.3382 pp |
| Sharpe | −0.0289 |
| Max DD | −0.0199 pp (within tolerance) |
| Costs | −Rs 56,905 |
| Tax | +Rs 148,401 |
| Orders / dropped buys / slices | +47 / +314 / +196 vs 3,999 trades |

| Variant (one change from primary) | ΔCAGR (pp) | ΔSharpe | ΔDD (pp) | ΔCosts (Rs) | ΔTax (Rs) | Orders / slices / dropped |
|---|---|---|---|---|---|---|
| Sequential cash allocation (greedy entity order, sells first) | −0.108 | +0.001 | +0.105 | −7,418 | +21,124 | 1,711 / 2,547 / 141 |
| Mixed fill order (entity-sorted, sells+buys interleaved) | −0.627 | −0.027 | −0.173 | −41,351 | −153,394 | 1,708 / 2,597 / 151 |
| Value-basis orders | −0.047 | −0.003 | −0.018 | −7,216 | −16,287 | 2,439 / 4,938 / 540 |
| Exec-open quantity sizing | +1.095 | +0.050 | −0.022 | +45,074 | +155,867 | 2,447 / 4,717 / 495 |
| First signal in-window | −0.075 | +0.021 | +0.002 | −20,498 | −24,794 | 1,680 / 4,151 / 522 |
| Adjusted (non-TR) prices | −0.653 | −0.030 | −0.063 | −27,880 | −200,367 | 1,709 / 4,184 / 546 |
| Tax deducted end-of-day | +0.014 | −0.001 | +0.008 | +1,845 | +3,541 | 1,710 / 4,223 / 471 |
| Entity-row session counting | 0 | 0 | 0 | 0 | 0 | 1,710 / 4,195 / 536 |

Reading of the residuals:

- **Fill order within a session** matters most after cash: mixed
  (interleaved) fills nearly erase the tax residual (−Rs 4,993 vs
  engine) but deepen CAGR to −0.97 pp and DD to −0.19 pp; sells-
  first sequential allocation moves DD +0.105 pp (shallower than
  engine) with slices falling to 2,547. No fill order closes CAGR
  and tax together.
- **Pro-rata vs sequential cash allocation:** pro-rata (rule A as
  written) executes a scaled slice for every planned buy, so
  slices rise 2,547 → 4,195 (engine: 3,999) and dropped buys rise
  141 → 536; CAGR rises +0.108 pp vs sequential. The engine sits
  between the two on slices and dropped-buy count, but its dropped
  *value* (Rs 0.77 crore) is far below both (sequential
  Rs 4.97 crore, pro-rata Rs 4.98 crore): in the engine, dropped
  buys are mostly-filled orders stopped a few sessions short,
  whereas here cash-starved orders drop with large remainders.
  That convention (perhaps orders sized to cash at creation) is
  not in the written rules and is the largest unexplained
  execution residual.
- **Trade counting:** only pro-rata quantity orders land near the
  engine's 3,999 (4,195); sequential (2,547) and value-basis
  (4,938) bracket it. Order counts stay 1,680–1,711 in all
  quantity variants vs engine 1,663.
- **Exec-open sizing** is the only variant that raises CAGR past
  the engine (+0.76 pp vs engine) but overshoots tax (+Rs 3.04
  lakh) and orders (2,447); not adopted — primary keeps
  event-close sizing (decision 7).
- Tax residual (+Rs 148,401) is reduced by mixed fills (−Rs
  153,394 effect) or adjusted prices (−Rs 200,367) but both worsen
  CAGR/DD/Sharpe. Pooling is rule (B)-plus-framework as written;
  no tested pooling variant was run in round 2.

## Live window (T-296)

Two additions on top of the locked spec above; nothing in the
2021–2025 prove run changes (re-run after this change: learn
+38.3394%/2.0470/−14.2457%, check +18.2388%/1.0961/−12.1128%,
prove +29.8956%/1.6688/−14.2457%, costs Rs 18,25,218.84, orders
1,710 — identical to the primary row).

### Past window: `--window-start` / `--window-end`

```powershell
python -m reality_engine.research.strategy_cleanroom run `
  --snapshot <truth>.duckdb --panel <forward_panel.parquet> `
  --features <insider_features.parquet> `
  --window-start 2025-07-01 --window-end 2025-12-31 --out result.json
```

Same strategy, fresh book: Rs 1 crore cash on the first session of
the window. Signal rule: the last month-end signal **before** the
window trades on the first session (this is also how the 2021 run
starts); later in-window month-ends rebalance as usual. The daily
NIFTY 500 / 200-session gate uses the full index history, so the
gate state at the window start is whatever the full history says,
not reset to on. Staged fills, the 15-session ADV test, caps,
costs and tax are exactly as above, except the fiscal-year tax
pools start empty at the window start (a window inside a fiscal
year is taxed only on gains realised inside the window).

Output adds, for that one window: final NAV before liquidation;
after liquidating every holding at the last close with the 0.15%
fee only; and after liquidating with the fee **and the tax that
liquidation sale generates** under the window's fiscal-year
pools (gains gross of fees, FIFO lots; a net loss nets to ~Rs 0
and can refund tax already paid in the window, shown as a
negative liquidation tax). Two CAGRs are reported, labelled:
**CAGR since Rs 1 crore** (the original definition: base Rs 1
crore pre-window, final = before-liquidation NAV,
`years = (end − start).days / 365.25`) and **CAGR engine-style**
(base = NAV at the close of the first session of the window,
final = after-liquidation NAV including fee+tax,
`years = (last session − first session).days / 365.25`). Sharpe
and maximum drawdown are the same under both. The five indices
get both CAGRs too (engine-style: their first and last in-window
closes as base/final, years between those dates), and the
per-window verdict (`passes_all_five_window`) uses the
engine-style CAGR with the same beaten rule as decision 19.
Costs, tax, orders and dropped buys are as above; tax here is
the in-window realised tax (the liquidation tax is reported
separately, see above).

### Guarded live mode: `--window live`

```powershell
python -m reality_engine.research.strategy_cleanroom run `
  --snapshot <truth>.duckdb --panel <forward_panel.parquet> `
  --features <insider_features_truth_2026-12-08.parquet> `
  --window live --lock-file LOCK.json `
  [--live-looks D:/RealityEngine/objective/live_looks.jsonl] `
  --out result.json
```

Computes 2026-01-01 to the last data day loaded (the last price
session in the snapshot for panel names), and only if all of
these hold; any failure prints `refused: …` to stderr and exits 2,
before any data is loaded beyond hashing:

1. **Hashes.** The lock record's recorded SHA-256 of the snapshot,
   the panel and the features file equal the hashes of the files
   actually loaded. We hash all three files ourselves, streamed —
   **including the snapshot: the recorded-hash reuse shortcut
   (same path + size + mtime as recorded) is never taken**, so a
   changed snapshot cannot pass on stat alone. If the record also
   carries a path or a size for a file, those must match the file
   loaded (path compared by basename).
2. **Lock identity and seal.** The record has a non-empty
   `engine_signature` and a `lock_id` equal to the lock file stem
   (the filename without `.json`), and a valid `record_sha256`
   seal (absent or mismatched refuses). Exact definition:
   `record_sha256` is the SHA-256 hexdigest of the UTF-8 bytes of
   `json.dumps(payload, sort_keys=True, separators=(",", ":"),
   ensure_ascii=False, default=str)`, where payload is
   `{lock_id: record lock_id or lock_version, engine_signature,
   spec_sha256, snapshot_sha256 (from the nested snapshot dict,
   else None), panel_sha256 (likewise), extra_feature_sha256s:
   [each extra_features entry's sha256, in record order]}`.
   Plainly: the seal covers only these identity fields. Other
   fields (the spec itself, checker numbers, indices,
   `numbers_sha256`, `created_utc`) are **not** sealed — editing
   them does not break `record_sha256` (they are pinned by
   `numbers_sha256`/`spec_sha256` verification in the checker
   tool, not by this guard). The formula above is implemented
   exactly, with no alternative spellings, and is pinned by a
   test that seals the same real-shape record with
   `strategy_check.seal_record` (imported only inside that test)
   and asserts both seals are equal.
3. **One logged look.** The looks file (default
   `D:/RealityEngine/objective/live_looks.jsonl`) contains exactly
   one line with that exact `lock_id`, and every line is valid
   UTF-8 JSON with a string `lock_id`.

A real lock record (as written by `factor_loop lock` /
`strategy_check lock` + seal; flat `*_sha256` keys and nested
`files`/`hashes` containers are also accepted for the hashes):

```json
{"lock_id": "<file stem>", "engine_signature": "<non-empty>",
 "spec_sha256": "<64 hex>", "record_sha256": "<64 hex>",
 "snapshot": {"name": "...", "path": "...", "sha256": "<64 hex>",
              "size_bytes": 0},
 "panel": {"name": "...", "path": "...", "sha256": "<64 hex>",
           "size_bytes": 0},
 "extra_features": [{"name": "...", "path": "...",
                     "sha256": "<64 hex>", "size_bytes": 0}]}
```

Any window touching 2026 without `--window live` is refused
(exit 2), as is any window overlapping a blind period (2010-2015,
H1 2027; `blind_periods.py`, rule 7) — the cleanroom never takes a
blind look, so custom blind windows refuse outright, and `--window live`
loads prices only to 2026-12-31 (`LIVE_YEAR` end), so a live run can never
reach the 2027 blind period; blind looks in the
looks file never count toward the one live look. `--window live` cannot be combined with
`--window-start/--window-end`, and `--lock-file`/`--live-looks`
without `--window live` are refused. Past windows need no lock.
The snapshot is opened read-only; the lock and looks files are
only read, never written.

### Validation on 2025-07-01..2025-12-31 (no look needed)

| Metric | Clean-room | Engine fresh-book | Difference (ours − engine) |
|---|---|---|---|
| Final NAV after liquidation, fee+tax (Rs) | 97,26,540.72 | 97,24,104.05 | +2,436.67 |
| Final NAV before liquidation (Rs) | 97,09,367.25 | — | — |
| Final NAV after liquidation, fee only (Rs) | 96,94,848.27 | — | — |
| Liquidation tax (Rs) | −31,692.46 (full refund) | ≈0 net (loss) | — |
| CAGR engine-style | −4.6309% | −4.68% | +0.0491 pp |
| CAGR since Rs 1 crore | −5.7168% | — | — |
| Sharpe | −0.3080 | −0.285 | −0.0230 |
| Max drawdown | −11.4441% | −11.45% | +0.0059 pp |
| Costs (Rs) | 64,483.50 | 79,083.21 | −14,599.71 |
| Tax in-window / net incl. liquidation (Rs) | 31,692.46 / 0.00 | ≈0 | — |
| Orders | 150 | 150 | 0 |
| Dropped buys | 21 | 21 | 0 |

With the engine-style CAGR definition (first-session-close base
Rs 99,60,374.07, after-liquidation final including fee+tax,
183/365.25 years) the CAGR gap closes from −1.0368 pp (old
definition) to +0.0491 pp, and the final NAV lands Rs 2,436.67
(+0.025%) from the engine's. The liquidation sale nets a loss:
it refunds the Rs 31,692.46 of in-window tax, so net tax
including liquidation is Rs 0.00, matching the engine's ≈Rs 0.

Remaining differences, attributed to the known sizing-to-cash
residual described under Attribution above: orders, dropped
buys, maximum drawdown and engine-style CAGR match (CAGR within
0.05 pp); costs are Rs 14,599.71 lower here because under rule
(A) this tool scales the day's planned buys pro rata when cash
is short, executing less buy value (hence fewer slice fees)
than an engine that sizes orders to cash at creation, and the
Sharpe gap (−0.0230, similar to the prove-window −0.029) is the
same residual's path effect. That attribution is by consistency
with the T-293 measurements, not proof; no other difference is
left unexplained on this window.

## Verification

- `test_strategy_cleanroom.py`: 18 tests pass — the 6 original
  hand-computed tests (staged buy/sell with hand-computed NAV,
  costs and ST tax; pro-rata cash scaling; buy dropped at the
  session cap; FY tax netting with refund and LT exemption;
  365/366-day boundary; ADV20 valid-count mean) plus, for T-296:
  pre-window-then-in-window signal dates by hand; a two-stock
  window-start run by hand (pre-window signal trades session 1,
  Rs 1 crore start, hand-computed orders/costs/final NAV before
  and after liquidation, engine-style CAGR from the hand-computed
  first-session base); terminal liquidation tax by hand (gain
  taxed at 20% ST, loss refunding tax already paid, window book
  untouched); each live-guard refusal (snapshot/panel/features
  hash mismatch or missing, empty/missing signature,
  `record_sha256` seal tampered/absent/wrong (including a deleted
  `spec_sha256` changing the sealed payload), and the seal pinned
  equal to `strategy_check.seal_record` on a real-shape record,
  lock_id ≠ file stem, looks file with zero/two
  matching lines, invalid JSON, missing/non-string lock_id,
  invalid UTF-8, empty file); the 2026-without-live refusal at
  API and CLI (exit 2); live-without-lock and bad-lock CLI
  refusals (exit 2). The default prove run is unchanged after
  the T-296 follow-ups (same numbers as the primary row above).
- Real-data run reproduces the ledger's session count (1,240) and
  return count (1,239); cash minimum is Rs 0 under rule (A).
- Snapshot opened read-only; no ledger, lock or live-store writes.
