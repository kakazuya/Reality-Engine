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
- optional score `sleeves` (engine v4, equal weight only): each sleeve
  `{score, filters, vetoes, n_stocks, weight[, weighting, rank_buffer]}`
  with `n_stocks` 1–30, weights summing to 1 (within 1e-6) and top-level
  `score`/`n_stocks`/`filters`/`vetoes` empty; a sleeve score may name
  several `(column, sign, weight)` entries (percentile composite, the
  one-score formula generalised). Each sleeve selects monthly on its
  own ranking and the contributions sum per name (see Semantics); the
  merged book then runs the same daily gate/staged/cost/tax path;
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
`tax_aware_hold`, `corr_skip`, per-sleeve `inv_vol` weighting or
non-zero per-sleeve rank buffer, event-triggered sleeves
(`sleeves[].event`), `extended_warmup=True`, phase live/stress, a set
`lock_id`, malformed gate/execution/filter rules, and future-outcome
columns (`ret_ex_*`, `known_*`, `fwd_1y_*`, `realised_*`, `excess_*`,
`surprise_*`, any other `fwd_*` outside the estimate allowlist) as score,
filter, veto or extra feature (sleeve scores, filters and vetoes
included).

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
- **Score sleeves (engine v4, equal only).** Each sleeve ranks on its own
  percentile composite (several score entries allowed, ranks on the full
  panel, filters restrict the pool, vetoes recorded per date for
  backfill), walks its ranked stream applying veto, ADV20 ≥ Rs 50 lakh
  with 15 sessions and price ≥ Rs 10, and takes its first `n_stocks`
  names at within weight `1/n_stocks` (slots failing the universe tests
  stay in cash). A name in several sleeves holds the sum of its
  `sleeve_weight × within_weight` contributions. Below 15 unique names
  the merged book fills, in ranked order, from the largest-weight
  sleeve's remaining eligible candidates (earliest sleeve on a tie)
  until 15; that sleeve's within weights rescale over its enlarged
  membership (`1/len(membership)` once it exceeds its `n_stocks`), so
  its capital share is unchanged. Above 30 unique names it keeps the 30
  largest combined raw weights (tie entity asc), drops the rest from
  every membership, recomputes within weights on the trimmed
  memberships and rescales the kept raw weights proportionally to the
  pre-trim total. The combined target is ADV-capped once per name
  (`0.10 × ADV20`), and the stored month-end target weights the daily
  gate re-enters are the combined post-cap fractions, exactly as for a
  plain spec. Sleeve selection counts scan each sleeve's full ranked
  stream (the engine's sleeve-stream convention); the plain path stops
  counting once its book fills.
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
python -m reality_engine.research.strategy_check seal LOCKS/v1.json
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
five-index metrics. The record also carries `record_sha256`, the sha256
of the canonical JSON of its identity fields (`lock_id`,
`engine_signature`, `spec_sha256`, and the snapshot/panel/extra-feature
file hashes): `lock` seals what it writes, and `seal LOCK.json`
recomputes and stores it — `factor_loop lock` adds `lock_id` and
`engine_signature` after this tool's `lock` and then seals, so the hash
covers the engine's additions too. Paths are stored resolved-absolute,
so `verify` works from any directory on the locking machine. Sleeve
specs lock and verify identically (a sleeve lock + `verify
--recompute` round-trip is unit-tested); sleeves serialise in the
record exactly as `TrialSpec.to_dict()` serialises them, and the
checker's `spec_hash`/`locked_signature` mirror functions reproduce
the engine's `spec_hash`/`locked_signature` on the supported subset
(sleeve specs included, unit-tested against `factor_loop` for all six gate indices; the hash payload maps the checker's upper-case `BSE SENSEX` / `BSE 250 SMALLCAP` back to the engine's `BSE Sensex` / `BSE 250 SmallCap`, `_engine_gate`, fix D1 of the 10 Dec check) — the
record itself keeps `spec_sha256` plus the `engine_signature` that
`factor_loop lock` adds.

`verify` recomputes every file hash and size, the spec hash from the
stored spec, `numbers_sha256`, and `record_sha256`, and checks that the
record's `lock_id` equals the lock file's stem (a record copied under
another name fails); it prints each check and exits 1 if anything
changed or is missing, including a hand-edited recorded number.
`verify --recompute` additionally re-runs the whole check from
the stored spec and input paths and fails if any recomputed number
differs from the recorded one — even when an edit also repaired
`numbers_sha256` to match. Without `--recompute` the numbers are pinned
by their hash rather than re-derived. A lock written before
`numbers_sha256` existed fails verification (missing numbers hash) and
must be re-locked; a lock without `record_sha256` likewise fails until
sealed or re-locked.

## Live window (T-295)

```powershell
python -m reality_engine.research.strategy_check check SPEC.json `
  --snapshot SNAP.duckdb --panel PANEL.parquet `
  [--extra-feature EXTRA.parquet ...] `
  --window live --lock-file LOCK.json [--live-looks LOOKS.jsonl] `
  [--index-history INDEX_HISTORY.parquet] [--expect EXPECT.json] [--out RESULT.json]
python -m reality_engine.research.strategy_check check SPEC.json `
  --snapshot SNAP.duckdb --panel PANEL.parquet `
  [--extra-feature EXTRA.parquet ...] `
  --window-start 2025-07-01 --window-end 2025-12-31 [--out RESULT.json]
```

`--window live` recomputes the 2026 window (2026-01-01 to the last day of
data in the loaded snapshot) for the locked spec, after the engine's one
blind look. It runs under exactly the same book rules as the 2021-2025
path (costs, tax, universe, staged execution, daily index gate), starting
with Rs 1 crore cash on the first session of the window. First-signal
rule (the engine's, and the legacy prove path's): the last panel signal
**before** the window trades at the window's first session — for 2026
the 2025-12-31 signal builds the book on the first 2026 session, just as
the 2020-12-31 signal started the 2021 book — and later in-window
month-ends rebalance as usual. The daily gate and universe tests apply
from the first window day; their histories still come from the full
loaded data (the 200-session gate mean and ADV deques include
pre-window sessions). `--first-signal in_window` selects the alternative
in-window-signals-only reading (cash until the first in-window signal
trades at the next session) for **analysis only**; it is refused for
`--window live`. The result carries one window (`live`): after- and
pre-tax CAGR on the window length, Sharpe, max drawdown, the strategy's
total return (`total_return`, `total_return_pre_tax`) and the five
indices' same-window numbers (each with `total_return`) and per-index
beaten verdicts for that single window, plus costs, tax, trades, cash
days and the staged-execution counts for the window.

Guards — the tool refuses with exit 2 and recomputes nothing unless all
hold: `--window live` requires `--lock-file`; the lock record verifies
(spec hash, input file hashes/sizes, numbers hash, `record_sha256`, and
`lock_id` equal to the file stem — the same checks as `verify`); it
carries an `engine_signature` sealed by that `record_sha256`; the spec
on the command line matches the locked spec; the files actually loaded
(`--snapshot`, `--panel`, each `--extra-feature`, hashed at read time)
match the lock record's hashes and the extra-feature set matches
exactly, so a substituted input file refuses even when the locked paths
are untouched; a lock carrying an `index_history` entry (made with
`factor_loop lock --index-history`) also binds `--index-history`: the
run must pass that parquet and it must hash to the locked sha256 (a
same-hash copy at another path passes; no file, an absent file, or a
different file refuses), and a lock made without the override refuses
`--index-history`; and the live-look log
(`D:/RealityEngine/objective/live_looks.jsonl`, overridable with
`--live-looks` for tests) already contains **exactly one** entry for the
lock's `lock_id` (compared exactly, no stripping). This tool never
authorises or logs a look: the engine's blind run must have happened
first, and a second logged look also refuses (it would mean the lock was
already used). A malformed line in the looks file also refuses (fail
closed, never skipped). The guards live in the functions, not only in
the CLI: `compute_result` and `run_check_windowed` refuse any window
touching 2026 unless called through the guarded live path
(`run_live_check`, the only place the internal `live_authorized` flag is
set, after the full guard above passes).

Plainly: `record_sha256` (like `numbers_sha256`) is a hash anyone can
recompute — it detects accidental or casual edits to a lock record, and
the file binding stops a substituted input being passed by mistake. It
is not a signature and does not stop a determined editor who re-seals.
The defence against a different strategy being run or recomputed is the
engine's guard: the live spec's engine signature must match the locked
record's `engine_signature`, and only one look per lock is allowed.

`--window-start/--window-end` entirely before 2026-01-01 runs a
fresh-cash research window with no lock (labelled `custom`). Blind-period windows (2010-2015, H1 2027; periods defined once in `blind_periods.py`) refuse in `run_check_windowed`/`compute_result`/`run_book` (`_refuse_blind_window`) unless `check_blind_lock` passes through `run_blind_check`/`--lock-file` (verified lock, matching `engine_signature`, exactly one logged blind look in that period; the 2027 look waits until the period ends; a blind look never covers the 2026 live year, and blind looks never count toward the one 2026 look). `live_authorized`/`blind_authorized` are internal caller-settable flags (tests simulate the guarded paths by setting them); the no-look guarantee holds at the CLI and guarded-function level (`run_live_check`/`run_blind_check`) only — a direct caller who sets a flag bypasses the lock checks. A window
touching 2026 without `--window live` is refused, as are `--window live`
combined with `--window-start/--window-end`, a lone start or end date,
`--first-signal in_window` with `--window live`, and `--index-history`
without `--window live` (the flag only binds the parquet to the lock;
a non-live check reads snapshot indices).

Validation on a past window (no 2026 data touched), staged W3-0077 spec
(first entry of `phase07_h.json` plus `execution {"participation": 0.02,
"max_sessions": 10}`), window 2025-07-01..2025-12-31 from fresh cash,
default engine first-signal rule (2025-06-30 signal trades 2025-07-01):
final NAV Rs 97,24,104.05, total return −2.37%, CAGR −4.68%, Sharpe
−0.285, maxDD −11.45%, costs Rs 79,083.21, tax ≈ Rs 0, 304 trades
(150 orders, 21 dropped buys), 0 cash days, gate off 0 days, 0/5 indices
beaten. This reproduces the engine's own fresh-book run on the same
window (internal `_run_book` with `window_override`, in-memory frames,
no ledger/cache writes: final NAV Rs 97,24,104.05, CAGR −4.68%, Sharpe
−0.285, maxDD −11.45%) with diff Rs 0.00 on final NAV and 0.00 points
on CAGR (costs and trades also identical). For reference, the
analysis-only `--first-signal in_window` reading on the same window
(cash until the 2025-07-31 signal trades 2025-08-01) gives final NAV
Rs 96,72,033.90, CAGR −6.44%, Sharpe −0.466, maxDD −11.52%, 262 trades —
the two readings differ only in the first trade's timing and its
knock-on path.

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

## Sleeve agreement (10 Dec 2026)

P10b (W3-0230, `D:/RealityEngine/w3/specs/v2_p10b_single.json`:
insider20 50% + insider10 25% + R3-top10 25%, NIFTY 500/200 gate,
staged 2%) on `truth_2026-12-11` + panel_2026-12-11 + insider features
2026-12-11 + growth_vs_price features: checker `spec_sha256`
`3939063bece043803c9c03dab9a81c13c9e626f37869bf4f86b54a9ef096b253`,
mirror `spec_hash` `eec778b5b954` and `locked_signature`
`3df9cf35535d4e05` (both equal to `factor_loop`'s for the same spec).
After tax: learn +34.989% / 1.925 / −13.85%, check +20.580% / 1.197 /
−11.62%, prove +28.956% / 1.627 / −13.85%, 5/5 indices beaten in every
window; costs Rs 18,46,498, tax Rs 53,63,279, 4,962 trades (2,424
staged orders, 380 dropped buys). Engine W3-0230 displayed
+35.0%/1.93/−13.8%, +20.6%/1.20/−11.6%, +29.0%/1.63/−13.8% (5/5 each):
agreement at the engine's displayed rounding in every cell (learn
Sharpe 1.9250 sits on the rounding boundary), inside the `--expect`
tolerances below.

W3-0191 (first spec of `D:/RealityEngine/w3/specs/v2_rebuilt_20261210.json`:
insider10 60% + 13-source forecaster10 40%, same gate/staged) on
`truth_2026-12-10` + panel_2026-12-10 + insider features 2026-12-10 +
`forecaster_scores_13src_rebuilt_20261210`: checker `spec_sha256`
`65f7e14d5ee8e21aa60a718284de97a442f70d8e2ffcb45667a824185400db9b`,
mirror `spec_hash` `b370b813cd59` / `locked_signature`
`d3757013a175e0d6`. Prove checker +34.580% / 1.790 / −19.63% vs engine
+34.6% / 1.79 / −19.6% (exact at display rounding); checker learn
+43.239% / 2.156 / −19.63% (4/5), check +22.965% / 1.263 / −13.05%
(5/5); costs Rs 23,39,922, tax Rs 70,61,300, 3,564 trades. Locked v1
unchanged: `verify --recompute` PASS before and after this change,
`numbers_sha256`
`a9502e95f07c8fde83bef77e62530cefb57800eac368f27d666f1b9c73ec7dd8`
identical.

## Verification

`python -m pytest -q reality_engine/tests/test_strategy_check.py`
(empty `REALITY_DATA_ROOT`, 25 tests): AST independence (no engine
imports); a synthetic two-stock panel with hand-computed NAV, cost and
tax (AAA doubles: final Rs 1,05,61,666.67 after tax on Rs 1 crore,
costs Rs 5,000, tax Rs 1,00,000, 4 trades); veto backfill to the second
name; FY tax hand checks (exemption, cross-bucket set-off, no retroactive
re-tax across 2024-07-23); spec refusals for every unsupported feature;
point-in-time extra join (a value known after the signal never leaks
back); `--expect` tolerance pass/fail; sessions-needed diagnostic at the
spec's staged participation; sleeve hand case (16 names, summed
contributions through the under-15 fill: hand NAV/costs/tax/trades),
sleeve refusals (event sleeve, weights not summing to 1, per-sleeve
inv_vol/rank_buffer, future-outcome sleeve score, non-empty top-level
score, sleeve n_stocks outside 1..30, corr_skip plain and sleeved),
checker/engine `spec_hash` and `locked_signature` equality for sleeve
and plain specs, and a sleeve lock + `verify --recompute` round-trip;
CLI check + lock + verify on tiny
temp snapshot/panel files, including tamper detection (rewriting the
panel flips `verify` to FAIL, editing a recorded number fails the
numbers hash, and editing a number plus repairing `numbers_sha256`
still fails `verify --recompute`); T-295 windowed runs — a synthetic
2026 window with hand-computed NAV from fresh cash under the engine
first-signal rule (pre-window signal trades on the first session, the
next signal's rebalance trim and 20% ST tax hand-derived) and under
`--first-signal in_window`, the live-guard refusals (no lock file,
unverifiable lock, no `engine_signature`, spec mismatch, zero and two
logged looks, a research window touching 2026, `in_window` with
`--window live`), a guarded `--window live` CLI success on tiny inputs,
a lock-free past research window, and the T-295 check defeats
(substituted CLI panel and extra feature refused despite the untouched
locked files, renamed lock record and edited `lock_id`/
`engine_signature` caught by the stem/`record_sha256` checks, `seal`
repairing an unsealed record, a malformed looks line and an
exact-match look id, and direct `compute_result`/`run_check_windowed`
calls with a 2026 window refused). The real-data demos above reproduce the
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
