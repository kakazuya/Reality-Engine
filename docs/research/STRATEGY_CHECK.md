# Independent strategy checker and lock record (T-278)

`reality_engine/research/strategy_check.py` recomputes a locked
TrialSpec-format strategy from raw inputs with its own day-loop and writes
the lock record that must exist before the one blind 2026 run. It imports
nothing from the trial engine (`factor_loop`), `forward_backtest` or
`strategy_runner` (an AST test enforces this): the point is a second code
path that lands on the same numbers. The semantics it reproduces are those
documented in `docs/research/FACTOR_LOOP.md`; the ones that bite are listed
under "Semantics reproduced" below. Read-only throughout: it never writes
the ledger, the engine cache, or any live store. The snapshot is queried
directly (no cache file), so a demo run takes minutes, not seconds.

**Role.** This tool is the lock/verify tool of record: it recomputes the
locked spec, writes the lock record, and verifies it. Its imports are
clean, but its staged-fill, tax and gate code follows conventions shared
with the engine (see "Conventions shared with the engine" below), so a
shared mistake could certify identically — the T-278 check failed this
tool on exactly that ground. Independence is therefore supplied
separately by the clean-room check (T-293), not by this module alone.

## Run it

```powershell
$env:PYTHONPATH = '.'
python -m reality_engine.research.strategy_check check SPEC.json `
  --snapshot D:/.../truth_2026-12-08.duckdb `
  --panel D:/RealityEngine/t260_v5/forward_panel.parquet `
  --extra-feature extra.parquet `        # optional, repeatable
  [--expect EXPECT.json] [--out RESULT.json]
```

Without `--out` the full JSON result goes to stdout (spec, windows,
indices, verdict legs, both NAV paths). With `--out` the JSON goes to the
file and a one-line summary to stdout.

`check` exit codes: `0` ok (and `EXPECT: PASS` when `--expect` is given),
`1` expect comparison failed, `2` refused spec or unreadable input (the
reason is printed on stderr). A refused spec recomputes nothing.

## Supported spec subset — everything else is refused

Input is one TrialSpec-format JSON object. Supported:

- exactly one score `(column, sign, weight)`; percentile rank per signal
  date on the full panel, signed weight folded in, ties by entity_id;
- `n_stocks` 15–30, `weighting="equal"` — each chosen name targets
  `open_nav / n_stocks` (not `1/len(chosen)`), capped at `0.10 * ADV20`;
- monthly rebalance: signal on the panel date, trade at the next trading
  session's open (TR open, falling back to TR close);
- `filters` (restrict the ranked pool after ranking) and `vetoes`
  (pass-rules: a name failing a veto rule is dropped at selection, slots
  backfill);
- universe tests: ADV20 ≥ Rs 50 lakh backed by ≥ 15 valid sessions, raw
  price ≥ Rs 10 at the signal date (repeated at the prior close for daily
  re-entry);
- optional daily `index_gate` `{index, sma_days, mode, confirm_days}`
  with `mode` `all_cash` or `half`;
- optional staged `execution {participation, max_sessions}`;
- `phase` learn/check/prove (all run the one 2021–2025 path and slice it).

Refused with a clear error (never silently ignored): unknown spec keys,
multiple score columns, `inv_vol`, rank buffer, `cash_rule` regime or
drawdown and any non-default regime/brake tuning, stop rules,
`breadth_gate`, `dd_brake_daily`, `vol_target`, `sector_cap`,
`tax_aware_hold`, `extended_warmup=True`, phase live/stress, a set
`lock_id`, malformed gate/execution/filter rules, and future-outcome
columns (`ret_ex_*`, `known_*`, `fwd_1y_*`, `realised_*`, `excess_*`,
`surprise_*`, any other `fwd_*` outside the estimate allowlist) as score,
filter, veto or extra feature.

## Semantics reproduced

- **Capital and costs.** Rs 1 crore, long-only cash, cash earns 0%. Cost
  0.15% a side on traded value. Each position ≤ `0.10 * ADV20`.
- **ADV.** Mean of the last 20 valid `value_inr` sessions over the
  entity's own rows (value exists from 5 valid sessions in the deque);
  the universe test additionally requires ≥ 15 valid sessions and the
  cell exists only on days the entity traded. ADV is read at the exact
  signal-date cell; raw price is read at the last market day on/before
  the signal (the engine's two different lookups, kept deliberately).
- **Extra features** join point-in-time: latest row with `known_at`
  (else `date`) on/before the signal date, numeric columns only. A
  value column that collides with a panel column is suffixed by the
  join (as in the engine), so a spec naming the plain column fails with
  a missing-column error rather than silently reading either source.
- **Index gate.** Index TRI forward-filled onto market sessions from
  2020-09-01 (legacy warm-up: a 200-day gate has no signal until about
  June 2021). Off after `confirm_days` consecutive closes below the
  trailing mean (full window required), on again after that many at or
  above. Evaluated at the close, traded at the next open pro rata into
  the most recent month-end target weights (stored pre-fold), re-checked
  at the prior close for ADV ≥ Rs 50 lakh (15 sessions) and price ≥ Rs 10.
  Landing on a monthly rebalance day folds into that rebalance instead
  of trading twice; the folded scale applies even when unchanged.
- **Staged execution.** Every trade becomes a pending order sliced at
  each session's open, capped by `participation ×` the **previous**
  session's traded value (previous ADV20 as fallback). Unfilled buys are
  dropped after `max_sessions`, sells force-sold at that session's open.
  Later decisions resize a pending order on the same side (session count
  carries over); opposite-side replacement cancels. Final liquidation
  at the last close is not staged.
- **Tax.** FIFO lots, short/long split at 365 days. Each fragment is
  taxed at the rate in force on its own sale date — snapshot `tax_rules`
  (`stcg_rate`, `ltcg_rate`, `ltcg_exemption_inr` when all three cover
  the date; cess rows ignored), else the fallback schedule (15%/10%/
  Rs 1,00,000 before 2024-07-23, 20%/12.5%/Rs 1,25,000 from 2024-07-23).
  Fragments pool per FY by bucket and rate regime and the FY total is
  re-totalled on every sale: losses net within bucket first (latest
  gain pools first), excess short-term loss then offsets long-term gains
  in the same FY before the exemption, long-term loss never offsets
  short-term gains, exemption consumed chronologically up to the
  largest cap seen in the FY.
- **Windows and verdict.** Learn 2021–2023, check 2024–2025, prove
  2021–2025, each sliced from the one path (CAGR over calendar days/
  365.25 between slice endpoints, annual Sharpe rf=0 daily, max
  drawdown). Indices come from `index_tri.tri` unadjusted; an index is
  beaten in a window only if strategy CAGR and Sharpe are higher and
  drawdown no deeper, and overall only if beaten in all three windows.

## Conventions shared with the engine

The following conventions are reproduced from the engine because they
define the locked semantics this tool certifies. They were **not
independently derived** in this module; they are validated by the
clean-room check (T-293), which derives its day-loop separately:

- A staged **buy session is consumed even when the slice scales to
  Rs 0**: buy slices increment their session count before the
  cash-scaling/fill check, so a slice scaled to zero (cash shortage, or
  principal ≤ Rs 1) still counts toward `max_sessions`, and the order
  can drop on that consumed session.
- When the **previous session's traded value and ADV20 are both
  missing**, the staged slice cap is `None` and the order's remainder
  trades **uncapped** that session.
- The index gate is **ON during index warm-up**: before the first full
  SMA window (counted from 2020-09-01) the gate state stays on.
- **Pending sells at book end** exit through the unstaged final
  liquidation: unfilled sell orders are recorded completed at closure
  without further slices, and the remaining holdings are sold unstaged
  at the last close.
- The ADV universe test requires a minimum of **15 valid sessions**
  (the ADV value itself exists from 5 valid sessions in the deque, but
  a name is tradable only backed by at least 15).

## `--expect` comparison

EXPECT.json may be our own result shape (nested `windows`), a flat
object, or one ledger row. Flat keys: `prove_cagr`, `prove_sharpe`,
`prove_max_dd` (likewise `learn_*`/`check_*`), `costs_inr` (or `costs`),
`taxes_inr` (or `tax_inr`/`tax`), `trades`, `orders`,
`dropped_buy_orders`, `forced_sell_orders`, `days_in_cash`; ledger keys
`strategy_cagr`, `raw_sharpe_ann`, `max_strategy_dd` (a positive depth,
compared sign-flipped) also map to prove. Percent strings (`"+30.3%"`)
and percent-point numbers > 1.5 for CAGR/drawdown are read as percents.
Tolerances: CAGR and drawdown 0.05 pt (0.0005 as a fraction), Sharpe
0.005, costs and tax Rs 10, counts exact. Unrecognised EXPECT keys are
listed under `unmapped_expected_keys` (a warning, not a failure). The
comparison is embedded in the result as `expect_comparison` and the CLI
exits 1 on `FAIL`.

## Lock record

```powershell
python -m reality_engine.research.strategy_check lock SPEC.json `
  --version v1 --out D:/RealityEngine/w3/locks/ `
  --snapshot SNAP.duckdb --panel PANEL.parquet `
  [--extra-feature EXTRA.parquet ...]
python -m reality_engine.research.strategy_check verify LOCKS/v1.json
python -m reality_engine.research.strategy_check verify LOCKS/v1.json --recompute
```

`lock` runs the recomputation and writes `<version>.json` under `--out`
(or the `--out` path itself when it ends in `.json`) containing: the
canonical spec and its sha256 (`spec_sha256`, over the canonical JSON of
the parsed spec), snapshot name/path/size/sha256, panel path/size/
sha256, each extra feature's path/size/sha256, the git commit (and
worktree-dirty flag) of the running code, the UTC time, and the
checker's recomputed learn/check/prove numbers (after- and pre-tax),
costs, tax, trades, cash days, staged-execution counts, verdict legs
and per-index prove numbers. The record also carries the five indices'
metrics for every window (`indices`) and `numbers_sha256`, the sha256
of the canonical JSON of the `checker` block together with those
five-index metrics. Paths are stored resolved-absolute, so
`verify` works from any directory on the locking machine.

`verify` recomputes every file hash and size, the spec hash from the
stored spec, and `numbers_sha256`; it prints each check and exits 1 if
anything changed or is missing, including a hand-edited recorded
number. `verify --recompute` additionally re-runs the whole check from
the stored spec and input paths and fails if any recomputed number
differs from the recorded one — even when an edit also repaired
`numbers_sha256` to match. Without `--recompute` the numbers are pinned
by their hash rather than re-derived. A lock written before
`numbers_sha256` existed fails verification (missing numbers hash) and
must be re-locked.

## Live window (T-295)

```powershell
python -m reality_engine.research.strategy_check check SPEC.json `
  --snapshot SNAP.duckdb --panel PANEL.parquet `
  [--extra-feature EXTRA.parquet ...] `
  --window live --lock-file LOCK.json [--live-looks LOOKS.jsonl] `
  [--expect EXPECT.json] [--out RESULT.json]
python -m reality_engine.research.strategy_check check SPEC.json `
  --snapshot SNAP.duckdb --panel PANEL.parquet `
  [--extra-feature EXTRA.parquet ...] `
  --window-start 2025-07-01 --window-end 2025-12-31 [--out RESULT.json]
```

`--window live` recomputes the 2026 window (2026-01-01 to the last day of
data in the loaded snapshot) for the locked spec, after the engine's one
blind look. It runs under exactly the same book rules as the 2021-2025
path (costs, tax, universe, staged execution, daily index gate), starting
with Rs 1 crore cash on the first session of the window. Signals are the
panel dates **inside** the window: the book sits in cash until the first
in-window panel date trades at the next session (for the live panel that
is the first panel date on/after 2026-01-01). The daily index gate still
uses the full index history, so the 200-session mean is available from
earlier data, and ADV histories likewise include pre-window sessions.
The result carries one window (`live`): after- and pre-tax CAGR on the
window length, Sharpe, max drawdown, the strategy's total return
(`total_return`, `total_return_pre_tax`) and the five indices'
same-window numbers (each with `total_return`) and per-index beaten
verdicts for that single window, plus costs, tax, trades, cash days and
the staged-execution counts for the window.

Guards — the tool refuses with exit 2 and recomputes nothing unless all
hold: `--window live` requires `--lock-file`; the lock record verifies
(spec hash, input file hashes/sizes, numbers hash — the same checks as
`verify`); it carries an `engine_signature`; the spec on the command line
matches the locked spec; and the live-look log
(`D:/RealityEngine/objective/live_looks.jsonl`, overridable with
`--live-looks` for tests) already contains **exactly one** entry for the
lock's `lock_id`. This tool never authorises or logs a look: the engine's
blind run must have happened first, and a second logged look also refuses
(it would mean the lock was already used).

`--window-start/--window-end` entirely before 2026-01-01 runs a
fresh-cash research window with no lock (labelled `custom`). A window
touching 2026 without `--window live` is refused, as are `--window live`
combined with `--window-start/--window-end` and a lone start or end date.

**Engine comparison limit (read before the blind run).** The engine
exposes no custom window through `run_trial`; its internal
`_run_book(window_override=...)` can start a fresh book mid-path, but it
maps the last pre-window panel signal onto the first window session
(the legacy prove-path mapping), whereas this tool's windowed mode uses
only in-window signals, per the T-295 brief. The two therefore differ on
the first trade of any window whose preceding month-end exists in the
panel — for 2026 that is the 2025-12-31 signal (engine: first 2026
session; this tool: the first in-window panel date). Nothing was added
to the engine for this ticket. The orchestrator must confirm which
first-signal rule the blind 2026 run uses before locking; the direct
engine-vs-checker comparison for 2026 happens at that look.

Validation on a past window (no 2026 data touched), staged W3-0077 spec
(first entry of `phase07_h.json` plus `execution {"participation": 0.02,
"max_sessions": 10}`), window 2025-07-01..2025-12-31 from fresh cash:
total return −3.28%, CAGR −6.44%, Sharpe −0.466, maxDD −11.52%, costs
Rs 71,920.66, tax ≈ Rs 0, 262 trades (126 orders, 34 dropped buys),
23 cash days, gate off 0 days, final NAV Rs 96,72,033.90, 0/5 indices
beaten. NAV stays at Rs 1 crore through 2025-07-31 (first in-window
signal) and first trades on 2025-08-01. The engine's internal fresh-book
run on the same window (`_run_book` with `window_override`, in-memory
frames, no ledger/cache writes) instead trades on 2025-07-01 from the
2025-06-30 signal: final NAV Rs 97,24,104.05, CAGR −4.68%, Sharpe
−0.285, maxDD −11.45%, costs Rs 79,083.21, 304 trades — the difference
is the first-signal rule above, not a bookkeeping error (both start
from Rs 1 crore cash on 2025-07-01; the checker's NAV is exactly
Rs 1 crore until its first trade, the engine's already reflects the
2025-07-01 buys).

## Demo evidence (T-278, 9 Dec 2026)

Spec: first entry of `D:/RealityEngine/w3/specs/phase07_h.json`
(W3-0077: top-20 equal weight by `buy_to_prior_holding_3m`, daily NIFTY 500
SMA200 all-cash gate, confirm 1), panel
`D:/RealityEngine/t260_v5/forward_panel.parquet`, extra
`insider_features_truth_2026-12-08.parquet`, snapshot
`truth_2026-12-08.duckdb`. Both runs exit 0 with `EXPECT: PASS`.

Staged (`execution {"participation": 0.02, "max_sessions": 10}` added),
after tax:

| Window | CAGR | Sharpe | MaxDD |
|---|---|---|---|
| Learn 2021-2023 | +38.93% | 2.090 | −14.23% |
| Check 2024-2025 | +18.23% | 1.105 | −11.85% |
| Prove 2021-2025 | +30.2338% | 1.698 | −14.2258% |

Pre-tax prove: +33.99% CAGR, Sharpe 2.022, maxDD −12.98%. Costs
Rs 18,82,123.62, tax Rs 57,59,907.81, 3,999 executed trades from 1,663
orders (963 buys, 700 sells, 52 cancelled), 222 dropped buys
(Rs 76,96,483 never invested), 3 forced sells, final NAV
Rs 3,76,98,275.22, gate off 199 days, 5/5 indices beaten, 0 days fully
in cash at close. Runtime 147 s.

Unstaged (W3-0077 as stored): prove +30.3385% / 1.6955 / −14.3645%,
costs Rs 20,11,042.14, tax Rs 57,87,180.55, 1,743 trades, 360 daily gate
trades, final NAV Rs 3,78,88,454.56 — identical to the stored ledger row
at its rounding, including `v2_days_in_cash = 0`. Runtime 207 s.

Index TRI prove numbers (both runs): NIFTY SMALLCAP 250 +23.05% /
1.245 / −26.61%; BSE 250 SMALLCAP +21.98% / 1.224 / −26.40%; NIFTY
MIDCAP 150 +23.79% / 1.388 / −21.12%; BSE SENSEX +13.24% / 0.972 /
−16.40%; BSE IPO +14.98% / 0.799 / −44.96%. The strategy beats all five
on CAGR, Sharpe and drawdown in learn, check and prove (staged and
unstaged).

Temp lock demo (real lock under `D:/RealityEngine/w3/locks/` is the
orchestrator's step, deliberately not written by this ticket): staged
spec locked to a temp folder, `spec_sha256`
`c3acd4a541dde7416692c8c6cfde7c6be6555fd643d771a4ba29422c2aeef8c6`,
snapshot sha256 `4824cb51…` (10,963,660,800 bytes), panel `60c5bf24…`,
insider extra `83653bfa…`, git `e3ff4e4b…` (dirty flag true — the demo
ran from the uncommitted worktree), `verify` PASS on all four checks.
Runtime 236 s including hashing the 10.9 GB snapshot.

## Verification

`python -m pytest -q reality_engine/tests/test_strategy_check.py`
(empty `REALITY_DATA_ROOT`, 16 tests): AST independence (no engine
imports); a synthetic two-stock panel with hand-computed NAV, cost and
tax (AAA doubles: final Rs 1,05,61,666.67 after tax on Rs 1 crore,
costs Rs 5,000, tax Rs 1,00,000, 4 trades); veto backfill to the second
name; FY tax hand checks (exemption, cross-bucket set-off, no retroactive
re-tax across 2024-07-23); spec refusals for every unsupported feature;
point-in-time extra join (a value known after the signal never leaks
back); `--expect` tolerance pass/fail; sessions-needed diagnostic at the
spec's staged participation; CLI check + lock + verify on tiny
temp snapshot/panel files, including tamper detection (rewriting the
panel flips `verify` to FAIL, editing a recorded number fails the
numbers hash, and editing a number plus repairing `numbers_sha256`
still fails `verify --recompute`); T-295 windowed runs — a synthetic
2026 window with hand-computed NAV from fresh cash (only in-window
signals trade; pre-window decoy ignored; 20% ST tax), the live-guard
refusals (no lock file, unverifiable lock, no `engine_signature`,
spec mismatch, zero and two logged looks, a research window touching
2026), a guarded `--window live` CLI success on tiny inputs, and a
lock-free past research window. The real-data demos above reproduce the
engine's staged and unstaged W3-0077 numbers to the rupee (costs/tax
within Rs 0.01 of the stored figures).

## Limitations

- Only the locked-spec subset above; anything else refuses rather than
  approximating. In particular the checker's `daily_rule_trades` counts
  staged order registrations on gate days (362 on the staged demo vs
  360 unstaged trades) — it is a counting convention, not an engine
  ledger field.
- Extra-feature columns colliding with panel columns inherit the
  engine's suffix behaviour (see Semantics); a lock should name its
  score from exactly one source.
- No market cache: each run re-reads the snapshot (2–4 minutes on the
  demo inputs) but writes nothing outside `--out`/lock targets.
- `verify` pins inputs and recorded numbers by hash; only
  `verify --recompute` re-runs the day-loop (minutes on real inputs).
