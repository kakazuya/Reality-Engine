"""Regression tests for the four lead-rule review findings (deck-leads-fix)."""

from __future__ import annotations

import sqlite3
import zlib
from pathlib import Path

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from reality_engine.scripts import deck_labels as labels
from reality_engine.scripts import deck_store as ds
from reality_engine.scripts import deck_targets_track as dt_track

NOT_OWN = labels.FOREIGN_PERIOD_REASON


def _z(text: str) -> bytes:
    return zlib.compress(text.encode("utf-8"))


def _new_db(tmp_path: Path, name: str = "decks.db") -> tuple[Path, sqlite3.Connection]:
    path = tmp_path / name
    con = sqlite3.connect(str(path))
    con.executescript(ds.SCHEMA)
    con.executescript(ds.INDEXES)
    return path, con


def _add_deck(
    con: sqlite3.Connection,
    sha: str,
    *,
    isin: str,
    symbol: str,
    company: str,
    known_at: str = "2026-06-01T10:00:00",
    quarter: str = "Q4FY26",
    quarter_certain: str = "yes",
    fiscal_calendar: str = "mar",
    title: str = "Investor Presentation",
    pages: int = 1,
) -> int:
    return con.execute(
        "INSERT INTO deck(sha256,isin,company_name,symbol,known_at,quarter,quarter_certain,"
        "fiscal_calendar,title,pages) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (sha, isin, company, symbol, known_at, quarter, quarter_certain, fiscal_calendar, title, pages),
    ).lastrowid


def _add_page(con: sqlite3.Connection, deck_id: int, page: int, heading: str, text: str) -> int:
    pid = con.execute(
        "INSERT INTO page(deck_id,page,source,heading,slide_heading,text) VALUES(?,?,?,?,?,?)",
        (deck_id, page, "reader", heading, heading, _z(text)),
    ).lastrowid
    con.execute("INSERT INTO page_fts(rowid,body) VALUES(?,?)", (pid, heading + " " + text))
    con.execute(
        "UPDATE deck SET page_lo=COALESCE(MIN(page_lo,?),?), page_hi=COALESCE(MAX(page_hi,?),?) WHERE id=?",
        (pid, pid, pid, pid, deck_id),
    )
    return pid


def _add_fact(con: sqlite3.Connection, deck_id: int, page: int, **kw) -> int:
    cols = {
        "deck_id": deck_id,
        "page": page,
        "metric": "Revenue",
        "amount": "100",
        "unit": "Cr",
        "currency": "INR",
        "period": "FY26",
        "reader_status": "printed",
        "figure_seen": "text",
        "uncertainty": "",
        "period_type": None,
        "period_end": "2026-03-31",
        "period_source": "title",
        "period_reason": None,
        "period_status": "settled",
        "basis_value": "consolidated",
        "basis_status": "settled",
        "scope_value": "company",
        "scope_status": "settled",
        "nature": "actual",
        "hint_period_end": None,
        "hint_period_type": None,
        "hint_period_rule": None,
    }
    cols.update(kw)
    names = list(cols.keys())
    marks = ",".join("?" * len(names))
    fid = con.execute(
        f"INSERT INTO fact({','.join(names)}) VALUES({marks})",
        [cols[n] for n in names],
    ).lastrowid
    con.execute(
        "UPDATE deck SET fact_lo=COALESCE(MIN(fact_lo,?),?), fact_hi=COALESCE(MAX(fact_hi,?),?) WHERE id=?",
        (fid, fid, fid, fid, deck_id),
    )
    return fid


def test_finding1_wrong_length_rejected_and_unknown_marked(tmp_path):
    fy26 = st.period_spec("FY26", 3)
    q4fy26 = st.period_spec("Q4FY26", 3)
    h1fy26 = st.period_spec("H1FY26", 3)
    m9fy26 = st.period_spec("9MFY26", 3)
    mar26 = st.period_spec("Mar 2026", 3)
    exact = st.period_spec("2026-03-31", 3)

    base = {
        "period_end": "2026-03-31",
        "period_type": None,
        "period_reason": NOT_OWN,
        "period_status": "settled",
    }

    # Month vs year/quarter
    f_mar = {**base, "period": "Mar 2026"}
    assert not st.unproven_label_lead(f_mar, fy26, 3)
    assert not st.unproven_label_lead(f_mar, q4fy26, 3)
    assert st.unproven_label_lead(f_mar, mar26, 3)
    assert st.unproven_label_lead(f_mar, exact, 3)

    # Year and quarter rejected for month
    f_fy = {**base, "period": "FY26"}
    f_q4 = {**base, "period": "Q4 FY26"}
    assert not st.unproven_label_lead(f_fy, mar26, 3)
    assert not st.unproven_label_lead(f_q4, mar26, 3)

    # Explicit durations and parenthetical qualifiers
    f_3m = {**base, "period": "3 months ended March 31, 2026"}
    assert not st.unproven_label_lead(f_3m, fy26, 3)
    assert not st.unproven_label_lead(f_3m, mar26, 3)
    assert st.unproven_label_lead(f_3m, q4fy26, 3)
    assert st.unproven_label_lead(f_3m, exact, 3)

    f_paren = {**base, "period": "Q4FY26 (Consolidated)"}
    assert not st.unproven_label_lead(f_paren, fy26, 3)
    assert not st.unproven_label_lead(f_paren, mar26, 3)
    assert st.unproven_label_lead(f_paren, q4fy26, 3)
    assert st.unproven_label_lead(f_paren, exact, 3)

    f_6m = {**base, "period": "6 months ended Sep 30, 2025", "period_end": "2025-09-30"}
    assert not st.unproven_label_lead(f_6m, st.period_spec("Q2FY26", 3), 3)
    assert st.unproven_label_lead(f_6m, h1fy26, 3)

    f_9m = {**base, "period": "9 months ended Dec 31, 2025", "period_end": "2025-12-31"}
    assert not st.unproven_label_lead(f_9m, st.period_spec("Q3FY26", 3), 3)
    assert st.unproven_label_lead(f_9m, m9fy26, 3)

    f_12m = {**base, "period": "12 months ended March 31, 2026"}
    assert not st.unproven_label_lead(f_12m, q4fy26, 3)
    assert not st.unproven_label_lead(f_12m, mar26, 3)
    assert st.unproven_label_lead(f_12m, fy26, 3)

    # Unreadable length stays a lead, explicitly flagged as unknown
    for raw in ("FY26 vs FY25", "Results period", ""):
        f_unk = {**base, "period": raw}
        assert st.unproven_label_lead(f_unk, fy26, 3), raw
        hints = st.matching_hints(f_unk, fy26, None, None, 3)
        assert hints.get("period_rule") == "not_own_label", raw
        assert hints.get("period_length_unknown") is True, raw

    # End-to-end search_slides & read_slides for Mar 2026
    db, con = _new_db(tmp_path)
    sha = "a" * 64
    did = _add_deck(con, sha, isin="INE900A01001", symbol="ZZMRGW", company="Marigold Widgets Ltd")
    _add_page(con, did, 1, "Marigold Results", "Revenue 101 FY26, 102 Q4 FY26, 103 Mar 2026, 104 unknown period.")
    _add_fact(con, did, 1, metric="Revenue FY", amount="101", period="FY26", period_reason=NOT_OWN)
    _add_fact(con, did, 1, metric="Revenue Q4", amount="102", period="Q4 FY26", period_reason=NOT_OWN)
    _add_fact(con, did, 1, metric="Revenue Mar", amount="103", period="Mar 2026", period_reason=NOT_OWN)
    _add_fact(con, did, 1, metric="Revenue Unk", amount="104", period="period note", period_reason=NOT_OWN)
    con.commit()
    con.close()

    ss = da.search_slides("ZZMRGW", ["revenue"], period="Mar 2026", limit=10, db=db)
    assert ss["found"] is False
    ss_amts = {u["amount"]: u for u in ss.get("unconfirmed", [])}
    assert set(ss_amts) == {"103", "104"}, ss_amts
    assert ss_amts["104"]["hints"].get("period_length_unknown") is True
    assert "length" in str(ss_amts["104"].get("period_note") or "").lower()
    assert not ss_amts["103"]["hints"].get("period_length_unknown")

    rd = da.read_slides(sha, [1], period="Mar 2026", db=db)
    assert rd["found"] is False
    rd_amts = {u["amount"]: u for u in rd.get("unconfirmed", [])}
    assert set(rd_amts) == {"103", "104"}, rd_amts
    assert rd_amts["104"]["hints"].get("period_length_unknown") is True


def test_finding2_not_own_label_vetoed_before_period_conflict_and_conflicting_end_no_lead(tmp_path):
    db, con = _new_db(tmp_path)
    sha = "b" * 64
    did = _add_deck(
        con,
        sha,
        isin="INE900B01002",
        symbol="ZZBYNC",
        company="Banyan Calendars Ltd",
        quarter="Q1CY26",
        fiscal_calendar="dec",
        known_at="2027-02-15T10:00:00",
    )
    _add_page(con, did, 1, "Banyan Annual Update", "Revenue 555 FY26; Revenue 666 Q4; Revenue 777 unset.")
    _add_fact(
        con,
        did,
        1,
        metric="Revenue",
        amount="555",
        period="FY26",
        period_end="2026-03-31",
        period_type=None,
        period_status="settled",
        period_reason=NOT_OWN,
    )
    _add_fact(
        con,
        did,
        1,
        metric="Revenue Qtr",
        amount="666",
        period="Quarter ended December 31, 2025",
        period_end="2026-03-31",
        period_type=None,
        period_status="settled",
        period_reason=NOT_OWN,
    )
    _add_fact(
        con,
        did,
        1,
        metric="Revenue Unsettled",
        amount="777",
        period="FY26",
        period_end="2026-12-31",
        period_type=None,
        period_status="unsettled",
        period_reason=NOT_OWN,
    )
    con.commit()

    fy26_dec = st.period_spec("FY26", 12)
    mar31 = st.period_spec("2026-03-31", 12)
    q4_mar = st.period_spec("Q4FY26", 3)

    f_conflict = {
        "period": "FY26",
        "period_end": "2026-03-31",
        "period_type": None,
        "period_status": "settled",
        "period_reason": NOT_OWN,
    }
    assert not st.fact_matches_period(f_conflict, fy26_dec, 12)
    assert not st.unproven_label_lead(f_conflict, fy26_dec, 12)
    assert not st.unproven_label_lead(f_conflict, mar31, 12)

    f_mismatch = {
        "period": "Q4FY26 (Consolidated)",
        "period_end": "2025-12-31",
        "period_type": None,
        "period_status": "settled",
        "period_reason": NOT_OWN,
    }
    assert not st.unproven_label_lead(f_mismatch, st.period_spec("2025-12-31", 3), 3)
    assert not st.unproven_label_lead(f_mismatch, q4_mar, 3)

    strong, weak = set(), set()
    assert not st.has_period(con, sha, fy26_dec, 12, strong, weak)
    assert not strong and not weak
    con.close()

    ss = da.search_slides("ZZBYNC", ["revenue"], period="FY26", db=db)
    assert ss["found"] is False, ss
    assert not ss.get("hits"), ss
    assert not ss.get("unconfirmed"), ss

    rd = da.read_slides(sha, [1], period="FY26", db=db)
    assert rd["found"] is False, rd
    assert not rd.get("slides"), rd
    assert not rd.get("unconfirmed"), rd

    ls = da.list_slides("ZZBYNC", period="FY26", db=db)
    assert ls["found"] is False, ls

    # Unfiltered read warns clearly on the conflicting NOT_OWN_LABEL row
    rd_all = da.read_slides(sha, [1], db=db)
    by_amt = {f["amount"]: f for f in rd_all["slides"][0]["facts"]}
    assert by_amt["555"]["period"] == "FY26 (not confirmed)"
    assert by_amt["555"]["period_len"] == "not confirmed"
    assert by_amt["555"].get("date_not_settled") is True
    assert by_amt["555"].get("cautious") is True


def test_finding3_shared_cautious_period_formatter_in_search_read_and_track_targets(tmp_path):
    db, con = _new_db(tmp_path)
    sha = "c" * 64
    did = _add_deck(
        con,
        sha,
        isin="INE900C01003",
        symbol="ZZCDRG",
        company="Cedar Guidance Ltd",
        known_at="2026-05-10T10:00:00",
        quarter="Q4FY26",
    )
    _add_page(
        con,
        did,
        1,
        "Cedar Turbine Outlook",
        "Turbine revenue target 900 Cr FY26; capex guidance 250 Cr FY27; balance target 40 Cr FY26.",
    )
    _add_fact(
        con,
        did,
        1,
        metric="Turbine revenue target",
        amount="900",
        period="FY26",
        period_end="2026-03-31",
        period_type=None,
        period_reason=NOT_OWN,
        period_status="settled",
        nature="guidance",
    )
    _add_fact(
        con,
        did,
        1,
        metric="Capex guidance",
        amount="250",
        period="FY27",
        period_end="2027-03-31",
        period_type="year",
        period_reason=None,
        period_status="settled",
        nature="guidance",
    )
    _add_fact(
        con,
        did,
        1,
        metric="Cash flow target",
        amount="40",
        period="FY26",
        period_end="2026-03-31",
        period_type=None,
        period_reason="point or unknown",
        period_status="settled",
        nature="projection",
    )
    con.commit()
    con.close()

    ss = da.search_slides("ZZCDRG", ["turbine"], period="FY26", db=db)
    rd = da.read_slides(sha, [1], db=db)
    inv = dt_track.track_targets("ZZCDRG", db=db)
    top = dt_track.track_targets("ZZCDRG", words="turbine", db=db)

    ss_p = next(u for u in ss["unconfirmed"] if u["amount"] == "900")["period"]
    rd_p = next(f for f in rd["slides"][0]["facts"] if f["amount"] == "900")["period"]
    inv_facts = {f["amount"]: f for f in inv["presentations"][0]["guidance_facts"]}
    top_facts = {f["amount"]: f for f in top["matches"][0]["matched_all"][0]["guidance_facts"]}

    assert ss_p == rd_p == "FY26 (not confirmed)"
    assert inv_facts["900"]["period"] == "FY26 (not confirmed)"
    assert inv_facts["900"].get("cautious") is True
    assert inv_facts["900"].get("period_reason") == NOT_OWN
    assert top_facts["900"]["period"] == "FY26 (not confirmed)"
    assert top_facts["900"].get("cautious") is True
    assert top_facts["900"].get("period_reason") == NOT_OWN

    # Normal confirmed guidance row stays clean
    assert inv_facts["250"]["period"] == "FY27"
    assert not inv_facts["250"].get("cautious")
    assert top_facts["250"]["period"] == "FY27"
    assert not top_facts["250"].get("cautious")

    # End-only non-balance projection carries length-not-proven caution in both paths
    for row in (inv_facts["40"], top_facts["40"]):
        assert row.get("cautious") is True
        assert "not proven" in str(row.get("period_note") or "").lower()


def test_finding4_strong_leads_ranked_before_paging_decks_and_rows(tmp_path):
    # --- Part A: 1 exact deck (different metric) + 8 newer weak-only decks + 1 older ordinary hint deck ---
    db_a, con_a = _new_db(tmp_path, "decks_a.db")
    exact_sha = "f" * 64
    exact_did = _add_deck(
        con_a,
        exact_sha,
        isin="INE900D01004",
        symbol="ZZRANK",
        company="Rank Order Ltd",
        known_at="2026-09-01T10:00:00",
        quarter="Q4FY26",
    )
    _add_page(con_a, exact_did, 1, "Cover note", "Presentation cover with unrelated metric.")
    _add_fact(
        con_a,
        exact_did,
        1,
        metric="Headcount",
        amount="50",
        period="FY26",
        period_end="2026-03-31",
        period_type="year",
        period_status="settled",
        period_reason=None,
    )
    old_sha = "1" * 64
    old_did = _add_deck(
        con_a,
        old_sha,
        isin="INE900D01004",
        symbol="ZZRANK",
        company="Rank Order Ltd",
        known_at="2025-01-01T10:00:00",
        quarter="Q1FY25",
    )
    _add_page(con_a, old_did, 1, "Widgets summary", "Widgets revenue 999 hint.")
    _add_fact(
        con_a,
        old_did,
        1,
        metric="Widgets revenue",
        amount="999",
        period="",
        period_end=None,
        period_type=None,
        period_status="unsettled",
        period_reason="no period in row or heading",
        hint_period_end="2026-03-31",
        hint_period_type="year",
        hint_period_rule="deck_default",
    )
    for i in range(8):
        sha = f"{i + 2:064x}"
        did = _add_deck(
            con_a,
            sha,
            isin="INE900D01004",
            symbol="ZZRANK",
            company="Rank Order Ltd",
            known_at=f"2026-0{i + 1}-01T10:00:00",
            quarter="Q1FY25",
        )
        _add_page(con_a, did, 1, f"Widgets weak {i}", f"Widgets revenue {100 + i} FY26.")
        _add_fact(
            con_a,
            did,
            1,
            metric="Widgets revenue",
            amount=str(100 + i),
            period="FY26",
            period_end="2026-03-31",
            period_type=None,
            period_status="settled",
            period_reason=NOT_OWN,
        )
    con_a.commit()
    con_a.close()

    p1 = da.search_slides("ZZRANK", ["widgets"], period="FY26", limit=20, presentation_offset=0, db=db_a)
    assert p1["presentations_total"] == 10
    assert p1["presentations_shown"] == 8
    # The sole ordinary hint deck must be on page 1, ahead of all 8 weak-only decks
    assert p1["unconfirmed"][0]["amount"] == "999", p1["unconfirmed"]
    assert p1["unconfirmed"][0]["sha256"] == old_sha
    assert p1["unconfirmed"][0]["hints"]["period_rule"] == "deck_default"

    p2 = da.search_slides("ZZRANK", ["widgets"], period="FY26", limit=20, presentation_offset=8, db=db_a)
    all_ids = [u["fact_id"] for u in p1["unconfirmed"]] + [u["fact_id"] for u in p2["unconfirmed"]]
    assert len(all_ids) == 9 and len(set(all_ids)) == 9, all_ids

    # --- Part B: read_slides 37 weak rows (ids 1..37) + 1 strong hint row (id 38) ---
    db_b, con_b = _new_db(tmp_path, "decks_b.db")
    r_sha = "d" * 64
    r_did = _add_deck(
        con_b,
        r_sha,
        isin="INE900E01005",
        symbol="ZZREAD",
        company="Read Rank Ltd",
        known_at="2026-05-01T10:00:00",
        quarter="Q4FY26",
    )
    _add_page(con_b, r_did, 1, "Dense Table", "Many FY26 rows plus one default hint.")
    for i in range(1, 38):
        _add_fact(
            con_b,
            r_did,
            1,
            metric=f"Weak item {i}",
            amount=str(i),
            period="FY26" if i > 1 else "unreadable label",
            period_end="2026-03-31",
            period_type=None,
            period_status="settled",
            period_reason=NOT_OWN,
        )
    strong_id = _add_fact(
        con_b,
        r_did,
        1,
        metric="Strong item 38",
        amount="3800",
        period="",
        period_end=None,
        period_type=None,
        period_status="unsettled",
        period_reason="no period in row or heading",
        hint_period_end="2026-03-31",
        hint_period_type="year",
        hint_period_rule="deck_default",
    )
    con_b.commit()
    con_b.close()

    r1 = da.read_slides(r_sha, [1], period="FY26", fact_from=0, db=db_b)
    assert r1["unconfirmed_total"] == 38
    assert r1["unconfirmed"][0]["fact_id"] == strong_id
    assert r1["unconfirmed"][0]["hints"]["period_rule"] == "deck_default"

    seen, offset = [], 0
    for _ in range(5):
        page = da.read_slides(r_sha, [1], period="FY26", fact_from=offset, db=db_b)
        items = page.get("unconfirmed", [])
        seen.extend(u["fact_id"] for u in items)
        offset += len(items)
        if not items or offset >= page["unconfirmed_total"]:
            break
    assert len(seen) == 38 and len(set(seen)) == 38, (len(seen), len(set(seen)))
    # Unreadable-length weak lead comes last (after known-length weak leads)
    assert r1["unconfirmed"][-1]["metric"] != "Weak item 1"


def test_a_bracket_that_prints_a_length_or_an_end_date_counts():
    info = lambda p: st._printed_period_info({"period": p}, 3)
    assert info("Mar 2026 (Quarter ended)") == ("quarter", "2026-03-31")
    assert info("FY26 (9M)") == ("nine_months", None)
    assert info("FY26 (6 months)") == ("half", None)
    assert info("Q4FY26 (ended 31 Dec 2025)")[1] not in (None, "2026-03-31")
    assert info("Q4FY26 (31 Dec 2025)")[1] not in (None, "2026-03-31")
    assert info("Month ended March 31, 2026") == ("month", "2026-03-31")
    for same in ("Q4FY26 (Consolidated)", "Q4FY26 (Audited) (Consolidated)", "Q4FY26 (ended March 31, 2026)",
                 "Q4FY26 (3 months)", "Q4FY26 (Jan-Mar)"):
        assert info(same) == ("quarter", "2026-03-31"), same


def test_a_lead_only_for_the_length_its_bracket_prints():
    end = "2026-03-31"
    targets = {k: {"kind": k, "end": end, "label": k} for k in ("year", "quarter", "half", "month", "date")}
    shown = lambda p: {k for k, t in targets.items() if st.unproven_label_lead(
        {"period": p, "period_end": end, "period_type": None, "period_reason": NOT_OWN, "period_status": "settled"}, t, 3)}
    assert shown("Mar 2026 (Quarter ended)") == {"quarter", "date"}
    assert shown("FY26 (9M)") == {"date"}
    assert shown("Q4FY26 (ended 31 Dec 2025)") == set()
    assert shown("Month ended March 31, 2026") == {"month", "date"}
    assert shown("FY26 (Consolidated)") == {"year", "date"}


def test_a_hint_of_another_length_does_not_push_a_real_lead_back(tmp_path):
    db, con = _new_db(tmp_path, "mixed.db")
    hint = dict(period="", period_end=None, period_type=None, period_status="unsettled",
                period_reason="no period in row or heading", hint_period_end="2026-03-31", hint_period_rule="deck_default")
    for n in range(9):
        did = _add_deck(con, f"{n:x}" * 64, isin="INE900E01013", symbol="ZZMIX", company="Mixed Length Ltd",
                        known_at=f"2024-08-{n + 1:02d}T10:00:00", quarter="Q1FY25")
        _add_page(con, did, 1, "Revenue", "Revenue table.")
        if n:
            _add_fact(con, did, 1, metric="Revenue", amount=str(n), period="FY26", period_end="2026-03-31",
                      period_type=None, period_status="settled", period_reason=NOT_OWN)
            _add_fact(con, did, 1, metric="Revenue", amount=str(100 + n), hint_period_type="quarter", **hint)
        else:
            _add_fact(con, did, 1, metric="Revenue", amount="900", hint_period_type="year", **hint)
    con.commit()
    con.close()
    first = da.search_slides(words=["Revenue"], company="ZZMIX", period="FY26", limit=20, db=db)
    assert first["unconfirmed"][0]["hints"]["period_rule"] == "deck_default"
    assert first["unconfirmed"][0]["amount"].startswith("900")
