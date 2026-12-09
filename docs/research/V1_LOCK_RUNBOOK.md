# Runbook: lock strategy v1 and take the one blind 2026 look (written 10 Dec 2026)

The candidate is W3-0115: conviction insider buying (`buy_to_prior_holding_3m`, `D:/RealityEngine/w3/features/insider_features_<snapshot>.parquet`), top 20 equal weight at each month-end, daily NIFTY 500 / 200-session gate to cash (confirm 1), staged execution at 2% of the previous session's traded value over at most 10 sessions, ADV20 >= Rs 50 lakh, price >= Rs 10, cost 0.30% round trip, tax by `tax_rules`. Spec file: `D:/RealityEngine/w3/specs/v1_candidate.json`.

## 0. Preconditions
1. W1 has announced the rebuilt snapshot in `D:/RealityEngine/objective/W1_log.md` (or 13 Dec 12:00 IST has passed: then lock on `truth_2026-12-08` and say so in the log and to Shivam).
2. No file named in the lock changes after step 3: snapshot, panel, insider features. The engine, `strategy_check.py` and `strategy_cleanroom.py` are merged on `main`; note the commit.

## 1. Rebuild the inputs on the new snapshot (skip when locking on 12-08)
- Panel: the W1 orchestrator's rebuilt `forward_panel.parquet` (or `D:/RealityEngine/t260_v5/` for 12-08).
- Insider features: `PYTHONPATH=. python -m reality_engine.research.insider_features --snapshot <new snapshot> ...` (T-276 tool; one output file under `D:/RealityEngine/w3/features/`).
- The engine cache is keyed by snapshot name; the first run builds `D:/RealityEngine/w3/cache/px_<snapshot>.parquet` (about 100 MB, once).

## 2. Re-run the candidate on the new inputs (counted trial, real ledger)
`python -m reality_engine.research.factor_loop run D:/RealityEngine/w3/specs/v1_candidate.json --snapshot <snap> --panel <panel> --extra-feature <insider features>`
Acceptance: 5 of 5 indices beaten in learn, check and prove (CAGR, Sharpe, drawdown), prove after-tax CAGR above 23.8% and drawdown no deeper than the Sensex's (-16.4%). Then the independent recomputation: `strategy_check check` and `strategy_cleanroom run` on the same inputs: verdict identical, numbers within the documented residual (clean-room about 0.3 point of CAGR below the engine). If the re-run fails the acceptance, v1 is not locked: write the post-mortem and continue with the next candidate.

## 3. Lock
`python -m reality_engine.research.factor_loop lock D:/RealityEngine/w3/specs/v1_candidate.json --version v1 --snapshot <snap> --panel <panel> --extra-feature <features>` writes `D:/RealityEngine/w3/locks/v1.json` (spec hash, input file hashes, recomputed numbers, engine signature, record seal). Run `python -m reality_engine.research.strategy_check verify D:/RealityEngine/w3/locks/v1.json --recompute` and record the output. Log in the control room (kind `decision`).

## 4. The blind look (once)
`python -m reality_engine.research.factor_loop run <v1 spec with phase live> --lock-id v1 --snapshot <snap> --panel <panel> --extra-feature <features>` (the spec's economic fields must equal the locked ones; the guard refuses anything else and a second look). It writes the 2026 ledger row, a post-mortem and one line in `D:/RealityEngine/objective/live_looks.jsonl`. Record the numbers in the log before doing anything else.

## 5. Independent recomputation of 2026
`strategy_check check ... --window live --lock-file D:/RealityEngine/w3/locks/v1.json` and `strategy_cleanroom run ... --window live --lock-file ...`. Compare with the engine on the same definition (engine-style CAGR: base = first-session NAV, after-liquidation final, years = first to last session / 365.25). Differences above the documented residual are investigated before the result is reported.

## 6. After the look
Write the post-mortem (what worked, what failed, by regime and month). If v1 fails 2026 the next version is justified on 2021-2025 data only. Tell Shivam in the log summary; improvements continue as v2 (sleeves with the W2 forecaster), which must beat locked v1 on the same tests.
