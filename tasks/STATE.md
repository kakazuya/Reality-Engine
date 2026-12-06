# STATE: the one live state. Max 4,000 characters, overwrite in place. Last updated 2026-12-06 14:14 IST (Antigravity, agavaibh, T-260 v3-c)
History `docs/state_history/` (previous: `STATE_2026-12-05_1615.md`); method `docs/PILOT3_BLUEPRINT.md`; v2 `docs/V2_SCHEMA_CONTRACT.md`; run ledger `D:/RealityEngine/ledger/ledger.db`.

## Now
- T-253: `agavaibh` = main (>=10 Jan 2027), PC helper, agents via T3. Work ONLY in `C:/Users/warri/Downloads/Info_Diffusion_Model` (OneDrive/`C:/Users/agarw/Reality-Engine` stale). `D:` = subst `C:/RealityEngine_D`. MCPs: reality-data, code-tools.
- 5 Dec e2e check passed (`machines/VAIBHAV_LAPTOP.md`); PC T-242 outputs copied to `C:/RealityEngine/t242/` (`ar_full.db`, `results_r3.db`), quick_check ok.
- Factor work 5 Dec: T-211 `factor_rewards_monthly.py` (`FACTOR_REWARDS_MONTHLY.md`); T-235 flow r3 vetoes only (V1 bad Q, V2 vol spike), H03 = T-257; T-027 `trading_limits.py`, runner = T-258.
- T-260 v2 done 6 Dec (`factor_weights.py`, `forward_*.py`, `T-260_*.md`, `D:/RealityEngine/t260_v2/`): upstream 15:30 IST & `nse_symbol_windows` fixed; split-share `97.6%`, 276 scale glitches blanked, AR equity `+1,904` (ROE `56.9%`); `non_financial` `fwd_ocf_yield_1y` 12m IC `+0.0890`, `earnings_yield_recurring` `+0.0773`, Live PAT MdAPE `25.07%`; `v2_combo_tranche_stop` survived 2021-24 (`8.13%` DD), split traps `0%`.
- T-260 v3 merged 6 Dec (`bse_reg30_vetoes.py`, `forward_*.py`): Reg-30 vetoes (`8.99%` flagged, `2.9x` trap lift, gate only); v3 store fixed Rev (`0.126` vs naive `0.143`) & thin-margin overshoots (`13%->0.2%`, PAT `0.033`); `forward_backtest` wired Reg-30 + causal `NIFTY 500 < SMA200` `0.50` gate + `6.5%` vol books (`n_trials=14`).
- Results gates: laptop r3h governs (merged code not yet regressed on 487-page selector). Tx statements r3-r9c on main; no reparse yet. T-233 fast fix loop: 1,675 golden lines (`docs/FIX_LOOP.md`).
- 5 Dec grades: results ckpt6 PASS 47/10/3/0; AR ckpt6 FAIL -> r7 merged (356 tests); fund_raise PASS (`VERIFIED_KINDS` = order_win + fund_raise).
- Readers (T-234 r3): Kilo revoked (401), Go lapsed (403); OpenRouter `:free` 50/day only (`OPS_PAUSED.txt`). Note: Kilo `nvidia/nemotron-3-ultra-550b-a55b:free` worked via Kilo gateway when available. read_gate: transcript BLOCKED; deck/AR/results pass.

## Next action
1. T-242 swapped 6 Dec 00:02: `obs_results_fy27.db` <- r4 (ATALREAL p13 126/43), `obs_ar_fy27.db` <- r8 (105 right, 0 broken); backups `*_before_r4/r8_2026-12-06.db`. Reload 636/636 ok (`C:/RealityEngine/t242/load_2026-12-06/load.log`). Pilot stores (u8) still need `_before_` copies + load.
2. Factor studies first (Shivam 5 Dec). T-259 info speed r1 done (`T-259_info_speed.md`); T-260 v2 done (`D:/RealityEngine/reports/2026-12-06_t260_forward_backtest.html`) -> next: T-260 v3 (demean Rev growth, scale PAT change by own margin, test `target_ann_vol 0.06-0.07` + non-fin `fwd_ocf_yield_1y` + regime cash in T-258), fix `build_security_master.py` `symbol_isin_history` rebuild. Then T-239, T-229, T-257.
3. T-255 (tests write live DB) before main-checkout tests. Telegram fetching on PC. T-248 SSD: 67 legacy findings.

## Standing pointers
Telegram build T-214/T-218: `tasks/handoff/T-214_TG_BUILD_PLAN.md`, queue `D:/RealityEngine/tg_build/build_queue.csv`, repairs `tasks/store_repair/INDEX.md`. Machines: `machines/VAIBHAV_LAPTOP.md` (main), `machines/PERFECT_MACHINE.md` (helper). Run map `tasks/handoff/T-239_T-229_T-228_runmap_2026-12-05.md`.

## Recipes
Tests: until T-255, only from a worktree with `REALITY_DATA_ROOT` set to an empty folder. Store copy: checkpoint -> copy -> `PRAGMA journal_mode=DELETE` (use sqlite backup for a live `-wal`). Merge: grader row first; tests per file; docs; log in worker_reviews.jsonl. PC workers: no `isolation: worktree` on the linked PC.
