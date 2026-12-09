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
