# T-298 W7 ontology shock propagation — 2021-2025 trials

Code: `reality_engine/research/ontology_propagation.py` (run `python -m reality_engine.research.ontology_propagation --workers 6`), tests `reality_engine/tests/test_ontology_propagation.py`. Outputs `D:/RealityEngine/ontology/propagation_features.parquet`, `propagation_trials.json`. Status (10 Dec): honest fail on W7 acceptance after 2 rounds; independent check 1 PASS. Known minor defect: fertilizer/urea map to missing series `dap` (1.42% of IO edge weight); `phosphate_rock` is the PIT-available fix.


Prove period only: learn-check `2021-2023`, check `2024-2025`. 2026 is never fitted, selected on, or reported (`fit_cutoff=2026-01-01`).

PIT rule on every feature: graph `known_at <= t` (dated only; undated `company_entity_edges` and 2026-09-23 `competitor_peer` never enter 2021-2025; the 12 static `sector_io` priors are their own channel), macro `known_at <= t` (`wb_*` dump stamped 2026-12-02 is PIT-dead and contributes nothing), quantities latest `known_at <= t`.

## Trial 2 — W2 with ontology vs without graph

| arm | period | model IC | W2 IC | delta IC | paired NW t | % months > W2 | delta Q5 hit | delta Q1 hit | Q5-Q1 spread |
|---|---|---|---|---|---|---|---|---|---|
| w2_plus_ontology_full | 2021-2023 | 0.2688 | 0.2907 | -0.0218 | -4.79 | 0.21 | -0.0137 | -0.0137 | 0.5622 |
| w2_plus_ontology_full | 2024-2025 | 0.4050 | 0.4048 | 0.0002 | 0.32 | 0.54 | 0.0016 | -0.0016 | 0.6740 |
| w2_plus_graph_shocks | 2021-2023 | 0.2772 | 0.2907 | -0.0135 | -2.55 | 0.29 | -0.0041 | -0.0079 | 0.5805 |
| w2_plus_graph_shocks | 2024-2025 | 0.4049 | 0.4048 | 0.0002 | -0.06 | 0.42 | -0.0013 | 0.0013 | 0.6748 |
| w2_plus_channel1_input_cost | 2021-2023 | 0.2901 | 0.2907 | -0.0005 | -0.22 | 0.51 | 0.0001 | -0.0002 | 0.5929 |
| w2_plus_channel1_input_cost | 2024-2025 | 0.4035 | 0.4048 | -0.0013 | -1.11 | 0.44 | -0.0010 | -0.0024 | 0.6690 |
| w2_plus_channel2_fx_trade | 2021-2023 | 0.2894 | 0.2907 | -0.0013 | -1.49 | 0.43 | 0.0008 | 0.0003 | 0.5885 |
| w2_plus_channel2_fx_trade | 2024-2025 | 0.4046 | 0.4048 | -0.0002 | -0.32 | 0.51 | 0.0001 | -0.0021 | 0.6723 |
| w2_plus_channel3_quantities | 2021-2023 | 0.2828 | 0.2907 | -0.0078 | -1.16 | 0.37 | -0.0045 | -0.0031 | 0.5884 |
| w2_plus_channel3_quantities | 2024-2025 | 0.4053 | 0.4048 | 0.0005 | 0.84 | 0.56 | 0.0019 | -0.0015 | 0.6725 |
| w2_plus_channel4_supply_sector | 2021-2023 | 0.2912 | 0.2907 | 0.0005 | 0.38 | 0.53 | 0.0016 | -0.0010 | 0.5916 |
| w2_plus_channel4_supply_sector | 2024-2025 | 0.4046 | 0.4048 | -0.0002 | -0.43 | 0.46 | 0.0005 | -0.0025 | 0.6695 |
| w2_plus_channel5_policy_logistics | 2021-2023 | 0.2827 | 0.2907 | -0.0080 | -0.74 | 0.36 | -0.0042 | -0.0063 | 0.5865 |
| w2_plus_channel5_policy_logistics | 2024-2025 | 0.4036 | 0.4048 | -0.0012 | -0.83 | 0.44 | -0.0009 | -0.0006 | 0.6758 |
| w2_plus_residual_ridge | 2021-2023 | 0.2885 | 0.2907 | -0.0022 | -0.42 | 0.31 | -0.0009 | 0.0007 | 0.5858 |
| w2_plus_residual_ridge | 2024-2025 | 0.3959 | 0.4048 | -0.0089 | -6.56 | 0.22 | -0.0046 | -0.0085 | 0.6487 |
| w2_plus_wf_selected | 2021-2023 | 0.2887 | 0.2907 | -0.0019 | -1.31 | 0.08 | -0.0012 | -0.0003 | 0.5854 |
| w2_plus_wf_selected | 2024-2025 | 0.3973 | 0.4048 | -0.0075 | -2.84 | 0.10 | -0.0050 | -0.0057 | 0.6563 |

## Trial 1 — W2 error prediction (top features by |IC vs error|)

| target | period | feature | mean IC vs W2 error | NW t | months |
|---|---|---|---|---|---|
| rev_8q | 2021-2023 | onto_qty_inventory_to_rev | -0.2368 | -25.22 | 13 |
| rev_8q | 2024-2025 | onto_io_downstream_demand | -0.2342 | -5.11 | 13 |
| rev_8q | 2024-2025 | onto_sec_order_momentum | -0.2321 | -12.64 | 13 |
| rev_8q | 2024-2025 | onto_qty_dev_order_inflow_6m_to_rev | 0.2133 | 4.28 | 13 |
| rev_8q | 2024-2025 | onto_qty_order_inflow_6m_to_rev | 0.1941 | 4.64 | 13 |
| rev_2q | 2024-2025 | onto_qty_order_inflow_12m_to_rev | 0.1848 | 6.39 | 24 |
| pat_4q | 2021-2023 | onto_sc_capex_shock | 0.1797 | 5.95 | 3 |
| rev_8q | 2021-2023 | onto_policy_12m | -0.1774 | -3.34 | 36 |
| rev_2q | 2024-2025 | onto_qty_dev_order_inflow_12m_to_rev | 0.1703 | 5.16 | 24 |
| rev_8q | 2024-2025 | onto_qty_dev_order_inflow_12m_to_rev | 0.1624 | 7.59 | 13 |
| pat_8q | 2021-2023 | onto_qty_order_book_to_rev | 0.1620 | 7.37 | 36 |
| rev_4q | 2021-2023 | onto_policy_12m | -0.1597 | -3.06 | 36 |
| rev_4q | 2021-2023 | onto_qty_inventory_to_rev | -0.1580 | -13.74 | 13 |
| rev_8q | 2021-2023 | onto_qty_dev_order_book_to_rev | 0.1537 | 11.15 | 36 |
| rev_4q | 2024-2025 | onto_qty_dev_order_inflow_12m_to_rev | 0.1445 | 17.92 | 24 |
| rev_8q | 2021-2023 | onto_qty_order_inflow_6m_to_rev | 0.1440 | 4.23 | 19 |
| rev_8q | 2021-2023 | onto_qty_order_inflow_12m_to_rev | 0.1439 | 2.77 | 19 |
| pat_8q | 2021-2023 | onto_qty_dev_order_book_to_rev | 0.1395 | 6.38 | 36 |
| pat_8q | 2021-2023 | onto_qty_raw_material_to_rev | -0.1346 | -7.43 | 36 |
| rev_8q | 2021-2023 | onto_qty_raw_material_to_rev | -0.1335 | -1.71 | 36 |
| rev_4q | 2024-2025 | onto_qty_order_inflow_12m_to_rev | 0.1330 | 7.73 | 24 |
| pat_4q | 2021-2023 | onto_qty_raw_material_to_rev | -0.1311 | -4.35 | 36 |
| rev_8q | 2024-2025 | onto_qty_order_inflow_12m_to_rev | 0.1295 | 5.23 | 13 |
| pat_8q | 2021-2023 | onto_qty_inventory_to_rev | -0.1254 | -11.06 | 13 |

Expanding hgb_error_model correction vs W2:

| period | model IC | W2 IC | delta IC | paired NW t |
|---|---|---|---|---|
| 2021-2023 | 0.2893 | 0.2907 | -0.0014 | -0.39 |
| 2024-2025 | 0.3947 | 0.4048 | -0.0100 | -4.84 |

Expanding ridge_error_model correction vs W2:

| period | model IC | W2 IC | delta IC | paired NW t |
|---|---|---|---|---|
| 2021-2023 | 0.2885 | 0.2907 | -0.0022 | -0.42 |
| 2024-2025 | 0.3959 | 0.4048 | -0.0089 | -6.56 |

## Trial 3 — forward excess price moves (Rank-IC / NW t / Q5-Q1)

| signal | horizon | 2021-2023 IC | NW t | spread | 2024-2025 IC | NW t | spread |
|---|---|---|---|---|---|---|---|
| onto_comm_shock_6m | 6m | 0.0143 | 0.99 | 0.0041 | -0.0210 | -1.31 | -0.0192 |
| onto_comm_shock_6m | 12m | 0.0373 | 2.14 | 0.0287 | -0.0473 | -3.36 | -0.0449 |
| onto_comm_shock_6m | 24m | 0.0523 | 2.71 | 0.1664 | -0.0517 | -6.49 | -0.0915 |
| onto_input_cost_shock_6m | 6m | 0.0220 | 0.93 | 0.0051 | -0.0047 | -0.30 | -0.0133 |
| onto_input_cost_shock_6m | 12m | 0.0139 | 0.42 | -0.0090 | -0.0216 | -0.97 | -0.0327 |
| onto_input_cost_shock_6m | 24m | 0.0331 | 1.30 | 0.1209 | -0.0350 | -1.63 | -0.0856 |
| onto_fx_shock_6m | 6m | 0.0516 | 2.01 | -0.0308 | 0.0490 | 1.28 | 0.0564 |
| onto_fx_shock_6m | 12m | -0.0037 | -0.12 | -0.1230 | 0.0673 | 1.81 | 0.0608 |
| onto_fx_shock_6m | 24m | -0.0132 | -1.45 | -0.1822 | -0.0964 | -3.83 | -0.0911 |
| onto_sc_order_shock | 6m | n/a | n/a | n/a | -0.3772 | n/a | -0.0999 |
| onto_sc_order_shock | 12m | n/a | n/a | n/a | n/a | n/a | n/a |
| onto_sc_order_shock | 24m | n/a | n/a | n/a | n/a | n/a | n/a |
| onto_sc_rev_surprise | 6m | -0.0234 | -0.87 | 0.0171 | -0.0405 | -1.19 | -0.0125 |
| onto_sc_rev_surprise | 12m | -0.0593 | -3.29 | -0.0412 | -0.0401 | -1.56 | -0.0539 |
| onto_sc_rev_surprise | 24m | -0.0277 | -1.57 | -0.1402 | -0.0167 | -0.93 | -0.0180 |
| onto_io_downstream_demand | 6m | 0.1570 | 5.06 | 0.1543 | -0.1168 | -2.96 | -0.0817 |
| onto_io_downstream_demand | 12m | 0.0781 | 2.07 | 0.2364 | -0.1519 | -3.13 | -0.1632 |
| onto_io_downstream_demand | 24m | 0.0547 | 1.49 | 0.3397 | 0.0996 | 5.27 | 0.0356 |
| onto_io_upstream_cost | 6m | 0.0364 | 1.12 | 0.0458 | -0.0458 | -2.82 | -0.0254 |
| onto_io_upstream_cost | 12m | 0.0955 | 2.51 | 0.1232 | -0.0361 | -4.80 | -0.0296 |
| onto_io_upstream_cost | 24m | 0.0423 | 1.10 | 0.1723 | 0.0083 | 1.05 | 0.0467 |
| onto_policy_6m | 6m | -0.0338 | -1.20 | -0.0531 | 0.0672 | 4.28 | 0.0457 |
| onto_policy_6m | 12m | 0.0081 | 0.26 | -0.0419 | 0.0898 | 7.42 | 0.0870 |
| onto_policy_6m | 24m | 0.0698 | 6.57 | 0.0869 | 0.0733 | 2.24 | 0.1149 |
| onto_qty_order_inflow_12m_to_rev | 6m | 0.0721 | 1.56 | 0.0918 | 0.0343 | 0.97 | 0.0398 |
| onto_qty_order_inflow_12m_to_rev | 12m | 0.0758 | 1.46 | 0.1536 | -0.0075 | -0.15 | -0.0090 |
| onto_qty_order_inflow_12m_to_rev | 24m | 0.0567 | 1.15 | 0.5392 | -0.0975 | -9.47 | -0.2246 |
| onto_qty_dev_order_inflow_12m_to_rev | 6m | 0.1260 | 3.46 | 0.1386 | 0.0790 | 2.07 | 0.0768 |
| onto_qty_dev_order_inflow_12m_to_rev | 12m | 0.1087 | 2.89 | 0.2471 | 0.0136 | 0.44 | 0.0143 |
| onto_qty_dev_order_inflow_12m_to_rev | 24m | 0.0829 | 2.49 | 0.5635 | -0.1474 | -6.11 | -0.4876 |
| onto_sec_order_momentum | 6m | -0.0327 | -0.88 | 0.0102 | -0.0659 | -2.85 | -0.0507 |
| onto_sec_order_momentum | 12m | -0.0709 | -1.41 | -0.0306 | -0.0774 | -5.40 | -0.1011 |
| onto_sec_order_momentum | 24m | -0.1139 | -1.97 | -0.2112 | -0.0832 | -6.96 | -0.1419 |
| full_rev4q_score_rev_4q | 6m | 0.0464 | 2.43 | 0.0317 | 0.0679 | 3.71 | 0.0572 |
| full_rev4q_score_rev_4q | 12m | 0.0405 | 1.83 | 0.0603 | 0.0782 | 3.68 | 0.0795 |
| full_rev4q_score_rev_4q | 24m | 0.0303 | 1.08 | 0.0736 | 0.1224 | 44.11 | 0.1977 |
| w2_rev4q_score_rev_4q | 6m | 0.0685 | 4.06 | 0.0478 | 0.0697 | 3.38 | 0.0620 |
| w2_rev4q_score_rev_4q | 12m | 0.0648 | 2.56 | 0.0861 | 0.0791 | 3.19 | 0.0859 |
| w2_rev4q_score_rev_4q | 24m | 0.0452 | 1.42 | 0.1036 | 0.1259 | 74.25 | 0.2047 |
| w2_pat4q_score_pat_4q | 6m | 0.1025 | 11.30 | 0.0896 | 0.0588 | 4.00 | 0.0496 |
| w2_pat4q_score_pat_4q | 12m | 0.1162 | 9.95 | 0.1809 | 0.0608 | 9.55 | 0.0646 |
| w2_pat4q_score_pat_4q | 24m | 0.0997 | 6.97 | 0.2819 | 0.0927 | 18.37 | 0.1489 |

## Trial 4 — shuffled-graph placebo (winning arm rewired)

Winner: `w2_plus_channel4_supply_sector` (seed 42 entity permutation; macro series and W2 baseline identical).

| period | shuffled model IC | W2 IC | delta IC | paired NW t | % months > W2 |
|---|---|---|---|---|---|
| 2021-2023 | 0.2891 | 0.2907 | -0.0016 | -0.70 | 0.41 |
| 2024-2025 | 0.4059 | 0.4048 | 0.0011 | 0.31 | 0.50 |

## Verdict (accept reading)

Mean across all 6 targets: no arm beats W2 on both halves (`w2_plus_channel4_supply_sector` is closest, +0.0005 / -0.0002, i.e. a tie; the full 56-feature arm hurts 2021-2023, -0.0218). Per target, these arms beat W2 on BOTH halves:

- `w2_plus_ontology_full` / `pat_2q`: +0.0002 (2021-2023), +0.0005 (2024-2025)
- `w2_plus_channel1_input_cost` / `rev_2q`: +0.0002 (2021-2023), +0.0001 (2024-2025)
- `w2_plus_channel1_input_cost` / `rev_4q`: +0.0002 (2021-2023), +0.0004 (2024-2025)
- `w2_plus_channel2_fx_trade` / `pat_2q`: +0.0008 (2021-2023), +0.0003 (2024-2025)
- `w2_plus_channel3_quantities` / `pat_2q`: +0.0012 (2021-2023), +0.0010 (2024-2025)
- `w2_plus_channel4_supply_sector` / `rev_8q`: +0.0007 (2021-2023), +0.0015 (2024-2025)
- `w2_plus_channel4_supply_sector` / `pat_2q`: +0.0019 (2021-2023), +0.0002 (2024-2025)
- `w2_plus_channel5_policy_logistics` / `pat_2q`: +0.0015 (2021-2023), +0.0004 (2024-2025)
- `w2_plus_residual_ridge` / `rev_2q`: +0.0043 (2021-2023), +0.0014 (2024-2025)

Placebo: shuffled channel-4 deltas are -0.0016 / +0.0011 vs real +0.0005 / -0.0002 — both ≈ 0, so no material graph-link effect is detected at PIT-dated coverage (dated `supplier_customer` edges are sparse before 2026; undated links are excluded by design). Forward-price: the full-arm score does not beat the W2 rev_4q score (6m IC 0.046/0.068 vs 0.069/0.070).


## Round 2 — coverage, walk-forward selection, covered subsets, placebos

Arm `w2_plus_wf_selected`: at each scoring month `t` and target, features are selected by trailing monthly IC vs the W2 error using only months whose outcome is known at `t` (`usable_at = max known_date_<h> <= t`; |NW t| > 2, >= 12 trailing months), then a standardised ridge (alpha=200, per-date centred ranks) fitted on past known-outcome rows where a selected feature is present predicts the error. Rows with no selected feature present keep W2's score exactly. 2026 is never fitted, selected on, or reported.

Too sparse to test (median non-null companies/month 2021-2025 < 30; 18 features): `onto_fx_shock_3m` (6/mo), `onto_fx_shock_6m` (6/mo), `onto_fx_shock_12m` (6/mo), `onto_fx_export_shock` (9/mo), `onto_fx_import_shock` (10/mo), `onto_qty_capex_to_rev` (0/mo), `onto_qty_export_share` (9/mo), `onto_qty_import_share` (10/mo), `onto_qty_net_fx_share` (6/mo), `onto_qty_top_customer_share` (4/mo), `onto_qty_dev_capex_to_rev` (0/mo), `onto_qty_dev_export_share` (9/mo), `onto_qty_dev_import_share` (10/mo), `onto_qty_dev_net_fx_share` (6/mo), `onto_qty_dev_top_customer_share` (4/mo), `onto_sc_order_shock` (5/mo), `onto_sc_capex_shock` (0/mo), `onto_logistics_trade` (6/mo).

### Coverage by feature and year (2019-2025)

| feature | year | share non-null | companies | median companies/mo | months >=20 | months >=30 |
|---|---|---|---|---|---|---|
| onto_comm_shock_3m | 2019 | 0.2103 | 163 | 104.0 | 12 | 12 |
| onto_comm_shock_6m | 2019 | 0.2103 | 163 | 104.0 | 12 | 12 |
| onto_comm_shock_12m | 2019 | 0.2103 | 163 | 104.0 | 12 | 12 |
| onto_comm_shock_z_6m | 2019 | 0.2103 | 163 | 104.0 | 12 | 12 |
| onto_input_cost_shock_3m | 2019 | 0.0213 | 17 | 10.5 | 0 | 0 |
| onto_input_cost_shock_6m | 2019 | 0.0213 | 17 | 10.5 | 0 | 0 |
| onto_input_cost_shock_12m | 2019 | 0.0213 | 17 | 10.5 | 0 | 0 |
| onto_fx_shock_3m | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_fx_shock_6m | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_fx_shock_12m | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_fx_export_shock | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_fx_import_shock | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_fx_graph_shock_6m | 2019 | 0.1067 | 166 | 29.5 | 6 | 6 |
| onto_fx_geo_count | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_capex_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_inventory_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_export_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_import_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_net_fx_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_top_customer_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_capacity_utilisation_pct | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_capacity_yoy_pct | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_volume_yoy_pct | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_order_book_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_order_inflow_6m_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_order_inflow_12m_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_raw_material_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_capex_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_inventory_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_export_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_import_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_net_fx_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_top_customer_share | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_capacity_utilisation_pct | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_capacity_yoy_pct | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_volume_yoy_pct | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_order_book_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_order_inflow_6m_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_order_inflow_12m_to_rev | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_order_shock | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_rev_surprise | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_capex_shock | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_rev_yoy | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_nbr_count | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_io_upstream_cost | 2019 | 0.3367 | 234 | 174.5 | 12 | 12 |
| onto_io_downstream_demand | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sec_order_momentum | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sec_cap_util_chg | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_policy_3m | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_policy_6m | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_policy_12m | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_policy_all | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_logistics_exp | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_logistics_crude_shock | 2019 | 1.0000 | 681 | 516.0 | 12 | 12 |
| onto_logistics_trade | 2019 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_comm_shock_3m | 2020 | 0.2823 | 263 | 159.5 | 12 | 12 |
| onto_comm_shock_6m | 2020 | 0.2823 | 263 | 159.5 | 12 | 12 |
| onto_comm_shock_12m | 2020 | 0.2823 | 263 | 159.5 | 12 | 12 |
| onto_comm_shock_z_6m | 2020 | 0.2823 | 263 | 159.5 | 12 | 12 |
| onto_input_cost_shock_3m | 2020 | 0.2555 | 238 | 145.0 | 12 | 12 |
| onto_input_cost_shock_6m | 2020 | 0.2555 | 238 | 145.0 | 12 | 12 |
| onto_input_cost_shock_12m | 2020 | 0.2555 | 238 | 145.0 | 12 | 12 |
| onto_fx_shock_3m | 2020 | 0.0269 | 121 | 9.0 | 4 | 3 |
| onto_fx_shock_6m | 2020 | 0.0269 | 121 | 9.0 | 4 | 3 |
| onto_fx_shock_12m | 2020 | 0.0269 | 121 | 9.0 | 4 | 3 |
| onto_fx_export_shock | 2020 | 0.0355 | 155 | 12.0 | 4 | 3 |
| onto_fx_import_shock | 2020 | 0.0415 | 183 | 12.5 | 4 | 4 |
| onto_fx_graph_shock_6m | 2020 | 0.3943 | 420 | 210.5 | 12 | 12 |
| onto_fx_geo_count | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2020 | 0.9082 | 766 | 543.5 | 12 | 12 |
| onto_qty_capex_to_rev | 2020 | 0.1324 | 523 | 0.0 | 3 | 3 |
| onto_qty_inventory_to_rev | 2020 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_export_share | 2020 | 0.0355 | 155 | 12.0 | 4 | 3 |
| onto_qty_import_share | 2020 | 0.0415 | 183 | 12.5 | 4 | 4 |
| onto_qty_net_fx_share | 2020 | 0.0269 | 121 | 9.0 | 4 | 3 |
| onto_qty_top_customer_share | 2020 | 0.0091 | 41 | 3.5 | 1 | 0 |
| onto_qty_capacity_utilisation_pct | 2020 | 0.2190 | 205 | 122.5 | 12 | 12 |
| onto_qty_capacity_yoy_pct | 2020 | 0.1356 | 275 | 37.5 | 6 | 6 |
| onto_qty_volume_yoy_pct | 2020 | 0.0281 | 50 | 7.5 | 5 | 5 |
| onto_qty_order_book_to_rev | 2020 | 0.1386 | 137 | 75.5 | 12 | 12 |
| onto_qty_order_inflow_6m_to_rev | 2020 | 0.0145 | 23 | 8.0 | 1 | 0 |
| onto_qty_order_inflow_12m_to_rev | 2020 | 0.0145 | 23 | 8.0 | 1 | 0 |
| onto_qty_dev_raw_material_to_rev | 2020 | 0.9082 | 766 | 543.5 | 12 | 12 |
| onto_qty_dev_capex_to_rev | 2020 | 0.1324 | 523 | 0.0 | 3 | 3 |
| onto_qty_dev_inventory_to_rev | 2020 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_export_share | 2020 | 0.0355 | 155 | 12.0 | 4 | 3 |
| onto_qty_dev_import_share | 2020 | 0.0415 | 183 | 12.5 | 4 | 4 |
| onto_qty_dev_net_fx_share | 2020 | 0.0269 | 121 | 9.0 | 4 | 3 |
| onto_qty_dev_top_customer_share | 2020 | 0.0091 | 41 | 3.5 | 1 | 0 |
| onto_qty_dev_capacity_utilisation_pct | 2020 | 0.2190 | 205 | 122.5 | 12 | 12 |
| onto_qty_dev_capacity_yoy_pct | 2020 | 0.1356 | 275 | 37.5 | 6 | 6 |
| onto_qty_dev_volume_yoy_pct | 2020 | 0.0281 | 50 | 7.5 | 5 | 5 |
| onto_qty_dev_order_book_to_rev | 2020 | 0.1386 | 137 | 75.5 | 12 | 12 |
| onto_qty_dev_order_inflow_6m_to_rev | 2020 | 0.0145 | 23 | 8.0 | 1 | 0 |
| onto_qty_dev_order_inflow_12m_to_rev | 2020 | 0.0145 | 23 | 8.0 | 1 | 0 |
| onto_sc_order_shock | 2020 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_rev_surprise | 2020 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_capex_shock | 2020 | 0.0138 | 47 | 0.0 | 2 | 2 |
| onto_sc_rev_yoy | 2020 | 0.0095 | 32 | 0.0 | 2 | 1 |
| onto_sc_nbr_count | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_io_upstream_cost | 2020 | 0.3745 | 333 | 220.5 | 12 | 12 |
| onto_io_downstream_demand | 2020 | 0.0325 | 41 | 16.5 | 2 | 2 |
| onto_sec_order_momentum | 2020 | 0.1659 | 226 | 76.5 | 12 | 11 |
| onto_sec_cap_util_chg | 2020 | 0.9240 | 837 | 597.5 | 11 | 11 |
| onto_policy_3m | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_policy_6m | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_policy_12m | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_policy_all | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_logistics_exp | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_logistics_crude_shock | 2020 | 1.0000 | 846 | 599.5 | 12 | 12 |
| onto_logistics_trade | 2020 | 0.0269 | 121 | 9.0 | 4 | 3 |
| onto_comm_shock_3m | 2021 | 0.3186 | 397 | 305.0 | 12 | 12 |
| onto_comm_shock_6m | 2021 | 0.3186 | 397 | 305.0 | 12 | 12 |
| onto_comm_shock_12m | 2021 | 0.3186 | 397 | 305.0 | 12 | 12 |
| onto_comm_shock_z_6m | 2021 | 0.3186 | 397 | 305.0 | 12 | 12 |
| onto_input_cost_shock_3m | 2021 | 0.2909 | 354 | 279.0 | 12 | 12 |
| onto_input_cost_shock_6m | 2021 | 0.2909 | 354 | 279.0 | 12 | 12 |
| onto_input_cost_shock_12m | 2021 | 0.2909 | 354 | 279.0 | 12 | 12 |
| onto_fx_shock_3m | 2021 | 0.0275 | 171 | 5.5 | 5 | 4 |
| onto_fx_shock_6m | 2021 | 0.0275 | 171 | 5.5 | 5 | 4 |
| onto_fx_shock_12m | 2021 | 0.0275 | 171 | 5.5 | 5 | 4 |
| onto_fx_export_shock | 2021 | 0.0363 | 222 | 8.5 | 5 | 5 |
| onto_fx_import_shock | 2021 | 0.0407 | 258 | 8.5 | 5 | 5 |
| onto_fx_graph_shock_6m | 2021 | 0.5586 | 748 | 542.5 | 12 | 12 |
| onto_fx_geo_count | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2021 | 0.9082 | 1065 | 880.0 | 12 | 12 |
| onto_qty_capex_to_rev | 2021 | 0.2025 | 904 | 134.0 | 9 | 8 |
| onto_qty_inventory_to_rev | 2021 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_export_share | 2021 | 0.0363 | 222 | 8.5 | 5 | 5 |
| onto_qty_import_share | 2021 | 0.0407 | 258 | 8.5 | 5 | 5 |
| onto_qty_net_fx_share | 2021 | 0.0275 | 171 | 5.5 | 5 | 4 |
| onto_qty_top_customer_share | 2021 | 0.0104 | 69 | 3.0 | 2 | 2 |
| onto_qty_capacity_utilisation_pct | 2021 | 0.3183 | 401 | 309.0 | 12 | 12 |
| onto_qty_capacity_yoy_pct | 2021 | 0.3065 | 553 | 297.5 | 12 | 12 |
| onto_qty_volume_yoy_pct | 2021 | 0.0522 | 103 | 47.5 | 12 | 12 |
| onto_qty_order_book_to_rev | 2021 | 0.1808 | 215 | 179.5 | 12 | 12 |
| onto_qty_order_inflow_6m_to_rev | 2021 | 0.0285 | 43 | 26.0 | 12 | 4 |
| onto_qty_order_inflow_12m_to_rev | 2021 | 0.0285 | 43 | 26.0 | 12 | 4 |
| onto_qty_dev_raw_material_to_rev | 2021 | 0.9082 | 1065 | 880.0 | 12 | 12 |
| onto_qty_dev_capex_to_rev | 2021 | 0.2025 | 904 | 134.0 | 9 | 8 |
| onto_qty_dev_inventory_to_rev | 2021 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_export_share | 2021 | 0.0363 | 222 | 8.5 | 5 | 5 |
| onto_qty_dev_import_share | 2021 | 0.0407 | 258 | 8.5 | 5 | 5 |
| onto_qty_dev_net_fx_share | 2021 | 0.0275 | 171 | 5.5 | 5 | 4 |
| onto_qty_dev_top_customer_share | 2021 | 0.0104 | 69 | 3.0 | 2 | 2 |
| onto_qty_dev_capacity_utilisation_pct | 2021 | 0.3183 | 401 | 309.0 | 12 | 12 |
| onto_qty_dev_capacity_yoy_pct | 2021 | 0.3065 | 553 | 297.5 | 12 | 12 |
| onto_qty_dev_volume_yoy_pct | 2021 | 0.0522 | 103 | 47.5 | 12 | 12 |
| onto_qty_dev_order_book_to_rev | 2021 | 0.1808 | 215 | 179.5 | 12 | 12 |
| onto_qty_dev_order_inflow_6m_to_rev | 2021 | 0.0285 | 43 | 26.0 | 12 | 4 |
| onto_qty_dev_order_inflow_12m_to_rev | 2021 | 0.0285 | 43 | 26.0 | 12 | 4 |
| onto_sc_order_shock | 2021 | 0.0004 | 2 | 0.0 | 0 | 0 |
| onto_sc_rev_surprise | 2021 | 0.0522 | 75 | 50.0 | 11 | 11 |
| onto_sc_capex_shock | 2021 | 0.0194 | 76 | 13.5 | 5 | 3 |
| onto_sc_rev_yoy | 2021 | 0.0614 | 81 | 55.5 | 12 | 12 |
| onto_sc_nbr_count | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_io_upstream_cost | 2021 | 0.4151 | 496 | 402.0 | 12 | 12 |
| onto_io_downstream_demand | 2021 | 0.0527 | 59 | 50.0 | 12 | 12 |
| onto_sec_order_momentum | 2021 | 0.4080 | 610 | 398.5 | 12 | 12 |
| onto_sec_cap_util_chg | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_policy_3m | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_policy_6m | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_policy_12m | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_policy_all | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_logistics_exp | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_logistics_crude_shock | 2021 | 1.0000 | 1203 | 972.0 | 12 | 12 |
| onto_logistics_trade | 2021 | 0.0275 | 171 | 5.5 | 5 | 4 |
| onto_comm_shock_3m | 2022 | 0.3885 | 536 | 366.0 | 12 | 12 |
| onto_comm_shock_6m | 2022 | 0.3885 | 536 | 366.0 | 12 | 12 |
| onto_comm_shock_12m | 2022 | 0.3885 | 536 | 366.0 | 12 | 12 |
| onto_comm_shock_z_6m | 2022 | 0.3885 | 536 | 366.0 | 12 | 12 |
| onto_input_cost_shock_3m | 2022 | 0.3593 | 498 | 338.5 | 12 | 12 |
| onto_input_cost_shock_6m | 2022 | 0.3593 | 498 | 338.5 | 12 | 12 |
| onto_input_cost_shock_12m | 2022 | 0.3593 | 498 | 338.5 | 12 | 12 |
| onto_fx_shock_3m | 2022 | 0.0317 | 185 | 7.0 | 4 | 4 |
| onto_fx_shock_6m | 2022 | 0.0317 | 185 | 7.0 | 4 | 4 |
| onto_fx_shock_12m | 2022 | 0.0317 | 185 | 7.0 | 4 | 4 |
| onto_fx_export_shock | 2022 | 0.0452 | 262 | 9.0 | 5 | 4 |
| onto_fx_import_shock | 2022 | 0.0503 | 290 | 10.5 | 5 | 4 |
| onto_fx_graph_shock_6m | 2022 | 0.6709 | 931 | 660.0 | 12 | 12 |
| onto_fx_geo_count | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2022 | 0.9055 | 1153 | 922.0 | 12 | 12 |
| onto_qty_capex_to_rev | 2022 | 0.0010 | 9 | 0.0 | 0 | 0 |
| onto_qty_inventory_to_rev | 2022 | 0.1670 | 931 | 2.0 | 3 | 3 |
| onto_qty_export_share | 2022 | 0.0452 | 262 | 9.0 | 5 | 4 |
| onto_qty_import_share | 2022 | 0.0503 | 290 | 10.5 | 5 | 4 |
| onto_qty_net_fx_share | 2022 | 0.0317 | 185 | 7.0 | 4 | 4 |
| onto_qty_top_customer_share | 2022 | 0.0272 | 166 | 3.0 | 4 | 4 |
| onto_qty_capacity_utilisation_pct | 2022 | 0.3911 | 494 | 381.5 | 12 | 12 |
| onto_qty_capacity_yoy_pct | 2022 | 0.4191 | 738 | 394.5 | 12 | 12 |
| onto_qty_volume_yoy_pct | 2022 | 0.2128 | 384 | 203.5 | 12 | 12 |
| onto_qty_order_book_to_rev | 2022 | 0.2167 | 288 | 205.5 | 12 | 12 |
| onto_qty_order_inflow_6m_to_rev | 2022 | 0.0303 | 47 | 29.0 | 12 | 5 |
| onto_qty_order_inflow_12m_to_rev | 2022 | 0.0303 | 47 | 29.0 | 12 | 5 |
| onto_qty_dev_raw_material_to_rev | 2022 | 0.9055 | 1153 | 922.0 | 12 | 12 |
| onto_qty_dev_capex_to_rev | 2022 | 0.0010 | 9 | 0.0 | 0 | 0 |
| onto_qty_dev_inventory_to_rev | 2022 | 0.1670 | 931 | 2.0 | 3 | 3 |
| onto_qty_dev_export_share | 2022 | 0.0452 | 262 | 9.0 | 5 | 4 |
| onto_qty_dev_import_share | 2022 | 0.0503 | 290 | 10.5 | 5 | 4 |
| onto_qty_dev_net_fx_share | 2022 | 0.0317 | 185 | 7.0 | 4 | 4 |
| onto_qty_dev_top_customer_share | 2022 | 0.0272 | 166 | 3.0 | 4 | 4 |
| onto_qty_dev_capacity_utilisation_pct | 2022 | 0.3911 | 494 | 381.5 | 12 | 12 |
| onto_qty_dev_capacity_yoy_pct | 2022 | 0.4191 | 738 | 394.5 | 12 | 12 |
| onto_qty_dev_volume_yoy_pct | 2022 | 0.2128 | 384 | 203.5 | 12 | 12 |
| onto_qty_dev_order_book_to_rev | 2022 | 0.2167 | 288 | 205.5 | 12 | 12 |
| onto_qty_dev_order_inflow_6m_to_rev | 2022 | 0.0303 | 47 | 29.0 | 12 | 5 |
| onto_qty_dev_order_inflow_12m_to_rev | 2022 | 0.0303 | 47 | 29.0 | 12 | 5 |
| onto_sc_order_shock | 2022 | 0.0003 | 1 | 0.0 | 0 | 0 |
| onto_sc_rev_surprise | 2022 | 0.0761 | 111 | 78.5 | 12 | 12 |
| onto_sc_capex_shock | 2022 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_rev_yoy | 2022 | 0.0770 | 112 | 78.5 | 12 | 12 |
| onto_sc_nbr_count | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_io_upstream_cost | 2022 | 0.4226 | 537 | 431.0 | 12 | 12 |
| onto_io_downstream_demand | 2022 | 0.0645 | 85 | 64.0 | 12 | 12 |
| onto_sec_order_momentum | 2022 | 0.4456 | 585 | 435.5 | 12 | 12 |
| onto_sec_cap_util_chg | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_policy_3m | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_policy_6m | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_policy_12m | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_policy_all | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_logistics_exp | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_logistics_crude_shock | 2022 | 1.0000 | 1311 | 1018.5 | 12 | 12 |
| onto_logistics_trade | 2022 | 0.0317 | 185 | 7.0 | 4 | 4 |
| onto_comm_shock_3m | 2023 | 0.5314 | 826 | 567.5 | 12 | 12 |
| onto_comm_shock_6m | 2023 | 0.5314 | 826 | 567.5 | 12 | 12 |
| onto_comm_shock_12m | 2023 | 0.5314 | 826 | 567.5 | 12 | 12 |
| onto_comm_shock_z_6m | 2023 | 0.5314 | 826 | 567.5 | 12 | 12 |
| onto_input_cost_shock_3m | 2023 | 0.4863 | 747 | 521.5 | 12 | 12 |
| onto_input_cost_shock_6m | 2023 | 0.4863 | 747 | 521.5 | 12 | 12 |
| onto_input_cost_shock_12m | 2023 | 0.4863 | 747 | 521.5 | 12 | 12 |
| onto_fx_shock_3m | 2023 | 0.0268 | 203 | 4.5 | 5 | 5 |
| onto_fx_shock_6m | 2023 | 0.0268 | 203 | 4.5 | 5 | 5 |
| onto_fx_shock_12m | 2023 | 0.0268 | 203 | 4.5 | 5 | 5 |
| onto_fx_export_shock | 2023 | 0.0439 | 331 | 8.0 | 5 | 5 |
| onto_fx_import_shock | 2023 | 0.0448 | 330 | 9.0 | 5 | 5 |
| onto_fx_graph_shock_6m | 2023 | 0.7682 | 1132 | 843.5 | 12 | 12 |
| onto_fx_geo_count | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2023 | 0.9013 | 1261 | 1002.0 | 12 | 12 |
| onto_qty_capex_to_rev | 2023 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_inventory_to_rev | 2023 | 0.4020 | 1227 | 413.5 | 12 | 11 |
| onto_qty_export_share | 2023 | 0.0439 | 331 | 8.0 | 5 | 5 |
| onto_qty_import_share | 2023 | 0.0448 | 330 | 9.0 | 5 | 5 |
| onto_qty_net_fx_share | 2023 | 0.0268 | 203 | 4.5 | 5 | 5 |
| onto_qty_top_customer_share | 2023 | 0.0327 | 244 | 5.0 | 5 | 5 |
| onto_qty_capacity_utilisation_pct | 2023 | 0.4396 | 608 | 488.0 | 12 | 12 |
| onto_qty_capacity_yoy_pct | 2023 | 0.5208 | 944 | 572.0 | 12 | 12 |
| onto_qty_volume_yoy_pct | 2023 | 0.3234 | 570 | 356.5 | 12 | 12 |
| onto_qty_order_book_to_rev | 2023 | 0.2658 | 368 | 288.0 | 12 | 12 |
| onto_qty_order_inflow_6m_to_rev | 2023 | 0.0367 | 62 | 41.5 | 12 | 12 |
| onto_qty_order_inflow_12m_to_rev | 2023 | 0.0367 | 62 | 41.5 | 12 | 12 |
| onto_qty_dev_raw_material_to_rev | 2023 | 0.9013 | 1261 | 1002.0 | 12 | 12 |
| onto_qty_dev_capex_to_rev | 2023 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_inventory_to_rev | 2023 | 0.4020 | 1227 | 413.5 | 12 | 11 |
| onto_qty_dev_export_share | 2023 | 0.0439 | 331 | 8.0 | 5 | 5 |
| onto_qty_dev_import_share | 2023 | 0.0448 | 330 | 9.0 | 5 | 5 |
| onto_qty_dev_net_fx_share | 2023 | 0.0268 | 203 | 4.5 | 5 | 5 |
| onto_qty_dev_top_customer_share | 2023 | 0.0327 | 244 | 5.0 | 5 | 5 |
| onto_qty_dev_capacity_utilisation_pct | 2023 | 0.4396 | 608 | 488.0 | 12 | 12 |
| onto_qty_dev_capacity_yoy_pct | 2023 | 0.5208 | 944 | 572.0 | 12 | 12 |
| onto_qty_dev_volume_yoy_pct | 2023 | 0.3234 | 570 | 356.5 | 12 | 12 |
| onto_qty_dev_order_book_to_rev | 2023 | 0.2658 | 368 | 288.0 | 12 | 12 |
| onto_qty_dev_order_inflow_6m_to_rev | 2023 | 0.0367 | 62 | 41.5 | 12 | 12 |
| onto_qty_dev_order_inflow_12m_to_rev | 2023 | 0.0367 | 62 | 41.5 | 12 | 12 |
| onto_sc_order_shock | 2023 | 0.0047 | 9 | 5.0 | 0 | 0 |
| onto_sc_rev_surprise | 2023 | 0.0589 | 94 | 60.5 | 12 | 12 |
| onto_sc_capex_shock | 2023 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_rev_yoy | 2023 | 0.0602 | 96 | 62.0 | 12 | 12 |
| onto_sc_nbr_count | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_io_upstream_cost | 2023 | 0.4319 | 595 | 488.0 | 12 | 12 |
| onto_io_downstream_demand | 2023 | 0.0761 | 182 | 78.0 | 12 | 12 |
| onto_sec_order_momentum | 2023 | 0.4923 | 829 | 500.0 | 12 | 12 |
| onto_sec_cap_util_chg | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_policy_3m | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_policy_6m | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_policy_12m | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_policy_all | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_logistics_exp | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_logistics_crude_shock | 2023 | 1.0000 | 1425 | 1114.5 | 12 | 12 |
| onto_logistics_trade | 2023 | 0.0268 | 203 | 4.5 | 5 | 5 |
| onto_comm_shock_3m | 2024 | 0.6085 | 1040 | 852.5 | 12 | 12 |
| onto_comm_shock_6m | 2024 | 0.6085 | 1040 | 852.5 | 12 | 12 |
| onto_comm_shock_12m | 2024 | 0.6085 | 1040 | 852.5 | 12 | 12 |
| onto_comm_shock_z_6m | 2024 | 0.6085 | 1040 | 852.5 | 12 | 12 |
| onto_input_cost_shock_3m | 2024 | 0.5484 | 923 | 768.5 | 12 | 12 |
| onto_input_cost_shock_6m | 2024 | 0.5484 | 923 | 768.5 | 12 | 12 |
| onto_input_cost_shock_12m | 2024 | 0.5484 | 923 | 768.5 | 12 | 12 |
| onto_fx_shock_3m | 2024 | 0.0245 | 230 | 6.0 | 5 | 4 |
| onto_fx_shock_6m | 2024 | 0.0245 | 230 | 6.0 | 5 | 4 |
| onto_fx_shock_12m | 2024 | 0.0245 | 230 | 6.0 | 5 | 4 |
| onto_fx_export_shock | 2024 | 0.0379 | 360 | 8.5 | 5 | 5 |
| onto_fx_import_shock | 2024 | 0.0395 | 371 | 11.0 | 5 | 5 |
| onto_fx_graph_shock_6m | 2024 | 0.8078 | 1397 | 1132.5 | 12 | 12 |
| onto_fx_geo_count | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2024 | 0.8774 | 1497 | 1242.5 | 12 | 12 |
| onto_qty_capex_to_rev | 2024 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_inventory_to_rev | 2024 | 0.3796 | 1428 | 543.0 | 12 | 10 |
| onto_qty_export_share | 2024 | 0.0379 | 360 | 8.5 | 5 | 5 |
| onto_qty_import_share | 2024 | 0.0395 | 371 | 11.0 | 5 | 5 |
| onto_qty_net_fx_share | 2024 | 0.0245 | 230 | 6.0 | 5 | 4 |
| onto_qty_top_customer_share | 2024 | 0.0306 | 289 | 4.5 | 5 | 5 |
| onto_qty_capacity_utilisation_pct | 2024 | 0.4441 | 753 | 622.5 | 12 | 12 |
| onto_qty_capacity_yoy_pct | 2024 | 0.5630 | 1203 | 789.5 | 12 | 12 |
| onto_qty_volume_yoy_pct | 2024 | 0.3825 | 790 | 552.5 | 12 | 12 |
| onto_qty_order_book_to_rev | 2024 | 0.2735 | 450 | 387.5 | 12 | 12 |
| onto_qty_order_inflow_6m_to_rev | 2024 | 0.0332 | 73 | 47.0 | 12 | 12 |
| onto_qty_order_inflow_12m_to_rev | 2024 | 0.0332 | 73 | 47.0 | 12 | 12 |
| onto_qty_dev_raw_material_to_rev | 2024 | 0.8774 | 1497 | 1242.5 | 12 | 12 |
| onto_qty_dev_capex_to_rev | 2024 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_qty_dev_inventory_to_rev | 2024 | 0.3796 | 1428 | 543.0 | 12 | 10 |
| onto_qty_dev_export_share | 2024 | 0.0379 | 360 | 8.5 | 5 | 5 |
| onto_qty_dev_import_share | 2024 | 0.0395 | 371 | 11.0 | 5 | 5 |
| onto_qty_dev_net_fx_share | 2024 | 0.0245 | 230 | 6.0 | 5 | 4 |
| onto_qty_dev_top_customer_share | 2024 | 0.0306 | 289 | 4.5 | 5 | 5 |
| onto_qty_dev_capacity_utilisation_pct | 2024 | 0.4441 | 753 | 622.5 | 12 | 12 |
| onto_qty_dev_capacity_yoy_pct | 2024 | 0.5630 | 1203 | 789.5 | 12 | 12 |
| onto_qty_dev_volume_yoy_pct | 2024 | 0.3825 | 790 | 552.5 | 12 | 12 |
| onto_qty_dev_order_book_to_rev | 2024 | 0.2735 | 450 | 387.5 | 12 | 12 |
| onto_qty_dev_order_inflow_6m_to_rev | 2024 | 0.0332 | 73 | 47.0 | 12 | 12 |
| onto_qty_dev_order_inflow_12m_to_rev | 2024 | 0.0332 | 73 | 47.0 | 12 | 12 |
| onto_sc_order_shock | 2024 | 0.0062 | 12 | 9.0 | 0 | 0 |
| onto_sc_rev_surprise | 2024 | 0.0776 | 158 | 108.0 | 12 | 12 |
| onto_sc_capex_shock | 2024 | 0.0000 | 0 | 0.0 | 0 | 0 |
| onto_sc_rev_yoy | 2024 | 0.0877 | 173 | 124.5 | 12 | 12 |
| onto_sc_nbr_count | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_io_upstream_cost | 2024 | 0.4233 | 717 | 591.5 | 12 | 12 |
| onto_io_downstream_demand | 2024 | 0.1202 | 219 | 190.5 | 12 | 12 |
| onto_sec_order_momentum | 2024 | 0.7372 | 1423 | 1041.0 | 12 | 12 |
| onto_sec_cap_util_chg | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_policy_3m | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_policy_6m | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_policy_12m | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_policy_all | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_logistics_exp | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_logistics_crude_shock | 2024 | 1.0000 | 1752 | 1403.5 | 12 | 12 |
| onto_logistics_trade | 2024 | 0.0245 | 230 | 6.0 | 5 | 4 |
| onto_comm_shock_3m | 2025 | 0.6581 | 1031 | 877.5 | 12 | 12 |
| onto_comm_shock_6m | 2025 | 0.6581 | 1031 | 877.5 | 12 | 12 |
| onto_comm_shock_12m | 2025 | 0.6581 | 1031 | 877.5 | 12 | 12 |
| onto_comm_shock_z_6m | 2025 | 0.6581 | 1031 | 877.5 | 12 | 12 |
| onto_input_cost_shock_3m | 2025 | 0.5971 | 926 | 797.5 | 12 | 12 |
| onto_input_cost_shock_6m | 2025 | 0.5971 | 926 | 797.5 | 12 | 12 |
| onto_input_cost_shock_12m | 2025 | 0.5971 | 926 | 797.5 | 12 | 12 |
| onto_fx_shock_3m | 2025 | 0.0239 | 202 | 4.5 | 5 | 4 |
| onto_fx_shock_6m | 2025 | 0.0239 | 202 | 4.5 | 5 | 4 |
| onto_fx_shock_12m | 2025 | 0.0239 | 202 | 4.5 | 5 | 4 |
| onto_fx_export_shock | 2025 | 0.0399 | 329 | 7.5 | 5 | 5 |
| onto_fx_import_shock | 2025 | 0.0387 | 316 | 8.5 | 5 | 5 |
| onto_fx_graph_shock_6m | 2025 | 0.8231 | 1356 | 1110.5 | 12 | 12 |
| onto_fx_geo_count | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_qty_raw_material_to_rev | 2025 | 0.9012 | 1474 | 1209.0 | 12 | 12 |
| onto_qty_capex_to_rev | 2025 | 0.0114 | 102 | 0.5 | 2 | 2 |
| onto_qty_inventory_to_rev | 2025 | 0.3911 | 1428 | 518.5 | 12 | 12 |
| onto_qty_export_share | 2025 | 0.0399 | 329 | 7.5 | 5 | 5 |
| onto_qty_import_share | 2025 | 0.0387 | 316 | 8.5 | 5 | 5 |
| onto_qty_net_fx_share | 2025 | 0.0239 | 202 | 4.5 | 5 | 4 |
| onto_qty_top_customer_share | 2025 | 0.0339 | 277 | 9.0 | 5 | 5 |
| onto_qty_capacity_utilisation_pct | 2025 | 0.5025 | 808 | 677.5 | 12 | 12 |
| onto_qty_capacity_yoy_pct | 2025 | 0.6097 | 1190 | 819.0 | 12 | 12 |
| onto_qty_volume_yoy_pct | 2025 | 0.4529 | 846 | 619.5 | 12 | 12 |
| onto_qty_order_book_to_rev | 2025 | 0.3081 | 500 | 405.0 | 12 | 12 |
| onto_qty_order_inflow_6m_to_rev | 2025 | 0.0344 | 77 | 44.0 | 12 | 12 |
| onto_qty_order_inflow_12m_to_rev | 2025 | 0.0344 | 77 | 44.0 | 12 | 12 |
| onto_qty_dev_raw_material_to_rev | 2025 | 0.9012 | 1474 | 1209.0 | 12 | 12 |
| onto_qty_dev_capex_to_rev | 2025 | 0.0114 | 102 | 0.5 | 2 | 2 |
| onto_qty_dev_inventory_to_rev | 2025 | 0.3911 | 1428 | 518.5 | 12 | 12 |
| onto_qty_dev_export_share | 2025 | 0.0399 | 329 | 7.5 | 5 | 5 |
| onto_qty_dev_import_share | 2025 | 0.0387 | 316 | 8.5 | 5 | 5 |
| onto_qty_dev_net_fx_share | 2025 | 0.0239 | 202 | 4.5 | 5 | 4 |
| onto_qty_dev_top_customer_share | 2025 | 0.0339 | 277 | 9.0 | 5 | 5 |
| onto_qty_dev_capacity_utilisation_pct | 2025 | 0.5025 | 808 | 677.5 | 12 | 12 |
| onto_qty_dev_capacity_yoy_pct | 2025 | 0.6097 | 1190 | 819.0 | 12 | 12 |
| onto_qty_dev_volume_yoy_pct | 2025 | 0.4529 | 846 | 619.5 | 12 | 12 |
| onto_qty_dev_order_book_to_rev | 2025 | 0.3081 | 500 | 405.0 | 12 | 12 |
| onto_qty_dev_order_inflow_6m_to_rev | 2025 | 0.0344 | 77 | 44.0 | 12 | 12 |
| onto_qty_dev_order_inflow_12m_to_rev | 2025 | 0.0344 | 77 | 44.0 | 12 | 12 |
| onto_sc_order_shock | 2025 | 0.0104 | 26 | 13.5 | 1 | 0 |
| onto_sc_rev_surprise | 2025 | 0.1243 | 203 | 168.5 | 12 | 12 |
| onto_sc_capex_shock | 2025 | 0.0009 | 7 | 0.0 | 0 | 0 |
| onto_sc_rev_yoy | 2025 | 0.1281 | 207 | 171.0 | 12 | 12 |
| onto_sc_nbr_count | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_io_upstream_cost | 2025 | 0.4296 | 704 | 576.0 | 12 | 12 |
| onto_io_downstream_demand | 2025 | 0.0655 | 97 | 88.0 | 12 | 12 |
| onto_sec_order_momentum | 2025 | 0.6667 | 1292 | 867.5 | 12 | 12 |
| onto_sec_cap_util_chg | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_policy_3m | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_policy_6m | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_policy_12m | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_policy_all | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_logistics_exp | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_logistics_crude_shock | 2025 | 1.0000 | 1671 | 1341.5 | 12 | 12 |
| onto_logistics_trade | 2025 | 0.0239 | 202 | 4.5 | 5 | 4 |

WF selection activity (months with >=1 selected feature / mean #selected):

| target | 2021-2023 months | 2021-2023 mean #sel | 2024-2025 months | 2024-2025 mean #sel |
|---|---|---|---|---|
| rev_2q | 14 | 6.1 | 24 | 6.9 |
| rev_4q | 13 | 16.2 | 24 | 9.4 |
| rev_8q | 0 | 0.0 | 15 | 17.9 |
| pat_2q | 14 | 13.5 | 24 | 6.8 |
| pat_4q | 13 | 18.7 | 24 | 16.4 |
| pat_8q | 0 | 0.0 | 15 | 17.8 |

### Full-universe vs covered-subset delta IC vs W2 (mean across targets)

| arm | period | full delta IC | full NW t | covered delta IC | covered NW t | % months > W2 (covered) | companies covered | covered row share | market-cap share (exp(size) proxy) |
|---|---|---|---|---|---|---|---|---|---|
| w2_plus_ontology_full | 2021-2023 | -0.0218 | -4.79 | -0.0218 | -4.79 | 0.21 | 1621 | 1.000 | 1.000 |
| w2_plus_ontology_full | 2024-2025 | 0.0002 | 0.32 | 0.0002 | 0.32 | 0.54 | 1950 | 1.000 | 1.000 |
| w2_plus_graph_shocks | 2021-2023 | -0.0135 | -2.55 | -0.0135 | -2.55 | 0.29 | 1621 | 1.000 | 1.000 |
| w2_plus_graph_shocks | 2024-2025 | 0.0002 | -0.06 | 0.0002 | -0.06 | 0.42 | 1950 | 1.000 | 1.000 |
| w2_plus_channel1_input_cost | 2021-2023 | -0.0005 | -0.22 | 0.0023 | 0.66 | 0.55 | 886 | 0.419 | 0.467 |
| w2_plus_channel1_input_cost | 2024-2025 | -0.0013 | -1.11 | -0.0014 | -0.77 | 0.43 | 1142 | 0.633 | 0.721 |
| w2_plus_channel2_fx_trade | 2021-2023 | -0.0013 | -1.49 | -0.0013 | -1.49 | 0.43 | 1621 | 1.000 | 1.000 |
| w2_plus_channel2_fx_trade | 2024-2025 | -0.0002 | -0.32 | -0.0002 | -0.32 | 0.51 | 1950 | 1.000 | 1.000 |
| w2_plus_channel3_quantities | 2021-2023 | -0.0078 | -1.16 | -0.0078 | -1.16 | 0.37 | 1505 | 0.954 | 0.960 |
| w2_plus_channel3_quantities | 2024-2025 | 0.0005 | 0.84 | 0.0005 | 0.84 | 0.56 | 1829 | 0.958 | 0.990 |
| w2_plus_channel4_supply_sector | 2021-2023 | 0.0005 | 0.38 | 0.0005 | 0.38 | 0.53 | 1621 | 1.000 | 1.000 |
| w2_plus_channel4_supply_sector | 2024-2025 | -0.0002 | -0.43 | -0.0002 | -0.43 | 0.46 | 1950 | 1.000 | 1.000 |
| w2_plus_channel5_policy_logistics | 2021-2023 | -0.0080 | -0.74 | -0.0080 | -0.74 | 0.36 | 1621 | 1.000 | 1.000 |
| w2_plus_channel5_policy_logistics | 2024-2025 | -0.0012 | -0.83 | -0.0012 | -0.83 | 0.44 | 1950 | 1.000 | 1.000 |
| w2_plus_residual_ridge | 2021-2023 | -0.0022 | -0.42 | -0.0022 | -0.42 | 0.31 | 1621 | 1.000 | 1.000 |
| w2_plus_residual_ridge | 2024-2025 | -0.0089 | -6.56 | -0.0089 | -6.56 | 0.22 | 1950 | 1.000 | 1.000 |
| w2_plus_wf_selected | 2021-2023 | -0.0019 | -1.31 | -0.0080 | -3.14 | 0.31 | 1438 | 0.421 | 0.432 |
| w2_plus_wf_selected | 2024-2025 | -0.0075 | -2.84 | -0.0138 | -5.84 | 0.10 | 1950 | 1.000 | 1.000 |

Covered = rows where the arm's features are non-null. Arms whose builder zero-fills features (policy/logistics counts and exposure) are covered on ~every row by construction, so their covered report equals the full report; the WF arm's covered subset is per target (selected feature present). `size` is log market cap in the panel, so exp(size) is the market-cap proxy.

Placebos: no arm beat W2 on both halves (full or covered), so no round-2 placebo was triggered.

### Why the 56-feature arm lost 0.0218 IC in 2021-2023

Not a merge/alignment bug: feature keys are unique (0 duplicates), baseline and full-arm prediction keys are identical (True), and the synthetic perfect-feature test passes (a feature equal to the true W2 error beats W2 through both correction arms). The loss is overfitting/dilution plus a coverage-era shift: mean finite features per row rises from 9.3 (2019) to 22.6 (2025), so the expanding fits scored in 2021-2023 train mostly on sparse-era rows while the ridge part imputes missing centred ranks as 0 (median) and the HGB part can split on missingness itself. The damage concentrates in the long horizons (rev_4q -0.0409, rev_8q -0.0375, pat_8q -0.0246; pat_2q 0.0002), exactly where sparse quantity features (order inflow/book, inventory) dominate Trial 1 and where coverage is thinnest.

Round-2 verdict: FAIL (honest) — no arm beats W2 on both halves (full or covered) and survives both placebos. Candidates: none. No tuning was done on 2024-2025.


## Notes

- Baseline parity vs `forecaster/score_report.json`: max |model IC diff| = 0.0000 (rerun on the <2026 panel subset; per-date ranks make this exact).
- Channels: 1 input-cost/commodity, 2 FX/trade, 3 raw quantity ratios, 4 supply-chain/sector-IO, 5 policy/logistics. Graph-shocks arm = 1+2+4+5.
- `wb_*` macro series are stamped known 2026-12-02 in the store and are therefore unusable PIT before 2026; daily/pink-sheet series are used.
