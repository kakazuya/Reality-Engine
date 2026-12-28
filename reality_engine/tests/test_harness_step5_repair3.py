"""One test per case of the third Step 5 check. Made-up data only."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import math

import duckdb
import numpy as np
import pytest

from reality_engine.harness import ledger, multiple, step5, step5_data
from reality_engine.harness.adapter import Panel
from reality_engine.harness.costs_tax import TaxRules
from reality_engine.harness.cut_snapshot import cut
from reality_engine.harness.data import Calendar
from reality_engine.harness.inference import derive, newey_west_t, reality_check
from reality_engine.harness.splits import assign_and_validate_splits
from reality_engine.tests.step5_support import CARDS, cards, grid, row, weekdays, write_inputs  # noqa: F401
from reality_engine.tests.test_harness_step5 import make_snapshot

DOC = "(isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR"


def full_file(path):
    days = weekdays(date(2025, 12, 1), date(2026, 1, 30))
    return make_snapshot(path, [("A", "INE001A01010", days)], days, extra=[
        "CREATE TABLE symbol_isin_history(exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
        "first_date VARCHAR, last_date VARCHAR)",
        "INSERT INTO symbol_isin_history VALUES ('NSE','A','INE001A01010','2019-01-01','2026-01-30')",
        "CREATE TABLE tax_rules(rule VARCHAR, value DOUBLE, effective_from DATE, effective_to DATE)",
        "CREATE TABLE corporate_actions(isin VARCHAR, action_type VARCHAR, ex_date DATE)",
        "CREATE TABLE circuit_hits(date DATE, symbol VARCHAR, high_low VARCHAR)",
        "CREATE TABLE price_bands(date DATE, symbol VARCHAR, band VARCHAR)",
        "INSERT INTO price_bands VALUES ('2025-12-31','A','10'), ('2026-01-01','A','10')",
        f"CREATE TABLE cc_docs{DOC})",
        # 18:30 UTC on 31 December is already 2026 in India; the last has no proven time.
        "INSERT INTO cc_docs VALUES ('a','ok','2025-12-31 18:29:59','second'),"
        "('b','ok','2025-12-31 18:30:00','second'), ('c','ok',NULL,'second'),"
        "('d','ok','2025-05-01','day')",
        f"CREATE TABLE ar_docs{DOC}, filed_at_source VARCHAR)",
        "CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, "
        "known_at_precision VARCHAR, same_issuer BIGINT)",
        "CREATE TABLE results_key(period_end DATE, value DOUBLE)"])


def test_the_development_file_holds_nothing_after_2025(tmp_path):
    full_file(tmp_path / "full.duckdb")
    csv_path = tmp_path / "pb.csv"
    csv_path.write_text("entity_id,trade_date,factor,kind\nA,2025-12-02,,break\nA,2026-01-05,,break\n")
    cut(tmp_path / "full.duckdb", tmp_path / "dev.duckdb", price_breaks=csv_path)
    with duckdb.connect(str(tmp_path / "dev.duckdb"), read_only=True) as con:
        tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
        assert "results_key" not in tables
        assert [r[0] for r in con.execute("SELECT database_name FROM duckdb_databases() "
                                          "WHERE NOT internal").fetchall()] == ["dev"]
        for table in ("px_daily", "px_nse", "index_tri", "price_bands"):
            assert str(con.execute(f"SELECT max(date) FROM {table}").fetchone()[0]) <= "2025-12-31"
        assert con.execute("SELECT max(last_date) FROM symbol_isin_history").fetchone()[0] == "2025-12-31"
        assert [r[0] for r in con.execute("SELECT isin FROM cc_docs").fetchall()] == ["a"]
        assert sorted(con.execute("SELECT year, n FROM unproven_counts WHERE source_table='cc_docs'")
                      .fetchall()) == [("2025", 1), ("unknown", 1)]
        assert con.execute("SELECT count(*) FROM price_break_rows").fetchone()[0] == 1
    inputs = write_inputs(tmp_path, development=tmp_path / "dev.duckdb", full=tmp_path / "full.duckdb")
    snapshot, spec = step5_data.open_development(inputs, root=tmp_path)
    with snapshot:
        assert step5_data.load_panel(snapshot, spec).audit["end_date"] == "2025-12-31"
        assert snapshot.price_breaks.break_row_count == 1


def test_the_full_file_opens_once_and_only_after_the_permission_is_spent(cards, monkeypatch):
    full_file(cards.folder / "full.duckdb")
    cards.inputs = write_inputs(cards.folder, full=cards.folder / "full.duckdb", data_end="2026-01-30")
    cards.complete()
    cards.correct()
    seal = cards.reserve()
    opened = lambda card="H05", seal_id=seal["seal_id"]: step5_data.open_full(
        card, seal_id, cards.inputs, root=cards.folder, ledger_path=cards.ledger,
        plan_hashes_path=cards.hashes, october_path=cards.october)
    monkeypatch.setattr(ledger, "code_state", lambda *a: "commit-2")
    with pytest.raises(ValueError, match="code_commit"):
        opened()  # refused before anything is opened or spent
    monkeypatch.setattr(ledger, "code_state", lambda *a: "commit-1")
    with pytest.raises(ValueError, match="stays shut"):
        opened("H03")
    snapshot, spec = opened()
    with snapshot:
        assert str(snapshot.connection.execute("SELECT max(date) FROM px_daily").fetchone()[0])[:10] == "2026-01-30"
    with pytest.raises(ValueError, match="stays shut"):
        opened()  # a crash after the first opening uses the card up


def test_one_freeze_and_every_write_checks_it(cards):
    with pytest.raises(ValueError, match="No freeze"):
        ledger.append_grids({"fit": grid("H05")}, card_id="H05", **cards.sealed)
    cards.freeze()
    with pytest.raises(ValueError, match="already frozen"):
        ledger.freeze(**cards.sealed)
    (cards.folder / "development.bin").write_bytes(b"replaced")
    with pytest.raises(ValueError, match="development_sha256"):
        cards.write(grid("H05"))


def test_the_database_itself_refuses_a_second_row(cards):
    cards.write(grid("H05"))
    with duckdb.connect(str(cards.ledger)) as con, pytest.raises(duckdb.ConstraintException):
        con.execute("INSERT INTO step5_rows SELECT * FROM step5_rows LIMIT 1")


def test_insufficient_rows_carry_p_one():
    monthly = {f"2025-{m:02d}": [0.05 + 0.001 * m, 1] for m in range(1, 13)}
    out = derive("dev_2021_2025", monthly, 500)
    assert (out["state"], out["p"]) == ("insufficient", 1.0) and out["t_stat"] is not None
    assert derive("tune", monthly, 29)["state"] == "insufficient"
    assert derive("tune", monthly, 30)["state"] == "ok" and derive("tune", monthly, 30)["p"] == 1.0
    best = {"v": {**row("H05", step5.variants("H05")[0][0], "tune", value=9.0), "state": "insufficient"}}
    assert best["v"]["n_events"] >= 30
    rows = {vid: row("H05", vid, "tune") for vid, _ in step5.variants("H05")}
    rows[step5.variants("H05")[2][0]] = {**rows[step5.variants("H05")[2][0]],
                                         "mean_monthly_excess": 9.0, "state": "insufficient"}
    assert step5.choose_primary_variant("H05", rows) == step5.variants("H05")[0][0]


def test_a_truncated_or_repeated_earlier_list_is_refused(cards):
    for ids in (["r1", "r2"], ["r1", "r2", "r2"]):
        cards.earlier(ids)
        with pytest.raises(ValueError, match="distinct ids"):
            cards.freeze()
    listed = json.loads(multiple.OCTOBER_ROWS.read_text())["row_ids"]
    assert len(set(listed)) == 234 == len(listed)


def test_newey_west_by_hand():
    # Deviations -1.5,-.5,.5,1.5; g0=5, g1=1.25, g2=-1.5, g3=-2.25.
    s = 5 + 2 * (0.75 * 1.25 + 0.5 * -1.5 + 0.25 * -2.25)
    assert newey_west_t([1, 2, 3, 4]) == pytest.approx(2.5 / math.sqrt(s / 16))
    assert newey_west_t([0.5, 0.5, 0.5]) is None


def test_a_draw_without_variance_counts_as_reaching_the_observed():
    months = [f"{y}-{m:02d}" for y in (2024, 2025) for m in range(1, 13)]
    two = {m: (0.0625 if i < 1 else 0.03125, 1) for i, m in enumerate(months)}
    # One odd month in 24: many draws never pick it, so they have no variance.
    assert reality_check({"v": two}, draws=199)["v"] > 0.2


def test_scheduled_exit_must_be_entry_plus_the_variant_horizon():
    cal = Calendar(weekdays(date(2024, 1, 1), date(2025, 12, 31)))
    forecast = date(2025, 3, 3)
    entry = cal.next_session(forecast)
    events = [dict(row_id=1, forecast_date=forecast, entry_date=entry, exit_date=cal.offset(entry, 1))]
    out = assign_and_validate_splits(events, "H04", variant_id="H04|U_10cr_all|90|matched",
                                     calendar=cal, data_end="2025-12-31")
    assert out["audit"]["excluded_by_reason"]["invalid_dates"] == 1


def test_a_raw_quote_after_the_period_never_values_a_break():
    d = weekdays(date(2025, 12, 29), date(2026, 1, 2))
    traded = [(d[0], 100.0)]
    raw = {d[0]: 100.0, d[4]: 90.0}
    out = step5.position_exit(traded, raw, d[0], d[2], d[2], 100.0, breaks=[d[1]])
    assert out["status"] == "price_break" and out["second_price"] == 0.0


def test_a_later_second_successor_keeps_the_earlier_history():
    con = duckdb.connect()
    con.execute("CREATE TABLE security_master(isin VARCHAR, issuer VARCHAR)")
    con.execute("CREATE TABLE symbol_isin_history(exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
                "first_date VARCHAR, last_date VARCHAR)")
    con.execute("INSERT INTO security_master VALUES ('INE001A01010','INE001A'),"
                "('INE002B01018','INE002B'), ('INE003C01016','INE003C')")
    con.execute("INSERT INTO symbol_isin_history VALUES "
                "('NSE','X','INE001A01010','2019-01-01','2022-06-30'),"
                "('NSE','X','INE002B01018','2022-07-01','2025-12-31'),"
                "('BSE','Y','INE001A01010','2019-01-01','2025-06-30'),"
                "('BSE','Y','INE003C01016','2025-07-01','2025-12-31')")
    _, predecessors, ambiguous, _ = step5_data._issuer_links(con)
    assert predecessors == {"INE002B": [("INE001A", date(2022, 7, 1), date(2025, 7, 1))]}
    assert ambiguous == 2


def test_a_second_live_isin_of_the_same_prefix_is_no_proof(tmp_path):
    days = weekdays(date(2025, 6, 2), date(2025, 6, 30))
    make_snapshot(tmp_path / "s.duckdb", [("INE001A", "INE001A01010", days)], days, extra=[
        "INSERT INTO security_master VALUES ('INE001A01028','INE001A')",
        "CREATE TABLE symbol_isin_history(exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
        "first_date VARCHAR, last_date VARCHAR)",
        "INSERT INTO symbol_isin_history VALUES ('NSE','A','INE001A01010','2019-01-01','2025-06-30'),"
        "('NSE','ADVR','INE001A01028','2019-01-01','2025-06-13')",
        f"CREATE TABLE cc_docs{DOC})", f"CREATE TABLE ar_docs{DOC}, filed_at_source VARCHAR)",
        "CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, "
        "known_at_precision VARCHAR, same_issuer BIGINT)",
        "INSERT INTO cc_docs VALUES ('INE001A01028','ok','2025-01-01','second')"])
    with duckdb.connect(str(tmp_path / "s.duckdb"), read_only=True) as con:
        out = step5_data.u10cr_covered(con, Panel(con, end_date="2025-06-30"))
    # No call counts while the other ISIN trades beside; it does after it stopped.
    assert out["companies_by_year"][2025]["no_call"] == 1
    assert out["issuer_days_by_year"][2025]["no_call"] == 5


def test_signal_indices_read_utc_as_ist(tmp_path):
    days = weekdays(date(2025, 3, 3), date(2025, 3, 7))
    make_snapshot(tmp_path / "s.duckdb", [("A", "INE001A01010", days)], days)
    with duckdb.connect(str(tmp_path / "s.duckdb"), read_only=True) as con:
        panel = Panel(con, end_date="2025-03-07")
    after_close = datetime(2025, 3, 4, 11, 0, tzinfo=timezone.utc)  # 16:30 IST
    assert panel.signal_indices([after_close]).tolist() == [1]
    with pytest.raises(ValueError, match="Naive"):
        panel.signal_indices([datetime(2025, 3, 4, 11, 0)])


def test_unusable_prices_are_not_filled():
    assert step5.opens_at_upper_circuit(float("nan"), 100.0, "No Band")
    assert step5.opens_at_upper_circuit(105.0, float("nan"), "10")
    assert step5.opens_at_upper_circuit(0.0, 100.0, "10")
    assert step5.lower_circuit_limit(100.0, "10") == pytest.approx(90.0)
    assert step5.lower_circuit_limit(100.0, "No Band") is None


def test_avoidance_needs_a_negative_pooled_mean():
    from reality_engine.harness.gates import development_gates
    dev = {"state": "ok", "per_year": {"2021": -0.01, "2022": -0.01, "2023": -0.01, "2024": -0.01, "2025": 0.9},
           "mean_monthly_excess": 0.1, "mean_monthly_excess_second": 0.1,
           "regimes": {"up": {"months": 30, "mean": 0.1}, "down": {"months": 30, "mean": -0.1}}}
    gates = development_gates(dev, {}, {}, avoid=True)
    assert gates["pooled_mean"] == "fail" and gates["regime"] == "fail"


def test_fifteen_places_go_by_date_then_strength_then_isin():
    from reality_engine.harness.book import run_book
    days = weekdays(date(2025, 1, 6), date(2025, 1, 10))
    events = [{"entry": days[0], "exit": days[-1], "isin": j, "rank": (-(1.0 if j else 0.5), f"I{j:02d}")}
              for j in range(20)]
    quotes = {(j, d): {"open": 100.0, "close": 100.0} for j in range(20) for d in days}
    rules = TaxRules([{"rule": r, "value": 0.2, "start": "2000-01-01", "end": None}
                      for r in ("stcg_rate", "ltcg_rate", "ltcg_exempt")])
    out = run_book(events, Calendar(days), quotes, {k: 1e9 for k in quotes}, rules,
                   {d: 1.0 for d in days}, first_day=days[0], last_day=days[-1], max_positions=15)
    assert out["skipped"]["over_15_positions"] == 5
    assert sorted(f["isin"] for f in out["fills"] if f["side"] == "buy") == list(range(1, 16))
