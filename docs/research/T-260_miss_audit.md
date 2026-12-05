# T-260: OCF & Equity Cross-Check + PIT Forecast-Miss & Cheap-PE-Trap Audit

- **Code:** `reality_engine/research/forward_ocf_check.py`, `reality_engine/research/forward_miss_audit.py`
- **Tests:** `reality_engine/tests/test_forward_miss_audit.py` (`10 passed` in `0.91s` with `REALITY_DATA_ROOT` set to an empty temp dir per T-255; zero network, zero live DB writes)
- **Artifacts on `D:`:** `D:/RealityEngine/t260/ocf_equity_audit.md`, `D:/RealityEngine/t260/ocf_equity_audit.csv`
- **Production miss-audit status:** **Staged, awaiting green light** from T-260a (`mcap` / `insider_net_to_mcap` / `known_at` patch on `D:/RealityEngine/t260/forward_panel.parquet`) before running the final production miss-audit + free-Kilo calls.

---

## 1. Deterministic OCF & Equity Audit (`forward_ocf_check.py`)

Read-only cross-check of `results_facts` (`CashFlowsFromUsedInOperatingActivities`, `Equity`, `ShareholdersFunds`) vs `ar_facts` (`Net cash flow from operating activities`, `Total equity`, plus canonical variants) across **FY2021–FY2026** in `truth_2026-12-05.duckdb`. Full outputs: `D:/RealityEngine/t260/ocf_equity_audit.md` and `D:/RealityEngine/t260/ocf_equity_audit.csv`.

### 1.1 Key Store-Builder Findings (for T-260a)

1. **`FourD` Q4-stamped FY OCF quirk (critical):** Out of **24,015** FY OCF rows in `results_facts`, **6,897 (28.7%)** carry a 3-month Q4 `rf.period_start..period_end` span (e.g., `2023-01-01..2023-03-31`, predominantly `INDAS` `FourD` FY23–FY24 filings) and **5,816 (24.2%)** have NULL `rf.period_start/end` (`OneD`/`FourD`), while only **11,299 (47.1%)** carry a 12-month `rf.period_start..period_end`. Cross-checking against `ar_facts` confirms these Q4-stamped `FourD` rows hold **full-year 12m OCF** (e.g. `KRBL` FY23 `-360.10 Cr` and FY24 `+226.47 Cr` match `ar_facts` to the lakh). **Rule:** filter FY OCF by `results_filings.reporting_quarter IN ('Yearly', 'Fourth quarter')`, never by `rf.period_start` duration alone.
2. **`Equity` -> `ShareholdersFunds` coalesce:** Across FY2021–FY2026, `results_facts` holds **14,527** FY `Equity` rows and **1,408** FY `ShareholdersFunds` rows (`INTEGRATED`: 1,318; `NONINDAS`: 90) with only **31** overlapping `(isin, fy, basis)` pairs. Coalescing `Equity` first, then `ShareholdersFunds`, recovers **+1,377** FY balance sheets that `Equity` alone misses.
3. **H1 vs FY sign behaviour:** Across **17,763** matched March-end `(isin, fy, basis)` H1/FY pairs, H1 negative & FY positive = **2,374**, H1 positive & FY negative = **1,206**, and exact opposite (`H1 ≈ -FY` within 1%) = only **11** (not a systemic sign flip). `INTEGRATED` `Half yearly` `OneD` filings have **48.8%** negative OCF (SME/half-yearly filers) vs **32.3%** on `FourD`, and `NBFC` filings run **45–59%** negative OCF due to Ind AS loan-book cashflow classification.
4. **Cross-check accuracy, scale mismatches, and sign flips (`18,186` paired `(isin, fy, basis)` rows):**
   - **OCF (`15,435` pairs):** `86.1%` exact match (`<=1%`), `2.6%` near match (`<=5%`), `7.3%` value mismatch, `1.7%` sign+value mismatch, `1.6%` missing/unparsed AR unit, **`73` scale mismatches (`0.5%`)**, **`20` exact-magnitude sign flips (`0.1%`)**.
   - **Equity (`2,751` pairs):** `85.7%` exact match (`<=1%`), `4.9%` near match (`<=5%`), `7.4%` value mismatch, `0.6%` missing unit, **`34` scale mismatches (`1.2%`)**, **`1` sign flip**.
   - **Scale mismatch root causes (`107` total):** primarily AR unit-header mislabels (`100x` lakh printed under `Rs crore`, e.g. `GSFC` FY21, `RML` FY23; `10x` million printed under `Rs crore`, e.g. `WIPRO` FY22, `AETHER` FY23, `MRPL` FY23; `1000x` thousands printed under `Rs`, e.g. `SBIN` FY22/FY26).
   - **Sign flip root causes (`21` total):** `ar_facts` parsing `(-)7.09` as positive (`SESHAPAPER`) or unsigned positive numbers on `"Net cash used in operating activities"` (`VPRPL`, `VIPCLOTHNG`, `AXISCADES`).
5. **`ar_facts` coverage gains (unique ISINs, FY2021–FY2026):**

| Metric | FY | `results_facts` ISINs | `ar_facts` Exact | `ar_facts` Canonical | AR-Only Gain (Canon) | Gain % over RF |
|---|---:|---:|---:|---:|---:|---:|
| `ocf` | 2021 | 1,602 | 1,028 | 3,371 | +2,035 | +127.0% |
| `ocf` | 2022 | 1,766 | 889 | 3,433 | +1,973 | +111.7% |
| `ocf` | 2023 | 1,907 | 888 | 3,508 | +2,002 | +105.0% |
| `ocf` | 2024 | 2,067 | 909 | 3,630 | +2,008 | +97.2% |
| `ocf` | 2025 | 2,598 | 988 | 3,778 | +2,039 | +78.5% |
| `ocf` | 2026 | 2,836 | 745 | 3,184 | +1,558 | +54.9% |
| `equity` | 2021 | 9 | 1,240 | 1,240 | +1,240 | +13,777.8% |
| `equity` | 2022 | 46 | 918 | 918 | +909 | +1,976.1% |
| `equity` | 2023 | 1,880 | 883 | 883 | +357 | +19.0% |
| `equity` | 2024 | 1,997 | 936 | 936 | +362 | +18.1% |
| `equity` | 2025 | 2,557 | 1,005 | 1,005 | +369 | +14.4% |
| `equity` | 2026 | 2,796 | 690 | 690 | +215 | +7.7% |

   - Backfilling FY2021–FY2022 `equity` from `ar_facts` (after parsing `period` to avoid comparative-column leaks and normalizing `unit` with a `100x`/`10x` sanity guard) closes an almost total `results_facts` blind spot (`9` and `46` ISINs -> `1,249` and `955` ISINs).

---

## 2. PIT Forecast-Miss & Cheap-PE-Trap Audit (`forward_miss_audit.py`)

### 2.1 Architecture & Guards

- **Case selection (`select_audit_cases`):** Picks top 30–40 unique `(isin, date)` cases (default 16 PAT misses `|est_pat_1y - fwd_1y_pat| / |fwd_1y_pat|`, 6 Rev misses `|est_rev_1y - fwd_1y_rev| / |fwd_1y_rev|`, 16 cheap-forward-PE traps with top-quintile `fwd_ey_1y` and bottom-quintile 1y excess return), auto-detecting INR vs crore scaling and filtering pathological `fwd_ey_1y > 1.5` outliers.
- **Strict PIT snippet pull (`fetch_pit_snippets_for_cases`):**
  - Reads `cc_items` and `bse_ann` (and DuckDB `results_notes` if present) from `truth_2026-12-05.duckdb` read-only; falls back to read-only SQLite `results_notes.db` via `connect_ro` when `results_notes` is absent from DuckDB, converting its verified-IST `known_at` timestamps to UTC (`IST -> UTC`).
  - Hard assertion guarantees every attached snippet satisfies `known_at_utc <= as_of_utc(t)` (15:30 IST cutoff on date `t`); future and post-close same-day disclosures are blocked and counted (`pit_violations_blocked`).
- **Stage 1 — Deterministic classifier (`classify_deterministic`):** Scores PIT text across the 6 structured miss tags (`one_off_exceptional`, `margin_shock`, `volume_demand_miss`, `capex_delay`, `guidance_cut_ignored`, `unpredictable_macro`) and resolves only unambiguous high-confidence hits; empty-PIT rows become `no_pit_evidence`.
- **Stage 2 — Free Kilo `:free` tagger (`run_kilo_on_unresolved`):**
  - Hard guard (`validate_free_kilo_model`) rejects any model without `:free` suffix or any non-Kilo gateway — **zero paid fallback possible**.
  - Default model: `nvidia/nemotron-3-ultra-550b-a55b:free` via `KILO_API_KEY` (with free-key failover to `KILO_API_KEY_2`) at `https://api.kilo.ai/api/gateway`.
  - Caches replies by content-addressed key in `D:/RealityEngine/t260/kilo_miss_cache.json`.
  - Gracefully skips and logs exact status (`skipped_no_key`, `skipped_http_401`, `skipped_quota_429`) when key or free quota is unavailable.

### 2.2 Production Run Command (Pending T-260a Green Light)

Once T-260a finishes patching `mcap` / `insider_net_to_mcap` / `known_at` in `D:/RealityEngine/t260/forward_panel.parquet`, run:

```powershell
python -m reality_engine.research.forward_miss_audit `
  --panel D:/RealityEngine/t260/forward_panel.parquet `
  --snapshot C:/Users/warri/Downloads/Info_Diffusion_Model/reality_engine/data/snapshots/truth_2026-12-05.duckdb `
  --cache D:/RealityEngine/t260/kilo_miss_cache.json `
  --cases-csv D:/RealityEngine/t260/miss_audit_cases.csv `
  --report docs/research/T-260_miss_audit.md
```
