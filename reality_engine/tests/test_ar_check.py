"""The two planners answer annual-report asks from the one counting report (invented companies)."""
from __future__ import annotations

import os
import sqlite3

import pytest

from reality_engine.query import ar_check, rerank
from reality_engine.query.ctx import Ctx
from reality_engine.query.planners import evidence, facts
from reality_engine.scripts import ar_side

ISIN = "INE000Z01011"
AS_OF = "2026-12-01"
DENIAL = "The company has not been declared a wilful defaulter by any bank."
LONG_QUOTE = (
    "The company confirmed in its annual disclosures that "
    + "all statutory filings were reviewed during the year under audit " * 9
    + "and there has not been any wilful default."
)


def fact(doc, fy, filed, item, value=None, quote=None, page=7, value_raw=None):
    return (doc, 1, ISIN, "ZZT", f"{fy}-03-31", filed, page, "other", item, value_raw, value,
            "INR crore", None, None, quote)


# doc_id: (fiscal_year, filed_at, kind, n_pages, wrong_company)
DOCS = {
    1: (2025, "2025-07-01", "annual_report", 200, False),
    2: (2026, "2026-06-01", "annual_report", 200, False),   # first FY26 report
    3: (2026, "2026-08-01", "annual_report", 210, False),   # re-filed, counts from August
    4: (2026, "2026-09-01", "extract", 6, False),
    5: (2026, "2026-10-01", "annual_report", 250, True),    # another company's report
}


def make_root(root, side=True, side_name="ar_side_v2.db"):
    con = sqlite3.connect(root / "ar_facts.db")
    con.execute("CREATE TABLE ar_facts(doc_id INTEGER, piece INTEGER, isin TEXT, symbol TEXT, fiscal_year TEXT, "
                "filed_at TEXT, page INTEGER, category TEXT, item TEXT, value_raw TEXT, value REAL, unit TEXT, "
                "period TEXT, basis TEXT, quote TEXT)")
    rows = [fact(d, v[0], v[1], "Trade receivables", float(d * 100), quote=f"Trade receivables {d * 100}")
            for d, v in DOCS.items()]
    rows.append(fact(3, 2026, "2026-08-01", "Group declared wilful defaulter", quote=DENIAL, page=224))
    con.executemany("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    con.commit()
    con.close()
    if not side:
        return
    s = sqlite3.connect(root / side_name)
    s.executescript(ar_side.SCHEMA)
    for d, (fy, filed, kind, pages, wrong) in DOCS.items():
        s.execute("INSERT INTO document(doc_id,isin,fiscal_year,kind) VALUES(?,?,?,?)", (d, ISIN, fy, kind))
    for fy in (2025, 2026):
        picked = ar_side.pick([{"doc_id": d, "kind": v[2], "filed_at": v[1], "sha256": str(d), "n_pages": v[3],
                                "wrong_company": v[4]} for d, v in DOCS.items() if v[0] == fy])
        for p in picked:
            s.execute("INSERT INTO company_year(isin,fiscal_year,doc_id,counts,valid_from,valid_to,why_not) "
                      "VALUES(?,?,?,?,?,?,?)", (ISIN, fy, p["doc_id"], p["counts"], p["valid_from"],
                                                 p["valid_to"], p["why_not"]))
    s.commit()
    s.close()


@pytest.fixture
def root(tmp_path, monkeypatch):
    monkeypatch.delenv("REALITY_AR_SIDE", raising=False)
    make_root(tmp_path)
    return tmp_path


def ar_docs(root, as_of=AS_OF, period=(None, None), named=None):
    notes: list[str] = []
    rows, _ = facts._ar(Ctx(root=root), ISIN, as_of, period, None, named,
                        words=("receivable",), notes=notes)
    return sorted(r["doc_id"] for r in rows), notes


def passages(root, terms=("wilful", "receivable"), **slots):
    base = {"isin": ISIN, "symbol": "ZZT"}
    base.update(slots)
    notes: list[str] = []
    out = evidence._store_passages(Ctx(root=root), base, list(terms), AS_OF, "ar", None,
                                   notes=notes)
    return out, notes


FY26 = ("2026-03-31", "2026-03-31")


def test_asked_year_reads_only_the_counting_report(root):
    assert ar_docs(root, period=FY26)[0] == [3]


def test_as_of_before_the_later_filing_reads_the_earlier_one(root):
    assert ar_docs(root, as_of="2026-07-15", period=FY26)[0] == [2]


def test_nothing_filed_by_as_of(root):
    docs, notes = ar_docs(root, as_of="2026-05-01", period=FY26)
    assert docs == [] and "no counting annual report for FY2026" in notes[0]


def test_no_year_takes_the_newest_counting_report_and_says_it(root):
    docs, notes = ar_docs(root)
    assert set(docs) == {3} and "FY2026" in notes[0]


def test_named_document_skips_extract_and_wrong_company(root):
    for day in ("2026-09-01", "2026-10-01"):
        assert ar_docs(root, named={"date": day, "doc_type": "ar"})[0] == []


def test_yes_no_fact_prints_topic_full_quote_page_doc_and_note_once(root, monkeypatch):
    monkeypatch.setattr(evidence, "_fts_passages", lambda *a, **k: [])
    monkeypatch.setattr(evidence, "_v3_covers", lambda *a, **k: False)
    con = sqlite3.connect(root / "ar_facts.db")
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                fact(3, 2026, "2026-08-01", "Wilful defaulter long disclosure",
                     value_raw="No", quote=LONG_QUOTE, page=225))
    con.commit()
    con.close()
    os.utime(root / "ar_side_v2.db")
    out = evidence.plan({"isin": ISIN, "symbol": "ZZT", "question": "ZZT wilful defaulter",
                         "needs": {"text": True}, "terms": ["wilful", "defaulter"]}, AS_OF, Ctx(root=root))
    assert out["ok"], out["detail"]
    for forbidden in ("NOT so", "denied", "affirmed"):
        assert forbidden.lower() not in out["detail"].lower()
    assert out["detail"].count(ar_check.TOPIC_NOTE) == 1
    assert "topic: Group declared wilful defaulter" in out["detail"]
    assert "doc 3" in out["detail"] and "p224" in out["detail"]
    long_row = next(r for r in out["rows"] if r["page"] == 225)
    assert long_row["quote"] == LONG_QUOTE
    assert long_row["doc_id"] == 3 and long_row["topic"] == "Wilful defaulter long disclosure"
    assert long_row["quote_has_negation"] is True
    assert all(r.get("quote_has_negation") is True for r in out["rows"] if "wilful" in (r.get("topic") or "").lower())


def test_yes_no_fact_without_quote_is_omitted_and_counted(root, monkeypatch):
    monkeypatch.setattr(evidence, "_fts_passages", lambda *a, **k: [])
    monkeypatch.setattr(evidence, "_v3_covers", lambda *a, **k: False)
    con = sqlite3.connect(root / "ar_facts.db")
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                fact(3, 2026, "2026-08-01", "Fraud reported", value_raw="Nil", quote="   ", page=19))
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                fact(3, 2026, "2026-08-01", "Fraud inquiry", value_raw="Not applicable", quote=None, page=20))
    con.commit()
    con.close()
    os.utime(root / "ar_side_v2.db")
    out = evidence.plan({"isin": ISIN, "symbol": "ZZT", "question": "ZZT fraud",
                         "needs": {"text": True}, "terms": ["fraud"]}, AS_OF, Ctx(root=root))
    assert not out["ok"]
    assert "2 yes/no fact(s) omitted (no quote)" in out["detail"]
    assert "Fraud reported" not in out["detail"]
    assert "Fraud inquiry" not in out["detail"]


@pytest.mark.parametrize("quote,expected", [
    ("The company has not defaulted", True),
    ("No material effect on profits", True),
    ("Balance as on March 31: Nil", True),
    ("None of the directors are disqualified", True),
    ("Neither subsidiary nor associate defaulted", True),
    ("The board never approved such a loan", True),
    ("Issued without recourse", True),
    ("Applicable except government companies", True),
    ("Other than routine trade credit", True),
    ("Exempt from cost audit requirements", True),
    ("Unquantified demand raised by authority", True),
    ("Non-performing assets rose marginally", True),
    ("The clause doesn't apply here", True),
    ("Interest coverage ratio is 4.5 times during the year", False),
])
def test_quote_has_negation_hint(quote, expected):
    assert ar_check.quote_has_negation(quote) is expected


@pytest.mark.parametrize("value,value_raw,expected", [
    (None, None, True),
    (None, "", True),
    (None, "null", True),
    (None, "Yes", True),
    (None, "No", True),
    (None, "Nil", True),
    (None, "Not applicable", True),
    (12.5, "12.5", False),
    (0.0, "Nil", True),
    (None, "BBB+", False),
])
def test_is_yes_no_fact(value, value_raw, expected):
    assert ar_check.is_yes_no_fact(value, value_raw) is expected


def test_every_report_quote_is_printed_with_its_topic(root, monkeypatch):
    """A quote cut short of its negation must still show its topic and full quote."""
    monkeypatch.setattr(evidence, "_fts_passages", lambda *a, **k: [])
    monkeypatch.setattr(evidence, "_v3_covers", lambda *a, **k: False)
    con = sqlite3.connect(root / "ar_facts.db")
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                fact(3, 2026, "2026-08-01", "No instance of audit trail tampering found",
                     quote="audit trail being tampered with", page=15))
    con.commit()
    con.close()
    os.utime(root / "ar_side_v2.db")
    out = evidence.plan({"isin": ISIN, "symbol": "ZZT", "question": "ZZT audit trail tampered",
                         "needs": {"text": True}, "terms": ["trail", "tampered"]}, AS_OF, Ctx(root=root))
    assert 'topic: No instance of audit trail tampering found | "audit trail being tampered with" (doc 3, p15)' in out["detail"]
    assert out["detail"].count(ar_check.TOPIC_NOTE) == 1
    assert out["rows"][0]["quote"] == "audit trail being tampered with"
    assert out["rows"][0]["topic"] == "No instance of audit trail tampering found"
    assert "quote_has_negation" not in out["rows"][0]


def test_side_database_missing_falls_back_with_unavailable_note(tmp_path, monkeypatch):
    monkeypatch.delenv("REALITY_AR_SIDE", raising=False)
    make_root(tmp_path, side=False)
    docs, notes = ar_docs(tmp_path, period=FY26)
    assert docs == [2, 3, 4, 5]
    assert "not available" in notes[0]
    assert "denied" not in notes[0].lower()


def test_stale_side_db_warns_and_still_serves(root):
    """Adding a row or making ar_facts newer never disables ISIN chains or company-year checks."""
    con = sqlite3.connect(root / "ar_facts.db")
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                fact(3, 2026, "2026-08-01", "Trade receivables", value=999.0, quote="Trade receivables 999"))
    con.commit()
    con.close()
    os.utime(root / "ar_side_v2.db", (1, 1))
    docs, notes = ar_docs(root, period=FY26)
    assert set(docs) == {3}
    assert any("older than ar_facts.db" in n for n in notes), notes
    out, pnotes = passages(root)
    assert {p["doc_id"] for p in out} == {3}
    assert any("older than ar_facts.db" in n for n in pnotes), pnotes


def test_side_db_does_not_open_ar_facts_or_require_polarity(root, monkeypatch):
    """A locked or unavailable ar_facts.db cannot switch off side_db."""
    orig = ar_check.connect_ro

    def guard(path, *args, **kwargs):
        assert "ar_facts" not in str(path), f"side_db must not open {path}"
        return orig(path, *args, **kwargs)

    monkeypatch.setattr(ar_check, "connect_ro", guard)
    notes: list[str] = []
    with ar_check.side_db(Ctx(root=root), notes=notes) as side:
        assert side is not None
        assert not ar_check._has_table(side, "polarity")


def test_side_path_uses_v2_and_env_override(tmp_path, monkeypatch):
    monkeypatch.delenv("REALITY_AR_SIDE", raising=False)
    assert ar_side.OUT.name == "ar_side_v2.db"
    custom = tmp_path / "custom_side.db"
    custom.write_bytes(b"")
    monkeypatch.setenv("REALITY_AR_SIDE", str(custom))
    assert ar_check._side_path(tmp_path) == custom


def test_named_doc_owned_by_another_company_is_skipped_with_reason(root):
    con = sqlite3.connect(root / "ar_facts.db")
    con.execute("INSERT INTO ar_facts VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                fact(71, 2026, "2026-10-15", "Trade receivables", value=888.0,
                     quote="Trade receivables 888 crore"))
    con.commit()
    con.close()
    s = sqlite3.connect(root / "ar_side_v2.db")
    s.execute("INSERT INTO document(doc_id,isin,fiscal_year,filed_at,kind) VALUES(?,?,?,?,?)",
              (71, "INE999B01099", 2026, "2026-10-15", "annual_report"))
    s.commit()
    s.close()
    os.utime(root / "ar_side_v2.db")
    docs, notes = ar_docs(root, named={"date": "2026-10-15", "doc_type": "ar"})
    assert docs == []
    assert any("71" in n and "wrong company" in n.lower() for n in notes), notes
    enotes: list[str] = []
    ev = evidence._ar_passages(Ctx(root=root), {"isin": ISIN, "symbol": "ZZT"}, ISIN,
                               ["receivable"], AS_OF, "2026-10-15", ("2026-10-12", "2026-10-18"), enotes)
    assert ev == []
    assert any("71" in n and "wrong company" in n.lower() for n in enotes), enotes


def test_skipped_wrong_company_and_extract_named_docs_say_why(root):
    docs, notes = ar_docs(root, named={"date": "2026-10-01", "doc_type": "ar"})
    assert docs == []
    assert any("5" in n and "wrong company" in n.lower() for n in notes), notes
    docs, notes = ar_docs(root, named={"date": "2026-09-01", "doc_type": "ar"})
    assert docs == []
    assert any("4" in n and "extract" in n.lower() for n in notes), notes


def test_rekeyed_isin_followed_both_ways(root):
    old_isin = "INE_AUTO_ZZT"
    s = sqlite3.connect(root / "ar_side_v2.db")
    s.execute("INSERT INTO isin_rekey VALUES(?, ?)", (old_isin, ISIN))
    legacy_isin = "INE000OLD001"
    s.execute("INSERT INTO isin_rekey VALUES(?, ?)", (legacy_isin, "INE000NEW001"))
    s.execute("INSERT INTO document(doc_id,isin,fiscal_year,filed_at,kind) VALUES(?,?,?,?,?)",
              (90, legacy_isin, 2025, "2025-07-10", "annual_report"))
    s.execute("INSERT INTO company_year(isin,fiscal_year,doc_id,counts,valid_from,valid_to,why_not) "
              "VALUES(?,?,?,?,?,?,?)", (legacy_isin, 2025, 90, 1, "2025-07-10", None, None))
    s.commit()
    with ar_check.side_db(Ctx(root=root)) as side:
        assert side is not None
        got_old = ar_check.counting(side, old_isin, AS_OF, [2026])
        assert got_old is not None and got_old[0] == [3]
        got_new = ar_check.counting(side, "INE000NEW001", AS_OF, [2025])
        assert got_new is not None and got_new[0] == [90]
        assert not ar_check.skipped(side, old_isin, 3)
        assert not ar_check.skipped(side, "INE000NEW001", 90)
    s.close()


def test_rekeyed_isin_via_equity_intelligence_log_when_side_has_no_rekey_table(root):
    old_isin = "INE_AUTO_ZZT2"
    eq = sqlite3.connect(root / "equity_intelligence.db")
    eq.execute("CREATE TABLE isin_rekey_log(old_isin TEXT, new_isin TEXT)")
    eq.execute("INSERT INTO isin_rekey_log VALUES(?, ?)", (old_isin, ISIN))
    eq.commit()
    eq.close()
    ctx = Ctx(root=root)
    with ar_check.side_db(ctx) as side:
        got = ar_check.counting(side, old_isin, AS_OF, [2026], ctx=ctx)
        assert got is not None and got[0] == [3]
        assert "matched through" in got[1]
        assert not ar_check.skipped(side, old_isin, 3, ctx=ctx)
    ctx.close()


def test_evidence_order_prefers_answer_sentence_over_bare_heading():
    passages_list = [
        {"doc_id": 10, "page": 277, "date": "2025-07-28", "doc_type": "ar",
         "label": "Auditor's remuneration", "quote": "Auditor's Remuneration"},
        {"doc_id": 10, "page": 158, "date": "2025-07-28", "doc_type": "ar",
         "label": "Opinion on financial statements",
         "quote": "on which we issued an unmodified audit opinion vide our report dated May 14, 2025"},
        {"doc_id": 10, "page": 208, "date": "2025-07-28", "doc_type": "ar",
         "label": "Audit fee", "quote": "Audit fee 45.00"},
    ]
    ranked = rerank.rank(
        passages_list,
        terms=["auditor", "qualified", "opinion"],
        metric_terms=("audit", "auditor", "opinion"),
        entity="ZZM",
        as_of=AS_OF,
    )
    assert ranked[0]["page"] == 158
    assert ranked[0]["features"]["metric_hits"] == 2
    assert ranked[1]["features"]["metric_hits"] <= 1


def test_rerank_does_not_double_count_overlapping_metric_terms():
    passages_list = [
        {"doc_id": 1, "page": 1, "date": "2025-07-01", "quote": "Cash flow from operations was strong"},
        {"doc_id": 1, "page": 2, "date": "2025-07-01", "quote": "Cash balance increased"},
    ]
    ranked = rerank.rank(passages_list, terms=["cash", "flow"], metric_terms=("cash flow", "cash", "flow"))
    by_page = {p["page"]: p for p in ranked}
    assert by_page[1]["features"]["metric_hits"] == 1
    assert by_page[2]["features"]["metric_hits"] == 1


@pytest.mark.parametrize("term,hit_quote,miss_quote", [
    ("r&d", "Company increased R&D spending by 12%", "Board discussed ar&d and r&dx"),
    ("debt-equity", "The debt-equity ratio fell to 0.4", "The mydebt-equity or debt-equityx label"),
    ("p/e", "Trading at a P/E of 18x", "Internal code xp/e and p/ex"),
    ("pe", "Stock trades at PE of 15", "Higher capex and open expense rose"),
    ("ev/ebitda", "Valued at EV/EBITDA of 9x", "Metric xev/ebitda and ev/ebitdax"),
    ("non-performing", "Gross non-performing assets declined", "Code xnon-performing asset"),
    ("roe", "Steady ROE of 18% this year", "The heroed and roes values"),
])
def test_rerank_boundary_terms_count_and_do_not_match_inside_words(term, hit_quote, miss_quote):
    assert rerank._distinct_metric_hits(hit_quote.lower(), [term]) == 1
    assert rerank._distinct_metric_hits(miss_quote.lower(), [term]) == 0


def test_rerank_r05_03_bm25_no_short_doc_floor():
    p_util = {"doc_id": 8517, "page": 51, "date": "2026-05-30",
              "quote": "58% Utilisation Achieved across Acquired Assets"}
    p_land = {"doc_id": 8517, "page": 298, "date": "2026-05-30",
              "quote": "acquired various parcels of land through acquisition of entities"}
    ranked = rerank.rank([p_land, p_util], terms=["acquired", "assets", "utilisation"],
                         metric_terms=("margin",))
    assert ranked[0]["page"] == 51


def test_unknown_only_year_says_unconfirmed_document_held(root):
    s = sqlite3.connect(root / "ar_side_v2.db")
    s.execute("INSERT INTO document(doc_id,isin,fiscal_year,filed_at,kind) VALUES(?,?,?,?,?)",
              (81, ISIN, 2020, "2020-08-15", "unknown"))
    s.execute("INSERT INTO company_year(isin,fiscal_year,doc_id,counts,valid_from,valid_to,why_not) "
              "VALUES(?,?,?,?,?,?,?)", (ISIN, 2020, 81, 0, None, None, "wrong kind: unknown"))
    s.commit()
    s.close()
    with ar_check.side_db(Ctx(root=root)) as side:
        docs, note = ar_check.counting(side, ISIN, AS_OF, [2020])
        assert docs == []
        assert "could not be confirmed as the annual report" in note
        assert "81" in note
        docs2, note2 = ar_check.counting(side, ISIN, "2020-08-01", [2020])
        assert docs2 == [] and "81" not in note2
