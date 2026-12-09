# T-298 W7 ontology shock propagation — 2021-2025 trials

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


## Notes

- Baseline parity vs `forecaster/score_report.json`: max |model IC diff| = 0.0000 (rerun on the <2026 panel subset; per-date ranks make this exact).
- Channels: 1 input-cost/commodity, 2 FX/trade, 3 raw quantity ratios, 4 supply-chain/sector-IO, 5 policy/logistics. Graph-shocks arm = 1+2+4+5.
- `wb_*` macro series are stamped known 2026-12-02 in the store and are therefore unusable PIT before 2026; daily/pink-sheet series are used.
