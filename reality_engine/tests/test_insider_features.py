"""T-276: point-in-time insider features (synthetic, no DB)."""

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.insider_features import (
    CLIP_FEATURES, EVENT_COLUMNS, RATIO_FEATURES, build_monthly_features,
    classify_person, classify_txn, dedupe_events, latest_revision_app_ids,
    map_symbol_to_entity,
)

SESSIONS = pd.bdate_range("2024-01-01", "2024-12-31")


def ev(entity="E1", person="Asha Shah", group=" director ", txn="market_buy",
       known="2024-03-10 10:00", qty=100.0, value=10000.0, before=1000.0,
       source="nse_insider", sid="1", acq_from="2024-03-08"):
    return {
        "entity_id": entity, "isin": "INE001A01028", "symbol_src": "AAA",
        "person": person, "person_norm": person.upper().replace(" ", ""),
        "person_group": group.strip(), "txn_class": txn, "qty": qty,
        "value_inr": value, "before_shares": before, "before_pct": 1.0,
        "acq_from": pd.Timestamp(acq_from), "acq_to": pd.Timestamp(acq_from),
        "known_at": pd.Timestamp(known), "known_at_quality": "published",
        "source": source, "source_id": sid,
    }


def panel(dates=("2024-02-29", "2024-03-31", "2024-04-30"), entity="E1", mcap=1_000_000.0):
    return pd.DataFrame({"entity_id": entity,
                         "date": pd.to_datetime(list(dates)),
                         "mcap": mcap})


def feats(events, p=None, sessions=SESSIONS):
    df = pd.DataFrame(events, columns=EVENT_COLUMNS)
    return build_monthly_features(df, p if p is not None else panel(), sessions)


def at(f, date):
    return f.loc[f["date"] == pd.Timestamp(date)].iloc[0]


def test_revision_chain_counts_once():
    filings = pd.DataFrame({
        "app_id": ["10", "11", "12", "20"],
        "prev_app_id": [None, "10", "11", None],
        "known_at_utc": pd.to_datetime(
            ["2024-03-01", "2024-03-05", "2024-03-09", "2024-03-02"]),
    })
    keep = latest_revision_app_ids(filings)
    assert keep == {"12", "20"}
    # Same trade disclosed in all three revisions + again by BSE: counts once.
    events = [ev(sid="10/D1", known="2024-03-01 10:00"),
              ev(sid="11/D1", known="2024-03-05 10:00"),
              ev(sid="12/D1", known="2024-03-09 10:00"),
              ev(sid="bse:1", known="2024-03-31 18:29", source="bse_insider")]
    events = [e for e in events if e["source_id"].split("/")[0] in keep
              or e["source"] == "bse_insider"]
    deduped = dedupe_events(pd.DataFrame(events, columns=EVENT_COLUMNS))
    assert len(deduped) == 1
    assert deduped.iloc[0]["known_at"] == pd.Timestamp("2024-03-09 10:00")


def test_known_at_after_signal_date_excluded():
    f = feats([ev(known="2024-04-05 10:00")])  # trade in March, published April
    assert at(f, "2024-03-31")["insider_net_3m_to_mcap"] == 0.0
    assert at(f, "2024-04-30")["insider_net_3m_to_mcap"] == pytest.approx(0.01)


def test_promoter_sale_is_not_a_buy_and_sets_veto():
    f = feats([ev(person="Promoter Ltd", group="promoter", txn="market_sell",
                  value=50000.0)])
    row = at(f, "2024-03-31")
    assert row["n_buyers_3m"] == 0
    assert row["insider_net_3m_to_mcap"] == pytest.approx(-0.05)
    assert row["promoter_net_6m_to_mcap"] == pytest.approx(-0.05)
    assert bool(row["promoter_sell_veto_6m"]) is True
    assert bool(row["cluster_buy_flag"]) is False


def test_isin_change_maps_to_one_company():
    windows = pd.DataFrame({
        "symbol": ["AAA", "AAA", "BBB"],
        "isin": ["INE001A01028", "INE001B01026", "INE001B01026"],
        "first_date": pd.to_datetime(["2020-01-01", "2024-06-01", "2024-06-01"]),
        "last_date": pd.to_datetime(["2024-05-31", "2026-12-31", "2026-12-31"]),
    })
    entities = pd.DataFrame({"isin": ["INE001A01028", "INE001B01026"],
                             "entity_id": ["E1", "E1"]})  # split: new ISIN, same entity
    rows = pd.DataFrame({
        "idx": [0, 1], "symbol": ["AAA", "BBB"],
        "known_day": pd.to_datetime(["2024-03-11", "2024-07-01"]),
    })
    mapped = map_symbol_to_entity(rows, windows, entities)
    assert mapped["entity_id"].tolist() == ["E1", "E1"]
    assert mapped["isin"].tolist() == ["INE001A01028", "INE001B01026"]


def test_cluster_flag_three_buyers_within_30_days():
    events = [ev(person=f"Buyer {i}", known=f"2024-03-{10 + i:02d} 10:00",
                 sid=str(i), value=1000.0 * (i + 1)) for i in range(3)]
    f = feats(events)
    row = at(f, "2024-03-31")
    assert bool(row["cluster_buy_flag"]) is True
    assert row["n_buyers_3m"] == 3
    assert row["days_since_last_buy"] == pytest.approx(19.0)  # Mar 12 -> Mar 31
    # Two buyers only: no cluster.
    f2 = feats(events[:2])
    assert bool(at(f2, "2024-03-31")["cluster_buy_flag"]) is False


def test_esop_and_pledge_do_not_count_as_market_signal():
    events = [ev(txn="esop_buy", value=30000.0),
              ev(person="Promoter Ltd", group="promoter", txn="pledge_create",
                 value=200000.0, sid="2")]
    f = feats(events)
    row = at(f, "2024-03-31")
    assert row["insider_net_6m_to_mcap"] == 0.0
    assert row["esop_buy_6m_to_mcap"] == pytest.approx(0.03)
    assert row["pledge_create_6m_to_mcap"] == pytest.approx(0.20)
    assert bool(row["promoter_sell_veto_6m"]) is False


def test_classifiers():
    assert classify_person("Promoters") == "promoter"
    assert classify_person("Promoter Group") == "promoter_group"
    assert classify_person("Key Managerial Personnel") == "kmp"
    assert classify_person("Employees/Designated Employees") == "designated_person"
    assert classify_person("-") == "other"
    assert classify_txn("Buy", "Market Purchase") == "market_buy"
    assert classify_txn("Sell", "Market Sale") == "market_sell"
    assert classify_txn("Buy", "ESOP") == "esop_buy"
    assert classify_txn("Pledge", "Pledge Creation") == "pledge_create"
    assert classify_txn("Pledge Revoke", "Revokation of Pledge") == "pledge_revoke"
    assert classify_txn("Sell", "Off Market") == "offmarket_sell"
    assert classify_txn("Acquisition", "Market") == "market_buy"


def test_buy_to_prior_holding_and_director_kmp_split():
    events = [ev(group="director", qty=100.0, before=1000.0, value=10000.0),
              ev(person="Kmp Person", group="kmp", qty=50.0, before=1000.0,
                 value=5000.0, sid="2", known="2024-03-15 10:00")]
    f = feats(events)
    row = at(f, "2024-03-31")
    assert row["nonprom_dir_kmp_net_3m_to_mcap"] == pytest.approx(0.015)
    assert row["promoter_net_3m_to_mcap"] == 0.0
    assert row["buy_to_prior_holding_3m"] == pytest.approx(0.15)


def test_no_events_company_gets_zero_features():
    f = feats([ev(entity="OTHER")])
    row = at(f, "2024-03-31")
    assert row["insider_net_3m_to_mcap"] == 0.0
    assert np.isnan(row["days_since_last_buy"])
    assert bool(row["has_insider_event_6m"]) is False


def test_after_close_on_month_end_excluded_then_included_next():
    # 10:30 UTC = 16:00 IST on Fri 2024-03-29, a panel (month-end) date:
    # published after the 15:30 IST close, so it must not count that day.
    p = panel(dates=("2024-02-29", "2024-03-29", "2024-04-30"))
    f = feats([ev(known="2024-03-29 10:30")], p=p)
    assert at(f, "2024-03-29")["insider_net_3m_to_mcap"] == 0.0
    assert at(f, "2024-04-30")["insider_net_3m_to_mcap"] == pytest.approx(0.01)
    # Exactly 15:30 IST (10:00 UTC) is at the close and counts the same day.
    f2 = feats([ev(known="2024-03-29 10:00")], p=p)
    assert at(f2, "2024-03-29")["insider_net_3m_to_mcap"] == pytest.approx(0.01)


def test_dedupe_published_beats_earlier_shard_fallback():
    bse = ev(known="2024-03-31 18:29", source="bse_insider", sid="bse:1")
    bse["known_at_quality"] = "shard_fallback"
    pub = ev(known="2024-04-02 05:00", source="nse_insider", sid="nse:1")
    deduped = dedupe_events(pd.DataFrame([bse, pub], columns=EVENT_COLUMNS))
    assert len(deduped) == 1
    assert deduped.iloc[0]["source"] == "nse_insider"
    assert deduped.iloc[0]["known_at"] == pd.Timestamp("2024-04-02 05:00")


def test_missing_mcap_no_events_ratios_nan_counts_zero():
    f = feats([ev(entity="OTHER")], p=panel(mcap=np.nan))
    row = at(f, "2024-03-31")
    for c in RATIO_FEATURES + CLIP_FEATURES:
        assert np.isnan(row[c]), c
    assert row["n_buyers_3m"] == 0
    assert row["n_market_events_6m"] == 0
    assert row["buy_to_prior_holding_3m"] == 0.0
    assert bool(row["cluster_buy_flag"]) is False
    assert bool(row["promoter_sell_veto_6m"]) is False
    assert bool(row["has_insider_event_6m"]) is False
    assert np.isnan(row["days_since_last_buy"])


def test_missing_mcap_with_event_ratios_nan_not_zero():
    f = feats([ev()], p=panel(mcap=np.nan))
    row = at(f, "2024-03-31")
    assert np.isnan(row["insider_net_3m_to_mcap"])
    assert np.isnan(row["insider_net_3m_to_mcap_clip"])
    assert bool(row["has_insider_event_6m"]) is True
    assert row["n_buyers_3m"] == 1


def test_clip_companions_winsorise_extreme_ratios():
    events = [ev(person="Promoter Ltd", group="promoter", txn="market_sell",
                 value=2_500_000.0)]
    f = feats(events)
    assert set(CLIP_FEATURES) <= set(f.columns)
    row = at(f, "2024-03-31")
    assert row["insider_net_3m_to_mcap"] == pytest.approx(-2.5)
    assert row["insider_net_3m_to_mcap_clip"] == pytest.approx(-1.0)
    assert row["promoter_net_selling_6m_to_mcap"] == pytest.approx(2.5)
    assert row["promoter_net_selling_6m_to_mcap_clip"] == pytest.approx(1.0)
    # In-range ratios pass through unchanged.
    row2 = at(feats([ev()]), "2024-03-31")
    assert row2["insider_net_3m_to_mcap_clip"] == pytest.approx(
        row2["insider_net_3m_to_mcap"])


def test_bse_acq_date_formats_day_first_dash_and_us_slash():
    from reality_engine.research.insider_features import parse_bse_acq_date
    got = parse_bse_acq_date(pd.Series([
        "4/20/2022 12:00:00 AM", "05-06-2019 00:00:00", "13-06-2019 00:00:00",
        "05-06-2019", "05-Jun-2019", None]))
    assert list(got[:5]) == [pd.Timestamp("2022-04-20"), pd.Timestamp("2019-06-05"),
                             pd.Timestamp("2019-06-13"), pd.Timestamp("2019-06-05"),
                             pd.Timestamp("2019-06-05")]
    assert pd.isna(got[5])
