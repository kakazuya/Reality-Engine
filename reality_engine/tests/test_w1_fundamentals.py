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


# --- B_check_1 defect tests ------------------------------------------------- #

def test_B1_served_standard_columns_authoritative_no_clean_fallback():
    """Round 7: readers take the SERVED standard columns as they are. The
    info_speed clean_expr helper is gone, and ffs.load_filings on a served
    silo (ProfitLossRecurring present) ignores any *_clean columns entirely
    -- a poisoned *_clean value can no longer enter or resurrect anything."""
    assert not hasattr(ispd, "clean_expr")
    import duckdb as _dd
    ends = pd.period_range("2022-03-31", periods=4, freq="Q").end_time.normalize()
    rows = []
    for i, pe in enumerate(ends):
        rows.append({
            "file": f"f{i}.xml", "trading_isin": "INE0001", "taxonomy": "INDAS",
            "consolidated": "Standalone", "period_end": pe,
            "fy_start": pd.Timestamp("2021-04-01"),
            "known_at_utc": pe + pd.Timedelta(days=45),
            "known_at_precision": "second",
            "RevenueFromOperations": 1e8, "RevenueFromOperations_clean": 777.0,
            "RevenueFromOperations_raw": 1e8,
            "ProfitLossForPeriod": 1e7, "ProfitLossForPeriod_clean": 777.0,
            "ProfitLossRecurring": 9e6, "ytd_ProfitLossRecurring": np.nan,
            "InterestEarned": np.nan, "Expenses": 8e7, "FinanceCosts": 1e6,
            "DepreciationDepletionAndAmortisationExpense": 1e6,
            "ExceptionalItemsBeforeTax": np.nan,
            "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
            "PaidUpValueOfEquityShareCapital": 100.0, "FaceValueOfEquityShareCapital": 10.0,
            "rev_from_interest": False, "unit_quarantine": False,
            "revision_reason": "filed",
        })
    con = _dd.connect()
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("INSERT INTO isin_entity VALUES ('INE0001','INE0001')")
    con.register("_rk", pd.DataFrame(rows))
    con.execute("CREATE TABLE results_key AS SELECT * FROM _rk")
    con.execute("CREATE TABLE results_facts (file VARCHAR, concept VARCHAR, context VARCHAR, value DOUBLE)")
    sessions = pd.DatetimeIndex(pd.bdate_range("2022-01-01", "2025-12-31"))
    chosen, meta = ffs.load_filings(con, sessions)
    con.close()
    assert meta["served_by_construction"] is True
    assert (chosen["rev"] == 1e8).all() and (chosen["pat_rec"] == 9e6).all()  # served, never *_clean 777


def test_B1_silo_quarter_facts_quarantined_value_stays_nan():
    import duckdb
    con = duckdb.connect()
    ends = ENDS[:4]
    # Q1 quarantined (round 7 served form): standard column NULL, filed value
    # only in *_raw poisoned 1000 -- the raw audit column must never be read.
    df = pd.DataFrame({
        "entity_id": "e1", "consolidated": "Consolidated", "period_end": ends,
        "fy_start": "2022-04-01",
        "known_at_utc": pd.to_datetime(["2022-08-10T10:00", "2022-11-10T10:00",
                                        "2023-02-10T10:00", "2023-05-10T10:00"], utc=True),
        "RevenueFromOperations": [np.nan, 11.0, 12.0, 13.0],
        "RevenueFromOperations_raw": [1000.0, 11.0, 12.0, 13.0],
        "ProfitLossForPeriod": [np.nan, 1.1, 1.2, 1.3],
        "ProfitLossForPeriod_raw": [100.0, 1.1, 1.2, 1.3],
        "ytd_RevenueFromOperations": np.nan,
        "ytd_ProfitLossForPeriod": np.nan,
        "Expenses": 8.0, "FinanceCosts": 0.5, "DepreciationDepletionAndAmortisationExpense": 0.5,
        "PaidUpValueOfEquityShareCapital": 100.0,
        "FaceValueOfEquityShareCapital": 10.0,
    })
    con.register("rk", df)
    con.execute("CREATE TABLE results_key AS SELECT * FROM rk")
    out = silo.build_quarter_facts_from_silo(con)
    assert not (out["ttm_rev"].fillna(0) >= 100).any(), "quarantined raw revenue leaked into TTM"
    con.close()


def test_B2_results_facts_suspect_sql_matches_parser():
    import duckdb
    rows = [("FaceValueOfEquityShareCapital", 134123705.0), ("FaceValueOfEquityShareCapital", 10.0),
            ("FaceValueOfEquityShareCapital", -2.0), ("FaceValueOfEquityShareCapital", 0.2),
            ("PaidUpValueOfEquityShareCapital", -5.0), ("PaidUpValueOfEquityShareCapital", 1e9),
            ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", 22.7e6),
            ("BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations", 5.0),
            ("PercentageOfGrossNpa", 0.02), ("RevenueFromOperations", 123.0)]
    con = duckdb.connect()
    con.register("facts", pd.DataFrame(rows, columns=["concept", "value"]))
    got = con.execute(f"""SELECT concept, value, {silo.SUSPECT_CASE} AS suspect,
        CASE WHEN {silo.SUSPECT_CASE} = 1 THEN NULL ELSE value END AS value_clean FROM facts""").df()
    con.close()
    for r in got.itertuples(index=False):
        assert int(r.suspect) == fact_suspect(r.concept, r.value), r
        assert pd.isna(r.value_clean) if r.suspect else r.value_clean == r.value


def test_B3_clean_trading_isin_no_future_window_no_fiat():
    import duckdb
    filings = pd.DataFrame({
        "symbol": ["SYM", "SYM", "SYM", "XYZ"],
        "isin": ["INE000A00001", "INE000A00001", "BADISIN", "INE000A00001"],
        "trading_isin": [None, None, "INE000A00001", "INE111C00003"],
        "period_end": ["2024-06-30", "2023-06-30", "2024-06-30", "2024-06-30"],
    })
    src = duckdb.connect()
    src.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date VARCHAR, last_date VARCHAR)")
    src.execute("INSERT INTO nse_symbol_isin VALUES ('SYM', 'INE000A00001', '2024-01-01', '2024-12-31')")
    ent = {"INE000A00001": "INE000A", "INE111C00003": "INE111C"}
    out = silo._clean_trading_isin(filings, src, ent)
    src.close()
    # own ISIN mapped: authority, inside or outside the window (no future-window pick needed)
    assert out["trading_isin_clean"].iloc[0] == "INE000A00001"
    assert out["same_issuer_clean"].iloc[0] == 1.0 and out["identity_source"].iloc[0] == "own_isin"
    assert out["trading_isin_clean"].iloc[1] == "INE000A00001"
    assert out["same_issuer_clean"].iloc[1] == 1.0 and out["identity_source"].iloc[1] == "own_isin"
    # invalid filing ISIN: window pick, same stays NULL + reason, never fiat-True
    assert out["trading_isin_clean"].iloc[2] == "INE000A00001"
    assert pd.isna(out["same_issuer_clean"].iloc[2]) and out["same_issuer_clean_reason"].iloc[2] == "invalid_isin"
    assert out["identity_source"].iloc[2] == "symbol_window"
    # unknown symbol: own ISIN authority stands over a different filed trading_isin
    assert out["trading_isin_clean"].iloc[3] == "INE000A00001"
    assert out["same_issuer_clean"].iloc[3] == 1.0 and out["identity_source"].iloc[3] == "own_isin"


def test_B3_f17_trial_examples_unmapped_majority_quarantine():
    """Real trial-build patterns (9 Dec): TECILCHEM stale own ISIN, GILLETTE wrong own
    ISIN outvoted by the symbol majority, and a tie with a third entity -> quarantine."""
    import duckdb
    rows = [
        # symbol, own isin, filed trading, period_end
        ("TECILCHEM", "INE346301018", "INE014B01011", "2019-03-31"),   # stale own, unmapped
        ("GILLETTE", "INE179A01014", "INE322A01010", "2025-06-30"),    # wrong own, majority window
        ("GILLETTE", "INE322A01010", "INE322A01010", "2025-03-31"),
        ("GILLETTE", "INE322A01010", "INE322A01010", "2024-12-31"),
        ("GILLETTE", "INE322A01010", "INE322A01010", "2024-09-30"),
        ("TIECO", "INE111C00003", "INE222D00004", "2025-06-30"),       # majority is a third entity
        ("TIECO", "INE333E00005", "INE111C00003", "2025-03-31"),
        ("TIECO", "INE333E00005", "INE111C00003", "2024-12-31"),
        ("TIECO", "INE333E00005", "INE111C00003", "2024-09-30"),
        ("TIECO", "INE111C00003", "INE111C00003", "2024-06-30"),
    ]
    filings = pd.DataFrame(rows, columns=["symbol", "isin", "trading_isin", "period_end"])
    src = duckdb.connect()
    src.execute("CREATE TABLE nse_symbol_isin (symbol VARCHAR, isin VARCHAR, first_date VARCHAR, last_date VARCHAR)")
    src.executemany("INSERT INTO nse_symbol_isin VALUES (?,?,?,?)", [
        ("TECILCHEM", "INE014B01011", "2019-01-01", "2026-12-31"),
        ("GILLETTE", "INE322A01010", "2024-01-01", "2026-12-31"),
        ("TIECO", "INE222D00004", "2024-01-01", "2026-12-31"),
    ])
    ent = {"INE014B01011": "INE014B", "INE179A01014": "INE179A", "INE322A01010": "INE322A",
           "INE111C00003": "INE111C", "INE222D00004": "INE222D", "INE333E00005": "INE333E"}
    out = silo._clean_trading_isin(filings, src, ent)
    src.close()
    tec = out.iloc[0]
    assert tec["trading_isin_clean"] == "INE014B01011" and tec["identity_source"] == "symbol_window"
    assert tec["identity_reason"] == "own_isin_unmapped" and tec["same_issuer_clean"] == 0.0  # explained 0
    gil = out.iloc[1]
    assert gil["trading_isin_clean"] == "INE322A01010" and gil["identity_source"] == "symbol_window"
    assert gil["identity_reason"] == "majority_symbol_entity"
    tie = out.iloc[5]
    assert pd.isna(tie["trading_isin_clean"]) and tie["identity_source"] == "quarantine"
    assert bool(tie["identity_quarantined"]) and tie["identity_reason"] == "identity_conflict"
    assert pd.isna(tie["same_issuer_clean"]) and tie["same_issuer_clean_reason"] == "unresolved"


def test_B4_freshness_carries_run_id_and_source():
    import duckdb
    from reality_engine.scripts.snapshot_research_tables import add_freshness
    con = duckdb.connect()
    con.execute("CREATE TABLE t (known_at_utc TIMESTAMP)")
    con.execute("INSERT INTO t VALUES ('2026-12-01')")
    add_freshness(con, log=lambda m: None, run_id="run-xyz")
    cols = {r[0] for r in con.execute("DESCRIBE freshness").fetchall()}
    assert {"run_id", "source"} <= cols
    assert con.execute("SELECT run_id, source FROM freshness WHERE table_name='t'").fetchone() == \
        ("run-xyz", "snapshot_research_tables:add_freshness")
    con.close()


def test_B5_ar_equity_uses_causal_basis_at_avail_date():
    ar = pd.DataFrame({
        "entity_id": ["A", "B"], "fiscal_year": ["2021-03-31", "2021-03-31"],
        "item": ["Total equity", "Total equity"], "value": [500.0, 500.0],
        "unit": ["Rs crore", "Rs crore"], "period": ["FY21", "FY21"],
        "basis": ["consolidated", "consolidated"], "value_check": ["page", "page"],
        "avail_date": pd.to_datetime(["2021-08-01", "2021-08-01"]),
    })
    # A is Consolidated-causal by the AR date; B switches only in 2022, so its
    # consolidated AR must be rejected in 2021 (the old last-basis pick accepted it).
    timeline = pd.DataFrame({
        "entity_id": ["A", "A", "B", "B"],
        "avail_date": pd.to_datetime(["2021-01-01", "2021-07-01", "2021-01-01", "2022-01-01"]),
        "basis": ["Standalone", "Consolidated", "Standalone", "Consolidated"],
    })
    reference = pd.DataFrame(columns=["entity_id", "equity", "avail_date"])
    paid_up = pd.DataFrame({"entity_id": ["A", "B"], "pu": [1e9, 1e9],
                            "avail_date": pd.to_datetime(["2021-02-01"] * 2)})
    out, meta = ffs.ar_equity_points(ar, timeline, reference, paid_up)
    assert out["entity_id"].tolist() == ["A"]
    assert meta["rows_basis_matched"] == 1


def test_B5_share_fallback_bounded_and_corporate_action_adjusted():
    assert ffs.MAX_SHARE_FALLBACK_DAYS == 400
    events = pd.DataFrame({"entity_id": ["A"], "ex_date": pd.to_datetime(["2024-06-15"]),
                           "kind": ["split"], "price_factor": [0.1]})  # shares x10
    filings = pd.DataFrame({
        "entity_id": ["A", "A", "C", "C"],
        "period_end": pd.to_datetime(["2024-03-31", "2024-06-30", "2024-03-31", "2025-06-30"]),
        "known": pd.to_datetime(["2024-05-10", "2024-08-10", "2024-05-10", "2025-08-10"]),
        "shares": [1e8, np.nan, 1e8, np.nan],
    })
    out, counts = ffs.clean_share_counts(filings, events)
    a_jun = out[(out["entity_id"] == "A")].iloc[1]
    assert a_jun["shares_clean"] == pytest.approx(1e9)  # 1e8 adjusted x10 for the split before period_end
    assert a_jun["shares_basis"] == pd.Timestamp("2024-06-30")
    assert pd.isna(out[(out["entity_id"] == "C")].iloc[1]["shares_clean"])  # 456d stale: expired
    assert counts["last_verified_fallback"] == 1 and counts["fallback_expired"] == 1


def test_basis_family_tolerates_null_consolidated():
    """Full-data defect found by the trial build (9 Dec): NULL/NA `consolidated` must not crash, and counts as Standalone."""
    import pandas as pd

    from reality_engine.research import factor_weights as fw

    out = fw.basis_family(pd.DataFrame({"consolidated": ["Consolidated", None, "Standalone", pd.NA]}))
    assert out.tolist() == ["Consolidated", "Standalone", "Standalone", "Standalone"]


# --- Round 2 (trial full build residuals) ----------------------------------- #

def test_B6_f08_integrated_filings_backfilled_revision_chain():
    """Trial group INE685A 2026-09-30 Consolidated: 3 integrated filings with NULL
    known_at left 3 'open' revisions. Filenames date them; order is (known, file)."""
    import duckdb
    files = ["INTEGRATED_FILING_INDAS_1745044_23102026081509_WEB.xml",
             "INTEGRATED_FILING_INDAS_1745043_23102026081504_WEB.xml",
             "INTEGRATED_FILING_INDAS_1744988_23102026072530_WEB.xml",
             "IF_INS_COM_IND_AS_19799_WebXMLFile_20261020_191249443.xml"]
    df = pd.DataFrame({
        "file": files, "trading_isin": "INE685A01000", "consolidated": ["Consolidated"] * 3 + ["Non-Consolidated"],
        "audited": "Unaudited", "period_end": ["2026-09-30"] * 4, "fy_start": "2026-04-01",
        "known_at_utc": [None] * 4, "known_at_precision": [None] * 4,
        "RevenueFromOperations": [10.0, 11.0, 12.0, 13.0], "ProfitLossForPeriod": [1.0, 1.1, 1.2, 1.3],
        "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
        "Expenses": 8.0, "FinanceCosts": 0.5, "DepreciationDepletionAndAmortisationExpense": 0.5,
        "PaidUpValueOfEquityShareCapital": 100.0, "FaceValueOfEquityShareCapital": 10.0,
        "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations": 1.0,
    })
    src = duckdb.connect()
    src.register("rk_src", df)
    src.execute("CREATE TABLE results_key AS SELECT * FROM rk_src")
    ent_map = pd.DataFrame({"isin": ["INE685A01000"], "entity_id": ["INE685A"]})
    rk, _log, _line_state = silo._results_key_transform(src, ent_map, None)
    src.close()
    cons = rk[rk["basis_family"] == "Consolidated"].sort_values("revision_no")
    assert cons["known_at_utc"].notna().all()  # backfilled from filename (IST -> UTC)
    assert cons["file"].tolist()[0].endswith("072530_WEB.xml")  # earliest filename first
    assert cons["is_latest_revision"].sum() == 1 and bool(cons["is_latest_revision"].iloc[-1])
    assert cons["superseded_at_utc"].iloc[0] == cons["known_at_utc"].iloc[1]
    assert pd.isna(cons["superseded_at_utc"].iloc[-1])  # only the latest stays open
    assert rk["is_latest_revision"].groupby([rk["entity_id"], rk["period_end"], rk["basis_family"]]).sum().eq(1).all()
    # One-clock convention (B_check_3 defect 3): INTEGRATED filename stamps
    # backfill at stamp +06:30 (the snapshot's dated-row conversion); other
    # families at true IST->UTC (stamp -05:30).
    integ_first = cons.sort_values("revision_no")["known_at_utc"].iloc[0]
    assert integ_first == pd.Timestamp("2026-10-23 13:55:30", tz="UTC")  # 07:25:30 + 06:30
    if_file = rk[rk["file"].str.startswith("IF_")]["known_at_utc"].iloc[0]
    assert if_file == pd.Timestamp("2026-10-20 13:42:49", tz="UTC")  # 19:12:49 IST -> UTC
    assert silo._filename_known_utc("INTEGRATED_FILING_X_23102026081509_WEB.xml") == pd.Timestamp("2026-10-23 14:45:09")


# --- Round 3 (B_check_3): causal scale cleaning ---------------------------- #

def _scale_filings(revs, pats, exps, deps=None, fcs=None):
    """One Consolidated series; known = period_end + 45d (10:00 UTC)."""
    n = len(revs)
    ends = []
    y, m = 2022, 3
    for _ in range(n):
        ends.append(pd.Timestamp(y, m, 28) + pd.offsets.MonthEnd(0))
        m += 3
        if m > 12:
            m -= 12
            y += 1
    ends = pd.DatetimeIndex(ends)
    return pd.DataFrame({
        "entity_id": "E", "basis": "Consolidated", "period_end": ends,
        "fy_start": "2021-04-01",
        "known_at_utc": pd.to_datetime((ends + pd.Timedelta(days=45)).strftime("%Y-%m-%dT10:00"), utc=True),
        "file": [f"f{i}.xml" for i in range(n)],
        "rev": revs, "pat": pats, "ytd_rev": np.nan, "ytd_pat": np.nan,
        "expense": exps,
        "dep": deps if deps is not None else [1e6] * n,
        "fin_cost": fcs if fcs is not None else [1e6] * n,
        "pu": 100.0, "fv": 10.0,
    })


def _cleaned(revs, pats, exps, deps=None, fcs=None):
    out, _bad, _meta = ffs.quarantine_scale_glitches(_scale_filings(revs, pats, exps, deps, fcs))
    return out.sort_values("period_end").reset_index(drop=True)


def test_B7_causal_scale_clean_trial_examples():
    """Real trial patterns under the causal cleaner (B_check_3/4): INE160H
    paise spike quarantined (neighbours untouched), INE093B lakhs dip
    quarantined as a same-filing unit slip (round 4: never rescaled),
    INE147P genuine shifts kept (never rescaled), INE126M restart kept."""
    # INE160H Standalone spike (trial silo latest series, 2020-06-30 prints 2.78e12)
    out = _cleaned([1.18947e8, 1.25954e8, 9.5114e7, 1.24687e8, 9.8267e7, 2.778105e12, 3.4648e7, 6.9723e7, 5.6021e7],
                   [4.9804e7, 3.128e6, 1.746e6, -5.08e6, 3.3099e7, -9.977501e11, -6.548e6, 1.1564e7, 1.8801e7],
                   [8.3718e7, 1.25611e8, 1.13668e8, 1.44211e8, 1.15199e8, 3.866817e12, 4.4973e7, 5.9705e7, 6.2544e7],
                   deps=[1.1429e7, 1.2039e7, 1.2039e7, 1.2039e7, 1.2039e7, 1.203922e12, 1.2039e7, 1.2039e7, 1.2039e7],
                   fcs=[4.127e6, 2.833e6, 2.436e6, 1.011e6, 9.02e5, 9.85307e10, 9.75e5, 9.95e5, 1.118e6])
    assert pd.isna(out["rev"].iloc[5]) and out["rev_suspect_reason"].iloc[5] == "unconfirmed_expired"  # round 5: expired after 2 disagreeing later values
    assert (out["rev_scale_fix"].fillna(0) == 0).all()
    assert out["rev"].iloc[4] == 9.8267e7 and out["rev"].iloc[6] == 3.4648e7  # neighbours untouched
    # INE093B Consolidated lakhs dip (2018-12-31 prints 1.0e4; every flow line /1e5)
    out = _cleaned([8.26639e8, 1.006763e9, 1.0e4, 8.29196e8, 9.14396e8],
                   [-2.46874e8, -1.93092e8, 0.0, -2.24438e8, -4.56908e8],
                   [1.089591e9, 1.227807e9, 1.2e4, 1.077889e9, 1.129812e9],
                   deps=[9.4887e7, 8.3872e7, 1000.0, 8.344e7, 6.8616e7],
                   fcs=[1.3874e8, 1.44067e8, 1000.0, 1.46014e8, 1.41583e8])
    # Round 4 (no rescale): every flow line sat /1e5 in this filing (a unit
    # factor), so the slip is confirmed as a slip and revenue is quarantined,
    # never multiplied back. Original stays in the raw series (this test's
    # input); the decade ratio is recorded in rev_suspect_factor.
    assert out["rev_suspect_reason"].iloc[2] == "scale_suspect_unit_slip"
    assert pd.isna(out["rev"].iloc[2]) and out["rev_scale_fix"].isna().all()
    assert 10 ** -5.15 < out["rev_suspect_factor"].iloc[2] < 10 ** -4.85
    assert pd.isna(out["rev_valid_from_utc"].iloc[2])  # quarantined: never served
    assert out["rev"].iloc[1] == 1.006763e9 and out["rev"].iloc[3] == 8.29196e8  # neighbours untouched
    # INE147P Consolidated: tiny era, genuine jump, then genuine downsized era. Nothing rescaled.
    out = _cleaned([2.413e6, 2.4e6, 2.4e6, 2.4e6, 2.4e6, 2.4e6, 1.6e6, 1.759298e9, 6.120506e9, 6.199973e9,
                    7.608174e9, 6.769913e9, 7.466437e9, 8.258209e9, 9.052343e9, 7.37e7, 7.463e7, 7.4356e7, 1.3778e8],
                   [-8.8332e7, -2.03424e8, -6.0475e8, -6.1732e7, -7.4878e7, -6.7823e7, -8.2569e7, 6.630427e9,
                    5.610598e9, 1.71517e8, 2.015466e9, 1.131054e9, 5.39626e8, 1.044786e9, 2.266633e9,
                    4.15398e8, 5.44912e8, 1.010533e9, 9.84895e8],
                   [9.0879e7, 2.04715e8, 6.05748e8, 6.3877e7, 7.7022e7, 7.0068e7, 8.5208e7, 4.7556e7,
                    3.860763e9, 5.766329e9, 2.701694e9, 5.326493e9, 6.157748e9, 6.847699e9, 6.064529e9,
                    4.698e6, 4.535e6, 4.695e6, 4.932e6],
                   deps=[0.0, 0.0, -4.27463e8, 0.0, 0.0, 0.0, 0.0, 0.0, 2.92768e8, 4.52194e8, 1.501394e9,
                         7.16329e8, 7.21586e8, 7.22586e8, 6.40447e8, 5000.0, 5000.0, 5000.0, 5000.0],
                   fcs=[1.14468e8, 1.18318e8, 1.20981e8, 1.24981e8, 1.30573e8, 1.34971e8, 1.36458e8, 4.5327e7,
                        3.34243e8, 3.87763e8, 3.20203e8, 3.09667e8, 3.17206e8, 1.98158e8, 3.17329e8,
                        3.697e6, 3.737e6, 3.738e6, 3.697e6])
    assert (out["rev_scale_fix"].fillna(0) == 0).all()  # genuine shifts never rescaled
    assert out["rev"].iloc[7] == 1.759298e9  # jump from tiny base kept as filed
    assert out["rev_suspect_reason"].iloc[15] == "confirmed_new_level"
    assert out["rev_valid_from_utc"].iloc[15] == out["known_at_utc"].iloc[16]  # bitemporal acceptance
    assert out["rev"].iloc[15] == 7.37e7 and out["rev"].iloc[17] == 7.4356e7
    # INE126M Consolidated restart after shutdown (revenue series from trial; other lines held flat)
    restart = [4.26312e8, 5.03637e8, 5.86418e8, 6.05e8, 5.924e8, 4.709e8, 4.339e8, 3.588e8, 4.49e8, 4.429e8,
               3.252e8, 4.021e8, 4.446e8, 4.336e8, 1.4e6, -3e5, 0.0, 0.0, 2.4e6, 0.0, -2.2e6, 0.0, 0.0,
               2.3627e9, 9.696e8, 4.0853e9, 3.593e9]
    out = _cleaned(restart, [1e7] * len(restart), [2e8] * len(restart))
    assert (out["rev_scale_fix"].fillna(0) == 0).all()
    assert out["rev"].iloc[23] == 2.3627e9 and out["rev"].iloc[24] == 9.696e8  # restart level kept


def test_B7_ine065j_tiny_quarters_not_flipped():
    """Real INE065J: 14 tiny quarters (~2.5e5) then a genuine jump to 2.6e8/4.4e9.
    The old neighbour snap flipped the last 4 tiny quarters x1000 (B_check_3)."""
    tiny = [2.5e5, 2.75e5, 2.9e5, 2.85e5, 2.95e5, 3.05e5, 2.47e5, 2.29e5, 2.43e5, 2.97e5,
            2.74e5, 2.53e5, 2.93e5, 2.55e5]
    revs = tiny + [2.6012e8, 4.387629e9, 3.755843e9]
    out = _cleaned(revs, [-5e4] * len(revs), [3e5] * 14 + [2.58787e8, 4.380182e9, 3.756209e9])
    assert out["rev"].tolist() == revs  # every value served exactly as filed
    assert (out["rev_scale_fix"].fillna(0) == 0).all()
    assert not out["rev_suspect_reason"].eq("scale_suspect_unconfirmed").any()


def test_B8_genuine_persistent_shift_patterns():
    """The checker's synthetic genuine patterns: persistent shifts >=316x at
    mid/end/start, shell->operational, collapse and an isolated spike must
    never be rescaled (old snap altered 8/8). PAT/expense stay flat here, so
    no same-filing scale evidence exists; shifts confirm as genuine."""
    flat_pat = lambda n: [1e7] * n
    flat_exp = lambda n: [8e7] * n
    patterns = {
        "100x_mid": [1e8] * 6 + [1e10] * 4,
        "500x_mid": [1e8] * 6 + [5e10] * 4,
        "1000x_mid": [1e8] * 6 + [1e11] * 4,
        "collapse_1000x": [1e8] * 6 + [1e5] * 4,
        "shell_to_operational_500x": [1e5] * 5 + [5e7] * 5,
        "end_shift_1000x": [1e8] * 8 + [1e11] * 2,
        "start_shift": [1e5] * 2 + [1e8] * 8,
    }
    for name, revs in patterns.items():
        out = _cleaned(revs, flat_pat(len(revs)), flat_exp(len(revs)))
        assert (out["rev_scale_fix"].fillna(0) == 0).all(), name
        assert out["rev"].tolist() == [float(r) for r in revs], name
        assert set(out["rev_suspect_reason"]) <= {"accepted", "confirmed_new_level"}, name
    # Isolated spike: only the spike is quarantined, neighbours untouched.
    revs = [1e8] * 4 + [1e11] + [1e8] * 4
    out = _cleaned(revs, flat_pat(len(revs)), flat_exp(len(revs)))
    assert pd.isna(out["rev"].iloc[4]) and out["rev_suspect_reason"].iloc[4] == "unconfirmed_expired"  # round 5 expiry
    assert (out["rev_scale_fix"].fillna(0) == 0).all()
    assert out["rev"].iloc[3] == 1e8 and out["rev"].iloc[5] == 1e8


def test_B8_lookahead_confirmed_value_served_only_after_confirmation():
    """A value whose confirming filing arrives later must be NULL at the
    earlier as-of date and accepted only from the confirming known_at --
    at both the cleaner level and through the silo quarter_facts reader."""
    revs = [1e8] * 5 + [1e11] * 4
    out = _cleaned(revs, [1e7] * 9, [8e7] * 9)
    first_shift = out.iloc[5]
    assert first_shift["rev_suspect_reason"] == "confirmed_new_level"
    assert first_shift["rev_valid_from_utc"] == out["known_at_utc"].iloc[6] > first_shift["known_at_utc"]
    # Served-at-t semantics of the acceptance log:
    def served(row, t):
        return row["rev"] if pd.notna(row["rev_valid_from_utc"]) and row["rev_valid_from_utc"] <= t else np.nan
    assert pd.isna(served(first_shift, first_shift["known_at_utc"] + pd.Timedelta(days=1)))
    assert served(first_shift, out["known_at_utc"].iloc[6]) == 1e11
    # Through the silo reader (round 7): the served frame from serve_clean --
    # original shift row NULL, a '#v1' revision row at the confirming
    # known_at -- produces no TTM ending at the shift quarter before the
    # confirming filing's session, by construction (no valid_from gating).
    import duckdb
    from reality_engine.research import serve_clean as sc
    ends = out["period_end"].dt.strftime("%Y-%m-%d").tolist()
    raw = pd.DataFrame({
        "entity_id": "E", "basis_family": "Consolidated", "taxonomy": "INDAS",
        "consolidated": "Consolidated", "period_end": ends, "fy_start": "2021-04-01",
        "known_at_utc": out["known_at_utc"], "file": out["file"],
        "RevenueFromOperations": revs,
        "ProfitLossForPeriod": [1e7] * 9,
        "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
        "Expenses": 8e7, "FinanceCosts": 1e6, "DepreciationDepletionAndAmortisationExpense": 1e6,
        "PaidUpValueOfEquityShareCapital": 100.0, "FaceValueOfEquityShareCapital": 10.0,
    })
    served, _log = sc.serve_clean(raw)
    orig = served[served["file"] == raw["file"].iloc[5]].iloc[0]
    assert pd.isna(orig["RevenueFromOperations"]) and orig["RevenueFromOperations_raw"] == 1e11
    rev_row = served[served["revision_reason"] == "value_accepted"].iloc[0]
    assert rev_row["src_row"] == raw["file"].iloc[5] and rev_row["RevenueFromOperations"] == 1e11
    assert rev_row["known_at_utc"] == out["known_at_utc"].iloc[6]
    con = duckdb.connect()
    con.register("rk", served.drop(columns=[c for c in ("basis",) if c in served]))
    con.execute("CREATE TABLE results_key AS SELECT * FROM rk")
    facts = silo.build_quarter_facts_from_silo(con)
    con.close()
    shift_period = pd.Timestamp(ends[5])
    # The original trigger emits a NaN-TTM row at its own session (value NULL
    # by construction); only non-NaN TTM rows must wait for confirmation.
    at_shift = facts[(facts["period_end"] == shift_period) & facts["ttm_rev"].notna()]
    assert len(at_shift), "confirmation never produced a TTM for the shift quarter"
    assert at_shift["avail_date"].min() >= out["known_at_utc"].iloc[6].tz_localize(None).normalize(), (
        "TTM for shift quarter served before its confirming filing (look-ahead)")
    confirmed = facts[(facts["period_end"] == pd.Timestamp(ends[6]))]
    assert len(confirmed) and confirmed["ttm_rev"].max() > 1.5e11


def test_B8_two_line_evidence_does_not_rescale():
    """Revenue + expense alone sharing a factor is not enough to confirm a
    unit slip (round 4 needs >=3 lines at a unit factor): the era confirms
    as a genuine level shift (kept as filed, bitemporal), never rescaled."""
    revs = [1e9, 1.05e9, 1e4, 1.02e4, 9.8e3, 1.01e9, 1.03e9]
    exps = [8e8, 8.4e8, 8000.0, 8160.0, 7840.0, 8.08e8, 8.24e8]
    out = _cleaned(revs, [1e8] * 7, exps)
    assert (out["rev_scale_fix"].fillna(0) == 0).all()
    assert out["rev"].iloc[2] == 1e4 and out["rev_suspect_reason"].iloc[2] == "confirmed_new_level"
    assert out["rev_valid_from_utc"].iloc[2] == out["known_at_utc"].iloc[3]


def _scale_frame(ends, knowns, revs, pats, exps, deps=None, fcs=None, entity="E"):
    n = len(revs)
    return pd.DataFrame({
        "entity_id": entity, "basis": "Consolidated",
        "period_end": pd.to_datetime(ends),
        "fy_start": "2021-04-01",
        "known_at_utc": pd.to_datetime(knowns, utc=True),
        "file": [f"{entity}{i}.xml" for i in range(n)],
        "rev": revs, "pat": pats, "ytd_rev": np.nan, "ytd_pat": np.nan,
        "expense": exps,
        "dep": deps if deps is not None else [1e6] * n,
        "fin_cost": fcs if fcs is not None else [1e6] * n,
        "pu": 100.0, "fv": 10.0,
    })


def _assert_vf_ge_known(out, ln="rev"):
    vf = pd.to_datetime(out[f"{ln}_valid_from_utc"], utc=True, errors="coerce")
    kn = pd.to_datetime(out["known_at_utc"], utc=True, errors="coerce")
    assert not ((vf.notna()) & (vf < kn)).any(), f"{ln} valid_from earlier than own known_at"


def test_B9_lakhs_crores_era_stays_quarantined_never_rescaled():
    """Round 4: a 4-quarter era filed in lakhs against a crores-rupees base
    (every money line /1e5) is quarantined quarter by quarter. The round-3
    rescaler flipped exactly such eras (38/113 production rescales were in
    era runs >=3, B_check_4 defect 1); no number is ever invented now."""
    base_rev, base_exp, base_pat, base_dep, base_fc = 1e9, 8e8, 1e8, 1e7, 1e7
    revs = [base_rev] * 4 + [1e4, 1.02e4, 9.8e3, 1.01e4] + [base_rev] * 2
    exps = [base_exp] * 4 + [8000.0, 8160.0, 7840.0, 8080.0] + [base_exp] * 2
    pats = [base_pat] * 4 + [1000.0, 1020.0, 980.0, 1010.0] + [base_pat] * 2
    deps = [base_dep] * 4 + [100.0, 102.0, 98.0, 101.0] + [base_dep] * 2
    fcs = [base_fc] * 4 + [100.0, 102.0, 98.0, 101.0] + [base_fc] * 2
    out, _bad, meta = ffs.quarantine_scale_glitches(
        _scale_filings(revs, pats, exps, deps=deps, fcs=fcs))
    out = out.sort_values("period_end").reset_index(drop=True)
    era = out.iloc[4:8]
    assert era["rev"].isna().all()  # quarantined, never rescaled back to ~1e9
    assert (era["rev_suspect_reason"] == "scale_suspect_unit_slip").all()
    assert era["rev_valid_from_utc"].isna().all()
    assert ((era["rev_suspect_factor"] > 10 ** -5.15) & (era["rev_suspect_factor"] < 10 ** -4.85)).all()
    assert out["rev_scale_fix"].isna().all() and meta["rev_rescaled"] == 0 and meta["pat_rescaled"] == 0
    assert out["rev"].iloc[3] == base_rev and out["rev"].iloc[8] == base_rev  # bracketing quarters untouched
    _assert_vf_ge_known(out)


def test_B9_out_of_order_arrival_vf_never_before_own_known():
    """B_check_4 defect 2 synthetic: period5 filed 2024-06-10, period6 filed
    2023-11-15, both at the new level, plus an intervening period4 filing
    (2024-02-14). Round 3 set period5 vf=2023-11-15 (< known) and served
    period6 from period5's not-yet-public filing. Round 4 (known order)
    fixed the vf direction; round 5 expiry adds: period6's only possible
    confirmer arrives 208d after its known_at and after one disagreeing
    later-known filing... it is within 2 later-known values but beyond
    200 days, so period6 EXPIRES and period5 stays unconfirmed -- both NULL,
    neither ever served before its own known_at (the safe side). A variant
    with the confirmer at 2024-05-01 (168d, 2nd later-known value) confirms
    both from 2024-05-01. A late-filed earlier-period restatement likewise
    cannot be served before its own known_at."""
    ends = ["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31", "2024-03-31", "2024-06-30"]
    revs = [1e8, 1e8, 1e8, 1e8, 1e11, 1.05e11]
    for p5_known, expect in (("2024-06-10T10:00", "expired"), ("2024-05-01T10:00", "confirmed")):
        knowns = ["2023-05-15T10:00", "2023-08-14T10:00", "2023-11-14T10:00",
                  "2024-02-14T10:00", p5_known, "2023-11-15T10:00"]
        fr = _scale_frame(ends, knowns, revs, [1e7] * 6, [8e7] * 6)
        out, _bad, _meta = ffs.quarantine_scale_glitches(fr)
        out = out.sort_values("period_end").reset_index(drop=True)
        p5, p6 = out.iloc[4], out.iloc[5]
        if expect == "confirmed":
            confirm = pd.Timestamp(p5_known, tz="UTC")
            assert p5["rev_suspect_reason"] == "confirmed_new_level" and p6["rev_suspect_reason"] == "confirmed_new_level"
            assert p5["rev_valid_from_utc"] == confirm and p6["rev_valid_from_utc"] == confirm
            assert p5["rev_valid_from_utc"] >= p5["known_at_utc"] and p6["rev_valid_from_utc"] >= p6["known_at_utc"]
        else:
            assert p6["rev_suspect_reason"] == "unconfirmed_expired" and pd.isna(p6["rev"])
            assert p5["rev_suspect_reason"] == "scale_suspect_unconfirmed" and pd.isna(p5["rev"])
            assert pd.isna(p5["rev_valid_from_utc"]) and pd.isna(p6["rev_valid_from_utc"])
        # Served at 2023-12-31 (after p6's known, before p5's): both still NULL.
        asof = pd.Timestamp("2023-12-31", tz="UTC")
        served = lambda r: r["rev"] if pd.notna(r["rev_valid_from_utc"]) and r["rev_valid_from_utc"] <= asof else np.nan
        assert pd.isna(served(p5)) and pd.isna(served(p6))
        _assert_vf_ge_known(out)
    # Late restatement of an earlier period, filed after later periods:
    # judged only at its own known_at, never confirmed by earlier-known rows.
    ends2 = ["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31"]
    knowns2 = ["2023-05-15T10:00", "2024-07-01T10:00", "2023-08-14T10:00", "2023-11-14T10:00"]
    revs2 = [1e8, 1e11, 1e8, 1e8]  # period2's latest filing arrives 2024-07-01 at a new level
    fr2 = _scale_frame(ends2, knowns2, revs2, [1e7] * 4, [8e7] * 4)
    out2, _bad2, _m2 = ffs.quarantine_scale_glitches(fr2)
    out2 = out2.sort_values("period_end").reset_index(drop=True)
    late = out2.iloc[1]
    assert late["rev_suspect_reason"] == "scale_suspect_unconfirmed" and pd.isna(late["rev"])
    assert out2["rev"].iloc[2] == 1e8 and out2["rev"].iloc[3] == 1e8  # earlier-known rows untouched
    _assert_vf_ge_known(out2)


def test_B9_ine677h_era_never_rescaled():
    """Real INE677H Consolidated pattern (trial silo latest series): revenue
    falls from ~5.5e8 (2019) to ~3-8e6 (2020-2022). Round 3 rescaled the
    2020-06..2021-06 quarters x100 while the same raw level later confirmed
    genuine (B_check_4 defect 1, proven wrong). Round 4 keeps every value
    exactly as filed and confirms the new level bitemporally."""
    revs = [5.29281e8, 5.58692e8, 3.3e6, 3.96e6, 4.603e6, 4.42e6, 5.258e6, 6.186e6, 8.061e6]
    out = _cleaned(revs, [1e8] * len(revs), [5e8] * len(revs))
    assert out["rev"].tolist() == [float(r) for r in revs]
    assert out["rev_scale_fix"].isna().all()
    assert out["rev_suspect_reason"].iloc[2] == "confirmed_new_level"
    assert out["rev_valid_from_utc"].iloc[2] == out["known_at_utc"].iloc[3] > out["known_at_utc"].iloc[2]
    _assert_vf_ge_known(out)


def test_B9_accepted_value_does_not_clear_disagreeing_pending():
    """B_check_4 defect 3: a non-suspect accepted value must not clear the
    pending suspect state of an earlier value it does not agree with (the
    INE495B pattern lost a genuine shift quarter this way). It clears only
    pending values it agrees with within 0.5 decades."""
    # Disagreeing: first shift -2.52 dec (suspect), second -1.49 dec
    # (accepted, 1.03 dec away from the first) -> first stays quarantined.
    revs = [1e8] * 4 + [3e5, 3.24e6, 3.1e6]
    out = _cleaned(revs, [1e7] * len(revs), [8e7] * len(revs))
    assert pd.isna(out["rev"].iloc[4]) and out["rev_suspect_reason"].iloc[4] == "unconfirmed_expired"  # round 5 expiry
    assert out["rev"].iloc[5] == 3.24e6 and out["rev_suspect_reason"].iloc[5] == "accepted"
    # Agreeing: first shift -1.72 dec (suspect), second -1.49 dec (accepted,
    # 0.23 dec away) -> first is confirmed by it, served from its known_at.
    revs2 = [1e9] * 4 + [1.9e7, 3.236e7, 3.1e7]
    out2 = _cleaned(revs2, [1e7] * len(revs2), [8e8] * len(revs2))
    assert out2["rev"].iloc[4] == 1.9e7 and out2["rev_suspect_reason"].iloc[4] == "confirmed_new_level"
    assert out2["rev_valid_from_utc"].iloc[4] == out2["known_at_utc"].iloc[5] > out2["known_at_utc"].iloc[4]
    _assert_vf_ge_known(out)
    _assert_vf_ge_known(out2)


def test_B9_truncation_equivalence_served_values():
    """No future dependence (B_check_4 truncation proof, synthetic): for
    random as-of dates, cleaning the series truncated at known_at <= as-of
    serves exactly the full-series values gated by valid_from <= as-of.
    Raw clean values of pending rows may differ (pending -> confirmed later),
    but served values never do."""
    revs = [1e8, 1.05e8, 9.5e7, 1e8, 1e11, 1.05e11, 9.8e10, 1e11, 1e8, 3e11, 1.01e8, 1.02e8]
    fr = _scale_filings(revs, [1e7] * len(revs), [8e7] * len(revs))
    full, _b, _m = ffs.quarantine_scale_glitches(fr)
    full = full.sort_values("period_end").reset_index(drop=True)
    knowns = pd.to_datetime(full["known_at_utc"], utc=True)
    vf = pd.to_datetime(full["rev_valid_from_utc"], utc=True, errors="coerce")
    for j in (3, 5, 7, 9):
        asof = knowns.iloc[j]
        trunc = fr[pd.to_datetime(fr["known_at_utc"], utc=True) <= asof]
        t_out, _b2, _m2 = ffs.quarantine_scale_glitches(trunc)
        t_out = t_out.sort_values("period_end").reset_index(drop=True)
        mask = (vf <= asof).fillna(False).to_numpy(dtype=bool) & knowns.notna().to_numpy()
        served_full = np.where(mask, full["rev"].to_numpy(dtype=float), np.nan)
        served_full = served_full[:len(t_out)]
        assert np.allclose(served_full, t_out["rev"].to_numpy(dtype=float), equal_nan=True), f"truncation diff at row {j}"


def test_B10_rev_pending_does_not_blank_pat_per_line():
    """B_check_5 defect 1: each line's clean value depends only on its own
    judgement. A pending (later expired) revenue spike must not blank the
    same filing's accepted PAT -- in the full run or a truncated run."""
    revs = [1e8] * 3 + [1e11] + [1e8] * 2
    pats = [1e7] * 6
    out = _cleaned(revs, pats, [8e7] * 6)
    assert pd.isna(out["rev"].iloc[3]) and out["rev_suspect_reason"].iloc[3] == "unconfirmed_expired"
    assert out["pat"].iloc[3] == 1e7 and (out["pat_suspect_reason"] == "accepted").all()
    # Truncated at the spike filing's known_at: PAT served identically.
    fr = _scale_filings(revs, pats, [8e7] * 6)
    trunc = fr.iloc[:4]
    t_out, _b, _m = ffs.quarantine_scale_glitches(trunc)
    t_out = t_out.sort_values("period_end").reset_index(drop=True)
    assert t_out["pat"].iloc[3] == 1e7 and pd.isna(t_out["rev"].iloc[3])
    assert pd.notna(t_out["pat_valid_from_utc"].iloc[3])


def test_B10_pending_expires_365d_outlier_cannot_confirm():
    """B_check_5 defect 3: pending suspects expire (2 later-known judged
    values or 200 days). An agreeing value 365 days later cannot confirm the
    first; it starts its own cluster and confirms with its own neighbour."""
    ends = ["2023-03-31", "2023-06-30", "2023-09-30", "2023-12-31",
            "2024-03-31", "2024-06-30", "2024-09-30"]
    knowns = ["2023-05-15T10:00", "2023-08-14T10:00", "2023-11-14T10:00",
              "2024-02-14T10:00", "2024-05-15T10:00", "2025-05-14T10:00", "2025-08-14T10:00"]
    revs = [1e8] * 4 + [1e11, 1.05e11, 1.02e11]
    fr = _scale_frame(ends, knowns, revs, [1e7] * 7, [8e7] * 7)
    out, _bad, meta = ffs.quarantine_scale_glitches(fr)
    out = out.sort_values("period_end").reset_index(drop=True)
    first = out.iloc[4]
    assert first["rev_suspect_reason"] == "unconfirmed_expired" and pd.isna(first["rev"]) and pd.isna(first["rev_valid_from_utc"])
    assert out["rev"].iloc[5] == 1.05e11 and out["rev_suspect_reason"].iloc[5] == "confirmed_new_level"
    assert out["rev_valid_from_utc"].iloc[5] == out["known_at_utc"].iloc[6]
    assert meta["rev_expired"] == 1
    _assert_vf_ge_known(out)


def _consumer_con(rows):
    import duckdb as _dd
    con = _dd.connect()
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("INSERT INTO isin_entity VALUES ('INE0001', 'INE0001')")
    con.register("_rk", pd.DataFrame(rows))
    con.execute("CREATE TABLE results_key AS SELECT * FROM _rk")
    return con


def _consumer_rows(confirm_pat, confirm_known, n=8):
    """Round-7 SERVED rows: the last quarter's PAT is served NULL on the
    original filing (filed value only in *_raw) and the confirmed value
    arrives as a '<file>#v1' revision row at confirm_known."""
    ends = pd.period_range("2022-03-31", periods=n, freq="Q").end_time.normalize()
    rows = []
    for i, pe in enumerate(ends):
        known = pe + pd.Timedelta(days=45)
        last = i == n - 1
        rows.append({
            "file": f"f{i}.xml", "trading_isin": "INE0001", "consolidated": "Standalone",
            "period_start": pe - pd.Timedelta(days=89), "period_end": pe,
            "fy_start": pd.Timestamp("2021-04-01"), "known_at_utc": known,
            "RevenueFromOperations": 1e8, "RevenueFromOperations_raw": 1e8,
            "ProfitLossForPeriod": np.nan if last else 1e7,
            "ProfitLossForPeriod_raw": confirm_pat if last else 1e7,
            "InterestEarned": np.nan, "Expenses": 8e7, "FinanceCosts": 1e6,
            "DepreciationDepletionAndAmortisationExpense": 1e6,
            "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
            "PaidUpValueOfEquityShareCapital": 100.0,
            "FaceValueOfEquityShareCapital": 10.0,
            "revision_reason": "filed", "unit_quarantine": False,
        })
    rev = dict(rows[-1])
    rev.update({"file": "f7.xml#v1", "known_at_utc": confirm_known,
                "ProfitLossForPeriod": confirm_pat, "revision_reason": "value_accepted"})
    rows.append(rev)
    return rows


def test_B10_factor_weights_build_facts_serves_accepted_row_only_from_confirm():
    """Consumer test (factor_weights.build_facts, round 7): served standard
    columns are read as they are; the confirmed PAT appears only via its
    revision row at the confirming known_at (never at the original filing)."""
    from reality_engine.research import factor_weights as fw
    ends = pd.period_range("2022-03-31", periods=8, freq="Q").end_time.normalize()
    shift_known = ends[-1] + pd.Timedelta(days=45)
    vf = shift_known + pd.Timedelta(days=90)
    con = _consumer_con(_consumer_rows(-1e8, vf))
    cal = pd.DataFrame({"date": pd.bdate_range("2022-01-01", "2025-12-31")})
    cal["i"] = range(len(cal))
    facts, _meta = fw.build_facts(con, cal)
    con.close()
    shift = facts[(facts["period_end"] == ends[-1]) & facts["ttm_pat"].notna()]
    assert len(shift), "no facts row for the shift quarter"
    assert pd.to_datetime(shift["avail_date"]).min() >= vf.normalize(), (
        "PAT served before confirmation through factor_weights.build_facts")


def test_B10_flow_signals_results_events_serves_accepted_row_only_from_confirm():
    """Consumer test (flow_signals.results_events, round 7): a bad quarter
    whose PAT confirms late produces its event only from the revision row."""
    from reality_engine.research import flow_signals as fls
    ends = pd.period_range("2022-03-31", periods=8, freq="Q").end_time.normalize()
    shift_known = ends[-1] + pd.Timedelta(days=45)
    vf = shift_known + pd.Timedelta(days=90)
    con = _consumer_con(_consumer_rows(-1e8, vf))
    cal = pd.DataFrame({"date": pd.bdate_range("2022-01-01", "2025-12-31")})
    cal["i"] = range(len(cal))
    ev = fls.results_events(con, cal, "2022-01-01")
    con.close()
    assert len(ev), "bad-quarter event not produced at all"
    assert pd.to_datetime(ev["date_known"]).min() >= vf.normalize(), (
        "flow_signals event served before confirmation")


def _interest_rows(quar_idx=5, bank_all=False):
    """Round-7 SERVED rows: quarantined quarter serves Revenue NULL (filed
    1e11 only in *_raw, InterestEarned served 5e5 must NOT resurrect it);
    bank rows serve Revenue already filled from judged InterestEarned."""
    ends = pd.period_range("2022-03-31", periods=8, freq="Q").end_time.normalize()
    rows = []
    for i, pe in enumerate(ends):
        known = pe + pd.Timedelta(days=45)
        quar = (i == quar_idx) and not bank_all
        rows.append({
            "file": f"f{i}.xml", "trading_isin": "INE0001", "consolidated": "Standalone",
            "period_start": pe - pd.Timedelta(days=89), "period_end": pe,
            "fy_start": pd.Timestamp("2021-04-01"), "known_at_utc": known,
            "RevenueFromOperations": (2e8 if bank_all else (np.nan if quar else 1e8)),
            "RevenueFromOperations_raw": np.nan if bank_all else (1e11 if quar else 1e8),
            "ProfitLossForPeriod": 1e7, "ProfitLossForPeriod_raw": 1e7,
            "InterestEarned": 2e8 if bank_all else (5e5 if quar else np.nan),
            "Expenses": 8e7, "FinanceCosts": 1e6,
            "DepreciationDepletionAndAmortisationExpense": 1e6,
            "ytd_RevenueFromOperations": np.nan,
            "ytd_ProfitLossForPeriod": np.nan,
            "PaidUpValueOfEquityShareCapital": 100.0,
            "FaceValueOfEquityShareCapital": 10.0,
            "rev_from_interest": bool(bank_all),
            "revision_reason": "filed",
            "unit_quarantine": quar,
        })
    return rows


def test_B11_interest_never_resurrects_quarantined_revenue():
    """B_check_6 defect 1 / round 7: a quarantined served-NULL revenue with
    served InterestEarned present stays NULL through build_facts (no fill
    logic in the consumer at all); a bank row (revenue never filed) serves
    the silo's InterestEarned-filled revenue."""
    from reality_engine.research import factor_weights as fw
    cal = pd.DataFrame({"date": pd.bdate_range("2022-01-01", "2025-12-31")})
    cal["i"] = range(len(cal))
    con = _consumer_con(_interest_rows())
    facts, _m = fw.build_facts(con, cal)
    con.close()
    quar_pe = pd.period_range("2022-03-31", periods=8, freq="Q").end_time.normalize()[5]
    quar_ttm = facts[facts["period_end"] == quar_pe]["ttm_rev"]
    assert quar_ttm.isna().all(), "interest 5e5 resurrected as revenue in a quarantined quarter"
    assert set(facts["ttm_rev"].dropna().unique()) == {4e8}
    # Bank entity: revenue absent everywhere, interest fills it.
    con = _consumer_con(_interest_rows(bank_all=True))
    facts2, _m2 = fw.build_facts(con, cal)
    con.close()
    assert (facts2["ttm_rev"].dropna() == 8e8).all() and facts2["ttm_rev"].notna().any()


def test_B11_load_filings_interest_guard():
    """Round 7 in forward_fundamentals_store.load_filings: served columns are
    read directly -- quarantined revenue stays NULL despite InterestEarned
    (no fill), the bank row's already-filled revenue and rev_from_interest
    pass through, and ProfitLossRecurring is taken as served even when the
    raw exceptional item on the same row is poisoned (defect 9)."""
    import duckdb as _dd
    ends = pd.period_range("2022-03-31", periods=6, freq="Q").end_time.normalize()
    rows = []
    for i, pe in enumerate(ends):
        known = pe + pd.Timedelta(days=45)
        quar, bank = i == 4, i == 5
        rows.append({
            "file": f"f{i}.xml", "trading_isin": "INE0001", "taxonomy": "INDAS",
            "consolidated": "Standalone", "period_end": pe,
            "fy_start": pd.Timestamp("2021-04-01"), "known_at_utc": known,
            "known_at_precision": "second",
            "RevenueFromOperations": (2e8 if bank else (np.nan if quar else 1e8)),
            "RevenueFromOperations_raw": np.nan if bank else (1e11 if quar else 1e8),
            "ProfitLossForPeriod": 1e7, "ProfitLossForPeriod_raw": 1e7,
            "ProfitLossRecurring": 1e7, "ytd_ProfitLossRecurring": np.nan,
            "InterestEarned": 5e5 if quar else (2e8 if bank else np.nan),
            "Expenses": 8e7, "FinanceCosts": 1e6,
            "DepreciationDepletionAndAmortisationExpense": 1e6,
            "ExceptionalItemsBeforeTax": 1e12 if quar else np.nan,  # poison: must not recompute pat_rec
            "ytd_RevenueFromOperations": np.nan,
            "ytd_ProfitLossForPeriod": np.nan,
            "PaidUpValueOfEquityShareCapital": 100.0,
            "FaceValueOfEquityShareCapital": 10.0,
            "rev_from_interest": bool(bank),
            "revision_reason": "filed",
            "unit_quarantine": quar,
        })
    con = _dd.connect()
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("INSERT INTO isin_entity VALUES ('INE0001','INE0001')")
    con.register("_rk", pd.DataFrame(rows))
    con.execute("CREATE TABLE results_key AS SELECT * FROM _rk")
    con.execute("CREATE TABLE results_facts (file VARCHAR, concept VARCHAR, context VARCHAR, value DOUBLE)")
    sessions = pd.DatetimeIndex(pd.bdate_range("2022-01-01", "2025-12-31"))
    chosen, _meta = ffs.load_filings(con, sessions)
    con.close()
    chosen = chosen.sort_values("period_end").reset_index(drop=True)
    assert pd.isna(chosen["rev"].iloc[4]) and not chosen["rev_from_interest"].iloc[4]
    assert chosen["rev"].iloc[5] == 2e8 and chosen["rev_from_interest"].iloc[5]
    assert (chosen["pat_rec"] == 1e7).all()  # served recurring PAT, poison excbt_q never subtracted


def test_B11_flow_signals_bank_interest_fill_still_works():
    """flow_signals guard mirror: a bank entity (raw revenue absent everywhere,
    InterestEarned present) still produces events from the filled revenue."""
    from reality_engine.research import flow_signals as fls
    rows = _interest_rows(bank_all=True)
    rows[-1]["ProfitLossForPeriod"] = -1e8
    rows[-1]["ProfitLossForPeriod_raw"] = -1e8
    con = _consumer_con(rows)
    cal = pd.DataFrame({"date": pd.bdate_range("2022-01-01", "2025-12-31")})
    cal["i"] = range(len(cal))
    ev = fls.results_events(con, cal, "2022-01-01")
    con.close()
    assert len(ev), "bank interest-filled revenue produced no events"


# --- Round 7 (B_check_7): serve-by-construction ------------------------------ #
# Every defect from B_check_7.md gets a test below (D1-D10), plus truncation
# equivalence for serve_clean, build_quarter_facts_from_silo, quarter_series
# (the assemble path) and pick_results. The cleaner under test is
# research/serve_clean.py; consumers read the standard (served) columns.

def _rk_raw(revs, pats, exps, deps=None, fcs=None, interests=None, excs=None,
            pus=None, knowns=None, ends=None, files=None, entity="E"):
    """Raw (as-filed) results frame for serve_clean: one Consolidated series."""
    n = len(revs)
    if ends is None:
        ends = pd.period_range("2021-03-31", periods=n, freq="Q").end_time.normalize()
    else:
        ends = pd.to_datetime(ends)
    if knowns is None:
        knowns = (ends + pd.Timedelta(days=45)).strftime("%Y-%m-%dT10:00")
    return pd.DataFrame({
        "entity_id": entity, "basis_family": "Consolidated", "taxonomy": "INDAS",
        "consolidated": "Consolidated", "period_end": ends, "fy_start": "2021-04-01",
        "known_at_utc": pd.to_datetime(knowns, utc=True),
        "file": files if files is not None else [f"f{i}.xml" for i in range(n)],
        "RevenueFromOperations": [float(x) if x is not None else np.nan for x in revs],
        "ProfitLossForPeriod": [float(x) if x is not None else np.nan for x in pats],
        "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
        "Expenses": [float(x) if x is not None else np.nan for x in exps],
        "FinanceCosts": [float(x) if x is not None else np.nan for x in (fcs if fcs is not None else [1e6] * n)],
        "DepreciationDepletionAndAmortisationExpense":
            [float(x) if x is not None else np.nan for x in (deps if deps is not None else [1e6] * n)],
        "InterestEarned": [float(x) if x is not None else np.nan for x in (interests if interests is not None else [np.nan] * n)],
        "ExceptionalItemsBeforeTax": [float(x) if x is not None else np.nan for x in (excs if excs is not None else [np.nan] * n)],
        "PaidUpValueOfEquityShareCapital": [float(x) if x is not None else np.nan for x in (pus if pus is not None else [1e9] * n)],
        "FaceValueOfEquityShareCapital": 10.0,
    })


def _served_row(served, file):
    return served[served["file"] == file].iloc[0]


def test_R7_defect1_pat_judged_on_own_reference_not_only_when_big():
    """D1: PAT is judged whenever its own reference exists. A x1000 PAT slip
    with normal margins (|pat| << revenue, never 'pat_big') served raw under
    rounds 1-6; now it is quarantined (NULL served, filed in *_raw + log)."""
    from reality_engine.research import serve_clean as sc
    pats = [1e7] * 6
    pats[4] = 1e10  # x1000, still only 100x revenue -- old pat_big never fired
    served, log = sc.serve_clean(_rk_raw([1e8] * 6, pats, [8e7] * 6))
    row = _served_row(served, "f4.xml")
    assert pd.isna(row["ProfitLossForPeriod"]) and row["ProfitLossForPeriod_raw"] == 1e10
    assert row["RevenueFromOperations"] == 1e8  # per-line: revenue untouched
    hit = log[(log["file"] == "f4.xml") & (log["line"] == "pat")]
    assert len(hit) == 1 and hit.iloc[0]["reason"] in ("scale_suspect_unconfirmed", "unconfirmed_expired")


def test_R7_defect2_every_revision_judged_as_own_event():
    """D2: a slipped original superseded by a correct restatement is NULL at
    its own known_at (never served raw before the restatement); symmetrically
    a slipped restatement is NULL while the fine original stays served."""
    from reality_engine.research import serve_clean as sc
    ends = ["2021-03-31", "2021-06-30", "2021-09-30", "2021-12-31", "2021-12-31", "2022-03-31"]
    knowns = ["2021-05-15T10:00", "2021-08-15T10:00", "2021-11-15T10:00",
              "2022-02-15T10:00", "2022-04-16T10:00", "2022-05-15T10:00"]
    files = [f"f{i}.xml" for i in range(6)]
    # Original Dec-2021 slipped x1e5, restated correct 60d later.
    raw = _rk_raw([1e8, 1e8, 1e8, 1e13, 1e8, 1e8], [1e7] * 6, [8e7] * 6,
                  ends=ends, knowns=knowns, files=files)
    served, _log = sc.serve_clean(raw)
    assert pd.isna(_served_row(served, "f3.xml")["RevenueFromOperations"])  # slipped original never served
    assert _served_row(served, "f3.xml")["RevenueFromOperations_raw"] == 1e13
    assert _served_row(served, "f4.xml")["RevenueFromOperations"] == 1e8  # restatement served as filed
    # Reverse: original fine, restatement slipped.
    raw2 = _rk_raw([1e8, 1e8, 1e8, 1e8, 1e13, 1e8], [1e7] * 6, [8e7] * 6,
                   ends=ends, knowns=knowns, files=files)
    served2, _log2 = sc.serve_clean(raw2)
    assert _served_row(served2, "f3.xml")["RevenueFromOperations"] == 1e8
    assert pd.isna(_served_row(served2, "f4.xml")["RevenueFromOperations"])


def test_R7_defect3_quarantined_cost_is_null_not_zero():
    """D3: a quarantined (NULL) finance cost / depreciation is never summed
    as 0: ttm_fin and ttm_op go NaN for windows containing it. A cost line
    absent from EVERY quarter (banks file no finance-cost line) still counts
    as structurally zero."""
    import duckdb
    ends = pd.period_range("2021-03-31", periods=8, freq="Q").end_time.normalize()
    fin = [1e6] * 8
    fin[5] = np.nan  # one quarantined quarter among filed ones
    df = pd.DataFrame({
        "entity_id": "E", "consolidated": "Consolidated", "period_end": ends,
        "fy_start": "2020-04-01",
        "known_at_utc": pd.to_datetime((ends + pd.Timedelta(days=45)).strftime("%Y-%m-%dT10:00"), utc=True),
        "RevenueFromOperations": 1e8, "ProfitLossForPeriod": 1e7,
        "ytd_RevenueFromOperations": np.nan, "ytd_ProfitLossForPeriod": np.nan,
        "Expenses": 8e7, "FinanceCosts": fin, "DepreciationDepletionAndAmortisationExpense": 1e6,
        "PaidUpValueOfEquityShareCapital": 100.0, "FaceValueOfEquityShareCapital": 10.0,
    })
    con = duckdb.connect()
    con.register("rk", df)
    con.execute("CREATE TABLE results_key AS SELECT * FROM rk")
    facts = silo.build_quarter_facts_from_silo(con)
    con.close()
    win = facts[facts["period_end"] == ends[5]]
    assert win["ttm_fin"].isna().all() and win["ttm_op"].isna().all()  # no 3-quarter partial sum
    ok = facts[facts["period_end"] == ends[4]]
    assert ok["ttm_fin"].iloc[0] == 4e6
    # Structurally absent finance cost (all 8 quarters): counts as zero.
    df2 = df.assign(FinanceCosts=np.nan)
    con = duckdb.connect()
    con.register("rk", df2)
    con.execute("CREATE TABLE results_key AS SELECT * FROM rk")
    facts2 = silo.build_quarter_facts_from_silo(con)
    con.close()
    last = facts2[facts2["period_end"] == ends[7]].iloc[-1]
    assert last["ttm_fin"] == 0.0 and last["ttm_op"] == pytest.approx(4 * (1e8 - (8e7 - 1e6)))


def test_R7_defect4_interest_earned_judged_as_revenue_line():
    """D4: InterestEarned is judged like revenue. A bank's x1000 interest
    slip is quarantined (served Revenue stays NULL, never filled from the
    slipped interest); a clean bank interest fills revenue with
    rev_from_interest set."""
    from reality_engine.research import serve_clean as sc
    interests = [2e8] * 6
    interests[4] = 2e11
    served, _log = sc.serve_clean(_rk_raw([None] * 6, [1e7] * 6, [8e7] * 6, interests=interests))
    bad = _served_row(served, "f4.xml")
    assert pd.isna(bad["InterestEarned"]) and pd.isna(bad["RevenueFromOperations"])
    assert not bad["rev_from_interest"] and bad["InterestEarned_raw"] == 2e11
    good = _served_row(served, "f3.xml")
    assert good["RevenueFromOperations"] == 2e8 and bool(good["rev_from_interest"])


def test_R7_defect5_bad_files_from_silo_quarantine_exclude_half_year_facts():
    """D5: bad_files comes from the silo verdicts (unit_quarantine, or filed
    revenue served NULL), never from re-running a cleaner on served values.
    A silo-quarantined filing's OCF stays excluded from half_year_series;
    its '#v1' revision row serves the same filing's facts from confirm time."""
    import duckdb
    chosen = pd.DataFrame({
        "file": ["bad.xml", "bad.xml#v1", "good.xml"],
        "entity_id": ["E"] * 3,
        "period_end": pd.to_datetime(["2023-03-31", "2023-03-31", "2023-03-31"]),
        "fy_start": ["2022-04-01"] * 3,
        "known_at_utc": pd.to_datetime(["2023-05-15T10:00", "2023-08-15T10:00", "2023-05-20T10:00"], utc=True),
        "session_utc": pd.to_datetime(["2023-05-15", "2023-08-15", "2023-05-20"]),
        "rev": [np.nan, 1e8, 1e8], "rev_raw": [1e13, 1e8, 1e8],
        "ytd_rev": [np.nan, 4e8, 4e8], "served_basis": [True, True, True],
        "unit_quarantine": [False, False, False], "revision_reason": ["filed", "value_accepted", "filed"],
    })
    bad = ffs._silo_bad_files(chosen)
    assert bad == {"bad.xml"}  # filed-but-NULL revenue; the #v1 row is not bad
    con = duckdb.connect()
    facts = pd.DataFrame({
        "file": ["bad.xml", "bad.xml#v1"],
        "concept": [ffs.OCF_CONCEPT] * 2,
        "context": ["FourD"] * 2,
        "value": [9e9, 3e8],
        "unit": ["INR"] * 2,
    })
    filings = pd.DataFrame({"file": ["bad.xml", "bad.xml#v1"], "reporting_quarter": [None, None]})
    con.register("_f", facts)
    con.register("_fil", filings)
    con.execute("CREATE TABLE results_facts AS SELECT * FROM _f")
    con.execute("CREATE TABLE results_filings AS SELECT * FROM _fil")
    ocf, _eq, meta, _debt = ffs.half_year_series(con, chosen, bad, set())
    con.close()
    assert meta["files_dropped_as_unit_slips"] == 1
    assert 9e9 not in ocf["ttm_ocf"].tolist()  # quarantined filing's OCF never served
    at_confirm = ocf[ocf["avail_date"] >= pd.Timestamp("2023-08-15")]
    assert 3e8 in at_confirm["ttm_ocf"].tolist()  # #v1 row serves from confirmation
    before = ocf[ocf["avail_date"] < pd.Timestamp("2023-08-15")]
    assert 3e8 not in before["ttm_ocf"].tolist()


def test_R7_defect6_expense_confirmed_late_served_only_from_confirmation():
    """D6: expense/fin/dep carry the same per-line bitemporal verdict as
    rev/pat. A genuine x100 expense shift confirmed by the next filing is
    NULL on its own row and served on the '#v1' row at the confirming
    known_at, so ttm_op cannot use it before confirmation."""
    from reality_engine.research import serve_clean as sc
    exps = [8e7] * 6
    exps[4] = 8e9
    exps[5] = 8.1e9
    served, _log = sc.serve_clean(_rk_raw([1e8] * 6, [1e7] * 6, exps))
    assert pd.isna(_served_row(served, "f4.xml")["Expenses"])
    rev_row = served[served["revision_reason"] == "value_accepted"]
    assert len(rev_row) == 1 and rev_row.iloc[0]["src_row"] == "f4.xml"
    assert rev_row.iloc[0]["Expenses"] == 8e9
    assert rev_row.iloc[0]["known_at_utc"] == _served_row(served, "f5.xml")["known_at_utc"]


def test_R7_defect7_pu_fv_judged_per_line_causally():
    """D7: paid-up / face value are judged per line at their own known_at.
    A x1000 paid-up slip serves NULL (share counts fall back to the last
    verified count, never x1000 shares) and a pending slip is NULL in the
    full run exactly as in a truncated run."""
    from reality_engine.research import serve_clean as sc
    pus = [1e9] * 6
    pus[4] = 1e12
    served, _log = sc.serve_clean(_rk_raw([1e8] * 6, [1e7] * 6, [8e7] * 6, pus=pus))
    assert pd.isna(_served_row(served, "f4.xml")["PaidUpValueOfEquityShareCapital"])
    assert _served_row(served, "f4.xml")["PaidUpValueOfEquityShareCapital_raw"] == 1e12
    import duckdb
    src = duckdb.connect()
    out = silo._share_counts_clean(served, src)
    src.close()
    slipped = out[out["period_end"] == _served_row(served, "f4.xml")["period_end"]].iloc[0]
    assert slipped["shares_clean"] == pytest.approx(1e8)  # last verified 1e9/10, never 1e11


def test_R7_defect8_quarter_series_serves_all_revisions_causally():
    """D8: assemble's pull path (quarter_series on the chosen frame) emits
    the original filing's TTM before a later restatement and the restated
    TTM only from the restatement -- latest_filing-first erased the original."""
    ends = pd.to_datetime(["2022-06-30", "2022-09-30", "2022-12-31", "2023-03-31", "2023-03-31"])
    knowns = pd.to_datetime(["2022-08-10T10:00", "2022-11-10T10:00", "2023-02-10T10:00",
                             "2023-05-10T10:00", "2023-07-10T10:00"], utc=True)
    chosen = pd.DataFrame({
        "entity_id": "E", "basis": "Consolidated", "consolidated": "Consolidated",
        "period_end": ends, "fy_start": "2022-04-01", "known_at_utc": knowns,
        "session_utc": knowns.tz_localize(None),
        "file": [f"f{i}.xml" for i in range(5)],
        "rev": [10.0, 11.0, 12.0, 13.0, 100.0], "pat": [1.0, 1.1, 1.2, 1.3, 10.0],
        "pat_rec": [1.0, 1.1, 1.2, 1.3, 10.0], "ytd_pat_rec": np.nan,
        "ytd_rev": np.nan, "ytd_pat": np.nan, "expense": 8.0, "fin_cost": 0.5, "dep": 0.5,
        "pu": 100.0, "fv": 10.0, "revision_reason": "filed",
    })
    shares = pd.DataFrame(columns=["entity_id", "period_end", "shares_clean", "shares_basis"])
    out = ffs.quarter_series(chosen, shares)
    mar = out[out["period_end"] == pd.Timestamp("2023-03-31")].sort_values("avail_date")
    assert 46.0 in mar["ttm_rev"].tolist()  # original emission retained
    assert 133.0 in mar["ttm_rev"].tolist()  # restated emission from its own known_at
    early = mar[mar["avail_date"] <= pd.Timestamp("2023-06-01")]
    assert early.iloc[-1]["ttm_rev"] == 46.0


def test_R7_defect9_exceptional_slip_nulls_recurring_pat():
    """D9: exceptional items are judged (scoped bound). A x1000 exceptional
    item is quarantined, so served ProfitLossRecurring is NULL for that
    quarter -- never PAT minus a slipped exceptional item."""
    from reality_engine.research import serve_clean as sc
    excs = [np.nan] * 6
    excs[4] = 1e11  # 1000x the filing's own PAT scale, far above the 25x bound
    served, _log = sc.serve_clean(_rk_raw([1e8] * 6, [1e7] * 6, [8e7] * 6, excs=excs))
    row = _served_row(served, "f4.xml")
    assert row["ProfitLossForPeriod"] == 1e7  # PAT itself served
    assert pd.isna(row["ExceptionalItemsBeforeTax"]) and row["ExceptionalItemsBeforeTax_raw"] == 1e11
    assert pd.isna(row["ProfitLossRecurring"])  # component quarantined -> recurring unknown
    assert _served_row(served, "f3.xml")["ProfitLossRecurring"] == 1e7


def test_R7_defect10_state_excludes_raw_and_adapter_accepted_row_replaces_null():
    """D10 minor: (a) query.state never exposes *_raw columns to inference
    when present; (b) harness.adapter.load_filings: a NULL-PAT original does
    not block its '#v1' value_accepted row (own filings row with the original
    status/same_issuer, served facts value), while a later REAL revision
    filing still cannot rewrite the first filing."""
    import duckdb
    from reality_engine.query.state import _results_select
    con = duckdb.connect()
    con.execute("CREATE TABLE results_key (file VARCHAR, RevenueFromOperations DOUBLE, "
                "RevenueFromOperations_raw DOUBLE, ProfitLossForPeriod_raw DOUBLE, known_at_utc TIMESTAMP)")
    con.execute("INSERT INTO results_key VALUES ('f.xml', 5.0, 1e13, 1e12, TIMESTAMP '2024-01-01')")
    cur = con.execute(_results_select(con) + " WHERE known_at_utc < TIMESTAMP '2025-01-01'")
    cols = [d[0] for d in cur.description]
    assert "RevenueFromOperations" in cols and not any(c.endswith("_raw") for c in cols)
    con.close()
    con = duckdb.connect()  # old snapshot shape: no *_raw columns, SELECT * unchanged
    con.execute("CREATE TABLE results_key (file VARCHAR, RevenueFromOperations DOUBLE, known_at_utc TIMESTAMP)")
    assert _results_select(con) == "SELECT * FROM results_key"
    con.close()

    from reality_engine.harness.adapter import load_filings as harness_load
    con = duckdb.connect()
    for sql in [
        'create table security_master(isin varchar,issuer varchar,bse_code varchar)',
        'create table bse_ann(SCRIP_CD varchar,NEWSSUB varchar,DissemDT varchar,SUBCATNAME varchar)',
        '''create table results_key(file varchar,symbol varchar,taxonomy varchar,consolidated varchar,
           period_start varchar,period_end varchar,ProfitLossForPeriod double,
           RevenueFromOperations double,InterestEarned double)''',
        '''create table results_filings(file varchar,trading_isin varchar,isin varchar,
           known_at_utc timestamp,same_issuer integer,status varchar)''',
        '''create table results_facts(file varchar,concept varchar,context varchar,
           period_kind varchar,unit varchar,value double)''']:
        con.execute(sql)
    con.execute("insert into security_master values ('INE000A01010','INE000A','500000')")
    con.execute("insert into results_key values ('first.xml','A','INDAS','Consolidated','2024-10-01','2024-12-31',NULL,200.0,NULL)")
    con.execute("insert into results_key values ('first.xml#v1','A','INDAS','Consolidated','2024-10-01','2024-12-31',100.0,200.0,NULL)")
    con.execute("insert into results_filings values ('first.xml','INE000A01010','INE000A01010','2025-02-13 14:00:00',1,'ok')")
    con.execute("insert into results_filings values ('first.xml#v1','INE000A01010','INE000A01010','2025-03-01 14:00:00',1,'ok')")
    for f, pat in (("first.xml", None), ("first.xml#v1", 100.0)):
        con.execute("insert into results_facts values (?,?,'OneD','quarter','INR',?)", [f, "ProfitLossForPeriod", pat])
        con.execute("insert into results_facts values (?,?,'OneD','quarter','INR',?)", [f, "RevenueFromOperations", 200.0])
    rows, audit = harness_load(con)
    con.close()
    assert len(rows) == 1 and rows[0]["PAT"] == 100.0 and rows[0]["file"] == "first.xml#v1"
    assert rows[0]["xbrl_at"].isoformat() == "2025-03-01T19:30:00"  # confirming time + IST shift
    assert audit.get("value_accepted_revision_replaced_null_pat") == 1


def _asof_state(served, asof, cols):
    """Latest served row per period as of a known instant (bitemporal read)."""
    s = served[pd.to_datetime(served["known_at_utc"], utc=True) <= asof].copy()
    s = s.sort_values("known_at_utc", kind="mergesort").drop_duplicates("period_end", keep="last")
    return {pd.Timestamp(r["period_end"]): tuple(r[c] for c in cols) for _, r in s.iterrows()}


def test_R7_truncation_equivalence_serve_clean():
    """Truncation: cleaning rows known <= as-of serves, at as-of, exactly the
    full-run values whose served rows are known <= as-of -- for confirmed
    shifts, isolated slips and pending suspects alike."""
    from reality_engine.research import serve_clean as sc
    revs = [1e8] * 5 + [1e11, 1.05e11, 9.8e10, 1e8, 1.02e8]
    pats = [1e7] * 10
    pats[3] = 1e10
    raw = _rk_raw(revs, pats, [8e7] * 10)
    full, _log = sc.serve_clean(raw)
    cols = ["RevenueFromOperations", "ProfitLossForPeriod", "Expenses"]
    for j in (4, 6, 8):
        asof = raw["known_at_utc"].iloc[j]
        trunc, _l = sc.serve_clean(raw[pd.to_datetime(raw["known_at_utc"], utc=True) <= asof])
        f_state, t_state = _asof_state(full, asof, cols), _asof_state(trunc, asof, cols)
        assert f_state.keys() == t_state.keys(), f"periods differ at row {j}"
        for pe, fv in f_state.items():
            tv = t_state[pe]
            for a, b in zip(fv, tv):
                assert (pd.isna(a) and pd.isna(b)) or a == b, f"truncation diff {pe} at row {j}: {fv} vs {tv}"


def _silo_facts(served):
    import duckdb
    con = duckdb.connect()
    con.register("rk", served.drop(columns=[c for c in ("basis",) if c in served]))
    con.execute("CREATE TABLE results_key AS SELECT * FROM rk")
    out = silo.build_quarter_facts_from_silo(con)
    con.close()
    return out


def test_R7_truncation_equivalence_build_quarter_facts_from_silo():
    """Truncation through the silo TTM path: build_quarter_facts_from_silo
    full-run emissions with avail_date <= as-of equal the truncated run's."""
    from reality_engine.research import serve_clean as sc
    revs = [1e8] * 5 + [1e11, 1.05e11, 9.8e10, 1e8, 1.02e8]
    raw = _rk_raw(revs, [1e7] * 10, [8e7] * 10, fcs=[1e6] * 10)
    full_served, _log = sc.serve_clean(raw)
    full_facts = _silo_facts(full_served)
    keep = ["entity_id", "period_end", "avail_date", "ttm_rev", "ttm_pat", "ttm_op", "ttm_fin"]
    for j in (6, 8):
        asof = raw["known_at_utc"].iloc[j]
        trunc_served, _l = sc.serve_clean(raw[pd.to_datetime(raw["known_at_utc"], utc=True) <= asof])
        trunc_facts = _silo_facts(trunc_served)
        f_cut = (full_facts[pd.to_datetime(full_facts["avail_date"], utc=True) <= asof][keep]
                 .sort_values(["period_end", "avail_date"]).reset_index(drop=True))
        t_cut = trunc_facts[keep].sort_values(["period_end", "avail_date"]).reset_index(drop=True)
        pd.testing.assert_frame_equal(f_cut, t_cut, check_dtype=False)


def test_R7_truncation_equivalence_quarter_series():
    """Assemble path truncation: quarter_series on the full chosen frame,
    cut at avail_date <= as-of, equals quarter_series on the chosen frame
    truncated at known_at <= as-of (restatements included)."""
    ends = pd.to_datetime(["2022-06-30", "2022-09-30", "2022-12-31", "2023-03-31",
                           "2023-06-30", "2023-03-31"])
    knowns = pd.to_datetime(["2022-08-10T10:00", "2022-11-10T10:00", "2023-02-10T10:00",
                             "2023-05-10T10:00", "2023-08-10T10:00", "2023-09-10T10:00"], utc=True)
    chosen = pd.DataFrame({
        "entity_id": "E", "basis": "Consolidated", "consolidated": "Consolidated",
        "period_end": ends, "fy_start": "2022-04-01", "known_at_utc": knowns,
        "session_utc": knowns.tz_localize(None),
        "file": [f"f{i}.xml" for i in range(6)],
        "rev": [10.0, 11.0, 12.0, 13.0, 14.0, 100.0], "pat": [1.0, 1.1, 1.2, 1.3, 1.4, 10.0],
        "pat_rec": [1.0, 1.1, 1.2, 1.3, 1.4, 10.0], "ytd_pat_rec": np.nan,
        "ytd_rev": np.nan, "ytd_pat": np.nan, "expense": 8.0, "fin_cost": 0.5, "dep": 0.5,
        "pu": 100.0, "fv": 10.0, "revision_reason": "filed",
    })
    shares = pd.DataFrame(columns=["entity_id", "period_end", "shares_clean", "shares_basis"])
    full = ffs.quarter_series(chosen, shares)
    keep = ["entity_id", "period_end", "avail_date", "ttm_rev", "ttm_pat"]
    for asof in (pd.Timestamp("2023-06-01", tz="UTC"), pd.Timestamp("2023-08-20", tz="UTC")):
        trunc_chosen = chosen[pd.to_datetime(chosen["known_at_utc"], utc=True) <= asof]
        trunc = ffs.quarter_series(trunc_chosen, shares)
        f_cut = (full[pd.to_datetime(full["avail_date"], utc=True) <= asof][keep]
                 .sort_values(["period_end", "avail_date"]).reset_index(drop=True))
        t_cut = trunc[keep].sort_values(["period_end", "avail_date"]).reset_index(drop=True)
        pd.testing.assert_frame_equal(f_cut, t_cut, check_dtype=False)


def test_R7_load_ar_equity_with_value_accepted_rows_no_duplication():
    """load_ar_equity on a chosen frame carrying a '#v1' revision row: the
    duplicate paid-up point and basis-timeline row neither duplicate nor
    change the AR equity point (same pu, causal basis at its own instant)."""
    import duckdb
    con = duckdb.connect()
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    con.execute("INSERT INTO isin_entity VALUES ('INE0001','INE0001')")
    con.execute("""CREATE TABLE ar_facts (isin VARCHAR, fiscal_year VARCHAR, item VARCHAR, value DOUBLE,
                   unit VARCHAR, period VARCHAR, basis VARCHAR, value_check VARCHAR, known_at_utc TIMESTAMP)""")
    con.execute("INSERT INTO ar_facts VALUES ('INE0001','2023-03-31','Total Equity',5000.0,"
                "'Rs in Crores','2022-23','Standalone','page',TIMESTAMP '2023-09-01')")
    base = pd.DataFrame({
        "entity_id": ["INE0001", "INE0001"], "file": ["f0.xml", "f0.xml#v1"],
        "period_end": pd.to_datetime(["2023-03-31"] * 2),
        "known_at_utc": pd.to_datetime(["2023-05-15T10:00", "2023-08-15T10:00"], utc=True),
        "session_utc": pd.to_datetime(["2023-05-15", "2023-08-15"]),
        "pu": [1e9, 1e9], "basis": "Standalone", "causal_basis_at_known": "Standalone",
        "revision_reason": ["filed", "value_accepted"],
    })
    sessions = pd.DatetimeIndex(pd.bdate_range("2023-01-01", "2023-12-31"))
    xbrl = pd.DataFrame({"entity_id": pd.Series(dtype=object), "period_end": pd.to_datetime([]),
                         "equity": pd.Series(dtype=float), "avail_date": pd.to_datetime([])})
    pts_with, _m1 = ffs.load_ar_equity(con, sessions, base, xbrl)
    pts_without, _m2 = ffs.load_ar_equity(con, sessions, base.iloc[:1], xbrl)
    con.close()
    assert len(pts_with) == 1 and len(pts_without) == 1
    assert pts_with.iloc[0]["equity"] == pts_without.iloc[0]["equity"] == pytest.approx(5e10)


def test_R7_serve_clean_nullable_entity_basis_no_lexsort_crash():
    """Full-build regression: rows with NA entity/basis (nullable-string dtype)
    must not crash judge_lines' lexsort (str vs float) and are unplaceable."""
    from reality_engine.research import serve_clean as sc
    df = pd.DataFrame({
        "entity_id": pd.array(["INE0001", pd.NA, "INE0001"], dtype="string"),
        "basis": pd.array(["Standalone", "Standalone", pd.NA], dtype="string"),
        "period_end": pd.to_datetime(["2023-03-31", "2023-03-31", "2023-06-30"]),
        "known_at_utc": pd.to_datetime(["2023-05-15T10:00", "2023-05-16T10:00", "2023-08-15T10:00"], utc=True),
        "file": ["a.xml", "b.xml", "c.xml"],
        "RevenueFromOperations": [1e8, 1e8, 1e8],
        "ProfitLossForPeriod": [1e7, 1e7, 1e7],
    })
    served, log = sc.serve_clean(df)
    assert served.loc[served["file"] == "a.xml", "RevenueFromOperations"].iloc[0] == 1e8
    assert pd.isna(served.loc[served["file"] == "b.xml", "RevenueFromOperations"].iloc[0])
    assert "unplaceable" in set(log["reason"])


# --- Round 8 (B_check_8): tiny-ref + same-filing coupling + PAT-scale bound -- #

def test_R8_tiny_ref_unit_slip_quarantined_ine065j_untouched():
    """D1 residual: a x1000 revenue slip on a Rs 1.2e6 reference (below the
    Rs 1e7 rev min_ref) is quarantined, while INE065J's Rs 2.5e5 tiny
    quarters followed by a genuine Rs 2.6e8 -> 4.39e9 jump stay served
    exactly as filed (reference below the Rs 5e5 tiny-ref floor)."""
    from reality_engine.research import serve_clean as sc
    served, _log = sc.serve_clean(_rk_raw(
        [1.24e6, 1.28e6, 1.2e6, 1.2e9, 1.25e6, 1.22e6], [2e5] * 6, [9e5] * 6))
    bad = _served_row(served, "f3.xml")
    assert pd.isna(bad["RevenueFromOperations"]) and bad["RevenueFromOperations_raw"] == 1.2e9
    assert _served_row(served, "f2.xml")["RevenueFromOperations"] == 1.2e6
    tiny = [2.5e5, 2.75e5, 2.9e5, 2.85e5, 2.95e5, 3.05e5, 2.47e5, 2.29e5, 2.43e5, 2.97e5,
            2.74e5, 2.53e5, 2.93e5, 2.55e5]
    revs = tiny + [2.6012e8, 4.387629e9, 3.755843e9]
    served2, _log2 = sc.serve_clean(_rk_raw(
        revs, [-5e4] * len(revs), [3e5] * 14 + [2.58787e8, 4.380182e9, 3.756209e9]))
    filed = served2[served2["revision_reason"] == "filed"].sort_values("period_end")
    assert filed["RevenueFromOperations"].tolist() == [float(r) for r in revs]


def test_R8_same_filing_rev_unit_suspect_couples_pat_245_decades():
    """D1 residual: PAT at step 2.45 decades vs its own reference (below the
    2.5 suspect line, not decade-aligned) quarantines when same-filing
    revenue is a x1000 unit suspect moving the same direction."""
    from reality_engine.research import serve_clean as sc
    pats = [2.2e8, 2.2e8, 2.2e8, 6.204e10, 2.2e8, 2.2e8]  # target: step 2.45 vs ref 2.2e8
    served, _log = sc.serve_clean(_rk_raw(
        [1e8, 1e8, 1e8, 1e11, 1e8, 1e8], pats, [8e7] * 6))
    bad = _served_row(served, "f3.xml")
    assert pd.isna(bad["RevenueFromOperations"]) and bad["RevenueFromOperations_raw"] == 1e11
    assert pd.isna(bad["ProfitLossForPeriod"]) and bad["ProfitLossForPeriod_raw"] == 6.204e10
    good = _served_row(served, "f2.xml")
    assert good["RevenueFromOperations"] == 1e8 and good["ProfitLossForPeriod"] == 2.2e8


def test_R8_ine732s_exceptional_pat_scale_quarantined_recurring_nulled():
    """D9 residual: INE732S shape (exc -5.1e9 slipped, PAT 3.9e7, rev 1e9).
    The exceptional item is 130x PAT, so the PAT-scale scoped bound
    quarantines it and ProfitLossRecurring is NULL (never PAT minus a
    slipped exceptional item), while PAT itself stays served."""
    from reality_engine.research import serve_clean as sc
    excs = [np.nan, np.nan, np.nan, -5.1e9, np.nan, np.nan]
    served, _log = sc.serve_clean(_rk_raw(
        [1e9] * 6, [3.9e7] * 6, [8e8] * 6, excs=excs))
    bad = _served_row(served, "f3.xml")
    assert bad["ProfitLossForPeriod"] == 3.9e7
    assert pd.isna(bad["ExceptionalItemsBeforeTax"]) and bad["ExceptionalItemsBeforeTax_raw"] == -5.1e9
    assert pd.isna(bad["ProfitLossRecurring"])
    assert _served_row(served, "f2.xml")["ProfitLossRecurring"] == 3.9e7
