"""Step 5 repair rules on made-up data only. No real outcome is read or computed."""
from __future__ import annotations

from datetime import date, datetime, timedelta
import json
from pathlib import Path
import re

import duckdb
import numpy as np
import pytest

from reality_engine.harness import ledger, step5, step5_data
from reality_engine.harness.adapter import Panel, load_indexes
from reality_engine.harness.data import IST, Calendar, Snapshot, file_sha256
from reality_engine.harness.splits import SplitSpec, _assign, assign_and_validate_splits
from reality_engine.tests.step5_support import CARDS, cards, grid, row, weekdays, write_inputs  # noqa: F401

BACKTESTS = Path(__file__).resolve().parents[2] / "tasks/backtests"


def test_unknown_split_labels_are_refused(cards):
    first = step5.variants("H05")[0][0]
    for split in ("final_test", "holdout", None):
        with pytest.raises(ValueError, match="Unknown split label"):
            cards.write([row("H05", first)], split=split)


def test_one_2026_run_per_card_and_reserve_uses_it_up(cards):
    cards.complete()
    cards.correct()
    best = step5.variants("H05")[-1][0]
    with pytest.raises(ValueError, match="seal"):
        cards.write([row("H05", best, "final_test_2026")], split="final_test_2026")
    seal = cards.reserve()
    assert seal["variant_id"] == best
    assert seal["settings"] == step5.variant_settings("H05", best)
    with pytest.raises(ValueError, match="already used"):
        cards.reserve()
    final = lambda vid: [row("H05", vid, "final_test_2026")]
    with pytest.raises(ValueError, match="opened"):  # reserved but the file never opened
        cards.write(final(best), split="final_test_2026", seal_id=seal["seal_id"])
    ledger.consume_reservation("H05", seal["seal_id"], **cards.sealed)
    with pytest.raises(ValueError, match="sealed variant"):
        cards.write(final(step5.variants("H05")[0][0]), split="final_test_2026", seal_id=seal["seal_id"])
    cards.write(final(best), split="final_test_2026", seal_id=seal["seal_id"])
    with pytest.raises(ValueError, match="already written"):
        cards.write(final(best), split="final_test_2026", seal_id=seal["seal_id"])


def test_a_one_byte_plan_edit_after_the_freeze_is_refused(cards):
    cards.write(grid("H05"))
    (cards.folder / "H05.md").write_text("plan H05 ", encoding="utf-8")
    with pytest.raises(ValueError, match="changed after review"):
        cards.write(grid("H05", "tune"), split="tune")
    cards.review("H05", "plan H05 ")  # a re-review does not reopen a frozen ledger
    with pytest.raises(ValueError, match="differs from the frozen"):
        cards.write(grid("H05", "tune"), split="tune")


def test_an_unreviewed_plan_cannot_be_frozen(cards):
    cards.review("H05", "plan H05", reviewer=None)
    with pytest.raises(ValueError, match="reviewer"):
        cards.freeze()


def test_crlf_and_lf_give_the_same_plan_hash(tmp_path):
    (tmp_path / "a").write_bytes(b"x\r\ny\r\n")
    (tmp_path / "b").write_bytes(b"x\ny\n")
    assert ledger.plan_file_sha256(tmp_path / "a") == ledger.plan_file_sha256(tmp_path / "b")


def test_primary_variant_rule():
    listed = [vid for vid, _ in step5.variants("H05")]
    rows = {vid: row("H05", vid, "tune") for vid in listed}
    assert step5.choose_primary_variant("H05", rows) == listed[0]  # tie: first listed
    rows[listed[3]] = row("H05", listed[3], "tune", value=9.0, n=29)  # too few events
    rows[listed[4]] = row("H05", listed[4], "tune", value=0.5, n=30)
    assert step5.choose_primary_variant("H05", rows) == listed[4]
    del rows[listed[1]]
    with pytest.raises(ValueError, match="no tune row"):
        step5.choose_primary_variant("H05", rows)


def test_only_allowed_variants_reach_2026():
    rows = {vid: row("H04", vid, "tune", value=(9.0 if s["horizon"] == 30 else 0.01))
            for vid, s in step5.variants("H04")}
    assert step5.variant_settings("H04", step5.choose_primary_variant("H04", rows))["horizon"] == 90


def test_each_plan_states_the_number_of_variants_the_code_lists():
    for name in CARDS:
        text = (BACKTESTS / f"{name}_preregistration.md").read_text(encoding="utf-8")
        stated = {int(k) for k in re.findall(r"`K = (\d+)`", text)}
        assert stated == {len(step5.variants(name))}, name
    assert sum(len(step5.variants(c)) for c in CARDS) == 56


CAL = Calendar(weekdays(date(2020, 12, 1), date(2026, 3, 31)))


H05_5 = "H05|U2_10cr_covered|2.0|5"


def event(row_id, forecast, horizon=5):
    entry = CAL.next_session(forecast)
    return dict(row_id=row_id, forecast_date=forecast, entry_date=entry,
                exit_date=CAL.offset(entry, horizon))


def test_year_end_rows_are_excluded_and_counted_not_refused():
    events = [event("fit", date(2024, 12, 2)),
              # The reviewer's case: a tune-period entry from a fit signal on 31 Dec.
              event("year_end", date(2024, 12, 31)),
              event("tune", date(2025, 1, 1)),
              event("before", date(2020, 12, 31))]
    audit = assign_and_validate_splits(events, "H05", variant_id=H05_5, calendar=CAL,
                                       data_end="2026-12-24")["audit"]
    assert audit["rows_per_period"] == {"fit": 1, "tune": 1, "final_test_2026": 0}
    assert audit["excluded_by_reason"]["boundary_crossing"] == 2
    with pytest.raises(ValueError, match="Unknown split"):
        _assign(events, [SplitSpec("holdout", date(2025, 1, 1), date(2025, 2, 1))])


def test_overlapping_periods_still_refuse():
    specs = [SplitSpec("fit", date(2021, 1, 1), date(2021, 12, 31)),
             SplitSpec("tune", date(2021, 6, 1), date(2022, 12, 31))]
    one = dict(row_id=1, forecast_date=date(2021, 7, 1), entry_date=date(2021, 7, 2),
               exit_date=date(2021, 7, 9))
    with pytest.raises(ValueError):
        _assign([one], specs)


def test_h04_long_horizon_periods():
    half = {s.name: s for s in step5.periods("H04", "2026-12-24", horizon=180)}
    assert (half["fit"].forecast_end, half["fit"].end) == (date(2023, 12, 31), date(2024, 6, 30))
    assert (half["tune"].start, half["tune"].forecast_end) == (date(2024, 7, 1), date(2025, 6, 30))
    assert half["final_test_2026"].forecast_end == date(2026, 6, 30)
    assert [s.name for s in step5.periods("H04", "2025-12-31", horizon=90)] == ["fit", "tune"]


def test_delisted_after_entry_stays_in():
    traded = [(date(2025, 3, 3), 100.0), (date(2025, 3, 4), 60.0)]
    args = (date(2025, 3, 3), date(2025, 3, 31))
    gone = step5.forward_exit(traded, *args, date(2025, 12, 31), 99.0)
    assert (gone["status"], gone["exit_price"], gone["second_price"]) == ("last_price", 60.0, 0.0)
    assert gone["quote_date"] == date(2025, 3, 4)
    back = traded + [(date(2025, 6, 2), 20.0)]
    later = step5.forward_exit(back, *args, date(2025, 12, 31), 99.0)
    assert (later["status"], later["exit_date"], later["exit_price"]) == ("next_traded", date(2025, 6, 2), 20.0)
    assert step5.forward_exit(back, *args, date(2025, 5, 30), 99.0)["status"] == "last_price"
    on_time = step5.forward_exit(traded, date(2025, 3, 3), date(2025, 3, 4), date(2025, 12, 31), 99.0)
    assert (on_time["status"], on_time["second_price"]) == ("scheduled", 60.0)


def make_snapshot(path, stocks, days, *, extra=()):
    """``stocks``: (entity, isin, traded days). Rs 20 crore a day, price 100."""
    with duckdb.connect(str(path)) as con:
        con.execute("CREATE TABLE security_master(isin VARCHAR, issuer VARCHAR)")
        con.execute("CREATE TABLE index_tri(index_name VARCHAR, date DATE, tri DOUBLE, method VARCHAR)")
        con.execute("""CREATE TABLE px_daily(date DATE, entity_id VARCHAR, isin VARCHAR, exch VARCHAR,
            value_inr DOUBLE, close DOUBLE, adj_open DOUBLE, adj_close DOUBLE, cum_div_factor DOUBLE,
            tr_close DOUBLE)""")
        for t in ("px_nse", "px_bse"):
            con.execute(f"CREATE TABLE {t}(date DATE, entity_id VARCHAR, isin VARCHAR, close DOUBLE)")
        con.execute("CREATE TABLE unexplained_jumps(entity_id VARCHAR, date DATE)")
        for entity, isin, traded in stocks:
            con.execute("INSERT INTO security_master VALUES (?,?)", [isin, entity])
            con.executemany("INSERT INTO px_daily VALUES (?,?,?,'NSE',2e8,100,100,100,1,100)",
                            [[d, entity, isin] for d in traded])
            con.executemany("INSERT INTO px_nse VALUES (?,?,?,100)", [[d, entity, isin] for d in traded])
        con.executemany("INSERT INTO index_tri VALUES ('NIFTY 50',?,100,'x')", [[d] for d in days])
        for sql in extra:
            con.execute(sql)
    return path


def test_pause_after_entry_is_not_an_exclusion_and_loaders_reach_2026(tmp_path):
    days = weekdays(date(2026, 1, 1), date(2026, 4, 30))
    traded = [d for d in days if d < date(2026, 2, 1) or d > date(2026, 4, 1)]
    snap = make_snapshot(tmp_path / "s.duckdb", [("INE001A", "INE001A01010", traded)], days)
    with Snapshot(snap) as s:
        panel = Panel(s.connection, end_date="2026-04-30")
        assert panel.lookback_exclusion("INE001A", date(2026, 1, 15), date(2026, 4, 15)) == "trading_pause_gt30d"
        assert panel.traded_closes("INE001A")[-1] == (date(2026, 4, 30), 100.0)
        assert panel.calendar.days[-1] == date(2026, 4, 30)
        assert load_indexes(s.connection, end_date="2026-04-30")["Nifty Midcap 150"] == {}


def test_price_break_table_replaces_the_csv_and_never_adjusts_twice(tmp_path):
    days = weekdays(date(2024, 1, 1), date(2024, 1, 10))
    table = "CREATE TABLE price_break(entity_id VARCHAR, trade_date DATE, factor DOUBLE, kind VARCHAR)"
    good = make_snapshot(tmp_path / "g.duckdb", [("A", "INE001A01010", days)], days, extra=[
        table, "INSERT INTO price_break VALUES ('A','2024-01-05',3.5,'break')"])
    csv_path = tmp_path / "pb.csv"
    csv_path.write_text("entity_id,trade_date,factor,kind\nA,2024-01-08,0.5,rights\n")
    with Snapshot(good, csv_path) as s:
        assert (s.price_breaks.factor_row_count, s.price_breaks.break_row_count) == (0, 1)


def test_a_changed_development_file_is_refused(tmp_path):
    (tmp_path / "d.duckdb").write_bytes(b"not the named file")
    with pytest.raises(ValueError, match="differs"):
        step5_data.DevelopmentFile(tmp_path / "d.duckdb", "0" * 64)


def test_the_committed_inputs_file_names_both_files():
    spec = json.loads((BACKTESTS / "STEP5_INPUTS.json").read_text())
    for key in ("development", "full"):  # the full file carries its own price breaks
        assert re.fullmatch(r"[0-9a-f]{64}", spec[key]["sha256"])


def test_h01_needs_the_figures_public_before_the_open():
    cal = Calendar(weekdays(date(2025, 1, 6), date(2025, 1, 31)))
    notice = datetime(2025, 1, 6, 17, 0, tzinfo=IST)
    assert step5.h01_entry(cal, notice, datetime(2025, 1, 8, 9, 0, tzinfo=IST)) == date(2025, 1, 8)
    assert step5.h01_entry(cal, notice, datetime(2025, 1, 8, 9, 15, tzinfo=IST)) == date(2025, 1, 9)
    assert step5.h01_entry(cal, notice, None) is None


def test_h06_block_ends_at_ten_sessions_or_after_a_public_filing():
    cal = Calendar(weekdays(date(2025, 1, 1), date(2025, 2, 28)))
    meeting = date(2025, 1, 10)
    cap = date(2025, 1, 24)
    assert step5.h06_release(cal, meeting) == cap
    assert step5.h06_release(cal, meeting, datetime(2025, 1, 10, 18, 0, tzinfo=IST)) == date(2025, 1, 13)
    assert step5.h06_release(cal, meeting, datetime(2025, 1, 13, 8, 0, tzinfo=IST)) == date(2025, 1, 13)
    assert step5.h06_release(cal, meeting, datetime(2025, 2, 20, 8, 0, tzinfo=IST)) == cap


def test_split_filter_uses_the_ex_date_only():
    con = duckdb.connect()
    con.execute("CREATE TABLE security_master(isin VARCHAR, issuer VARCHAR)")
    con.execute("CREATE TABLE corporate_actions(isin VARCHAR, action_type VARCHAR, ex_date DATE, broadcast_date DATE)")
    con.execute("INSERT INTO security_master VALUES ('I1','A')")
    con.execute("INSERT INTO corporate_actions VALUES ('I1','SPLIT','2023-05-02','2026-12-24'),"
                "('I1','DIVIDEND','2023-06-02',NULL)")
    assert step5.split_ex_sessions(con) == {("A", date(2023, 5, 2))}


def test_stock_locked_at_upper_circuit_at_open_is_not_bought():
    assert step5.opens_at_upper_circuit(110.0, 100.0, "10")
    assert not step5.opens_at_upper_circuit(108.0, 100.0, "10")
    assert not step5.opens_at_upper_circuit(130.0, 100.0, "No Band")
    assert step5.opens_at_upper_circuit(105.0, 100.0, None)


def test_u10cr_covered_needs_public_documents_and_follows_old_isins(tmp_path):
    days = weekdays(date(2026, 1, 5), date(2026, 1, 30))
    doc = "(isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR"
    extra = [
        "CREATE TABLE symbol_isin_history(exchange VARCHAR, symbol VARCHAR, isin VARCHAR, first_date VARCHAR, last_date VARCHAR)",
        # B changed its ISIN to a different issuer prefix on 1 Jan 2026.
        "INSERT INTO symbol_isin_history VALUES ('NSE','BEE','INE009Z01019','2019-01-01','2025-12-31'),"
        "('NSE','BEE','INE002B01018','2026-01-01','2026-01-30')",
        f"CREATE TABLE cc_docs{doc})",
        f"CREATE TABLE ar_docs{doc}, filed_at_source VARCHAR)",
        "CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR, same_issuer BIGINT)",
    ]
    extra.append("INSERT INTO security_master VALUES ('INE009Z01019','INE009Z')")
    for isin in ("INE001A01010", "INE009Z01019"):
        extra += [f"INSERT INTO cc_docs VALUES ('{isin}','ok','2025-05-01','second')",
                  f"INSERT INTO results_filings VALUES ('{isin}','ok','2025-05-01','second',1)"]
    extra += ["INSERT INTO ar_docs VALUES ('INE009Z01019','done','2025-09-01','day','bse_feed')",
              # A: only public after the close of 14 January (18:29:59 UTC cut).
              "INSERT INTO ar_docs VALUES ('INE001A01010','done','2026-01-14 19:00','second','bse_ar_api')",
              "INSERT INTO ar_docs VALUES ('INE001A01010','done','2020-01-01','second','doc_date')"]
    snap = make_snapshot(tmp_path / "u.duckdb", [("INE001A", "INE001A01010", days),
                                                ("INE002B", "INE002B01018", days)], days, extra=extra)
    with Snapshot(snap) as s:
        panel = Panel(s.connection, end_date="2026-01-30")
        out = step5_data.u10cr_covered(s.connection, panel)
    a, b = panel.col["INE001A"], panel.col["INE002B"]
    i14 = int(np.searchsorted(panel.days, np.datetime64("2026-01-14")))
    assert not out["covered"][i14, a] and out["covered"][i14 + 1, a]
    assert out["covered"][i14, b]  # old ISIN's documents count
    assert not out["all"][4, a] and out["all"][5, a]  # five lagged sessions first
    counts = out["companies_by_year"][2026]
    assert counts["no_annual_report"] == 1 and counts["passing_U_10cr_covered"] == 2
    assert out["documents_without_proven_time_or_status"]["annual_report"] == {2020: 1}
