"""Unit tests for Gap 5: track_targets and nature filter on deck_ask."""

from __future__ import annotations

import json
import sqlite3
import zlib
from pathlib import Path

import pytest

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_targets_track as dt_track


def _z(text: str) -> bytes:
    return zlib.compress(text.encode("utf-8"))


def _make_store(tmp_path: Path, decks: list[dict], pages: list[dict], facts: list[dict], replaced: list[tuple] = ()) -> Path:
    tmp_path.mkdir(parents=True, exist_ok=True)
    db = tmp_path / "decks.db"
    con = sqlite3.connect(str(db))
    con.executescript(
        """
        CREATE TABLE deck (
            id INTEGER PRIMARY KEY,
            sha256 TEXT UNIQUE,
            isin TEXT,
            company_name TEXT,
            symbol TEXT,
            exchange TEXT,
            sector TEXT,
            known_at TEXT,
            quarter TEXT,
            quarter_source TEXT,
            quarter_certain TEXT,
            group_id TEXT,
            duplicate INTEGER DEFAULT 0,
            kind TEXT DEFAULT 'investor_presentation',
            title TEXT,
            fiscal_calendar TEXT DEFAULT 'mar',
            pages INTEGER,
            fact_lo INTEGER,
            fact_hi INTEGER,
            page_lo INTEGER,
            page_hi INTEGER
        );
        CREATE TABLE page (
            id INTEGER PRIMARY KEY,
            deck_id INTEGER,
            page INTEGER,
            source TEXT,
            read_id INTEGER,
            heading TEXT,
            slide_heading TEXT,
            check_note TEXT,
            text BLOB
        );
        CREATE TABLE fact (
            id INTEGER PRIMARY KEY,
            deck_id INTEGER,
            page INTEGER,
            read_id INTEGER,
            region TEXT,
            metric TEXT,
            amount TEXT,
            unit TEXT,
            currency TEXT,
            period TEXT,
            basis TEXT,
            entity TEXT,
            series TEXT,
            qualifiers TEXT,
            reader_status TEXT,
            uncertainty TEXT,
            evidence TEXT,
            other TEXT,
            check_result TEXT,
            doubt TEXT,
            not_a_fact TEXT,
            figure_seen TEXT,
            period_type TEXT,
            period_start TEXT,
            period_end TEXT,
            period_base TEXT,
            period_source TEXT,
            period_reason TEXT,
            ends_after_filing INTEGER,
            period_rule TEXT,
            period_status TEXT,
            basis_value TEXT,
            basis_source TEXT,
            basis_rule TEXT,
            basis_status TEXT,
            scope_value TEXT,
            scope_name TEXT,
            scope_source TEXT,
            scope_reason TEXT,
            scope_rule TEXT,
            scope_status TEXT,
            nature TEXT,
            nature_source TEXT,
            scale TEXT,
            scale_source TEXT,
            figure_kind TEXT,
            hint_period_type TEXT,
            hint_period_start TEXT,
            hint_period_end TEXT,
            hint_period_base TEXT,
            hint_period_rule TEXT,
            hint_basis TEXT,
            hint_basis_rule TEXT,
            hint_scale TEXT,
            hint_scope_value TEXT,
            hint_scope_name TEXT,
            hint_scope_rule TEXT
        );
        CREATE TABLE replaced_by (
            sha256 TEXT,
            new_sha256 TEXT,
            from_known_at TEXT,
            why TEXT,
            PRIMARY KEY (sha256, new_sha256)
        );
        CREATE VIRTUAL TABLE page_fts USING fts5(heading, text);
        CREATE VIRTUAL TABLE fact_fts USING fts5(metric, entity, qualifiers, evidence);
        CREATE VIEW presentation_fact_all AS
            SELECT
                f.id AS fact_id,
                d.sha256 AS deck_sha256,
                f.page AS page,
                'reader' AS read_source,
                f.metric AS metric,
                f.amount AS amount,
                f.unit AS unit,
                f.currency AS currency,
                f.period AS period,
                f.basis AS basis,
                f.period_type AS period_type,
                f.period_start AS period_start,
                f.period_end AS period_end,
                f.period_source AS period_source,
                f.period_reason AS period_reason,
                f.period_status AS period_status,
                f.basis_value AS basis_value,
                f.basis_source AS basis_source,
                f.basis_status AS basis_status,
                f.scope_value AS scope_value,
                f.scope_name AS scope_name,
                f.scope_reason AS scope_reason,
                f.nature AS nature,
                f.entity AS entity,
                f.series AS series,
                f.region AS region,
                f.qualifiers AS qualifiers,
                f.evidence AS evidence,
                f.reader_status AS reader_status,
                f.figure_seen AS figure_seen,
                f.uncertainty AS uncertainty,
                f.check_result AS check_result,
                f.figure_kind AS figure_kind,
                NULL AS measure_id
            FROM fact f
            JOIN deck d ON d.id = f.deck_id;
        """
    )
    for d in decks:
        con.execute(
            "INSERT INTO deck(id,sha256,isin,company_name,symbol,exchange,known_at,quarter,quarter_certain,title,pages) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                d["id"], d["sha256"], d.get("isin", "INE000A01011"),
                d.get("company_name", "Alpha Corp Limited"), d.get("symbol", "ALPHA"),
                d.get("exchange", "NSE"), d["known_at"], d.get("quarter", "Q1FY26"),
                d.get("quarter_certain", "yes"), d.get("title", "Investor Presentation"),
                d.get("pages", 2),
            ),
        )
    for p in pages:
        txt = p.get("text", "")
        con.execute(
            "INSERT INTO page(id,deck_id,page,source,heading,slide_heading,check_note,text) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (
                p["id"], p["deck_id"], p["page"], p.get("source", "reader"),
                p.get("heading", ""), p.get("slide_heading", p.get("heading", "")),
                p.get("check_note"), _z(txt),
            ),
        )
        con.execute("INSERT INTO page_fts(rowid,heading,text) VALUES (?,?,?)", (p["id"], p.get("heading", ""), txt))
    for f in facts:
        con.execute(
            "INSERT INTO fact(id,deck_id,page,metric,amount,unit,currency,period,entity,series,qualifiers,"
            "evidence,reader_status,figure_seen,uncertainty,period_type,period_end,period_source,"
            "basis_value,basis_source,scope_value,nature,not_a_fact) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                f["id"], f["deck_id"], f["page"], f.get("metric", ""), f.get("amount", ""),
                f.get("unit"), f.get("currency"), f.get("period"), f.get("entity"), f.get("series"),
                f.get("qualifiers"), f.get("evidence"), f.get("reader_status", "printed"),
                f.get("figure_seen", "text"), f.get("uncertainty", ""),
                f.get("period_type", "year"), f.get("period_end", "2026-03-31"),
                f.get("period_source", "row"), f.get("basis_value", "consolidated"),
                f.get("basis_source", "row"), f.get("scope_value", "company"),
                f.get("nature", "actual"), f.get("not_a_fact", ""),
            ),
        )
        con.execute(
            "INSERT INTO fact_fts(rowid,metric,entity,qualifiers,evidence) VALUES (?,?,?,?,?)",
            (f["id"], f.get("metric", ""), f.get("entity") or "", f.get("qualifiers") or "", f.get("evidence") or ""),
        )
    for old_sha, new_sha, from_at, ev in replaced:
        con.execute(
            "INSERT INTO replaced_by(sha256,new_sha256,from_known_at,why) VALUES (?,?,?,?)",
            (old_sha, new_sha, from_at, ev),
        )
    con.execute(
        "UPDATE deck SET "
        "page_lo = (SELECT MIN(id) FROM page WHERE page.deck_id = deck.id), "
        "page_hi = (SELECT MAX(id) FROM page WHERE page.deck_id = deck.id), "
        "fact_lo = (SELECT MIN(id) FROM fact WHERE fact.deck_id = deck.id), "
        "fact_hi = (SELECT MAX(id) FROM fact WHERE fact.deck_id = deck.id)"
    )
    con.commit()
    con.close()
    return db


SHA1 = "11111111" + "a" * 56
SHA2 = "22222222" + "b" * 56
SHA3 = "33333333" + "c" * 56
MISSING_ID = "nonexistent_identity.duckdb"


def _assert_no_asserted_dropped_missed(out: dict) -> None:
    status = str(out.get("tracking_status") or "").lower()
    msg = str(out.get("message") or "").lower()
    say = str(out.get("say") or "").lower()
    assert "dropped" not in status and "missed" not in status
    assert "dropped" not in msg and "missed" not in msg
    assert "does not prove the target was dropped or missed" in say


def test_pit_cutoff_and_clean_no_longer_mentioned(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 2},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 2},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines per quarter by Q4FY26"},
            {"id": 2, "deck_id": 1, "page": 2, "heading": "Financials", "text": "Revenue 100 Cr"},
            {"id": 3, "deck_id": 2, "page": 1, "heading": "Highlights", "text": "Revenue 120 Cr in Q2FY26"},
            {"id": 4, "deck_id": 2, "page": 2, "heading": "Outlook", "text": "Capex plan for FY27"},
        ],
        facts=[
            {"id": 1, "deck_id": 1, "page": 1, "metric": "Turbines output", "amount": "450", "unit": "turbines", "period": "Q4FY26", "nature": "guidance"},
            {"id": 2, "deck_id": 2, "page": 1, "metric": "Revenue", "amount": "120", "unit": "Cr", "period": "Q2FY26", "nature": "actual"},
            {"id": 3, "deck_id": 2, "page": 2, "metric": "Capex", "amount": "50", "unit": "Cr", "period": "FY27", "nature": "guidance"},
        ],
    )
    # Before deck 2 is filed: cannot tell
    early = da.track_targets("ALPHA", words="450 turbines Q4FY26", as_of="2025-08-15", db=db, identity_db=MISSING_ID)
    assert early["tracking_status"] == "cannot_tell_no_later_decks_held"
    assert early["later_decks_checked"] == []
    _assert_no_asserted_dropped_missed(early)

    # After deck 2 is filed and fully read: clean no_longer_mentioned
    late = da.track_targets("ALPHA", words="450 turbines Q4FY26", as_of="2025-12-01", db=db, identity_db=MISSING_ID)
    assert late["tracking_status"] == "no_longer_mentioned_in_later_read_decks"
    assert len(late["later_decks_checked"]) == 1
    lc = late["later_decks_checked"][0]
    assert lc["sha256"] == SHA2 and lc["date"] == "2025-11-10" and lc["period"] == "Q2FY26"
    assert lc["pages_read"] == 2 and lc["pages_total"] == 2 and lc["fully_read"] is True
    assert any(s["slide"] == 2 for s in lc["other_forward_slides"])
    _assert_no_asserted_dropped_missed(late)


@pytest.mark.parametrize("defect", ["unread_source", "refused_note", "refused_with_reader_src", "missing_page"])
def test_incomplete_coverage_blocks_no_longer_mentioned(tmp_path: Path, defect: str):
    p2_pages = [
        {"id": 3, "deck_id": 2, "page": 1, "heading": "Highlights", "text": "Revenue 120 Cr"},
    ]
    if defect == "unread_source":
        p2_pages.append({"id": 4, "deck_id": 2, "page": 2, "source": "small model", "heading": "Slide 2", "text": "unread"})
    elif defect == "refused_note":
        p2_pages.append({"id": 4, "deck_id": 2, "page": 2, "source": "small model", "check_note": "reader reply rejected: bad json", "heading": "Slide 2", "text": ""})
    elif defect == "refused_with_reader_src":
        p2_pages.append({"id": 4, "deck_id": 2, "page": 2, "source": "reader", "check_note": "reader reply rejected: mismatch", "heading": "Slide 2", "text": ""})
    # defect == "missing_page": only page 1 stored while deck.pages == 2

    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 2},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines by FY26"},
            *p2_pages,
        ],
        facts=[],
    )
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["tracking_status"] != "no_longer_mentioned_in_later_read_decks"
    lc = out["later_decks_checked"][0]
    assert lc["fully_read"] is False
    if defect == "unread_source":
        assert [s["slide"] for s in lc["unread_slides"]] == [2]
    elif defect in ("refused_note", "refused_with_reader_src"):
        assert [s["slide"] for s in lc["refused_slides"]] == [2]
        assert lc["pages_read"] == 1 and lc["pages_total"] == 2
    else:
        assert lc["missing_pages"] == [2]
        assert lc["pages_read"] == 1 and lc["pages_total"] == 2
    _assert_no_asserted_dropped_missed(out)


def test_replaced_by_supersession_respected_by_as_of(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 1},
            {"id": 3, "sha256": SHA3, "known_at": "2025-11-12T10:00:00", "quarter": "Q2FY26", "pages": 1},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines FY26"},
            # Old Q2 deck is unread
            {"id": 2, "deck_id": 2, "page": 1, "source": "small model", "heading": "Old Q2", "text": "Revenue 100"},
            # Revised Q2 deck supersedes old Q2 and is fully read
            {"id": 3, "deck_id": 3, "page": 1, "source": "reader", "heading": "Revised Q2", "text": "Revenue 105"},
        ],
        facts=[],
        replaced=[(SHA2, SHA3, "2025-11-12T10:00:00", "words+content")],
    )
    before_rev = da.track_targets("ALPHA", words="450 turbines FY26", as_of="2025-11-11", db=db, identity_db=MISSING_ID)
    assert before_rev["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert [x["sha256"] for x in before_rev["later_decks_checked"]] == [SHA2]

    after_rev = da.track_targets("ALPHA", words="450 turbines FY26", as_of="2025-11-15", db=db, identity_db=MISSING_ID)
    assert after_rev["tracking_status"] == "no_longer_mentioned_in_later_read_decks"
    assert [x["sha256"] for x in after_rev["later_decks_checked"]] == [SHA3]


def test_rewording_unit_spacing_spelling_and_stems(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 3},
            {"id": 2, "sha256": SHA2, "known_at": "2026-05-10T10:00:00", "quarter": "Q4FY26", "pages": 3},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "DC", "text": "1 GW renewable data center by 2030"},
            {"id": 2, "deck_id": 1, "page": 2, "heading": "Rail", "text": "~120 coaches FY26"},
            {"id": 3, "deck_id": 1, "page": 3, "heading": "IT", "text": "Digitization complete by 2027 for B2B"},
            {"id": 4, "deck_id": 2, "page": 1, "heading": "DC", "text": "Committed to 2GW sustainable data centre by 2030"},
            {"id": 5, "deck_id": 2, "page": 2, "heading": "Rail", "text": "Delivered 64 coach dispatches; 200 in FY27"},
            {"id": 6, "deck_id": 2, "page": 3, "heading": "IT", "text": "Digitisation & Beyond for B2B platform"},
        ],
        facts=[],
    )
    r1 = da.track_targets("ALPHA", words="1 GW data center renewable by 2030", db=db, identity_db=MISSING_ID)
    assert r1["tracking_status"] == "possible_rewording_or_update"
    assert r1["later_decks_checked"][0]["related_mentions"][0]["slide"] == 1

    r2 = da.track_targets("ALPHA", words="~120 coaches FY26", db=db, identity_db=MISSING_ID)
    assert r2["tracking_status"] == "possible_rewording_or_update"
    assert r2["later_decks_checked"][0]["related_mentions"][0]["slide"] == 2

    r3 = da.track_targets("ALPHA", words="Digitization complete by 2027 B2B", db=db, identity_db=MISSING_ID)
    assert r3["tracking_status"] == "possible_rewording_or_update"
    assert "b2b" in r3["topic_tokens"]
    assert r3["later_decks_checked"][0]["related_mentions"][0]["slide"] == 3

    # Compact unit spacing matches directly when all tokens agree
    r4 = da.track_targets("ALPHA", words="2 GW sustainable data center 2030", db=db, identity_db=MISSING_ID)
    assert r4["tracking_status"] == "cannot_tell_no_later_decks_held"
    assert r4["earliest_match"]["sha256"] == SHA2


def test_inventory_mode_and_nature_filter(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 2},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 2},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Actuals", "text": "Revenue 100 Cr actual"},
            {"id": 2, "deck_id": 1, "page": 2, "heading": "Guidance", "text": "Revenue target 150 Cr FY27"},
            {"id": 3, "deck_id": 2, "page": 1, "heading": "Actuals", "text": "Revenue 110 Cr actual"},
            {"id": 4, "deck_id": 2, "page": 2, "heading": "Market", "text": "Industry market projection 500 Cr"},
        ],
        facts=[
            {"id": 1, "deck_id": 1, "page": 1, "metric": "Revenue", "amount": "100", "unit": "Cr", "period": "Q1FY26", "nature": "actual"},
            {"id": 2, "deck_id": 1, "page": 2, "metric": "Revenue", "amount": "150", "unit": "Cr", "period": "FY27", "nature": "guidance"},
            {"id": 3, "deck_id": 1, "page": 2, "metric": "Noise", "amount": "1", "unit": "Cr", "period": "FY27", "nature": "guidance", "not_a_fact": "header"},
            {"id": 4, "deck_id": 2, "page": 1, "metric": "Revenue", "amount": "110", "unit": "Cr", "period": "Q2FY26", "nature": "actual"},
            {"id": 5, "deck_id": 2, "page": 2, "metric": "Industry size", "amount": "500", "unit": "Cr", "period": "FY30", "nature": "projection"},
        ],
    )
    # Inventory mode chronological order
    inv = da.dispatch("track_targets", {"company": "ALPHA", "db": str(db), "identity_db": MISSING_ID})
    assert inv["tracking_status"] == "inventory"
    assert [p["sha256"] for p in inv["presentations"]] == [SHA1, SHA2]
    assert inv["presentations"][0]["guidance_facts_total"] == 1
    assert inv["presentations"][1]["guidance_facts_total"] == 1
    assert inv["presentations"][1]["guidance_facts"][0]["nature"] == "projection"

    # nature filter on search_slides (single, list, invalid, None)
    s_all = da.search_slides("ALPHA", ["Revenue"], db=db, identity_db=MISSING_ID)
    assert s_all["hits_total"] == 3
    s_guid = da.dispatch("search_slides", {"company": "ALPHA", "words": ["Revenue"], "nature": "guidance", "db": str(db), "identity_db": MISSING_ID})
    assert s_guid["found"] is True and s_guid["hits_total"] == 1 and s_guid["hits"][0]["slide"] == 2
    assert s_guid["nature_filter"] == ["guidance"]
    s_list = da.search_slides("ALPHA", ["Revenue", "Industry"], nature=["guidance", "projection"], db=db, identity_db=MISSING_ID)
    assert s_list["hits_total"] == 2
    s_none = da.search_slides("ALPHA", ["Revenue"], nature="adjusted", db=db, identity_db=MISSING_ID)
    assert s_none["found"] is False
    assert any(x.get("another_nature") for x in s_none.get("nearest_other", []))

    # nature filter on read_slides
    r_all = da.read_slides(SHA1, [1, 2], db=db, identity_db=MISSING_ID)
    assert len(r_all["slides"]) == 2
    r_guid = da.dispatch("read_slides", {"sha256": SHA1, "slides": [1, 2], "nature": "guidance", "db": str(db), "identity_db": MISSING_ID})
    assert [s["slide"] for s in r_guid["slides"]] == [2]
    assert r_guid["nature_filter"] == ["guidance"]
    r_adj = da.read_slides(SHA1, [1], nature="adjusted", db=db, identity_db=MISSING_ID)
    assert r_adj["found"] is False and r_adj["nearest"][0]["another_nature"] == "actual"

    with pytest.raises(ValueError, match="nature must be one of"):
        da.search_slides("ALPHA", ["Revenue"], nature="forecast", db=db, identity_db=MISSING_ID)
    with pytest.raises(ValueError, match="nature must be one of"):
        da.read_slides(SHA1, [1], nature=["guidance", "bogus"], db=db, identity_db=MISSING_ID)


def test_errors_pagination_and_size_bound(tmp_path: Path):
    decks = [
        {"id": i + 1, "sha256": f"{i + 1:08d}" + "d" * 56, "known_at": f"2025-0{i + 1}-10T10:00:00", "quarter": f"Q{(i % 4) + 1}FY26", "pages": 2}
        for i in range(6)
    ]
    pages = []
    facts = []
    pid = 1
    fid = 1
    long_txt = "Target guidance outlook roadmap " * 60
    for d in decks:
        for pno in (1, 2):
            pages.append({"id": pid, "deck_id": d["id"], "page": pno, "heading": f"Slide {pno} " + "X" * 60, "text": long_txt})
            facts.append({"id": fid, "deck_id": d["id"], "page": pno, "metric": f"Metric {fid}", "amount": str(fid * 10), "unit": "Cr", "period": "FY27", "nature": "guidance"})
            pid += 1
            fid += 1
    db = _make_store(tmp_path, decks=decks, pages=pages, facts=facts)

    assert "track_targets" in da.TOOLS
    unk = da.track_targets("NOSUCHCO", db=db, identity_db=MISSING_ID)
    assert unk["found"] is False
    _assert_no_asserted_dropped_missed(unk)

    no_match = da.track_targets("ALPHA", words="quantum blockchain reactor", db=db, identity_db=MISSING_ID)
    assert no_match["tracking_status"] == "no_earlier_match"

    p1 = da.track_targets("ALPHA", limit=2, offset=0, db=db, identity_db=MISSING_ID)
    p2 = da.track_targets("ALPHA", limit=2, offset=2, db=db, identity_db=MISSING_ID)
    assert p1["presentations_total"] == 6 and p1["presentations_shown"] == 2
    assert p1["presentations_truncated"]["next_offset"] == 2
    assert p1["presentations"][0]["sha256"] != p2["presentations"][0]["sha256"]
    assert len(json.dumps(p1, ensure_ascii=False, separators=(",", ":"))) <= da.MAX_CHARS

    # Oversized inventory still respects MAX_CHARS
    big = da.track_targets("ALPHA", limit=6, offset=0, db=db, identity_db=MISSING_ID)
    assert len(json.dumps(big, ensure_ascii=False, separators=(",", ":"))) <= da.MAX_CHARS

    with pytest.raises(ValueError, match="no searchable text"):
        da.track_targets("ALPHA", words=["OR", "*"], db=db, identity_db=MISSING_ID)

    # CLI validation returns exit code 2 for bad nature
    assert da.main(["search_slides", json.dumps({"company": "ALPHA", "words": ["Revenue"], "nature": "invalid", "db": str(db)})]) == 2


@pytest.mark.parametrize("pages_meta", [None, 0, -2, "unknown"])
def test_unknown_deck_pages_fails_closed(tmp_path: Path, pages_meta):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": pages_meta},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines by FY26"},
            {"id": 2, "deck_id": 2, "page": 1, "heading": "Highlights", "text": "Revenue 120 Cr"},
            {"id": 3, "deck_id": 2, "page": 2, "heading": "Outlook", "text": "Ordinary slide text"},
        ],
        facts=[],
    )
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["later_decks_checked"][0]["fully_read"] is False
    assert out["later_decks_checked"][0]["pages_total"] == 0
    assert out["later_decks_checked"][0]["pages_total_known"] is False
    _assert_no_asserted_dropped_missed(out)


def test_missing_pages_column_fails_closed(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 1},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines by FY26"},
            {"id": 2, "deck_id": 2, "page": 1, "heading": "Highlights", "text": "Revenue 120 Cr"},
        ],
        facts=[],
    )
    con = sqlite3.connect(str(db))
    con.execute("ALTER TABLE deck DROP COLUMN pages")
    con.commit()
    con.close()
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["later_decks_checked"][0]["fully_read"] is False


def test_extra_page_beyond_declared_pages_fails_closed(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 1},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines by FY26"},
            {"id": 2, "deck_id": 2, "page": 1, "heading": "Highlights", "text": "Revenue 120 Cr"},
            {"id": 3, "deck_id": 2, "page": 2, "heading": "Appendix", "text": "Extra row beyond pages=1"},
        ],
        facts=[],
    )
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["later_decks_checked"][0]["fully_read"] is False
    assert out["later_decks_checked"][0]["extra_pages"] == [2]


def test_empty_topic_tokens_blocks_clean_absence(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 1},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Target", "text": "Target $1 billion by FY27"},
            {"id": 2, "deck_id": 2, "page": 1, "heading": "Outlook", "text": "Birla Pivot ARR crosses Rs 8,500 Cr"},
        ],
        facts=[
            {"id": 1, "deck_id": 2, "page": 1, "metric": "ARR", "amount": "8,500", "unit": "Cr", "period": "Q2FY26", "nature": "guidance"},
        ],
    )
    out = da.track_targets("ALPHA", words="$1 billion by FY27", db=db, identity_db=MISSING_ID)
    assert out["topic_tokens"] == []
    assert out["tracking_status"] == "cannot_verify_no_topic_tokens"
    assert out["tracking_status"] != "no_longer_mentioned_in_later_read_decks"
    assert out["no_topic_tokens_warning"] is True
    assert out["later_decks_checked"][0]["other_forward_slides"][0]["slide"] == 1
    _assert_no_asserted_dropped_missed(out)

    # Incomplete coverage still takes precedence over empty topic tokens
    db_inc = _make_store(
        tmp_path / "inc",
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-11-10T10:00:00", "quarter": "Q2FY26", "pages": 2},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Target", "text": "Target $1 billion by FY27"},
            {"id": 2, "deck_id": 2, "page": 1, "heading": "Outlook", "text": "Other slide"},
        ],
        facts=[],
    )
    out_inc = da.track_targets("ALPHA", words="$1 billion by FY27", db=db_inc, identity_db=MISSING_ID)
    assert out_inc["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"


def test_unstored_newer_revision_blocks_clean_absence(tmp_path: Path):
    unstored = "99999999" + "e" * 56
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-01-02T10:00:00", "quarter": "Q3FY25", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-01-03T10:00:00", "quarter": "Q3FY25", "pages": 1},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines FY26"},
            {"id": 2, "deck_id": 2, "page": 1, "heading": "Highlights", "text": "Revenue 120 Cr"},
        ],
        facts=[],
        replaced=[(SHA2, unstored, "2025-01-05T10:00:00", "words+content")],
    )
    out = da.track_targets("ALPHA", words="450 turbines FY26", as_of="2025-01-10", db=db, identity_db=MISSING_ID)
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["later_decks_checked"][0]["newer_revision_unread"] is True
    assert out["later_decks_checked"][0]["replaced_by"] == unstored
    assert unstored in out["message"]
    assert SHA2 in out["message"] or SHA2[:8] in out["message"]
    assert out["incomplete_later_decks"][0]["newer_revision_unread"] is True
    assert out["incomplete_later_decks"][0]["replaced_by"] == unstored
    _assert_no_asserted_dropped_missed(out)


def test_oversized_99_and_220_later_decks_preserve_shas_say_and_bound(tmp_path: Path):
    decks = [
        {"id": 1, "sha256": "00000000" + "f" * 56, "known_at": "2023-12-01T10:00:00", "quarter": "Q3FY24", "pages": 1}
    ]
    pages = [{"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines FY26"}]
    for i in range(1, 100):
        sha = f"{i:08x}" + "a" * 56
        mo = ((i - 1) % 12) + 1
        yr = 2024 + ((i - 1) // 12)
        dy = ((i - 1) % 28) + 1
        decks.append({"id": i + 1, "sha256": sha, "known_at": f"{yr:04d}-{mo:02d}-{dy:02d}T10:00:00", "quarter": "Q1FY25", "pages": 1})
        pages.append({"id": i + 1, "deck_id": i + 1, "page": 1, "heading": f"H{i}", "text": f"Ordinary update {i}"})
    db = _make_store(tmp_path, decks=decks, pages=pages, facts=[])
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    raw = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    assert len(raw) <= da.MAX_CHARS
    assert out["say"] == dt_track.SAY_CAUTION
    assert "…" not in out["say"]
    assert "…" not in out["earliest_match"]["sha256"]
    assert len(out["earliest_match"]["sha256"]) == 64
    for d in out["later_decks_checked"]:
        assert len(d["sha256"]) == 64 and "…" not in d["sha256"]
    if out["tracking_status"] == "no_longer_mentioned_in_later_read_decks":
        assert len(out["later_decks_checked"]) == 99
    else:
        assert out["tracking_status"] == "incomplete_history_truncated_narrow_dates"
    _assert_no_asserted_dropped_missed(out)

    # 220 decks definitely exceeds MAX_CHARS even with minimal refs -> must withhold clean absence
    for i in range(100, 221):
        sha = f"{i:08x}" + "a" * 56
        mo = ((i - 1) % 12) + 1
        yr = 2024 + ((i - 1) // 12)
        dy = ((i - 1) % 28) + 1
        decks.append({"id": i + 1, "sha256": sha, "known_at": f"{yr:04d}-{mo:02d}-{dy:02d}T10:00:00", "quarter": "Q1FY25", "pages": 1})
        pages.append({"id": i + 1, "deck_id": i + 1, "page": 1, "heading": f"H{i}", "text": f"Ordinary update {i}"})
    db2 = _make_store(tmp_path / "huge", decks=decks, pages=pages, facts=[])
    out2 = da.track_targets("ALPHA", words="450 turbines FY26", db=db2, identity_db=MISSING_ID)
    raw2 = json.dumps(out2, ensure_ascii=False, separators=(",", ":"))
    assert len(raw2) <= da.MAX_CHARS
    assert out2["tracking_status"] == "incomplete_history_truncated_narrow_dates"
    assert out2["tracking_status"] != "no_longer_mentioned_in_later_read_decks"
    assert out2["say"] == dt_track.SAY_CAUTION
    assert out2["later_decks_total"] == 220
    assert out2["later_decks_shown"] == len(out2["later_decks_checked"]) < 220
    assert "later_decks_truncated" in out2
    for d in out2["later_decks_checked"]:
        assert len(d["sha256"]) == 64 and "…" not in d["sha256"]
    _assert_no_asserted_dropped_missed(out2)


def test_nearest_message_omits_another_nature_when_nature_none(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[{"id": 1, "sha256": SHA1, "known_at": "2025-08-10T10:00:00", "quarter": "Q1FY26", "pages": 1}],
        pages=[{"id": 1, "deck_id": 1, "page": 1, "heading": "Actuals", "text": "Revenue 100 Cr standalone"}],
        facts=[
            {"id": 1, "deck_id": 1, "page": 1, "metric": "Revenue", "amount": "100", "unit": "Cr",
             "period": "Q1FY26", "basis_value": "standalone", "nature": "actual"},
        ],
    )
    ss = da.search_slides("ALPHA", ["Revenue"], basis="consolidated", db=db, identity_db=MISSING_ID)
    assert ss["found"] is False
    assert "another_nature" not in ss["message"]
    assert "another_basis" in ss["message"]

    rd = da.read_slides(SHA1, [1], basis="consolidated", db=db, identity_db=MISSING_ID)
    assert rd["found"] is False
    assert "another_nature" not in rd["message"]
    assert "another_basis" in rd["message"]


def test_duplicate_page_rows_fail_closed(tmp_path: Path):
    db = _make_store(
        tmp_path,
        decks=[
            {"id": 1, "sha256": SHA1, "known_at": "2025-01-01T10:00:00", "quarter": "Q3FY25", "pages": 1},
            {"id": 2, "sha256": SHA2, "known_at": "2025-01-02T10:00:00", "quarter": "Q3FY25", "pages": 1},
        ],
        pages=[
            {"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines FY26"},
            {"id": 2, "deck_id": 2, "page": 1, "source": "reader", "heading": "Revenue", "text": "Revenue 100"},
            {"id": 3, "deck_id": 2, "page": 1, "source": "small model", "heading": "Revenue", "text": "Unread dup"},
        ],
        facts=[],
    )
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["tracking_status"] != "no_longer_mentioned_in_later_read_decks"
    lc = out["later_decks_checked"][0]
    assert lc["fully_read"] is False
    assert lc["duplicate_pages"] == [1]
    assert [s["slide"] for s in lc["unread_slides"]] == [1]
    assert lc["pages_read"] == 0
    _assert_no_asserted_dropped_missed(out)


@pytest.mark.parametrize("n_later", [99, 220])
def test_oversized_all_unread_later_decks_bounded(tmp_path: Path, n_later: int):
    decks = [
        {"id": 1, "sha256": "00000000" + "f" * 56, "known_at": "2023-12-01T10:00:00", "quarter": "Q3FY24", "pages": 1}
    ]
    pages = [{"id": 1, "deck_id": 1, "page": 1, "heading": "Targets", "text": "Target 450 turbines FY26"}]
    for i in range(1, n_later + 1):
        sha = f"{i:08x}" + "b" * 56
        mo = ((i - 1) % 12) + 1
        yr = 2024 + ((i - 1) // 12)
        dy = ((i - 1) % 28) + 1
        decks.append({"id": i + 1, "sha256": sha, "known_at": f"{yr:04d}-{mo:02d}-{dy:02d}T10:00:00", "quarter": "Q1FY25", "pages": 1})
        pages.append({"id": i + 1, "deck_id": i + 1, "page": 1, "source": "small model", "heading": f"H{i}", "text": "Revenue"})
    db = _make_store(tmp_path / f"u{n_later}", decks=decks, pages=pages, facts=[])
    out = da.track_targets("ALPHA", words="450 turbines FY26", db=db, identity_db=MISSING_ID)
    raw = json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    assert len(raw) <= da.MAX_CHARS
    assert out["tracking_status"] == "not_mentioned_in_read_slides_incomplete_coverage"
    assert out["say"] == dt_track.SAY_CAUTION
    assert "…" not in out["say"]
    assert out["later_decks_total"] == n_later
    assert out["later_decks_shown"] == len(out["later_decks_checked"])
    assert out["incomplete_later_decks_total"] == n_later
    assert out["incomplete_later_decks_shown"] == len(out["incomplete_later_decks"])
    if out["later_decks_shown"] < n_later:
        assert "later_decks_truncated" in out and out["later_decks_truncated"]["remaining"] == n_later - out["later_decks_shown"]
    if out["incomplete_later_decks_shown"] < n_later:
        assert "incomplete_later_decks_truncated" in out
        assert out["incomplete_later_decks_truncated"]["remaining"] == n_later - out["incomplete_later_decks_shown"]
    for d in out["later_decks_checked"] + out["incomplete_later_decks"]:
        assert len(d["sha256"]) == 64 and "…" not in d["sha256"]
    _assert_no_asserted_dropped_missed(out)


