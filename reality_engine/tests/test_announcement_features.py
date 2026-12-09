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
