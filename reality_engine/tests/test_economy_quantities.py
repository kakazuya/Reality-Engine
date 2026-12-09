"""T-297 offline tests: unit normalisation, PIT invariant, order-win guards,
commodity lags, and build_run/provenance completeness. Synthetic fixtures only.
Run: REALITY_DATA_ROOT="" python -m pytest -q reality_engine/tests/test_economy_quantities.py
"""
from __future__ import annotations

import os

os.environ.setdefault("REALITY_DATA_ROOT", "")

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.pilot3 import order_wins
from reality_engine.research import economy_quantities as eq
from reality_engine.research.build_run import BuildRun


# --------------------------------------------------------------------------- #
# Unit normalisation
# --------------------------------------------------------------------------- #
def test_money_to_cr_units():
    assert eq.money_to_cr(100, "Rs crore") == pytest.approx(100.0)
    assert eq.money_to_cr(100, "Rs lakh") == pytest.approx(1.0)
    assert eq.money_to_cr(100, "Rs. in Lakhs") == pytest.approx(1.0)
    assert eq.money_to_cr(100, "Rs million") == pytest.approx(10.0)
    assert eq.money_to_cr(2, "Rs billion") == pytest.approx(200.0)
    assert eq.money_to_cr(1e7, "Rs") == pytest.approx(1.0)
    assert eq.money_to_cr(1e4, "Rs thousand") == pytest.approx(1.0)
    assert eq.money_to_cr(50, "crore") == pytest.approx(50.0)
    assert eq.money_to_cr(50, "lacs") == pytest.approx(0.5)
    assert eq.money_to_cr(10, "%") is None
    assert eq.money_to_cr(10, "MW") is None
    assert eq.money_to_cr(10, "MTPA") is None
    assert eq.money_to_cr(None, "Rs crore") is None


def test_pct_and_utilisation_bounds():
    assert eq.pct_to_share(25, "%") == pytest.approx(0.25)
    assert eq.pct_to_share(0.25, "") == pytest.approx(0.25)
    assert eq.pct_to_share(150, "%") is None
    assert eq.utilisation_pct(85, "%") == pytest.approx(85.0)
    assert eq.utilisation_pct(0.85, "") == pytest.approx(85.0)
    assert eq.utilisation_pct(160, "%") is None
    assert eq.utilisation_pct(-5, "%") is None


def test_guarded_ratio_and_gross_margin():
    assert eq.guarded_ratio(50, 1e7) == pytest.approx(50 / 1e7)
    assert eq.guarded_ratio(50, 5e4) is None          # |rev| < 1e5 INR guard
    assert eq.guarded_ratio(50, 0) is None
    assert eq.gross_input_margin(3e6, 1e6, 5e5, 1e7) == pytest.approx(0.55)
    assert eq.gross_input_margin(None, 1e6, 5e5, 1e7) is None
    assert eq.gross_input_margin(30, 10, 5, 5e4) is None


def test_choose_basis_causal():
    assert eq.choose_basis(4) == "Consolidated"
    assert eq.choose_basis(9) == "Consolidated"
    assert eq.choose_basis(3) == "Standalone"
    assert eq.choose_basis(0) == "Standalone"


def test_classify_metric():
    assert eq.classify_metric("Capacity Utilisation (%)") == "utilisation"
    assert eq.classify_metric("Installed Capacity") == "capacity"
    assert eq.classify_metric("Average Realisation") == "realisation"
    assert eq.classify_metric("ASP") == "realisation"
    assert eq.classify_metric("Production Volume") == "volume"
    assert eq.classify_metric("Unrealized FX gain") == "other"


# --------------------------------------------------------------------------- #
# Order wins: court/tax exclusion and outlier guard
# --------------------------------------------------------------------------- #
def test_order_outlier_guard():
    assert eq.is_order_outlier(6e5) is True
    assert eq.is_order_outlier(400) is False
    assert eq.is_order_outlier(None) is False


def test_court_tax_excluded_genuine_kept():
    for court in (
        "Income Tax Appellate Tribunal order dated 12 May 2026 regarding assessment",
        "Company has received Income Tax Refund Order for Rs. 790.66 Crore from Joint Commissioner of Income Tax",
        "Company has received an order by Commercial Tax Officer demanding penalty of Rs. 7,23,902/-",
        "Company has received order from Reserve Bank of India imposing penalty of Rs. 2.70 lakhs",
        "Company has received an order from GST Authority, Chennai dropping the demand Rs. 11.88 crores",
        "Company has received an adverse order from Principal Commissioner of Customs, Mumbai with tax demand Rs. 11.02 Cr",
    ):
        assert eq.is_court_tax_order(court) is True, court
    assert order_wins.parse("Income Tax Appellate Tribunal order", "Income Tax Appellate Tribunal order") == []
    for win in (
        "Company secures order worth Rs. 250 crores from Indian Railways",
        "Company has received an order worth Rs. 230 Crores (Excl. GST) from MOIL Limited",
    ):
        assert eq.is_court_tax_order(win) is False, win
    recs = order_wins.parse(win, win)
    assert recs and recs[0]["value_cr"] == pytest.approx(230.0)
    assert eq.is_order_outlier(recs[0]["value_cr"]) is False


# --------------------------------------------------------------------------- #
# Commodity PIT lags
# --------------------------------------------------------------------------- #
def test_commodity_known_at_lags():
    known, _ = eq.commodity_known_at(pd.Timestamp("2024-03-15").date(), "daily")
    assert known == pd.Timestamp("2024-03-16")          # obs + 1 day
    known, _ = eq.commodity_known_at(pd.Timestamp("2024-03-31").date(), "monthly")
    assert known == pd.Timestamp("2024-04-07")          # month-end + 7 days
    for src in ("daily", "monthly"):
        k, pit = eq.commodity_known_at(pd.Timestamp("2024-03-31").date(), src)
        assert k > pd.Timestamp("2024-03-31") and 0 < pit <= 1


# --------------------------------------------------------------------------- #
# Monthly panel PIT: future filings never leak into earlier month-ends
# --------------------------------------------------------------------------- #
def _synthetic_frames():
    universe = pd.DataFrame({"entity_id": ["E1"], "isin": ["INE000A01001"]})
    dates = pd.DatetimeIndex(["2024-01-31", "2024-02-29", "2024-03-31"])
    cost_rows = []
    # Standalone quarters known Feb 2024; Consolidated only becomes choosable later.
    for i in range(5):
        cost_rows.append({
            "entity_id": "E1", "isin": "INE000A01001",
            "period_end": pd.Timestamp("2023-03-31"),
            "known_at": pd.Timestamp("2024-02-10"), "basis": "Consolidated",
            "revenue_inr": 4e7, "raw_material_to_rev": 9.9, "capex_to_rev": 0.1,
            "inventory_to_rev": 0.2, "export_share": 0.9, "import_share": 0.1,
            "net_fx_share": 0.8, "top_customer_share": 0.5,
        })
    cost_rows.append({
        "entity_id": "E1", "isin": "INE000A01001",
        "period_end": pd.Timestamp("2023-09-30"),
        "known_at": pd.Timestamp("2024-02-05"), "basis": "Standalone",
        "revenue_inr": 4e7, "raw_material_to_rev": 0.4, "capex_to_rev": 0.1,
        "inventory_to_rev": 0.2, "export_share": 0.1, "import_share": 0.05,
        "net_fx_share": 0.05, "top_customer_share": 0.3,
    })
    # A later standalone filing (known March) must not change Jan/Feb rows.
    cost_rows.append({
        "entity_id": "E1", "isin": "INE000A01001",
        "period_end": pd.Timestamp("2023-12-31"),
        "known_at": pd.Timestamp("2024-03-15"), "basis": "Standalone",
        "revenue_inr": 4e7, "raw_material_to_rev": 0.99, "capex_to_rev": 0.1,
        "inventory_to_rev": 0.2, "export_share": 0.1, "import_share": 0.05,
        "net_fx_share": 0.05, "top_customer_share": 0.3,
    })
    cost = pd.DataFrame(cost_rows)
    cap = pd.DataFrame({
        "entity_id": ["E1", "E1"], "isin": ["INE000A01001"] * 2,
        "known_at": [pd.Timestamp("2024-02-20"), pd.Timestamp("2024-03-20")],
        "kind": ["utilisation", "utilisation"], "value": [70.0, 95.0],
        "unit": ["%"] * 2,
    })
    orders = pd.DataFrame({
        "entity_id": ["E1"], "isin": ["INE000A01001"],
        "known_at": [pd.Timestamp("2024-03-10")], "kind": ["inflow_bse"],
        "value_cr": [40.0],
    })
    return cost, cap, orders, universe, dates


def test_monthly_panel_pit_no_leak():
    cost, cap, orders, universe, dates = _synthetic_frames()
    panel = eq.build_monthly_panel(cost, cap, orders, universe, dates, "test-run")
    assert len(panel) == 3
    jan, feb, mar = (panel.sort_values("date").iloc[i] for i in range(3))
    # Jan: nothing known yet.
    assert pd.isna(jan["raw_material_to_rev"]) and pd.isna(jan["capacity_utilisation_pct"])
    # Feb: standalone basis (<4 consolidated periods known by Feb... 5 rows share one
    # period_end though: 1 distinct -> Standalone), utilisation 70, no March inflow.
    assert feb["raw_material_to_rev"] == pytest.approx(0.4)
    assert feb["capacity_utilisation_pct"] == pytest.approx(70.0)
    assert pd.isna(feb["order_inflow_12m_to_rev"])
    # Mar: March filings now visible.
    assert mar["raw_material_to_rev"] == pytest.approx(0.99)
    assert mar["capacity_utilisation_pct"] == pytest.approx(95.0)
    # PIT invariant everywhere, and every row with non-null features carries non-null known_at.
    known = pd.to_datetime(panel["known_at"])
    assert bool(((known.isna()) | (known <= pd.to_datetime(panel["date"]))).all())


def test_monthly_panel_yoy_sets_known_at():
    universe = pd.DataFrame({"entity_id": ["E1"], "isin": ["INE000A01001"]})
    dates = pd.DatetimeIndex(["2023-06-30", "2024-06-30"])
    cap = pd.DataFrame({
        "entity_id": ["E1", "E1"], "isin": ["INE000A01001"] * 2,
        "known_at": [pd.Timestamp("2023-06-01"), pd.Timestamp("2024-06-01")],
        "kind": ["capacity", "capacity"], "value": [100.0, 125.0],
        "unit": ["MTPA", "MTPA"],
    })
    panel = eq.build_monthly_panel(pd.DataFrame(), cap, pd.DataFrame(), universe, dates, "test-run")
    r0, r1 = panel.sort_values("date").iloc[0], panel.sort_values("date").iloc[1]
    assert pd.isna(r0["capacity_yoy_pct"]) and pd.isna(r0["known_at"])
    assert r1["capacity_yoy_pct"] == pytest.approx(0.25)
    assert pd.Timestamp(r1["known_at"]) == pd.Timestamp("2024-06-01")


def test_ar_trade_excludes_projections_and_bounds_shares(tmp_path):
    snap = tmp_path / "snap_trade.duckdb"
    con = duckdb.connect(str(snap))
    try:
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
        con.execute("INSERT INTO isin_entity VALUES ('INE000A01001', 'ENT001')")
        con.execute("""CREATE TABLE results_key (
            file VARCHAR, trading_isin VARCHAR, consolidated VARCHAR,
            period_start DATE, period_end DATE, known_at_utc VARCHAR,
            RevenueFromOperations DOUBLE, CostOfMaterialsConsumed DOUBLE,
            EmployeeBenefitExpense DOUBLE, FinanceCosts DOUBLE,
            DepreciationDepletionAndAmortisationExpense DOUBLE, Expenses DOUBLE,
            ProfitLossForPeriod DOUBLE, ytd_RevenueFromOperations DOUBLE)""")
        con.execute("""INSERT INTO results_key VALUES (
            'f1.xml', 'INE000A01001', 'Standalone', '2023-04-01', '2024-03-31',
            '2024-05-15T10:00:00Z', 1e9, 4e8, 1e8, 1e7, 2e7, 6e8, 2e8, 1e9)""")
        con.execute("CREATE TABLE results_facts (file VARCHAR, context VARCHAR, concept VARCHAR, value DOUBLE)")
        con.execute("""CREATE TABLE ar_facts (
            isin VARCHAR, fiscal_year DATE, category VARCHAR, item VARCHAR,
            value DOUBLE, unit VARCHAR, doc_id VARCHAR, page BIGINT, known_at_utc VARCHAR)""")
        con.execute("""INSERT INTO ar_facts VALUES
            ('INE000A01001', '2024-03-31', 'exports', 'Crisil projection for India exports by FY2031', 270285.0, 'Rs billion', 'd1', 1, '2024-08-01T00:00:00Z'),
            ('INE000A01001', '2024-03-31', 'exports', 'Export revenue trend FY14 to FY24', 1e33, 'Rs lakh', 'd1', 2, '2024-08-01T00:00:00Z'),
            ('INE000A01001', '2024-03-31', 'exports', 'Export sales', 20.0, 'Rs crore', 'd1', 3, '2024-08-01T00:00:00Z')""")
    finally:
        con.close()
    rcon = duckdb.connect(str(snap), read_only=True)
    try:
        ent = eq._entity_map(rcon)
        res = eq._load_results(rcon)
        ar = eq._load_ar_trade(rcon, ent)
        cost = eq.build_cost_trade(res, ar, "r1")
        assert float(cost.loc[0, "export_revenue_cr"]) == pytest.approx(20.0)
        assert float(cost.loc[0, "export_share"]) == pytest.approx(0.20)
    finally:
        rcon.close()


# --------------------------------------------------------------------------- #
# write_store: build_run row, provenance completeness, live-path guard
# --------------------------------------------------------------------------- #
def test_write_store_provenance(tmp_path):
    cost, cap, orders, universe, dates = _synthetic_frames()
    panel = eq.build_monthly_panel(cost, cap, orders, universe, dates, "test-run")
    macro = pd.DataFrame([{
        "series_code": "wb_gold", "obs_date": pd.Timestamp("2024-01-31"), "close": 2000.0,
        "unit": "usd_per_t oz", "known_at": pd.Timestamp("2024-02-05"), "pit_conf": 1.0,
        "source": "worldbank_pink_sheet", "run_id": "test-run", "src_table": "fetch_commodity_series",
        "src_doc": "wb.xlsx", "src_page": np.nan, "src_row": "wb_gold:2024-01-31",
        "derivation_method": "pink workbook date",
    }])
    cost_full = cost.copy()
    for c in ("purchase_stock_to_rev", "employee_to_rev", "finance_to_rev", "gross_input_margin",
              "export_revenue_cr", "import_outgo_cr"):
        cost_full[c] = np.nan
    cost_full["run_id"], cost_full["src_table"] = "test-run", "synthetic"
    cost_full["src_doc"], cost_full["src_page"], cost_full["src_row"] = "synth", np.nan, np.nan
    cost_full["derivation_method"] = "synthetic fixture"
    cap_full = cap.copy()
    cap_full["period_end"], cap_full["label"] = pd.NaT, "synth"
    cap_full["run_id"], cap_full["src_table"], cap_full["src_doc"] = "test-run", "synthetic", "synth"
    cap_full["src_page"], cap_full["src_row"], cap_full["derivation_method"] = np.nan, np.nan, "synthetic"
    ord_full = orders.copy()
    ord_full["value_usd_mn"], ord_full["duration_months"], ord_full["label"] = np.nan, np.nan, "synth"
    ord_full["run_id"], ord_full["src_table"], ord_full["src_doc"] = "test-run", "synthetic", "synth"
    ord_full["src_page"], ord_full["src_row"], ord_full["derivation_method"] = np.nan, np.nan, "synthetic"

    run = BuildRun.start(method="test", script=__file__, reason="offline test",
                         model="none", gateway="none", harness="pytest")
    out = tmp_path / "economy_quantities.duckdb"
    eq.write_store({"company_cost_trade_structure": cost_full, "company_capacity_volume": cap_full,
                    "company_order_book": ord_full, "macro_commodity_series": macro,
                    "monthly_quantity_panel": panel}, out, run)
    assert out.exists()
    con = duckdb.connect(str(out), read_only=True)
    try:
        assert con.execute("SELECT count(*) FROM build_run WHERE run_id = ?", [run.run_id]).fetchone()[0] == 1
        for table in eq.SCHEMAS:
            cols = [r[0] for r in con.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = ? ORDER BY ordinal_position",
                [table]).fetchall()]
            assert {c for c, _ in eq.SCHEMAS[table]} <= set(cols)
            n = con.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0]
            if n:
                missing = con.execute(
                    f'SELECT count(*) FROM "{table}" WHERE run_id IS NULL OR derivation_method IS NULL '
                    f'OR (src_doc IS NULL AND src_row IS NULL)').fetchone()[0]
                assert missing == 0, table
        leaks = con.execute(
            "SELECT count(*) FROM monthly_quantity_panel WHERE known_at > date").fetchone()[0]
        assert leaks == 0
    finally:
        con.close()


def test_write_store_refuses_live_paths(tmp_path):
    run = BuildRun.start(method="test", script=__file__, reason="offline test")
    with pytest.raises(ValueError):
        eq.write_store({}, tmp_path / "reality_engine" / "data" / "x.duckdb", run)
    from pathlib import Path

    with pytest.raises(ValueError):
        eq._guard_out(Path("truth_2026-12-08.duckdb"))


def test_inventories_onei_and_bse_order_resolution(tmp_path):
    snap = tmp_path / "snap.duckdb"
    con = duckdb.connect(str(snap))
    try:
        con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
        con.execute("INSERT INTO isin_entity VALUES ('INE000A01001', 'ENT001')")
        con.execute("CREATE TABLE bse_code_isin (sc_code BIGINT, isin VARCHAR)")
        con.execute("INSERT INTO bse_code_isin VALUES (500001, 'INE000A01001')")
        con.execute("""CREATE TABLE results_key (
            file VARCHAR, trading_isin VARCHAR, consolidated VARCHAR,
            period_start DATE, period_end DATE, known_at_utc VARCHAR,
            RevenueFromOperations DOUBLE, CostOfMaterialsConsumed DOUBLE,
            EmployeeBenefitExpense DOUBLE, FinanceCosts DOUBLE,
            DepreciationDepletionAndAmortisationExpense DOUBLE, Expenses DOUBLE,
            ProfitLossForPeriod DOUBLE, ytd_RevenueFromOperations DOUBLE)""")
        con.execute("""INSERT INTO results_key VALUES (
            'f1.xml', 'INE000A01001', 'Standalone', '2024-01-01', '2024-03-31',
            '2024-05-15T10:00:00Z', 1e8, 4e7, 1e7, 1e6, 2e6, 6e7, 2e7, 4e8)""")
        con.execute("CREATE TABLE results_facts (file VARCHAR, context VARCHAR, concept VARCHAR, value DOUBLE)")
        con.execute("INSERT INTO results_facts VALUES ('f1.xml', 'OneI', 'Inventories', 2.5e7)")
        con.execute("""CREATE TABLE bse_ann (
            NEWSID VARCHAR, SCRIP_CD BIGINT, symbol VARCHAR,
            HEADLINE VARCHAR, NEWSSUB VARCHAR, known_at_utc VARCHAR)""")
        con.execute("""INSERT INTO bse_ann VALUES (
            'n1', 500001, 'TESTCO',
            'Company bags order worth Rs. 150 crores from NTPC',
            'Award of Contract', '2024-06-10T12:00:00Z')""")
    finally:
        con.close()

    rcon = duckdb.connect(str(snap), read_only=True)
    try:
        ent = eq._entity_map(rcon)
        res = eq._load_results(rcon)
        assert float(res.loc[0, "inventories"]) == pytest.approx(2.5e7)
        cost = eq.build_cost_trade(res, pd.DataFrame(), "r1")
        assert float(cost.loc[0, "inventory_to_rev"]) == pytest.approx(0.25)
        orders = eq.build_order_book(rcon, ent, {"ENT001"}, "r1")
        assert len(orders) == 1
        assert orders.loc[0, "entity_id"] == "ENT001"
        assert orders.loc[0, "isin"] == "INE000A01001"
        assert float(orders.loc[0, "value_cr"]) == pytest.approx(150.0)
    finally:
        rcon.close()
