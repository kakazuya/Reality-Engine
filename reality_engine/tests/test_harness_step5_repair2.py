"""One test per regression case of the second Step 5 check. Made-up data only."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json

import duckdb
import numpy as np
import pytest

from reality_engine.harness import ledger, multiple, step5, step5_data
from reality_engine.harness.adapter import Panel
from reality_engine.harness.data import Calendar, PriceBreaks, Snapshot, has_trading_pause
from reality_engine.harness.inference import reality_check
from reality_engine.harness.splits import assign_and_validate_splits
from reality_engine.tests.step5_support import CARDS, cards, grid, row, weekdays  # noqa: F401
from reality_engine.tests.test_harness_step5 import make_snapshot

HISTORY = ("CREATE TABLE symbol_isin_history(exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
           "first_date VARCHAR, last_date VARCHAR)")


def test_a_second_tune_row_cannot_replace_the_first(cards):
    cards.write(grid("H05", "tune"), split="tune")
    with pytest.raises(ValueError, match="already written"):
        cards.write(grid("H05", "tune", lambda i: 0.2), split="tune")


def test_partial_grid_wrong_settings_and_broken_rows_are_refused(cards):
    with pytest.raises(ValueError, match="complete grid"):
        cards.write(grid("H05")[:1])
    for change, message in (({"params": {}}, "params"), ({"p": 0.00001}, "does not follow"),
                            ({"t_stat": float("nan")}, "non-finite"), ({"monthly": {}}, "every month"),
                            ({"exit_status": {"scheduled": 1}}, "add up"),
                            ({"mean_monthly_excess": 5.0}, "does not follow")):
        rows = grid("H05")
        rows[3].update(change)
        with pytest.raises(ValueError, match=message):
            cards.write(rows)
    cards.write(grid("H05"))


def test_no_development_write_after_the_reservation(cards):
    cards.complete()
    cards.correct()
    cards.reserve()
    with pytest.raises(ValueError, match="after the reservation"):
        cards.write(grid("H05", "tune"), split="tune")


def test_no_reservation_before_the_stored_correction(cards):
    for split in ledger.DEV_SPLITS:
        cards.write(grid("H05", split), split=split)
    with pytest.raises(ValueError, match="correction"):
        cards.reserve()
    with pytest.raises(ValueError, match="incomplete"):
        cards.correct()


def test_only_registered_card_ids(cards):
    for bad in ("H03_v1", "H03_vX", "H01", "H01_v2", "H06", "H08"):
        with pytest.raises(ValueError, match="Unregistered"):
            step5.variants(bad)
    with pytest.raises(ValueError, match="Unregistered"):
        cards.write(grid("H05"), card="H08")


def test_a_new_card_version_has_its_own_variant_ids(monkeypatch):
    monkeypatch.setitem(step5.CARD_IDS, "H03_v2", "H03")
    old, new = [v for v, _ in step5.variants("H03")], [v for v, _ in step5.variants("H03_v2")]
    assert not set(old) & set(new)


def test_a_dirty_tree_cannot_freeze(tmp_path):
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "reality_engine").mkdir()
    (tmp_path / "reality_engine/x.py").write_text("x = 1\n")
    with pytest.raises(ValueError, match="not clean"):
        ledger.code_state(tmp_path)


CAL = Calendar(weekdays(date(2024, 1, 1), date(2026, 3, 31)))


H05_5 = "H05|U2_10cr_covered|2.0|5"


def test_monday_forecast_cannot_enter_on_monday():
    monday = date(2025, 3, 3)
    events = [dict(row_id=i, forecast_date=monday, entry_date=d, exit_date=CAL.offset(d, 5))
              for i, d in enumerate((monday, date(2025, 3, 4), date(2025, 3, 5)))]
    out = assign_and_validate_splits(events, "H05", variant_id=H05_5, calendar=CAL, data_end="2025-12-31")
    assert [r["row_id"] for r in out["splits"]["tune"]] == [1]
    assert out["audit"]["excluded_by_reason"]["invalid_dates"] == 2


def test_a_2026_row_never_lands_in_a_development_period():
    events = [dict(row_id=1, forecast_date=date(2026, 1, 5), entry_date=date(2026, 1, 6),
                   exit_date=date(2026, 1, 13))]
    for dev in (False, True):
        out = assign_and_validate_splits(events, "H05", variant_id=H05_5, calendar=CAL,
                                         data_end="2025-12-31", dev=dev)
        assert sum(out["audit"]["rows_per_period"].values()) == 0


def test_no_close_after_entry_keeps_the_row_at_entry_price():
    out = step5.forward_exit([(date(2025, 3, 1), 80.0)], date(2025, 3, 3), date(2025, 3, 10),
                             date(2025, 12, 31), 100.0)
    assert (out["status"], out["exit_price"], out["second_price"], out["quote_date"]) == (
        "last_price", 100.0, 0.0, date(2025, 3, 3))
    with pytest.raises(ValueError, match="period end"):
        step5.forward_exit([], date(2025, 3, 3), date(2026, 1, 5), date(2025, 12, 31), 100.0)


def test_a_break_after_entry_keeps_the_row_with_a_second_value():
    d = weekdays(date(2025, 3, 3), date(2025, 3, 7))
    traded = [(d[0], 100.0), (d[1], 95.0), (d[2], 20.0), (d[3], 22.0)]
    out = step5.position_exit(traded, dict(traded), d[0], d[3], d[4], 100.0, breaks=[d[2]])
    assert (out["status"], out["exit_price"], out["exit_date"], out["release_date"]) == (
        "price_break", 95.0, d[1], d[3])
    assert out["second_price"] == pytest.approx(20.0)
    up = dict(traded) | {d[2]: 300.0}
    assert step5.position_exit(traded, up, d[0], d[3], d[4], 100.0, breaks=[d[2]])["second_price"] == 95.0
    assert not step5.position_exit(traded, dict(traded), d[2], d[3], d[4], 20.0, breaks=[d[2]])["crosses_break"]


def test_timestamps_are_read_in_ist_and_naive_ones_refused():
    monday_0930 = datetime(2025, 3, 3, 4, 0, tzinfo=timezone.utc)
    assert step5.first_open_after(CAL, monday_0930) == date(2025, 3, 4)
    with pytest.raises(ValueError, match="Naive"):
        step5.first_open_after(CAL, datetime(2025, 3, 3, 4, 0))


def test_upper_circuit_uses_the_tick_rounded_limit_and_a_finite_band():
    assert not step5.opens_at_upper_circuit(109.95, 100.0, "10")
    assert step5.opens_at_upper_circuit(110.0, 100.0, "10")
    for band in (float("nan"), None, "", "x"):
        assert step5.opens_at_upper_circuit(105.0, 100.0, band)
    # 2:1 split ex-date: the reference is half the previous raw close.
    assert step5.opens_at_upper_circuit(55.0, 100.0, "10", adjustment=0.5)
    assert step5.upper_circuit_limit(33.33, "5") == pytest.approx(34.95)


def test_a_symbol_move_links_companies_only_from_its_date(tmp_path):
    days = weekdays(date(2025, 6, 2), date(2025, 7, 31))
    doc = "(isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR"
    extra = [HISTORY,
             "INSERT INTO symbol_isin_history VALUES "
             "('NSE','BEE','INE001A01010','2019-01-01','2025-06-30'),"
             "('NSE','BEE','INE002B01018','2025-07-01','2025-07-31')",
             f"CREATE TABLE cc_docs{doc})", f"CREATE TABLE ar_docs{doc}, filed_at_source VARCHAR)",
             "CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, "
             "known_at_precision VARCHAR, same_issuer BIGINT)",
             "INSERT INTO cc_docs VALUES ('INE001A01010','ok','2025-05-01','second')",
             "INSERT INTO ar_docs VALUES ('INE001A01010','done','2025-05-01','second','bse_feed')",
             "INSERT INTO results_filings VALUES ('INE001A01010','ok','2025-05-01','second',1)"]
    snap = make_snapshot(tmp_path / "u.duckdb", [("INE001A", "INE001A01010", days),
                                                ("INE002B", "INE002B01018", days)], days, extra=extra)
    with Snapshot(snap) as s:
        panel = Panel(s.connection, end_date="2025-07-31")
        out = step5_data.u10cr_covered(s.connection, panel)
    b = panel.col["INE002B"]
    since = int(np.searchsorted(panel.days, np.datetime64("2025-07-01")))
    assert not out["covered"][:since, b].any() and out["covered"][since:, b].all()


def test_two_successors_make_the_link_ambiguous():
    con = duckdb.connect()
    con.execute("CREATE TABLE security_master(isin VARCHAR, issuer VARCHAR)")
    con.execute(HISTORY)
    con.execute("INSERT INTO security_master VALUES ('INE001A01010','INE001A'),"
                "('INE002B01018','INE002B'), ('INE003C01016','INE003C')")
    con.execute("INSERT INTO symbol_isin_history VALUES "
                "('NSE','X','INE001A01010','2019-01-01','2025-06-30'),"
                "('NSE','X','INE002B01018','2025-07-01','2025-12-31'),"
                "('BSE','Y','INE001A01010','2019-01-01','2025-06-30'),"
                "('BSE','Y','INE003C01016','2025-07-01','2025-12-31')")
    _, predecessors, ambiguous, _ = step5_data._issuer_links(con)
    assert predecessors == {} and ambiguous == 2


def test_a_negative_value_does_not_pass_the_liquidity_floor(tmp_path):
    days = weekdays(date(2025, 3, 3), date(2025, 3, 11))
    snap = make_snapshot(tmp_path / "s.duckdb", [("A", "INE001A01010", days)], days, extra=[
        "UPDATE px_daily SET value_inr=-1 WHERE date='2025-03-03'"])
    with Snapshot(snap) as s:
        panel = Panel(s.connection, end_date="2025-03-11")
    assert np.isnan(panel.weekly_avg5[5, 0]) and np.isfinite(panel.weekly_avg5[6, 0])


def test_only_a_whole_pause_inside_the_window_counts():
    pauses = [(date(2025, 1, 1), date(2025, 2, 15))]
    assert not has_trading_pause(pauses, date(2025, 1, 20), date(2025, 2, 20))
    assert has_trading_pause(pauses, date(2025, 1, 1), date(2025, 2, 15))


def test_the_u2_mask_and_the_full_window_check(tmp_path):
    days = weekdays(date(2025, 1, 1), date(2025, 4, 30))
    make_snapshot(tmp_path / "s.duckdb", [("A", "INE001A01010", days)], days, extra=[
        "ALTER TABLE px_daily ADD COLUMN segment VARCHAR",
        "ALTER TABLE px_daily ADD COLUMN deliverable_qty DOUBLE",
        "ALTER TABLE px_daily ADD COLUMN delivery_pct DOUBLE",
        "UPDATE px_daily SET segment='EQ', deliverable_qty=10, delivery_pct=50",
        f"UPDATE px_daily SET segment='BE' WHERE date='{days[15]}'"])
    with Snapshot(tmp_path / "s.duckdb") as s:
        panel = Panel(s.connection, end_date="2025-04-30")
    assert panel.u2[14, 0] and not panel.u2[15, 0]
    assert step5.lookback_sessions("H05", step5.variants("H05")[0][1]) == 61
    # Signal at 60: the compulsory-delivery day is 45 sessions back.
    assert panel.window_exclusion("A", 60, 61, u2=True) == "u2_segment"
    assert panel.window_exclusion("A", 60, 21, u2=True) is None
    assert panel.window_exclusion("A", 40, 61) == "short_history"


def test_a_mixed_price_break_table_keeps_the_breaks_only():
    con = duckdb.connect()
    con.execute("CREATE TABLE price_break(entity_id VARCHAR, trade_date DATE, factor DOUBLE, kind VARCHAR)")
    con.execute("INSERT INTO price_break VALUES ('A','2025-01-06',0.5,'rights'),('A','2025-02-03',NULL,'break')")
    breaks = PriceBreaks.from_table(con)
    assert (breaks.factor_row_count, breaks.break_row_count) == (0, 1)


def test_exclusions_are_counted_as_companies_and_issuer_days_by_year(tmp_path):
    days = weekdays(date(2025, 1, 6), date(2025, 1, 31))
    doc = "(isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR"
    snap = make_snapshot(tmp_path / "u.duckdb", [("A", "INE001A01010", days)], days, extra=[
        HISTORY, f"CREATE TABLE cc_docs{doc})", f"CREATE TABLE ar_docs{doc}, filed_at_source VARCHAR)",
        "CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, "
        "known_at_precision VARCHAR, same_issuer BIGINT)",
        "INSERT INTO cc_docs VALUES ('INE001A01010','ok','2024-05-01','day')"])
    with Snapshot(snap) as s:
        out = step5_data.u10cr_covered(s.connection, Panel(s.connection, end_date="2025-01-31"))
    assert out["companies_by_year"][2025]["no_call"] == 1
    assert out["issuer_days_by_year"][2025]["no_call"] == len(days) - 5
    assert out["documents_without_proven_time_or_status"]["call"] == {2024: 1}


def test_h04_has_twelve_variants_and_no_rank_basis_or_year_horizon():
    listed = step5.variants("H04")
    assert len(listed) == 12
    assert {s["horizon"] for _, s in listed} == {30, 90, 180}
    assert all("rank_basis" not in s for _, s in listed)


def test_one_correction_over_the_whole_manifest(cards):
    cards.complete()
    out = cards.correct()
    assert out["family_size"] == 59 and len(out["variants"]) == 56
    with pytest.raises(ValueError, match="runs once"):
        cards.correct()
    cards.earlier(["r1", "r2", "absent"])
    with pytest.raises(ValueError, match="absent"):
        multiple.october_pvalues(cards.october)


def test_reality_check_uses_the_same_blocks_and_centres_each_series():
    months = [f"{y}-{m:02d}" for y in (2024, 2025) for m in range(1, 13)]
    strong = {m: (0.05 + 0.001 * (i % 5), 1) for i, m in enumerate(months)}
    flat = {m: (0.01 * (-1) ** (i // 2), 1) for i, m in enumerate(months)}
    out = reality_check({"a": strong, "b": flat}, draws=199)
    assert out["a"] == pytest.approx(1 / 200) and out["b"] > 0.5
    assert out == reality_check({"a": strong, "b": flat}, draws=199)
