"""Revised filings, repair 5: positive proof only; else at most a possible-revision line."""

import sqlite3
import sys
from pathlib import Path

from reality_engine.scripts import deck_ask as da
from reality_engine.scripts import deck_ask_store as st
from reality_engine.tests import test_deck_ask_revisions as t
from reality_engine.tests.test_deck_ask_revisions import COMPANY


def _rich_pages(heading="Financial highlights", revenue="100", suffix=""):
    return [
        (heading, f"Revenue {revenue} Other income 50 Costs 11 EBITDA 22 Margin 33 PAT 44 "
                  f"EPS 55 Debt 66{suffix}"),
        ("Financial highlights", "Property assets 250 Other income 30"),
        ("Cash flow", "Property assets 250 Debt 12"),
    ]


def _few_pages(heading="Financial highlights", revenue="100"):
    return [(heading, f"Revenue {revenue} Other income 50"), ("Cash flow", "Outstanding debt 20")]


def _dated_pages(revenue, ocf, assets):
    return [
        ("Financial highlights", f"Revenue {revenue} quarter ended June 2025"),
        ("Cash flow", f"Operating cash flow {ocf} quarter ended June 2025"),
        ("Balance sheet", f"Property assets {assets} quarter ended June 2025"),
    ]


def _pair(idx, old_title, new_title, old_period="Q1 FY26", new_period="Q1 FY26",
          old_pages=None, new_pages=None):
    a, b, _sym = t._pair_decks(idx, old_title=old_title, new_title=new_title,
                               old_period=old_period, new_period=new_period)
    a["pages"] = old_pages if old_pages is not None else _rich_pages(revenue="100")
    b["pages"] = new_pages if new_pages is not None else _rich_pages(revenue="156")
    return a, b


def _check_cases(db, cases):
    con = sqlite3.connect(db)
    try:
        for name, a, b in cases:
            bad = con.execute(
                "SELECT COUNT(*) FROM replaced_by WHERE sha256 IN (?,?) OR new_sha256 IN (?,?)",
                (a["sha"], b["sha"], a["sha"], b["sha"]),
            ).fetchone()[0]
            assert bad == 0, (name, bad)
            amounts = {r[0] for r in con.execute(
                "SELECT amount FROM presentation_fact WHERE company_name=?", (a["company_name"],)
            )}
            assert "100" in amounts, (name, amounts)
            rd = da.read_slides(a["sha"], [1], db=db)
            assert rd["found"] and "replaced_by" not in rd and "revised_from" not in rd, (name, rd)
    finally:
        con.close()


def test_review4_hidden_nine_never_replace_and_keep_100(tmp_path):
    cases = []
    # Block 1: same period end, different proven length / unknown length
    cases.append(("len_q4_vs_fy", *_pair(
        70, "Quarterly Investor Presentation Q4 FY25", "Revised Investor Presentation FY25",
        old_period="Q4 FY25", new_period="FY25")))
    cases.append(("len_annual_word", *_pair(
        71, "Quarterly Investor Presentation Q4 FY25", "Revised Investor Presentation Annual Q4 FY25",
        old_period="Q4 FY25", new_period="FY25")))
    cases.append(("len_unknown_title", *_pair(
        72, "Quarterly Investor Presentation", "Revised Investor Presentation Annual",
        old_period="Q4 FY25", new_period="FY25")))
    # Block 2: subject differs in title or first-page heading
    cases.append(("subject_orion", *_pair(
        73, "Orion Power Investor Presentation Q1 FY26",
        "Revised Orion Cement Investor Presentation Q1 FY26")))
    cases.append(("subject_east_west", *_pair(
        74, "Investor Presentation Q1 FY26", "Revised Investor Presentation Q1 FY26",
        old_pages=_rich_pages("East Subsidiary", "100"),
        new_pages=_rich_pages("West Subsidiary", "156"))))
    cases.append(("subject_steel_logistics", *_pair(
        75, "Investor Presentation Q1 FY26", "Revised Investor Presentation Q1 FY26",
        old_pages=_rich_pages("ABC Steel", "100"),
        new_pages=_rich_pages("ABC Logistics", "156"))))
    # Block 3: dates are not figures; subject / region changes
    cases.append(("dated_north_south", *_pair(
        76, "North division business presentation Q1 FY26",
        "Revised South division business presentation Q1 FY26",
        old_pages=_dated_pages("100", "100", "110"),
        new_pages=_dated_pages("156", "156", "166"))))
    cases.append(("dated_same_subject", *_pair(
        77, "North division business presentation Q1 FY26",
        "Revised North division business presentation Q1 FY26",
        old_pages=_dated_pages("100", "100", "110"),
        new_pages=_dated_pages("156", "156", "166"))))
    cases.append(("dated_region", *_pair(
        78, "North region division presentation Q1 FY26",
        "Revised South region division presentation Q1 FY26",
        old_pages=_dated_pages("100", "100", "110"),
        new_pages=_dated_pages("156", "156", "166"))))
    decks = [d for _name, a, b in cases for d in (a, b)]
    folder = tmp_path / "hidden9"
    folder.mkdir()
    db = t._build(folder, decks, [COMPANY])
    _check_cases(db, cases)


def test_review3_40_cases_still_zero_replacements(tmp_path):
    from reality_engine.tests import test_deck_ask_revisions_fix4 as f4
    sub = tmp_path / "review3"
    sub.mkdir()
    f4.test_probe_scoped_common_headings_false_replacements_gone(sub)


def test_ten_mixed_combinations_never_replace_and_keep_100(tmp_path):
    configs = [
        ("p_only_full", "Q4 FY25", "FY25", "Orion Power", "Orion Power", "full"),
        ("s_only_full", "Q1 FY26", "Q1 FY26", "Orion Power", "Orion Cement", "full"),
        ("f_only_few", "Q1 FY26", "Q1 FY26", "Orion Power", "Orion Power", "few"),
        ("p_s_full", "Q4 FY25", "FY25", "Orion Power", "Orion Cement", "full"),
        ("p_f_few", "Q4 FY25", "FY25", "Orion Power", "Orion Power", "few"),
        ("s_f_few", "Q1 FY26", "Q1 FY26", "Orion Power", "Orion Cement", "few"),
        ("p_s_f_few", "Q4 FY25", "FY25", "Orion Power", "Orion Cement", "few"),
        ("alt_period_full", "Q3 FY26", "H1 FY26", "Orion Power", "Orion Power", "full"),
        ("alt_subject_full", "Q1 FY26", "Q1 FY26", "East Power", "West Cement", "full"),
        ("alt_period_subject_few", "Q2 FY26", "FY26", "East Steel", "West Logistics", "few"),
    ]
    cases = []
    for k, (name, op, np, subject_o, subject_n, figs) in enumerate(configs):
        idx = 80 + k
        old_title = f"{subject_o} Investor Presentation {op}"
        new_title = f"Revised {subject_n} Investor Presentation {np}"
        old_pages = _rich_pages("Financial highlights", "100") if figs == "full" else _few_pages(revenue="100")
        new_pages = _rich_pages("Financial highlights", "156") if figs == "full" else _few_pages(revenue="156")
        cases.append((name, *_pair(idx, old_title, new_title, old_period=op, new_period=np,
                                   old_pages=old_pages, new_pages=new_pages)))
    decks = [d for _name, a, b in cases for d in (a, b)]
    folder = tmp_path / "mixed10"
    folder.mkdir()
    db = t._build(folder, decks, [COMPANY])
    _check_cases(db, cases)


def test_figures_exclude_dates_years_period_labels_pages_and_notes(tmp_path):
    folder = tmp_path / "figfilter"
    folder.mkdir()
    pages = [
        ("Financial highlights", "Revenue 100 quarter ended June 2025"),
        ("Cash flow", "Operating cash flow 110 note 5 page 2"),
        ("Balance sheet", "Property assets 120 FY25 Q1 FY26 31 March 2025"),
    ]
    deck = {"sha": "a5" * 32, "pdf": "a.pdf", "known_at": "2025-07-22T10:00:00",
            "title": "Investor Presentation Q1 FY26", "pages": pages, "rows": []}
    db = t._build(folder, [deck], [COMPANY])
    con = sqlite3.connect(db)
    con.row_factory = sqlite3.Row
    try:
        d = dict(con.execute("SELECT * FROM deck").fetchone())
        figs = st._deck_figures(con, d, {})
        assert {num for num, _lab in figs} == {"100", "110", "120"}, figs
    finally:
        con.close()


def test_subject_words_strict_and_annual_not_neutral():
    def toks(title, heading="Financial highlights"):
        deck = {"title": title, "company_name": "Orion Power Ltd", "symbol": "ORIONPOW"}
        return st._subject_tokens(deck, [{"page": 1, "heading": heading, "slide_heading": heading}])

    assert toks("Orion Power Investor Presentation Q1 FY26") == toks(
        "Revised Investor Presentation Q1 FY26 Orion Power")
    assert toks("Investor Presentation Q1 FY26") == toks("Revised Presentation Q1 FY26")
    assert toks("Orion Power Investor Presentation Q1 FY26") != toks("Orion Cement Investor Presentation Q1 FY26")
    assert toks("Investor Presentation Annual Q1 FY26") != toks("Revised Investor Presentation Q1 FY26")
    assert toks("North division business presentation Q1 FY26") != toks(
        "Revised South division business presentation Q1 FY26")


def test_one_word_of_the_company_name_stays_a_subject_word():
    def toks(title, name):
        deck = {"title": title, "company_name": name, "symbol": "XYZ"}
        return st._subject_tokens(deck, [{"page": 1, "heading": "Financial highlights", "slide_heading": ""}])

    for a, b in (("Power", "Cement"), ("East", "West"), ("Steel", "Logistics"), ("India", "Global"), ("Retail", "Wholesale")):
        name = f"{a} {b} Holdings Ltd"
        assert toks(f"Investor Presentation {a} Q1 FY26", name) != toks(f"Revised Investor Presentation {b} Q1 FY26", name)
        assert toks(f"{name} Investor Presentation Q1 FY26", name) == toks("Revised Investor Presentation Q1 FY26", name)
        assert toks(f"{a} {b} Holdings Limited Investor Presentation", name) == toks("Revised Investor Presentation", name)


def test_a_shared_comparative_period_does_not_prove_the_same_period(tmp_path):
    cases = []
    for idx, (old, new) in enumerate((("Q4 FY25", "FY25"), ("H2 FY25", "FY25"), ("Q1 FY26", "Q2 FY26")), 180):
        a, b = _pair(idx, f"Investor Presentation {old}", f"Revised Investor Presentation {new}", old_period=old, new_period=new)
        for deck in (a, b):
            head, text = deck["pages"][0]
            deck["pages"] = [(head, text + " Comparative Q1 FY25"), *deck["pages"][1:]]
        cases.append((old + new, a, b))
        c, d = _pair(idx + 5, "Investor Presentation", "Revised Investor Presentation", old_period=old, new_period=new)
        c["pages"] = [(head, f"{old} {text} Comparative Q1 FY25"), *c["pages"][1:]]
        d["pages"] = [(head, f"{new} {text} Comparative Q1 FY25"), *d["pages"][1:]]
        cases.append((old + new + "body", c, d))
    folder = tmp_path / "comparative"
    folder.mkdir()
    db = t._build(folder, [d for _n, a, b in cases for d in (a, b)], [COMPANY])
    _check_cases(db, cases)


def test_combined_and_conflicting_periods_never_replace(tmp_path):
    cases, idx = [], 200
    shapes = (("Q2 & H1 FY26", "H1 FY26", "Q2 FY26"), ("Q2 and H1 FY26", "H1 FY26", "Q2 FY26"),
              ("Q3 & 9M FY26", "9M FY26", "Q3 FY26"), ("Q3 & 9MFY26", "9MFY26", "Q3 FY26"),
              ("Q4 and FY26", "FY26", "Q4 FY26"), ("Second Quarter & Half Year FY26", "Half Year FY26", "Q2 FY26"))
    for old, new, row in shapes:
        year = "FY26" if new in ("FY26",) else new
        for place in ("title", "heading", "text"):
            idx += 1
            in_title = place == "title"
            a, b = _pair(idx, f"Investor Presentation {old if in_title else 'FY26'}",
                         f"Revised Investor Presentation {new if in_title else 'FY26'}", old_period=row, new_period="FY26" if year == "FY26" else "H1 FY26")
            for deck, words in ((a, old), (b, new)):
                head, text = deck["pages"][0]
                if place == "heading":
                    deck["pages"] = [(f"Financial Results {words}", text), *deck["pages"][1:]]
                elif place == "text":
                    deck["pages"] = [(head, f"{words} {text}"), *deck["pages"][1:]]
            cases.append((f"{old}|{new}|{place}", a, b))
    folder = tmp_path / "combined"
    folder.mkdir()
    db = t._build(folder, [d for _n, a, b in cases for d in (a, b)], [COMPANY])
    _check_cases(db, cases)


def test_compact_period_codes_name_their_length():
    def words(text):
        return {name for name, rx in st._LENGTH_WORDS if rx.search(text)}

    for spaced, compact, length in (("9M FY26", "9MFY26", "9m"), ("Q3 FY26", "Q3FY26", "q3"), ("H1 FY26", "H1FY26", "h1"),
                                    ("3Q FY26", "3QFY26", "q3"), ("1H FY26", "1HFY26", "h1"), ("6M FY26", "6MFY26", "6m"),
                                    ("9M CY25", "9MCY25", "9m"), ("Q3 FY26", "QIII FY26", "q3"),
                                    ("Q3 FY26", "Quarter III FY26", "q3"), ("Q3 FY26", "3rd quarter FY26", "q3")):
        assert length in words(spaced) and length in words(compact), (spaced, words(spaced), words(compact))
        assert "year" in words(spaced) and "year" in words(compact)
    assert not {"9m", "6m"} & words("9 MW and 6 mines")


def test_quarter_and_nine_months_ending_the_same_day_never_replace(tmp_path):
    cases = []
    for idx, first in enumerate(("Q3FY26 ", "Q3FY2026 "), 240):
        a, b = _pair(idx, "Investor Presentation Q3 FY26", "Revised Investor Presentation Q3 FY26",
                     old_period="Q3 FY26", new_period="9M FY26")
        a["known_at"], b["known_at"] = "2026-02-16T10:00:00", "2026-02-17T10:00:00"
        for deck, words in ((a, first), (b, "Q3 & 9MFY26 ")):
            head, text = deck["pages"][0]
            deck["pages"] = [(head, words + text), *deck["pages"][1:]]
        cases.append((first, a, b))
    folder = tmp_path / "sameday"
    folder.mkdir()
    db = t._build(folder, [d for _n, a, b in cases for d in (a, b)], [COMPANY])
    _check_cases(db, cases)


def test_no_spelling_of_the_period_can_hide_a_quarter(tmp_path):
    """Real title spellings that the length words miss: the stored figures decide."""
    spellings = [
        ("Q3 FY26", "9M FY26", "Q3 & M9 FY26"), ("Q3 FY25", "9M FY25", "Q3M9FY25"),
        ("Q2 FY26", "H1 FY26", "Q2H1FY26"), ("Q2 FY23", "H1 FY23", "Q2andHYFY2023"),
        ("Q3 FY24", "9M FY24", "Q3 and 9 (nine) months FY24"), ("Q4 FY25", "FY25", "Q4 & FY ended 31st March 2025"),
        ("Q3 FY24", "9M FY24", "Q39MFY24"), ("Q3 FY23", "9M FY23", "9MQ3-FY23"),
        ("Q3 FY26", "9M FY26", "quarte and none months FY26"),
    ]
    filed = {"Q2 FY26": "2025-10", "Q3 FY26": "2026-01", "Q2 FY23": "2022-10", "Q3 FY23": "2023-01",
             "Q3 FY24": "2024-01", "Q3 FY25": "2025-01", "Q4 FY25": "2025-05"}

    def pair(idx, old_period, new_period, words):
        a, b = _pair(idx, f"Investor Presentation {old_period}", f"Revised Investor Presentation {old_period}",
                     old_period=old_period, new_period=new_period)
        for deck, day, first in ((a, "20", old_period), (b, "22", words)):
            deck["known_at"] = f"{filed[old_period]}-{day}T10:00:00"
            deck["pages"][0] = (deck["pages"][0][0], f"{first} " + deck["pages"][0][1])
        return a, b

    cases = [(words, *pair(300 + k, old, new, words)) for k, (old, new, words) in enumerate(spellings)]
    # control: the same filings with figures for the same span are still a revision and its original
    controls = [pair(320 + k, old, old, old) for k, old in enumerate(filed)]
    db = t._build(tmp_path, [x for _n, a, b in cases for x in (a, b)] + [x for p in controls for x in p], [COMPANY])
    _check_cases(db, cases)
    con = sqlite3.connect(db)
    try:
        for a, b in controls:
            assert con.execute("SELECT new_sha256 FROM replaced_by WHERE sha256=?", (a["sha"],)).fetchone() == (b["sha"],)
    finally:
        con.close()


def _two_measures(idx, old_title, new_title, title_period, old_printed, new_printed, days):
    """Review 9: another measure carries the title's period, revenue its own printed one."""
    a, b = _pair(idx, old_title, new_title, old_period=old_printed, new_period=new_printed)
    for deck, day, amount, printed in ((a, days[0], "100", old_printed), (b, days[1], "156", new_printed)):
        deck["known_at"] = f"{day}T10:00:00"
        deck["pages"] = [
            ("Financial highlights", f"{title_period} Other income 50 Costs 11 EBITDA 22 Margin 33 PAT 44 EPS 55 Debt 66 Assets 250"),
            ("Financial highlights", f"{printed} Revenue from Operations {amount}"), ("Cash flow", "Property assets 250 Debt 12")]
        deck["rows"] = [t._frow(1, "Table", "Other income", "50", period=title_period, evidence="Other income 50"),
                        t._frow(2, "Table", "Revenue from Operations", amount, period=printed,
                                evidence=f"Revenue from Operations {amount}")]
    return a, b


def test_a_figure_the_newer_deck_does_not_print_again_stays_live(tmp_path):
    year, quarter = "Year ended 01/04/2025 to 31/03/2026", "3 months ended 31.03.2026"
    q4 = ("Investor Presentation Q4 FY26", "Revised Investor Presentation Q4 FY26", "Q4 FY26")
    q2 = ("Investor Presentation Q2 FY25", "Revised Investor Presentation Q2 FY25", "Q2 FY25")
    q3 = ("Investor Presentation Q3 FY26", "Revised Investor Presentation Q3 FY26", "Q3 FY26")
    may, nov, feb = (("2026-05-16", "2026-05-17"), ("2024-11-16", "2024-11-17"), ("2026-02-16", "2026-02-17"))
    cases = []
    for k, (titles, one, two, days) in enumerate((
            (q4, quarter, year, may), (q2, "Q2 - FY25", "FY25 (H1)", nov), (q3, "2025-26 (9M)", "2025-26 (Q3)", feb),
            (q3, "2025-26 (Q3)", "9M FY26", feb))):
        for way, (x, y) in enumerate(((one, two), (two, one))):
            cases.append((f"{x} | {y}", *_two_measures(340 + 2 * k + way, *titles, x, y, days)))
    same = _two_measures(360, *q3, "Q3 FY26", "Q3 FY26", feb)
    db = t._build(tmp_path, [x for _n, a, b in cases for x in (a, b)] + list(same), [COMPANY])
    con = sqlite3.connect(db)

    def revenue(deck):
        return {x[0] for x in con.execute("SELECT amount FROM presentation_fact WHERE company_name=? AND metric LIKE 'Revenue%'",
                                          (deck["company_name"],))}
    try:
        for name, a, _b in cases:
            assert revenue(a) == {"100", "156"}, name
        assert revenue(same[0]) == {"156"}  # the corrected figure for the same quarter replaces the old one
        # and it does so only from the day of the correction
        live = con.execute("SELECT live_until FROM presentation_fact_all WHERE deck_sha256=? AND amount='100'", (same[0]["sha"],)).fetchone()
        assert str(live[0]).startswith("2026-02-17")
    finally:
        con.close()


def test_another_sign_or_part_is_another_figure(tmp_path):
    """Review 10: -22 against 22, and India against Europe, are not the same figure; reader spellings of the company are."""
    q3 = ("Investor Presentation Q3 FY26", "Revised Investor Presentation Q3 FY26")
    a, b = _two_measures(380, *q3, "Q3 FY26", "Q3 FY26", "Q3 FY26", ("2026-02-16", "2026-02-17"))
    lines = [  # metric, old amount and entity, new amount and entity, period, old one stays
        ("Operating cash flow", ("-22", None), ("22", None), None, True),
        ("Investing cash flow", ("(23)", None), ("-23", None), None, False),
        ("Sales", ("70", "India"), ("70", "Europe"), "Q3 FY26", True),
        ("Orders", ("71", "Export"), ("71", None), "Q3 FY26", True),
        ("Volume", ("72", "Pumps"), ("72", "Valves"), "Q3 FY26", True),
        ("Capacity", ("73", "Pumps"), ("74", None), "Q3 FY26", False),
        ("Gross NPA", ("4.02", None), ("2.92", None), "Q3 FY26", False),  # the newer slide says GNPA
        ("Net N.P.A.", ("1.92", None), ("1.40", None), "Q3 FY26", False),
        ("Headcount", ("75", a["company_name"][:-1]), ("76", "Company"), "Q3 FY26", False),
    ]
    names = {"Gross NPA": "GNPA", "Net N.P.A.": "Net NPA"}
    for deck, side in ((a, 1), (b, 2)):
        label = (lambda m, new=deck is b: names.get(m, m) if new else m)
        deck["pages"].append(("Other highlights", " ".join(f"{label(x[0])} {x[side][0]}" for x in lines)))
        deck["rows"] += [t._frow(3, "Table", label(x[0]), x[side][0], period=x[3], entity=x[side][1], evidence=f"{label(x[0])} {x[side][0]}") for x in lines]
    db = t._build(tmp_path, [a, b], [COMPANY])
    con = sqlite3.connect(db)
    # the approved measure names, which a real build reads from its names file before it settles the revisions
    con.executemany("INSERT OR REPLACE INTO measure_name VALUES(?,?,'money','judged')",
                    [("Gross NPA", "gnpa.value"), ("GNPA", "gnpa.value"), ("Net N.P.A.", "nnpa.value"), ("Net NPA", "nnpa.value")])
    con.commit()
    st.refresh_store(Path(db), write=True)
    try:
        assert con.execute("SELECT new_sha256 FROM replaced_by WHERE sha256=?", (a["sha"],)).fetchone() == (b["sha"],)
        live = {r[0] for r in con.execute("SELECT metric FROM presentation_fact WHERE deck_sha256=?", (a["sha"],))}
        assert live & {x[0] for x in lines} == {x[0] for x in lines if x[4]}
        # a calculation says that such a figure stands only in the older version, from the day of the revision
        old = {r[0]: r[1] for r in con.execute("SELECT metric, fact_id FROM presentation_fact_all WHERE deck_sha256=?", (a["sha"],))}
        for day, said in (("2026-02-16", False), ("2026-02-18", True)):
            r = da.dispatch("calculate", {"op": "delta", "inputs": [{"fact_id": old["Orders"]}, {"fact_id": old["Sales"]}], "as_of": day}, db=db)
            assert ("figure_only_in_the_older_version_of_a_revised_filing" in str(r)) is said, r
    finally:
        con.close()
