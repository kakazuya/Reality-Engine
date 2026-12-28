"""Unit checks and an optional replay against frozen annual-report text."""

from pathlib import Path

import pytest

from reality_engine.research.event_impact import exposure as ex


def filing(**kwargs):
    return {
        "isin": "INE000000001",
        "basis": "standalone",
        "fiscal_year": "2023-03-31",
        "filed_at": "2023-07-01",
        "kind": ("borrower", "floating debt", "borrowings"),
        "id": 1,
        "value": 50,
        "mapping": [{"first_date": "2020-01-01", "last_date": "2025-01-01"}],
        **kwargs,
    }


def adjacent(tmp_path, r, previous="Notes", following="Credit risk"):
    ex.save(
        tmp_path / f"context-{r['doc_id']}-{r['page']}.jsonl",
        [{"sha256": r["sha256"], "previous": previous, "following": following}],
    )


def test_cutoffs_and_vintages():
    event = {"kind": "repo_rate", "direction": "up", "known_at": "2023-07-01T17:00:00"}
    rows = [
        ex.edge(filing(), "page match"),
        ex.edge(filing(id=2, filed_at="2023-09-01")),
    ]
    assert not list(ex.event_edges(event, rows))
    event["known_at"] = "2023-08-01"
    (result,) = ex.event_edges(event, rows)
    assert (
        result["share"] == 0.5
        and result["sign"] == -1
        and result["pass_through"] is None
    )
    event["known_at"] = "2024-02-01"
    (revised,) = ex.event_edges(event, rows)
    assert revised["share"] is None
    for date in ["2025-02-01", "2026-01-01", "invalid", None]:
        assert not list(ex.event_edges(dict(event, known_at=date), rows))


def test_timezones():
    assert ex.timestamp("2023-01-01").endswith("23:59:59.999999+05:30")
    assert ex.timestamp("2023-01-01T00:00:00Z") == ex.timestamp("2023-01-01T05:30:00")


@pytest.mark.parametrize(
    ("role", "expected"), [("user", -1), ("producer", 1), ("importer", -1)]
)
def test_rules(role, expected):
    event = {
        "kind": "commodity_price",
        "direction": "up",
        "known_at": "2024-01-01",
        "commodity": "aluminum",
    }
    rows = [ex.edge(filing(kind=(role, "aluminium", "cost")))]
    (result,) = ex.event_edges(event, rows)
    assert result["sign"] == expected
    assert result["share"] is None
    assert not list(ex.event_edges(dict(event, commodity="steel"), rows))
    (unknown,) = ex.event_edges(dict(event, direction=None), rows)
    assert unknown["sign"] is None


def test_cap_duplicates_and_scope():
    a = filing(kind=("producer", "steel", "revenue"))
    b = filing(kind=("producer", "copper", "revenue"))
    assert len(list(ex.bounded([a, a, b]))) == 2
    assert not list(ex.bounded([a, dict(b, value=51)]))
    assert not list(ex.bounded([a, dict(a, value=45)]))
    assert len(list(ex.bounded([a, dict(b, basis="consolidated", value=100)]))) == 2


def test_country_and_exclusions():
    assert ex.classify("US share of exports") == ("exporter", "USA", "exports")
    for label in (
        "US and Europe share of exports",
        "US Dollars share of exports",
        "Copper revenue growth",
        "Steel & zinc share of turnover",
        "Steel trading share of turnover",
    ):
        assert ex.classify(label) is None
    assert ex.classify("Coal share of fuel cost") == ("user", "coal", "fuel cost")
    assert ex.classify("Imported raw materials %")[0] == "importer"


def test_zero_requires_printed_evidence(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "OUT", tmp_path)
    r = filing(doc_id=42, page=7, value=0, sha256="test")
    adjacent(tmp_path, r)
    page = tmp_path / "page-42-7.txt"
    prefix = "Notes to Standalone Financial Statements\n31 March 2023 31 March 2022 total borrowings 30 20 % of borrowings bearing variable rate of interest "
    for tail in ("– –", "15% 0%", "10% 8%"):
        page.write_text(prefix + tail, encoding="utf8")
        assert ex.check_page(r)[0] != "page match"
    page.write_text(prefix + "0% 12%", encoding="utf8")
    assert ex.check_page(r)[0] == "page match"
    page.write_text(prefix.replace("2023", "2021") + "0% 12%", encoding="utf8")
    assert ex.check_page(r)[0] != "page match"


def test_xbrl_reconciliation(monkeypatch):
    r = filing(
        total=100,
        file="a",
        consolidated="Standalone",
        segments=[
            {"member": str(i), "name": name, "value": v}
            for i, (name, v) in enumerate(
                [("Copper", 20), ("Copper wire", 30), ("Other", 50)]
            )
        ],
    )
    monkeypatch.setattr(ex, "load", lambda _: [r])
    (only,) = ex.segments()
    assert ex.edge(only)["share"] == 0.5
    r["total"] = 90
    assert not list(ex.segments())


def test_repeated_disclosure_and_changed_vintage():
    first = ex.edge(filing(), "page match")
    repeat = ex.edge(filing(id=2, filed_at="2023-07-04"), "page match")
    revision = ex.edge(filing(id=3, filed_at="2023-08-01", value=60), "page match")
    a, b = list(ex.versions([revision, repeat, first]))
    assert a["share"] == 0.5 and b["share"] == 0.6
    assert a["repeat_sources"][0][0] == 2


def test_unverified_event_never_becomes_verified():
    event = {
        "instrument": "repo",
        "direction": "down",
        "known_at": "2024-03-01",
        "status": "unverified",
    }
    (row,) = ex.event_edges(event, [ex.edge(filing(), "page match")])
    assert row["status"] == "unverified" and row["exposure_status"] == "verified"
    assert row["sign"] == 1


def test_conflicting_heading_beats_company_and_claim(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "OUT", tmp_path)
    ex.save(
        tmp_path / "tops-1.jsonl",
        [
            [2, "Standalone Balance Sheet"],
            [3, "Notes to Consolidated Financial Statements"],
        ],
    )
    page = tmp_path / "page-1-4.txt"
    page.write_text(
        "The Company had the following variable rate borrowings outstanding: 31 March 2023 31 March 2022 balance % of total loans balance % of total loans variable rate borrowings 500 50% 300 30%",
        encoding="utf8",
    )
    row = filing(doc_id=1, page=4, sha256="test")
    adjacent(tmp_path, row)
    assert ex.check_page(row)[0] == "basis conflict"
    assert ex.check_page(dict(row, basis="consolidated"))[0] == "page match"
    ex.save(tmp_path / "tops-1.jsonl", [])
    assert ex.check_page(row)[0] == "no governing heading"


@pytest.mark.parametrize(
    "qualifier", ["(excl. unsecured loans)", "trade credits from banks"]
)
def test_qualifiers(qualifier):
    text = f"2023 2022 total borrowings {qualifier} 10 20 % of borrowings bearing variable rate of interest 50% 40%"
    assert ex.structural(filing(), text)[0] == "qualified denominator"


def test_variable_table_denominator_and_wrong_year():
    text = "2023 2022 % of total fixed rate borrowings 20 20% 10 10% variable rate borrowings 80 80% 90 90% total 100 100% 100 100%"
    assert ex.structural(filing(value=80), text)[0] == "page match"
    assert ex.structural(filing(value=90), text)[0] != "page match"
    assert (
        ex.structural(filing(value=80), text.replace("total 100", "total 200"))[0]
        != "page match"
    )


def test_dated_statement_and_scope():
    text = "march 31, 2023, approximately 54.23% of the group’s borrowings is at variable rate of interest"
    assert (
        ex.structural(filing(value=54.23, basis="consolidated"), text)[0]
        == "page match"
    )
    assert ex.structural(filing(value=54.23), text)[0] == "scope conflict"


def test_two_basis_headings_on_one_page_are_ambiguous(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "OUT", tmp_path)
    assert (
        ex.governing(
            filing(doc_id=1, page=1),
            "Notes to standalone financial statements\nNotes\nto consolidated financial statements",
        )
        is None
    )


def test_loan_coupon_and_comparative_are_not_shares():
    text = "variable rate borrowings outstanding 31 march 2023 31 march 2022 weighted average rate balance % of total loans borrowings 11% 500 50% 10% 300 30%"
    for invalid in (11, 10, 30):
        assert ex.structural(filing(value=invalid), text)[0] != "page match"
    assert ex.structural(filing(), text)[0] == "page match"


def test_exclusion_before_intervening_debt_table():
    lead = "The exposure of the borrowings [long term and short term (excluding bill discounting receivable)] to interest rate changes"
    table = "variable rate borrowings 100 90 fixed rate borrowings 100 80 total borrowings 200 170 "
    row = "The following variable rate borrowings outstanding 31 March 2023 balance % of total loans borrowings 100 50%"
    raw = "Interest rate risk\n" + lead + " " + table * 6 + row
    verdict, evidence = ex.structural(filing(), raw)
    assert verdict == "qualified denominator"
    assert "excluding bill discounting receivable" in evidence
    assert ex.structural(filing(), raw.replace(lead, ""))[0] == "page match"


def test_exclusion_in_unrelated_previous_section():
    raw = (
        "Investment (excluding subsidiaries)\nMarket risk - Interest rate risk\n"
        "2023 2022 total borrowings 10 20 % of borrowings bearing variable rate of interest 50% 40%"
    )
    assert ex.structural(filing(), raw)[0] == "page match"


@pytest.mark.parametrize(
    "note",
    [
        "The details have been compiled based on details available which is mostly pertaining to holding company.",
        "Figures mostly pertaining\nto the parent.",
        "The split is based upon available details.",
        "Fixed and variable borrowings based on the last information available with the company.",
    ],
)
def test_partial_coverage_after_table(note):
    row = "2025 2024 total borrowings 1996 1916 % of borrowings out of above bearing variable rate of interest 0.00% 0.00%"
    r = filing(fiscal_year="2025-03-31", basis="consolidated", value=0)
    for gap in (" ", " additional table columns " * 10):
        verdict, evidence = ex.structural(r, row + gap + note)
        assert verdict == "limited coverage"
        assert " ".join(note.lower().split()) in evidence
    assert ex.structural(r, row + "\nLiquidity risk\n" + note)[0] == "page match"


# Filing excerpts with shortened tables and rescaled amounts.
LOANS = """As at the end of the reporting period, the Company had the following
variable rate borrowings outstanding:
31 March 2019
31 March 2018
Balance
% of total loans
Balance
% of total loans
Variable rate loan
100
30.27%
90
28.83%"""


@pytest.mark.parametrize(
    "note",
    [
        # NRB 62930 p119. The net label is unreadable in the PDF text layer.
        "Interest rate swaps\n(54.41)\n(16.47%)\n(70)\n(23.78%)\n45.59\n13.80%",
        # Sterlite 82984 p194, p278. Only net amounts are printed.
        (
            "Interest rate swaps (notional principal amount)\n40\n-\n50\n-\n"
            "Net exposure to cash flow interest rate risk\n60\n-\n40\n-"
        ),
        "Net exposure to cashflow interest rate risk\n60\n18.16%\n90\n28.83%",
        "Net exposure to cash flow interest rate risk\n100\n13.80%\n90\n28.83%",
        "Net exposure to cash flow interest rate risk\n100\n(13.80%)\n90\n28.83%",
        "Net exposure\n60\n-\n40\n-",
        "Net floating exposure 13.80%",
    ],
)
def test_gross_loan_share_cannot_override_net_exposure(note):
    r = filing(fiscal_year="2019-03-31", value=30.27)
    assert ex.structural(r, LOANS)[0] == "page match"
    assert ex.structural(r, LOANS + "\n" + note)[0] == "swap or net exposure"
    assert ex.structural(r, LOANS, following_page=note)[0] == "swap or net exposure"


def test_swap_prose_and_unchanged_net():
    r = filing(fiscal_year="2019-03-31", value=30.27)
    # Sterlite 82984 p193, JK Paper 46884 p138.
    for note in (
        (
            "After taking into account the effect of interest rate swaps, approximately "
            "87% of the company's borrowings are at a fixed rate of interest"
        ),
        (
            "The Company has entered into various interest rate swap  contracts, in "
            "which it agrees to exchange, at specific intervals, the difference between "
            "fixed and  variable interest amounts"
        ),
    ):
        assert ex.structural(r, note + "\n" + LOANS)[0] == "swap or net exposure"
        assert ex.structural(r, LOANS, previous_page=note)[0] == "swap or net exposure"
    # NRB 62926 p187 has an unchanged net row and dashes for the swaps.
    same = "Interest rate swaps - - - - Net exposure to cashflow interest rate risk 100 30.27% 90 28.83%"
    assert ex.structural(r, LOANS + "\n" + same)[0] == "page match"
    # The derivative can be reported outside the interest section (32256 p277).
    prior = "Foreign currency risk\nCurrency and interest rate swap contracts"
    assert (
        ex.structural(r, "Interest rate risk\n" + LOANS, previous_page=prior)[0]
        == "swap or net exposure"
    )
    assert (
        ex.structural(
            r,
            "Interest rate risk\n" + LOANS,
            previous_page="Foreign currency risk\nForward contracts",
        )[0]
        == "page match"
    )


def test_neighbours_can_only_veto():
    r = filing(fiscal_year="2019-03-31", value=30.27)
    assert (
        ex.structural(r, "Notes", previous_page=LOANS, following_page=LOANS)[0]
        == "aggregate not established"
    )
    assert (
        ex.structural(r, LOANS.replace("2019", "2017"), previous_page=LOANS)[0]
        == "aggregate not established"
    )


def test_foreign_currency_net_does_not_replace_loan_net():
    # Thomas Cook 87918 p281, including the PDF ligature.
    r = filing(fiscal_year="2019-03-31", value=30.27)
    raw = (
        "(a) Foreign currency risk exposure:\nNet exposure 25 40\n"
        "(ii) Interest rate risk exposure\n"
        + LOANS
        + "\nNet exposure to cash ﬂ ow due to interest rate risk 100 90"
    )
    assert ex.structural(r, raw)[0] == "page match"
    assert (
        ex.structural(r, raw.replace("risk 100", "risk 60"))[0]
        == "swap or net exposure"
    )


def test_previous_page_coverage_is_required_and_bound_to_pdf(tmp_path, monkeypatch):
    monkeypatch.setattr(ex, "OUT", tmp_path)
    r = filing(
        doc_id=91222,
        page=261,
        fiscal_year="2025-03-31",
        value=52.34,
        basis="consolidated",
        sha256="test",
    )
    # Unitech pp260-261, including the repeated financial statement footer.
    previous = """(a) Interest rate risk
The exposure of group borrowings to interest rate changes at the end of reporting period are as follows:
Note: The amount of total borrowings have been bifurcated between variable rate borrowings and fixed rate borrowings based
on the last information available with the company.
NOTES TO THE CONSOLIDATED FINANCIAL STATEMENTS"""
    raw = """(ii) As at the end of reporting period, the company had the following variable rate borrowings and interest rate swap contracts
outstanding:
As at 31st March, 2025
As at 31st March, 2024
Particulars Weighted average interest rate Balance % of total loans
Weighted average interest rate Balance % of total loans
Borrowings
% of total loans
15.00% 100 52.34% 15.00% 90 52.96%
Net exposure to cash flow interest rate risk 100 90"""
    (tmp_path / "page-91222-261.txt").write_text(raw, encoding="utf8")
    ex.save(
        tmp_path / "tops-91222.jsonl",
        [[260, "Notes to consolidated financial statements"]],
    )
    assert ex.check_page(r)[0] == "context unavailable"
    adjacent(tmp_path, dict(r, sha256="other"))
    assert ex.check_page(r)[0] == "context unavailable"
    adjacent(tmp_path, r)
    assert ex.check_page(r)[0] == "page match"
    adjacent(tmp_path, r, previous)
    verdict, excerpt = ex.check_page(r)
    assert verdict == "limited coverage"
    assert "based on the last information available" in excerpt
    assert ex.structural(r, raw, following_page=previous)[0] == "limited coverage"
    assert (
        ex.structural(r, "Interest rate risk\n" + raw, previous_page=previous)[0]
        == "page match"
    )
    assert (
        ex.structural(r, raw, following_page="Liquidity risk\n" + previous)[0]
        == "page match"
    )


def test_qualified_rate_definitions_and_denominators():
    row = "2025 2024 total borrowings 100 90 % of borrowings out of above bearing variable rate of interest 85.85% 80.36%"
    r = filing(fiscal_year="2025-03-31", value=85.85)
    # Siyaram 80330 p169, 95845 p179, 33395 p203 and 48290 p208.
    for note in (
        "*Including Security Deposit",
        (
            "The exposure of group borrowings to interest rate changes at the end "
            "of reporting period are as follows (except for lease liabilities)"
        ),
        (
            "Working capital loan from banks which are linked with one year fixed marginal "
            "cost of funds based lending rate (MCLR) of respective banks are considered as "
            "fixed rate borrowings and other borrowings are considered as variable rate borrowings."
        ),
        "The exposure of the borrowings [long term and short term (excluding bill discounting receivable)]",
    ):
        assert (
            ex.structural(r, row, previous_page="Interest rate risk\n" + note)[0]
            == "qualified denominator"
        )
        assert ex.structural(r, row, following_page=note)[0] == "qualified denominator"
        # Keep the original unconditional 120-character trailing exclusion check.
        other = "\nForeign currency risk\n" + "currency table " * 10 + note
        assert ex.structural(r, row + other)[0] == "page match"


def test_pretax_sensitivity_is_only_a_veto():
    # Route Mobile 73740 pp81/115 shows a non-zero shock against a printed zero.
    row = (
        "Exposure to interest rate risk Particulars As at 31 March 2021 As at 31 March 2020 "
        "Total borrowings 1,000 500 % of borrowings out of above bearing variable rate "
        "of interest 0.00% 17.58%"
    )
    shock = (
        "Interest rate sensitivity A change of 50 bps in interest rates would have following "
        "impact on profit before tax Particulars Year ended 31 March 2021 Year ended 31 March 2020 "
        "50 bps increase would decrease the profit before tax by (1.00) (2.00)"
    )
    r = filing(fiscal_year="2021-03-31", value=0)
    assert ex.structural(r, row + "\n" + shock)[0] == "sensitivity conflict"
    assert ex.structural(r, row, following_page=shock)[0] == "sensitivity conflict"
    assert ex.structural(r, row + "\nCredit risk\n" + shock)[0] == "page match"
    assert (
        ex.structural(r, row + "\n" + shock.replace("before", "after"))[0]
        == "page match"
    )
    assert ex.structural(dict(r, value=20), row + "\n" + shock)[0] != "page match"
    row = row.replace("0.00%", "20.00%")
    assert ex.structural(dict(r, value=20), row + "\n" + shock)[0] == "page match"
    assert (
        ex.structural(dict(r, value=20), row + "\n" + shock.replace("1.00", "3.00"))[0]
        == "sensitivity conflict"
    )


def test_frozen_filing_pages(monkeypatch):
    """Exercise the original text, PDF context and headings where the pilot is held."""
    root = Path("D:/RealityEngine/data/t267/exposure_r5")
    snapshot = root / "debt_snapshot.jsonl"
    if not snapshot.exists():
        pytest.skip("Frozen stage 2 page text is not installed")
    monkeypatch.setattr(ex, "OUT", root)
    expected = {
        (62930, 119): "swap or net exposure",
        (62929, 139): "swap or net exposure",
        (82984, 194): "swap or net exposure",
        (82984, 278): "swap or net exposure",
        (82982, 271): "swap or net exposure",
        (46884, 138): "swap or net exposure",
        (9534, 249): "swap or net exposure",
        (91222, 261): "limited coverage",
        (48289, 165): "limited coverage",
        (95845, 179): "qualified denominator",
        (80330, 169): "qualified denominator",
        (33395, 203): "qualified denominator",
        (73740, 81): "sensitivity conflict",
        (96474, 127): "context unavailable",
        (62926, 187): "page match",
        (87918, 281): "page match",
        (120351, 196): "page match",
        (48289, 115): "page match",
    }
    actual = {}
    for r in ex.load(snapshot):
        key = (r["doc_id"], r["page"])
        if key in expected:
            actual[key] = ex.check_page(r)[0]
    assert actual == expected
