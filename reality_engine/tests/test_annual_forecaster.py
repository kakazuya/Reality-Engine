"""T-314 synthetic tests for the annual forecaster variant (offline, no stores)."""

from __future__ import annotations

import sqlite3

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.annual_forecaster import (
    attach_fy_features,
    ar_fy_lines,
    causal_basis_switch,
    fy_lines_from_filings,
    merge_fy_lines,
    w4_fy_lines,
)

FY_END = {2018: "2018-03-31", 2019: "2019-03-31", 2020: "2020-03-31",
          2021: "2021-03-31", 2022: "2022-03-31"}
KNOWN = {2018: "2018-06-15", 2019: "2019-06-15", 2020: "2020-06-15",
         2021: "2021-06-15", 2022: "2022-06-15"}


def _lines(ent="E1", basis="Standalone", rev=None, pat=None, known=None, source="snapshot_results_key"):
    rev = rev or {2018: 100.0, 2019: 120.0, 2020: 144.0, 2021: 172.8}
    pat = pat or {2018: 10.0, 2019: 12.0, 2020: 14.4, 2021: 17.28}
    known = known or KNOWN
    rows = []
    for metric, vals in (("rev", rev), ("pat", pat)):
        for y, v in vals.items():
            rows.append({"entity_id": ent, "basis": basis, "fy_end": FY_END[y],
                         "metric": metric, "value": v, "known_at": known[y], "source": source})
    return pd.DataFrame(rows)


def _grid(dates, ent="E1", delisted=False):
    return pd.DataFrame({"date": pd.to_datetime(dates), "entity_id": ent,
                         "isin": "INE000E01001", "sector": "Tech",
                         "is_delisted": delisted})


# --------------------------------------------------------------------------- #
# merge_fy_lines: earliest wins; >2% conflict keeps earlier
# --------------------------------------------------------------------------- #
def test_merge_earliest_wins_and_conflict_over_2pct():
    early = _lines(rev={2019: 100.0}, pat={2019: 10.0}, known={2019: "2019-06-15"})
    late_close = _lines(rev={2019: 101.0}, pat={2019: 10.1}, known={2019: "2019-09-01"},
                        source="w4_quarterly_results")
    late_far = _lines(rev={2019: 130.0}, pat={2019: 10.0}, known={2019: "2019-10-01"},
                      source="ar_extract_vllm")
    lines, conflicts = merge_fy_lines([late_close, early, late_far])
    rev19 = lines[(lines["metric"] == "rev")].iloc[0]
    assert rev19["value"] == 100.0 and rev19["source"] == "snapshot_results_key"
    assert len(conflicts) == 1  # only the 30% rev conflict; 1% rev / 1% pat within tol
    c = conflicts.iloc[0]
    assert c["metric"] == "rev" and c["kept_value"] == 100.0 and c["other_value"] == 130.0
    assert c["other_source"] == "ar_extract_vllm"


# --------------------------------------------------------------------------- #
# attach_fy_features: PIT visibility, target blanking, delisted rows, basis
# --------------------------------------------------------------------------- #
def test_fy_line_invisible_before_known_at():
    grid = _grid(["2019-05-31", "2019-06-30", "2019-07-31"])
    panel = attach_fy_features(grid, _lines(), {})
    panel = panel.sort_values("date").reset_index(drop=True)
    # FY2019 known 2019-06-15: invisible at 2019-05-31 (FY0=2018, no growth),
    # visible from the first month-end after 2019-06-15.
    assert pd.isna(panel.loc[0, "ttm_rev_yoy"])
    assert panel.loc[0, "fy_rev0"] == 100.0
    assert panel.loc[1, "ttm_rev_yoy"] == pytest.approx(0.2)
    assert panel.loc[1, "fy_end0_rev"] == pd.Timestamp("2019-03-31")
    assert panel.loc[2, "ttm_rev_yoy"] == pytest.approx(0.2)


def test_target_blank_unless_known_date_after_t():
    grid = _grid(["2020-05-31", "2020-06-30", "2020-07-31", "2021-07-31"])
    panel = attach_fy_features(grid, _lines(), {}).sort_values("date").reset_index(drop=True)
    for _, row in panel.iterrows():
        for tgt, kc in (("target_rev_4q", "known_date_4q"), ("target_pat_8q", "known_date_8q")):
            if pd.notna(row[tgt]):
                assert pd.notna(row[kc]) and row[kc] > row["date"]
    # At 2020-05-31 FY0=2019, next FY (2020) known 2020-06-15 > t: target present.
    assert panel.loc[0, "target_rev_4q"] == pytest.approx(144.0 / 120.0 - 1.0)
    # At 2020-07-31 FY0=2020; FY2022 (8q realising) absent -> 8q pat blank,
    # 4q target points at FY2021 known 2021-06-15 > t.
    assert pd.isna(panel.loc[2, "target_pat_8q"])
    assert panel.loc[2, "target_rev_4q"] == pytest.approx(172.8 / 144.0 - 1.0)


def test_delisted_entity_stays_on_grid_with_nan_features():
    grid = pd.concat([_grid(["2020-01-31"], ent="E1"),
                      _grid(["2020-01-31"], ent="E9", delisted=True)], ignore_index=True)
    panel = attach_fy_features(grid, _lines(), {})
    assert len(panel) == 2
    gone = panel[panel["entity_id"] == "E9"].iloc[0]
    assert bool(gone["is_delisted"]) is True
    assert pd.isna(gone["ttm_rev_yoy"]) and pd.isna(gone["target_rev_4q"])


def test_causal_basis_switch_never_mixes():
    grid = _grid(["2019-12-31", "2020-12-31"])
    lines = pd.concat([
        _lines(basis="Standalone", rev={2018: 100.0, 2019: 110.0, 2020: 121.0},
               pat={2018: 10.0, 2019: 11.0, 2020: 12.1}),
        _lines(basis="Consolidated", rev={2018: 200.0, 2019: 260.0, 2020: 338.0},
               pat={2018: 20.0, 2019: 26.0, 2020: 33.8}),
    ], ignore_index=True)
    switch = {"E1": pd.Timestamp("2020-06-01")}
    panel = attach_fy_features(grid, lines, switch).sort_values("date").reset_index(drop=True)
    assert panel.loc[0, "basis_chosen"] == "Standalone"
    assert panel.loc[0, "ttm_rev_yoy"] == pytest.approx(0.10)
    assert panel.loc[1, "basis_chosen"] == "Consolidated"
    assert panel.loc[1, "ttm_rev_yoy"] == pytest.approx(0.30)  # 338/260, not vs standalone


def test_causal_switch_counts_four_consolidated_quarters():
    rows = []
    for pe, av in (("2018-06-30", "2018-08-01"), ("2018-09-30", "2018-11-01"),
                   ("2018-12-31", "2019-02-01"), ("2019-03-31", "2019-05-01"),
                   ("2019-06-30", "2019-08-01")):
        rows.append({"entity_id": "E1", "basis": "Consolidated", "period_end": pe, "avail_date": av})
    sw = causal_basis_switch(pd.DataFrame(rows))
    assert sw["E1"] == pd.Timestamp("2019-05-01")


# --------------------------------------------------------------------------- #
# snapshot emission: as-of quarters, YTD-derived quarter, restatement ignored
# --------------------------------------------------------------------------- #
def _filings():
    rows = []
    # FY2019 quarters (Jun/Sep/Dec/Mar), reported quarterly values
    q = [("2018-06-30", 25.0, 25.0, 2.5, 2.5, "2018-08-15"),
         ("2018-09-30", 25.0, 50.0, 2.5, 5.0, "2018-11-15"),
         ("2018-12-31", 25.0, 75.0, 2.5, 7.5, "2019-02-15")]
    for pe, rev, ytd_rev, pat, ytd_pat, av in q:
        rows.append({"entity_id": "E1", "basis": "Standalone", "period_end": pe,
                     "fy_label": "2018-04-01", "avail_date": av, "rev": rev,
                     "ytd_rev": ytd_rev, "pat_rec": pat, "ytd_pat_rec": ytd_pat})
    # Q4 reported missing -> derived from YTD (FY rev 100, pat 10)
    rows.append({"entity_id": "E1", "basis": "Standalone", "period_end": "2019-03-31",
                 "fy_label": "2018-04-01", "avail_date": "2019-05-15", "rev": np.nan,
                 "ytd_rev": 100.0, "pat_rec": np.nan, "ytd_pat_rec": 10.0})
    # later restatement of Q1 must not rewrite the emitted FY2019 line
    rows.append({"entity_id": "E1", "basis": "Standalone", "period_end": "2018-06-30",
                 "fy_label": "2018-04-01", "avail_date": "2020-01-15", "rev": 90.0,
                 "ytd_rev": 90.0, "pat_rec": 9.0, "ytd_pat_rec": 9.0})
    return pd.DataFrame(rows)


def test_snapshot_emission_asof_and_ytd_derived_quarter():
    lines, quarters = fy_lines_from_filings(_filings())
    assert len(lines) == 2
    rev = lines[lines["metric"] == "rev"].iloc[0]
    assert rev["value"] == pytest.approx(100.0)
    assert rev["known_at"] == pd.Timestamp("2019-05-15")  # Q4 avail, not restatement
    pat = lines[lines["metric"] == "pat"].iloc[0]
    assert pat["value"] == pytest.approx(10.0)
    assert quarters["avail_date"].min() == pd.Timestamp("2018-08-15")


def test_dec_year_end_fy_end_is_actual_q4_period_end():
    rows = []
    for pe, rev, av in (("2019-03-31", 25.0, "2019-05-15"), ("2019-06-30", 25.0, "2019-08-15"),
                        ("2019-09-30", 25.0, "2019-11-15"), ("2019-12-31", 25.0, "2020-02-15")):
        rows.append({"entity_id": "E1", "basis": "Standalone", "period_end": pe,
                     "fy_label": "2019-01-01", "avail_date": av, "rev": rev,
                     "ytd_rev": rev, "pat_rec": 2.5, "ytd_pat_rec": 2.5})
    lines, _ = fy_lines_from_filings(pd.DataFrame(rows))
    rev = lines[lines["metric"] == "rev"].iloc[0]
    assert rev["fy_end"] == pd.Timestamp("2019-12-31")  # not stamped next 31 Mar
    assert rev["known_at"] == pd.Timestamp("2020-02-15")


# --------------------------------------------------------------------------- #
# W4 quarterly sums
# --------------------------------------------------------------------------- #
def test_w4_fy_sum_and_known_at(tmp_path):
    db = tmp_path / "w4.db"
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE quarterly_results (isin TEXT, quarter_end TEXT,
        consolidated TEXT, revenue_cr REAL, pat_cr REAL, published_at TEXT,
        timestamp_origin TEXT)""")
    rows = [("INE000E01001", "2018-06-30", "Standalone", 25.0, 2.0, "2018-08-14T10:00:00", "source"),
            ("INE000E01001", "2018-09-30", "Standalone", 25.0, 2.0, "2018-11-14T10:00:00", "source"),
            ("INE000E01001", "2018-12-31", "Standalone", 25.0, 2.0, "2019-02-14T10:00:00", "source"),
            ("INE000E01001", "2019-03-31", "Standalone", 25.0, 2.0, "2019-05-30T16:00:00", "source"),
            ("INE000E01001", "2019-03-31", "Standalone", 99.0, 9.0, "2019-09-01T10:00:00", "source")]
    con.executemany("INSERT INTO quarterly_results VALUES (?,?,?,?,?,?,?)", rows)
    con.commit(); con.close()
    sessions = pd.DatetimeIndex(pd.bdate_range("2018-01-01", "2020-12-31"))
    lines, _ = w4_fy_lines(db, sessions, {"INE000E01001": "E1"})
    rev = lines[lines["metric"] == "rev"].iloc[0]
    assert rev["value"] == pytest.approx(100.0 * 1e7)  # crore -> INR, earliest Q4 wins
    # Q4 published 16:00 IST on 2019-05-30 -> next session 2019-05-31
    assert rev["known_at"] == pd.Timestamp("2019-05-31")


# --------------------------------------------------------------------------- #
# AR adapter: absent store -> empty; status gate; unit scaling; period parse
# --------------------------------------------------------------------------- #
def test_ar_adapter_absent_store_returns_empty(tmp_path):
    sessions = pd.DatetimeIndex(pd.bdate_range("2019-01-01", "2020-12-31"))
    out = ar_fy_lines(tmp_path / "missing.db", sessions, {"INE000E01001": "E1"})
    assert out.empty


def test_ar_adapter_respects_status_and_scales(tmp_path):
    db = tmp_path / "ar.db"
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE extracted_rows (isin TEXT, measure TEXT, value REAL,
        unit TEXT, scale TEXT, period TEXT, period_kind TEXT, basis TEXT, status TEXT,
        published_at TEXT, known_at TEXT, segment TEXT, entity_scope TEXT, year TEXT)""")
    rows = [
        # accepted revenue: Rs lakhs -> INR
        ("INE000E01001", "revenue_from_operations", 1000.0, "Rs Lakhs", "in lakhs",
         "Year ended 31-03-2019", "current_year", "standalone", "accepted",
         "2019-09-02T10:00:00", "", "", "company", "2019"),
        ("INE000E01001", "profit_after_tax", 100.0, "Rs Lakhs", "in lakhs",
         "Year ended 31-03-2019", "current_year", "standalone", "accepted",
         "2019-09-02T10:00:00", "", "", "company", "2019"),
        # unverified rows must be ignored even though earlier
        ("INE000E01001", "revenue_from_operations", 9999.0, "Rs Crores", "in crores",
         "Year ended 31-03-2019", "current_year", "standalone", "unverified",
         "2019-01-01T10:00:00", "", "", "company", "2019"),
    ]
    con.executemany("INSERT INTO extracted_rows VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit(); con.close()
    sessions = pd.DatetimeIndex(pd.bdate_range("2019-01-01", "2020-12-31"))
    lines = ar_fy_lines(db, sessions, {"INE000E01001": "E1"})
    assert len(lines) == 2
    rev = lines[lines["metric"] == "rev"].iloc[0]
    assert rev["value"] == pytest.approx(1000.0 * 1e5)
    assert rev["known_at"] == pd.Timestamp("2019-09-02")
    assert rev["fy_end"] == pd.Timestamp("2019-03-31")
