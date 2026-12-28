"""The Step 5 runner on made-up panels only, with answers known in advance."""
from __future__ import annotations

from datetime import date
import json

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.harness import ledger, run_step5, step5, step5_data
from reality_engine.harness.cut_snapshot import cut
from reality_engine.harness.adapter import load_indexes, load_tax
from reality_engine.harness.benchmark import INDEX_NAMES
from reality_engine.harness.data import Snapshot, file_sha256
from reality_engine.harness.evaluate import Market
from reality_engine.harness.signals import band_map, window_masks
from reality_engine.tests.step5_support import cards, weekdays, write_inputs  # noqa: F401

NAMES = 40


def build(path, *, drift=0.0, noise=0.01, end=date(2025, 12, 31), stop=None, future=False, seed=7,
          names=NAMES):
    """``drift``: company k drifts ``(k - NAMES/2) * drift`` a day. ``stop``: {k: last day}."""
    days = weekdays(date(2019, 12, 2), end)
    rng = np.random.default_rng(seed)
    frames = []
    for k in range(names):
        step = (k - names / 2) * drift + rng.normal(0, noise, len(days))
        close = 100 * np.exp(np.cumsum(step))
        d = days if not stop or k not in stop else [x for x in days if x <= stop[k]]
        close = close[:len(d)]
        frames.append(pd.DataFrame({
            "date": d, "entity_id": f"INE{k:03d}A", "isin": f"INE{k:03d}A01010", "exch": "NSE",
            "value_inr": 2e8 * (1 + rng.random(len(d))), "close": close, "adj_open": close, "adj_high": close * 1.01,
            "adj_low": close * 0.99, "adj_close": close, "adj_volume": 1000.0,
            "deliverable_qty": 500.0 * (1 + 9 * (rng.random(len(d)) > 0.97)),
            "delivery_pct": 40 + 20 * rng.random(len(d)), "cum_div_factor": 1.0,
            "cum_price_factor": 1.0, "tr_close": close, "segment": "EQ"}))
    px = pd.concat(frames, ignore_index=True)
    if future:  # absurd 2026 prices: they must never be read
        late = px.groupby("isin").tail(1)
        extra = [late.assign(date=d, close=1e7, adj_open=1e7, adj_close=1e7, tr_close=1e7)
                 for d in weekdays(date(2026, 1, 1), date(2026, 3, 31))]
        px = pd.concat([px, *extra], ignore_index=True)
    index_days = sorted(px["date"].unique())
    tri = pd.DataFrame([(n, d, 100.0, "made-up") for n in ("NIFTY 50", *INDEX_NAMES) for d in index_days],
                       columns=["index_name", "date", "tri", "method"])
    rng2 = np.random.default_rng(1)
    hits = px[rng2.random(len(px)) > 0.995][["date", "isin"]].copy()
    hits["symbol"] = hits["isin"].str[:6]
    hits["high_low"] = np.where(rng2.random(len(hits)) > 0.5, "H", "L")
    with duckdb.connect(str(path)) as con:
        for name, frame in (("px_daily", px), ("index_tri", tri),
                            ("hits", hits[["date", "symbol", "high_low"]])):
            con.register("f", frame)
            con.execute(f"CREATE TABLE {name} AS SELECT * REPLACE (cast(date AS DATE) AS date) FROM f")
            con.unregister("f")
        for t in ("px_nse", "px_bse"):
            where = "" if t == "px_nse" else " WHERE false"
            con.execute(f"CREATE TABLE {t} AS SELECT date,entity_id,isin,close FROM px_daily{where}")
        con.execute("CREATE TABLE circuit_hits AS SELECT *, 'EQ' AS series FROM hits")
        con.execute("DROP TABLE hits")
        con.execute("CREATE TABLE price_break(entity_id VARCHAR, trade_date DATE, factor DOUBLE, kind VARCHAR)")
        con.execute("CREATE TABLE price_bands AS SELECT date, left(isin,6) AS symbol, '10' AS band, 'EQ' AS series FROM px_daily")
        con.execute("CREATE TABLE security_master AS SELECT DISTINCT isin, entity_id AS issuer FROM px_daily")
        con.execute("CREATE TABLE symbol_isin_history AS SELECT DISTINCT 'NSE' AS exchange, "
                    "left(isin,6) AS symbol, isin, '2019-01-01' AS first_date, '2026-12-31' AS last_date "
                    "FROM px_daily")
        con.execute("CREATE TABLE unexplained_jumps(entity_id VARCHAR, date DATE)")
        con.execute("CREATE TABLE corporate_actions(isin VARCHAR, action_type VARCHAR, ex_date DATE)")
        doc = "isin VARCHAR, status VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR"
        con.execute(f"CREATE TABLE cc_docs({doc})")
        con.execute(f"CREATE TABLE ar_docs({doc}, filed_at_source VARCHAR)")
        con.execute("CREATE TABLE results_filings(trading_isin VARCHAR, status VARCHAR, "
                    "known_at_utc TIMESTAMP, known_at_precision VARCHAR, same_issuer BIGINT, period_end DATE)")
        con.execute("CREATE TABLE tax_rules(rule VARCHAR, value DOUBLE, effective_from DATE, effective_to DATE)")
        con.execute("""INSERT INTO tax_rules VALUES
            ('stcg_rate',0.15,'2000-01-01','2024-07-22'), ('stcg_rate',0.20,'2024-07-23',NULL),
            ('ltcg_rate',0.10,'2000-01-01','2024-07-22'), ('ltcg_rate',0.125,'2024-07-23',NULL),
            ('ltcg_exemption_inr',100000,'2000-01-01','2024-03-31'),
            ('ltcg_exemption_inr',125000,'2024-04-01',NULL)""")


def development(folder, **kw):
    """A made-up full file, cut into a development file exactly as for real data."""
    build(folder / "s.duckdb", **kw)
    cut(folder / "s.duckdb", folder / "dev.duckdb")
    return write_inputs(folder, development=folder / "dev.duckdb", full=folder / "s.duckdb")


def run(folder, cards, card="H04", **kw):
    cards.inputs = development(folder, **kw)
    cards.ledger = folder / f"run_{card}.duckdb"
    cards.freeze()
    cards.monkeypatch.setattr(run_step5, "PLACEBO_DRAWS", 99)
    return run_step5.run(card, out_dir=folder / "out", root=folder, **cards.sealed)


def pick(rows, variant):
    return next(r for r in rows["dev_2021_2025"] if r["variant_id"] == variant)


V = "H04|U_10cr_all|90|matched"


def test_a_planted_momentum_effect_is_found(tmp_path, cards):
    all_rows = run(tmp_path, cards, drift=0.00007, names=150)
    row = pick(all_rows, V)
    assert row["n_events"] > 100 and row["mean_net_excess"] > 0.05 and row["mean_monthly_excess"] > 0
    assert row["p"] < 0.01 and row["placebo_p"] <= 0.05
    assert (row["gates"]["placebo"], row["gates"]["stability"]) == ("pass", "pass"), [(s, r["state"], r["n_events"], r["live_months"]) for s, rows in all_rows.items() for r in rows if r["variant_id"] == V]
    assert row["book"]["main"]["excess_cagr"] > 0
    report = json.loads((tmp_path / "out/H04_development.json").read_text())
    assert report["universe_companies_by_year"]["2025"]["passing_U_10cr_all"] > 25  # the worst fall under Rs 10
    assert (tmp_path / "out/H04_development.md").exists()


def test_a_planted_null_is_not_found(tmp_path, cards):
    rows = run(tmp_path, cards, drift=0.0)
    for row in rows["dev_2021_2025"]:
        assert not all(v == "pass" for v in row["gates"].values()), row["variant_id"]
    assert pick(rows, V)["placebo_p"] > 0.05


def test_2026_rows_change_nothing(tmp_path, cards):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = run(tmp_path / "a", cards, drift=0.0002)
    with_future = run(tmp_path / "b", cards, drift=0.0002, future=True)
    for split, rows in plain.items():
        for a, b in zip(rows, with_future[split]):
            assert (a["n_events"], a["mean_net_excess"], a["monthly"]) == (b["n_events"], b["mean_net_excess"], b["monthly"])


def test_nothing_is_computed_without_a_freeze(cards, monkeypatch):
    monkeypatch.setattr(step5_data, "open_development", lambda *a, **k: pytest.fail("data was opened"))
    with pytest.raises(ValueError, match="No freeze"):
        run_step5.run("H04", **cards.sealed)


def test_dry_signals_reads_no_outcome(tmp_path, monkeypatch):
    inputs = development(tmp_path, drift=0.0002)
    monkeypatch.setattr(run_step5, "Market", lambda *a: pytest.fail("outcomes in a dry run"))
    out = run_step5.dry_all(["H04"], out_dir=tmp_path / "dry", inputs_path=inputs, root=tmp_path)["H04"]
    assert sum(out["variants"][V]["signals_by_year"].values()) > 100
    assert (tmp_path / "dry/H04_signals.csv").exists()


def market(tmp_path):
    snapshot = Snapshot(tmp_path / "s.duckdb", tmp_path / "pb.csv")
    with snapshot:
        panel, universes = run_step5.load(snapshot, {"cut_date": "2025-12-31"})
        con = snapshot.connection
        return Market(panel, load_indexes(con), load_tax(con), band_map(con)), universes


def test_hand_computed_return_and_a_delisted_loser(tmp_path):
    days = weekdays(date(2019, 12, 2), date(2025, 12, 31))
    signal = date(2025, 3, 3)
    i = days.index(signal)
    build(tmp_path / "s.duckdb", noise=0.0, stop={1: days[i + 3]})
    with duckdb.connect(str(tmp_path / "s.duckdb")) as con:
        con.execute("UPDATE px_daily SET tr_close=110 WHERE isin='INE000A01010' AND date=?", [days[i + 6]])
        con.execute("UPDATE px_daily SET tr_close=60 WHERE isin='INE001A01010' AND date=?", [days[i + 3]])
    (tmp_path / "pb.csv").write_text("entity_id,trade_date,factor,kind\n")
    m, _ = market(tmp_path)
    k = m.index[signal]
    won = m.outcome(k, 0, 5, date(2025, 12, 31))
    # Buy 100, sell 110: 10% less 0.30% cost less 20% tax; the flat benchmark pays 0.30%.
    assert won["status"] == "scheduled"
    assert won["net_excess"] == pytest.approx(0.10 - 0.003 - 0.02 + 0.003)
    lost = m.outcome(k, 1, 5, date(2025, 12, 31))
    assert (lost["status"], lost["exit_price"], lost["second_price"]) == ("last_price", 60.0, 0.0)
    assert lost["net_excess"] == pytest.approx(-0.40 - 0.003 + 0.003)
    assert lost["second_excess"] == pytest.approx(-1.0 - 0.003 + 0.003)


def test_vector_window_masks_equal_the_single_check(tmp_path):
    build(tmp_path / "s.duckdb", end=date(2020, 12, 31))
    with duckdb.connect(str(tmp_path / "s.duckdb")) as con:
        con.execute("DELETE FROM px_daily WHERE isin='INE000A01010' AND date BETWEEN '2020-03-02' AND '2020-04-30'")
        con.execute("UPDATE px_daily SET segment='BE' WHERE isin='INE000A01010' AND date='2020-08-03'")
    (tmp_path / "pb.csv").write_text("entity_id,trade_date,factor,kind\nINE000A,2020-10-01,,break\n")
    with Snapshot(tmp_path / "s.duckdb", tmp_path / "pb.csv") as s:
        panel = step5_data.load_panel(s, {"cut_date": "2020-12-31"})
    for sessions in (1, 20, 61):
        masks = window_masks(panel, sessions, u2=True)
        for i in range(len(panel.calendar.days)):
            vector = next((r for r in ("short_history", "price_break", "trading_pause_gt30d",
                                       "u2_segment") if masks[r][i, 0]), None)
            assert vector == panel.window_exclusion("INE000A", i, sessions, u2=True), (sessions, i)


def test_the_calendar_time_series_by_hand(tmp_path):
    days = weekdays(date(2019, 12, 2), date(2025, 12, 31))
    signal = date(2025, 3, 3)
    i = days.index(signal)
    build(tmp_path / "s.duckdb", noise=0.0)
    with duckdb.connect(str(tmp_path / "s.duckdb")) as con:
        con.execute("UPDATE px_daily SET tr_close=110 WHERE isin='INE000A01010' AND date=?", [days[i + 6]])
    (tmp_path / "pb.csv").write_text("entity_id,trade_date,factor,kind\n")
    m, _ = market(tmp_path)
    won = m.outcome(m.index[signal], 0, 5, date(2025, 12, 31))
    monthly = m.series([won], step5.dev_period("H05"))
    # Six live days: -0.15% on entry, +10% less 0.15% on exit, flat benchmark.
    assert monthly["2025-03"] == [pytest.approx(0.10 - 0.003), 6]
    assert monthly["2025-04"] == [0.0, 0] and len(monthly) == 60


def test_a_locked_exit_day_is_reported_at_the_next_free_open(tmp_path):
    days = weekdays(date(2019, 12, 2), date(2025, 12, 31))
    signal = date(2025, 3, 3)
    i = days.index(signal)
    build(tmp_path / "s.duckdb", noise=0.0)
    where = "isin='INE000A01010' AND date=?"
    with duckdb.connect(str(tmp_path / "s.duckdb")) as con:
        for table, column in (("px_daily", "tr_close"), ("px_daily", "adj_close"),
                              ("px_daily", "close"), ("px_nse", "close")):
            con.execute(f"UPDATE {table} SET {column}=90 WHERE {where}", [days[i + 6]])
        con.execute(f"UPDATE px_daily SET adj_open=92 WHERE {where}", [days[i + 7]])
    (tmp_path / "pb.csv").write_text("entity_id,trade_date,factor,kind\n")
    m, _ = market(tmp_path)
    out = m.outcome(m.index[signal], 0, 5, date(2025, 12, 31))
    assert out["locked_exit"] and out["lower_circuit_excess"] != out["net_excess"]


@pytest.mark.parametrize("card", ["H03", "H05", "H07"])
def test_every_other_card_runs_to_the_ledger(tmp_path, cards, card):
    rows = run(tmp_path, cards, card=card)
    assert [len(v) for v in rows.values()] == [len(step5.variants(card))] * 3
    assert sum(r["n_events"] for r in rows["dev_2021_2025"]) > 50
    for split in ledger.DEV_SPLITS:
        assert len(ledger.split_rows(card, split, ledger_path=cards.ledger)) == len(step5.variants(card))
