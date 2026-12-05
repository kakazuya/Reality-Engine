"""Row clean-up guards: cases taken from the 2026-10-11 LongCat test (tasks/ar_study/free_test/FINDINGS.md)."""
import unittest

from reality_engine.processing import ar_row_guards as g


class UnitGuard(unittest.TestCase):
    def test_crore_table_never_becomes_rupees(self):
        # CONCOR p353 / DABUR p474: model said "rupees" on a crore table
        self.assertEqual(g.guard_unit("crore", "rupees", "Profit / (Loss) for the year Company Limited March 2024 (₹ in crore)")[0], "crore")

    def test_absolute_rupees_accepted_when_header_has_no_scale(self):
        # JKCEMENT p78: remuneration in absolute rupees, parser said lakh
        self.assertEqual(g.guard_unit("lakh", "rupees", "Mr. Ajay Kumar Saraogi Remuneration Paid in ₹ 2022-23")[0], "rupees")

    def test_scale_change_needs_the_scale_in_the_header(self):
        self.assertEqual(g.guard_unit("thousand", "crore", "D Inventories ` cr Balance Sheet")[0], "crore")
        self.assertEqual(g.guard_unit("lakh", "crore", "Balance at the end of the year")[0], "lakh")

    def test_non_currency_unit_needs_evidence(self):
        self.assertEqual(g.guard_unit("lakh", "shares", "Equity Shares outstanding at the end of the year Number")[0], "shares")
        self.assertEqual(g.guard_unit("crore", "tonnes", "Captive fly ash Tonnes")[0], "tonnes")
        self.assertEqual(g.guard_unit("crore", "m3", "Specific water intensity m3/tonne of cement")[0], "m3")
        # ATUL p184: model said count for inventories in crore, nothing supports it
        unit, flag = g.guard_unit("thousand", "count", "D Inventories Balance Sheet (refer Note 9)")
        self.assertEqual(unit, "thousand"); self.assertIn("rejected", flag)

    def test_fresh_round_evidence(self):
        # NAVINFLUOR p146: mutual-fund units under a "Quantity" column; p55: interest coverage ratio in times
        self.assertEqual(g.guard_unit("crore", "count", "-HDFC Overnight Fund As at March 31, 2024 Quantity")[0], "count")
        self.assertEqual(g.guard_unit("%", "times", "Interest Coverage Ratio# Consolidated FY 2022-23")[0], "times")
        # ICICIBANK schedules: "` in ‘000s" with a curly quote
        self.assertEqual(g.guard_unit("million", "thousand", "III. Interest accrued At 31.03.2024 ` in ‘000s")[0], "thousand")


class PeriodGuard(unittest.TestCase):
    def test_year_change_against_header_is_rejected(self):
        # GESHIP p152: header "As at 31/03/2023", model said 2024
        self.assertEqual(g.guard_period("2023-03-31", "2024-03-31", "(K in crores) As at 31/03/2023")[0], "2023-03-31")
        # AXISBANK p416: header gives no year, keep the parser's
        self.assertEqual(g.guard_period("2023-03-31", "2024-03-31", "At cost as on 31st March of the preceding year")[0], "2023-03-31")

    def test_year_change_supported_by_header_is_accepted(self):
        # AXISBANK p409: header says year ended 31-03-2023, parser had 2024
        self.assertEqual(g.guard_period("2024-03-31", "2023-03-31", "crores) (` in Year ended 31-03-2023")[0], "2023-03-31")

    def test_fiscal_ranges(self):
        self.assertEqual(g.fiscal_years("FY 2023-24 Current Financial Year"), {"2024"})
        self.assertEqual(g.fiscal_years("Remuneration Paid in ₹ 2022-23"), {"2023"})


class LabelGuard(unittest.TestCase):
    def test_swapped_label_is_rejected(self):
        self.assertEqual(g.guard_label("Turnover", "Reserves & Surplus")[0], "Turnover")
        self.assertEqual(g.guard_label("Railway Siding", "Building - Details of capital expenditure on enabling assets")[0],
                         "Railway Siding")
        self.assertEqual(g.guard_label("4 Personal loans", "Sub-total (A) - 31 March, 2024 Gross NPAs")[0], "4 Personal loans")
        self.assertEqual(g.guard_label("Other non-financial assets", "Other intangible assets - within 12 months")[0],
                         "Other non-financial assets")

    def test_completed_or_contextualised_label_is_accepted(self):
        self.assertEqual(g.guard_label("rental income Fair valuation of", "Fair valuation of rental income recognised in profit or loss")[0],
                         "Fair valuation of rental income recognised in profit or loss")
        self.assertEqual(g.guard_label("Others", "Other expenses - Others")[0], "Other expenses - Others")
        self.assertEqual(g.guard_label("Balance at the end of the year Note 49: CONTINGENT LIABILITIES AND COMMITMENTS",
                                       "Hedge reserve - Balance at the end of the year")[0], "Hedge reserve - Balance at the end of the year")


class LabelTrim(unittest.TestCase):
    def test_trimmed_label_from_own_words_is_accepted(self):
        # fresh round: SUNPHARMA p215 footer merged into the label; ICICIBANK p286 "Gross NPAs" comes from the column
        self.assertEqual(g.guard_label("TOTAL ASSETS Sun Pharmaceutical Industries Limited | Annual Report 2023-24", "TOTAL ASSETS")[0],
                         "TOTAL ASSETS")
        self.assertEqual(g.guard_label("Total (A)+(B) 1. Represents loans and advances. 2. Excludes commercial business loans",
                                       "Total (A)+(B) Gross NPAs", column="in million, except percentages At March 31, 2023 Gross NPAs1")[0],
                         "Total (A)+(B) Gross NPAs")
        # a word from neither the label nor the column is not a trim
        self.assertEqual(g.guard_label("Turnover", "Turnover Reserves")[0], "Turnover Reserves")   # still passes on overlap
        self.assertEqual(g.guard_label("Railway Siding", "Building")[0], "Railway Siding")


class Apply(unittest.TestCase):
    def test_value_scope_untouched_and_verified_rows_not_dropped(self):
        row = {"label": "Power and fuel", "column": "2022-23", "unit": "crore", "period": "2023-03-31", "value": 312.5,
               "scope": "standalone"}
        out, flags = g.apply(row, {"label": "Other expenses - Power and fuel", "unit": "rupees", "period_end": "2023-03-31",
                                   "scope": "consolidated", "keep": False}, page_header="(₹ in crore)")
        self.assertEqual((out["value"], out["unit"], out["scope"], out["keep"]), (312.5, "crore", "standalone", True))
        self.assertEqual(out["label_clean"], "Other expenses - Power and fuel")
        self.assertTrue(any("drop ignored" in f for f in flags))


if __name__ == "__main__":
    unittest.main()


# ------------------------------------------------- T-242 AR gates r5 (ckpt_0003: 12 W rows + 3 R counters + unit P)


def _ar_r5_row(**kw):
    base = {
        "record_type": "number", "status": "verified", "status_reason": "", "unit": "", "scale": 1.0,
        "entity_scope": "company", "segment": "", "product": "", "customer": "", "series_title": "",
        "group_path": "", "printed_axis": "", "printed_label": "", "period": "March 31, 2026",
        "basis": "", "new_definition": "", "new_driver_node": "",
    }
    return {**base, **kw}


def test_w3_ambujacem_rpt_other_related_party_and_category_mismatch():
    from reality_engine.v2 import observations as obs
    prev = (
        "Notes to Consolidated Financial Statements as at and for the year ended March 31, 2026\n"
        "Transactions with related party\n"
        "A) Details of transactions relating to other related parties\n"
        "2\nSale of Finished goods and Work-in-progress inventories\n"
        "Adani Cement Industries Limited\n64.99\n211.55\n"
    )
    page = (
        "Notes to Consolidated Financial Statements as at and for the year ended March 31, 2026\n"
        "Ordefence Systems Limited\n0.02\n-\n"
        "3\nSale of Power\nPowerpulse Trading Solutions Limited\n180.77\n12.70\n"
    )
    row_sub = _ar_r5_row(
        measure="NEW:related_party_sale_of_services",
        printed_label="Ordefence Systems Limited",
        value=0.02, value_text="0.02", unit="₹ in crore", scale=1e7,
        period="For the year ended March 31, 2026", basis="consolidated",
        series_title="Notes to Consolidated Financial Statements", entity_scope="subsidiary",
    )
    row_comp = _ar_r5_row(
        measure="NEW:related_party_sale_of_services",
        printed_label="Ordefence Systems Limited",
        value=0.02, value_text="0.02", unit="₹ in crore", scale=1e7,
        period="For the year ended March 31, 2026", basis="consolidated",
        series_title="Notes to Consolidated Financial Statements", entity_scope="company",
    )
    obs.apply_ar_row_gates([row_sub, row_comp], page, "Ambuja Cements Limited", previous_text=prev)
    assert row_sub["entity_scope"] == "company" and row_sub["status"] == "unverified"
    assert row_sub["scope_source"] == "rpt_not_subsidiary" and row_sub["customer"] == "Ordefence Systems Limited"
    assert "ar_rpt_category_mismatch" in row_sub["status_reason"]
    assert row_comp["status"] == "unverified" and "ar_rpt_category_mismatch" in row_comp["status_reason"]


def test_w5_anuras_own_ncd_issuance_is_not_subsidiary():
    from reality_engine.v2 import observations as obs
    page = (
        "Anupam Rasayan India Limited Integrated Report 2025-2026\n"
        "32.4 Material changes and commitments after the closure of the year\n"
        "Issue and Allotment of Non-Convertible Debentures\n"
        "Pursuant to the aforesaid approval, the Company issued and allotted 16,000 (sixteen thousand) NCDs "
        "on May 26, 2026, aggregating to ₹ 160 Crores on a private placement basis to Aditya Birla Capital Limited.\n"
    )
    row = _ar_r5_row(
        measure="NEW:aggregate_value_of_non_convertible_debentures_issued_and_allotted",
        printed_label="aggregating to ₹ 160 Crores", value=160.0, value_text="₹ 160 Crores",
        unit="Crores", scale=1e7, period="May 26, 2026",
        series_title="Issue and Allotment of Non-Convertible Debentures",
        group_path="32.4 Material changes and commitments after the closure of the year",
        customer="Aditya Birla Capital Limited", entity_scope="subsidiary",
    )
    obs.apply_ar_row_gates([row], page, "Anupam Rasayan India Limited")
    assert row["entity_scope"] == "company" and row["status"] == "verified"


def test_w7_abansent_rpt_non_subsidiary_category_not_subsidiary():
    from reality_engine.v2 import observations as obs
    page_code = (
        "Notes forming part of Consolidated Financial Statements for the period ended March 31, 2026\n"
        "Nature of transactions\nRelationship Category\nMarch 31, 2026\nMarch 31, 2025\n"
        "Debt securities issued during the period (as per BENPOS)\n"
        "Abans Investment Managers Limited (Formerly known as Abans\nInvestment Managers Private Limited)\n"
        "5\n4,144.00\n4,403.00\n"
        "Total\n4,735.00\n5,349.00\n"
    )
    row_code = _ar_r5_row(
        measure="NEW:debt_securities_issued",
        printed_label="Abans Investment Managers Limited (Formerly known as Abans Investment Managers Private Limited)",
        value=4403.0, value_text="4,403.00", period="March 31, 2025", basis="consolidated",
        group_path="Debt securities issued during the period (as per BENPOS)", entity_scope="subsidiary",
    )
    page_text_cat = page_code.replace("\n5\n", "\nEnterprises where key management personnel have significant influence\n")
    row_text_cat = dict(row_code)
    obs.apply_ar_row_gates([row_code], page_code, "Abans Enterprises Limited")
    obs.apply_ar_row_gates([row_text_cat], page_text_cat, "Abans Enterprises Limited")
    for r in (row_code, row_text_cat):
        assert r["entity_scope"] == "company" and r["scope_source"] == "rpt_not_subsidiary"
        assert "Abans Investment Managers" in r["customer"] and r["status"] == "verified"


def test_w10_accelya_currency_slice_under_canonical_measure():
    from reality_engine.v2 import observations as obs
    page = (
        "Accelya Solutions India Limited 40th Annual Report 2025-26\n"
        "In INR lakhs:\nEURO\nGBP\nUSD\nSGD\nCAD\n"
        "As at 30 June 2025\nEEFC accounts\n0.01\n0.01\n0.01\n-\n-\n"
    )
    row = _ar_r5_row(
        measure="NEW:eefc_accounts", printed_label="EEFC accounts",
        printed_axis="USD", group_path="As at 30 June 2025",
        value=0.01, value_text="0.01", unit="INR lakhs", scale=1e5,
        period="As at 30 June 2025", basis="standalone",
    )
    obs.apply_ar_row_gates([row], page, "Accelya Solutions India Limited")
    assert row["status"] == "unverified" and "ar_subset_as_total" in row["status_reason"]


def test_w21_archidply_raw_material_item_subset_as_total():
    from reality_engine.v2 import observations as obs
    page = (
        "Notes to Consolidated Financial Statement for the year ended 31st March 2026\n"
        "Break up of Raw Materials Consumed\nYear Ended 31.03.2026\nYear Ended 31.03.2025\n"
        "Paper in Kgs\n93,34,823\n5,555.21\n81,37,311\n4,652.09\n"
        "Chemicals in Kgs\n1,99,42,687\n6,729.57\n1,64,62,376\n5,499.65\n"
        "Others\n314.40\n875.06\n3,15,97,413\n21,087.18\n2,68,35,524\n19,070.11\n"
    )
    row = _ar_r5_row(
        measure="raw_material_cost", printed_label="Chemicals in Kgs",
        value=5499.65, value_text="5,499.65", unit="Lakhs", scale=1e5,
        period="Year Ended 31.03.2025", basis="consolidated",
    )
    obs.apply_ar_row_gates([row], page, "Archidply Industries Limited")
    assert row["status"] == "unverified" and "ar_subset_as_total" in row["status_reason"]


def test_w25_abdl_subsidiary_loan_subset_as_total():
    from reality_engine.v2 import observations as obs
    page = (
        "Allied Blenders and Distillers Limited\n"
        "for the year ended 31 March 2026 (` in lakhs, except for share data and, if otherwise stated)\n"
        "Particulars\nSubsidiaries\n31 March 2026\n31 March 2025\n"
        "Unsecured loan / advances granted\n"
        "Deccan Star Distilleries India Private Limited\n1.09\n2.00\n"
        "Sub-total\n130.85\n32.36\n"
    )
    row = _ar_r5_row(
        measure="loans", printed_label="Deccan Star Distilleries India Private Limited",
        value=1.09, value_text="1.09", unit="₹ in lakhs", scale=1e5,
        period="31 March 2026", basis="standalone", entity_scope="subsidiary",
    )
    obs.apply_ar_row_gates([row], page, "Allied Blenders and Distillers Limited")
    assert row["status"] == "unverified" and "ar_subset_as_total" in row["status_reason"]


def test_w39_arssinfra_other_equity_grand_total_never_maps_to_one_reserve():
    from reality_engine.v2 import observations as obs
    page = (
        "Notes to the Standalone Financial Statements for the year ended 31st March, 2026\n"
        "ARSS Infrastructure Projects Limited\n(` in lakhs)\n"
        "Particulars\nAs at March 31, 2026\nAs at March 31, 2025\n"
        "c. Retained Earnings\nSub Total\n(3,94,824.39)\n(39,326.35)\n"
        "d. Capital Reserve\nSub Total\n1,061.95\n-\n"
        "Grand Total\n86,956.30\n(18,652.35)\n"
    )
    row = _ar_r5_row(
        measure="NEW:retained_earnings_and_capital_reserve_grand_total",
        printed_label="Grand Total", value=-18652.35, value_text="(18,652.35)",
        unit="` in lakhs", scale=1e5, period="As at March 31, 2025", basis="standalone",
        new_definition="Retained earnings and capital reserve grand total", new_driver_node="equity",
    )
    obs.apply_ar_row_gates([row], page, "ARSSINFRA")
    assert row["status"] == "unverified" and "ar_subset_as_total" in row["status_reason"]


def test_w42_abb_cwip_project_subset_as_total():
    from reality_engine.v2 import observations as obs
    page = (
        "ABB India Limited | Integrated Annual Report 2025\n(₹ in Crores)\n"
        "To be completed in\nTotal\nLess than 1 year\n"
        "Peenya\n4.65\n4.65\n"
        "Nelamangala\n17.07\n17.07\n"
        "As at December 31, 2024\n21.72\n21.72\n"
    )
    row = _ar_r5_row(
        measure="capital_work_in_progress", printed_label="Nelamangala",
        printed_axis="Less than 1 year", value=17.07, value_text="17.07",
        unit="Crores", scale=1e7, period="As at December 31, 2024",
    )
    obs.apply_ar_row_gates([row], page, "ABB India Limited")
    assert row["status"] == "unverified" and "ar_subset_as_total" in row["status_reason"]


def test_w43_aci_period_from_non_period_text_column_is_unverified():
    from reality_engine.v2 import observations as obs
    page = (
        "Notes Forming Part of Consolidated Financial Statements For the Year Ended March 31, 2026\n"
        "Note 37.1 (a) Details of disputed statutory dues\n"
        "Name of Statute\nPeriod to which amounts relates\nForum where dispute is pending\n"
        "As at March 31, 2026\nAs at March 31, 2025\n"
        "Income tax matters in respect of which Group is in appeal#\n"
        "FY 2021-22\nITAT\n5,005.30\n5,005.30\n"
    )
    row = _ar_r5_row(
        measure="NEW:disputed_statutory_dues",
        printed_label="Income tax matters in respect of which Group is in appeal#",
        printed_axis="As at March 31, 2026", value=5005.3, value_text="5,005.30",
        unit="Rupees in Lakhs", scale=1e5, period="FY 2021-22", basis="consolidated",
    )
    obs.apply_ar_row_gates([row], page, "Archean Chemical Industries Limited")
    assert row["status"] == "unverified" and "ar_period_from_text_column" in row["status_reason"]


def test_w47_ahleast_other_entity_bound_statements():
    from reality_engine.v2 import observations as obs
    prev = (
        "127\nNotes to the Financial Statements for the year ended March 31, 2026\n"
        "Financial Statements\nStatutory Reports\nGJS Hotels Limited\n5. INVESTMENTS\n"
    )
    page = (
        "128\nNotes to the Financial Statements for the year ended March 31, 2026\n19th Annual Report 2025-26\n"
        "Amount in Thousands\nParticulars\nAs at 31.03.2026\nAs at 31.03.2025\n"
        "Asian Hotels (East) Limited, the Holding Company and its Nominees\n4,918,116\n49,181.16\n"
    )
    row_with_prev = _ar_r5_row(
        measure="count.shares", printed_label="Asian Hotels (East) Limited",
        value=4918116.0, value_text="4,918,116", period="As at 31.03.2026",
    )
    row_no_prev = dict(row_with_prev)
    obs.apply_ar_row_gates([row_with_prev], page, "Asian Hotels (East) Limited", previous_text=prev)
    obs.apply_ar_row_gates([row_no_prev], page, "Asian Hotels (East) Limited")
    assert row_with_prev["entity_scope"] == "subsidiary" and row_with_prev["segment"] == "GJS Hotels Limited"
    assert row_with_prev["status"] == "unverified" and "ar_other_entity" in row_with_prev["status_reason"]
    assert row_no_prev["entity_scope"] == "subsidiary" and row_no_prev["status"] == "unverified"
    assert "ar_other_entity" in row_no_prev["status_reason"]


def test_w48_abfrl_authorised_shares_rewritten_from_count_shares():
    from reality_engine.v2 import observations as obs
    page = (
        "NOTES TO THE CONSOLIDATED FINANCIAL STATEMENTS FOR THE YEAR ENDED MARCH 31, 2026\n"
        "NOTE 21 : EQUITY SHARE CAPITAL\nAuthorised share capital\nEquity share capital\n"
        "As at the end of the year\n2,03,60,00,000\n2,036.00\n"
    )
    row = _ar_r5_row(
        measure="count.shares", printed_label="As at the end of the year",
        series_title="NOTE 21 : EQUITY SHARE CAPITAL > Authorised share capital > Equity share capital",
        group_path="Authorised share capital > Equity share capital",
        value=2036000000.0, value_text="2,03,60,00,000", unit="No. of shares",
        period="As at March 31, 2025", basis="consolidated",
    )
    obs.apply_ar_row_gates([row], page, "Aditya Birla Fashion and Retail Limited")
    assert row["measure"] == "NEW:authorised_shares" and row["new_driver_node"] == "equity"


def test_w59_bmwentltd_wide_table_misaligned_is_unverified():
    """Retargeted from 'Balance as at 01 April 2025' to 'Add : Additions' (golden ckpt2#52).

    On BMWVENTLTD p85, page_words confirms all 4 'Balance as at' rows align across all 13 header columns
    (and ckpt2#52 'Balance as at 31 March 2025' is hand-graded RIGHT), whereas 'Add : Additions' omits blank
    zero cells (12 cells under a 13-column header) and remains misaligned -> unverified.
    """
    from reality_engine.v2 import observations as obs
    page = (
        "BMW VENTURES LIMITED\nNotes to the financial statements (continued)\n(Rs in lakhs)\n"
        "4 Property, plant and equipment\n"
        "Balance as at 01 April 2025\n"
        "210.00\n1,145.63\n7,596.60\n2,753.75\n176.76\n206.22\n534.90\n395.71\n199.14\n143.05\n894.71\n14,256.46\n66.62\n"
        "Add : Additions\n"
        "103.15\n189.65\n785.65\n-\n5.70\n202.99\n45.58\n16.12\n2.76\n-\n1,351.61\n3.50\n"
        "Less : Disposals/Transfer\n"
        "(1,248.78)\n(43.00)\n(25.71)\n(1,317.49)\n"
    )
    row = _ar_r5_row(
        measure="NEW:gross_block_additions_lease_hold_land", printed_label="Add : Additions",
        printed_axis="Lease Hold land", group_path="Gross block",
        value=103.15, value_text="103.15", unit="Rs in lakhs", scale=1e5, period="FY 2025-26",
    )
    obs.apply_ar_row_gates([row], page, "BMW Ventures Limited")
    assert row["status"] == "unverified" and "ar_wide_table_misaligned" in row["status_reason"]


def test_r_counter_13_18_55_related_party_subsidiaries_stay_verified():
    from reality_engine.v2 import observations as obs
    # R #13 360ONE: printed Nature of relationship = Subsidiary
    p13 = (
        "NOTES forming part of Standalone Financial Statements for the year ended March 31, 2026\n"
        "(B) Disclosure of Related Party transactions (` in crore)\n"
        "Sr no\nNature of transations\nNature of relationship\nFor the year ended March 31, 2026\nFor the year ended March 31, 2025\n"
        "6\nInter corporate deposit (ICD) taken repaid\n"
        "360 ONE Distribution Services Limited\nSubsidiary\n-\n25.00\n"
    )
    r13 = _ar_r5_row(
        measure="NEW:inter_corporate_deposit_taken_repaid",
        printed_label="360 ONE Distribution Services Limited", value=25.0, value_text="25.00",
        unit="crore", scale=1e7, period="March 31, 2025", basis="standalone",
        series_title="(B) Disclosure of Related Party transactions",
        group_path="Inter corporate deposit (ICD) taken repaid", entity_scope="subsidiary",
    )
    # R #18 ATLANTAA: printed Relationship = Stepdown Subsidiary Company
    p18 = (
        "Atlantaa Limited Notes to the Consolidated financial statements as of and for the period ended March 31, 2026\n"
        "(` in Lakhs)\nName of the Related Party / Entity\nRelationship\n31-Mar-26\n31-Mar-25\nNature of Transaction\n"
        "MORA Tollways Limited\nStepdown Subsidiary Company\nMisc advances/reimbursements paid by the company\n12.22\n"
    )
    r18 = _ar_r5_row(
        measure="NEW:miscellaneous_advances_reimbursements_paid_by_company",
        printed_label="MORA Tollways Limited", value=12.22, value_text="12.22",
        unit="₹ in Lakhs", scale=1e5, period="31-Mar-25", basis="consolidated",
        customer="MORA Tollways Limited", entity_scope="subsidiary",
    )
    # R #55 AMAGI: previous page names Step-down subsidiaries directory
    prev55 = (
        "Notes to Standalone Financial Statements for the year ended March 31, 2026\n"
        "33. Related party disclosures (a) Names of related parties and related party relationship\n"
        "Step-down subsidiaries : Amagi Media UK Private Limited, UK*\n"
        "Amagi Eastern Europe d.o.o. za usluge, Croatia*\n"
    )
    p55 = (
        "Notes to Standalone Financial Statements for the year ended March 31, 2026\n"
        "(All amounts in Indian Rupees million, unless otherwise stated)\n"
        "For the year ended March 31, 2026\nFor the year ended March 31, 2025\n"
        "Employee stock compensation and SARs expense cross charged to\n"
        "Amagi Eastern Europe d.o.o. za usluge, Croatia\n13.16\n13.00\n"
    )
    r55 = _ar_r5_row(
        measure="NEW:employee_stock_compensation_and_sars_expense_cross_charged_to",
        printed_label="Amagi Eastern Europe d.o.o. za usluge, Croatia",
        value=13.16, value_text="13.16", unit="Indian Rupees million", scale=1e6,
        period="For the year ended March 31, 2026", basis="standalone",
        series_title="(b) The transactions that have been entered into with the related parties during the year are as follows:",
        group_path="Employee stock compensation and SARs expense cross charged to",
        customer="Amagi Eastern Europe d.o.o. za usluge", entity_scope="subsidiary",
    )
    obs.apply_ar_row_gates([r13], p13, "360 ONE WAM LIMITED")
    obs.apply_ar_row_gates([r18], p18, "ATLANTAA LIMITED")
    obs.apply_ar_row_gates([r55], p55, "Amagi Media Labs Limited", previous_text=prev55)
    for r in (r13, r18, r55):
        assert (r["entity_scope"], r["status"]) == ("subsidiary", "verified"), (r["printed_label"], r["status_reason"])


def test_p_units_hundreds_thousands_and_facing_page_carried():
    from reality_engine.v2 import observations as obs
    r19 = _ar_r5_row(
        measure="NEW:securities_premium_reserve_balance", printed_label="Balance as at 31st March, 2024",
        value=1270622.0, value_text="1270622.00", unit="Rs in Hundreds", scale=1.0, period="31st March, 2024",
    )
    obs.apply_ar_row_gates([r19], "Rs in Hundreds\nBalance as at 31st March, 2024 1270622.00", "Aravali Securities & Finance Ltd")
    assert r19["scale"] == 100.0 and r19["status"] == "verified"

    r46 = _ar_r5_row(
        measure="NEW:allowance_for_doubtful_debts", printed_label="Less: Allowance for doubtful debts",
        value=0.0, value_text="0.00", period="2025-2026",
    )
    obs.apply_ar_row_gates(
        [r46],
        "Notes forming part of the financial statements as at and for the year ended March 31, 2026\n"
        "(All amounts are in thousands, except share and per share data, unless otherwise stated)\n2025-2026",
        "Ad-Manum Finance Ltd",
    )
    assert (r46["unit"], r46["scale"], r46["status"]) == ("Thousands", 1e3, "verified")

    r14 = _ar_r5_row(
        measure="NEW:total_foreign_currency_earnings", printed_label="TOTAL",
        series_title="Note No 28: The Details of Foreign Currency Earnings and Expenditure incurred by the Company are as under:",
        group_path="Earnings in Foreign Currency",
        value=229.86, value_text="229.86", period="31 March 2025",
    )
    obs.apply_ar_row_gates(
        [r14], "Note No 28: Earnings in Foreign Currency TOTAL 229.86 31 March 2025", "Aegeus Technologies Ltd",
        previous_text="(All Amounts in Indian Rupees (₹) (in Lakhs) unless otherwise stated)",
    )
    assert (r14["unit"], r14["scale"], r14["status"]) == ("Lakhs", 1e5, "verified")


# ------------------------------------------------- T-242 AR gates r6 (narrow ar_rpt_not_subsidiary & ar_other_entity)


def test_r6_rpt_company_associate_jv_transactions_and_lt_subsidiaries_including_stay_verified():
    from reality_engine.v2 import observations as obs
    # ACC: company RPT with Adani Enterprises under "other related parties" (both pre-company & counterparty-sub)
    p_acc = (
        "Notes to Consolidated financial statements for the year ended March 31, 2026\n"
        "Related Party Disclosures\n(I) Details of Transactions relating to other related parties\n"
        "Receipt of services\nAdani Enterprises Limited (Corporate cost allocation)\n91.02\n53.19\n"
    )
    for sc in ("company", "subsidiary"):
        r_acc = _ar_r5_row(
            measure="NEW:related_party_receipt_of_services",
            printed_label="Adani Enterprises Limited (Corporate cost allocation)",
            value=91.02, value_text="91.02", unit="Crores", scale=1e7,
            customer="Adani Enterprises Limited", entity_scope=sc, basis="consolidated",
        )
        obs.apply_ar_row_gates([r_acc], p_acc, "ACC Limited")
        assert (r_acc["entity_scope"], r_acc["status"]) == ("company", "verified")

    # AGL (Contech 12), A2ZINFRA (Mansi 12.91), ADVENTHTL (Bamboo loans 10,176.47), AFSL (Abans Metals (1,753.90))
    p_agl = (
        "Notes to Financial Statements for the year ended March 31, 2026\n27. Related party disclosures\n"
        "Joint Venture\nContech Logistics Solutions Private Limited\nBusiness support income\n12\n-\n"
    )
    r_agl = _ar_r5_row(
        measure="NEW:business_support_income", printed_label="Contech Logistics Solutions Private Limited",
        value=12.0, value_text="12", unit="Lakhs", scale=1e5, entity_scope="subsidiary",
    )
    obs.apply_ar_row_gates([r_agl], p_agl, "Allcargo Global Limited")
    assert (r_agl["entity_scope"], r_agl["status"]) == ("company", "verified")

    p_a2z = (
        "Notes to Standalone Financial Statements for the year ended March 31, 2026\n"
        "B. Transactions with related parties\nAssociates\n"
        "- Mansi Bijlee & Rice Mills Limited\n14.77\n12.91\n"
    )
    r_a2z = _ar_r5_row(
        measure="NEW:fund_transferred_expenses_incurred_on_behalf_of_related_party",
        printed_label="- Mansi Bijlee & Rice Mills Limited", value=12.91, value_text="12.91",
        unit="Lakhs", scale=1e5, entity_scope="subsidiary", basis="standalone",
    )
    obs.apply_ar_row_gates([r_a2z], p_a2z, "A2Z Infra Engineering Limited")
    assert (r_a2z["entity_scope"], r_a2z["status"]) == ("company", "verified")

    p_adv = (
        "Notes to Consolidated Financial Statements for the year ended March 31, 2026\n"
        "Disclosure in Respect of Major Related Party Balances\nJoint Venture\n"
        "Bamboo Hotel and Global Centre (Delhi) Private Limited\n10,176.47\n"
    )
    r_adv = _ar_r5_row(
        measure="NEW:loans_granted_net_related_party",
        printed_label="Bamboo Hotel and Global Centre (Delhi) Private Limited",
        value=10176.47, value_text="10,176.47", unit="Lakhs", scale=1e5,
        customer="Bamboo Hotel and Global Centre (Delhi) Private Limited", entity_scope="subsidiary",
    )
    obs.apply_ar_row_gates([r_adv], p_adv, "Advent Hotels International Limited")
    assert (r_adv["entity_scope"], r_adv["status"]) == ("company", "verified")

    p_afsl = (
        "Notes to the Consolidated Financial Statements for the year ended March 31, 2026\n"
        "Related party transactions\nRelationship\nMarch 31, 2026\nMarch 31, 2025\n"
        "Abans Metals Private Limited\n4\n(1,753.90)\n(1,726.79)\n"
    )
    r_afsl = _ar_r5_row(
        measure="NEW:net_loans_given_or_received_back", printed_label="Abans Metals Private Limited",
        value=-1753.90, value_text="(1,753.90)", unit="Lakhs", scale=1e5,
        entity_scope="subsidiary", basis="consolidated",
    )
    obs.apply_ar_row_gates([r_afsl], p_afsl, "Abans Financial Services Limited")
    assert (r_afsl["entity_scope"], r_afsl["customer"], r_afsl["status"]) == (
        "company", "Abans Metals Private Limited", "verified"
    )

    # LT p574: "Subsidiaries, including:" below "Joint venture:" decides nearest heading -> stays subsidiary + verified
    p_lt = (
        "Disclosure of related parties/related party transactions pursuant to Ind AS 24\n"
        "As at 31-3-2026\nAs at 31-3-2025\n"
        "₹ crore\nvi.\nImpairment loss on loans & advances recoverable\nJoint venture:\n"
        "Raykal Aluminium Company Private Limited\n0.89\n0.88\n"
        "vii.\nUnsecured loans taken (including lease finance)\nSubsidiaries, including:\n825.05\n456.70\n"
        "L&T Construction Equipment Limited\n77.75\n70.50\n"
    )
    r_lt = _ar_r5_row(
        measure="NEW:unsecured_loans_taken_including_lease_finance",
        printed_label="L&T Construction Equipment Limited", value=70.50, value_text="70.50",
        unit="crore", scale=1e7, period="31-3-2025", entity_scope="subsidiary",
    )
    obs.apply_ar_row_gates([r_lt], p_lt, "Larsen & Toubro Limited")
    assert (r_lt["entity_scope"], r_lt["status"]) == ("subsidiary", "verified")


def test_r6_other_entity_narrowed_to_statement_headings_and_keeps_own_capital_governance_and_7nr():
    from reality_engine.v2 import observations as obs
    # AMBALALSA share capital / capital management with earlier RPT/subsidiary page
    prev_rpt = (
        "Ambalal Sarabhai Enterprises Limited\nNotes to the Standalone Financial Statements for the year ended March 31, 2026\n"
        "Related Party Disclosures\nSystronics India Limited\n"
    )
    p_amb = (
        "CIN : L52100GJ1978PLC003159\nNotes to the Standalone Financial Statements for the year ended March 31, 2026\n"
        "(` in Lakhs)\nNote 37 : Capital management\nEquity share capital\n7,663.33\n7,663.33\n"
    )
    r_amb = _ar_r5_row(
        measure="equity_share_capital", printed_label="Equity share capital",
        value=7663.33, value_text="7,663.33", unit="Lakhs", scale=1e5, basis="standalone",
    )
    obs.apply_ar_row_gates([r_amb], p_amb, "Ambalal Sarabhai Enterprises Limited", previous_text=prev_rpt)
    assert (r_amb["entity_scope"], r_amb["segment"], r_amb["status"]) == ("company", "", "verified")

    # PERSISTENT investments page naming Altizon
    p_per = (
        "Notes to the Financial Statements for the year ended March 31, 2026\n"
        "Note 6: Investments\nParticulars\nAltizon Systems Private Limited\n10.50\n"
    )
    r_per = _ar_r5_row(measure="NEW:non_current_investments_other", printed_label="Altizon Systems Private Limited",
                       value=10.50, value_text="10.50", unit="Millions", scale=1e6)
    obs.apply_ar_row_gates([r_per], p_per, "Persistent Systems Limited")
    assert (r_per["entity_scope"], r_per["status"]) == ("company", "verified")

    # AIAENG CSR page with Form AOC-1 (VEGA MPS PTY LIMITED) before it
    p_aoc = "Annual Report 2025-26\nFORM NO. AOC-1\nPart - A : Subsidiaries\nVEGA MPS PTY LIMITED\n"
    p_csr = (
        "Corporate Governance Report\nFor the year ended March 31, 2026\nCSR Committee Meetings Held\n"
        "Notes to Financial Statements reference\n* Mr. Rajan R. Harivallabhdas\n2\n2\n"
    )
    r_aia = _ar_r5_row(measure="NEW:csr_committee_meetings_held", printed_label="* Mr. Rajan R. Harivallabhdas",
                       value=2.0, value_text="2")
    obs.apply_ar_row_gates([r_aia], p_csr, "AIA Engineering Limited", previous_text=p_aoc)
    assert (r_aia["entity_scope"], r_aia["status"]) == ("company", "verified"), r_aia["status_reason"]

    # ASIANTILES board attendance page & (v) KMP enterprise page with nav tabs
    p_asi = (
        "Annual Report 2025-26 253\nMarch 31, 2026\nStatutory Reports\nFinancial Statements\nCorporate Overview\n"
        "(v) Enterprises over which KMP and/or their relatives having significant influence\n"
        "Affil Vitrified Private Limited\nAmaxo Granite\n(c) Compensation of key management personnel\n(` in Lakhs)\n"
        "Board meetings held during tenure\n6\n"
    )
    r_asi = _ar_r5_row(measure="NEW:board_meetings_attended_during_tenure", printed_label="Mr. Bhaveshkumar Patel",
                       value=6.0, value_text="6")
    obs.apply_ar_row_gates([r_asi], p_asi, "Asian Granito India Limited")
    assert (r_asi["entity_scope"], r_asi["status"]) == ("company", "verified"), r_asi["status_reason"]

    # 7NR 'Limited' vs 'Ltd' and Annexure to Auditors' Report 'to the members of 7NR Retail Limited'
    p_7nr = (
        "Annexure A to Auditors' Report\nReferred to in paragraph 1\n"
        "to the members of 7NR Retail Limited on the standalone financial statements for the year ended March 31, 2026\n"
        "(Rupees in Lakhs)\nAggregate amount of Loans repayable on demand\n1,121.84\n"
    )
    r_7nr = _ar_r5_row(measure="NEW:aggregate_loans_repayable_on_demand", printed_label="Aggregate amount of Loans",
                       value=1121.84, value_text="1,121.84", unit="Rupees in Lakhs", scale=1e5, basis="standalone")
    obs.apply_ar_row_gates([r_7nr], p_7nr, "7NR Retail Ltd")
    assert (r_7nr["entity_scope"], r_7nr["segment"], r_7nr["status"]) == ("company", "", "verified")

    # Explicit other-entity statement heading still flags ar_other_entity
    p_sub_stmt = (
        "Financial Statements of GJS Hotels Limited\nBalance Sheet as at March 31, 2026\n"
        "(Rupees in Lakhs)\nTotal Assets\n4,500.00\n"
    )
    r_sub_stmt = _ar_r5_row(measure="total_assets", printed_label="Total Assets", value=4500.0, value_text="4,500.00",
                            unit="Lakhs", scale=1e5, period="As at March 31, 2026")
    obs.apply_ar_row_gates([r_sub_stmt], p_sub_stmt, "Asian Hotels (East) Limited")
    assert r_sub_stmt["entity_scope"] == "subsidiary" and r_sub_stmt["segment"] == "GJS Hotels Limited"
    assert r_sub_stmt["status"] == "unverified" and "ar_other_entity" in r_sub_stmt["status_reason"]


# ------------------------------------------------- T-242 AR gates r7 (ckpt_0006 FAIL 40/8/10/2)


def test_r7_rpt_named_person_kmp_and_bhfl_subsidiary_scope():
    from reality_engine.v2 import observations as obs
    # #3 AUTOIND / #7 AUBANK: named KMP/director inside RPT block -> customer set, unverified ar_rpt_named_person
    p_auto = (
        "Notes to Consolidated Financial Statements\nAs at March 31, 2026\n` in Lakh\n"
        "Director Sitting Fees\nKey Management Personnel (KMP)\nMrs. Rajashri Sai\n4.90\n3.90\n"
    )
    r_auto = _ar_r5_row(
        measure="NEW:director_sitting_fees", printed_label="Mrs. Rajashri Sai",
        value=4.90, value_text="4.90", unit="₹ in Lakh", scale=1e5,
        period="For the Year ended March 31, 2026", basis="consolidated",
        series_title="Notes to Consolidated Financial Statements",
        group_path="Director Sitting Fees > Key Management Personnel (KMP)",
    )
    p_au = (
        "Schedule 18: Notes forming part of the financial statements\n"
        "The Bank's related parties balances and transactions\n3. Remuneration\n(₹ in Crore)\n"
        "Year ended March 31, 2026\nYear ended March 31, 2025\n"
        "Mr. Manmohan Parnami, Company Secretary\n1.08\n0.97\nTotal\n11.14\n8.83\n"
    )
    r_au = _ar_r5_row(
        measure="NEW:remuneration", printed_label="Mr. Manmohan Parnami, Company Secretary",
        value=0.97, value_text="0.97", unit="₹ in Crore", scale=1e7,
        period="Year ended March 31, 2025", series_title="3. Remuneration",
    )
    obs.apply_ar_row_gates([r_auto], p_auto, "Autoline Industries Limited")
    obs.apply_ar_row_gates([r_au], p_au, "AU Small Finance Bank Limited", previous_text="related parties balances")
    assert r_auto["status"] == "unverified" and "ar_rpt_named_person" in r_auto["status_reason"]
    assert r_auto["customer"] == "Mrs. Rajashri Sai"
    assert r_au["status"] == "unverified" and "ar_rpt_named_person" in r_au["status_reason"]
    assert r_au["customer"] == "Mr. Manmohan Parnami, Company Secretary"

    # #36 BAJFINANCE: Table 12: BHFL's Standalone financials -> subsidiary BHFL, not company/standalone
    p_baj = "Table 12: BHFL’s Standalone financials\n(₹ in crore)\nFY2026\nProfit after tax (PAT)\n2,560\n2,163\n18%\n"
    r_baj = _ar_r5_row(
        measure="pat_growth_yoy", printed_label="Profit after tax (PAT)", printed_axis="Growth",
        series_title="Table 12: BHFL’s Standalone financials", value=18.0, value_text="18%",
        unit="%", period="FY2026", basis="standalone",
    )
    obs.apply_ar_row_gates([r_baj], p_baj, "Bajaj Finance Limited")
    assert (r_baj["entity_scope"], r_baj["segment"], r_baj["basis"], r_baj["status"]) == (
        "subsidiary", "BHFL", "", "unverified"
    )
    assert "ar_other_entity" in r_baj["status_reason"]


def test_r7_subset_as_total_duration_echo_time_junk_and_label_period():
    from reality_engine.v2 import observations as obs
    # #43 ACI other_financial_assets subset + #29 AXISBANK branches subset of outlets
    p_aci = "NOTE 6: OTHER FINANCIAL ASSETS\nAs at March 31, 2026\nb) Interest accrued on loans\nWith related parties\n3,610.75\n5,428.96\n"
    r_aci = _ar_r5_row(
        measure="other_financial_assets", printed_label="With related parties",
        printed_axis="As at March 31, 2026", segment="Non current",
        group_path="b) Interest accrued on loans", series_title="NOTE 6: OTHER FINANCIAL ASSETS",
        value=3610.75, value_text="3,610.75", unit="Rupees in Lakhs", scale=1e5, basis="standalone",
    )
    p_axis = "As at March 31, 2026, the Bank operated 6,739 banking outlets, comprising 6,265 branches and 474 BC outlets."
    r_axis = _ar_r5_row(
        measure="count.outlets", printed_label="branches", value=6265.0, value_text="6,265",
        period="As at March 31, 2026",
    )
    # #13 ICICIGI 2-hour duration echo + #34 BALTE clock time drop
    r_dur = _ar_r5_row(
        measure="NEW:hospitalisation_duration_hours", printed_label="2-hour hospitalisation",
        value=2.0, value_text="2", unit="hour", period="FY2026",
    )
    r_time = _ar_r5_row(
        measure="NEW:e_voting_period_start_time", printed_label="The e-voting period commences",
        value=9.0, value_text="09:00 A.M.", unit="", period="7 August 2026",
    )
    # #42 ANTHEM dispute tax year in label while column is As at March 31, 2026
    p_ant = "40. Contingent Liabilities\nAs at March 31, 2026\nGoods and Service Tax: FY 2019-20-Bengaluru*\n3.13\n"
    r_ant = _ar_r5_row(
        measure="NEW:goods_and_service_tax_contingent_liability",
        printed_label="Goods and Service Tax: FY 2019-20-Bengaluru*",
        printed_axis="As at March 31, 2026", value=3.13, value_text="3.13",
        unit="Indian Rupees Million", scale=1e6, period="FY 2019-20",
    )
    rows = [r_aci, r_axis, r_dur, r_time, r_ant]
    obs.apply_ar_row_gates(rows, f"{p_aci}\n{p_axis}\n{p_ant}\nFY2026 7 August 2026 2-hour hospitalisation", "")
    assert r_time not in rows
    assert r_aci["status"] == "unverified" and "ar_subset_as_total" in r_aci["status_reason"]
    assert r_axis["status"] == "unverified" and "ar_subset_as_total" in r_axis["status_reason"]
    assert r_dur["status"] == "unverified" and "ar_not_a_figure" in r_dur["status_reason"]
    assert r_ant["status"] == "unverified" and "ar_period_from_text_column" in r_ant["status_reason"]


def test_r7_units_relative_period_prose_standalone_and_unlabelled():
    from reality_engine.v2 import observations as obs
    # #28 ANSINDUS "Amount in '00'" -> Hundreds 100.0
    r_ans = _ar_r5_row(measure="NEW:interest_on_esic", printed_label="Interest on ESIC",
                       value=142.52, value_text="142.52", period="31 March, 2025")
    obs.apply_ar_row_gates([r_ans], "Note- 28 Other Expenses Amount in '00'\n31 March, 2025\nInterest on ESIC 142.52", "")
    assert (r_ans["unit"], r_ans["scale"], r_ans["status"]) == ("Hundreds", 100.0, "verified")

    # #20 BEEZAASAN inline currency scale fallback ("Rs. 5993.40 Lakh ... Rs. 5233.66 lakhs")
    r_bee = _ar_r5_row(measure="NEW:total_ipo_proceeds_unutilised", printed_label="Total",
                       series_title="30. The Statement of Utilisation of IPO Net Proceeds as on March 31, 2026 Is as Under",
                       value=1994.45, value_text="1994.45", period="as at 31.03.2026")
    obs.apply_ar_row_gates(
        [r_bee],
        "aggregating to Rs. 5993.40 Lakh. Received Rs. 5233.66 lakhs.\nas at 31.03.2026\nTotal 1994.45",
        "",
    )
    assert (r_bee["unit"], r_bee["scale"], r_bee["status"]) == ("Lakhs", 1e5, "verified")

    # Counter: NEW:return_on_investment never inherits an inline money scale ('AUTOINT' ckpt6 #40)
    r_roi = _ar_r5_row(measure="NEW:return_on_investment", printed_label="Return on Investment",
                       value=0.14, value_text="0.14", period="31st March 2026")
    obs.apply_ar_row_gates(
        [r_roi],
        "Rs. 500.00 Lakhs and Rs. 120.00 Lakhs\n31st March 2026\nReturn on Investment 0.14",
        "",
    )
    assert (r_roi["unit"], r_roi["scale"], r_roi["status"]) == ("", 1.0, "verified")

    # #27 AMBIKCO "the previous year" -> FY2024-25
    r_amb = _ar_r5_row(measure="NEW:export_turnover", printed_label="Export turnover",
                       value=49545.39, value_text="Rs.49,545.39 Lakhs", unit="Rs. Lakhs", scale=1e5,
                       period="the previous year")
    obs.apply_ar_row_gates([r_amb], "FY 2025-26\nExport turnover Rs.49,545.39 Lakhs in the previous year", "")
    assert (r_amb["period"], r_amb["status"]) == ("FY2024-25", "verified")

    # #38 ABLBL prose "operating as a standalone entity" -> basis cleared
    r_abl = _ar_r5_row(measure="revenue.value", printed_label="Lifestyle Brands",
                       value=7154.0, value_text="₹7,154", unit="Cr", scale=1e7,
                       period="FY2025-26", basis="standalone", segment="Lifestyle Brands")
    obs.apply_ar_row_gates(
        [r_abl],
        "Financial Performance Highlights:\nFY 2025-26 transition to operating as a standalone entity.\n"
        "Lifestyle Brands reported revenue of ₹7,154 Cr",
        "",
    )
    assert r_abl["basis"] == ""

    # #6 5PAISA money unit on count measure + #35 ABBOTINDIA unlabelled series
    r_5p = _ar_r5_row(measure="NEW:social_media_followers", printed_label="Instagram",
                      value=71000.0, value_text="71,000", unit="Crores", scale=1e7, period="FY22")
    r_abb = _ar_r5_row(measure="NEW:unlabelled_financial_series_7", printed_label="",
                       value=58.0, value_text="58", unit="H Crores", scale=1e7, period="2021")
    obs.apply_ar_row_gates([r_5p, r_abb], "FY22 2021 Instagram 71,000 58", "")
    assert r_5p["status"] == "unverified" and "ar_unit_unknown" in r_5p["status_reason"]
    assert r_abb["status"] == "unverified" and "ar_unlabelled_row" in r_abb["status_reason"]

    # Counters for ar_rpt_named_person: AVG KMP RPT balance & auditors_remuneration stay verified
    r_avg = _ar_r5_row(measure="NEW:related_party_balance", printed_label="Shyam Sunder Soni",
                       value=2.42, value_text="2.42", unit="INR lakhs", scale=1e5,
                       period="31 March 2026",
                       group_path="Key management personnel (KMP) and its relatives")
    r_aud = _ar_r5_row(measure="NEW:auditors_remuneration", printed_label="Statutory Audit Fees",
                       value=14.50, value_text="14.50", unit="INR lakhs", scale=1e5,
                       period="FY 2025-26", group_path="As auditor :")
    obs.apply_ar_row_gates(
        [r_avg, r_aud],
        "Related party balances\nINR lakhs\n31 March 2026 FY 2025-26\n"
        "Shyam Sunder Soni 2.42\nStatutory Audit Fees 14.50",
        "",
    )
    assert r_avg["status"] == "verified" and "ar_rpt_named_person" not in r_avg.get("status_reason", "")
    assert r_aud["status"] == "verified" and "ar_rpt_named_person" not in r_aud.get("status_reason", "")


# ------------------------------------------------- T-242 AR gates r8 (7 newly-broken RIGHT rows)


def _wide_words_row(y: float, label_words: list[tuple[float, float, str]],
                    cells: list[tuple[float, float, str]]) -> list[tuple[float, float, float, float, str]]:
    out = [(x0, y, x1, y + 8.0, txt) for x0, x1, txt in label_words]
    out.extend((x0, y, x1, y + 8.0, txt) for x0, x1, txt in cells)
    return out


def test_r8_wide_table_aligned_movement_rows_pass_while_uneven_rows_fail():
    """Class A: aligned 13-col PPE balance rows & wrapped-date 9-col equity rows stay verified; uneven rows fail."""
    from reality_engine.v2 import observations as obs

    # Positive 1: BMWVENTLTD p85 Balance as at 31 March 2025 (ckpt2#52) & Balance as at 01 April 2025 aligned across 13 cols
    ppe_page = (
        "BMW VENTURES LIMITED\n(Rs in lakhs)\n4 Property, plant and equipment\nGross block\n"
        "Balance as at 31 March 2025\n"
        "210.00\n1,145.63\n7,596.60\n2,753.75\n176.76\n206.22\n534.90\n395.71\n199.14\n143.05\n894.71\n14,256.46\n66.62\n"
        "Balance as at 01 April 2025\n"
        "210.00\n1,145.63\n7,596.60\n2,753.75\n176.76\n206.22\n534.90\n395.71\n199.14\n143.05\n894.71\n14,256.46\n66.62\n"
        "Add : Additions\n"
        "103.15\n189.65\n785.65\n-\n5.70\n202.99\n45.58\n16.12\n2.76\n-\n1,351.61\n3.50\n"
        "Less : Disposals/Transfer\n(1,248.78)\n(43.00)\n(25.71)\n(1,317.49)\n"
    )
    cols_x = [(124, 153), (159, 185), (200, 224), (229, 268), (278, 303), (311, 339), (348, 369),
              (375, 398), (406, 432), (436, 457), (462, 491), (495, 531), (536, 555)]
    hdr_names = ["Lease", "Free", "Buildings", "Plant", "Solar", "Fittings", "Vehicles",
                 "Office", "Electrical", "Computers", "Rental", "Total", "Software"]
    words = [(75.0, 105.0, 96.0, 113.0, "Description")]
    words.extend((x0, 105.0, x1, 113.0, nm) for (x0, x1), nm in zip(cols_x, hdr_names))
    vals_13 = ["210.00", "1,145.63", "7,596.60", "2,753.75", "176.76", "206.22", "534.90",
               "395.71", "199.14", "143.05", "894.71", "14,256.46", "66.62"]
    words.extend(_wide_words_row(
        138.0, [(50.0, 64.0, "Balance"), (65.0, 69.0, "as"), (70.0, 74.0, "at"), (75.0, 79.0, "31"),
                (80.0, 92.0, "March"), (93.0, 102.0, "2025")],
        [(x0 + 4.0, x1, v) for (x0, x1), v in zip(cols_x, vals_13)],
    ))
    words.extend(_wide_words_row(
        152.0, [(50.0, 64.0, "Balance"), (65.0, 69.0, "as"), (70.0, 74.0, "at"), (75.0, 79.0, "01"),
                (80.0, 92.0, "April"), (93.0, 102.0, "2025")],
        [(x0 + 4.0, x1, v) for (x0, x1), v in zip(cols_x, vals_13)],
    ))
    vals_12 = ["103.15", "189.65", "785.65", "-", "5.70", "202.99", "45.58", "16.12", "2.76", "-", "1,351.61", "3.50"]
    words.extend(_wide_words_row(
        166.0, [(50.0, 57.0, "Add"), (58.0, 59.0, ":"), (60.0, 77.0, "Additions")],
        [(x0 + 4.0, x1, v) for (x0, x1), v in zip(cols_x[1:], vals_12)],
    ))
    r_land = _ar_r5_row(
        measure="NEW:gross_block_free_hold_land", printed_label="Balance as at 31 March 2025",
        printed_axis="Free Hold land", group_path="Gross block",
        value=1145.63, value_text="1,145.63", unit="Rs in lakhs", scale=1e5, period="31 March 2025",
        region="163,138,185,146",
    )
    r_rental = _ar_r5_row(
        measure="NEW:gross_block_equipments_for_rental", printed_label="Balance as at 01 April 2025",
        printed_axis="Equipments for Rental", group_path="Gross block",
        value=894.71, value_text="894.71", unit="Rs in lakhs", scale=1e5, period="01 April 2025",
        region="466,152,491,160",
    )
    r_add = _ar_r5_row(
        measure="NEW:gross_block_additions", printed_label="Add : Additions",
        printed_axis="Free Hold land", group_path="Gross block",
        value=103.15, value_text="103.15", unit="Rs in lakhs", scale=1e5, period="FY 2025-26",
        region="163,166,185,174",
    )
    obs.apply_ar_row_gates([r_land, r_rental, r_add], ppe_page, "BMW Ventures Limited", words=words)
    assert r_land["status"] == "verified", r_land["status_reason"]
    assert r_rental["status"] == "verified", r_rental["status_reason"]
    assert r_add["status"] == "unverified" and "ar_wide_table_misaligned" in r_add["status_reason"]

    # Positive 2: ANANDRATHI p215 wrapped date "Balance as at March\n31, 2026" has 9 cells, not 11
    eq_page = (
        "Ind AS Consolidated Statement of Changes in Equity\n(₹ in Lakhs)\n"
        "Profit for the year\n-\n-\n39,591.15\n-\n-\n-\n-\n39,591.15\n152.91\n"
        "Total\n249.54\n3,295.94\n1,01,861.32\n-\n-\n(576.80)\n(2,075.68)\n1,02,772.83\n1,520.58\n"
        "Less : Dividend Paid\n-\n-\n(10,792.68)\n-\n-\n-\n-\n(10,792.68)\n-\n"
        "Balance as at March\n31, 2026\n-\n3,295.94\n91,068.64\n3,933.79\n-\n(576.80)\n(2,075.68)\n95,664.39\n1,370.10\n"
    )
    r_eq = _ar_r5_row(
        measure="NEW:movement_in_non_controlling_interest_due_to_change_in_shareholding",
        printed_label="Balance as at March 31, 2026",
        printed_axis="Movement in Non Controlling Interest due to change in Shareholding",
        value=-2075.68, value_text="(2,075.68)", unit="₹ in Lakhs", scale=1e5,
        period="March 31, 2026", basis="consolidated",
    )
    obs.apply_ar_row_gates([r_eq], eq_page, "Anand Rathi Wealth Limited")
    assert r_eq["status"] == "verified", r_eq["status_reason"]


def test_r8_non_money_measures_abstain_from_scale_and_no_multipage_note_fallback():
    """Class B: non-money NEW measures abstain from money scales; note_fallback stays current + facing page only."""
    import tempfile
    from pathlib import Path
    from reality_engine.v2 import observations as obs

    # Positive 1: INDIGO life-in-years with new_driver_node='equity' abstains on (Rupees in millions...)
    r_life = _ar_r5_row(
        measure="NEW:weighted_average_remaining_life_of_options_outstanding",
        printed_label="ESOS 2023", printed_axis="As at 31 March 2026",
        series_title="40. Share-based payment arrangements (Contd..)",
        value=4.89, value_text="4.89", period="As at 31 March 2026",
        basis="standalone", new_driver_node="equity",
    )
    # Positive 2: ASRL capital_gearing_ratio with new_driver_node='debt' abstains on (Rs. in Lakhs)
    r_gear = _ar_r5_row(
        measure="NEW:capital_gearing_ratio",
        printed_label="Capital Gearing Ratio", printed_axis="Year ended March 31, 2026",
        series_title="Key ratio of the company are as under:",
        value=0.01, value_text="0.01", period="Year ended March 31, 2026",
        new_driver_node="debt",
    )
    # Positive 3: conversion_period (years) abstains; Negative: previous_period & ageing_1_to_2_years inherit Lakhs
    r_conv = _ar_r5_row(
        measure="NEW:ccd_conversion_period", printed_label="Conversion period",
        value=3.0, value_text="3", period="As at 31 March 2026", new_driver_node="debt",
    )
    r_tax_prev = _ar_r5_row(
        measure="NEW:tax_related_to_previous_period", printed_label="Tax related to previous period",
        value=12.5, value_text="12.50", period="FY 2025-26", new_driver_node="cost",
    )
    r_age = _ar_r5_row(
        measure="NEW:trade_payables_others_1_2_years", printed_label="(ii) Others",
        value=45.0, value_text="45.00", period="31 March 2026", new_driver_node="working_capital",
    )
    obs.apply_ar_row_gates([r_life], "(Rupees in millions, except for share data)\nESOS 2023 4.89", "InterGlobe Aviation Limited")
    obs.apply_ar_row_gates([r_gear, r_conv, r_tax_prev, r_age], "(Rs. in Lakhs)\nCapital Gearing Ratio 0.01", "Add-Shop ERetail Ltd")
    assert (r_life["unit"], r_life["scale"]) == ("", 1.0)
    assert (r_gear["unit"], r_gear["scale"]) == ("", 1.0)
    assert (r_conv["unit"], r_conv["scale"]) == ("", 1.0)
    assert (r_tax_prev["unit"], r_tax_prev["scale"]) == ("Lakhs", 1e5)
    assert (r_age["unit"], r_age["scale"]) == ("Lakhs", 1e5)

    # Multi-page note_fallback beyond page - 1 must not propagate (AMWILL p129 vs p127)
    import sqlite3
    with tempfile.TemporaryDirectory() as tmp:
        dbp = Path(tmp) / "store.db"
        con = sqlite3.connect(dbp)
        con.execute("CREATE TABLE doc_page (doc_key TEXT, page INTEGER, text TEXT)")
        con.execute("INSERT INTO doc_page VALUES ('d1', 127, '(All Amount in Indian Rupees and in lakhs)')")
        con.execute("INSERT INTO doc_page VALUES ('d1', 128, 'Transactions with related parties')")
        con.execute("INSERT INTO doc_page VALUES ('d1', 129, 'Advance salary 0.30')")
        con.commit()
        con.close()
        nf, _ = obs._ar_note_context(dbp, "d1", 129, "Advance salary 0.30", "Transactions with related parties", "Amwill")
        assert nf is None


def test_r8_ar_does_not_inherit_deck_basis_while_heading_basis_works():
    """Class C: deck_basis never applies to annual_report documents; heading_basis still sets AR basis."""
    import sqlite3
    import tempfile
    from pathlib import Path
    from reality_engine.v2 import observations as obs

    # Positive: recheck_db on an annual_report with incidental 'consolidated' prose leaves unheaded tables unbased
    with tempfile.TemporaryDirectory() as tmp:
        store_db = Path(tmp) / "ar_store.db"
        scon = sqlite3.connect(store_db)
        scon.execute("CREATE TABLE company (symbol TEXT, name TEXT)")
        scon.execute("CREATE TABLE doc (doc_key TEXT, symbol TEXT, doc_type TEXT, title TEXT, known_at TEXT)")
        scon.execute("CREATE TABLE doc_page (doc_key TEXT, page INTEGER, text TEXT)")
        scon.execute("INSERT INTO company VALUES ('ARCEEIN', 'Arcee Industries Ltd')")
        scon.execute("INSERT INTO doc VALUES ('ar1', 'ARCEEIN', 'annual_report', 'Annual Report 2025-26', '2026-09-08')")
        p18_txt = "DIRECTORS REPORT\nFINANCIAL HIGHLIGHTS\n(Rs. in Lacs)\n2025-2026\nBalance brought forward (365.26)"
        p19_txt = "Notes to Consolidated Financial Statements\n(Rs. in Lacs)\n2025-2026\nRevenue 100.00"
        scon.execute("INSERT INTO doc_page VALUES ('ar1', 9, 'The consolidated scrutinizer report shall be placed on website.')")
        scon.execute("INSERT INTO doc_page VALUES ('ar1', 18, ?)", (p18_txt,))
        scon.execute("INSERT INTO doc_page VALUES ('ar1', 19, ?)", (p19_txt,))
        scon.commit()
        scon.close()
        obs.deck_basis.cache_clear()
        con = obs.create_db(":memory:")
        r18 = obs.build_observations(
            symbol="ARCEEIN", doc_key="ar1", page=18, known_at="2026-09-08", page_text=p18_txt,
            reply_rows=[{"measure": "NEW:balance_brought_forward", "printed_label": "Balance brought forward",
                         "printed_axis": "2025-2026", "series_title": "FINANCIAL HIGHLIGHTS",
                         "value_text": "(365.26)", "unit": "Rs. in Lacs", "period": "2025-2026",
                         "new_definition": "Balance brought forward", "new_driver_node": "none"}],
        )
        r19 = obs.build_observations(
            symbol="ARCEEIN", doc_key="ar1", page=19, known_at="2026-09-08", page_text=p19_txt,
            reply_rows=[{"measure": "revenue.value", "printed_label": "Revenue",
                         "printed_axis": "2025-2026", "series_title": "Notes to Consolidated Financial Statements",
                         "value_text": "100.00", "unit": "Rs. in Lacs", "period": "2025-2026"}],
        )
        obs.write_rows(con, r18)
        obs.write_rows(con, r19)
        stats = obs.recheck_db(con, [str(store_db)])
        got = {pg: (b, bs) for pg, b, bs in con.execute("SELECT page, basis, basis_source FROM observation ORDER BY page")}
        con.close()
        assert got[18] == ("", "")
        assert got[19] == ("consolidated", "page_heading")
        assert stats["basis_deck"] == 0



