"""W1 Silo B unit tests (T-270): causal basis, bitemporal TTM, guard, shares, units.

Tiny synthetic inputs only; no live data. Covers F01, F03, F07 (AR staleness/basis),
F08, F09, F12, F19 and the F22 normalizers.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research import factor_weights as fw
from reality_engine.research import forward_fundamentals_store as ffs
from reality_engine.research import info_speed as ispd
from reality_engine.research import silo_fundamentals as silo
from reality_engine.scripts.parse_nse_results_xbrl import fact_suspect


def _filings(entity, basis, ends, knowns, revs):
    return pd.DataFrame({
        "entity_id": entity, "consolidated": basis, "period_end": ends, "fy_start": "2022-04-01",
        "known_at_utc": pd.to_datetime(knowns, utc=True), "rev": revs,
        "pat": [r / 10 for r in revs], "ytd_rev": np.nan, "ytd_pat": np.nan,
        "expense": [r * 0.8 for r in revs], "fin_cost": 0.5, "dep": 0.5, "pu": 100.0, "fv": 10.0,
    })


ENDS = ["2022-06-30", "2022-09-30", "2022-12-31", "2023-03-31", "2023-06-30", "2023-09-30"]


def test_F01_causal_basis_switches_only_after_four_consolidated_periods():
    stand = _filings("e1", "Non-Consolidated", ENDS, [d + "T10:00" for d in
                     ["2022-08-10", "2022-11-10", "2023-02-10", "2023-05-10", "2023-08-10", "2023-11-10"]],
                     [10, 11, 12, 13, 14, 15])
    cons = _filings("e1", "Consolidated", ENDS[2:], [d + "T10:00" for d in
                    ["2023-02-15", "2023-05-15", "2023-08-15", "2023-11-15"]], [20, 21, 22, 23])
    fin = pd.concat([stand, cons], ignore_index=True)
    ann = fw.annotate_causal_basis(fin)
    early = ann[ann["period_end"] == "2022-12-31"]
    # At the Standalone Dec-2022 filing (Feb 10) no Consolidated period was public yet.
    assert early.loc[early["consolidated"] == "Non-Consolidated", "causal_basis_at_known"].iloc[0] == "Standalone"
    assert early.loc[early["consolidated"] == "Non-Consolidated", "served_basis"].iloc[0]
    # The later Consolidated Dec-2022 filing is not served while counts favour Standalone.
    assert not early.loc[early["consolidated"] == "Consolidated", "served_basis"].iloc[0]
    # Single-basis history still works (existing behaviour).
    only_c = fw.pick_basis(_filings("e1", "Consolidated", ENDS[:2], ["2022-08-10T10:00"] * 2, [1, 2]))
    assert len(only_c) == 2


def test_F08_bitemporal_revision_avail_and_value():
    base = _filings("e1", "Consolidated", ENDS[:4],
                    ["2022-08-10T10:00", "2022-11-10T10:00", "2023-02-10T10:00", "2023-05-10T10:00"],
                    [10, 11, 12, 13])
    rev = _filings("e1", "Consolidated", ["2022-06-30"], ["2023-06-01T10:00"], [100])  # after the Mar-2023 filing
    fin = pd.concat([base, rev], ignore_index=True)
    facts = fw.quarter_facts(fin)
    at_orig = facts[(facts["period_end"] == "2023-03-31")].sort_values("avail_date")
    # Original TTM (10+11+12+13=46) public at the Mar filing; revised TTM (100+11+12+13)
    # only from the Dec revision -- the original is never erased by keep='last'.
    assert 46.0 in at_orig["ttm_rev"].tolist()
    assert 136.0 in at_orig["ttm_rev"].tolist()
    early = at_orig[at_orig["avail_date"] <= pd.Timestamp("2023-05-20")]
    assert early.iloc[-1]["ttm_rev"] == 46.0


def test_F03_guard_blanks_trailing_ratios():
    panel = pd.DataFrame({
        "entity_id": ["A", "A"], "date": pd.to_datetime(["2024-01-31", "2024-02-29"]),
        "mcap": [100.0, 100.0], "close": [10.0, 10.0], "tr_close": [10.0, 10.0],
        "est_pat_1y": [200.0, 20.0], "est_ocf_1y": [10.0, 10.0], "est_rev_1y": [1000.0, 1000.0],
        "ttm_pat": [10.0, 10.0], "ttm_rev": [500.0, 500.0], "ttm_ocf": [5.0, 5.0],
        "ttm_op": [50.0, 50.0], "equity": [200.0, 200.0], "net_debt": [0.0, 0.0],
        "is_financial": [False, False],
    })
    out = ffs.derive_forward_valuation(ffs.derive_ratios(panel))
    assert out["fwd_valuation_guard"].iloc[0]  # |fwd ey| = 2.0 > 1.5
    for c in ["earnings_yield", "earnings_yield_recurring", "ocf_yield", "pe_ratio", "ps_ratio"]:
        assert pd.isna(out[c].iloc[0]), c
    assert not out["fwd_valuation_guard"].iloc[1]
    assert out["earnings_yield"].iloc[1] == pytest.approx(0.1)


def test_F19_share_fallback_and_op_margin_gate():
    events = pd.DataFrame(columns=["entity_id", "ex_date", "kind", "price_factor"])
    filings = pd.DataFrame({
        "entity_id": ["A"] * 3,
        "period_end": pd.to_datetime(["2024-03-31", "2024-06-30", "2024-09-30"]),
        "known": pd.to_datetime(["2024-05-10", "2024-08-10", "2024-11-10"]),
        "shares": [1e8, np.nan, 1e14],  # missing pu/fv, then a 1e6x slip
    })
    out, counts = ffs.clean_share_counts(filings, events)
    assert out["shares_clean"].tolist()[:2] == [1e8, 1e8]  # last verified served
    assert counts["last_verified_fallback"] == 1 and counts["glitch_replaced"] == 1

    panel = pd.DataFrame({"ttm_rev": [5e6, 5e7, -1e8], "ttm_rev_prev": [5e7, 5e6, 5e7],
                          "ttm_op": [1e6, 1e7, 1e7], "ttm_op_prev": [1e7, 1e6, 1e7]})
    margin, chg = ffs.op_margin_series(panel)
    assert pd.isna(margin.iloc[0]) and pd.isna(margin.iloc[2])  # < MIN_SCALE_REV / negative
    assert margin.iloc[1] == pytest.approx(0.2)


def test_F09_face_value_quarantine_and_parser_suspect():
    assert fact_suspect("FaceValueOfEquityShareCapital", 134123705.0) == 1
    assert fact_suspect("FaceValueOfEquityShareCapital", 10.0) == 0
    assert fact_suspect("PaidUpValueOfEquityShareCapital", -5.0) == 1
    assert fact_suspect("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", 22.7e6) == 1
    assert fact_suspect("PercentageOfGrossNpa", 0.02) == 1
    fin = _filings("e1", "Consolidated", ENDS[:2], ["2022-08-10T10:00", "2022-11-10T10:00"], [10, 11])
    fin["file"] = ["f1.xml", "f2.xml"]
    fin.loc[fin.index[1], "fv"] = 1e8  # share count pasted into FaceValue
    cleaned, bad, meta = ffs.quarantine_scale_glitches(fin)
    assert pd.isna(cleaned["fv"].iloc[1]) and meta["face_value_quarantined"] == 1
    assert ispd.clean_shares(pd.Series([100.0, 100.0]), pd.Series([10.0, 1e8])).tolist()[0] == 10.0


def test_F12_pick_results_causal_entity():
    rows = pd.DataFrame({
        "entity_id": ["E1"] * 2 + ["E1"] * 2, "isin": ["I-old", "I-old", "I-new", "I-new"],
        "consolidated": ["Consolidated", "Non-Consolidated", "Consolidated", "Non-Consolidated"],
        "period_start": ["2023-04-01"] * 4, "period_end": ["2023-06-30", "2023-06-30", "2024-06-30", "2024-06-30"],
        "known_at_utc": pd.to_datetime(["2023-08-01", "2023-08-03", "2024-08-01", "2024-08-03"], utc=True),
        "pat": [100.0, 90.0, 130.0, 120.0],
    })
    got = ispd.pick_results(rows).sort_values("period_end")
    # Q1-2023: only Consolidated was public on Aug 1 (Standalone followed Aug 3), so the
    # causal basis then was Consolidated. By Q1-2024 both series exist and <4 Consolidated
    # periods are public, so Standalone is causal; PAT prev matches across the ISIN
    # change because grouping is by entity, not raw ISIN.
    assert got["basis"].tolist() == ["C", "S"]
    assert got.iloc[-1]["pat"] == 120.0 and got.iloc[-1]["pat_prev"] == 90.0


def test_F07_ar_basis_prefix_and_norm_helpers():
    assert silo.basis_norm_py("standalone|consolida") == "standalone"
    assert silo.basis_norm_py("consolidated|-") == "consolidated"
    assert silo.basis_norm_py("-") == "standalone"
    assert silo.unit_norm_py("Rs in lakhs") == ("lakh", 1e5)
    assert silo.unit_norm_py("Rs Crores") == ("crore", 1e7)
    assert silo.unit_norm_py("-") == (None, None)
    assert silo.period_norm_py("FY24") == "FY24"
    assert silo.period_norm_py("2023-24") == "2023-24"
    assert silo.audited_norm_py("Un-Audited") == silo.audited_norm_py("Unaudited") == "Unaudited"
    assert silo.reporting_quarter_norm_py("Fifth quarter") == "Fourth quarter"
    assert ffs.MAX_AR_EQUITY_AGE_DAYS == 420


def test_F22_silo_norm_helpers_match_sql_domains():
    for raw, want in [("Rs million", "million"), ("in thousands", "thousand"), ("%", "percent"),
                      ("US$", "other"), ("INR", "INR")]:
        assert silo.unit_norm_py(raw)[0] == want, raw
