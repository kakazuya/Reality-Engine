"""One test per decision of the fourth Step 5 repair. Made-up data only."""
from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import duckdb
import numpy as np
import pytest

from reality_engine.harness import bookrun, ledger, multiple, run_step5, signals, step5, step5_data
from reality_engine.harness.adapter import Panel, load_indexes, load_tax
from reality_engine.harness.data import Calendar, Snapshot
from reality_engine.harness.evaluate import Market, placebo
from reality_engine.harness.gates import development_gates
from reality_engine.harness.inference import derive
from reality_engine.tests.step5_support import cards, grid, row, weekdays  # noqa: F401
from reality_engine.tests.test_harness_step5 import make_snapshot
from reality_engine.tests.test_harness_step5_runner import build

END = date(2025, 12, 31)
DAYS = weekdays(date(2019, 12, 2), END)
I = DAYS.index(date(2025, 3, 3))
ISIN0 = "INE000A01010"


def passing_dev():
    return {"state": "ok", "placebo_observed": 0.1, "placebo_p": 0.01, "placebo_mean": 0.0,
            "per_year": {str(y): 0.01 for y in range(2021, 2026)}, "mean_monthly_excess": 0.01,
            "mean_monthly_excess_second": 0.01, "mean_net_excess_second": 0.01,
            "regimes": {k: {"months": 20, "mean": 0.01} for k in ("up", "down")},
            "book": {n: {"excess_cagr": 0.1, "sharpe": 1.0, "b5_sharpe": 0.5,
                         "unresolved_holdings": 0, "kill_date": None} for n in ("main", "second")}}


def market(folder, *edits, breaks=""):
    build(folder / "s.duckdb", noise=0.0)
    with duckdb.connect(str(folder / "s.duckdb")) as con:
        for sql, params in edits:
            con.execute(sql, params)
    (folder / "pb.csv").write_text("entity_id,trade_date,factor,kind\n" + breaks)
    with Snapshot(folder / "s.duckdb", folder / "pb.csv") as s:
        panel = step5_data.load_panel(s, {"cut_date": "2025-12-31"})
        con = s.connection
        return Market(panel, load_indexes(con), load_tax(con), signals.band_map(con),
                      step5.adjusting_action_days(con))


def test_1_states_schema_window_and_list_digest(cards, monkeypatch):
    ok, bad = {"state": "ok", "mean_monthly_excess": 0.01}, {"state": "insufficient", "mean_monthly_excess": 0.01}
    assert development_gates(passing_dev(), ok, ok, avoid=False)["stability"] == "pass"
    assert development_gates(passing_dev(), ok, bad, avoid=False)["stability"] == "insufficient"
    short = grid("H05")
    del short[0]["median_net_excess"]
    with pytest.raises(ValueError, match="lacks"):
        cards.write(short)
    vid = step5.variants("H05")[0][0]
    final = row("H05", vid, "final_test_2026")
    del final["monthly"]["2026-12"]
    final.update(derive("final_test_2026", final["monthly"], final["n_events"]))
    with pytest.raises(ValueError, match="every month"):
        ledger.check_row("H05", "final_test_2026", final, date(2026, 12, 24))
    monkeypatch.setattr(multiple, "OCTOBER_SHA256", "0" * 64)
    with pytest.raises(ValueError, match="registered"):
        multiple.october_list(cards.october)


def test_2_raw_pairs_inside_the_position_and_no_prefix_links(tmp_path):
    d = DAYS[I:I + 5]
    out = step5.position_exit([(d[1], 100.0)], {DAYS[I - 1]: 100.0, d[3]: 50.0}, d[1], d[4], END,
                              100.0, breaks=[d[2]])
    assert out["second_price"] == 0.0  # the close before the break is outside the position
    days = weekdays(date(2025, 6, 2), date(2025, 6, 30))
    make_snapshot(tmp_path / "s.duckdb", [("INE001A", "INE001A01010", days)], days, extra=[
        "CREATE TABLE symbol_isin_history(exchange VARCHAR, symbol VARCHAR, isin VARCHAR, "
        "first_date VARCHAR, last_date VARCHAR)",
        "CREATE TABLE cc_docs(isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)",
        "CREATE TABLE ar_docs(isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR, "
        "filed_at_source VARCHAR)",
        "CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, "
        "known_at_precision VARCHAR, same_issuer BIGINT)",
        "INSERT INTO cc_docs VALUES ('INE001A01099','ok','2025-01-01','second')"])
    with duckdb.connect(str(tmp_path / "s.duckdb"), read_only=True) as con:
        out = step5_data.u10cr_covered(con, Panel(con, end_date="2025-06-30"))
    assert out["companies_by_year"][2025]["no_call"] == 1


def test_3_circuit_card_is_nse_known_bands_and_known_sessions(tmp_path):
    gap = date(2025, 3, 10)
    build(tmp_path / "s.duckdb", noise=0.0)
    with duckdb.connect(str(tmp_path / "s.duckdb")) as con:
        con.execute("DELETE FROM circuit_hits")
        con.execute("INSERT INTO circuit_hits SELECT DISTINCT date, 'ZZZ', 'H', 'EQ' FROM px_daily")  # a file every session
        hit = "INSERT INTO circuit_hits VALUES (?,?,'H','EQ')"
        for symbol, day in (("INE000", DAYS[I]), ("INE001", DAYS[I]), ("INE002", DAYS[I]), ("INE003", gap),
                            ("INE004", DAYS[I])):
            con.execute(hit, [day, symbol])
        con.execute("DELETE FROM price_bands WHERE date=?", [gap])  # a session with no band file
        con.execute("DELETE FROM price_bands WHERE symbol='INE001' AND date=?", [DAYS[I]])
        con.execute("INSERT INTO price_bands VALUES (?, 'INE002', '20', 'EQ')", [DAYS[I]])  # conflicting
        con.execute("UPDATE px_daily SET segment='BE' WHERE isin='INE004A01010' AND date=?", [DAYS[I - 30]])
    with duckdb.connect(
            str(tmp_path / "s.duckdb"), read_only=True) as con:
        panel = Panel(con, end_date="2025-12-31")
        everything = np.isfinite(panel.raw)
        found = signals.build("H07", panel, {"all": everything, "covered": everything}, con)
    names = lambda v: {panel.entities[j] for _, j, *_ in found[v].signals}
    assert names("H07|U_10cr_all|H|3|all") == {"INE000A", "INE004A"}
    assert names("H07|U_10cr_all|H|3|high_delivery") <= {"INE000A"}  # INE004A had a BE session
    v = found["H07|U_10cr_all|H|3|all"]
    g = panel.calendar.days.index(gap)
    assert not any(i == g for cells in v.pools.values() for i, _ in cells)
    assert v.excluded[2025]["sessions_without_circuit_or_band_file"] == 1


def fake_market():
    days = weekdays(date(2024, 1, 1), END)
    calendar = Calendar(days)
    index = {d: i for i, d in enumerate(calendar.days)}
    return SimpleNamespace(
        panel=SimpleNamespace(calendar=calendar), index=index, fill_block=lambda i, j: None,
        outcome=lambda i, j, h, end: {"release_date": calendar.days[i + 1 + h], "net_excess": 0.01 * i})


def test_4_placebo_controls_obey_cooldown_and_live_position():
    m = fake_market()
    i = m.index[date(2025, 3, 3)]
    # One company, eligible on two adjacent days: a second draw from it is not admissible.
    rows = [{"pool": "2025-03", "net_excess": 0.1}, {"pool": "2025-03", "net_excess": 0.2}]
    out = placebo(m, "H05", {"horizon": 5, "universe": "U2_10cr_all"}, rows,
                  {"2025-03": [(i, 0), (i + 1, 0)]}, period_end=END, draws=19)
    assert out["placebo_short"] == pytest.approx(1.0)


def test_5_a_signal_the_book_did_not_take_blocks_nothing(tmp_path):
    m = market(tmp_path)
    k = m.index[date(2025, 3, 3)]
    fillable = {}
    cells = [(k, 0, 1.0, k), (k + 5, 0, 1.0, k + 5)]
    out, _ = m.rows("H03", "H03|U2_10cr_all|level|total|20", cells, data_end=END, dev=True, fillable=fillable)
    assert len(out["dev_2021_2025"]) == 1 and len(fillable["dev_2021_2025"]) == 2


def test_6_losses_are_dated_and_no_open_is_made(tmp_path):
    days = DAYS[I + 1:I + 12]
    traded = [(days[0], 100.0), (days[1], 100.0)]
    out = step5.position_exit(traded, dict(traded), days[0], days[5], END, 100.0)
    assert out["status"] == "last_price"
    assert step5.holding_value(out, "second_price", days[3]) == 100.0  # not yet known to be lost
    assert step5.holding_value(out, "second_price", days[5]) == 0.0
    marks = bookrun._marks(out, "second_price", DAYS)
    assert all(np.isnan(q["open"]) for q in marks.values()) and marks[days[3]]["close"] == 100.0
    out = step5.position_exit([*traded, (days[3], 50.0)], {**dict(traded), days[3]: 50.0}, days[0],
                              days[5], END, 100.0, breaks=[days[3]])
    assert out["loss_date"] == days[3]
    assert step5.holding_value(out, "second_price", days[2]) == 100.0
    assert step5.holding_value(out, "second_price", days[3]) == 50.0
    # A zero close in the middle is no mark: the position recovers to its exit.
    m = market(tmp_path, ("UPDATE px_daily SET tr_close=0 WHERE isin=? AND date=?", [ISIN0, DAYS[I + 3]]))
    won = m.outcome(m.index[date(2025, 3, 3)], 0, 5, END)
    _, excess = m.daily(won, key="exit_price", cost=0.0)
    flat = m.b5.factors[m.index[won["entry"]]:m.index[won["release_date"]] + 1] - 1
    assert np.prod(1 + excess + flat) == pytest.approx(1.0)


def test_7_the_fill_uses_nothing_from_the_entry_close(tmp_path):
    entry = DAYS[I + 1]
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    edits = [(f"UPDATE {t} SET {c}=NULL WHERE isin=? AND date=?", [ISIN0, entry])
             for t, c in (("px_daily", "close"), ("px_daily", "adj_close"), ("px_nse", "close"))]
    m = market(tmp_path / "a", *edits)
    assert m.fill_block(m.index[entry], 0) is None
    m = market(tmp_path / "b", ("INSERT INTO corporate_actions VALUES (?, 'SPLIT', ?)", [ISIN0, entry]))
    assert m.fill_block(m.index[entry], 0) == "unfilled_corporate_action_day"


def test_8_a_negative_event_twin_fails_the_conservative_gate():
    ok = {"state": "ok", "mean_monthly_excess": 0.01}
    assert development_gates(passing_dev(), ok, ok, avoid=False)["conservative"] == "pass"
    dev = {**passing_dev(), "mean_net_excess_second": -0.01}
    assert development_gates(dev, ok, ok, avoid=False)["conservative"] == "fail"


def test_9_a_writing_run_uses_the_registered_draws(cards):
    with pytest.raises(ValueError, match="no_write"):
        run_step5.run("H05", draws=9, **cards.sealed)
    with pytest.raises(ValueError, match="no_write"):
        multiple.run_correction(draws=9, **cards.sealed)


def test_10_development_grids_are_one_transaction_and_rerun_safe(cards):
    cards.freeze()
    grids = {split: grid("H05", split) for split in ledger.DEV_SPLITS}
    broken = {**grids, "dev_2021_2025": grids["dev_2021_2025"][:1]}
    with pytest.raises(ValueError, match="complete grid"):
        ledger.append_grids(broken, card_id="H05", **cards.sealed)
    assert not ledger.split_rows("H05", "fit", ledger_path=cards.ledger)
    first = ledger.append_grids(grids, card_id="H05", **cards.sealed)
    assert ledger.append_grids(grids, card_id="H05", **cards.sealed) == first
    other = {**grids, "tune": grid("H05", "tune", lambda i: 0.5)}
    with pytest.raises(ValueError, match="different"):
        ledger.append_grids(other, card_id="H05", **cards.sealed)


def test_11_short_t_is_described_and_cohorts_do_not_overlap():
    from reality_engine.harness.evaluate import non_overlapping
    monthly = {f"2026-{m:02d}": [0.01 * m, 5] for m in range(1, 13)}
    out = derive("final_test_2026", monthly, 40)
    assert out["t_stat"] is not None and out["p"] == 1.0
    days = DAYS[I:I + 200]
    rows = [{"entry": days[n], "scheduled": days[n + 90], "net_excess": 0.01 * n} for n in (0, 30, 95)]
    assert non_overlapping(rows, 90)["cohorts"] == 2 and non_overlapping(rows, 20) is None
