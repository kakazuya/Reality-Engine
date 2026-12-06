# T-260 v3-a: deterministic BSE Reg-30 event vetoes ($0 LLM tokens)

Code: `reality_engine/research/bse_reg30_vetoes.py` · Tests: `reality_engine/tests/test_bse_reg30_vetoes.py` (26 tests)
Outputs (not in git): `D:/RealityEngine/t260_v3/bse_reg30_vetoes.parquet`, `D:/RealityEngine/t260_v3/bse_veto_summary.json`
Source: `bse_ann` in `truth_2026-12-05.duckdb`, read-only. Panel keys: `D:/RealityEngine/t260_v2/forward_panel.parquet`
(identical `(entity_id, date)` keys to the v1 panel). Nothing is written to a live store.

```
python -m reality_engine.research.bse_reg30_vetoes --out D:/RealityEngine/t260_v3     # ~2.5 min, one read of bse_ann
```

## What it does

For every panel row `(entity_id, isin, date)` it answers: did a strictly causal, high-precision Reg-30 event of kind
X appear in `[date - 180d, date]`? Three classifiers plus their OR:

| Column | Meaning | Rule tags (highest severity first) |
|---|---|---|
| `veto_default_distress` | loan/NCD default, insolvency, distress | `liquidation_winding_up` 100, `cirp_admitted` 95, `loan_default_disclosure` 92, `insolvency_petition` 90, `cirp_ongoing` 85, `debt_default_text` 85, `ibc_moratorium` 85, `cirp_plan_approved` 80, `lender_recovery_action` 80, `ots_settlement` 75, `delayed_debt_payment` 70, `pledge_invocation` 70, `roc_strike_off` 70, `rating_default` 65 |
| `veto_demerger_break` | entity-continuity break (trailing financials stop being comparable) | `demerger` 80 (demerger, spin-off, hive-off, slump sale, business transfer), `composite_scheme` 75, `scheme_amalgamation` 65 |
| `veto_regulatory_tax` | adverse tax / regulator / trade-policy shock | `regulator_suspension` 70, `cci_penalty` 65, `sebi_order` 65, `usfda_action` 60, `forensic_audit` 55, `govt_duty_shock` 55 (SAED, RIC, windfall, export levies), `antidumping` 50, `gst_order` 45, `income_tax_order` 45 |
| `veto_any_reg30` | OR of the three | |
| `reg30_reason` | `"<category>:<tag>"` of the highest-severity active match (ties: default > demerger > tax); `""` if none | |

Frozen schema (`OUTPUT_COLUMNS`): `entity_id` str, `isin` str, `date` str `YYYY-MM-DD`, four bools, `reg30_reason` str.
One row per panel row (99,284 rows, 95 month-ends 2019-01-31 .. 2026-11-30), sorted by `date, entity_id, isin`.
Join key from scrip to entity is the issuer prefix (`isin[:7]`, equal to the panel `entity_id`); `bse_ann.SCRIP_CD` maps through
`bse_code_isin` + `security_master.bse_code`, with a `symbol` fallback for unmapped scrips (4,891 scrips; 2,157 of 2,307 panel
entities, 93.5%, have a BSE map; the other 6.5% can never be flagged).

## Timestamp semantics (15:30 IST)

`bse_ann.known_at_utc` is dissemination time. The panel cutoff is 15:30:00 IST of the panel date (same convention as
`forward_miss_audit.as_of_cutoff_utc`). An announcement at or before 15:30:00 IST is active on that date; one after the
close (even 15:30:01) is active only from the next session (`effective_session_date`, weekend rolls to Monday). Expiry:
active iff `cutoff - 180d <= known_at <= cutoff` (an event exactly 180 days old is still active, one second older is not).
64% of veto events (5,834 of 9,050) arrive after 15:30 IST, so this rule matters. The build self-checks every flagged
event against the window: `pit_violations = 0`. Tested at the boundary in `test_1530_boundary_inclusive_then_next_session`,
`test_180d_expiry_boundary`, `test_window_flags_applies_cutoff_and_expiry`.

`bse_ann` starts 2019-12-31, so panel dates before 2020-06-28 have a truncated lookback. They are in the parquet but
excluded (`window_complete=false`) from the monthly aggregates (78 complete months remain).

## Precision guard: what was inspected and removed

Only `NEWSSUB | HEADLINE` and `SUBCATNAME` exist in `bse_ann` (bodies are PDFs), so every rule is headline-level.
Of 1.98M announcements, 1.51M are dropped before any rule runs (SQL noise list: trading-window closures, newspaper
publications, Reg 39/74/40/7(3)/24 certificates, SAST/PIT disclosures, analyst-meet invitations, board-meeting
intimations, results, dividends, AGM/EGM/postal ballot, ESOP/allotments, director/KMP changes, mutual-fund and
new-listing categories) leaving 475k. Real false positives found on the first pass and fixed:

| First-pass false positive | Fix |
|---|---|
| Credit-rating subcategory matched every rating (12,064 hits) | text rule gated to rating-downgrade-to-`D`; Fitch "Issuer Default Rating (IDR)" excluded |
| "Disclosure of details on payment of interest ... (SEBI circular)" nil quarterly filings, "clearance of defaults", "EMI made good", "discharge and closure of bank loan" | nil/negation/cure patterns (`_NEG_DEFAULT`) |
| Company is the **bidder** in someone else's CIRP ("eligibility to participate", "resolution plan submitted to acquire X") | `text_exclude` on CIRP text rules; CIRP subcategory rows keep full recall |
| "Delay in payment of SOP fines / call money", sale-deed compensation | debt words restricted to loan/NCD/interest/principal/EMI/redemption |
| "Handover of physical possession of land", "sale of NPA to ARC" (bank as seller) | lender-recovery rule narrowed |
| RTA / registrar / auditor-firm mergers, wholly-owned-subsidiary and private-limited absorptions, capital-reduction schemes, withdrawals, clarifications, rumours | `_DEMERGER_EXCL`; amalgamation tag also needs a definitive stage (approval, sanction, NCLT order, effective/record/appointed date, swap ratio, observation letter, NOC) |
| "incl. GST" order values, GST registration/rates/refunds, certificate of appreciation, favourable/set-aside orders, TDS on dividend, income-tax refunds | tax exclusion list; stated amounts below Rs 1 crore dropped (`MIN_TAX_AMOUNT_CR`), unstated amounts kept |
| CCI **approvals** (combination clearances) | CCI rule requires penalty/order/cartel words and excludes approval words |
| NSE/BSE/SEBI "warning letters" (disclosure lapses) matched USFDA rule | USFDA rule requires FDA/facility context and excludes exchange/SEBI/PAN/name-change words |
| "Book closure notice" matched closure orders | regulatory-closure pattern needs factory/plant/unit/PCB context |

Ten random matched announcements per category (seed 7) are stored in `bse_veto_summary.json -> samples` and printed by the
CLI. Manual review of the final stored sample (seed 7): default 9/10 genuine distress events (CIRP committee outcomes, loan-default
disclosures, CARE-D rating), 1 false positive (a GAIL press release filed under a CIRP-related subcategory where the company
is a creditor, not the debtor; headline-level text cannot separate it); demerger 10/10 genuine scheme events
(observation letters, NCLT sanctions, record dates, board approvals); tax 9/10 genuine tax/regulator events, 1 marginal
(SEBI ad-interim order against an employee of a subsidiary), but materiality is unknowable at headline level (most GST/IT
disclosures carry no amount). Three more false-positive classes surfaced in this review and were fixed (unit-closure
under the "Winding-up" subcategory, MPCB "restart directions", a settled bank loan). Precision against "this event truly moved earnings" was **not** measured, only
precision against "this headline is the stated event type".

## Base rates (share of panel universe flagged, month-end, 78 complete months 2020-07 .. 2026-11)

| Veto | mean % | median % | min % | max % |
|---|---|---|---|---|
| `veto_default_distress` | 1.48 | 1.40 | 0.74 | 2.53 |
| `veto_demerger_break` | 4.77 | 4.68 | 2.81 | 7.25 |
| `veto_regulatory_tax` | 3.06 | 1.62 | 0.39 | 8.34 |
| `veto_any_reg30` | **8.99** | 8.00 | 5.78 | 14.52 |

Flagged panel rows: default 1,325, demerger 4,474, tax 3,149, any 8,629 of 99,284. The universe share is selective per
category (1.5 / 4.8 / 3.1%) but the OR is ~9%, drifting up (2020 6.8%, 2022 7.2%, 2024 10.2%, 2026 12.3%) because GST/IT
order disclosures became routine from 2024 (tax 1.0% in 2021 -> 5.7% in 2025-26). The first, unguarded draft flagged 41.8%;
the guarded v1 above is the target. Consumers who want ~5-6% can pass
`ignore_reasons=["regulatory_tax:gst_order","regulatory_tax:income_tax_order"]` to `filter_finalists_with_vetoes`
(the lowest-severity tags; a row is released only when that tag is its strongest event).

Event counts by tag (veto events, all scrips): cirp_ongoing 2,365, loan_default_disclosure 2,100, scheme_amalgamation 1,513,
gst_order 870, debt_default_text 383, demerger 340, income_tax_order 348, cirp_admitted 270, composite_scheme 217,
ots_settlement 138, insolvency_petition 135, sebi_order 76, forensic_audit 73, regulator_suspension 54, lender_recovery_action 46,
usfda_action 34, antidumping 32, pledge_invocation 25, liquidation_winding_up 13, cci_penalty 6, others <= 6.

## Causal recall on the 38-case v1/v2 miss/trap audits (flag at `as_of_date`, 180d lookback, $0 tokens)

| Audit | Cases caught (any veto) | Default | Demerger | Tax | Caught if lookback were 365d |
|---|---|---|---|---|---|
| v1 `D:/RealityEngine/t260/miss_audit_cases.csv` | **10 / 38 (26.3%)** | 1 | 7 | 2 | 13 |
| v2 `D:/RealityEngine/t260_v2/miss_audit_cases.csv` | **5 / 38 (13.2%)** | 0 | 4 | 1 | 8 |

Against a ~9% base rate that is a 2.9x (v1) and 1.5x (v2) lift on tiny samples; treat as indicative, not significant.

The 12 named shocks (all present in the v1 audit; v2 repeats 8 of them):

| Symbol | as_of | Caught by 180d vetoes? | Evidence (known_at) / why not |
|---|---|---|---|
| GLENMARK | 2025-03-28 | **yes** `regulatory_tax:gst_order` | CGST order from Joint Commissioner Palghar (2025-02-07) |
| JUBLPHARMA | 2021-06-30 | **yes** `demerger_break:demerger` | demerger announcement (2021-02-01) |
| DCMSRIND | 2025-02-28 | **yes** `demerger_break:scheme_amalgamation` | scheme of amalgamation (2024-09-17) |
| GAYAPROJ | 2021-08-31 | **yes** `default_distress:loan_default_disclosure` | default disclosure (2021-08-06) |
| NDL | 2024-09-30 | **yes** `regulatory_tax:income_tax_order` | income-tax order (2024-08-22) |
| PCJEWELLER | 2023-06-30 | no (yes at 365d) | default disclosures dated 2022-08-09 / 2022-10-27 fall just outside 180d |
| SADBHAV | 2021-07-30 | no (yes at 365d) | distress event older than 180d |
| VIPULLTD | 2024-11-29 | no (yes at 365d) | distress event older than 180d |
| MRPL | 2024-05-31 / 06-28 | no | SAED/RIC levy was July 2022 (> 365d); in-window items are only BSE/NSE fines for Reg 17 non-compliance (noise) |
| BHARTIARTL | 2023-01-31 | no | AGR "moratorium" option is not an IBC event; no matching headline |
| EMBDL | 2024-07-31 | no | no matching headline in 365d |
| NUVOCO | 2024-06-28 | no | in-window Reg-30 headlines are "please refer attachment" (body in PDF) |

**5 of 12 named shocks are caught before `as_of_date` by deterministic vetoes alone; 8 of 12 would be at 365d.**
Recall is bounded by headline-only text and `bse_ann` not carrying PDF bodies. All 38 cases are inside the `bse_ann`
period, so no case is lost to coverage.

## Diagnostic: the vetoes are not an alpha screen on their own

Within-month 12-month forward excess return (`ret_ex_12m`, 79,101 rows with a forward return; diagnostic only, never
used to build flags):

| Group | n | mean | median | in bottom quintile |
|---|---|---|---|---|
| unflagged | 72,737 | +9.3% | -5.4% | 19.98% |
| any veto | 6,364 | +10.7% | -4.3% | 19.69% |
| default | 1,128 | +26.0% | +2.0% | 20.48% |
| demerger | 3,318 | +10.6% | -6.5% | 22.42% |
| tax | 2,129 | +2.7% | -4.0% | 14.70% |

Flagged rows do **not** land in the bottom quintile more often than unflagged rows (survivorship matters: names that
defaulted and delisted have no forward return). The veto is a cheap risk/continuity gate (and a precedent-lookup for
trap audits), not a standalone negative-return predictor. Decide on the factor study, not on this table.

## Reusable pieces

- `filter_finalists_with_vetoes(finalists, vetoes=None, key="isin", ignore_reasons=())` -> `(kept, dropped)`; pure pandas,
  unknown rows are kept (count in `kept.attrs["n_missing_veto_rows"]`). Loads the parquet when `vetoes` is a path or `None`.
- `check_top_entrants_free_kilo(entrants, snippets, ...)`: second look at **unflagged** top entrants with a free Kilo
  model. Calls `validate_free_kilo_model` (`:free` suffix + `https://api.kilo.ai/api/gateway` only, else `ValueError`),
  reuses `forward_miss_audit._resolve_kilo_keys` / `_default_kilo_http_call`, never falls back to a paid endpoint, and
  stops all calls on HTTP 401/402/403/429 (rows become `skipped_after_<code>`; no key -> `skipped_no_key`). Reply JSON is
  validated (`verdict` clear|red_flag, `category`). Tested only with mocked `chat_fn`; no live call was made in T-260 v3-a.
- `classify_event(subcat, newssub, headline, category)` for one-off checks; `session_cutoff_utc`, `effective_session_date`,
  `is_active` for the timestamp contract.

## Known limits

1. Headlines only; amounts/penalty size are mostly unknown, so GST/IT flags are "an order was disclosed", not "material".
2. `cirp_ongoing` also fires on companies that appear as creditor/bidder when the exchange files the item under the
   CIRP subcategory for the wrong scrip (seen once in 10 samples).
3. Scrip->entity map uses the snapshot's current mapping; 6.5% of panel entities have no BSE map and are never flagged.
4. 180d is the spec; PCJEWELLER-style defaults fall just outside it (365d sensitivity is reported per case).
5. The tax tag share rises with disclosure habits, not necessarily with risk (see base-rate trend).

## Verification

- `REALITY_DATA_ROOT=<empty tmp> python -m pytest reality_engine/tests/test_bse_reg30_vetoes.py` -> 25 passed
  (15:30 IST boundary, 180d expiry, nil-default exclusion, scheme/demerger/tax/default triggers and false positives,
  noise subcategories, schema contract, gating helper, mocked free-Kilo incl. quota stop and non-free refusal,
  end-to-end build on a synthetic DuckDB, CLI).
- `python reality_engine/scripts/ssd_write_lint.py` -> `0 finding(s)`.
- Output write volume: one 99k-row parquet and one JSON (< 5 MB); the snapshot is only read.
