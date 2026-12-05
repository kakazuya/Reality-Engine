"""Unit tests for T-260 ``forward_ocf_check`` and ``forward_miss_audit`` (synthetic, offline, zero live DB)."""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from reality_engine.research import forward_miss_audit as fma
from reality_engine.research import forward_ocf_check as foc


# --------------------------------------------------------------------------- #
# Part 1: forward_ocf_check unit & synthetic DuckDB tests
# --------------------------------------------------------------------------- #
def test_parse_ar_unit_to_crore_factor():
    assert foc.parse_ar_unit_to_crore_factor("Rs crore") == (1.0, "crore")
    assert foc.parse_ar_unit_to_crore_factor("crores") == (1.0, "crore")
    assert foc.parse_ar_unit_to_crore_factor("Rs lakh") == (0.01, "lakh")
    assert foc.parse_ar_unit_to_crore_factor("H lacs") == (0.01, "lakh")
    assert foc.parse_ar_unit_to_crore_factor("Rs. in Lakhs") == (0.01, "lakh")
    assert foc.parse_ar_unit_to_crore_factor("Rs million") == (0.1, "million")
    assert foc.parse_ar_unit_to_crore_factor("Rs thousand") == (1e-4, "thousand")
    assert foc.parse_ar_unit_to_crore_factor("Rs.") == (1e-7, "rupee")
    assert foc.parse_ar_unit_to_crore_factor("number") == (None, "non_currency")
    assert foc.parse_ar_unit_to_crore_factor("USD million") == (None, "non_currency")


def test_parse_ar_period_fy_avoids_comparative_leak():
    # Comparative prior-year column inside FY24 AR must resolve to 2023, NOT 2024
    assert foc.parse_ar_period_fy("FY23", "2024-03-31") == (2023, "period")
    assert foc.parse_ar_period_fy("FY2025", "2025-03-31") == (2025, "period")
    assert foc.parse_ar_period_fy("2022-23", "2024-03-31") == (2023, "period")
    assert foc.parse_ar_period_fy("As at March 31, 2022", "2023-03-31") == (2022, "period")
    assert foc.parse_ar_period_fy("", "2024-03-31") == (2024, "fiscal_year")


def test_classify_scale_ratio():
    assert foc.classify_scale_ratio(100.0, 100.4) == "exact_match"
    assert foc.classify_scale_ratio(100.0, 103.0) == "near_match"
    assert foc.classify_scale_ratio(-50.0, 50.0) == "sign_flip"
    assert foc.classify_scale_ratio(10.0, 1000.0) == "scale_1e-2_100x_lakh_crore"
    assert foc.classify_scale_ratio(1000.0, 10.0) == "scale_100x_lakh_crore"
    assert foc.classify_scale_ratio(100.0, 1000.0) == "scale_1e-1_10x_mn_crore"
    assert foc.classify_scale_ratio(500.0, 0.5) == "scale_1000x_rf_hi"


def test_forward_ocf_check_synthetic_duckdb(tmp_path: Path):
    db_path = tmp_path / "synthetic_truth.duckdb"
    out_dir = tmp_path / "out_ocf"
    con = duckdb.connect(str(db_path))
    try:
        con.execute("""
            CREATE TABLE results_filings (
                file VARCHAR, taxonomy VARCHAR, trading_isin VARCHAR, symbol VARCHAR,
                consolidated VARCHAR, reporting_quarter VARCHAR, index_period VARCHAR,
                period_start VARCHAR, period_end VARCHAR, fy_start VARCHAR, fy_end VARCHAR,
                known_at_utc TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE results_facts (
                file VARCHAR, concept VARCHAR, context VARCHAR, period_start VARCHAR,
                period_end VARCHAR, instant VARCHAR, value DOUBLE, unit VARCHAR,
                decimals VARCHAR, period_kind VARCHAR
            )
        """)
        con.execute("""
            CREATE TABLE ar_facts (
                isin VARCHAR, symbol VARCHAR, fiscal_year VARCHAR, period VARCHAR,
                basis VARCHAR, category VARCHAR, item VARCHAR, value_raw VARCHAR,
                value DOUBLE, unit VARCHAR, value_check VARCHAR, known_at_utc TIMESTAMP
            )
        """)
        # 1. Q4-stamped FourD FY OCF (matches AR exact)
        # 2. Scale mismatch 100x (lakh mislabelled crore in AR)
        # 3. Sign flip (AR positive on "used in")
        # 4. ShareholdersFunds-only filing (no Equity concept)
        con.execute("""
            INSERT INTO results_filings VALUES
            ('f1', 'INDAS', 'INE001A01011', 'ALPHA', 'Consolidated', 'Yearly', 'Quarterly', '2023-01-01', '2023-03-31', '2022-04-01', '2023-03-31', TIMESTAMP '2023-05-20 10:00:00'),
            ('f2', 'INDAS', 'INE002A01012', 'BETA',  'Standalone',   'Yearly', 'Quarterly', '2022-04-01', '2023-03-31', '2022-04-01', '2023-03-31', TIMESTAMP '2023-05-25 10:00:00'),
            ('f3', 'INDAS', 'INE003A01013', 'GAMMA', 'Standalone',   'Yearly', 'Quarterly', '2022-04-01', '2023-03-31', '2022-04-01', '2023-03-31', TIMESTAMP '2023-05-28 10:00:00'),
            ('f4', 'INTEGRATED', 'INE004A01014', 'DELTA', 'Standalone', 'Fourth quarter', 'Quarterly', '2024-04-01', '2025-03-31', '2024-04-01', '2025-03-31', TIMESTAMP '2025-05-28 10:00:00')
        """)
        con.execute("""
            INSERT INTO results_facts VALUES
            ('f1', 'CashFlowsFromUsedInOperatingActivities', 'FourD', '2023-01-01', '2023-03-31', NULL, -3601000000.0, 'INR', '-5', 'year_to_date'),
            ('f2', 'CashFlowsFromUsedInOperatingActivities', 'FourD', '2022-04-01', '2023-03-31', NULL, 1000000000.0,  'INR', '-5', 'year_to_date'),
            ('f3', 'CashFlowsFromUsedInOperatingActivities', 'FourD', '2022-04-01', '2023-03-31', NULL, -500000000.0,  'INR', '-5', 'year_to_date'),
            ('f4', 'ShareholdersFunds', 'OneI', NULL, NULL, '2025-03-31', 2500000000.0, 'INR', '-5', 'instant')
        """)
        con.execute("""
            INSERT INTO ar_facts VALUES
            ('INE001A01011', 'ALPHA', '2023-03-31', 'FY23', 'consolidated', 'cash_flow', 'Net cash flow from operating activities', '(36,010)', -36010.0, 'Rs lakh', 'page', TIMESTAMP '2023-08-10 10:00:00'),
            ('INE002A01012', 'BETA',  '2023-03-31', 'FY23', 'standalone',   'cash_flow', 'Net cash flow from operating activities', '10,000',   10000.0,  'Rs crore', 'page', TIMESTAMP '2023-08-12 10:00:00'),
            ('INE003A01013', 'GAMMA', '2023-03-31', 'FY23', 'standalone',   'cash_flow', 'Net cash used in operating activities',   '5,000',    5000.0,   'Rs lakh', 'page', TIMESTAMP '2023-08-15 10:00:00'),
            ('INE004A01014', 'DELTA', '2025-03-31', 'FY25', 'standalone',   'capital_management', 'Total equity', '25,000', 25000.0, 'Rs lakh', 'page', TIMESTAMP '2025-08-15 10:00:00'),
            ('INE005A01015', 'EPSIL', '2021-03-31', 'FY21', 'standalone',   'capital_management', 'Total equity', '12,000', 12000.0, 'Rs lakh', 'page', TIMESTAMP '2021-08-15 10:00:00')
        """)
    finally:
        con.close()

    res = foc.run_audit(db_path, out_dir, start_fy=2021, end_fy=2025)
    assert res["paired_rows"] == 4
    assert res["scale_mismatches"] == 1
    assert res["sign_flips"] == 1
    assert (out_dir / "ocf_equity_audit.md").exists()
    assert (out_dir / "ocf_equity_audit.csv").exists()

    paired = pd.read_csv(out_dir / "ocf_equity_audit.csv")
    status_by_sym = dict(zip(paired["symbol"], paired["status"]))
    assert status_by_sym["ALPHA"] == "exact_match"
    assert status_by_sym["BETA"] == "scale_1e-2_100x_lakh_crore"
    assert status_by_sym["GAMMA"] == "sign_flip"
    assert status_by_sym["DELTA"] == "exact_match"

    # EPSIL FY21 equity is an AR-only coverage gain
    cov = res["coverage"]
    eq_2021 = cov[(cov["metric"] == "equity") & (cov["fy"] == 2021)].iloc[0]
    assert int(eq_2021["ar_exact_only_gain"]) == 1


# --------------------------------------------------------------------------- #
# Part 2: forward_miss_audit unit & synthetic end-to-end tests
# --------------------------------------------------------------------------- #
def _build_synthetic_panel(path: Path) -> Path:
    """Create a 15-stock single-date synthetic panel with clear PAT misses, Rev misses, and cheap-PE traps."""
    rows = []
    for i in range(1, 16):
        isin = f"INE{i:03d}A01010"
        sym = f"STK{i:02d}"
        est_pat = 100.0
        fwd_pat = 100.0
        est_rev = 1000.0
        fwd_rev = 1000.0
        fwd_ey = 0.04 + 0.002 * i
        ret = 0.05 + 0.01 * i
        if i == 1:
            # Huge PAT miss -> deterministic one_off_exceptional
            est_pat, fwd_pat = 500.0, 50.0
        elif i == 2:
            # Huge PAT miss -> ambiguous PIT text -> goes to Kilo :free
            est_pat, fwd_pat = 420.0, 60.0
        elif i == 3:
            # Huge PAT miss -> zero PIT text -> no_pit_evidence
            est_pat, fwd_pat = 380.0, 55.0
        elif i == 4:
            # Huge Revenue miss -> deterministic capex_delay
            est_rev, fwd_rev = 2500.0, 800.0
        elif i == 14:
            # Cheap-forward-PE trap (top quintile EY, bottom quintile return) -> deterministic margin_shock
            fwd_ey, ret = 0.22, -0.55
        elif i == 15:
            # Cheap-forward-PE trap -> unresolved -> Kilo :free
            fwd_ey, ret = 0.25, -0.62
        rows.append({
            "entity_id": isin[:7],
            "isin": isin,
            "symbol": sym,
            "sector": "Industrials",
            "date": "2024-03-31",
            "est_pat_1y": est_pat * 1e7,
            "fwd_1y_pat": fwd_pat * 1e7,
            "est_rev_1y": est_rev * 1e7,
            "fwd_1y_rev": fwd_rev * 1e7,
            "fwd_ey_1y": fwd_ey,
            "ret_ex_12m": ret,
        })
    df = pd.DataFrame(rows)
    df.to_parquet(path, index=False)
    return path


def _build_synthetic_sources(tmp_path: Path) -> tuple[Path, Path]:
    """Build synthetic read-only DuckDB (cc_items, bse_ann) + SQLite results_notes.db with PIT + future traps."""
    duck_path = tmp_path / "truth_synth.duckdb"
    con = duckdb.connect(str(duck_path))
    try:
        con.execute("CREATE TABLE security_master (isin VARCHAR, nse_symbol VARCHAR, bse_symbol VARCHAR, bse_code VARCHAR)")
        con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR)")
        con.execute("""
            CREATE TABLE cc_items (
                isin VARCHAR, list_name VARCHAR, metric VARCHAR, value VARCHAR, unit VARCHAR,
                period VARCHAR, direction VARCHAR, signal VARCHAR, statement VARCHAR,
                quote VARCHAR, known_at_utc TIMESTAMP
            )
        """)
        con.execute("""
            CREATE TABLE bse_ann (
                SCRIP_CD VARCHAR, symbol VARCHAR, CATEGORYNAME VARCHAR, SUBCATNAME VARCHAR,
                NEWSSUB VARCHAR, HEADLINE VARCHAR, known_at_utc TIMESTAMP
            )
        """)
        con.execute("""
            INSERT INTO security_master VALUES
            ('INE001A01010', 'STK01', 'STK01', '500001'),
            ('INE002A01010', 'STK02', 'STK02', '500002'),
            ('INE003A01010', 'STK03', 'STK03', '500003'),
            ('INE004A01010', 'STK04', 'STK04', '500004'),
            ('INE014A01010', 'STK14', 'STK14', '500014'),
            ('INE015A01010', 'STK15', 'STK15', '500015')
        """)
        con.execute("""
            INSERT INTO bse_code_isin VALUES
            ('500001', 'INE001A01010'), ('500002', 'INE002A01010'),
            ('500004', 'INE004A01010'), ('500014', 'INE014A01010'), ('500015', 'INE015A01010')
        """)
        # STK01: PIT exceptional item note in SQLite + FUTURE post-cutoff distractor in cc_items (MUST BE BLOCKED!)
        # STK02: PIT ambiguous cc_item (no strong regex trigger -> goes to Kilo)
        # STK03: ONLY future announcement (known_at > 2024-03-31 10:00 UTC) -> MUST become no_pit_evidence!
        # STK04: PIT capex commissioning delay in bse_ann
        # STK14: PIT raw material spike + EBITDA margin compression in cc_items
        # STK15: PIT mixed/soft statement -> unresolved -> goes to Kilo
        con.execute("""
            INSERT INTO cc_items VALUES
            ('INE001A01010', 'risk', 'future_leak', '50', '%', 'FY25', 'down', 'neg',
             'FUTURE LEAK: geopolitical war and tariff shock after cutoff', 'future quote', TIMESTAMP '2024-04-05 12:00:00'),
            ('INE002A01010', 'commentary', 'business_update', '', '', 'Q3FY24', 'neutral', 'mixed',
             'Management noted evolving product mix across regional distributors in Q3', '', TIMESTAMP '2024-02-14 09:00:00'),
            ('INE014A01010', 'margin', 'ebitda_margin', '-450', 'bps', 'Q3FY24', 'down', 'neg',
             'EBITDA margin compressed sharply as raw material cost spiked during the quarter',
             'raw material cost spiked and margin compressed', TIMESTAMP '2024-02-10 08:00:00'),
            ('INE015A01010', 'commentary', 'general', '', '', 'Q3FY24', 'neutral', '',
             'Working capital days moved slightly higher while channel partners evaluated pricing', '', TIMESTAMP '2024-01-25 07:00:00')
        """)
        con.execute("""
            INSERT INTO bse_ann VALUES
            ('500003', 'STK03', 'Company Update', 'Press Release / Media Release',
             'Post-cutoff disclosure', 'Future exceptional item disclosed in April 2024', TIMESTAMP '2024-04-01 10:00:00'),
            ('500004', 'STK04', 'Company Update', 'Press Release / Media Release',
             'Plant commissioning delayed', 'Commercial production and plant commissioning delayed by 9 months due to pending environmental clearance', TIMESTAMP '2024-01-20 06:00:00'),
            ('500002', 'STK02', 'Insider Trading / SAST', 'Closure of Trading Window',
             'Closure of Trading Window', 'Routine trading window closure', TIMESTAMP '2024-03-28 06:00:00')
        """)
    finally:
        con.close()

    # SQLite results_notes.db with IST timestamps (including a same-day 17:00 IST post-close trap -> 11:30 UTC > 10:00 UTC!)
    notes_path = tmp_path / "results_notes.db"
    scon = sqlite3.connect(str(notes_path))
    try:
        scon.execute("""
            CREATE TABLE notes (
                isin TEXT, fy_q TEXT, note_no INTEGER, header TEXT, body TEXT, known_at TEXT
            )
        """)
        scon.executemany(
            "INSERT INTO notes VALUES (?, ?, ?, ?, ?, ?)",
            [
                (
                    "INE001A01010", "Q3FY24", 4, "STK01 Q3FY24 Note 4",
                    "Results include an exceptional gain of Rs 180 crore from profit on sale of subsidiary and one-time tax reversal.",
                    "2024-02-12T14:30:00",  # 09:00 UTC <= 2024-03-31 10:00 UTC (PIT OK)
                ),
                (
                    "INE003A01010", "Q4FY24", 2, "STK03 same-day post-close IST trap",
                    "Exceptional impairment loss of Rs 200 crore booked after market close.",
                    "2024-03-31T17:00:00",  # 11:30 UTC > 10:00 UTC (15:30 IST cutoff!) -> MUST BE BLOCKED!
                ),
            ],
        )
        scon.commit()
    finally:
        scon.close()

    return duck_path, notes_path


def test_free_kilo_guard_forbids_paid_models_and_other_gateways():
    fma.validate_free_kilo_model("nvidia/nemotron-3-ultra-550b-a55b:free", fma.KILO_BASE)
    with pytest.raises(ValueError, match=":free"):
        fma.validate_free_kilo_model("anthropic/claude-sonnet-4", fma.KILO_BASE)
    with pytest.raises(ValueError, match=":free"):
        fma.validate_free_kilo_model("hy4-flash-free", fma.KILO_BASE)
    with pytest.raises(ValueError, match="Kilo gateway"):
        fma.validate_free_kilo_model("nvidia/nemotron-3-ultra-550b-a55b:free", "https://api.openai.com/v1")


def test_parse_kilo_json_reply_handles_fences_and_rejects_invalid_tags():
    fenced = '```json\n{"primary_reason": "volume_demand_miss", "secondary_reason": "margin_shock", "confidence": "high", "evidence_quote": "weak demand", "explanation": "Demand fell."}\n```'
    parsed = fma.parse_kilo_json_reply(fenced)
    assert parsed is not None
    assert parsed["primary_reason"] == "volume_demand_miss"
    assert parsed["secondary_reason"] == "margin_shock"
    assert fma.parse_kilo_json_reply('{"primary_reason": "made_up_tag"}') is None
    assert fma.parse_kilo_json_reply("not json") is None


def test_pit_filtering_deterministic_kilo_cache_and_graceful_skip(tmp_path: Path):
    panel_path = _build_synthetic_panel(tmp_path / "forward_panel.parquet")
    duck_path, notes_path = _build_synthetic_sources(tmp_path)
    cache_path = tmp_path / "kilo_miss_cache.json"
    csv_path = tmp_path / "cases.csv"
    report_path = tmp_path / "report.md"

    calls: list[str] = []

    def fake_kilo_ok(base: str, model: str, api_key: str, prompt: str) -> tuple[int, str, float]:
        fma.validate_free_kilo_model(model, base)
        calls.append(prompt)
        reply = json.dumps({
            "primary_reason": "volume_demand_miss",
            "secondary_reason": None,
            "confidence": "medium",
            "evidence_quote": "evolving product mix",
            "explanation": "Distributor channel mix softened prior to the 1y miss.",
        })
        return 200, reply, 0.0

    # Run 1: Live (mocked) Kilo calls on unresolved cases ONLY
    res1 = fma.run_miss_audit(
        panel_path,
        duck_path,
        results_notes_db=notes_path,
        cache_path=cache_path,
        cases_csv_path=csv_path,
        report_path=report_path,
        n_pat_misses=3,
        n_rev_misses=1,
        n_traps=2,
        max_total=10,
        chat_fn=fake_kilo_ok,
        keys_override=[("KILO_API_KEY", "dummy-test-key")],
    )

    by_sym = {c.symbol: c for c in res1["cases"]}
    # Strict PIT: STK01 future cc_item blocked, STK03 future bse_ann + post-close 17:00 IST note blocked!
    assert res1["snippet_counts"]["pit_violations_blocked"] >= 3
    for c in res1["cases"]:
        assert all(s.known_at_utc <= c.as_of_utc for s in c.snippets)

    # Deterministic resolutions (no Kilo call needed)
    assert by_sym["STK01"].method == "deterministic"
    assert by_sym["STK01"].final_reason == "one_off_exceptional"
    assert by_sym["STK04"].method == "deterministic"
    assert by_sym["STK04"].final_reason == "capex_delay"
    assert by_sym["STK14"].method == "deterministic"
    assert by_sym["STK14"].final_reason == "margin_shock"

    # Zero PIT snippets (only post-cutoff records existed) -> no_pit_evidence, NOT sent to Kilo
    assert by_sym["STK03"].method == "no_pit_evidence"
    assert by_sym["STK03"].final_reason == "no_pit_evidence"

    # Unresolved cases with PIT snippets (STK02, STK15) -> sent to Kilo :free
    assert by_sym["STK02"].method == "kilo_free"
    assert by_sym["STK02"].final_reason == "volume_demand_miss"
    assert by_sym["STK15"].method == "kilo_free"
    assert len(calls) == 2
    assert cache_path.exists()
    assert csv_path.exists()
    assert report_path.exists()

    # Run 2: Replay with same cache -> 0 new live calls!
    def fail_if_called(*_args):
        raise AssertionError("Should have hit JSON cache with 0 live calls")

    res2 = fma.run_miss_audit(
        panel_path,
        duck_path,
        results_notes_db=notes_path,
        cache_path=cache_path,
        cases_csv_path=csv_path,
        report_path=report_path,
        n_pat_misses=3,
        n_rev_misses=1,
        n_traps=2,
        max_total=10,
        chat_fn=fail_if_called,
        keys_override=[("KILO_API_KEY", "dummy-test-key")],
    )
    assert res2["kilo_stats"]["cache_hits"] == 2
    assert res2["kilo_stats"]["live_calls"] == 0
    assert res2["kilo_stats"]["tagged"] == 2

    # Run 3: Graceful skip on HTTP 401 (revoked key) with fresh cache -> no crash, no paid fallback
    def fake_kilo_401(base: str, model: str, api_key: str, prompt: str) -> tuple[int, str, float]:
        return 401, "Unauthorized: key revoked", 0.0

    res3 = fma.run_miss_audit(
        panel_path,
        duck_path,
        results_notes_db=notes_path,
        cache_path=tmp_path / "empty_cache_401.json",
        cases_csv_path=tmp_path / "cases_401.csv",
        report_path=tmp_path / "report_401.md",
        n_pat_misses=3,
        n_rev_misses=1,
        n_traps=2,
        max_total=10,
        chat_fn=fake_kilo_401,
        keys_override=[("KILO_API_KEY", "revoked-key")],
    )
    assert res3["kilo_stats"]["status"] == "skipped_http_401"
    assert res3["kilo_stats"]["live_calls"] == 1  # stops immediately after 401, doesn't hammer
    assert "401" in (tmp_path / "report_401.md").read_text(encoding="utf-8")

    # Run 4: Graceful skip when KILO_API_KEY is unset
    res4 = fma.run_miss_audit(
        panel_path,
        duck_path,
        results_notes_db=notes_path,
        cache_path=tmp_path / "empty_cache_nokey.json",
        cases_csv_path=tmp_path / "cases_nokey.csv",
        report_path=tmp_path / "report_nokey.md",
        n_pat_misses=3,
        n_rev_misses=1,
        n_traps=2,
        max_total=10,
        keys_override=[],
    )
    assert res4["kilo_stats"]["status"] == "skipped_no_key"
    assert res4["kilo_stats"]["live_calls"] == 0


def test_kilo_429_quota_failover_and_graceful_stop(tmp_path: Path):
    panel_path = _build_synthetic_panel(tmp_path / "forward_panel.parquet")
    duck_path, notes_path = _build_synthetic_sources(tmp_path)
    used_keys: list[str] = []

    def fake_429(_base: str, _model: str, api_key: str, _prompt: str) -> tuple[int, str, float]:
        used_keys.append(api_key)
        return 429, "free model usage limit exceeded", 0.0

    res = fma.run_miss_audit(
        panel_path,
        duck_path,
        results_notes_db=notes_path,
        cache_path=tmp_path / "cache_429.json",
        cases_csv_path=tmp_path / "cases_429.csv",
        report_path=tmp_path / "report_429.md",
        n_pat_misses=3,
        n_rev_misses=1,
        n_traps=2,
        max_total=10,
        chat_fn=fake_429,
        keys_override=[("KILO_API_KEY", "k1"), ("KILO_API_KEY_2", "k2")],
    )
    assert used_keys == ["k1", "k2"]
    assert res["kilo_stats"]["status"] == "skipped_quota_429"


def test_deterministic_classifier_guidance_cut_and_macro():
    dt = datetime(2024, 2, 1, 10, 0, tzinfo=timezone.utc)
    g = fma.classify_deterministic([
        fma.PitSnippet("cc_items", dt, "cc", "Management lowered FY25 revenue guidance from 20% to 8% citing slowdown.")
    ])
    assert g["resolved"] is True
    assert g["reason"] == "guidance_cut_ignored"

    m = fma.classify_deterministic([
        fma.PitSnippet("bse_ann", dt, "ann", "Operations hit by Red Sea geopolitical disruptions and China dumping tariffs.")
    ])
    assert m["resolved"] is True
    assert m["reason"] == "unpredictable_macro"


def test_duckdb_native_results_notes_table_pit(tmp_path: Path):
    duck_path = tmp_path / "duck_with_notes.duckdb"
    con = duckdb.connect(str(duck_path))
    try:
        con.execute("CREATE TABLE results_notes (isin VARCHAR, header VARCHAR, body VARCHAR, known_at_utc TIMESTAMP)")
        con.execute("""
            INSERT INTO results_notes VALUES
            ('INE001A01010', 'Q3FY24', 'Discontinued operations charge of Rs 45 crore', TIMESTAMP '2024-02-15 08:00:00'),
            ('INE001A01010', 'Q4FY24', 'Future post-cutoff note must be blocked', TIMESTAMP '2024-05-15 08:00:00')
        """)
    finally:
        con.close()

    case = fma.AuditCase(
        case_id="C01", bucket="pat_miss", isin="INE001A01010", symbol="STK01", sector="Tech",
        as_of_date="2024-03-31", as_of_utc=fma.as_of_cutoff_utc("2024-03-31"),
        est_pat_1y=100.0, fwd_1y_pat=20.0, pat_miss_pct=4.0,
        est_rev_1y=None, fwd_1y_rev=None, rev_miss_pct=None,
        fwd_ey_1y=0.05, fwd_ret_1y=-0.2, scale_label="raw",
    )
    counts = fma.fetch_pit_snippets_for_cases([case], duck_path)
    assert counts["results_notes"] == 1
    assert counts["pit_violations_blocked"] == 1
    assert len(case.snippets) == 1
    assert "Discontinued operations" in case.snippets[0].text


def test_flag_split_between_filing_and_date(tmp_path: Path):
    duck_path = tmp_path / "duck_split.duckdb"
    con = duckdb.connect(str(duck_path))
    try:
        con.execute("CREATE TABLE entity (entity_id VARCHAR, latest_isin VARCHAR)")
        con.execute("CREATE TABLE adj_factor (entity_id VARCHAR, ex_date TIMESTAMP, kind VARCHAR, price_factor DOUBLE)")
        con.execute("CREATE TABLE results_key (trading_isin VARCHAR, period_end VARCHAR, known_at_utc TIMESTAMP)")
        con.execute("INSERT INTO entity VALUES ('INE999A', 'INE999A01010'), ('INE888A', 'INE888A01010')")
        # INE999A split on 2023-08-10, AFTER latest PIT filing period_end 2023-06-30 and BEFORE as_of 2023-08-31
        # INE888A split on 2023-02-01, BEFORE latest PIT filing period_end 2023-06-30 (already reflected in filing!)
        con.execute("""
            INSERT INTO adj_factor VALUES
            ('INE999A', TIMESTAMP '2023-08-10 00:00:00', 'split', 0.1),
            ('INE888A', TIMESTAMP '2023-02-01 00:00:00', 'split', 0.5)
        """)
        con.execute("""
            INSERT INTO results_key VALUES
            ('INE999A01010', '2023-06-30', TIMESTAMP '2023-08-01 10:00:00'),
            ('INE888A01010', '2023-06-30', TIMESTAMP '2023-08-01 10:00:00')
        """)
    finally:
        con.close()

    c_hit = fma.AuditCase(
        case_id="C01", bucket="cheap_pe_trap", isin="INE999A01010", symbol="SPLITCO", sector="Tech",
        as_of_date="2023-08-31", as_of_utc=fma.as_of_cutoff_utc("2023-08-31"),
        est_pat_1y=50.0, fwd_1y_pat=50.0, pat_miss_pct=0.0,
        est_rev_1y=None, fwd_1y_rev=None, rev_miss_pct=None,
        fwd_ey_1y=0.40, fwd_ret_1y=-0.50, scale_label="raw",
    )
    c_clean = fma.AuditCase(
        case_id="C02", bucket="cheap_pe_trap", isin="INE888A01010", symbol="CLEANCO", sector="Tech",
        as_of_date="2023-08-31", as_of_utc=fma.as_of_cutoff_utc("2023-08-31"),
        est_pat_1y=50.0, fwd_1y_pat=50.0, pat_miss_pct=0.0,
        est_rev_1y=None, fwd_1y_rev=None, rev_miss_pct=None,
        fwd_ey_1y=0.20, fwd_ret_1y=-0.40, scale_label="raw",
    )
    panel = pd.DataFrame([
        {"entity_id": "INE999A", "isin": "INE999A01010", "date": "2023-08-31", "fwd_ey_1y": 4.2},
        {"entity_id": "INE888A", "isin": "INE888A01010", "date": "2023-08-31", "fwd_ey_1y": 2.1},
    ])
    res = fma.flag_split_between_filing_and_date([c_hit, c_clean], duck_path, panel=panel)
    assert c_hit.split_between_filing_and_date is True
    assert "split@2023-08-10" in c_hit.split_detail
    assert c_clean.split_between_filing_and_date is False
    assert res["cases_flagged"] == 1
    assert res["traps_flagged"] == 1
    assert res["ey_outliers_total"] == 2
    assert res["ey_outliers_split_driven"] == 1


