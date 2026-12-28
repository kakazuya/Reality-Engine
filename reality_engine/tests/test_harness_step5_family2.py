"""The second family (H01_v3, H06_v2, H09) on made-up data only."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import gzip
import csv
import json
from pathlib import Path

import duckdb
import numpy as np
import pandas as pd
import pytest

from reality_engine.harness import ledger, multiple, run_family2, run_step5, signals_f2, step5, step5_data
from reality_engine.harness.cards.h01_pead import quarter_back
from reality_engine.harness.cut_snapshot import cut, release_rows
from reality_engine.harness.data import IST, Calendar, file_sha256
from reality_engine.harness import calibrate, gates
from reality_engine.harness import evaluate as evaluate_module
from types import SimpleNamespace as NS
from reality_engine.harness.inference import derive, months_between, t_for_p
from reality_engine.tests.step5_support import weekdays, write_inputs
from reality_engine.tests.test_harness_step5_runner import build as base_build

CARDS = ("H01_v3", "H06_v2", "H09")
END = date(2025, 12, 31)


def quarters(last=date(2025, 9, 30)):
    out, q = [], date(2018, 3, 31)
    while q <= last:
        out.append(q)
        q = quarter_back(q, -1)
    return out


def utc(stamp):
    return stamp.astimezone(timezone.utc).replace(tzinfo=None)


def after(days, day, n=0):
    """Index of the first session after ``day``, plus ``n``."""
    return int(np.searchsorted(np.array(days, dtype="datetime64[D]"), np.datetime64(day), "right")) + n


def bulk(con, table, rows):
    """Insert many rows at once; row-by-row inserts are slow."""
    con.register("bulk_rows", pd.DataFrame(rows, columns=[f"c{n}" for n in range(len(rows[0]))]))
    con.execute(f"INSERT INTO {table} SELECT * FROM bulk_rows")
    con.unregister("bulk_rows")


def build(folder, *, plant=None, strength=0.006, names=30, seed=7, end=END, future=False):
    """A full file and its release table. ``plant``: the card whose effect is put in.

    Quarter results: public 25 to 54 days after the quarter; a results meeting that
    day, announced 20 days before. Every second company is late (21:30).
    Surprise: PAT steps are random, so SUE has both signs.
    """
    path = folder / "s.duckdb"
    base_build(path, names=names, seed=seed, end=end, future=future)
    days = weekdays(date(2019, 12, 2), end)
    rng = np.random.default_rng(seed + 100)
    moves = {}  # (company, session index): extra return of that day
    filings, facts, meetings, releases = [], [], [], []
    hits = []
    for k in range(names):
        isin, issuer, symbol = f"INE{k:03d}A01010", f"INE{k:03d}A", f"INE{k:03d}"
        history = []
        for n, q in enumerate(quarters(end - timedelta(80))):
            late = k % 2 == 1
            day = q + timedelta(25 + (7 * k) % 30)
            public = datetime.combine(day, datetime.min.time(), IST) + timedelta(
                hours=21 if late else 18, minutes=30 if late else 0)
            step = rng.normal(0, 10) + (rng.choice([-60, 60]) if n >= 12 else 0)
            pat = (history[-4] if len(history) >= 4 else 1000.0) + step
            history.append(pat)
            fid = f"{k}-{q}"
            filings.append((fid, isin, "ok", utc(public), "second", 1, str(q - timedelta(89)), str(q)))
            facts.append((fid, pat))
            announced = public - timedelta(days=20)
            meetings.append((symbol, isin, str(public.date()), "Financial Results", "results",
                             utc(announced), "second"))
            releases.append({"entity_id": issuer, "isin": isin, "period_end": str(q),
                             "not_before": public.isoformat(), "public_by": public.isoformat(),
                             "state": "usable", "known_at": public.isoformat()})
            if plant == "H01" and n >= 12:
                e = after(days, public.date())
                for x in range(e, e + 22):
                    moves[k, x] = strength if step > 0 else -strength
            if plant == "H06":
                m = after(days, public.date() - timedelta(1))
                for x in range(m - 5, m + 1):
                    moves[k, x] = -strength
        if plant == "season":  # every company rises in every reporting season
            for x, d in enumerate(days):
                since = (d - max(q for q in [date(2019, 9, 30), *quarters(end)] if q < d)).days
                if 25 <= since <= 75:
                    moves[k, x] = strength
        for x in range(30 + 3 * k, len(days) - 1, 45):
            hits.append((days[x], symbol, "L", "EQ"))
            if plant == "H09":
                for y in range(x + 1, x + 22):
                    moves[k, y] = -strength
    back = {"H06": strength * 6 / 63, "H09": strength * 21 / 45}.get(plant, 0.0)
    with duckdb.connect(str(path)) as con:
        if moves:
            px = con.execute("SELECT * FROM px_daily ORDER BY entity_id, date").df()
            at = {d: n for n, d in enumerate(days)}
            session = pd.to_datetime(px["date"]).dt.date.map(at)
            extra = np.array([moves.get((int(e[3:6]), x), back) for e, x in zip(px["entity_id"], session)])
            factor = np.exp(pd.Series(extra).groupby(px["entity_id"]).cumsum())
            for column in ("close", "adj_open", "adj_high", "adj_low", "adj_close", "tr_close"):
                px[column] = px[column] * factor
            con.register("moved", px)
            con.execute("CREATE OR REPLACE TABLE px_daily AS SELECT * REPLACE (cast(date AS DATE) AS date) FROM moved")
            con.execute("CREATE OR REPLACE TABLE px_nse AS SELECT date,entity_id,isin,close FROM px_daily")
        con.execute("CREATE OR REPLACE TABLE circuit_hits(date DATE, symbol VARCHAR, high_low VARCHAR, series VARCHAR)")
        bulk(con, "circuit_hits", hits)
        con.execute("DROP TABLE results_filings")
        con.execute("""CREATE TABLE results_filings(file VARCHAR, trading_isin VARCHAR, status VARCHAR,
            known_at_utc TIMESTAMP, known_at_precision VARCHAR, same_issuer BIGINT, period_start VARCHAR,
            period_end VARCHAR)""")
        bulk(con, "results_filings", filings)
        con.execute("""CREATE TABLE results_key(file VARCHAR, taxonomy VARCHAR, consolidated VARCHAR,
            ProfitLossForPeriod DOUBLE, RevenueFromOperations DOUBLE, InterestEarned DOUBLE)""")
        bulk(con, "results_key", [(f, "INDAS", "Consolidated", v, v, np.nan) for f, v in facts])
        con.execute("""CREATE TABLE results_facts(file VARCHAR, concept VARCHAR, context VARCHAR,
            period_kind VARCHAR, value DOUBLE, unit VARCHAR)""")
        bulk(con, "results_facts", [(f, c, "OneD", "quarter", v, "INR") for f, v in facts
                                    for c in ("ProfitLossForPeriod", "RevenueFromOperations")])
        con.execute("""CREATE TABLE board_meetings(symbol VARCHAR, isin VARCHAR, meeting_date VARCHAR,
            purpose VARCHAR, description VARCHAR, known_at_utc TIMESTAMP, known_at_precision VARCHAR)""")
        bulk(con, "board_meetings", meetings)
    table = folder / "release.csv.gz"
    with gzip.open(table, "wt", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(releases[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(releases)
    return path, table


def inputs_for(folder, **kw):
    full, table = build(folder, **kw)
    cut(full, folder / "dev.duckdb", release=table)
    inputs = write_inputs(folder, development=folder / "dev.duckdb", full=full)
    spec = json.loads(inputs.read_text())
    spec["release"] = {"path": str(table), "sha256": file_sha256(table)}
    inputs.write_text(json.dumps(spec))
    return inputs


def evaluate(folder, card, *, draws=49, **kw):
    """Development rows without any ledger."""
    inputs = inputs_for(folder, **kw)
    snapshot, spec = step5_data.open_development(inputs, root=folder)
    with snapshot:
        panel, universes = run_step5.load(snapshot, spec)
        releases = signals_f2.releases_of(snapshot.connection)
        variants = signals_f2.build(card, panel, universes, snapshot.connection, releases)
        rows, _ = run_family2.evaluate_card(card, run_family2._market(snapshot, spec, panel), variants,
                                            data_end=spec["cut_date"], stop="absolute", draws=draws)
    return rows


def dev_row(rows, variant):
    return next(r for r in rows["dev_2021_2025"] if r["variant_id"] == variant)


PLANTED = {"H01_v3": ("H01", "H01_v3|U_10cr_all|20|PAT|positive", 1),
           "H06_v2": ("H06", "H06_v2|U_10cr_all|all", -1),
           "H09": ("H09", "H09|U_10cr_all|20", -1)}


@pytest.mark.parametrize("card", CARDS)
def test_a_planted_effect_is_found(tmp_path, card):
    plant, variant, sign = PLANTED[card]
    row = dev_row(evaluate(tmp_path, card, plant=plant, **({"names": 60} if card == "H01_v3" else {})), variant)
    assert row["n_events"] > 100 and sign * row["mean_net_excess"] > 0.02
    assert sign * row["mean_monthly_excess"] > 0 and row["p"] < 0.01
    assert row["placebo_p"] <= 0.05, (row["placebo_p"], row["placebo_mean"], row["placebo_observed"])
    assert row["gates"]["placebo"] == "pass"
    assert row["p"] == max(row["p_registered"], row["p_wild"])
    assert row["gates"]["conservative"] in ("pass", "insufficient")


NULL = {"H01_v3": ("H01_v3|U_10cr_all|20|PAT|positive", 1), "H06_v2": ("H06_v2|U_10cr_all|all", -1),
        "H09": ("H09|U_10cr_all|20", -1)}


@pytest.mark.parametrize("card", CARDS)
def test_a_planted_null_is_not_found(tmp_path, card):
    """20 seeds of pure noise. "Found": right sign, placebo passed and a p that could
    survive the luck correction over 316 tests (0.10 / 316). At most one seed may."""
    variant, sign = NULL[card]
    settings = step5.variant_settings(card, variant)
    found = []
    for seed in range(20):
        folder = tmp_path / str(seed)
        folder.mkdir()
        inputs = inputs_for(folder, seed=seed, names=20)
        snapshot, spec = step5_data.open_development(inputs, root=folder)
        with snapshot:
            panel, universes = run_step5.load(snapshot, spec)
            releases = signals_f2.releases_of(snapshot.connection)
            market = run_family2._market(snapshot, spec, panel)
            v = signals_f2.build(card, panel, universes, snapshot.connection, releases)[variant]
            rows, _ = market.rows(card, variant, v.signals, data_end=END, dev=True)
            rows = rows["dev_2021_2025"]
            null = run_family2.placebo(market, card, settings, rows, v.pools, period_end=END, draws=39,
                                       **run_family2.placebo_rule(card))
            row = run_family2.statistics(market, card, variant, "dev_2021_2025", rows,
                                         step5.dev_period(card))
        if (row["p"] <= 0.10 / 316 and sign * row["mean_monthly_excess"] > 0
                and null["placebo_p"] is not None and null["placebo_p"] <= 0.05
                and abs(null["placebo_mean"]) < 0.5 * abs(null["placebo_observed"])):
            found.append(seed)
    assert len(found) <= 1, (card, found)


def test_h01_a_market_wide_move_in_the_reporting_season_is_not_drift(tmp_path):
    row = dev_row(evaluate(tmp_path, "H01_v3", plant="season", names=60), "H01_v3|U_10cr_all|20|PAT|positive")
    assert row["n_events"] > 100 and row["mean_net_excess"] > 0.02  # looks like drift against B5
    assert row["placebo_p"] is not None and row["gates"]["placebo"] == "fail"
    assert abs(row["placebo_mean"]) > 0.5 * abs(row["placebo_observed"])


def test_h01_is_insufficient_when_too_many_events_have_no_control(tmp_path):
    row = dev_row(evaluate(tmp_path, "H01_v3", names=12), "H01_v3|U_10cr_all|20|PAT|positive")
    assert row["n_events"] > 0 and row["placebo_unmatched"] > 0.2 * row["n_events"]
    assert row["placebo_p"] is None and row["gates"]["placebo"] == "insufficient"


def test_h01_controls_are_quiet_on_what_was_public_at_the_open():
    class Panel:
        calendar, entities = CALENDAR, ["A", "B", "C", "D", "E"]
        col = {e: j for j, e in enumerate(entities)}
    i = CALENDAR.days.index(date(2025, 3, 3))  # entry on 4 March

    def row(entity, public):
        return {"entity_id": entity, "public_by": public.isoformat(), "known_at": public.isoformat()}

    releases = [row("A", stamp(2025, 2, 24, 18)), row("B", stamp(2025, 3, 4, 10)),  # recent; after the open
                row("C", stamp(2025, 2, 1, 18))]  # long ago
    notices = {("D", date(2024, 12, 31)): [(stamp(2025, 2, 20, 18), date(2025, 3, 4))],
               ("E", date(2024, 12, 31)): [(stamp(2025, 3, 4, 12), date(2025, 3, 4))]}  # told after the open
    mask = signals_f2.quiet_companies(Panel, releases, {}, notices)(i)
    assert mask.tolist() == [False, True, True, False, True]


def test_the_wild_bootstrap_only_tightens_the_p():
    monthly = {m: [v, 10] for m, v in zip(months_between(date(2021, 1, 1), date(2023, 12, 31)),
                                          np.random.default_rng(3).normal(0.004, 0.01, 36))}
    plain = derive("dev_2021_2025", monthly, 100)
    both = derive("dev_2021_2025", monthly, 100, 1)
    assert both["p_registered"] == plain["p"] and both["p"] == max(plain["p"], both["p_wild"])
    assert derive("dev_2021_2025", monthly, 100, 3)["p_wild"] != both["p_wild"]  # blocks of 3 months
    assert [step5.wild_block(c, v) for c, v in (("H04", {"horizon": 90}), ("H09", {"horizon": 60}),
            ("H09", {"horizon": 20}), ("H06_v2", {}))] == [None, 3, 1, 1]
    assert t_for_p(plain["p"], 35) == pytest.approx(abs(plain["t_stat"]))


# ------------------------------------------------------------ planted look-ahead

def stamp(*a):
    return datetime(*a, tzinfo=IST)


def filing(known, q, basis, pat, bank=False):
    return {"known": known, "period_end": q, "basis": basis, "bank": bank, "PAT": pat,
            "RevenueFromOperations": pat, "InterestEarned": None}


def history(basis, latest):
    qs = [quarter_back(date(2024, 12, 31), k) for k in range(13)]
    values = [latest, *[100 + (k % 3) * 7 for k in range(1, 13)]]
    return [filing(stamp(2019, 1, 1) + timedelta(days=100 * (13 - k)), q, basis, v)
            for k, (q, v) in enumerate(zip(qs, values))]


def test_h01_takes_the_basis_and_bank_status_known_that_day():
    q, decided = date(2024, 12, 31), stamp(2025, 2, 10, 9, 15)
    standalone = history("Standalone", 500.0)
    standalone[0]["known"] = stamp(2025, 2, 7, 18)
    first, reason = signals_f2.surprise(standalone, q, "PAT", decided)
    assert reason is None and first > 0
    later = history("Consolidated", -500.0)
    later[0]["known"] = stamp(2025, 3, 1, 18)  # the consolidated figures come after the entry
    bank = filing(stamp(2025, 3, 1, 18), quarter_back(q, -1), "Standalone", 1.0, bank=True)
    assert signals_f2.surprise([*standalone, *later, bank], q, "PAT", decided) == (first, None)
    assert signals_f2.surprise([*standalone, *later, bank], q, "revenue", decided) == (first, None)
    # A revision of the same quarter and basis never replaces the first filing.
    revised = filing(stamp(2025, 2, 9, 9), q, "Standalone", -900.0)
    assert signals_f2.surprise([*standalone, revised], q, "PAT", decided) == (first, None)
    # A quarter not yet public on the day leaves the history short.
    standalone[5]["known"] = stamp(2025, 3, 1)
    assert signals_f2.surprise(standalone, q, "PAT", decided)[1] == "short_history_13_quarters_same_basis"


CALENDAR = Calendar(weekdays(date(2025, 1, 1), date(2025, 6, 30)))


def block(notices, public=None):
    row = public and {"public_by": public.isoformat(), "known_at": public.isoformat()}
    out = signals_f2.h06_block(CALENDAR, notices, row)
    return out if isinstance(out, str) else (CALENDAR.days[out[0]], out[1] and CALENDAR.days[out[1]])


def test_h06_uses_the_meeting_date_known_that_day():
    meeting = date(2025, 3, 12)  # a Wednesday
    first = (stamp(2025, 2, 20, 18), meeting)
    assert block([first], stamp(2025, 3, 12, 18)) == (date(2025, 3, 5), date(2025, 3, 13))
    # A notice never counts before it was public: the block starts at the next open.
    assert block([(stamp(2025, 3, 7, 18), meeting)])[0] == date(2025, 3, 10)
    # A postponement announced after the start moves the end, not the start.
    moved = (stamp(2025, 3, 10, 18), date(2025, 3, 26))
    assert block([first, moved], stamp(2025, 3, 26, 18)) == (date(2025, 3, 5), date(2025, 3, 27))
    # Announced before the start, the new date is the one used.
    early = (stamp(2025, 3, 3, 18), date(2025, 3, 26))
    assert block([first, early])[0] == date(2025, 3, 19)
    # No release: the 10th session after the meeting day.
    assert block([first]) == (date(2025, 3, 5), date(2025, 3, 26))
    assert block([first], stamp(2025, 3, 1, 10)) == "already_public_at_start"


def test_h06_late_score_never_reads_the_quarter_ahead():
    def release(q, public):
        return {"period_end": str(q), "public_by": public.isoformat(), "known_at": public.isoformat()}
    q = date(2025, 3, 31)
    noticed = stamp(2025, 4, 20)
    old = [release(quarter_back(q, k), stamp(2024, 6 + k, 1, 12)) for k in range(4, 0, -1)]
    share = signals_f2.late_share(old, q, noticed, datetime.min.replace(hour=15, minute=30).time())
    ahead = [release(q, stamp(2025, 5, 10, 23)), release(quarter_back(q, -1), stamp(2025, 4, 1, 23))]
    assert share == 0.0
    assert signals_f2.late_share([*old, *ahead], q, noticed, datetime.min.replace(hour=15, minute=30).time()) == share
    assert signals_f2.late_share(old[1:], q, noticed, datetime.min.replace(hour=15, minute=30).time()) is None


def test_h09_enters_after_the_hit_and_ignores_later_hits(tmp_path):
    inputs = inputs_for(tmp_path)

    def signals_of(path):
        snapshot, spec = step5_data.open_development(path, root=tmp_path)
        with snapshot:
            panel, universes = run_step5.load(snapshot, spec)
            v = signals_f2.build("H09", panel, universes, snapshot.connection, [])
            return panel, v["H09|U_10cr_all|20"].signals

    panel, found = signals_of(inputs)
    with duckdb.connect(str(tmp_path / "s.duckdb"), read_only=True) as con:
        hit_days = {(r[0], r[1]) for r in con.execute("SELECT date, symbol FROM circuit_hits").fetchall()}
    assert all((panel.calendar.days[i], panel.entities[j][:6]) in hit_days for i, j, *_ in found)
    # A hit 3 sessions after the first one is inside its cooldown: the first stays, unchanged.
    i, j = found[0][0], found[0][1]
    with duckdb.connect(str(tmp_path / "s.duckdb")) as con:
        con.execute("INSERT INTO circuit_hits VALUES (?,?,'L','EQ')",
                    [panel.calendar.days[i + 3], panel.entities[j][:6]])
    (tmp_path / "dev.duckdb").unlink()
    cut(tmp_path / "s.duckdb", tmp_path / "dev.duckdb", release=tmp_path / "release.csv.gz")
    spec = json.loads(inputs.read_text())
    spec["development"]["sha256"] = file_sha256(tmp_path / "dev.duckdb")
    inputs.write_text(json.dumps(spec))
    again = signals_of(inputs)[1]
    assert [s[:2] for s in again if s[0] <= i] == [s[:2] for s in found if s[0] <= i]
    assert (i + 3, j) not in [s[:2] for s in again]


def test_the_development_file_holds_nothing_public_after_2025(tmp_path):
    full, table = build(tmp_path)
    late = {"entity_id": "INE000A", "isin": "INE000A01010", "period_end": "2025-09-30", "not_before": "",
            "public_by": "2025-12-31T18:00:00+05:30", "state": "usable"}
    rows = [{**late, "known_at": "2025-12-31T23:59:59+05:30"}, {**late, "known_at": "2026-01-01T00:00:00+05:30"},
            {**late, "known_at": ""}]
    with open(tmp_path / "r.csv", "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    kept, left = release_rows(tmp_path / "r.csv", until=END)
    assert [r["known_at"] for r in kept] == [rows[0]["known_at"]] and left == {"2025": 1}
    with duckdb.connect(str(full)) as con:
        con.execute("INSERT INTO board_meetings VALUES ('INE000','INE000A01010','2026-02-10',"
                    "'Financial Results','x','2026-01-05 10:00:00','second')")
    cut(full, tmp_path / "dev.duckdb", release=table)
    with duckdb.connect(str(tmp_path / "dev.duckdb"), read_only=True) as con:
        for name in ("results_filings", "board_meetings"):
            assert con.execute(f"SELECT max(known_at_utc) FROM {name}").fetchone()[0] < datetime(2025, 12, 31, 18, 30)
        assert con.execute("SELECT count(*) FROM first_release WHERE known_at >= '2026'").fetchone()[0] == 0


@pytest.mark.parametrize("card", CARDS)
def test_2026_rows_change_nothing(tmp_path, card):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = evaluate(tmp_path / "a", card, draws=19)
    with_future = evaluate(tmp_path / "b", card, draws=19, future=True)
    for split, rows in plain.items():
        for a, b in zip(rows, with_future[split]):
            assert (a["n_events"], a["mean_net_excess"], a["monthly"]) == (
                b["n_events"], b["mean_net_excess"], b["monthly"])


# ------------------------------------------------------------ freeze, ledger, the 2026 run

class Family2:
    """Made-up plans, earlier lists and a ledger for the second family."""

    def __init__(self, folder, monkeypatch, stop="absolute"):
        self.folder = folder
        self.ledger = folder / "ledger.duckdb"
        self.hashes = folder / "PLAN_HASHES_F2.json"
        entries = []
        for card in ("SHARED", *CARDS):
            plan = folder / f"{card}.md"
            plan.write_text(f"plan {card}\nBOOK_STOP_BASIS = {stop}\n", encoding="utf-8")
            entries.append({"card": card, "file": plan.name, "sha256": ledger.plan_file_sha256(plan),
                            "reviewer": "other-model", "date": "2026-12-26"})
        self.hashes.write_text(json.dumps({"family": 2, "plans": entries}), encoding="utf-8")
        old = folder / "old.duckdb"
        with duckdb.connect(str(old)) as con:
            con.execute("CREATE TABLE variants(row_id VARCHAR, p DOUBLE)")
            con.execute("INSERT INTO variants VALUES ('r1',0.004),('r2',0.5),('r3',0.9)")
        self.october = folder / "october.json"
        self.october.write_text(json.dumps({"ledger": str(old), "ledger_sha256": file_sha256(old),
                                            "row_ids": ["r1", "r2", "r3"]}))
        first = folder / "first.duckdb"
        with duckdb.connect(str(first)) as con:
            con.execute("CREATE TABLE step5_correction(freeze_id VARCHAR, results JSON)")
            con.execute("INSERT INTO step5_correction VALUES ('f', ?)",
                        [json.dumps({"variants": {"a": {"p": 0.2}, "b": {"p": 1.0}}})])
        listed = folder / "step5_rows.json"
        listed.write_text(json.dumps({"ledger": str(first), "ledger_sha256": file_sha256(first),
                                      "variant_ids": ["a", "b"]}))
        monkeypatch.setattr(multiple, "EARLIER_ROWS", 3)
        monkeypatch.setattr(multiple, "OCTOBER_SHA256", ledger.plan_file_sha256(self.october))
        monkeypatch.setattr(multiple, "STEP5_ROWS", listed)
        monkeypatch.setattr(multiple, "STEP5_COUNT", 2)
        monkeypatch.setattr(multiple, "STEP5_SHA256", ledger.plan_file_sha256(listed))
        monkeypatch.setattr(multiple.step5_list, "__defaults__", (listed,))
        monkeypatch.setattr(multiple.step5_pvalues, "__defaults__", (listed,))
        monkeypatch.setattr(multiple, "DRAWS", 19)
        monkeypatch.setattr(ledger, "code_state", lambda *a: "commit-1")
        monkeypatch.setattr(run_family2, "PLACEBO_DRAWS", 19)

    @property
    def sealed(self):
        return dict(ledger_path=self.ledger, plan_hashes_path=self.hashes, inputs_path=self.inputs,
                    october_path=self.october)


@pytest.mark.parametrize("value", ["OPEN", "something", None])
def test_the_freeze_refuses_without_a_book_stop(tmp_path, monkeypatch, value):
    family = Family2(tmp_path, monkeypatch, stop=value)
    if value is None:  # no such line at all
        entries = json.loads(family.hashes.read_text(encoding="utf-8"))
        plan = tmp_path / "SHARED.md"
        plan.write_text("plan SHARED\n", encoding="utf-8")
        entries["plans"][0]["sha256"] = ledger.plan_file_sha256(plan)
        family.hashes.write_text(json.dumps(entries), encoding="utf-8")
    family.inputs = write_inputs(tmp_path)
    with pytest.raises(ValueError, match="BOOK_STOP_BASIS"):
        ledger.freeze(**family.sealed)


def test_the_registered_protocol_names_the_benchmark_stop():
    assert ledger.book_stop(run_family2.PLAN_HASHES) == "relative_b5"


def test_the_registered_plans_match_their_hashes():
    index = json.loads(run_family2.PLAN_HASHES.read_text(encoding="utf-8"))
    assert index["family"] == 2 and {e["card"] for e in index["plans"]} == {"SHARED", *CARDS}
    for entry in index["plans"]:
        assert ledger.plan_file_sha256(run_family2.PLAN_HASHES.parent / entry["file"]) == entry["sha256"]
        assert entry["reviewer"] and entry["date"] == "2026-12-26"
    assert multiple.step5_list()["count"] == 56


def whole_run(tmp_path, monkeypatch):
    """Freeze, three cards, correction on a made-up file that runs into 2026."""
    family = Family2(tmp_path, monkeypatch)
    family.inputs = inputs_for(tmp_path, plant="H09", end=date(2026, 9, 30), names=40)
    spec = json.loads(family.inputs.read_text())
    spec["data_end"] = "2026-09-30"
    family.inputs.write_text(json.dumps(spec))
    ledger.freeze(**family.sealed)
    for card in CARDS:
        run_family2.run(card, out_dir=tmp_path / "out", root=tmp_path, **family.sealed)
    return family


def test_the_one_2026_run(tmp_path, monkeypatch, capsys):
    family = whole_run(tmp_path, monkeypatch)
    result = multiple.run_correction(**family.sealed)
    assert result["family_size"] == 26 + 3 + 2 and result["reality_check_covers"] == 26
    with pytest.raises(ValueError, match="no variant"):
        run_family2.final("H06_v2", root=tmp_path, **family.sealed)
    capsys.readouterr()
    assert run_family2.final("H09", root=tmp_path, **family.sealed) is None
    assert capsys.readouterr().out == ""
    rows = ledger.split_rows("H09", "final_test_2026", ledger_path=family.ledger)
    assert list(rows) == ["H09|U_10cr_all|20"]
    row = rows["H09|U_10cr_all|20"]
    assert row["n_events"] > 0 and min(row["monthly"]) == "2026-01" and row["gates"]["confirmation"] == "pass"
    with pytest.raises(ValueError, match="already used"):
        run_family2.final("H09", root=tmp_path, **family.sealed)
    # A long card's row carries both books; its crash spends the permission.
    monkeypatch.setattr(run_family2, "final_row",
                        lambda *a: (_ for _ in ()).throw(RuntimeError("secret figure 0.123")))
    with pytest.raises(SystemExit) as failed:
        run_family2.final("H01_v3", root=tmp_path, **family.sealed)
    assert "RuntimeError" in str(failed.value) and "0.123" not in str(failed.value)
    with pytest.raises(ValueError, match="already used"):
        run_family2.final("H01_v3", root=tmp_path, **family.sealed)


def test_a_long_card_2026_run_writes_both_books(tmp_path, monkeypatch, capsys):
    family = whole_run(tmp_path, monkeypatch)
    multiple.run_correction(**family.sealed)
    capsys.readouterr()
    run_family2.final("H01_v3", root=tmp_path, **family.sealed)
    assert capsys.readouterr().out == ""
    (row,) = ledger.split_rows("H01_v3", "final_test_2026", ledger_path=family.ledger).values()
    assert row["params"]["sign"] == "positive" and set(row["book"]) == {"absolute", "relative_b5"}
    assert set(row["gates"]) == {"confirmation", "book_stop"}


def test_a_long_card_reports_both_stops(tmp_path):
    row = dev_row(evaluate(tmp_path, "H01_v3", plant="H01", draws=19), "H01_v3|U_10cr_all|20|PAT|positive")
    assert set(row["book"]) == {"absolute", "relative_b5"}
    assert set(row["book"]["absolute"]) == {"main", "second"}


def test_the_relative_stop_is_measured_against_b5():
    from reality_engine.harness.book import run_book
    from reality_engine.harness.costs_tax import TaxRules
    days = weekdays(date(2021, 1, 4), date(2021, 3, 31))
    calendar = Calendar(days)
    nav = {d: 1.0 + 0.004 * n for n, d in enumerate(days)}  # B5 rises; the strategy holds cash
    rules = TaxRules([("stcg_rate", 0.15, date(2000, 1, 1), None), ("ltcg_rate", 0.1, date(2000, 1, 1), None),
                      ("ltcg_exemption_inr", 100000, date(2000, 1, 1), None)])
    args = ([], calendar, {}, {}, rules, nav)
    kw = dict(first_day=days[0], last_day=days[-1])
    assert run_book(*args, **kw)["kill_date"] is None
    assert run_book(*args, stop="relative_b5", **kw)["kill_date"] is not None


# ------------------------------------------------------------ independent check, 26 December

def fake_market(calendar=CALENDAR, entities=("A",)):
    """``Market`` on a calendar alone: every name fills, flat, held to its horizon."""
    panel = NS(calendar=calendar, entities=list(entities), col={e: j for j, e in enumerate(entities)},
               actual_isin=lambda i, j: entities[j % len(entities)])
    market = evaluate_module.Market.__new__(evaluate_module.Market)
    market.panel, market.index = panel, {d: i for i, d in enumerate(calendar.days)}
    market.fill_block = lambda *a: False
    market.outcome = lambda i, j, h, *a, **k: {"release_date": calendar.days[i + 1 + h], "net_excess": 0.0}
    return market


def test_the_placebo_drops_an_event_whose_controls_are_all_held():
    """Five events on each of two adjacent days share five controls: day two has none left."""
    pools = {(i, 0): [(i, j) for j in range(5)] for i in (30, 31)}
    rows = [{"pool": key, "net_excess": value} for key, value in zip(pools, [0.0, 0.10]) for _ in range(5)]
    out = evaluate_module.placebo(fake_market(), "H01_v3", {"sign": "positive", "horizon": 20}, rows, pools,
                                  period_end=END, min_pool=5, max_unmatched=0.2)
    assert out["placebo_unmatched"] == 5 and out["placebo_p"] is None
    out = evaluate_module.placebo(fake_market(), "H01_v3", {"sign": "positive", "horizon": 20}, rows, pools,
                                  period_end=END, min_pool=5, max_unmatched=0.6)
    assert out["placebo_observed"] == 0.0 and out["placebo_mean"] == 0.0  # both sides: day one only


@pytest.mark.parametrize("later", [[], [(stamp(2025, 12, 9, 18), date(2025, 12, 30))]])
def test_h06_belongs_to_a_period_by_the_cap_known_at_its_start(later):
    calendar = Calendar(weekdays(date(2025, 1, 1), END))
    start, end, cap, _ = signals_f2.h06_block(calendar, [(stamp(2025, 12, 2, 18), date(2025, 12, 12)), *later], None)
    rows, _ = fake_market(calendar).rows("H06_v2", "H06_v2|U_10cr_all|all",
                                         [(start - 1, 0, 0.0, None, end, cap)], data_end=END, dev=True)
    (row,), = rows.values()
    assert row["release_date"] <= END


def test_h06_never_starts_after_a_weekend_meeting():
    assert block([(stamp(2025, 3, 7, 18), date(2025, 3, 8))]) == "no_block_before_meeting"


def test_h01_quiet_follows_the_latest_notice():
    i = CALENDAR.days.index(date(2025, 3, 3))
    notices = {("A", date(2024, 12, 31)): [(stamp(2025, 2, 20), CALENDAR.days[i + 1]),
                                           (stamp(2025, 2, 26), CALENDAR.days[i + 15])]}
    assert signals_f2.quiet_companies(fake_market().panel, [], {}, notices)(i)[0]


def test_h06_controls_drop_only_meetings_in_force_inside_the_block(monkeypatch):
    entities = list("ABCDEFGHIJKL")
    panel = fake_market(entities=entities).panel
    panel.breaks = panel.pauses = {}
    panel.close = np.ones((len(CALENDAR.days), 12))
    panel.adtv20 = panel.close * np.arange(1, 13)
    universes = {"all": panel.close > 0, "covered": panel.close > 0}
    q = date(2024, 12, 31)
    notices = {("A", q): [(stamp(2025, 2, 20), date(2025, 3, 12))],
               ("B", q): [(stamp(2025, 2, 21), date(2025, 3, 14))],  # after A's block has ended
               ("C", q): [(stamp(2025, 2, 20), date(2025, 3, 6)), (stamp(2025, 2, 26), date(2025, 3, 28))],
               ("D", q): [(stamp(2025, 2, 21), date(2025, 3, 10))]}  # inside
    monkeypatch.setattr(signals_f2, "results_notices", lambda connection: (notices, {}))
    released = [{"period_end": str(q), "entity_id": "A", "isin": "A", "state": "usable",
                 "known_at": stamp(2025, 3, 10, 18).isoformat(), "public_by": stamp(2025, 3, 10, 18).isoformat()}]
    v = signals_f2.h06("H06_v2", panel, universes, None, released)["H06_v2|U_10cr_all|all"]
    i, j, _, key, *_ = next(s for s in v.signals if s[1] == 0)
    held = {c for _, c in v.pools[key]}
    tercile = {c for c in range(12) if c // 4 == 0}
    assert held == tercile - {0, 3}  # B and C stay: their meetings in force are outside


def test_calibration_holds_nothing_the_evaluator_would_not():
    calendar = Calendar(weekdays(date(2025, 7, 4), END))
    panel = fake_market(calendar).panel
    count = calibrate.positions("H09", "H09|U_10cr_all|20", panel, [(len(calendar.days) - 4, 0, 0.0, None)])
    assert count.sum() == 0
    count = calibrate.positions("H06_v2", "H06_v2|U_10cr_all|all", panel, [(50, 0, 0.0, None, 55, 60)])
    assert count.sum() == 5 and count[51] == 1
    over = len(calendar.days) - 3
    count = calibrate.positions("H06_v2", "H06_v2|U_10cr_all|all", panel, [(over, 0, 0.0, None, over + 2, over + 9)])
    assert count.sum() == 0  # the cap known at the start crosses the period


def test_the_avoid_stability_rule_is_registered():
    text = (run_family2.PLAN_HASHES.parent / "STEP5_FAMILY2_protocol_preregistration.md").read_text(encoding="utf-8")
    assert "fit AND tune sufficient" in text
    row = {"state": "ok", "per_year": {str(y): -0.01 for y in range(2021, 2026)}, "mean_monthly_excess": -0.01}
    tune = dict(row, state="insufficient")
    assert gates.development_gates(row, row, tune, avoid=True)["stability"] == "insufficient"


def test_a_partly_filled_pool_is_compared_with_the_events_that_got_a_control():
    """Six events, five flat controls: each draw pairs five events chosen blind to returns."""
    key = (30, 0)
    rows = [{"pool": key, "net_excess": v} for v in [0.0] * 5 + [0.6]]
    out = evaluate_module.placebo(fake_market(), "H01_v3", {"sign": "positive", "horizon": 20}, rows,
                                  {key: [(30, j) for j in range(5)]}, period_end=END, min_pool=5,
                                  max_unmatched=0.2)
    assert out["placebo_observed"] == pytest.approx(0.12)  # a real set of five, never the pool's 0.10
    assert out["placebo_p"] == pytest.approx(1 / 6, abs=0.06)  # the draws that left the winner out


def test_h06_controls_of_an_open_block_stop_at_the_period_end(monkeypatch):
    calendar = Calendar(weekdays(date(2025, 1, 1), END))
    panel = fake_market(calendar, "ABCDEFGHIJKL").panel
    panel.breaks = panel.pauses = {}
    panel.close = np.ones((len(calendar.days), 12))
    panel.adtv20 = panel.close * np.arange(1, 13)
    universes = {"all": panel.close > 0, "covered": panel.close > 0}
    q = date(2025, 9, 30)
    notices = {("A", q): [(stamp(2025, 12, 2, 18), date(2025, 12, 12)), (stamp(2025, 12, 9, 18), date(2025, 12, 30))],
               ("B", END): [(stamp(2025, 12, 1), date(2026, 1, 5))],  # after the period
               ("C", q): [(stamp(2025, 12, 1), END)]}
    monkeypatch.setattr(signals_f2, "results_notices", lambda connection: (notices, {}))
    v = signals_f2.h06("H06_v2", panel, universes, None, [])["H06_v2|U_10cr_all|all"]
    cell = next(s for s in v.signals if s[1] == 0)
    assert [j for _, j in v.pools[cell[3]]] == [1, 3]
