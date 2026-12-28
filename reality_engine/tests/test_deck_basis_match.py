"""Basis settlement by XBRL filing match: separation, two lines, conflicts, PIT, side DB."""
import hashlib
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from reality_engine.db.readonly import ReadOnlyConnection
from reality_engine.scripts import deck_basis_match as bm

ISIN = "INE000A01010"
OTHER_ISIN = "INE000A01011"
KNOWN = "2025-07-25T20:00:00"
Q1 = ("2025-04-01", "2025-06-30")
Q2 = ("2025-07-01", "2025-09-30")
FY25 = ("2024-04-01", "2025-03-31")
Q3_FY25 = ("2024-10-01", "2024-12-31")
NINE_M = ("2024-04-01", "2024-12-31")
FY26_END = "2025-03-31"


# ---------------------------------------------------------------- builders
def make_xbrl(tmp_path, name="xbrl.db"):
    path = tmp_path / name
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE filings(file TEXT PRIMARY KEY, taxonomy TEXT, xbrl_url TEXT, isin TEXT, symbol TEXT,
            scrip_code TEXT, company TEXT, index_period TEXT, reporting_quarter TEXT, consolidated TEXT,
            audited TEXT, period_start TEXT, period_end TEXT, fy_start TEXT, fy_end TEXT, board_meeting TEXT,
            broadcast_ts TEXT, dissem_ts TEXT, filing_ts TEXT, audit_opinion TEXT, n_facts INTEGER,
            status TEXT, parsed_at TEXT);
        CREATE TABLE facts(file TEXT, concept TEXT, context TEXT, period_start TEXT, period_end TEXT,
            instant TEXT, value REAL, unit TEXT, decimals TEXT);
        CREATE TABLE filings_isin(file TEXT, isin_filed TEXT, isin TEXT, method TEXT, same_issuer INTEGER,
            as_of TEXT, resolved_at TEXT);
    """)
    return path, db


def add_filing(db, file, basis, ps, pe, fy_start=None, when="2025-07-25T19:00:00", isin=ISIN,
               consolidated=None, fy_end=None, status="ok"):
    cons = consolidated or ("Consolidated" if basis == "consolidated" else "Non-Consolidated")
    date = str(when)[:10]
    db.execute("INSERT INTO filings(file,taxonomy,isin,symbol,period_start,period_end,fy_start,fy_end,"
               "consolidated,board_meeting,broadcast_ts,dissem_ts,filing_ts,status) "
               "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
               (file, "INDAS", isin, "TEST", ps, pe, fy_start or ps, fy_end or pe, cons, date,
                when, when, when, status))
    db.execute("INSERT INTO filings_isin(file,isin_filed,isin,method,same_issuer) VALUES(?,?,?,?,1)",
               (file, isin, isin, "nse_symbol"))


def add_fact(db, file, concept, value, context="OneD", unit="INR", decimals="-5",
             ps=None, pe=None, instant=None):
    db.execute("INSERT INTO facts(file,concept,context,period_start,period_end,instant,value,unit,decimals) "
               "VALUES(?,?,?,?,?,?,?,?,?)", (file, concept, context, ps, pe, instant, value, unit, decimals))


def add_pair(db, prefix, ps, pe, sa, co, fy_start=None, when="2025-07-25T19:00:00",
             context="OneD", isin=ISIN, sa_label=None, co_label="Consolidated"):
    """sa/co: {concept: value} in rupees; creates the two filings and their facts."""
    sa_file, co_file = f"{prefix}_SA.xml", f"{prefix}_CO.xml"
    add_filing(db, sa_file, "standalone", ps, pe, fy_start, when, isin, sa_label)
    add_filing(db, co_file, "consolidated", ps, pe, fy_start, when, isin, co_label)
    for concept, value in sa.items():
        add_fact(db, sa_file, concept, value, context, ps=ps if context != "OneD" else None,
                 pe=pe if context != "OneD" else None)
    for concept, value in co.items():
        add_fact(db, co_file, concept, value, context, ps=ps if context != "OneD" else None,
                 pe=pe if context != "OneD" else None)
    return sa_file, co_file


def q1_pair(db, sa_rev=1000e7, co_rev=2000e7, sa_pat=120e7, co_pat=250e7,
            sa_pbt=160e7, co_pbt=320e7, sa_exp=900e7, co_exp=1800e7, **kw):
    return add_pair(db, kw.pop("prefix", "q1"), kw.pop("ps", Q1[0]), kw.pop("pe", Q1[1]),
                    {"RevenueFromOperations": sa_rev, "ProfitLossForPeriod": sa_pat,
                     "ProfitBeforeTax": sa_pbt, "Expenses": sa_exp},
                    {"RevenueFromOperations": co_rev, "ProfitLossForPeriod": co_pat,
                     "ProfitBeforeTax": co_pbt, "Expenses": co_exp}, **kw)


def fact(fid, page, measure, amount, scale="Cr", ps=Q1[0], pe=Q1[1], ptype="quarter",
         family=None, currency="INR", figure_kind=None):
    if family is None:
        family = "money_per_unit" if measure == "eps" else "money"
    return {"id": fid, "page": page, "metric": measure, "measure_id": measure, "unit_family": family,
            "figure_kind": figure_kind, "amount": str(amount), "unit": scale, "scale": scale,
            "hint_scale": None, "currency": currency, "period_type": ptype,
            "period_start": ps, "period_end": pe}


def settle(xbrl_path, facts, known=KNOWN, isin=ISIN):
    with bm.XbrlReader(xbrl_path) as reader:
        return bm.settle_deck(isin, known, facts, reader)


def make_store(tmp_path, name="decks.db", decks=(), facts=(), measures=()):
    path = tmp_path / name
    db = sqlite3.connect(path)
    db.executescript("""
        CREATE TABLE deck(id INTEGER PRIMARY KEY, sha256 TEXT, isin TEXT, symbol TEXT,
            company_name TEXT, known_at TEXT);
        CREATE TABLE fact(id INTEGER PRIMARY KEY, deck_id INTEGER, page INTEGER, region TEXT,
            metric TEXT, amount TEXT, unit TEXT, scale TEXT, hint_scale TEXT, currency TEXT,
            period_type TEXT, period_start TEXT, period_end TEXT, figure_kind TEXT,
            basis_value TEXT, basis_source TEXT, scope_value TEXT, nature TEXT, basis TEXT,
            not_a_fact TEXT, doubt INTEGER);
        CREATE TABLE measure_name(metric TEXT PRIMARY KEY, measure_id TEXT, unit_family TEXT, how TEXT);
    """)
    for d in decks:
        db.execute("INSERT INTO deck(id,sha256,isin,symbol,company_name,known_at) VALUES(?,?,?,?,?,?)", d)
    for m in measures:
        db.execute("INSERT INTO measure_name(metric,measure_id,unit_family,how) VALUES(?,?,?,?)", m)
    for f in facts:
        db.execute("INSERT INTO fact(id,deck_id,page,region,metric,amount,unit,scale,hint_scale,currency,"
                   "period_type,period_start,period_end,figure_kind,basis_value,basis_source,scope_value,"
                   "nature,basis,not_a_fact,doubt) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (f["id"], f["deck_id"], f["page"], f.get("region"), f["metric"], f["amount"],
                    f.get("unit"), f.get("scale"), f.get("hint_scale"), f.get("currency"),
                    f.get("period_type"), f.get("period_start"), f.get("period_end"),
                    f.get("figure_kind"), f.get("basis_value"), f.get("basis_source"),
                    f.get("scope_value"), f.get("nature"), f.get("basis"), None, None))
    db.commit()
    return path, db


def store_fact(fid, deck_id, page, measure, amount, scale="Cr", ps=Q1[0], pe=Q1[1],
               ptype="quarter", basis_value=None, basis_source=None, metric=None,
               region=None, scope_value="company", nature="actual", currency="INR",
               basis=None):
    return {"id": fid, "deck_id": deck_id, "page": page, "region": region,
            "metric": metric or measure, "measure_id": measure, "amount": str(amount),
            "unit": scale, "scale": scale, "hint_scale": None, "currency": currency,
            "period_type": ptype, "period_start": ps, "period_end": pe,
            "basis_value": basis_value, "basis_source": basis_source,
            "scope_value": scope_value, "nature": nature, "basis": basis}


# ---------------------------------------------------------------- unit/parsing
def test_units_and_parsing_to_inr():
    assert bm.parse_amount("₹ 752") == (752.0, 0)
    assert bm.parse_amount("(1,234.50)") == (-1234.5, 2)
    assert bm.parse_amount("10,692Cr") == (10692.0, 0)
    assert bm.parse_amount("(1 +") is None
    assert bm.parse_amount("1.5 lakhs to 3 lakhs") is None
    assert bm.scale_factor("Rs. Cr") == 1e7
    assert bm.scale_factor("crores") == 1e7
    assert bm.scale_factor("Lakhs") == 1e5
    assert bm.scale_factor("INR Mn") == 1e6
    assert bm.scale_factor("million") == 1e6
    assert bm.scale_factor("USD Mn") is None
    for scale, amount, expected in (("Cr", "752", 752e7), ("Lakhs", "75200", 752e7), ("Mn", "7520", 752e7)):
        n = bm.normalise_deck_fact(fact(1, 1, "revenue_from_operations", amount, scale))
        assert n["value"] == expected
        assert n["rounding"] == 0.5 * (1e7 if scale == "Cr" else 1e5 if scale == "Lakhs" else 1e6)
    assert bm.normalise_deck_fact(fact(1, 1, "revenue_from_operations", "752", "Cr", currency="USD")) is None
    # percentages have no measure-level match
    assert bm.normalise_deck_fact(fact(1, 1, "revenue_from_operations", "10", "%",
                                       figure_kind="percent")) is None


# ---------------------------------------------------------------- core rules
def test_two_lines_same_period_settle_one_basis_with_provenance(tmp_path):
    path, db = make_xbrl(tmp_path)
    sa_file, _ = q1_pair(db)
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 1, "revenue_from_operations", "1000"),
        fact(2, 1, "pat", "120"),
        fact(3, 1, "profit_before_tax", "160"),
    ])
    d = res["pages"]["1"]
    assert d["basis"] == "standalone"
    assert d["source"] == "matched to filing"
    assert d["filing_file"] == sa_file
    assert d["filing_date"] == "2025-07-25T19:00:00"
    assert d["delta_hours"] == -1.0
    assert d["n_lines"] >= 2
    assert {x["measure_id"] for x in d["matched_lines"]} >= {"revenue_from_operations", "pat"}


def test_one_line_is_not_enough_and_lines_must_share_a_period(tmp_path):
    path, db = make_xbrl(tmp_path)
    q1_pair(db)
    add_pair(db, "q2", Q2[0], Q2[1],
             {"RevenueFromOperations": 1100e7, "ProfitLossForPeriod": 130e7},
             {"RevenueFromOperations": 2200e7, "ProfitLossForPeriod": 270e7})
    db.commit()
    db.close()
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000")])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "few_lines_same_period"
    # one line from Q1 and one from Q2: two lines, but not the same period
    res2 = settle(path, [fact(1, 2, "revenue_from_operations", "1000"),
                         fact(2, 2, "pat", "130", ps=Q2[0], pe=Q2[1])])
    assert res2["pages"]["2"]["basis"] is None
    assert res2["pages"]["2"]["reason"] == "few_lines_same_period"


def test_separation_must_be_clearly_above_tolerance(tmp_path):
    path, db = make_xbrl(tmp_path)
    # equal or <3% apart: cannot separate
    add_pair(db, "close", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 1010e7, "ProfitLossForPeriod": 122e7})
    # >3% but less than 3 * rounding margin (integer crore => 0.5 Cr margin, 3x = 1.5 Cr)
    add_pair(db, "small", Q2[0], Q2[1],
             {"RevenueFromOperations": 10e7, "ProfitLossForPeriod": 2e7},
             {"RevenueFromOperations": 10.4e7, "ProfitLossForPeriod": 2.2e7})
    db.commit()
    db.close()
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),
                        fact(2, 1, "pat", "120")])
    assert res["pages"]["1"]["basis"] is None
    res2 = settle(path, [fact(1, 2, "revenue_from_operations", "10", pe=Q2[1]),
                         fact(2, 2, "pat", "2", pe=Q2[1])])
    assert res2["pages"]["2"]["basis"] is None


def test_opposite_basis_line_refuses_conflict(tmp_path):
    path, db = make_xbrl(tmp_path)
    q1_pair(db)
    db.commit()
    db.close()
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),   # standalone
                        fact(2, 1, "pat", "250")])                        # consolidated
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "conflict"
    res2 = settle(path, [fact(1, 2, "revenue_from_operations", "1000"),
                         fact(2, 2, "profit_before_tax", "160"),
                         fact(3, 2, "pat", "250")])
    assert res2["pages"]["2"]["basis"] is None
    assert res2["pages"]["2"]["reason"] == "conflict"
    # same line read twice with opposite values is also a conflict
    res3 = settle(path, [fact(1, 3, "revenue_from_operations", "1000"),
                         fact(2, 3, "revenue_from_operations", "2000"),
                         fact(3, 3, "profit_before_tax", "160")])
    assert res3["pages"]["3"]["basis"] is None
    assert res3["pages"]["3"]["reason"] == "conflict"


def test_single_basis_only_company_is_never_settled(tmp_path):
    path, db = make_xbrl(tmp_path)
    add_filing(db, "only_sa.xml", "standalone", Q1[0], Q1[1], when="2025-07-25T19:00:00")
    add_fact(db, "only_sa.xml", "RevenueFromOperations", 1000e7)
    add_fact(db, "only_sa.xml", "ProfitLossForPeriod", 120e7)
    db.commit()
    db.close()
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),
                        fact(2, 1, "pat", "120")])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "single_basis_only"


def test_same_deck_mixed_standalone_page_11_and_consolidated_page_12(tmp_path):
    path, db = make_xbrl(tmp_path)
    q1_pair(db)
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 11, "revenue_from_operations", "1000"),
        fact(2, 11, "pat", "120"),
        fact(3, 12, "revenue_from_operations", "2000"),
        fact(4, 12, "pat", "250"),
    ])
    assert res["pages"]["11"]["basis"] == "standalone"
    assert res["pages"]["12"]["basis"] == "consolidated"
    assert res["settled_bases"] == ["consolidated", "standalone"]
    assert res["pages"]["11"]["source"] == res["pages"]["12"]["source"] == "matched to filing"
    # a third page with both bases stays unknown
    res2 = settle(path, [fact(1, 11, "revenue_from_operations", "1000"),
                         fact(2, 11, "pat", "120"),
                         fact(3, 11, "revenue_from_operations", "2000"),
                         fact(4, 11, "pat", "250")])
    assert res2["pages"]["11"]["basis"] is None
    assert res2["pages"]["11"]["reason"] == "conflict"


# ---------------------------------------------------------------- PIT & periods
def test_pit_window_refuses_far_future_filing_and_stores_filing_date(tmp_path):
    path, db = make_xbrl(tmp_path)
    # late by 73 hours: refused
    add_pair(db, "late", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7},
             when="2025-07-28T21:00:00")
    db.commit()
    db.close()
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),
                        fact(2, 1, "pat", "120")])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "pit_window"

    path2, db2 = make_xbrl(tmp_path, "xbrl2.db")
    add_pair(db2, "evening", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7},
             when="2025-07-25T22:00:00")
    db2.commit()
    db2.close()
    res2 = settle(path2, [fact(1, 1, "revenue_from_operations", "1000"),
                          fact(2, 1, "pat", "120")])
    d = res2["pages"]["1"]
    assert d["basis"] == "standalone"
    assert d["source"] == "matched to filing"
    assert d["filing_date"] == "2025-07-25T22:00:00"
    assert d["delta_hours"] == 2.0


def test_earliest_public_timestamp_is_used(tmp_path):
    path, db = make_xbrl(tmp_path)
    add_filing(db, "sa.xml", "standalone", Q1[0], Q1[1], consolidated="Standalone")
    add_filing(db, "co.xml", "consolidated", Q1[0], Q1[1], when="2025-07-25T17:00:00")
    db.execute("UPDATE filings SET filing_ts=?, broadcast_ts=?, dissem_ts=? WHERE file='sa.xml'",
               ("2025-07-25T18:00:00", "2025-07-25T23:00:00", "2025-07-26T01:00:00"))
    for concept, v in (("RevenueFromOperations", 1000e7), ("ProfitLossForPeriod", 120e7)):
        add_fact(db, "sa.xml", concept, v)
        add_fact(db, "co.xml", concept, v * 2)
    db.commit()
    db.close()
    d = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),
                      fact(2, 1, "pat", "120")])["pages"]["1"]
    assert d["basis"] == "standalone"  # label "Standalone" is also accepted as standalone
    assert d["filing_date"] == "2025-07-25T18:00:00"  # earliest of filing/broadcast/dissem
    assert d["matched_lines"][0]["matched_filing_date"] == "2025-07-25T18:00:00"
    assert d["delta_hours"] == -2.0


def test_fourD_context_matches_nine_month_and_year_periods(tmp_path):
    path, db = make_xbrl(tmp_path)
    sa_file, co_file = add_pair(
        db, "q3fy25", Q3_FY25[0], Q3_FY25[1],
        {"RevenueFromOperations": 500e7, "ProfitLossForPeriod": 60e7},
        {"RevenueFromOperations": 900e7, "ProfitLossForPeriod": 110e7},
        fy_start=NINE_M[0])
    # FourD = 9M cumulative values, deliberately bigger than OneD quarter values
    for concept, sa_v, co_v in (("RevenueFromOperations", 1500e7, 2700e7),
                                ("ProfitLossForPeriod", 180e7, 330e7)):
        add_fact(db, sa_file, concept, sa_v, "FourD", ps=NINE_M[0], pe=NINE_M[1])
        add_fact(db, co_file, concept, co_v, "FourD", ps=NINE_M[0], pe=NINE_M[1])
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 1, "revenue_from_operations", "1500", ps=NINE_M[0], pe=NINE_M[1], ptype="nine_months"),
        fact(2, 1, "pat", "180", ps=NINE_M[0], pe=NINE_M[1], ptype="nine_months"),
    ])
    assert res["pages"]["1"]["basis"] == "standalone"
    assert res["pages"]["1"]["period_start"] == NINE_M[0]
    assert res["pages"]["1"]["period_end"] == NINE_M[1]
    # the quarter figures stay unknown if read with the quarter period (OneD values 500/60)
    res2 = settle(path, [
        fact(1, 2, "revenue_from_operations", "1500", ps=Q3_FY25[0], pe=Q3_FY25[1], ptype="quarter"),
        fact(2, 2, "pat", "180", ps=Q3_FY25[0], pe=Q3_FY25[1], ptype="quarter"),
    ])
    assert res2["pages"]["2"]["basis"] is None


def test_point_balance_sheet_matching_and_summed_borrowings(tmp_path):
    path, db = make_xbrl(tmp_path)
    when = "2025-05-20T18:00:00"
    for name, basis, cons, assets, bc, bn in (
            ("bs_sa.xml", "standalone", "Non-Consolidated", 1000e7, 100e7, 200e7),
            ("bs_co.xml", "consolidated", "Consolidated", 2000e7, 600e7, 700e7)):
        add_filing(db, name, basis, "2025-01-01", FY26_END, when=when, consolidated=cons)
        for concept, value in (("Assets", assets), ("BorrowingsCurrent", bc),
                               ("BorrowingsNoncurrent", bn),
                               ("Equity", assets * 0.4), ("EquityAttributableToOwnersOfParent", assets * 0.3)):
            add_fact(db, name, concept, value, "OneI", instant=FY26_END)
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 1, "total_assets", "1000", ps=None, pe=FY26_END, ptype="point"),
        fact(2, 1, "borrowings", "300", ps=None, pe=FY26_END, ptype="point"),
    ], known="2025-05-21T10:00:00")
    d = res["pages"]["1"]
    assert d["basis"] == "standalone"
    assert {x["concept"] for x in d["matched_lines"]} == {
        "Assets", "BorrowingsCurrent+BorrowingsNoncurrent"}
    assert d["period_start"] is None and d["period_end"] == FY26_END


# ---------------------------------------------------------------- read-only & side DB
def test_xbrl_is_read_through_connect_ro_and_never_written(tmp_path):
    path, db = make_xbrl(tmp_path)
    q1_pair(db)
    db.commit()
    db.close()
    before = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    reader = bm.XbrlReader(path)
    assert isinstance(reader.db, ReadOnlyConnection)
    with pytest.raises(sqlite3.OperationalError):
        reader.db.execute("INSERT INTO filings(file) VALUES('x')")
    res = bm.settle_deck(ISIN, KNOWN, [
        fact(1, 1, "revenue_from_operations", "1000"),
        fact(2, 1, "pat", "120")], reader)
    reader.close()
    assert res["pages"]["1"]["basis"] == "standalone"
    after = (hashlib.sha256(path.read_bytes()).hexdigest(), path.stat().st_mtime_ns)
    assert after == before


def test_apply_side_db_writes_decisions_and_unsettled_facts_only(tmp_path):
    xpath, db = make_xbrl(tmp_path)
    q1_pair(db)
    db.commit()
    db.close()
    spath, sdb = make_store(
        tmp_path,
        decks=[(1, "a" * 64, ISIN, "TEST", "Test Ltd", KNOWN)],
        measures=[("revenue_from_operations", "revenue_from_operations", "money", "map"),
                  ("pat", "pat", "money", "map")],
        facts=[store_fact(1, 1, 1, "revenue_from_operations", "1000"),
               store_fact(2, 1, 1, "pat", "120"),
               store_fact(3, 1, 2, "pat", "120", basis_value="standalone",
                          basis_source="slide heading")])
    sdb.close()
    store_before = hashlib.sha256(spath.read_bytes()).hexdigest()
    deck_rows, facts_by_deck = bm.load_deck_facts(spath)
    with bm.XbrlReader(xpath) as reader:
        res = bm.settle_deck(ISIN, KNOWN, facts_by_deck[1], reader)
    res.update(deck_id=1, sha256="a" * 64, symbol="TEST", company_name="Test Ltd")
    out = tmp_path / "side" / "basis_match.db"
    counts = bm.apply_side_db(out, {"a" * 64: res}, facts_by_deck)
    assert counts == {"pages": 1, "facts": 2, "matched_period_facts": 2, "same_table_facts": 0}
    assert hashlib.sha256(spath.read_bytes()).hexdigest() == store_before
    side = sqlite3.connect(out)
    row = side.execute("SELECT basis_value,basis_source,filing_file,filing_date,delta_hours,"
                       "n_lines,period_start,period_end FROM basis_match").fetchone()
    assert row[0] == "standalone" and row[1] == "matched to filing"
    assert row[3] == "2025-07-25T19:00:00" and row[4] == -1.0 and row[6:] == Q1
    got = side.execute("SELECT fact_id,basis_value,basis_source FROM basis_match_fact ORDER BY fact_id").fetchall()
    assert got == [(1, "standalone", "matched to filing"), (2, "standalone", "matched to filing")]
    side.close()


# ---------------------------------------------------------------- hidden-basis gold
def test_hidden_basis_gold_test_and_blind_matcher(tmp_path):
    xpath, db = make_xbrl(tmp_path)
    q1_pair(db)
    add_pair(db, "other", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7}, isin=OTHER_ISIN)
    db.commit()
    db.close()
    measures = [("revenue_from_operations", "revenue_from_operations", "money", "map"),
                ("pat", "pat", "money", "map")]
    spath, sdb = make_store(
        tmp_path,
        decks=[(1, "a" * 64, ISIN, "TEST", "Test Ltd", KNOWN)],
        measures=measures,
        facts=[
            # page 1: printed standalone, figures really standalone -> right
            store_fact(1, 1, 1, "revenue_from_operations", "1000",
                       basis_value="standalone", basis_source="slide heading"),
            store_fact(2, 1, 1, "pat", "120",
                       basis_value="standalone", basis_source="slide heading"),
            # page 2: printed basis is WRONG (says standalone, figures are consolidated) -> blind error
            store_fact(3, 1, 2, "revenue_from_operations", "2000",
                       basis_value="standalone", basis_source="row"),
            store_fact(4, 1, 2, "pat", "250",
                       basis_value="standalone", basis_source="row"),
            # page 3: unstated figures -> settled consolidated, no gold label
            store_fact(5, 1, 3, "revenue_from_operations", "2000"),
            store_fact(6, 1, 3, "pat", "250"),
            # page 4: mixed printed bases -> skipped from gold, not settled
            store_fact(7, 1, 4, "revenue_from_operations", "1000",
                       basis_value="standalone", basis_source="row"),
            store_fact(8, 1, 4, "pat", "250",
                       basis_value="consolidated", basis_source="row"),
        ])
    sdb.close()
    rep = bm.validate(spath, xpath)
    gold = rep["gold"]
    assert gold["pages"] == 2  # page 1 right, page 2 wrong (blind)
    assert gold["decided"] == 2 and gold["right"] == 1 and gold["wrong"] == 1
    assert gold["errors"][0]["page"] == 2 and gold["errors"][0]["truth"] == "standalone"
    assert gold["errors"][0]["settled"] == "consolidated"
    assert gold["skipped_mixed"] == 1 and gold["mixed_settled"] == []
    cov = rep["coverage"]
    assert cov["decks_with_settled_pages"] == 1
    assert cov["pages_settled"] == 3  # pages 1, 2, 3; page 4 conflict stays unknown
    assert cov["previously_unstated_facts_settled"] == 2  # two facts on page 3
    assert cov["decks_with_unstated_facts_settled"] == 1


def test_validate_ignores_narrative_basis_words(tmp_path):
    xpath, db = make_xbrl(tmp_path)
    q1_pair(db)
    db.commit()
    db.close()
    spath, sdb = make_store(
        tmp_path,
        decks=[(1, "b" * 64, ISIN, "TEST", "Test Ltd", KNOWN)],
        measures=[("revenue_from_operations", "revenue_from_operations", "money", "map"),
                  ("pat", "pat", "money", "map")],
        facts=[store_fact(1, 1, 1, "revenue_from_operations", "1000",
                          basis_value="standalone", basis_source="slide heading"),
               store_fact(2, 1, 1, "pat", "120",
                          basis_value="standalone", basis_source="slide heading"),
               # narrative row containing the word standalone but no measure id
               {"id": 3, "deck_id": 1, "page": 1, "metric": "PPA", "measure_id": None,
                "amount": "standalone BESS 550 MWh", "unit": None, "scale": None, "hint_scale": None,
                "currency": None, "period_type": None, "period_start": None, "period_end": None,
                "basis_value": "standalone", "basis_source": "row"}])
    # make_store inserts measure_id? no: store_fact/metric path only. Insert narrative directly.
    sdb.close()
    rep = bm.validate(spath, xpath)
    assert rep["gold"]["pages"] == 1
    assert rep["gold"]["decided"] == 1 and rep["gold"]["right"] == 1 and rep["gold"]["wrong"] == 0


# ---------------------------------------------------------------- B1..B7 regressions
def test_B1_alias_measure_ids_do_not_double_count_one_figure(tmp_path):
    path, db = make_xbrl(tmp_path)
    # revenue_from_operations matches RevenueFromOperations, total_income matches Income;
    # they are the same canonical family, so two aliases cannot qualify as two lines
    add_pair(db, "alias", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "Income": 1050e7,
              "ProfitLossForPeriod": 900e7},
             {"RevenueFromOperations": 2000e7, "Income": 2100e7,
              "ProfitLossForPeriod": 1800e7})
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 1, "revenue_from_operations", "1000"),
        fact(2, 1, "total_income", "1050"),
    ])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "few_lines_same_period"


def test_B1_requires_two_distinct_matched_xbrl_values(tmp_path):
    path, db = make_xbrl(tmp_path)
    # two distinct families but both matched values are 100 Cr -> one value, not two lines
    add_pair(db, "sameval", Q1[0], Q1[1],
             {"ProfitBeforeTax": 100e7, "ProfitLossForPeriod": 100e7},
             {"ProfitBeforeTax": 500e7, "ProfitLossForPeriod": 500e7})
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 1, "profit_before_tax", "100"),
        fact(2, 1, "pat", "100"),
    ])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "few_lines_same_period"
    assert res["pages"]["1"]["n_lines"] == 0


def test_B2_zero_deck_or_zero_xbrl_value_is_not_evidence(tmp_path):
    path, db = make_xbrl(tmp_path)
    add_pair(db, "zero", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "OtherExpenses": 0.0},
             {"RevenueFromOperations": 2000e7, "OtherExpenses": 100e7})
    db.commit()
    db.close()
    # deck value 0 vs filed 0.0 must not vote; only revenue remains -> unknown
    res = settle(path, [
        fact(1, 1, "revenue_from_operations", "1000"),
        fact(2, 1, "other_expenses", "0"),
    ])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "few_lines_same_period"
    # a nonzero deck value whose XBRL match is 0.0 (within rounding) also must not vote
    res2 = settle(path, [
        fact(1, 2, "revenue_from_operations", "1000"),
        fact(2, 2, "other_expenses", "0.4"),
    ])
    assert res2["pages"]["2"]["basis"] is None
    # HARDWYN-like: investments 0 + total_assets one real line -> unknown
    path2, db2 = make_xbrl(tmp_path, "xbrl_zero_bs.db")
    add_pair(db2, "bs2", "2025-01-01", "2025-03-31",
             {"Assets": 1000e7, "CurrentInvestments": 0.0},
             {"Assets": 2000e7, "CurrentInvestments": 0.0})
    db2.commit()
    db2.close()
    res3 = settle(path2, [
        fact(1, 3, "total_assets", "1000", ps=None, pe="2025-03-31", ptype="point"),
        fact(2, 3, "investments", "0", ps=None, pe="2025-03-31", ptype="point"),
    ], known="2025-05-21T10:00:00")
    assert res3["pages"]["3"]["basis"] is None


def test_B3_filing_date_is_max_of_matched_and_opposite_filings(tmp_path):
    path, db = make_xbrl(tmp_path)
    add_pair(db, "base", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7},
             when="2025-07-25T22:00:00")  # both bases +2h; matched SA too
    db.commit()
    db.close()
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),
                        fact(2, 1, "pat", "120")])
    d = res["pages"]["1"]
    assert d["basis"] == "standalone"
    assert d["filing_date"] == "2025-07-25T22:00:00"
    assert d["delta_hours"] == 2.0
    assert all(ln["filing_date"] == "2025-07-25T22:00:00" for ln in d["matched_lines"])

    # opposite filing published later than matched filing: stored time is the max
    path2, db2 = make_xbrl(tmp_path, "xbrl_b3.db")
    add_pair(db2, "b3", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7},
             when="2025-07-25T19:00:00")
    db2.execute("UPDATE filings SET filing_ts=?, broadcast_ts=?, dissem_ts=? WHERE file='b3_CO.xml'",
                ("2025-07-25T22:00:00", "2025-07-25T22:00:00", "2025-07-25T22:00:00"))
    db2.commit()
    db2.close()
    res2 = settle(path2, [fact(1, 1, "revenue_from_operations", "1000"),
                          fact(2, 1, "pat", "120")])
    d2 = res2["pages"]["1"]
    assert d2["basis"] == "standalone"
    assert d2["filing_date"] == "2025-07-25T22:00:00"  # opposite filing +2h
    assert d2["delta_hours"] == 2.0
    assert d2["matched_lines"][0]["matched_filing_date"] == "2025-07-25T19:00:00"

    # side DB page row and fact rows carry exactly that same filing_date/delta_hours
    spath, sdb = make_store(
        tmp_path,
        decks=[(1, "c" * 64, ISIN, "TEST", "Test Ltd", KNOWN)],
        measures=[("revenue_from_operations", "revenue_from_operations", "money", "map"),
                  ("pat", "pat", "money", "map")],
        facts=[store_fact(1, 1, 1, "revenue_from_operations", "1000"),
               store_fact(2, 1, 1, "pat", "120")])
    sdb.close()
    deck_rows, facts_by_deck = bm.load_deck_facts(spath)
    with bm.XbrlReader(path2) as reader:
        res3 = bm.settle_deck(ISIN, KNOWN, facts_by_deck[1], reader)
    res3.update(deck_id=1, sha256="c" * 64, symbol="TEST", company_name="Test Ltd")
    out = tmp_path / "side_b3.db"
    bm.apply_side_db(out, {"c" * 64: res3}, facts_by_deck)
    side = sqlite3.connect(out)
    assert side.execute("SELECT filing_date,delta_hours FROM basis_match").fetchall() == [
        ("2025-07-25T22:00:00", 2.0)]
    assert side.execute("SELECT DISTINCT filing_date,delta_hours FROM basis_match_fact").fetchall() == [
        ("2025-07-25T22:00:00", 2.0)]
    side.close()


def test_B4_stamp_scoping_matched_period_and_same_table_only(tmp_path):
    xpath, db = make_xbrl(tmp_path)
    q1_pair(db)
    prior_q2 = ("2024-07-01", "2024-09-30")
    add_pair(db, "pq2", prior_q2[0], prior_q2[1],
             {"RevenueFromOperations": 1100e7, "ProfitLossForPeriod": 130e7},
             {"RevenueFromOperations": 2200e7, "ProfitLossForPeriod": 270e7})
    db.commit()
    db.close()
    measures = [("revenue_from_operations", "revenue_from_operations", "money", "map"),
                ("pat", "pat", "money", "map"),
                ("Asset", "total_assets", "money", "map")]
    facts = [
        # page 1: two matched Q1 company INR facts
        store_fact(1, 1, 1, "revenue_from_operations", "1000", region="PL Q1"),
        store_fact(2, 1, 1, "pat", "120", region="PL Q1"),
        # rejected by scope / currency / nature / period-less
        store_fact(3, 1, 1, "revenue_from_operations", "1000", scope_value="segment"),
        store_fact(4, 1, 1, "pat", "120", scope_value="subsidiary"),
        store_fact(5, 1, 1, "revenue_from_operations", "1000", currency="USD"),
        store_fact(6, 1, 1, "pat", "120", nature="guidance"),
        store_fact(7, 1, 1, "pat", "120", nature="projection"),
        store_fact(8, 1, 1, "pat", "120", ps=None, pe=None, ptype=None),
        # same-table comparative, no opposite-basis vote: prior period has no filing
        store_fact(20, 1, 1, "pat", "90", ps="2024-04-01", pe="2024-06-30", region="PL Q1"),
        # same-table comparative matching same basis prior Q2 -> allowed
        store_fact(22, 1, 1, "pat", "130", ps=prior_q2[0], pe=prior_q2[1], region="PL Q1"),
        # comparative in a different table box -> rejected
        store_fact(23, 1, 1, "pat", "90", ps="2024-04-01", pe="2024-06-30", region="Other table"),
        # period-less row in the same table -> rejected
        store_fact(24, 1, 1, "pat", "90", ps=None, pe=None, ptype=None, region="PL Q1"),
        # page 2: matched Q1 lines plus a row printing the opposite basis on the page
        store_fact(30, 1, 2, "revenue_from_operations", "1000", region="PL2"),
        store_fact(31, 1, 2, "pat", "120", region="PL2"),
        {"id": 32, "deck_id": 1, "page": 2, "region": "PL2", "metric": "Note",
         "measure_id": None, "amount": "Consolidated figures", "unit": None, "scale": None,
         "hint_scale": None, "currency": None, "period_type": None, "period_start": None,
         "period_end": None, "basis_value": "consolidated", "basis_source": "row",
         "scope_value": "company", "nature": "actual", "basis": None, "figure_kind": None},
        # page 3: matched Q1 lines plus a period-less row
        store_fact(40, 1, 3, "revenue_from_operations", "1000"),
        store_fact(41, 1, 3, "pat", "120"),
        store_fact(42, 1, 3, "pat", "120", ps=None, pe=None, ptype=None),
        # page 4: matched Q1 standalone lines plus a same-table Q2 comparative matching
        # the opposite (consolidated) basis -> page conflict, nothing stamped
        store_fact(50, 1, 4, "revenue_from_operations", "1000", region="PL4"),
        store_fact(51, 1, 4, "pat", "120", region="PL4"),
        store_fact(52, 1, 4, "revenue_from_operations", "2200", ps=prior_q2[0], pe=prior_q2[1], region="PL4"),
    ]
    spath, sdb = make_store(
        tmp_path,
        decks=[(1, "d" * 64, ISIN, "TEST", "Test Ltd", KNOWN)],
        measures=measures, facts=facts)
    sdb.close()
    deck_rows, facts_by_deck = bm.load_deck_facts(spath)
    with bm.XbrlReader(xpath) as reader:
        res = bm.settle_deck(ISIN, KNOWN, facts_by_deck[1], reader)
    res.update(deck_id=1, sha256="d" * 64, symbol="TEST", company_name="Test Ltd")
    p1 = res["pages"]["1"]
    assert p1["basis"] == "standalone"
    assert p1["stamp_matched_period"] == [1, 2]
    assert p1["stamp_same_table"] == [20, 22]
    p2 = res["pages"]["2"]
    assert p2["basis"] == "standalone"
    assert p2["printed_opposite_skipped"] is True
    assert p2["stamp_matched_period"] == [] and p2["stamp_same_table"] == []
    p3 = res["pages"]["3"]
    assert p3["basis"] == "standalone"
    assert p3["stamp_matched_period"] == [40, 41]
    assert p3["stamp_same_table"] == []
    p4 = res["pages"]["4"]
    assert p4["basis"] is None
    assert p4["reason"] == "conflict"
    assert p4["stamp_matched_period"] == [] and p4["stamp_same_table"] == []
    out = tmp_path / "side_b4.db"
    counts = bm.apply_side_db(out, {"d" * 64: res}, facts_by_deck)
    assert counts == {"pages": 3, "facts": 6, "matched_period_facts": 4, "same_table_facts": 2}
    side = sqlite3.connect(out)
    got = sorted(r[0] for r in side.execute("SELECT fact_id FROM basis_match_fact").fetchall())
    assert got == [1, 2, 20, 22, 40, 41]
    side.close()
    rep = bm.validate(spath, xpath)
    cov = rep["coverage"]
    assert cov["matched_period_only_facts"] == 4
    assert cov["same_table_comparative_facts"] == 2
    assert cov["previously_unstated_facts_settled"] == 6


def test_B5_only_latest_period_qualifies_and_older_period_is_a_veto(tmp_path):
    path, db = make_xbrl(tmp_path)
    old_ps, old_pe = "2024-01-01", "2024-03-31"
    new_ps, new_pe = "2025-01-01", "2025-03-31"
    add_pair(db, "old", old_ps, old_pe,
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7},
             when="2024-05-09T19:00:00")
    add_pair(db, "new", new_ps, new_pe,
             {"RevenueFromOperations": 1500e7, "ProfitLossForPeriod": 160e7},
             {"RevenueFromOperations": 3000e7, "ProfitLossForPeriod": 320e7},
             when="2025-05-08T19:00:00")
    db.commit()
    db.close()
    # ESCORTS-style: latest period lines do not match (late/missing current filing);
    # older restated comparatives match standalone on 2 lines, but older period cannot qualify
    res = settle(path, [
        fact(1, 1, "revenue_from_operations", "7777", ps=new_ps, pe=new_pe, ptype="year"),
        fact(2, 1, "pat", "8888", ps=new_ps, pe=new_pe, ptype="year"),
        fact(3, 1, "revenue_from_operations", "1000", ps=old_ps, pe=old_pe, ptype="year"),
        fact(4, 1, "pat", "120", ps=old_ps, pe=old_pe, ptype="year"),
    ])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "few_lines_same_period"

    # latest period settles standalone, but an older-period opposite-basis vote vetoes it
    res2 = settle(path, [
        fact(1, 2, "revenue_from_operations", "1500", ps=new_ps, pe=new_pe, ptype="year"),
        fact(2, 2, "pat", "160", ps=new_ps, pe=new_pe, ptype="year"),
        fact(3, 2, "pat", "250", ps=old_ps, pe=old_pe, ptype="year"),
    ])
    assert res2["pages"]["2"]["basis"] is None
    assert res2["pages"]["2"]["reason"] == "conflict"

    # older period matching the same basis is harmless
    res3 = settle(path, [
        fact(1, 3, "revenue_from_operations", "1500", ps=new_ps, pe=new_pe, ptype="year"),
        fact(2, 3, "pat", "160", ps=new_ps, pe=new_pe, ptype="year"),
        fact(3, 3, "pat", "120", ps=old_ps, pe=old_pe, ptype="year"),
    ])
    assert res3["pages"]["3"]["basis"] == "standalone"


def test_B6_board_meeting_date_only_is_end_of_day(tmp_path):
    assert bm.public_time({"board_meeting": "2025-07-25"}) == datetime(2025, 7, 25, 23, 59, 59)
    path, db = make_xbrl(tmp_path)
    add_filing(db, "sa.xml", "standalone", Q1[0], Q1[1])
    add_filing(db, "co.xml", "consolidated", Q1[0], Q1[1])
    db.execute("UPDATE filings SET filing_ts=NULL, broadcast_ts=NULL, dissem_ts=NULL, board_meeting=?",
               ("2025-07-28",))
    for concept, v in (("RevenueFromOperations", 1000e7), ("ProfitLossForPeriod", 120e7)):
        add_fact(db, "sa.xml", concept, v)
        add_fact(db, "co.xml", concept, v * 2)
    db.commit()
    db.close()
    # 2025-07-28 23:59:59 is > known_at + 72h (20:00 on 28th): refused (00:00 would be allowed)
    res = settle(path, [fact(1, 1, "revenue_from_operations", "1000"),
                        fact(2, 1, "pat", "120")])
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "pit_window"

    path2, db2 = make_xbrl(tmp_path, "xbrl_b6.db")
    add_filing(db2, "sa2.xml", "standalone", Q1[0], Q1[1])
    add_filing(db2, "co2.xml", "consolidated", Q1[0], Q1[1])
    db2.execute("UPDATE filings SET filing_ts=NULL, broadcast_ts=NULL, dissem_ts=NULL, board_meeting=?",
                ("2025-07-25",))
    for concept, v in (("RevenueFromOperations", 1000e7), ("ProfitLossForPeriod", 120e7)):
        add_fact(db2, "sa2.xml", concept, v)
        add_fact(db2, "co2.xml", concept, v * 2)
    db2.commit()
    db2.close()
    res2 = settle(path2, [fact(1, 1, "revenue_from_operations", "1000"),
                          fact(2, 1, "pat", "120")])
    assert res2["pages"]["1"]["basis"] == "standalone"
    assert res2["pages"]["1"]["filing_date"] == "2025-07-25T23:59:59"


def test_B7_all_opposite_revisions_must_separate(tmp_path):
    path, db = make_xbrl(tmp_path)
    add_pair(db, "rev", Q1[0], Q1[1],
             {"RevenueFromOperations": 1000e7, "ProfitLossForPeriod": 120e7},
             {"RevenueFromOperations": 2000e7, "ProfitLossForPeriod": 250e7})
    # a second consolidated revision for the same period whose revenue is near-equal to
    # the standalone value (fails separation), even though the original consolidated differed
    add_filing(db, "rev_CO2.xml", "consolidated", Q1[0], Q1[1], when="2025-07-25T20:30:00")
    add_fact(db, "rev_CO2.xml", "RevenueFromOperations", 1005e7)
    add_fact(db, "rev_CO2.xml", "ProfitLossForPeriod", 250e7)
    db.commit()
    db.close()
    res = settle(path, [
        fact(1, 1, "revenue_from_operations", "1000"),
        fact(2, 1, "pat", "120"),
    ])
    # revenue line is invalidated by the near-equal opposite revision; only PAT votes -> 1 line
    assert res["pages"]["1"]["basis"] is None
    assert res["pages"]["1"]["reason"] == "few_lines_same_period"
