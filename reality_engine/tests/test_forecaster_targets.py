"""T-279 synthetic PIT tests for reality_engine.research.forecaster_targets."""

from __future__ import annotations

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.research import factor_weights as fw
from reality_engine.research.forecaster_targets import (
    RESULTS_FEATURES,
    TARGET_NAMES,
    build_targets_and_results,
)

SESSIONS = pd.bdate_range("2019-01-01", "2027-06-30")
PERIODS = pd.DatetimeIndex(
    [pd.Timestamp(y, m, d) for y in range(2019, 2024)
     for (m, d) in ((3, 31), (6, 30), (9, 30), (12, 31))]
).normalize()


def ent_isin(i: int):
    isin = f"INE{i:04d}010{i % 10}0"
    return isin[:7], isin


def fy_start_of(period_end):
    p = pd.Timestamp(period_end)
    return pd.Timestamp(year=p.year if p.month >= 4 else p.year - 1, month=4, day=1)


def default_known(period_end):
    return pd.Timestamp(period_end) + pd.Timedelta(days=40) + pd.Timedelta(hours=4)


def make_filings(entity_idx, basis, rev_series, pat_series, known_fn=None, reported=True):
    """Filing dicts for one entity+basis; YTDs are fiscal-year cumulative sums."""
    known_fn = known_fn or (lambda i, p: default_known(p))
    _, isin = ent_isin(entity_idx)
    out = []
    ytd_rev, ytd_pat, cur_fy = 0.0, 0.0, None
    for i, (rev_q, pat_q) in enumerate(zip(rev_series, pat_series)):
        period = PERIODS[i]
        fy = fy_start_of(period)
        if fy != cur_fy:
            ytd_rev, ytd_pat, cur_fy = 0.0, 0.0, fy
        ytd_rev += rev_q
        ytd_pat += pat_q
        out.append({
            "entity_idx": entity_idx, "isin": isin, "basis": basis,
            "period_end": period, "fy_start": fy, "known": known_fn(i, period),
            "rev": rev_q if reported else None, "pat": pat_q if reported else None,
            "ytd_rev": ytd_rev, "ytd_pat": ytd_pat,
            "expense": rev_q * 0.8, "fin_cost": rev_q * 0.02, "dep": rev_q * 0.03,
        })
    return out


def avail_of(known, sessions=SESSIONS):
    return fw.pit_sessions(pd.Series([known]), sessions).iloc[0]


def prow(entity_idx, date, sector=None, mcap=1e11, isin=None, **kw):
    entity, real_isin = ent_isin(entity_idx)
    row = {"entity_id": entity, "isin": isin or real_isin, "date": pd.Timestamp(date),
           "sector": sector, "mcap": mcap, "roe": 0.12, "ocf_to_pat": 1.1,
           "net_debt": 4e7, "op_margin_pctile": 0.55, "pat_pctile": 0.65,
           "is_financial": False, "is_exceptional_heavy": False}
    row.update(kw)
    return row


def write_fixture(tmp: str, filings, panel_rows, industries=(), entities_px=(0,),
                  price_fn=None, sessions=SESSIONS):
    from pathlib import Path
    tmp = Path(tmp)
    tmp.mkdir(parents=True, exist_ok=True)
    snap = tmp / "snap.duckdb"
    con = duckdb.connect(str(snap))
    con.execute("""CREATE TABLE results_key (
        file VARCHAR, trading_isin VARCHAR, taxonomy VARCHAR, consolidated VARCHAR,
        period_end DATE, fy_start DATE, known_at_utc TIMESTAMP,
        RevenueFromOperations DOUBLE, ProfitLossForPeriod DOUBLE, InterestEarned DOUBLE,
        Expenses DOUBLE, FinanceCosts DOUBLE,
        DepreciationDepletionAndAmortisationExpense DOUBLE, ExceptionalItemsBeforeTax DOUBLE,
        ytd_RevenueFromOperations DOUBLE, ytd_ProfitLossForPeriod DOUBLE,
        PaidUpValueOfEquityShareCapital DOUBLE, FaceValueOfEquityShareCapital DOUBLE)""")
    for n, f in enumerate(filings):
        con.execute("INSERT INTO results_key VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", [
            f"f{n}.xml", f["isin"], "INDAS", f["basis"], f["period_end"], f["fy_start"], f["known"],
            f["rev"], f["pat"], None, f["expense"], f["fin_cost"], f["dep"], None,
            f["ytd_rev"], f["ytd_pat"], 1e8, 10.0])
    con.execute("CREATE TABLE results_facts (file VARCHAR, concept VARCHAR, context VARCHAR, value DOUBLE)")
    con.execute("CREATE TABLE isin_entity (isin VARCHAR, entity_id VARCHAR)")
    seen = {}
    for f in filings:
        seen[f["isin"]] = f["entity_idx"]
    for r in panel_rows:
        if r["isin"] not in seen:
            seen[r["isin"]] = None
    for isin in seen:
        ent, _ = (None, None)
        hit = [i for i in range(600) if ent_isin(i)[1] == isin]
        if hit:
            con.execute("INSERT INTO isin_entity VALUES (?,?)", [isin, ent_isin(hit[0])[0]])
    con.execute("CREATE TABLE company_industry (isin VARCHAR, sector VARCHAR)")
    for isin, sector in industries:
        con.execute("INSERT INTO company_industry VALUES (?,?)", [isin, sector])
    con.execute("CREATE TABLE px_daily (exch VARCHAR, entity_id VARCHAR, date DATE, tr_close DOUBLE)")
    price_fn = price_fn or (lambda e, si: 100.0 * (1.0005 ** si))
    px_rows = []
    for e in entities_px:
        entity, _ = ent_isin(e)
        for si, d in enumerate(sessions):
            px_rows.append((entity, d, float(price_fn(e, si))))
    if px_rows:
        con.register("_px", pd.DataFrame(px_rows, columns=["entity_id", "date", "tr_close"]))
        con.execute("INSERT INTO px_daily SELECT 'NSE', entity_id, date, tr_close FROM _px")
        con.unregister("_px")
    con.execute("CREATE TABLE index_tri (index_name VARCHAR, date DATE, tri DOUBLE)")
    tri = pd.DataFrame({"date": list(sessions), "tri": [1000.0 * (1.001 ** i) for i in range(len(sessions))]})
    con.register("_tri", tri)
    con.execute("INSERT INTO index_tri SELECT 'NIFTY 500', date, tri FROM _tri")
    con.unregister("_tri")
    con.close()
    panel = pd.DataFrame(panel_rows)
    panel_path = tmp / "panel.parquet"
    panel.to_parquet(panel_path, index=False)
    return snap, panel_path


def run_build(tmp_path, name, filings, panel_rows, **kw):
    snap, panel_path = write_fixture(str(tmp_path / name), filings, panel_rows, **kw)
    return build_targets_and_results(snap, panel_path)


def row_at(df, entity_idx, date):
    entity, _ = ent_isin(entity_idx)
    hit = df[(df["entity_id"] == entity) & (df["date"] == pd.Timestamp(date))]
    assert len(hit) == 1, f"no unique row for {entity} at {date}"
    return hit.iloc[0]


REV = [1e8 * (1 + 0.05 * i) for i in range(20)]
PAT = [0.1 * r for r in REV]


def test_api_surface():
    assert TARGET_NAMES == ("rev_2q", "rev_4q", "rev_8q", "pat_2q", "pat_4q", "pat_8q")
    expected = (
        "ttm_rev_yoy", "ttm_pat_yoy_rec", "q_rev_yoy", "q_pat_yoy_rec", "q2_rev_yoy",
        "q2_pat_yoy_rec", "rev_accel", "pat_accel", "op_margin", "op_margin_chg",
        "pat_margin_rec", "pat_margin_chg", "q_rev_surprise_yoy", "q_pat_surprise_yoy",
        "q_margin_surprise", "pead_car_5d", "days_since_last_result", "log_ttm_rev",
        "roe", "ocf_to_pat", "net_debt_to_rev", "op_margin_pctile", "pat_pctile",
        "is_financial", "is_exceptional_heavy",
    )
    assert RESULTS_FEATURES == expected


def test_targets_and_naive_math(tmp_path):
    filings = make_filings(0, "Standalone", REV, PAT)
    df = run_build(tmp_path, "t1", filings, [prow(0, "2021-02-28", sector="Chemicals")])
    r = row_at(df, 0, "2021-02-28")
    assert r["period_end"] == pd.Timestamp("2020-12-31")
    ttm0 = sum(REV[4:8])
    h_prev = REV[4] + REV[5]
    assert r["ttm_rev_0"] == pytest.approx(ttm0)
    assert r["h_prev_rev"] == pytest.approx(h_prev)
    assert r["target_rev_2q"] == pytest.approx((REV[8] + REV[9] - h_prev) / h_prev)
    assert r["target_rev_4q"] == pytest.approx((sum(REV[8:12]) - ttm0) / ttm0)
    assert r["target_rev_8q"] == pytest.approx((sum(REV[12:16]) - ttm0) / ttm0)
    denom_h = max(abs(0.1 * h_prev), 0.02 * h_prev)
    assert r["target_pat_2q"] == pytest.approx(
        ((PAT[8] + PAT[9]) - 0.1 * h_prev) / denom_h)
    denom_t = max(abs(0.1 * ttm0), 0.02 * ttm0)
    assert r["target_pat_4q"] == pytest.approx((sum(PAT[8:12]) - 0.1 * ttm0) / denom_t)
    assert r["target_pat_8q"] == pytest.approx((sum(PAT[12:16]) - 0.1 * ttm0) / denom_t)
    exp_k2 = max(avail_of(default_known(PERIODS[8])), avail_of(default_known(PERIODS[9])))
    exp_k4 = max(avail_of(default_known(PERIODS[i])) for i in range(8, 12))
    exp_k8 = max(avail_of(default_known(PERIODS[i])) for i in range(12, 16))
    assert r["known_date_2q"] == exp_k2
    assert r["known_date_4q"] == exp_k4
    assert r["known_date_8q"] == exp_k8
    assert r["known_date_2q"] > pd.Timestamp("2021-02-28")
    yoy = ttm0 / sum(REV[0:4]) - 1
    assert r["ttm_rev_yoy"] == pytest.approx(yoy)
    assert r["naive_rev_4q"] == pytest.approx(yoy)
    assert r["naive_rev_2q"] == pytest.approx(yoy)
    assert r["naive_rev_8q"] == pytest.approx((1 + np.clip(yoy, -0.8, 2.0)) ** 2 - 1)
    assert r["naive_pat_4q"] == pytest.approx(r["ttm_pat_yoy_rec"])


def test_no_leak_invariant(tmp_path):
    filings = make_filings(0, "Standalone", REV, PAT)
    dates = ["2020-06-30", "2020-12-31", "2021-02-28", "2021-06-30", "2022-03-31", "2023-06-30"]
    df = run_build(tmp_path, "t2", filings, [prow(0, d) for d in dates])
    for kc in ("known_date_2q", "known_date_4q", "known_date_8q"):
        assert (pd.to_datetime(df[kc]) > df["date"]).sum() == df[kc].notna().sum()
    for tc, kc in (("target_rev_2q", "known_date_2q"), ("target_rev_4q", "known_date_4q"),
                   ("target_rev_8q", "known_date_8q")):
        assert df.loc[df[tc].notna(), kc].notna().all()


def test_cutoff_1530_ist(tmp_path):
    day = pd.Timestamp("2021-02-09")  # a session in SESSIONS
    assert day in SESSIONS

    def known_a(i, p):
        return day + pd.Timedelta(hours=4) if i == 7 else default_known(p)  # 09:30 IST

    def known_b(i, p):
        return day + pd.Timedelta(hours=10, minutes=30) if i == 7 else default_known(p)  # 16:00 IST

    filings = (make_filings(0, "Standalone", REV, PAT, known_a)
               + make_filings(1, "Standalone", REV, PAT, known_b))
    df = run_build(tmp_path, "t3", filings,
                   [prow(0, day), prow(1, day)], entities_px=(0, 1))
    ra, rb = row_at(df, 0, day), row_at(df, 1, day)
    assert ra["period_end"] == pd.Timestamp("2020-12-31")
    assert rb["period_end"] == pd.Timestamp("2020-09-30")
    assert rb["ttm_rev_0"] == pytest.approx(sum(REV[3:7]))


def test_causal_basis_switch(tmp_path):
    stand = make_filings(0, "Standalone", REV, PAT)
    cons_rev = [10 * r for r in REV]
    cons_pat = [0.1 * r for r in cons_rev]
    cons = make_filings(0, "Consolidated", cons_rev, cons_pat)[4:]  # from idx4 (2020-03-31)
    # patch isin stays entity 0
    df = run_build(tmp_path, "t4", stand + cons,
                   [prow(0, "2021-01-15"), prow(0, "2021-03-15")])
    early, late = row_at(df, 0, "2021-01-15"), row_at(df, 0, "2021-03-15")
    assert early["basis"] == "Standalone"
    assert early["period_end"] == pd.Timestamp("2020-09-30")
    assert early["ttm_rev_0"] == pytest.approx(sum(REV[3:7]))
    assert late["basis"] == "Consolidated"
    assert late["period_end"] == pd.Timestamp("2020-12-31")
    assert late["ttm_rev_0"] == pytest.approx(sum(cons_rev[4:8]))


def test_bitemporal_restatement_isolation(tmp_path):
    base = make_filings(0, "Standalone", REV, PAT)
    restated_rev = list(REV)
    restated_rev[4] = REV[4] * 3
    restate = make_filings(0, "Standalone", restated_rev, PAT)[4]
    # keep only the idx4 restatement, with its own late known time; all other idx4 originals stay
    restate = dict(restate)
    restate["known"] = pd.Timestamp("2021-06-15 04:00")
    restate["rev"] = REV[4] * 3
    # fiscal YTD at idx4 (2020-03, FY2019: idx1..4) with restated idx4:
    restate["ytd_rev"] = REV[1] + REV[2] + REV[3] + REV[4] * 3
    rows = [prow(0, "2021-02-28"), prow(0, "2021-07-31")]
    df_base = run_build(tmp_path, "t5a", base, rows)
    df_rest = run_build(tmp_path, "t5b", base + [restate], rows)
    feb_b, feb_r = row_at(df_base, 0, "2021-02-28"), row_at(df_rest, 0, "2021-02-28")
    for c in ("ttm_rev_yoy", "ttm_pat_yoy_rec", "log_ttm_rev", "ttm_rev_0"):
        assert feb_b[c] == pytest.approx(feb_r[c]), c
    jul_b, jul_r = row_at(df_base, 0, "2021-07-31"), row_at(df_rest, 0, "2021-07-31")
    assert jul_b["ttm_rev_yoy"] != pytest.approx(jul_r["ttm_rev_yoy"])
    # P0 at 2021-07-31 is idx8 (2021-03-31); prev4 TTM is idx1..4 with idx4 restated x3
    prev_rest = REV[1] + REV[2] + REV[3] + REV[4] * 3
    # rolling prev4 ending idx4 is idx1..4; ttm_yoy at idx8 uses rev0 idx5..8 over idx1..4
    assert jul_r["ttm_rev_yoy"] == pytest.approx(sum(REV[5:9]) / prev_rest - 1)


def test_naive_pat_denominator_floor(tmp_path):
    rev = [1e8] * 20
    pat = [100.0] * 4 + [1e7] * 16
    filings = make_filings(0, "Standalone", rev, pat)
    df = run_build(tmp_path, "t6", filings, [prow(0, "2021-02-28")])
    r = row_at(df, 0, "2021-02-28")
    denom = max(abs(400.0), 0.02 * 4e8)
    exp_yoy = (4e7 - 400.0) / denom
    assert r["ttm_pat_yoy_rec"] == pytest.approx(exp_yoy)
    assert r["naive_pat_4q"] == pytest.approx(exp_yoy)
    assert r["naive_pat_8q"] == pytest.approx(2.0 * np.clip(exp_yoy, -1.0, 2.0))


def test_ytd_delta_quarters(tmp_path):
    filings = make_filings(0, "Standalone", REV, PAT, reported=False)
    df = run_build(tmp_path, "t7", filings, [prow(0, "2021-02-28")])
    r = row_at(df, 0, "2021-02-28")
    assert r["ttm_rev_0"] == pytest.approx(sum(REV[4:8]))
    assert r["ttm_pat_rec_0"] == pytest.approx(sum(PAT[4:8]))


def test_pead_causality(tmp_path):
    ja_date = avail_of(default_known(PERIODS[7]))
    ja = SESSIONS.get_loc(ja_date)
    je = ja + 5
    tri = {d: 1000.0 * (1.001 ** i) for i, d in enumerate(SESSIONS)}

    def price(e, si):
        if si < ja:
            return 100.0
        if si <= je:
            return 100.0 + 10.0 * (si - ja) / 5
        return 110.0

    filings = make_filings(0, "Standalone", REV, PAT)
    early = SESSIONS[ja + 3]
    late = SESSIONS[ja + 10]
    df = run_build(tmp_path, "t8", filings, [prow(0, early), prow(0, late)],
                   price_fn=price)
    r_early, r_late = row_at(df, 0, early), row_at(df, 0, late)
    assert pd.isna(r_early["pead_car_5d"])
    exp = (110.0 / 100.0 - 1.0) - (tri[SESSIONS[je]] / tri[ja_date] - 1.0)
    assert r_late["pead_car_5d"] == pytest.approx(exp)
    assert r_late["days_since_last_result"] == (late - ja_date).days


def test_sector_normalization_size_buckets_isin_filter(tmp_path):
    date = "2021-02-28"
    rows = []
    for i in range(505):
        rows.append(prow(i, date, mcap=1e12 - i * 1e6))
    rows.append(prow(505, date, mcap=np.nan))
    rows[0]["sector"] = "AUTOMOBILE"
    rows[1]["sector"] = "HEALTHCARE SERVICES"
    rows[2]["sector"] = None
    rows[3]["sector"] = None
    rows[4]["sector"] = "CONSUMER GOODS"
    bad_isin = ent_isin(0)[1][:7] + "02" + ent_isin(0)[1][9:]
    rows.append(prow(0, date, isin=bad_isin, mcap=1.0))  # bad ISIN (no 01 segment): dropped
    _, isin2 = ent_isin(2)
    feb_sessions = pd.bdate_range("2021-01-01", "2021-03-31")
    df = run_build(tmp_path, "t9", [], rows, industries=[(isin2, "Chemicals")],
                   entities_px=tuple(range(506)), sessions=feb_sessions)
    assert len(df) == 506
    counts = df["size_bucket"].value_counts().to_dict()
    assert counts == {"Large": 100, "Mid": 150, "Small": 250, "Micro": 6}
    by_rank = {int(ent_isin(i)[0][-3:]): None for i in range(0)}
    assert row_at(df, 99, date)["size_bucket"] == "Large"
    assert row_at(df, 100, date)["size_bucket"] == "Mid"
    assert row_at(df, 249, date)["size_bucket"] == "Mid"
    assert row_at(df, 250, date)["size_bucket"] == "Small"
    assert row_at(df, 499, date)["size_bucket"] == "Small"
    assert row_at(df, 500, date)["size_bucket"] == "Micro"
    assert row_at(df, 505, date)["size_bucket"] == "Micro"
    assert row_at(df, 0, date)["sector"] == "Automobile and Auto Components"
    assert row_at(df, 1, date)["sector"] == "Healthcare"
    assert row_at(df, 2, date)["sector"] == "Chemicals"
    assert row_at(df, 4, date)["sector"] == "Fast Moving Consumer Goods"
    assert (df["sector"] == "Unknown").sum() >= 1
    assert not (df["isin"] == bad_isin).any()


def test_staleness_blanks_and_feature_columns(tmp_path):
    filings = make_filings(0, "Standalone", REV[:8], PAT[:8])
    df = run_build(tmp_path, "t10", filings,
                   [prow(0, "2021-02-28", net_debt=8e7), prow(0, "2021-12-31")])
    for c in RESULTS_FEATURES:
        assert c in df.columns, c
    for n in TARGET_NAMES:
        assert f"target_{n}" in df.columns
    fresh = row_at(df, 0, "2021-02-28")
    stale = row_at(df, 0, "2021-12-31")
    assert fresh["ttm_rev_yoy"] == pytest.approx(sum(REV[4:8]) / sum(REV[0:4]) - 1)
    assert fresh["net_debt_to_rev"] == pytest.approx(8e7 / sum(REV[4:8]))
    assert fresh["roe"] == pytest.approx(0.12)
    assert fresh["is_financial"] in (False, 0)
    assert pd.isna(stale["ttm_rev_yoy"])
    assert pd.isna(stale["target_rev_4q"])
    assert pd.isna(stale["days_since_last_result"])
