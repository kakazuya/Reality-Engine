# T-260: PIT 1y Forecast-Miss & Cheap-Forward-PE Trap Audit

- **Code & tests:** `reality_engine/research/forward_ocf_check.py`, `reality_engine/research/forward_miss_audit.py`, `reality_engine/tests/test_forward_miss_audit.py`
- **Panel:** `D:\RealityEngine\t260\forward_panel.parquet` (99,284 rows; values shown in Rs crore where INR-scaled)
- **Snapshot:** `truth_2026-12-05.duckdb` (read-only); PIT guard verified (`pit_violations_blocked=12,847` future snippets excluded)
- **Selected cases:** **38** (`pat_miss=16`, `rev_miss=6`, `cheap_pe_trap=16`; filtered `178` pathological `fwd_ey_1y > 1.5` rows from trap ranking)
- **PIT snippets pulled (`known_at_utc <= as_of_utc`):** `results_notes=85`, `cc_items=80`, `bse_ann=224`
- **Resolution breakdown:** deterministic=**5**, Kilo `:free`=**23**, no PIT evidence=**8**, unresolved=**2**
- **Kilo `:free` run (`nvidia/nemotron-3-ultra-550b-a55b:free`):** status=`ok`, eligible=25, cache_hits=18, live_calls=7, tagged=23
- **Split/bonus-between-filing-and-date audit (T-260a 996-row check):** selected cases flagged=**3/38** (`traps=3`, `misses=0`); panel `fwd_ey_1y > 1.5` outliers split-driven=**9/178**) — flagged: C29:DHARAN(bonus@2021-08-12(pf=0.2); split@2021-08-12(pf=0.5)), C30:STEELXIND(split@2022-07-12(pf=0.1)), C31:NDL(split@2024-09-19(pf=0.1))

## 0. Deterministic OCF & Equity Cross-Check Summary (`ocf_equity_audit.md`)

- **Paired cross-check (`truth_2026-12-05.duckdb`, FY2021–FY2026):** `18,186` `(isin, fy, basis)` pairs (`15,435` OCF: `88.7%` within 5%; `2,751` Equity: `90.6%` within 5%); `107` scale mismatches (AR lakh/million/thousand unit-header slips), `21` sign flips (`(-)7.09` / unsigned `'used in'`). Full tables: `D:/RealityEngine/t260/ocf_equity_audit.md` + `.csv`.
- **`FourD` Q4-stamped FY OCF quirk:** `6,897 / 24,015` FY OCF rows carry a 3-month Q4 `rf.period_start..period_end` span and `5,816` have NULL `rf` dates, yet hold full-year 12m OCF verified against `ar_facts`. Filter FY OCF by `results_filings.reporting_quarter IN ('Yearly', 'Fourth quarter')`, never by `rf.period_start` duration.
- **`Equity` -> `ShareholdersFunds` coalesce:** `14,527` FY `Equity` vs `1,408` `ShareholdersFunds` (`INTEGRATED`: 1,318; `NONINDAS`: 90; overlap only `31`) -> coalescing recovers `+1,377` FY balance sheets.
- **`ar_facts` coverage gains:** `+1,240` Equity ISINs in FY21 (vs `9` in `results_facts`) and `+909` in FY22 (vs `46`); `+1,558` to `+2,039`/yr canonical OCF ISINs across FY21–FY26.

## 1. Miss Reason Distribution

| Reason Tag | Total | Deterministic | Kilo `:free` | `pat_miss` | `rev_miss` | `cheap_pe_trap` |
|---|---:|---:|---:|---:|---:|---:|
| `one_off_exceptional` | 17 | 3 | 14 | 8 | 1 | 8 |
| `margin_shock` | 6 | 1 | 5 | 3 | 0 | 3 |
| `volume_demand_miss` | 1 | 0 | 1 | 0 | 1 | 0 |
| `capex_delay` | 0 | 0 | 0 | 0 | 0 | 0 |
| `guidance_cut_ignored` | 1 | 0 | 1 | 1 | 0 | 0 |
| `unpredictable_macro` | 3 | 1 | 2 | 0 | 2 | 2 |
| `no_pit_evidence` | 8 | 0 | 0 | 3 | 3 | 4 |
| `unresolved` | 2 | 0 | 0 | 1 | 1 | 0 |

## 2. Case-by-Case Audit Table

| ID | Bucket | Symbol | As-Of | Est/Act PAT (Cr) | PAT Miss | Fwd EY | 1y ExRet | Split Flag | PIT Snips | Method | Tag | Evidence / Cue |
|---|---|---|---|---|---:|---:|---:|---|---:|---|---|---|
| C01 | `pat_miss+rev_miss` | `GEEKAYWIRE` | 2023-06-30 | 539752.8 / 38.5 | 14008.0x | 219842.9% | +54.4% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C02 | `pat_miss` | `RAJESHEXPO` | 2023-10-31 | 38862.7 / 38.0 | 1020.9x | 293.4% | -78.5% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C03 | `pat_miss` | `GLENMARK` | 2025-03-28 | 5714.4 / 20.9 | 272.9x | 13.1% | +36.7% | - | 8 | `kilo_free` | `one_off_exceptional` | received an order from Joint Commissioner of CGST & CX Palghar, Maharashtra, passed under relev |
| C04 | `pat_miss` | `RAYMOND` | 2025-08-29 | 5513.3 / -23.3 | 237.4x | 138.2% | +19.1% | - | 24 | `deterministic` | `one_off_exceptional` | 2 Exceptional items : (Unaudited) (Refer note 7) (Unaudited) (Audited) Continuing operations Pr |
| C05 | `pat_miss` | `MRPL` | 2024-05-31 | 6322.7 / 50.6 | 124.0x | 17.8% | -40.7% | - | 16 | `kilo_free` | `margin_shock` | The Government of India has levied Special Additional Excise Duty (SAED) and Road and Infrastru |
| C06 | `pat_miss` | `BHARTIARTL` | 2023-01-31 | 10140.1 / -118.2 | 86.8x | 2.3% | +12.0% | - | 8 | `kilo_free` | `one_off_exceptional` | Option For Moratorium Of AGR Dues Upto FY 2018-19 Not Tabulated In The Hon'ble Supreme Court Or |
| C07 | `pat_miss` | `TATACHEM` | 2023-10-31 | 3131.1 / 38.0 | 81.4x | 12.8% | -16.3% | - | 8 | `kilo_free` | `one_off_exceptional` | in order to rationalise the number of intermediate entities in the holding structure of the US  |
| C08 | `pat_miss` | `KESORAMIND` | 2025-04-30 | 5445.4 / -88.1 | 62.8x | 4460.2% | +180.9% | - | 16 | `deterministic` | `one_off_exceptional` | ) Revenue from operations - 2 [Net loss for the period from discontinued operations after tax ( |
| C09 | `pat_miss+rev_miss` | `NAGAFERT` | 2024-10-31 | 1978.7 / -34.6 | 58.2x | 313.0% | -58.8% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C10 | `pat_miss` | `ALLCARGO` | 2023-10-31 | 1475.2 / 25.4 | 57.2x | 23.5% | -45.2% | - | 16 | `kilo_free` | `margin_shock` | there has also been a competitive pressure on the pricing |
| C11 | `pat_miss` | `DELHIVERY` | 2024-02-29 | 1065.5 / 21.1 | 49.5x | 3.1% | -47.8% | - | 8 | `kilo_free` | `guidance_cut_ignored` | Announcement under Regulation 30 (LODR)-Investor Presentation — In furtherance to our earlier c |
| C12 | `pat_miss` | `NUVOCO` | 2024-06-28 | 1090.8 / 21.8 | 48.9x | 8.4% | -6.4% | - | 16 | `kilo_free` | `one_off_exceptional` | In August 2016, the Competition Commission of India (CCI) passed an Order levying a penalty of  |
| C13 | `pat_miss` | `NETWORK18` | 2025-12-31 | -913.3 / -20.3 | 44.0x | -13.8% | - | - | 16 | `deterministic` | `one_off_exceptional` | Debt to Working Capital = Earnings before Interest, Tax and Exceptional items Interest Expense  |
| C14 | `pat_miss` | `BHEL` | 2022-11-30 | 1962.6 / 44.0 | 43.6x | 6.7% | +95.8% | - | 16 | `deterministic` | `margin_shock` | A mixed EBIDTA exceeded Rs 1,100 Crores despite significant margin pressure from metal and othe |
| C15 | `pat_miss` | `TMPV` | 2026-01-30 | 88806.5 / -2197.0 | 41.4x | 68.8% | - | - | 24 | `unresolved` | `unresolved` | egative HCV demand declined because of regional disruption, geopolitical effects, delayed activ |
| C16 | `pat_miss` | `EMBDL` | 2024-07-31 | -3574.1 / -85.7 | 40.7x | -48.6% | -22.5% | - | 8 | `kilo_free` | `one_off_exceptional` | Intimation Of Strike-Off Of Wholly Owned Subsidiaries Of The Company — Intimation of Strike-off |
| C17 | `rev_miss+cheap_pe_trap` | `SHANKARA` | 2025-07-31 | 252.1 / -4.2 | - | 8.9% | -92.5% | - | 24 | `kilo_free` | `unpredictable_macro` | The macro environment for the building materials industry has remained subdued through our FY25 |
| C18 | `rev_miss` | `GRAPHITE` | 2023-05-31 | 9674.1 / 894.0 | 9.8x | 152.5% | +34.3% | - | 8 | `unresolved` | `unresolved` | - |
| C19 | `rev_miss` | `JUBLPHARMA` | 2021-06-30 | 229.3 / 78.5 | 1.9x | 2.0% | -53.4% | - | 8 | `kilo_free` | `one_off_exceptional` | Approval Of The Composite Scheme Of Arrangement Amongst HSB Corporate Consultants Private Limit |
| C20 | `rev_miss` | `IRCTC` | 2022-12-30 | 21121.5 / 1061.2 | 18.9x | 3301.8% | +18.2% | - | 16 | `deterministic` | `unpredictable_macro` | Menu And Tariff Of Catering Services In Trains — Pursuant to Regulation 30 of SEBI (Listing Obl |
| C21 | `rev_miss` | `RICHWAY` | 2022-10-31 | 546.0 / -562.2 | 2.0x | 205.3% | -95.1% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C22 | `rev_miss` | `PCJEWELLER` | 2023-06-30 | -67.0 / -649.3 | 0.9x | -5.5% | +52.4% | - | 8 | `kilo_free` | `volume_demand_miss` | Quarterly Disclosures By Listed Entities Of Defaults On Payment Of Interest/ Repayment Of Princ |
| C23 | `cheap_pe_trap` | `COMPINFO` | 2023-01-31 | - | - | 83.1% | -91.3% | - | 8 | `kilo_free` | `margin_shock` | the margins are also defined to some extent by the brands and the OEMs and we play within those |
| C24 | `cheap_pe_trap` | `ARSHIYA` | 2022-05-31 | 394.1 / -181.5 | 3.2x | 70.0% | -89.1% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C25 | `cheap_pe_trap` | `PRAKASH` | 2021-07-30 | 207.6 / 168.7 | 0.2x | 138.6% | -46.0% | - | 8 | `kilo_free` | `margin_shock` | PRAKASH INDUSTRIES RECORDS HIGHEST EVER SALES VOLUME IN FY2020-21 |
| C26 | `cheap_pe_trap` | `AGSTRA` | 2025-01-31 | - | - | 25.8% | -102.0% | - | 8 | `kilo_free` | `one_off_exceptional` | If we see the margins for last quarter, if you compare it with the last year, year-on-year defi |
| C27 | `cheap_pe_trap` | `ACCURACY` | 2022-11-30 | 21.7 / -0.2 | - | 77.7% | -75.7% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C28 | `cheap_pe_trap` | `VIPULLTD` | 2024-11-29 | 260.3 / -27.3 | 10.5x | 68.4% | -76.2% | - | 16 | `kilo_free` | `one_off_exceptional` | The Company has filed and submitted the second motion for Scheme of Amalgamation before NCLT, D |
| C29 | `cheap_pe_trap` | `DHARAN` | 2021-08-31 | - | - | 16.0% | -93.6% | bonus@2021-08-12(pf=0.2); split@ | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C30 | `cheap_pe_trap` | `STEELXIND` | 2022-09-30 | 104.3 / -72.4 | 2.4x | 95.1% | -52.7% | split@2022-07-12(pf=0.1) | 8 | `kilo_free` | `unpredictable_macro` | significant movement in price |
| C31 | `cheap_pe_trap` | `NDL` | 2024-09-30 | 100.5 / 37.2 | 1.7x | 104.6% | -47.4% | split@2024-09-19(pf=0.1) | 13 | `kilo_free` | `one_off_exceptional` | The Company has received an Assessment Order from Income Tax Department. |
| C32 | `cheap_pe_trap` | `GENSOL` | 2025-03-28 | - | - | 11.6% | -93.8% | - | 0 | `no_pit_evidence` | `no_pit_evidence` | - |
| C33 | `cheap_pe_trap` | `HGS` | 2023-02-28 | - | - | 46.7% | -72.5% | - | 16 | `kilo_free` | `one_off_exceptional` | FY22 also includes the CAPEX for the healthcare business, whereas the CAPEX for H1FY23 includes |
| C34 | `cheap_pe_trap` | `DCMSRIND` | 2025-02-28 | 144.9 / 56.1 | 1.6x | 10.8% | -89.5% | - | 16 | `kilo_free` | `one_off_exceptional` | GST demand is raised on these transactions from July, 2017 which is contested and is adequately |
| C35 | `cheap_pe_trap` | `SADBHAV` | 2021-07-30 | 115.9 / -716.3 | 1.2x | 9.7% | -88.7% | - | 8 | `kilo_free` | `one_off_exceptional` | Voting Results Of Separate Meetings Of The Equity Shareholders, Secured Creditors And Unsecured |
| C36 | `cheap_pe_trap` | `GAYAPROJ` | 2021-08-31 | 186.4 / -1341.5 | 1.1x | 19.7% | -81.1% | - | 16 | `kilo_free` | `one_off_exceptional` | Disclosures By Listed Entities Of Defaults On Payment Of Interest/ Repayment Of Principal Amoun |
| C37 | `cheap_pe_trap` | `MEDICO` | 2023-08-31 | 10.7 / 8.5 | - | 16.3% | -82.4% | - | 8 | `kilo_free` | `margin_shock` | Financial Results For Quarter Ended 30Th June, 2023 — Pursuant to Regulation 30 of SEBI (LODR)  |
| C38 | `cheap_pe_trap` | `GTL` | 2024-10-31 | 215.2 / -5.7 | - | 104.8% | -36.3% | - | 16 | `kilo_free` | `one_off_exceptional` | Exceptional Items include gains amounting to ₹ 7,366.34 lakhs on the sale of immovable properti |

## 3. Data-Hygiene & Feature-Engineering Takeaways for T-260

1. **Split/bonus-between-filing-and-date contamination (`T-260a` 996-row check):** **3 of 16 (`18.8%`) top cheap-forward-PE traps** were directly inflated by unadjusted splits/bonuses between the latest PIT filing `period_end` and `as_of_date`: `C29 DHARAN` (`bonus@2021-08-12 pf=0.2; split@2021-08-12 pf=0.5`), `C30 STEELXIND` (`split@2022-07-12 pf=0.1` -> `fwd_ey_1y=95.1%`), and `C31 NDL` (`split@2024-09-19 pf=0.1` -> `fwd_ey_1y=104.6%`). Additionally, **9 of 178** panel rows with `fwd_ey_1y > 1.5` are split-driven. **Fix for T-260a/b:** adjust pre-split `shares` by cumulative `adj_factor` between `period_end` and `date` (or veto `split_between_filing_and_date` rows from cheap-PE quintiles).
2. **Upstream `est_pat_1y` / `ttm_pat` scale & thin-margin overshoots:** The two largest PAT misses reflect distinct store/model bugs rather than business shocks:
   - **XBRL unit-scale leaks:** `C01 GEEKAYWIRE` (`2023-06-30`: `est_pat_1y=539,753 Cr` vs `38.5 Cr`) and `C20 IRCTC` (`2022-12-30`: `ttm_rev=82,664 Cr`, `ttm_pat=23,271 Cr`, `mcap=640 Cr` — 100x scale glitch in `results_key` + `shares`).
   - **Thin-margin PAT-over-revenue regression overshoot:** `C02 RAJESHEXPO` (`2023-10-31`: `ttm_rev=375,881 Cr`, `ttm_pat=1,470 Cr` [0.39% margin], yet `est_pat_1y=38,863 Cr` — 26x trailing PAT). Cap/shrink `est_pat_1y` relative to own trailing margin (not cross-sectional `PAT/Rev`).
3. **Dominant fundamental driver = `one_off_exceptional` (`17 / 28` resolved = `60.7%`):** Base-year PAT inflated by exceptional gains/demergers/disposals (`RAYMOND`, `KESORAMIND`, `GTL` ₹73.66 Cr property sale, `HGS` healthcare divestment, `JUBLPHARMA`, `VIPULLTD`) or distressed restructuring/defaults (`SADBHAV`, `GAYAPROJ`, `EMBDL`, `AGSTRA`) causes both extreme PAT forecast misses (`8`) and cheap-forward-PE traps (`8`). **Actionable veto:** strip `ExceptionalItemsBeforeTax` from trailing PAT before fitting `est_pat_1y`, and add a distress/default announcement veto from `bse_ann`.
4. **Secondary fundamental drivers = `margin_shock` (`6/28`, `21.4%`) & `unpredictable_macro` (`3/28`, `10.7%`):** Windfall taxes (`MRPL` SAED/RIC on fuel exports), OEM/metal pricing squeeze (`ALLCARGO`, `BHEL`, `COMPINFO`), and macro demand slowdown (`SHANKARA`) explain the bulk of clean non-exceptional misses.
5. **Zero paid-token guarantee:** `forward_miss_audit.py` enforces `:free` suffix and Kilo gateway hard-checks (`validate_free_kilo_model`); this production run tagged **23/25** unresolved PIT cases using free `nvidia/nemotron-3-ultra-550b-a55b:free` (cached in `D:/RealityEngine/t260/kilo_miss_cache.json`, 2 read timeouts left `unresolved`, 0 paid tokens).

---

## 4. v2 Panel Re-Audit (`D:/RealityEngine/t260_v2/miss_audit_report.md`, 6 Dec 2026)

Re-running `forward_miss_audit` on `D:/RealityEngine/t260_v2/forward_panel.parquet` (`pit_violations_blocked = 14,911`, outputs at `D:/RealityEngine/t260_v2/miss_audit_cases.csv` and `D:/RealityEngine/t260_v2/miss_audit_report.md`) confirmed that v2 eliminated the worst v1 data artifacts:
- **Pathological `fwd_ey_1y > 1.5` outliers cut `88%`:** `178` rows (v1) -> **`21`** rows (v2).
- **Split/bonus trap contamination dropped to zero:** `3/16` (`18.8%`) top traps (`DHARAN`, `STEELXIND`, `NDL`) and `9/178` extreme outliers in v1 -> **`0/38`** cases and **`0/21`** extreme outliers in v2.
- **100x XBRL scale leaks gone:** `GEEKAYWIRE` (`14,008x` PAT miss) and `IRCTC` (`24.8x` rev miss) vanished completely from top misses; `RAJESHEXPO` overshoot shrunk `~8x` (`38,862.7 Cr -> 4,968.2 Cr` est PAT, still `#1` at `129.6x` -> confirms need for `v3` own-margin scaling).
- **Free Kilo summary:** `deterministic = 5`, `nvidia/nemotron-3-ultra-550b-a55b:free = 16` (`11` cache hits, `13` live calls, `status = skipped_http_-1` after `4` consecutive `60s` gateway read timeouts, `0` paid tokens), `no_pit_evidence = 7`, `unresolved = 10` (`one_off_exceptional = 12`, `margin_shock = 4`, `volume_demand_miss = 3`, `unpredictable_macro = 2`).
