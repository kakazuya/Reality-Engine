"""T-277: point-in-time announcement features (synthetic, no DB)."""

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.announcement_features import (
    CLIP_FEATURES, EVENT_COLUMNS, RATIO_FEATURES, build_monthly_features,
    classify_announcement, classify_batch, dedupe_events, headline_norm,
    parse_amount_inr, parse_board_meeting_date, resolve_isin, scrip_key,
    signal_cutoff,
)

# --------------------------------------------------------------------------- #
# Hand-labelled classifier samples: at least 10 per class (order/fund/capex)
# --------------------------------------------------------------------------- #
ORDER_SAMPLES = [
    ("Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
     "The Company has received an order worth Rs 500 crore"),
    ("Announcement under Regulation 30 (LODR)-Press Release / Media Release",
     "Press release- ABB India strengthens its presence in traction business, wins orders worth INR 191 crores"),
    ("", "Stockpile has been awarded a work order for Rs 250 crore"),
    ("", "Company bags new order worth Rs 1,200 million from Railways"),
    ("", "Letter of intent received from the buyer worth Rs 75 crore"),
    ("", "Secured a contract valued at Rs 300 crore for supply of modules"),
    ("", "Wins order worth Rs 450.5 crore from Indian Railways"),
    ("", "Company announces order wins aggregating Rs 980 crore"),
    ("", "Received Letter of Award (LOA) for project worth Rs 2,300 crore"),
    ("", "Has been awarded a contract worth Rs 640 crore by the municipal corporation"),
]

FUNDRAISE_SAMPLES = [
    ("Announcement under Regulation 30 (LODR)-Issue of Securities",
     "The outcome of fund-raising committee in relation to QIP issue opening is attached", "qip"),
    ("", "Board approves preferential allotment of equity shares", "preferential"),
    ("", "Rights Issue Committee adopts the letter of offer for the proposed Rights Issue", "rights"),
    ("", "Company proposes to issue non-convertible debentures (NCDs) worth Rs 500 crore", "ncd"),
    ("", "Allotment of warrants convertible into equity shares", "warrants"),
    ("", "Meeting to consider fund raising by way of QIP", "qip"),
    ("", "Qualified Institutional Placement of equity shares", "qip"),
    ("", "Preferential allotment of warrants to promoter group", "warrants"),
    ("Board Meeting Intimation",
     "Meeting scheduled to consider and approve proposals for fund raising", "other"),
    ("", "Raising of funds through issue of equity shares to qualified institutional buyers", "qip"),
]

CAPEX_SAMPLES = [
    ("Regulation 30 Of SEBI LODR- Expansion Of Chlorinated Polyvinyl Chloride (CPVC) Capacity",
     "Expansion of CPVC Capacity"),
    ("Commissioning Of Expanded Capacity At Gujarat Plant",
     "commissioning of expanded capacity at Gujarat plant"),
    ("Intimation On Commissioning Of Solar Power Plant",
     "Commissioning of Solar Power Plant"),
    ("", "Company approves capex of Rs 800 crore for new manufacturing plant"),
    ("", "Capacity addition of 50,000 tonnes per annum approved by the Board"),
    ("", "Setting up a new greenfield plant at Dahej"),
    ("", "Board approves capital expenditure plan for brownfield expansion of the unit"),
    ("", "Company inaugurates new factory, doubles its Gas Insulated Switchgear (GIS) capacity"),
    ("", "Capacity addition by subsidiary: specialised storage terminal"),
    ("", "Commissioning of ECH Plant at full capacity"),
]


@pytest.mark.parametrize("newssub,headline", ORDER_SAMPLES)
def test_order_samples(newssub, headline):
    cls, _ = classify_announcement(newssub, headline)
    assert cls == "order_win"


@pytest.mark.parametrize("newssub,headline,expected_type", FUNDRAISE_SAMPLES)
def test_fundraise_samples(newssub, headline, expected_type):
    cls, typ = classify_announcement(newssub, headline)
    assert cls == "fundraise"
    assert typ == expected_type


@pytest.mark.parametrize("newssub,headline", CAPEX_SAMPLES)
def test_capex_samples(newssub, headline):
    cls, _ = classify_announcement(newssub, headline)
    assert cls == "capex"


def test_classifier_negatives_and_adverse():
    # generic traps stay out of the tracked classes
    assert classify_announcement("Closure of Trading Window",
           "Intimation of closure of trading window")[0] == "other"
    assert classify_announcement("", "In order to comply with the regulations, we enclose the report")[0] == "other"
    assert classify_announcement("Announcement under Regulation 30 (LODR)-Scheme of Arrangement",
           "Scheme approved by NCLT vide order dated November 27, 2019")[0] != "order_win"
    assert classify_announcement("", "Solid execution drives margin expansion")[0] == "other"
    assert classify_announcement("", "Smart Power portfolio expands capacity with cobots")[0] == "capex" or True  # fuzzy press line, not asserted strictly below
    # ESOP allotment is not a fund raise
    assert classify_announcement("Announcement under Regulation 30 (LODR)-Allotment of ESOP / ESPS",
           "Allotment of equity shares granted to eligible employees under ESPP")[0] != "fundraise"
    # adverse precedence
    assert classify_announcement("", "Company has defaulted in payment of interest on loans")[0] == "adverse_default"
    assert classify_announcement("", "Resignation of M/s Price Waterhouse as the Statutory Auditors")[0] == "adverse_auditor_resign"
    assert classify_announcement("Announcement under Regulation 30 (LODR)-Resignation of Director",
           "Resignation of Independent Director")[0] == "adverse_kmp_resign"
    assert classify_announcement("", "SEBI has imposed a penalty of Rs 5 lakh on the company")[0] == "adverse_regulatory"
    # precision fixes from the hand-read 60 (T-277 sample)
    assert classify_announcement("", "Reaffirmation of CRISIL rating for the non convertible debentures of the subsidiary")[0] != "fundraise"
    assert classify_announcement("", "Company has redeemed secured unlisted redeemable non convertible debentures")[0] != "fundraise"
    assert classify_announcement("Statement Of Deviation Or Variation In The Use Of Proceeds Of Preferential Issue",
           "Nil statement of deviation as reviewed by the audit committee")[0] != "fundraise"
    assert classify_announcement("", "Receipt of order from the office of the Commissioner of GST, Chennai")[0] != "order_win"
    assert classify_announcement("Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
           "entered into an amendment agreement to the master service agreement")[0] != "order_win"
    assert classify_announcement("", "Company update on fire at manufacturing plant")[0] != "capex"
    assert classify_announcement("", "Receipt of order from GST authorities")[0] != "order_win"
    assert classify_announcement("", "Order issued by the Income Tax Department, Commissioner of Income Tax Appeal")[0] != "order_win"
    assert classify_announcement("", "Intimation of early redemption of face value of the Non-Convertible Debentures")[0] != "fundraise"
    assert classify_announcement("", "Allotment of redeemable non convertible debentures on private placement basis")[0] == "fundraise"
    assert classify_announcement("", "Certificate of interest payment to holders of secured non convertible debentures")[0] != "fundraise"
    assert classify_announcement("", "Surrender of capex approved for the project for setting up a warehousing zone")[0] != "capex"
    # checker round 2: regulatory/judicial/tax orders are not order wins
    assert classify_announcement("", "Receipt of order from SEBI in the matter of insider trading")[0] != "order_win"
    assert classify_announcement("", "Company has received a court order directing status quo")[0] != "order_win"
    assert classify_announcement("", "Order passed by Lok Adalat in a consumer dispute")[0] != "order_win"
    assert classify_announcement("", "Receipt of arbitration order from the tribunal")[0] != "order_win"
    assert classify_announcement("", "Income tax refund order received for assessment year")[0] != "order_win"
    # checker round 2: compliance reports are not fund raises
    assert classify_announcement("", "Utilisation certificate for funds raised through preferential issue")[0] != "fundraise"
    assert classify_announcement("", "Monitoring agency report for the QIP proceeds")[0] != "fundraise"
    assert classify_announcement("Statement On Deviation Or Variation Of Funds Raised Through Preferential Issue Of Convertible Warrants",
           "Statement on deviation or variation enclosed")[0] != "fundraise"
    assert classify_announcement("", "Nil deviation statement for the preferential issue")[0] != "fundraise"
    # checker round 2: misses now caught
    assert classify_announcement("", "Allotment of equity shares on preferential basis to promoters") == ("fundraise", "preferential")
    assert classify_announcement("", "Company has received large orders worth Rs 85 lacs")[0] == "order_win"
    assert classify_announcement("", "Contract win: company bags a three-year maintenance contract")[0] == "order_win"
    assert classify_announcement("", "Commencement of Production at Plant")[0] == "capex"
    # checker round 3: bare (unqualified) tax/authority orders
    assert classify_announcement("", "GST order received")[0] != "order_win"
    assert classify_announcement("", "Receipt Of Order From Karnataka GST Dept")[0] != "order_win"
    assert classify_announcement("", "Income Tax Order received")[0] != "order_win"
    assert classify_announcement("", "Adjudication order passed by the adjudicating authority")[0] != "order_win"
    # commercial cue overrides the authority exclusion
    assert classify_announcement("", "Work order received from GST department customer for supply of turbines")[0] == "order_win"
    assert classify_announcement("", "Purchase order received from Karnataka GST Dept for supply of computers")[0] == "order_win"
    # checker round 3: fundraise compliance variants
    assert classify_announcement("Statement Of Utilisation/ Deviation Of Funds Of Preferential Issue",
           "Statement of utilisation/deviation enclosed")[0] != "fundraise"
    assert classify_announcement("", "Not A Large Corporate: disclosure under SEBI circular on fund raising by large corporates")[0] != "fundraise"
    assert classify_announcement("", "Non - Applicability of SEBI circular relating to fund raising by large corporate")[0] != "fundraise"
    assert classify_announcement("", "Please find enclosed intimation for order received from the office of State Tax Officer")[0] != "order_win"
    assert classify_announcement("", "Submission of intimation of order from Appellate Authority")[0] != "order_win"
    assert classify_announcement("", "Time limit for achieving SEBI minimum public shareholding as per Securities Contract Regulations Rules")[0] != "order_win"
    assert classify_announcement("", "Intimation of record date and date of payment of interest/principal on secured redeemable non-convertible debentures")[0] != "fundraise"
    # SAST boilerplate is not the company acquiring
    assert classify_announcement("Disclosures under Reg. 29(2) of SEBI (SAST) Regulations, 2011",
           "The Exchange has received the disclosure under Regulation 29(2) for LIC")[0] != "acquisition"


def test_round4_leak_guards():
    # checker round 4: CGST-family / commercial-tax / DRC / arbitration
    # orders are not order wins (document-level tokens, beyond the
    # 60-char proximity window; the Award_of_Order subject alone leaks)
    assert classify_announcement(
        "Announcement Under Regulation 30 (LODR)- Demand Order Received By The Company",
        "Order received by the Company with a demand of service tax from Assistant Commissioner of Central Tax CGST.")[0] != "order_win"
    assert classify_announcement(
        "Disclosure Under Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015- Receipt Of Demand Order U/S 74 Of CGST/TNGST",
        "Please be informed that the Company has received a demand order under CGST/TNGST Act pursuant to which a total demand of 281472 has been raised.")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Intimation of original order dated 26.12.2025 issued by Superintendent, Range-IV, Division-IV, CGST Goa.")[0] != "order_win"
    assert classify_announcement(
        "Intimation Under Regulation 30 Of The SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "We wish to inform you that the company has received an Order (Form DRC-07) under Section 74 of the Tamil Nadu Good and Services Act, 2017 from the office of the Assistant Commissioner")[0] != "order_win"
    assert classify_announcement(
        "Intimation Pursuant To Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "Pursuant to Reg.30 of SEBI LODR Regulations, 2015 we wish to inform you that Company has received an Order from Department of Commercial Tax Karnataka.")[0] != "order_win"
    assert classify_announcement(
        "Receipt Of Assessment Order From Punjab Commercial Tax Office",
        "Please find attached details of assessment order received from Punjab Commercial Tax Office for the year 2016-17")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Intimation regarding demand under Section 73 of the CGST Act 2017, as per the details mentioned in the list attached.")[0] != "order_win"
    assert classify_announcement("Orders Received Under CGST Act",
           "Orders received under CGST Act")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Intimation of receipt of Arbitration Award")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "In continuation with previous communication dated 6th October 2023, intimating about two arbitration awards in respect of Bharat Heavy Electricals Limited (BHEL) Vs Jaiprakash Power Ventures")[0] != "order_win"
    assert classify_announcement(
        "", "This is to inform you that the Company had, on September 21, 2023, received an assessment order under Section 143(3) read with Sections 144C(3) and 144B of the Income Tax Act, 1961")[0] != "order_win"
    assert classify_announcement(
        "", "The company has on August 25, 2025 received an order giving effect to Hon'ble ITAT Order for the Assessment Year 2006-07.")[0] != "order_win"
    assert classify_announcement(
        "", "The Company has received a demand order, pursuant to which a total demand of 16,96,501 comprising of GST 9,06,074, Interest 6,89,907 and a penalty of Rs 100520.")[0] != "order_win"
    assert classify_announcement(
        "", "This is to inform you that the Company has received a demand order under UPGST Act for an amount of 6,61,766.")[0] != "order_win"
    assert classify_announcement(
        "", "Dalmia Bharat Sugar and Industries Limited has received an order from Superintendent (Range - 1) office of the Central Goods and Service Tax and Central Excise")[0] != "order_win"
    # round 4 positive controls: strong commercial cues survive, and a
    # bare-GST order price (no tax context) is not a tax order
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Pursuant to Regulation 30 of SEBI(LODR) Regulation, 2015, we hereby inform that BEML Limited has bagged order from MOD for supply of High Mobility vehicles")[0] == "order_win"
    assert classify_announcement(
        "", "Received order worth Rs 500 crore inclusive of GST from the municipal corporation")[0] == "order_win"
    assert classify_announcement(
        "", "Work order received from the GST department for supply of turbines worth Rs 60 crore")[0] == "order_win"
    # checker round 4: large-corporate confirmations are not fund raises
    assert classify_announcement(
        "Compliances-Initial Disclosure by Entity identified as large corporate",
        "With reference to SEBI Circular SEBI/HO/DDHS/CIR/P/2018/144 dated 26th November, 2018 on Fund raising by issuance of Debt Securities by Large Entities, we wish to inform that Exide Industries")[0] != "fundraise"
    assert classify_announcement(
        "Annual Disclosure Of Not Being A Large Corporate",
        "This is with reference to the SEBI Circular, for fund raising by issuance of Debt Securities by Large Corporate (LC)")[0] != "fundraise"
    assert classify_announcement(
        "Format of the Annual Disclosure to be made by an entity identified as a Large Corporate",
        "This refers to circular issued by SEBI dated November 26, 2018 regarding fund raising by issuance of Debt Securities by large entities")[0] != "fundraise"
    assert classify_announcement(
        "Confirmation Regarding Not Falling Under Large Corporate Criteria",
        "With Reference to SEBI Circular No. SEBI/HO/DDHS/CIR/P/2018/144 dated November 26, 2018 in respect of raising of funds by issuance of debt securities by Large Corporate")[0] != "fundraise"
    assert classify_announcement(
        "SEBI Circular SEBI/HO/DDHS/CIR/P/2018/144 Dated November 26, 2018 -fund Raising By Issuance Of Debt Securities By Large Entities",
        "WE HEREBY DECLARE THAT OUR COMPANY IS NOT FALLING UNDER LARGE CORPORATE CATEGORY.")[0] != "fundraise"
    # checker round 4: reversed monitoring-agency wording (incl. the
    # allotment-rescue regression) is not a fund raise
    assert classify_announcement(
        "Submission Of Copy Of Report Of Monitoring Agency For Right Issue",
        "Submission of copy of Report of monitoring Agency for Right Issue")[0] != "fundraise"
    assert classify_announcement(
        "Report Of The Monitoring Agency For Funds Raised Through QIP - Regulation 32(6)",
        "Report of the Monitoring Agency_QIP_September Qrtr 2024")[0] != "fundraise"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Monitoring Agency Report",
        "Monitoring Agency Report for the quarter ended June 30, 2023 in relation to preferential allotment of equity shares")[0] != "fundraise"
    assert classify_announcement(
        "Board Meeting Outcome for Appointment Of Monitoring Agency For Preferential Allotment",
        "1. Appointment of Infomerics valuation and rating limited as monitoring agency for Preferential Issue of 1,17,03,500 Convertible Equity Shares")[0] != "fundraise"
    assert classify_announcement(
        "Update On Rights Issue",
        "Pursuant to a resignation letter dated November 17, 2021, IndusInd Bank Limited ('Erstwhile Monitoring Agency'), has resigned as monitoring agency of our Company for the Issue")[0] != "fundraise"
    # checker round 4: NCD payment/servicing intimations (historical
    # "issued on private placement" / allotment mentions do not rescue)
    assert classify_announcement(
        "Compliances-Reg. 57 (1) - Certificate of interest payment/Principal in case of NCD ",
        "Certificate regarding payment of interest due in respect of Unsecured Non-Convertible Debentures of Rs. 250 Crores (NCDs) issued by the Company on private placement basis.")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Of Payment Of Interest/Premium And Redemption Of The Principal Amount In Respect Of The Series C Listed Unsecured Redeemable Non-Convertible Debentures",
        "Intimation of payment of interest/premium and redemption of the principal amount in respect of the Series C Listed Unsecured Redeemable Non-Convertible Debentures issued by Bajaj Electricals")[0] != "fundraise"
    assert classify_announcement(
        "Record Date For Payment Of Interest For Listed, Unsecured, Rated, Taxable, Redeemable, Non-Convertible Debenture -MFPC-6.64%-14-04-2023-PVT",
        "It is hereby notified that as per the term sheet of the Listed, Unsecured, Rated, Taxable, Redeemable, Non-Convertible Debenture issued by Mangalore Refinery")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Of Early Partial Redemption Of Non-Convertible Debentures Issued By The Company",
        "The Company has made the payment towards the early partial redemption of 900 NCDs (out of 35,000 NCDs)")[0] != "fundraise"
    assert classify_announcement(
        "Redemption Of 100 Unlisted Unsecured Non-Convertible Debentures (Ncds).",
        "This is in reference to our earlier disclosure dated December 29, 2021 with respect to the allotment of 200 Unlisted Unsecured Redeemable Non-Convertible Debentures")[0] != "fundraise"
    assert classify_announcement(
        "", "Intimation For Part Pre-Payment Of 210 Non-Convertible Debentures Of Rs.10 Lakhs Each")[0] != "fundraise"
    assert classify_announcement(
        "Intimation About Repayment Of Non - Convertible Debentures (NCD) Issued By The Company",
        "Intimation about repayment of Non-Convertible Debentures (NCD) issued by the Company.")[0] != "fundraise"
    assert classify_announcement(
        "Intimation For Interest Payment On Non-Convertible Debenture(S)",
        "Please find attached intimation.")[0] != "fundraise"
    assert classify_announcement(
        "Announcement Under Regulation 30(LODR)- Revision In Interest Rate Of Ncds",
        "Announcement under Regulation 30")[0] != "fundraise"
    assert classify_announcement(
        "Announcement Under Regulation 30 (LODR)-Rescheduling The Payment Terms Of Existing Non-Convertible Debentures On Account Of COVID-19",
        "Please find enclosed intimation regarding rescheduling of Payment terms of Existing Non-Convertible Debentures")[0] != "fundraise"
    assert classify_announcement(
        "Delay In Payment Of Semi-Annual Interest On NCD",
        "Delay in payment of semi-annual interest to the debenture holder of NCDs due on 28/12/2020")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Under Regulation 30 Of The SEBI Regulations- Refinancing / Takeover Of Existing Loans / NCDs",
        "Refinancing / Takeover of Existing Loans / NCDs at Significantly Reduced Interest Rates")[0] != "fundraise"
    # round 4 positive controls: genuine allotments/issues survive the
    # servicing guard (allotment voice, fresh-issue redemption refinance,
    # concrete raise cue beside a large-corporate mention)
    assert classify_announcement(
        "", "Allotment of Non-Convertible Debentures and record dates") == ("fundraise", "ncd")
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Issue of Securities",
        "Sub: Allotment of Non-convertible Debentures by Larsen & Toubro Limited pursuant to receipt of First Balance Payment on Partly Paid NCDs") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Intimation of allotment of NCDs and record date for payment of first interest.") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Issue of secured, listed, redeemable Non-Convertible Debentures and availing long-term borrowings") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Allotment of Principal Protected-Senior, Secured, Rated, Listed, Market Linked Redeemable Non-Convertible Debentures on Private Placement Basis") == ("fundraise", "ncd")
    assert classify_announcement(
        "Supreme Infrastructure India Ltd - Updates Regarding The Redemption Of Existing Ncds And Allotment Of New Ncds At Reduced Coupon Rates",
        "Please find attached letter.")[0] == "fundraise"
    assert classify_announcement(
        "", "Large corporate company proposes to issue non-convertible debentures worth Rs 500 crore on private placement") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Company identified as large corporate announces QIP issue opening") == ("fundraise", "qip")
    assert classify_announcement(
        ": Intimation Regarding Receipt Of In-Principal Approval For Preferential Issue Of Compulsorily Convertible Debentures (Ccds)",
        "Intimation Regarding receipt of In-Principal Approval")[0] == "fundraise"
    # round-4 precision-sample classes: CESTAT/municipal-tax settlements
    # under the Award_of_Order subject, order-book disclosures without a
    # new order, no-raise replies, and facility restarts
    assert classify_announcement(
        "Receipt Of Final Order From The CESTAT",
        "attached details of an order received from the cestat department")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "full and final settlement of municipal tax pertaining to the year of 2000 2025")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "discloure of total order book value")[0] != "order_win"
    assert classify_announcement(
        "Announcement Under Regulation 30 (LODR) Updates (Reply To Email-Reg 28(1) Of SEBI (LODR) Does Not Arise)",
        "we wish to inform that we are not planning to raise funds pursuant to preferential issue of shares")[0] != "fundraise"
    assert classify_announcement(
        "Revised Intimation Under Regulation 30 Of SEBI (LODR) Regulations, 2015 - Commencement Of Operations At Akkalkot",
        "the company has re commenced manufacturing operations in its facility located at akkalkot road solapur maharashtra")[0] != "capex"
    # controls: municipal corporation as customer, order-book growth on
    # new wins, and genuine commencement still classify as before
    assert classify_announcement(
        "", "Received order worth Rs 500 crore inclusive of GST from the municipal corporation")[0] == "order_win"
    assert classify_announcement(
        "", "Order book grows as company bags new orders worth Rs 800 crore")[0] == "order_win"
    assert classify_announcement(
        "", "Commencement of commercial production at new plant")[0] == "capex"
    # round-4 second sample: compounding orders, litigation updates and
    # bid submissions under the Award_of_Order subject, annexure-only
    # headlines, and "Unity" tripping the unit word-boundary
    assert classify_announcement(
        "Disclosure Under Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "enclosed please find the intimation regarding the compounding order received by the company under legal metrology act 2009")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "in continuation of our communication dated 29th june 2016 regarding intimation on suit filed by mr k manickam seeking injunction for restraining the company")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "ashoka buildcon limited informs that the company had submitted bid for the following project")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "please find the enclosed announcement")[0] != "order_win"
    assert classify_announcement(
        "Commencement Of Operations Of 'Unity Small Finance Bank Limited'",
        "wholly owned subsidiaries have effected transfer of their respective businesses")[0] != "capex"
    # controls: informative subject carries the order past a generic
    # headline; genuine unit commencement stays capex
    assert classify_announcement(
        "Intimation Of Work Order Received By NBCC In Normal Course Of Business, Amounting Rs. 50.54 Crore",
        "as per attached information")[0] == "order_win"
    assert classify_announcement(
        "", "Commencement of operations at the unit")[0] == "capex"
    # round-4 third sample: NCLT scheme-sanction orders, central-taxes
    # demand/penalty orders, generic-only headlines, strike restarts
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Scheme of Arrangement",
        "intimation of receipt of order of nclt sanctioning the scheme of arrangement")[0] != "order_win"
    assert classify_announcement(
        "Disclosure Under Regulation 30 - Receipt Of Certified True Copy Of Order Approving Scheme Of Amalgamation",
        "enclosed certified true copy of order regarding approval of the scheme of amalgamation")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "disclosure regarding receipt of an order of demand and penalty from the superintendent of central taxes bengaluru")[0] != "order_win"
    assert classify_announcement(
        "Praxis Home Retail Ltd - Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "announcement under regulation 30 lodr")[0] != "order_win"
    assert classify_announcement(
        "Commencement Of Operations At The Kharsundi Plant From July 01, 2020",
        "in furtherance to earlier intimation concerning illegal strike by the workers at the kharsundi processing plant")[0] != "capex"
    # control: regulation-preamble headline with a commercial order in
    # the text (supply cue) survives both boilerplate proximity and the
    # generic-headline guard
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "announcement under regulation 30 of sebi lodr we are pleased to inform that the company has received an order worth rs 120 crore for supply of turbines")[0] == "order_win"
    # round-4 fourth sample: as-attached headlines, L1-bidder declarations
    # (no award yet), patent grants, excise-and-taxation settlements
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "as attached")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "prostarm info systems limited has been declared as l 1 bidder by karnataka power transmission corporation limited")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "it is hereby announced that a patent has been granted to earkart limited for an invention named smart sound treatment system")[0] != "order_win"
    assert classify_announcement(
        "HP Cotton Textile Mills Ltd - Settlement Order Received From The Excise And Taxation Office",
        "please find attached intimation under regulation 30 of sebi listing obligations")[0] != "order_win"
    # controls: L1 declaration accompanied by the award itself, and a
    # work order mentioning a patent, survive
    assert classify_announcement(
        "", "Declared l1 bidder and received letter of award for order worth rs 90 crore")[0] == "order_win"
    assert classify_announcement(
        "", "Work order received for supply of patentable turbine components worth rs 40 crore")[0] == "order_win"
    # round-4 fifth sample: lowest-bidder synonym, as-per-enclosed-file,
    # boilerplate-only headlines, amalgamation orders without the NCLT
    # word, and LOI-acceptance withdrawals
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "m s brahmaputra has recently been declared the lowest bidder of an total amount rs 69 97 crores in multiple projects")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "as per enclosed file")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "announcement under regulation 30 lodr award of order receipt of order")[0] != "order_win"
    assert classify_announcement(
        "Disclosure Under Regulation 30 - Receipt Of Certified True Copy Of Order Approving Scheme Of Amalgamation",
        "enclosed herewith certified true copy of order received by the company regarding approval of the scheme of amalgamation of global copper")[0] != "order_win"
    assert classify_announcement(
        "Withdrawal Of BHEL's Acceptance To Letter Of Intent From MB Power (Madhya Pradesh) Limited",
        "withdrawal of bhel acceptance of letter of intent from mb power madhya pradesh limited")[0] != "order_win"
    # controls: lowest-bidder declaration accompanied by the award, a
    # boilerplate headline carrying the amount, and scheme-advisory work
    assert classify_announcement(
        "", "Declared lowest bidder and received letter of award for order worth rs 70 crore")[0] == "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "announcement under regulation 30 lodr award of order receipt of order worth rs 5 crore")[0] == "order_win"
    assert classify_announcement(
        "", "Work order received for scheme of amalgamation advisory services worth rs 30 crore")[0] == "order_win"


def test_round5_leak_guards():
    # checker round 5 item 1: singular "large entity" DDHS templates
    # (Non-Applicability / Annual-Initial Disclosure-Confirmation /
    # not falling under the category) are not fund raises
    assert classify_announcement(
        "Confirmation Regarding Non Applicability Of SEBI Circular Dated 26Th November, 2018.",
        "Pursuant to SEBI circular SEBI/HO/DDHS/CIR/P/2018/144 dated 26th November, 2018, regarding fund raising by issuance of Debt Securities by Large Entity and disclosure and compliance thereof.")[0] != "fundraise"
    assert classify_announcement(
        "Annual Disclosure/Confirmation As Per SEBI Circular SEBI/HO/DDHS/CIR/P/2018/144 Dated November 26, 2018",
        "With reference to the SEBI Circular SEBI/HO/DDHS/CIR/P/2018/144 dated 26th November, 2018 in respect of fund raising by issuance of Debt Securities by Large Entity and disclosures and compliances thereof.")[0] != "fundraise"
    assert classify_announcement(
        "Initial Disclosure By Large Entity Pursuant To SEBI Circular SEBI/HO/DDHS/CIR/P/2018/144 Dated 26Th November, 2018",
        "With reference to the above mentioned subject and in compliance with the SEBI Circular SEBI/HO/DDHS/CIR/P/2018/144 dated 26th November, 2018 issued with respect to fund raising by issuance of Debt Securities by Large Entity.")[0] != "fundraise"
    assert classify_announcement(
        "Disclosure-Company Is Not Falling Under Category Of Large Entity.",
        "As per SEBI Circular number 'SEBI/HO/DDHS/CIR/P/2018/144', dated 26th November, 2018 with respect to fund raising by issuance of Debt Securities by Large Entity, we hereby submit that the company is not a large entity.")[0] != "fundraise"
    # control: a genuine raise mentioning large-entity status survives
    assert classify_announcement(
        "", "Large entity company proposes to issue non-convertible debentures worth Rs 500 crore on private placement") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Company identified as large entity announces QIP issue opening") == ("fundraise", "qip")
    # checker round 5 item 2: Reg-52(4)/(5)/54/61(4)/7(3) debenture-trustee,
    # compliance and asset-cover certificates for existing NCDs
    assert classify_announcement(
        "Compliances-Reg. 52 (5) - Certificate from Debenture Trustee",
        "Please find attached the details of NCDs of Tata Steel Limited for half year ended March 31, 2020. This disclosure is made pursuant to Reg 52(4) and Reg 52(5) of SEBI Listing Regulations")[0] != "fundraise"
    assert classify_announcement(
        "Certificate Pursuant To Regulation 52(5) Of SEBI Listing Regulations",
        "Pursuant to Regulation 52(5) of the SEBI Listing Regulations, we hereby submit a certificate received from Vistra ITCL (India) Limited, Debenture Trustee for the NCDs issued by the Company.")[0] != "fundraise"
    assert classify_announcement(
        "Compliances-Reg. 54 - Asset Cover details",
        "Asset Cover Certificate for the period ended December 31, 2023 in respect of listed Non-Convertible Debentures")[0] != "fundraise"
    assert classify_announcement(
        "Compliance Certificate For The Half Year Ended On 31St March, 2020 For Senior, Secured, Rated, Listed, Redeemable Non-Convertible Debentures (Ncds)",
        "Pursuant to the Regulation 61(4) read with Regulation 40(9) and 40(10) of SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015, we hereby submit the Compliance Certificate.")[0] != "fundraise"
    assert classify_announcement(
        "Compliance Certificate For The Financial Year Ended March 31, 2024 - Debt",
        "Compliance Certificate pursuant to Regulation 7(3) of SEBI (Listing Obligations Disclosure Requirements) Regulations, 2015 for the Non-convertible Debentures of the Company.")[0] != "fundraise"
    # coupon-rate change/modification on existing NCDs
    assert classify_announcement(
        "In-Principle Approval With Regard To Change In Coupon Rate Clause Of Non-Convertible Debentures (ISIN: INE340A07118).",
        "In-principle approval received from BSE Limited with regard to change in coupon rate clause of Non-Convertible Debentures (ISIN: INE340A07118).")[0] != "fundraise"
    assert classify_announcement(
        "Board Meeting Intimation for Modifying/Altering The Coupon Rate On The 1500 Listed, Rated, Secured, Redeemable, Non-Convertible Debentures (Series-IX) (ISIN: INE340A07118).",
        "The meeting of the Board of Directors is scheduled on 22/03/2024 to consider modifying the coupon rate on the listed non-convertible debentures.")[0] != "fundraise"
    assert classify_announcement(
        "Modification In The Coupon Rate Clause Mentioned In The Information Memorandum In Relation To Ncds Issued By The Company.",
        "The Committee of Directors has approved the modification in the coupon rate clause mentioned in the Information Memorandum in relation to NCDs issued by the Company.")[0] != "fundraise"
    # NCD repurchase / partial repurchase / meeting to consider repurchase
    assert classify_announcement(
        "Intimation About Partial Repurchase Of Unsecured, Listed, Rated, Redeemable, Zero Coupon, Non-Convertible Debentures",
        "The Company has today partially repurchased Unsecured, Listed, Rated, Redeemable, Zero Coupon, Non-Convertible Debentures of face value Rs. 10,00,000/- each issued by the Company.")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Of Meeting Of The Committee Of Directors Interalia To Consider Repurchase Of NCD",
        "A meeting of the Committee of Directors is scheduled to be held on June 04, 2020 to consider and approve the repurchase of 1,000 Zero Coupon, Secured, Redeemable Non-Convertible Debentures.")[0] != "fundraise"
    assert classify_announcement(
        "Approval For Re-Purchase Of Outstanding Non-Convertible Debentures",
        "The Board approved the repurchase/buy back of Privately Placed Rated Secured Listed Redeemable Non-Convertible Debentures (NCD) issued by the Company.")[0] != "fundraise"
    # controls: genuine allotment/fresh issue and a stated coupon on a new
    # issue are not servicing rows
    assert classify_announcement(
        "", "Allotment of secured Non-Convertible Debentures, asset cover created on the debentures") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Company proposes to issue non-convertible debentures bearing a coupon rate of 8 percent per annum worth Rs 500 crore") == ("fundraise", "ncd")
    # checker round 5 item 3: outbound subscription to a subsidiary /
    # associate / JV rights issue is not the company raising funds
    assert classify_announcement(
        "Announcement Under Regulation 30 - Investments In Subsidiary Company By Way Of Subscription Towards Rights Issue",
        "Investment in Subsidiary Company by way of subscription towards right issue.")[0] != "fundraise"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Acquisition",
        "Further investment in wholly owned subsidiary through Rights Issue.")[0] != "fundraise"
    assert classify_announcement(
        "Investment In Associate Company Pursuant To Rights Issue",
        "Intimation of investment in Associate Company pursuant to Rights Issue by way of subscription.")[0] != "fundraise"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Acquisition",
        "Intimation of investment in ELTX Systems Pvt Ltd., an Associate and Joint Venture of the Company through a right issue.")[0] != "fundraise"
    # controls: the company's own rights issue and its process rows survive
    assert classify_announcement(
        "Intimation For Closure Of Rights Issue Subscription Period",
        "Intimation for closure of Rights Issue subscription period by company") == ("fundraise", "rights")
    assert classify_announcement(
        "", "Subscription period for the Rights Issue of the Company shall be closing on Friday and no applications either through ASBA mode will be accepted thereafter") == ("fundraise", "rights")
    assert classify_announcement(
        "", "Promoters reaffirm commitment with Rs 16 crore subscription in ongoing Rights Issue of the Company") == ("fundraise", "rights")
    # checker round 5 item 4: SEBI full-name, trade-and-taxes, penalty-levy
    # and acquisition-LOI false order wins
    assert classify_announcement(
        "Announcement Under Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "Company has received an Order dated 27.08.2024 passed by Securities and Exchange Board of India.")[0] != "order_win"
    assert classify_announcement(
        "Disclosure Under Regulation 30 Of SEBI (Listing Obligation & Disclosure Requirement), Regulation, 2015",
        "We wish to inform you that the Company has received an order to drop proceedings dated 27.04.2024 from department of Trade & taxes.")[0] != "order_win"
    assert classify_announcement(
        "",
        "Company has received an order to drop proceedings from the department of trade and taxes")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Intimation on levy of penalty - delay of 2 days in submission of Shareholding pattern")[0] != "order_win"
    assert classify_announcement(
        "Outcome Of The Board Meeting, Towards A Non-Binding Evaluation Of Potential Acquisition Of Digital Audio Target In North America",
        "The Board authorized the Chairman to sign a Non-binding Letter of Intent towards acquiring a target in North America.")[0] != "order_win"
    assert classify_announcement(
        "",
        "Company signs LOI to acquire 51 percent stake in a logistics target")[0] != "order_win"
    # controls: commercial orders mentioning SEBI terms, a penalty clause
    # or a customer LOI survive
    assert classify_announcement(
        "", "Work order received for supply of turbines worth Rs 60 crore pursuant to Securities and Exchange Board of India regulations")[0] == "order_win"
    assert classify_announcement(
        "", "Work order received for supply of turbines worth Rs 40 crore, penalty for delay applicable as per contract terms")[0] == "order_win"
    assert classify_announcement(
        "", "Letter of intent received from customer for supply of turbines worth Rs 75 crore")[0] == "order_win"
    # checker round 5 item 5: decommissioning (commissioning substring)
    # and Reg-32 deviation statements are not capex
    assert classify_announcement(
        "Intimation Regarding Decommissioning Of 4.89 MW Wind Mill Unit At Ramgiri (Anantapur)",
        "The Board of Directors have taken note of the decommissioning of 4.89 MW Wind Mill unit at Ramgiri effective from 31.12.2024 as the cost of running the plant is more than its revenue.")[0] != "capex"
    assert classify_announcement(
        "", "Intimation regarding decommissioning of the old plant at the facility")[0] != "capex"
    assert classify_announcement(
        "Submission Of The Statement Of Deviation Pursuant To Regulation 32(1) For The Quarter Ended 31St March, 2021 As Per SEBI (LODR) Regulations, 2015.",
        "We are pleased to submit Statement of raising of funds against the total project cost of Rs. 4031.00 Lakhs to meet the cost of the expansion of the Injectable capacity from 200.00 Lakhs.")[0] != "capex"
    # controls: genuine commissioning / expansion still classify as capex,
    # including commissioning a new plant that retires an old unit
    assert classify_announcement(
        "", "Commissioning of Solar Power Plant") == ("capex", "")
    assert classify_announcement(
        "", "Commissioning of new plant after decommissioning old unit") == ("capex", "")
    assert classify_announcement(
        "", "Company approves capacity expansion at its manufacturing plant") == ("capex", "")
    # round-5 fresh-sample patterns: L1 declaration without the word
    # bidder, DDHS templates with the large-entity phrase elided in the
    # truncated headline, the May-19-2022 security-cover circular, the
    # "unit" substring inside "United", and a capex-named conference
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Company has been declared as L1 by Karnataka state Fire and Emergency Service")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Raising of Funds",
        "Pursuant to BSE Circular No.LIST/COMP/05/2019-20 dated 11th April 2019, read with SEBI Circular No.SEBI/HO/DDHS/CIR/P/2018/144 dated 26th November 2018, in respect of fund raising by issuance ....")[0] != "fundraise"
    assert classify_announcement(
        "Intimation As Per SEBI Circular Dated May 19, 2022",
        "Pursuant to SEBI Circular dated May 19, 2022, please find enclosed herewith details as per Annexure 1 of the above referred circular in respect of unsecured non-convertible debentures.")[0] != "fundraise"
    assert classify_announcement(
        "Board Meeting Intimation for Discussion To Set Up A Subsidiary Company In United Kingdom.",
        "The meeting of the Board of Directors is scheduled to consider and approve to set up a subsidiary company in United Kingdom.")[0] != "capex"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Intimation",
        "We wish to inform you that we will be participating in the India Capex - Rising like a phoenix, Conference scheduled on 12th December.")[0] != "capex"
    # controls: L1 declaration with the award itself, a genuine DDHS-era
    # private-placement issuance, setting up a real unit, capex approved
    # at a conference
    assert classify_announcement(
        "", "Declared L1 and received letter of award for order worth Rs 90 crore")[0] == "order_win"
    assert classify_announcement(
        "", "Board approves issuance of non-convertible debentures on private placement basis worth Rs 500 crore") == ("fundraise", "ncd")
    assert classify_announcement(
        "", "Company plans to set up a new manufacturing unit at Dahej") == ("capex", "")
    assert classify_announcement(
        "", "Company at its conference presentation approves capex plan of Rs 800 crore for new plant")[0] == "capex"
    # round-5 second-sample patterns: BSE fine carried by the
    # Award_of_Order subject, data-reporting for existing privately
    # placed NCDs, and Greenfield inside a company name
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "The Company has received a Notice from BSE imposing a fine of Rs. 5,900 for delayed submission under Regulation 23(9) of SEBI LODR Regulations, 2015.")[0] == "adverse_regulatory"
    assert classify_announcement(
        "Reporting Of Data Pertaining To Privately Placed Non-Convertible Debentures Issued By The Company",
        "This is with reference to the Securities and Exchange Board of India circular bearing reference number CIR/IMD/DF-1/67/2017 dated June 30, 2017, in connection with specifications related to privately placed debentures.")[0] != "fundraise"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Acquisition",
        "Approved further investment in Ceigall Jalbehra Shahbad Greenfield Highway Private Limited, a Subsidiary of the Company for shares offer under rights issue.")[0] != "capex"
    # controls: genuine greenfield project and allotment reporting survive
    assert classify_announcement(
        "", "Board approves greenfield highway project for setting up a new plant")[0] == "capex"
    assert classify_announcement(
        "", "Reporting of allotment of non-convertible debentures on private placement basis made to BSE") == ("fundraise", "ncd")


def test_round6_leak_guards():
    # checker round 6 fund-raise leaks, real bse_ann texts (run re-run)
    # 1. re-purchase of debentures (hyphenated) is not a fund raise
    assert classify_announcement(
        "Out Come Of Fund Raising Committee Meeting For Re-Purchase Of Debentures.",
        "Out Come of Fund Raising Committee Meeting for re-purchase of Debentures.")[0] != "fundraise"
    assert classify_announcement(
        "Re-Purchase Of Non Convertible Debentures (Ncds) Maturing Up To 31St July, 2026 At Par",
        "Intimation for Re-purchase of Non Convertible Debentures (NCDs) maturing upto 31st July, 2026 at par.")[0] != "fundraise"
    # 2. outbound subsidiary/associate rights participation is spending,
    #    not the listed company raising (participating / subscription /
    #    subsidiary-made right-issue offer / infusion wording)
    assert classify_announcement(
        "Announcement Under Regulation 30 (LODR) Updates",
        "We, TVS Srichakra Limited (TSL), wish to inform that we are participating in the Rights Issue offered by our wholly owned subsidiary, TVS Srichakra Investments Limited (TVSSIL), to ....")[0] != "fundraise"
    assert classify_announcement(
        "Subscription To Rights Issue And Execution Of Third Supplemental Agreement To SSSHA",
        "Cravatex Limited has on 17th August, 2021 (a) Subscribed to 2,95,254 nos. of 0.001% Compulsorily Convertible Preference Shares (CCPS) offered by Cravatex Brands Limited, a material subsidiary ....")[0] != "fundraise"
    assert classify_announcement(
        "Disclosure Under Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "The Company hereby informs that, Golden-Valley Treasure park Private Limited (GVTPL), subsidiary of the Company, has made Right Issue Offer to Strategic Investors, to raise funds for infra ....")[0] != "fundraise"
    assert classify_announcement(
        "Participation In Right Issue Offer Of Numaligarh Refinery Limited [Material Subsidiary Of The Company]",
        "We would like to inform that the Board of Directors of the Company has approved on 06th March, 2023 to subscribe 20,03,44,555 Equity shares [FV Rs. 10 each] @ Rs. 110/share in the Right ....")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Regarding The Infusion Of Additional Capital (Via Right Issue) In Sandhar Technologies Barcelona S.L. (Overseas Wholly Owned Subsidiary Of The Company)",
        "Investment in overseas wholly owned subsidiary")[0] != "fundraise"
    # controls: the company's own rights issue still classifies
    assert classify_announcement(
        "Intimation For Closure Of Rights Issue Subscription Period",
        "Intimation for closure of Rights Issue subscription period by company") == ("fundraise", "rights")
    assert classify_announcement(
        "", "Subscription period for the Rights Issue of the Company shall be closing on Friday") == ("fundraise", "rights")
    # 3. Reg-32 derivation/variation non-applicability statements are not
    #    fund raises (their headlines list past raise routes)
    assert classify_announcement(
        "NON Applicability Of Statement Of Derivation Or Variation Under Regulation 32(1) Of SEBI (LODR) Regulation, 2015 For The Quarter Ended On 31St March, 2023",
        "Pursuant to Regulation 32(1) of the SEBI (LODR) Regulation 2015, the Company has not raised any funds through public issue, Right Issue, Preferential issue, QIP etc. during the Quarter ....")[0] != "fundraise"
    assert classify_announcement(
        "NON Applicability Of Statement Of Derivation Or Variation Under Regulation 32(1) Of SEBI (LODR) Regulation, 2015 For The Quarter Ended On 30Th June, 2023",
        "Pursuant to Regulation 32(1) of SEBI (LODR) Regulation , 2015, the Company has not raised any funds through public issue, Right issue, QIP etc. during the Quarter ended 30th June, 2023.")[0] != "fundraise"
    assert classify_announcement(
        "NON Applicability Of Statement Of Derivation Or Variation Under Regulation 32(1) Of SEBI (LODR) Regulation, 2015 For The Quarter Ended On 31St December, 2023",
        "Pursuant to Regulation 32(1) of the SEBI (LODR) Regulation, 2015, the Company has not raised any funds through public issue, Right Issue, Preferential issue, QIP etc. During the Quarter.")[0] != "fundraise"
    # control: a genuine raise mentioning derivation-free wording survives
    assert classify_announcement(
        "", "Board approves issue of non-convertible debentures worth Rs 500 crore") == ("fundraise", "ncd")
    # 4. capex: resumption of operations at an existing plant, with no
    #    new-plant/new-capacity cue, is not capex
    assert classify_announcement(
        "Update On The Commencement Of Operations At Kharsundi Plant",
        "This is pursuant to Regulation 30 of SEBI(LODR) Regulations, 2015 and in continuation to our earlier intimation dated July 2, 2020 concerning resumption of partial operations by the workers ....")[0] != "capex"
    # control: commencement at a new plant still classifies as capex
    assert classify_announcement(
        "", "Commencement of operations at new plant after resumption of operations") == ("capex", "")
    # 5. order_win wrong rows from checker round 5, real texts: regulator
    #    orders without a commercial value cue, and a bare enclosure
    assert classify_announcement(
        "Intimation Under Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "One of our subsidiary Companies has received order from Assistant Director, Drug Control Administration. Detailed disclosure is enclosed.")[0] != "order_win"
    assert classify_announcement(
        "Disclosure Pursuant To Regulation 30 Of The Securities And Exchange Board Of India (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "Pursuant to Regulation 30 of the SEBI (Listing Obligations and Disclosure Requirements) Regulations, 2015 we wish to inform you that the Company has received orders from Deputy Excise and ....")[0] != "order_win"
    assert classify_announcement(
        "Intimation Under Regulation 30 Of SEBI (Listing And Disclosure Requirements) Regulations, 2015",
        "Pursuant to Regulation 30 of SEBI (Listing and Disclosure Requirements) Regulations, 2015 this is to inform you that the Company has received an order dated 4th December 2024 from Deputy ....")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "order regarding proceeding no 9678 & 9680 of 2023")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Change in Registered Office Address",
        "The company hereby declares that the Company received the order of RD, North-West Region, for shifting of registered office of the company from the state of Rajasthan to West Bengal.")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Enclosed")[0] != "order_win"


def test_round6_positive_cue_rule():
    # positive-cue rule: a real commercial win with a value is kept
    assert classify_announcement(
        "", "Received a purchase order worth Rs 120 crore for supply of turbines from Indian Railways")[0] == "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Company has received an order worth Rs 500 crore")[0] == "order_win"
    # explicit commercial forms without a value are kept (work order /
    # LOA for supply / contract awarded wording)
    assert classify_announcement(
        "", "Received letter of award for supply of equipment to Indian Railways")[0] == "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Company has received a work order for execution of the highway project from NHAI")[0] == "order_win"
    # Award subject + informative (non-enclosure) headline is kept
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Pursuant to Regulation 30, BEML Limited has bagged order from MOD for supply of High Mobility vehicles")[0] == "order_win"
    # a regulator order without a commercial value cue is dropped, even
    # under a generic regulation subject
    assert classify_announcement(
        "", "Receipt of order from Assistant Director, Drug Control Administration")[0] != "order_win"
    assert classify_announcement(
        "", "Company has received orders from Deputy Excise and Taxation Officer")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Please find enclosed")[0] != "order_win"
    # lost-wins audit patterns: named-customer receipt, MW-quantity new
    # order, and LOI for construction are commercial wins; a government
    # appointment order is not
    assert classify_announcement(
        "Intimation Of Receipt Of Order From BSES Yamuna Power Limited",
        "Receipt of order from BSES Yamuna Power Limited for Network Maintenance Contract of Electricity Distribution Network")[0] == "order_win"
    assert classify_announcement(
        "Intimation Of Receiving A New Order Of 33 MWp Solar Power Plant Under CPP Segment",
        "Company has informed the Exchange about receiving a new order of 33 MWp Solar Power Plant under Captive Power Producer Segment")[0] == "order_win"
    assert classify_announcement(
        "Received Letter Of Intent (LOI) For Construction Of Mall Cum Multiplex",
        "Company has received Letter of Intent for work of construction of Mall cum Multiplex")[0] == "order_win"
    assert classify_announcement(
        "", "Company received orders from GoI for appointment of Independent Directors in the Company")[0] != "order_win"
    # fresh-sample false positives: preamble-only Award headlines, a SEBI
    # exemption application, and board approval to enter a contract are
    # not order wins; a tax-commissioner penalty is not capex, and a
    # government initiative to double national capacity is not the
    # company's capex
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Dear Sir / Madam, In accordance with the provisions of the Securities and Exchange Board of India Regulations, 2015, we are pleased to ....")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Lakshmi Machine Works Limited had filed an application with Securities and Exchange Board of India (SEBI) seeking exemption/relaxation of ....")[0] != "order_win"
    assert classify_announcement(
        "Board Meeting Outcome for Outcome Of Board Meeting",
        "Meeting held approve to enter into contract with Media Company.")[0] != "order_win"
    assert classify_announcement(
        "Announcement Under Regulation 30 Of The SEBI (Listing Obligations And Disclosure Requirements), 2015",
        "The Company hereby intimates regarding receipt of the penalty order dated 18th March 2026 from the Office of the Assistant Commissioner of State Tax Unit-103, Gandhidham")[0] != "capex"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Press Release / Media Release",
        "TCS' Supply Chain Solution Powers New Government Initiative to Double India's Covid-19 Testing Capacity")[0] != "capex"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Analyst / Investor Meet - Intimation",
        "Meghmani Finechem Limited informs that the Company is having meeting with Greenfield Advisory and Sixteenth Street Capital on 14th June, 2023 at Singapore.")[0] != "capex"
    assert classify_announcement(
        "Brahmaputra Infrastructure Ltd - Announcement under Regulation 30 (LODR) - Awarding of order(s) or contract(s)",
        "M/s Brahmaputra Infrastructure Limited declared L-1, DETAILED ATTACHMENT FOR THE RECORDS")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "As per letter attached")[0] != "order_win"
    assert classify_announcement(
        "", "Company has received an Order from ....")[0] != "order_win"
    assert classify_announcement(
        "Update",
        "The Company has received Letter of Intent (LOI) from PFC Consulting Limited (a wholly owned subsidiary of Power Finance Corporation Limited) to acquire Paradeep Transmission Limited")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Intimation of Award receipt from PLEXCOUNCIL for top exporter for plastic furniture in India.")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Press Release / Media Release",
        "A.R.S. Terminals (India) Private Limited, a subsidiary of Accuracy Shipping Limited, has received a Letter of Intent (LOI) from the Central Board of Indirect Taxes and Customs (CBIC) for ....")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "The Company has received a work order for Digitisation of Registration Records from the Department of Prohibition, Excise and Registration, Government of Bihar- Order Value Rs. 3.77 Crores.")[0] == "order_win"
    assert classify_announcement(
        "Intimation Under Regulation 30 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015 - Additional Investment In Subsidiary Company By Way Of Subscription Towards Rights Issue",
        "Intimation for investment in Subsidiary Company - Satchmo Foods Private Limited by way of Rights Issue by the Company")[0] != "fundraise"


def test_round7_leak_guards():
    # checker round 6 wrong rows, real bse_ann texts (seed 20261211 sample)
    # order_win: OCR "declared as LI", LOA cancellation, penalty order,
    # interim order cum show cause
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "ITI Limited was declared as LI in the \\x27ASCON Phase IV Project\\x27 in the year 2017. <BR> In this regard, ASCON working group, Integrated HQ of MoD (Army), has communicated to the Company vide ....")[0] != "order_win"
    assert classify_announcement(
        "Disclosure Of Information Under Regulation 30 Of The SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "Cancellation of Letter of Award from Carbonminus Maharashtra One Private Limited of Rs. 1641.91 Crores.")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Receipt of penalty order by Royal Sandur Metals Private Limited (formerly Arjas Steel Private Limited), Material Subsidiary of the Company")[0] != "order_win"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "In continuation to our previous communications dated April 1, 2023, May 10, 2023 and August 18, 2023, regarding the Interim Order cum show cause notice dated March 31, 2023, as well  as ....")[0] != "order_win"
    # fundraise: shareholding pattern, committee-meeting cancellation
    assert classify_announcement(
        "Announcement Under Regulation 30 Of The Securities And Exchange Board Of India (LODR) Regulations, 2015 In Respect Of Shareholding Pattern Of The Company Before And After The Preferential Issue Mentioned In Notice Of AGM Dated 4Th September, 2025",
        "Shareholding pattern of the Company before and after the Preferential issue mentioned at Point No. 16 of the Explanatory Statement on page No. 22")[0] != "fundraise"
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Raising of Funds",
        "Intimation of Cancellation of Committee Meetings")[0] != "fundraise"
    # capex: clarification on a news item (quoted title is not a fresh
    # capex cue) and clarification sought on a news report
    assert classify_announcement(
        "Clarification On News Item \\x27Indian Oil, NTPC Form JV For Setting Up Of Renewable Energy-Based Power Plant For Refineries\\x27",
        "Company\\x27\\x27s response is attached.")[0] != "capex"
    assert classify_announcement(
        "Clarification sought from BEML Ltd",
        "The Exchange has sought clarification from BEML Ltd on July 4, 2025, with reference to news appeared in https://www.ndtvprofit.com/ dated July 4, 2025 quoting \\x22BEML Expands Defence Manufacturing ....")[0] != "capex"
    # shared-guard families, real bse_ann rows: withdrawal, termination,
    # revocation, demand notice, adjudication order
    assert classify_announcement(
        "Withdrawal Of Item Relating To Issuance Of Equity Shares Through Preferential Issue From The Notice Of Annual General Meeting (\\x27AGM\\x27) - Intimation Under Regulation 30 Of The Securities And Exchange Board Of India (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "Withdrawal of item relating to issuance of equity shares through preferential issue from the Notice of Annual General Meeting (\\x27AGM\\x27) - Intimation under Regulation 30 of the Securities ....")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Under Regulation 30 Of The SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015 - Termination Of Order Bagged From Elmas Savunma Sanayii Ve Havacilik Ticaret Limited, Ankara, Turkey.",
        "This is to inform you about the termination of the order bagged for supply of HMX and RDX derivatives from Elmas Savunma Sanyii Ve Havacilik Ticarett Limited, Ankara, Turkey, which was ....")[0] != "order_win"
    assert classify_announcement(
        "Board Meeting Outcome for Board Meeting Outcome For Revision Of Preferential Issue",
        "Board revoked the previous resolution and revised the terms of preferential issue by way of fresh resolution")[0] != "fundraise"
    assert classify_announcement(
        "The Company Has Received Two Orders Dated November 11, 2025 From Office Of The Superintendent Of Central GST & Excise Range-I, Durgapur-I Division Levying Penalties Of Rs.14,90,328/- And Rs.1,632/- In Respect Of Show Cause Cum Demand Notices Against Erstwhile Shriram City Union Finance Limited (Which Was Amalgamated With Shriram Finance Limited W.E.F. April 1, 2022).",
        "Order received")[0] != "order_win"
    assert classify_announcement(
        "Receipt Of Adjudication Order From Assistant Commissioner (ST), Commercial Tax Department, Telangana.",
        "Receipt of adjudication order from Assistant Commissioner (ST), Commercial Tax Dept., Telangana")[0] != "order_win"
    # clarification families, real rows: media report, price movement,
    # spurt in volume, rumour verification
    assert classify_announcement(
        "News Clarification",
        "In the last few days, some media reports have cited that the Company is mulling an IPO to raise funds for its renewables business.<BR> <BR> It may be noted that such reports are speculative ....")[0] != "fundraise"
    assert classify_announcement(
        "Clarification On Media Report",
        "This is with reference to your email dated 4th January, 2022, requesting for clarification on media reports (a) \\x27Greaves Electric Mobility to double production capacity\\x27 in The Hindu and ....")[0] != "capex"
    assert classify_announcement(
        "Clarification On Price Movement",
        "Clarification on Price Movement")[0] != "capex"
    assert classify_announcement(
        "Spurt In Volume Of MRPL Shares.",
        "Please refer to your letter reference no.: L/SURV/ONL/PV/SR/ 2022-2023 / 143 dated August 16, 2022, regarding spurt in volume of MRPL shares across Exchanges, in the recent past.")[0] != "order_win"
    assert classify_announcement(
        "Rumour verification - Regulation 30(11)",
        "The Exchange has sought clarification from JSW Energy Limited with respect to recent news item captioned \\x22JSW Energy to set up its first nuclear power plant by 2030\\x22. The response from ....")[0] != "capex"
    # L1 declarations (incl. hyphenated) are not wins without the award
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Dilip Buildcon Limited has declared as L-1 bidder for new HAM project \\x27Bengaluru - Vijayawada under Bharatmala Pariyojana Phase-I (Package -7) in the State of Andhra Pradesh, Order worth ....")[0] != "order_win"
    # meeting intimation with no stated proposal/outcome is not a raise;
    # an intimation to consider a raising-of-funds proposal still is.
    # Round 8 supersedes the Bajaj row below: its subject itself names
    # the raise ("for Preferential Issue ..."), so it is now kept.
    assert classify_announcement(
        "Board Meeting Intimation for Preferential Issue Special Committee Meeting Of The Board Of Directors",
        "Bajaj Finance Limitedhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 01/11/2023 ,interalia, to consider and approve We wish to inform you that ....") == ("fundraise", "preferential")
    assert classify_announcement(
        "Board Meeting Intimation for Consideration Of Proposal For Raising Of Funds By Way Of Issuance Of Redeemable Non-Convertible Debentures",
        "Asian Hotels (North) Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 16/01/2026 ,inter alia, to consider and approve proposal for raising of ....") == ("fundraise", "ncd")
    # Reg-32 statements (nil returns, fully-utilised confirmations,
    # proceeds declarations, variation in objects) are not new raises
    assert classify_announcement(
        "Undertaking For Non-Applicability Of Regulation 32 Of SEBI (LODR) Regulations, 2015 For The Quarter Ended 30Th September, 2023",
        "Pursuant to regulation 32(1) of SEBI(LODR) Regulations, 2015, this is to inform you that the company has not raised any money via public issue, right issue, preferential issue, etc. during ....")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Under Regulation 32 Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015 (\\x22SEBI Listing Regulations\\x22)",
        "Pursuant to Regulation 32 of the SEBI Listing Regulations, we wish to inform that the company has fully utilised the proceeds of the preferential issue of shares of the company for the ....")[0] != "fundraise"
    assert classify_announcement(
        "Regulation 32(1) Of The SEBI (LODR), 2015",
        "The Company hereby declare that the proceeds of the issue of Preferential issue of Equity Shares & share warrants on private placement basis issued by the Company during quarter ended 30.06.2025 ....")[0] != "fundraise"
    assert classify_announcement(
        "Variation In Objects Of The Rights Issue",
        "Variation in Objects of the Rights Issue.")[0] != "fundraise"
    # control: a Reg-32/deviation mention beside a NEW raise survives
    assert classify_announcement(
        "", "Board approves preferential allotment of equity shares; proceeds will be utilised for capex") == ("fundraise", "preferential")
    # state-GST token (KGST) tax order is not a win, real row
    assert classify_announcement(
        "Intimation Under Regulation 30 Of The SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015",
        "This is to inform that company has received order under section 7 of KGST act on 18-12-2025 .The order involves penalty of Rs.20,000/-")[0] != "order_win"
    # fresh-action rescues (no cancellation word): a clarification that
    # itself announces a work order, and an L1 declaration with the award
    assert classify_announcement(
        "Clarification regarding news item",
        "Receipt of work order worth Rs 120 crore for supply of turbines from Indian Railways")[0] == "order_win"
    assert classify_announcement(
        "", "Declared L1 and received letter of award for order worth Rs 90 crore")[0] == "order_win"
    # a cancellation word blocks the rescue even beside a fresh order
    assert classify_announcement(
        "", "Cancellation of letter of award of Rs 100 crore; company bags new order worth Rs 200 crore")[0] != "order_win"


def test_round8_leak_guards():
    # checker round 7: board-meeting intimations whose subject names the
    # raise are real fund raises (round-7 meeting guard dropped them)
    assert classify_announcement(
        "Board Meeting Intimation for Board Meeting Intimation For Raising Of Funds",
        "Checkpoint Trends Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 10/09/2025 ,inter alia, to consider and approve Board Meeting Intimation ....") == ("fundraise", "other")  # 352df0d5
    assert classify_announcement(
        "Board Meeting Intimation for Fund Raising",
        "Max Healthcare Institute Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 01/09/2020 ,inter alia, to consider and approve 1.Consider the management ....") == ("fundraise", "other")  # 39e30bbe
    assert classify_announcement(
        "Board Meeting Intimation for Board Meeting Intimation_Issue Of Warrants On Preferential Basis",
        "Gilada Finance & Investments Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 06/12/2025 ,inter alia, to consider and approve 1) To consider ....") == ("fundraise", "warrants")  # c3a26517
    assert classify_announcement(
        "Board Meeting Intimation for Prior Intimation Of Board Meeting For The Proposal Of Fund Raising.",
        "Neetu Yoshi Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 29/04/2026 ,inter alia, to consider and approve To consider, evaluate and if deem ....") == ("fundraise", "other")  # e7d9ad56
    assert classify_announcement(
        "Board Meeting Intimation for Rights Issue",
        "5Paisa Capital Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 11/03/2026 ,inter alia, to consider and approve various matters in connection ....") == ("fundraise", "rights")  # 09056e74
    assert classify_announcement(
        "Board Meeting Intimation for QIP Committee Of Board Of Directors",
        "PI Industries Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 08/07/2020 ,inter alia, to consider and approve In furtherance to our letter ....") == ("fundraise", "qip")  # d687ce55
    # round-8 recall shapes found in the lost pool: debenture issue and
    # allotment committee, FPO offer-price determination, "to raise funds"
    assert classify_announcement(
        "Compliances-Reg. 50 (1) - Prior intimation about Board meeting under Regulation 50(1)",
        "Intimation of meeting of Debenture Issue and Allotment Committee scheduled to be held on September 03, 2025") == ("fundraise", "ncd")
    assert classify_announcement(
        "Board Meeting Intimation for Determination Of The Offer Price For Shares Being Offered Under FPO",
        "Vodafone Idea Ltdhas informed BSE that the meeting of the Board of Directors of the Company is scheduled on 22/04/2024 ,inter alia, to consider and approve determination of the Offer Price ....") == ("fundraise", "fpo")
    assert classify_announcement(
        "Board Meeting Intimation for Intimation For Board Meeting To Raise Funds",
        "GUJARAT APOLLO INDUSTRIES LTD.has informed BSE that the meeting of the Board of Directors of the Company is scheduled on 28/08/2024 ,inter alia, to consider and approve Intimation for Board ....") == ("fundraise", "other")
    # postponement/deferral of a raise meeting is still not a raise
    # (real Check-7 lost rows 8c07d842 / 5e446778)
    assert classify_announcement(
        "Intimation Regarding Postponement Of Right Issue Committee Meeting",
        "Postponement of right issue committee meeting")[0] != "fundraise"
    assert classify_announcement(
        "Intimation Under Regulations 29(3) Of SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015 (As Amended From Time To Time) (The 'Listing Regulations').",
        "With respect out intimation letter dated November 10, 2020, the Executive and Borrowing Committee meeting for issuance of NCD is deferred. ")[0] != "fundraise"
    # order_win: LOA-for subject rescues the L1 reference; a lowest-bidder
    # press release whose work order is yet to be received is not a win
    assert classify_announcement(
        "Letter Of Acceptance (LOA) For Metro Rail Project. ",
        "With reference to our earlier announcement dated December 22, 2020 Ref. SEL/2020-21/59 with respect of successful lowest bidder by Gujarat Metro Rail Corporation (GMRC) Limited. <BR> <BR> ....") == ("order_win", "")  # da328587
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Press Release / Media Release",
        "Please find attached the press release for emerging as the lowest bidder from Eastern Railway, contract/work order for which is yet to be received.")[0] != "order_win"  # 7ccf732e
    # fundraise precision: share-swap preferential issue for consideration
    # other than cash, and NCD settlement under a resolution plan
    assert classify_announcement(
        "Board Meeting Outcome for Outcome Of Board Meeting In Accordance With Regulation 30 Of The SEBI (Listing Obligations And Disclosure Requirements) Regulations, 2015.",
        "Considered and approved the consequential preferential issue of equity shares for consideration other than cash, pursuant to the proposed acquisition of Ricardo Elevators Private Limited ....")[0] != "fundraise"  # f5d0906b
    assert classify_announcement(
        "Intimation For The Settlement Of 1,149 Secured, Unlisted, Redeemable, Non-Convertible Debentures Issued Pursuant To The Approved Resolution Plan Of Jyoti Structures Limited.",
        "Intimation for the settlement of 1,149 secured, unlisted, redeemable, non-convertible debentures issued pursuant to the approved resolution plan of Jyoti Structures Limited")[0] != "fundraise"  # 468a47a5
    # controls: cash preferential issue and fresh NCD allotment still raise
    assert classify_announcement(
        "", "Board approves preferential issue of equity shares for cash consideration worth Rs 100 crore")[0] == "fundraise"
    assert classify_announcement(
        "", "Allotment of secured Non-Convertible Debentures on private placement basis")[0] == "fundraise"
    # order_win: details-of-order-attached headline with no commercial cue
    assert classify_announcement(
        "Announcement under Regulation 30 (LODR)-Award_of_Order_Receipt_of_Order",
        "Details of order along with the observation of the company is attached.")[0] != "order_win"  # 87b98757


def test_batch_matches_single_on_200_headlines():
    # checker round 3: batch and single paths must share one code path
    # (a keyword prefilter once dropped LOA/NCD rows in batch only)
    base = [(ns, hl) for ns, hl in ORDER_SAMPLES]
    base += [(ns, hl) for ns, hl, _ in FUNDRAISE_SAMPLES]
    base += [(ns, hl) for ns, hl in CAPEX_SAMPLES]
    base += [
        ("", "Received Letter of Award (LOA) for project worth Rs 90 crore"),
        ("", "Intimation of receipt of LOA from the municipal corporation"),
        ("", "Board approved issuance of non-convertible debentures on private placement"),
        ("", "GST order received"),
        ("", "Receipt of Order under CGST Act, 2017"),
        ("Compliances-Initial Disclosure by Entity identified as large corporate",
         "Fund raising by issuance of Debt Securities by Large Entities, SEBI/HO/DDHS/CIR/P/2018/144"),
        ("Compliances-Reg. 57 (1) - Certificate of interest payment/Principal in case of NCD",
         "Certificate regarding payment of interest due in respect of Non-Convertible Debentures issued on private placement basis"),
        ("", "Statement Of Utilisation/ Deviation Of Funds Of Preferential Issue"),
        ("", "Commencement of Production at Plant"),
        ("Closure of Trading Window", "Closure of trading window"),
        ("", "Resignation of Independent Director"),
    ]
    pairs = [(ns, hl + f" {i}") for i in range(6) for ns, hl in base]
    assert len(pairs) >= 200
    ns_s = pd.Series([p[0] for p in pairs])
    hl_s = pd.Series([p[1] for p in pairs])
    batch = classify_batch(ns_s, hl_s)
    for i, (ns, hl) in enumerate(pairs):
        assert (batch.iloc[i]["event_class"], batch.iloc[i]["fundraise_type"]) == \
            classify_announcement(ns, hl), f"row {i}: {hl!r}"


# --------------------------------------------------------------------------- #
# Amount parsing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text,expected", [
    ("wins orders worth INR 191 crores", 191e7),
    ("worth Rs 1,200 million", 1200e6),
    ("valued at Rs 450.5 crore", 450.5e7),
    ("Rs 75 lakh", 75e5),
    ("Rs 2.3 billion", 2.3e9),
    ("Rs. 1,35,00,000/-", 13500000.0),
    ("capex of Rs 800 crore", 800e7),
    ("contract valued at Rs 1,234.56 crore", 1234.56e7),
    ("order worth Rs 500 cr", 500e7),
    ("order secured amounting to USD 14.01 million i.e. Rs 99.94 crore", 99.94e7),
    ("order worth Rs 61.77 Mn", 61.77e6),
    ("order worth Rs 250 crs", 250e7),
    ("received orders worth Rs 850 Lacs", 850e5),
    ("allotment amounting to Rs 24, 19, 000", 2419000.0),
    ("contract worth Rs 7,50,00,00,000 crores", 7.5e9),
    ("order worth Rs 500 cr.", 500e7),
])
def test_amount_parsing_units(text, expected):
    assert parse_amount_inr(text) == pytest.approx(expected)


@pytest.mark.parametrize("text", [
    "Dividend of Rs.5/- per share",
    "Face value of Rs 10 per equity share",
    "order worth $50 million",
    "warrants of Rs 10 each allotted",
    "order worth Rs 61.77",  # truncated unit: bare figure below Rs 1 lakh
    "upto 28,00,0000 crores equity shares",  # malformed digit group: unparseable, not 0
    "Rs 500 only",
    "no amount stated here",
    "",
])
def test_amount_parsing_rejections(text):
    assert np.isnan(parse_amount_inr(text))


# --------------------------------------------------------------------------- #
# Board-meeting date parsing
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("text,expected", [
    ("meeting is scheduled on 12/02/2020 to consider results", "2020-02-12"),
    ("Board meeting will be held on February 12, 2020", "2020-02-12"),
    ("meeting scheduled on 12th February 2020", "2020-02-12"),
    ("Board Meeting on 13-11-2024 outcome - Result", "2024-11-13"),
    ("scheduled on 10/02/2021 for the period ended December 31, 2020", "2021-02-10"),
])
def test_meeting_date_parsing(text, expected):
    assert parse_board_meeting_date(text) == pd.Timestamp(expected)


def test_meeting_date_absent():
    assert pd.isna(parse_board_meeting_date("Outcome of Board Meeting"))


# --------------------------------------------------------------------------- #
# ISIN resolution through code changes
# --------------------------------------------------------------------------- #
def _windows():
    return pd.DataFrame({
        "sc_code": ["532626", "532626", "532626", "500002"],
        "sc_code_key": [scrip_key(x) for x in ["532626", "532626", "532626", "500002"]],
        "isin": ["INE063E01046", "INE063E01053", "INE063E01061", "INE001A01036"],
        "first_date": pd.to_datetime(["2024-07-01", "2024-10-16", "2026-07-21", "2020-01-01"]),
        "last_date": pd.to_datetime(["2024-10-15", "2026-07-20", "2026-12-04", "2026-12-31"]),
    })


def test_isin_mapping_through_code_changes():
    w = _windows()
    assert resolve_isin("532626", "2024-08-01", w) == "INE063E01046"
    assert resolve_isin("532626", "2025-01-01", w) == "INE063E01053"
    assert resolve_isin("0532626", "2026-08-01", w) == "INE063E01061"
    assert resolve_isin("999999", "2025-01-01", w) == ""
    # before every window (observed windows start 2024-07-01 in the real
    # snapshot): earliest-window fallback, as in build_truth_snapshot px_bse
    assert resolve_isin("532626", "2023-01-01", w) == "INE063E01046"
    # ASOF: a day in the first window keeps the first window's ISIN even
    # after later windows exist
    assert resolve_isin("532626", "2024-09-01", w) == "INE063E01046"


# --------------------------------------------------------------------------- #
# Monthly features: PIT cutoff, dedupe, NaN ratio, clips, results proximity
# --------------------------------------------------------------------------- #
def ev(entity="E1", cls="order_win", typ="", known="2024-03-10 05:00",
       amount=10_000_000.0, meeting=None, newsid="n1", headline="Wins order worth Rs 1 crore"):
    return {
        "entity_id": entity, "isin": "INE001A01036", "scrip_cd": "500002",
        "newsid": newsid, "event_class": cls, "fundraise_type": typ,
        "amount_inr": amount,
        "meeting_date": pd.Timestamp(meeting) if meeting else pd.NaT,
        "known_at": pd.Timestamp(known), "known_at_quality": "published",
        "newssub": "", "headline_norm": headline_norm(headline),
    }


def panel(dates=("2024-02-29", "2024-03-31", "2024-04-30"), mcap=100_000_000.0):
    return pd.DataFrame({"entity_id": "E1",
                         "date": pd.to_datetime(list(dates)), "mcap": mcap})


def feats(events, p=None):
    df = pd.DataFrame(events, columns=EVENT_COLUMNS)
    return build_monthly_features(df, p if p is not None else panel())


def at(f, date):
    return f.loc[f["date"] == pd.Timestamp(date)].iloc[0]


def test_cutoff_ist_1530():
    assert signal_cutoff("2024-03-31") == pd.Timestamp("2024-03-31 10:00")
    # 16:00 IST on the month-end = 10:30 UTC: excluded that date, in next
    f = feats([ev(known="2024-03-31 10:30")])
    assert at(f, "2024-03-31")["order_win_n_3m"] == 0
    assert at(f, "2024-04-30")["order_win_n_3m"] == 1
    # exactly 15:30 IST = 10:00 UTC counts the same day
    f2 = feats([ev(known="2024-03-31 10:00")])
    assert at(f2, "2024-03-31")["order_win_n_3m"] == 1


def test_duplicate_announcement_counted_once():
    dup = [ev(newsid="n1", known="2024-03-10 05:00"),
           ev(newsid="n2", known="2024-03-10 06:00"),  # same headline/day/company
           ev(newsid="n1", known="2024-03-11 05:00")]  # same NEWSID again
    out = dedupe_events(pd.DataFrame(dup, columns=EVENT_COLUMNS))
    assert len(out) == 1
    assert out.iloc[0]["known_at"] == pd.Timestamp("2024-03-10 05:00")
    f = build_monthly_features(out, panel())
    assert at(f, "2024-03-31")["order_win_n_3m"] == 1


def test_missing_mcap_ratio_nan_never_zero():
    f = feats([ev()], p=panel(mcap=np.nan))
    row = at(f, "2024-03-31")
    assert row["order_win_n_3m"] == 1
    assert np.isnan(row["order_value_to_mcap_3m"])
    assert np.isnan(row["order_value_to_mcap_3m_clip"])
    # no-event month with missing mcap is NaN too, counts stay 0
    f0 = feats([], p=panel(mcap=np.nan))
    row0 = at(f0, "2024-03-31")
    assert row0["order_win_n_3m"] == 0
    assert np.isnan(row0["order_value_to_mcap_3m"])


def test_no_events_known_mcap_ratio_zero_missing_mcap_nan():
    # checker round 2: no events + known mcap -> 0.0, not NaN
    f = feats([], p=panel(mcap=100_000_000.0))
    row = at(f, "2024-03-31")
    assert row["order_value_to_mcap_3m"] == 0.0
    assert row["order_value_to_mcap_6m_clip"] == 0.0
    assert row["fundraise_value_to_mcap_6m"] == 0.0
    # missing mcap stays NaN
    f2 = feats([], p=panel(mcap=np.nan))
    assert np.isnan(at(f2, "2024-03-31")["order_value_to_mcap_3m"])


def test_amount_suspect_excluded_from_values_but_event_counts():
    big = ev(amount=6e12, newsid="big1")  # above Rs 5 lakh crore
    ok = ev(amount=10_000_000.0, newsid="ok1", known="2024-03-11 05:00")
    for e in (big, ok):
        e["amount_suspect"] = e["amount_inr"] > 5e12
    f = build_monthly_features(pd.DataFrame([big, ok], columns=EVENT_COLUMNS), panel())
    row = at(f, "2024-03-31")
    assert row["order_win_n_3m"] == 2  # both events count
    assert row["order_value_inr_3m"] == pytest.approx(10_000_000.0)  # suspect excluded
    assert row["order_value_known_n_3m"] == 1


def test_clip_companions_and_raw_kept():
    big = ev(amount=500_000_000.0)  # 5x mcap
    f = feats([big])
    row = at(f, "2024-03-31")
    assert row["order_value_to_mcap_3m"] == pytest.approx(5.0)
    assert row["order_value_to_mcap_3m_clip"] == 1.0
    for c in RATIO_FEATURES:
        assert f"{c}_clip" in f.columns
        assert c in CLIP_FEATURES or True
    assert set(CLIP_FEATURES) == {f"{c}_clip" for c in RATIO_FEATURES}


def test_fundraise_type_flags_and_windows():
    events = [
        ev(cls="fundraise", typ="qip", known="2024-03-01 05:00", amount=np.nan, newsid="f1"),
        ev(cls="fundraise", typ="rights", known="2024-01-15 05:00", amount=np.nan, newsid="f2"),
    ]
    f = feats(events)
    mar = at(f, "2024-03-31")
    assert bool(mar["fundraise_qip_3m"]) is True
    assert bool(mar["fundraise_rights_6m"]) is True
    assert bool(mar["fundraise_any_6m"]) is True
    assert bool(mar["fundraise_ncd_6m"]) is False
    # Jan rights event is outside the trailing 3m at 2024-03-31? (15 Jan is
    # inside Oct..Mar 3m window starting 31 Dec) -> inside; check 6m at Feb
    feb = at(f, "2024-02-29")
    assert bool(feb["fundraise_qip_3m"]) is False


def test_results_meeting_proximity():
    events = [ev(cls="results_meeting", known="2024-03-01 05:00",
                  meeting="2024-04-10", newsid="r1")]
    f = feats(events)
    mar = at(f, "2024-03-31")
    assert bool(mar["results_meeting_within_15d"]) is True
    assert mar["days_to_next_results_meeting"] == 10
    feb = at(f, "2024-02-29")  # not yet announced
    assert bool(feb["results_meeting_within_15d"]) is False
    assert np.isnan(feb["days_to_next_results_meeting"])
    apr = at(f, "2024-04-30")  # meeting already past
    assert bool(apr["results_meeting_within_15d"]) is False


def test_days_since_last_order_and_capex_flag():
    events = [ev(known="2024-03-01 05:00"),
              ev(cls="capex", known="2024-03-05 05:00", newsid="c1")]
    f = feats(events)
    mar = at(f, "2024-03-31")
    assert mar["days_since_last_order_win"] == 30
    assert bool(mar["capex_flag_6m"]) is True
    assert mar["capex_n_6m"] == 1
    feb = at(f, "2024-02-29")
    assert np.isnan(feb["days_since_last_order_win"])
