"""Offline synthetic tests for the T-315 event spotter (no real stores)."""

import os

os.environ["REALITY_DATA_ROOT"] = ""

import numpy as np
import pandas as pd
import pytest

from reality_engine.research.event_spotter import (
    BLACK_SWANS,
    FEATURE_COLUMNS,
    NeutralisedAccumulator,
    QuantityStore,
    SpotterData,
    _sector_mean_scores,
    assign_terciles,
    dedupe_events,
    generate_commodity_events,
    generate_policy_events,
    monthly_sector_event_feature,
    sector_only_scores,
    shuffle_edges_by_type,
    spot,
    validate_anchors,
)

T = pd.Timestamp("2022-06-01")


def _nodes():
    rows = [
        ("company:INE000A01001", "ENT_A", "INE000A01001", "Textiles"),
        ("company:INE000B01002", "ENT_B", "INE000B01002", "Metals & Mining"),
        ("company:INE000C01003", "ENT_C", "INE000C01003", "Chemicals"),
        ("company:INE000D01004", "ENT_D", "INE000D01004", "Information Technology"),
        ("company:INE000E01005", "ENT_E", "INE000E01005", "Information Technology"),
        ("company:INE000F01006", "ENT_F", "INE000F01006", "Textiles"),
        ("sector:textiles", None, None, None),
        ("sector:metals_mining", None, None, None),
        ("sector:chemicals", None, None, None),
        ("policy_theme:test_policy", None, None, None),
    ]
    return pd.DataFrame(rows, columns=["node_id", "entity_id", "isin", "sector_ours"]) \
        .assign(node_type="company", name="x")


def _edge(src, dst, etype, direction=0, weight=1.0, known="2022-01-01"):
    return {"src_node_id": src, "dst_node_id": dst, "edge_type": etype,
            "direction": direction, "weight": weight,
            "known_at": pd.Timestamp(known) if known else pd.NaT,
            "src_table": "synthetic", "src_doc": f"doc:{src}->{dst}",
            "src_row": "row1", "derivation_method": "synthetic"}


def _edges():
    rows = [
        # Commodity: crude. A buyer (Textiles), B producer sector (Metals).
        _edge("company:INE000A01001", "commodity:crude_brent",
              "input_output_commodity", -1, 0.5),
        _edge("company:INE000B01002", "commodity:crude_brent",
              "input_output_commodity", -1, 0.5),
        # Future buyer known after the event date: must be excluded PIT.
        _edge("company:INE000F01006", "commodity:crude_brent",
              "input_output_commodity", -1, 0.5, known="2023-01-01"),
        # FX: D exporter (+1), E importer (-1).
        _edge("company:INE000D01004", "commodity:usdinr", "import_export_geo", 1, 1.0),
        _edge("company:INE000E01005", "commodity:usdinr", "import_export_geo", -1, 1.0),
        # Policy: A direct +1; textiles sector -1 (members A, F); future D edge.
        _edge("company:INE000A01001", "policy_theme:test_policy",
              "policy_exposure", 1, 1.0),
        _edge("sector:textiles", "policy_theme:test_policy",
              "policy_exposure", -1, 1.0),
        _edge("company:INE000D01004", "policy_theme:test_policy",
              "policy_exposure", 1, 1.0, known="2023-06-01"),
        # Sector membership (dated).
        _edge("company:INE000A01001", "sector:textiles", "sector_membership"),
        _edge("company:INE000F01006", "sector:textiles", "sector_membership"),
        _edge("company:INE000C01003", "sector:chemicals", "sector_membership"),
        _edge("company:INE000B01002", "sector:metals_mining", "sector_membership"),
        # Supplier A-B (B is only a 2-hop neighbour for the policy event).
        _edge("company:INE000A01001", "company:INE000B01002", "supplier_customer"),
        # Static sector_io prior: textiles -> chemicals.
        _edge("sector:textiles", "sector:chemicals", "sector_io", known=None),
    ]
    return pd.DataFrame(rows)


def _qty():
    rows = [
        # A: raw material 0.4 known before T; a later row must be ignored PIT.
        {"entity_id": "ENT_A", "known_at": pd.Timestamp("2022-03-01"),
         "raw_material_to_rev": 0.4, "export_share": np.nan,
         "import_share": np.nan, "net_fx_share": np.nan},
        {"entity_id": "ENT_A", "known_at": pd.Timestamp("2022-12-01"),
         "raw_material_to_rev": 0.9, "export_share": np.nan,
         "import_share": np.nan, "net_fx_share": np.nan},
        {"entity_id": "ENT_D", "known_at": pd.Timestamp("2022-03-01"),
         "raw_material_to_rev": np.nan, "export_share": 0.30,
         "import_share": np.nan, "net_fx_share": np.nan},
        {"entity_id": "ENT_E", "known_at": pd.Timestamp("2022-03-01"),
         "raw_material_to_rev": np.nan, "export_share": np.nan,
         "import_share": 0.20, "net_fx_share": np.nan},
    ]
    return pd.DataFrame(rows)


@pytest.fixture()
def data():
    return SpotterData(_edges(), _nodes(), QuantityStore(_qty()), None)


def _by_company(df):
    return {r.company: r for r in df.itertuples(index=False)}


def test_spot_columns_and_sort(data):
    df = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
               "change": 0.10}, T, data)
    for col in ("company", "isin", "score", "sign", "sized_effect", "unit",
                "path", "source_docs"):
        assert col in df.columns
    assert list(df["score"]) == sorted(df["score"], reverse=True)


def test_pit_future_edge_excluded(data):
    df = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
               "change": 0.10}, T, data)
    assert "ENT_F" not in set(df["company"])  # edge known 2023-01-01 > T
    df2 = spot({"event_type": "policy", "node_id": "policy_theme:test_policy"},
               T, data)
    assert "ENT_D" not in set(df2["company"])  # direct edge known 2023-06-01 > T


def test_pit_future_quantity_ignored(data):
    # A's later raw_material row (0.9, known 2022-12-01) must not be used at T.
    df = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
               "change": 0.10}, T, data)
    a = _by_company(df)["ENT_A"]
    assert a.sized_effect == pytest.approx(-0.04)  # -0.4 * 0.10, not -0.09


def test_buyer_vs_producer_sign_and_size(data):
    df = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
               "change": 0.10}, T, data)
    by = _by_company(df)
    assert by["ENT_A"].score < 0 and by["ENT_A"].sign == -1  # buyer loses
    assert by["ENT_A"].sized_effect == pytest.approx(-0.04)
    assert by["ENT_A"].unit == "expected_margin_fraction"
    assert by["ENT_B"].score > 0 and by["ENT_B"].sign == 1  # producer gains
    assert by["ENT_B"].sized_effect == pytest.approx(0.10)
    assert by["ENT_B"].unit == "expected_revenue_fraction"
    assert "input_output_commodity" in by["ENT_A"].path
    assert by["ENT_A"].source_docs


def test_exporter_vs_importer_sign_and_size(data):
    df = spot({"event_type": "fx", "node_id": "commodity:usdinr",
               "change": 0.05}, T, data)
    by = _by_company(df)
    # INR depreciation (change > 0): exporter gains, importer loses.
    assert by["ENT_D"].sized_effect == pytest.approx(0.30 * 0.05)
    assert by["ENT_E"].sized_effect == pytest.approx(-0.20 * 0.05)


def test_hop_decay_supplier_and_sector(data):
    df = spot({"event_type": "policy", "node_id": "policy_theme:test_policy"},
              T, data)
    by = _by_company(df)
    # A: direct +1 plus textiles-sector (-1 x 0.5) = +0.5.
    assert by["ENT_A"].score == pytest.approx(0.5)
    # F: sector-mediated only: -1 x 0.5 = -0.5.
    assert by["ENT_F"].score == pytest.approx(-0.5)
    # B: supplier 2-hop only = 0.5 x A's direct score (0.5) = 0.25.
    assert by["ENT_B"].score == pytest.approx(0.25)
    # C: chemicals member, downstream of textiles via sector_io:
    # 0.5 x textiles mean direct score ((0.5 + -0.5)/2 = 0) = 0 -> exposed, score 0.
    assert "ENT_C" in by


def test_duplicate_evidence_edges_averaged_not_summed():
    edges = pd.concat([_edges(), _edges().iloc[[3]]], ignore_index=True)  # dup D->usdinr
    dup = SpotterData(edges, _nodes(), QuantityStore(_qty()), None)
    df = spot({"event_type": "fx", "node_id": "commodity:usdinr",
               "change": 0.05}, T, dup)
    by = _by_company(df)
    # Same sized effect as the single-edge case, not doubled.
    assert by["ENT_D"].sized_effect == pytest.approx(0.30 * 0.05)


def test_shuffle_changes_links_not_dates():
    edges = _edges()
    shuffled = shuffle_edges_by_type(edges, seed=42)
    assert list(shuffled["known_at"]) == list(edges["known_at"])
    assert list(shuffled["edge_type"]) == list(edges["edge_type"])
    assert list(shuffled["weight"]) == list(edges["weight"])
    # Company endpoints permuted within type: at least one company link changes.
    changed = (shuffled["src_node_id"] != edges["src_node_id"]).sum() \
        + (shuffled["dst_node_id"] != edges["dst_node_id"]).sum()
    assert changed > 0
    # Edge counts per type preserved.
    assert shuffled.groupby("edge_type").size().equals(edges.groupby("edge_type").size())


def test_shuffled_spot_differs(data):
    shuffled = SpotterData(shuffle_edges_by_type(_edges(), seed=42), _nodes(),
                           QuantityStore(_qty()), None)
    real = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
                 "change": 0.10}, T, data)
    fake = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
                 "change": 0.10}, T, shuffled)
    assert list(fake["company"]) != list(real["company"]) \
        or list(fake["score"]) != list(real["score"])


def test_sector_only_baseline_constant_within_sector():
    scores = {"ENT_A": 2.0, "ENT_F": 4.0, "ENT_B": -1.0}
    sectors = {"ENT_A": "textiles", "ENT_F": "textiles", "ENT_B": "metals_mining"}
    out = sector_only_scores(scores, sectors)
    assert out["ENT_A"] == out["ENT_F"] == pytest.approx(3.0)
    assert out["ENT_B"] == pytest.approx(-1.0)


def test_policy_event_generation_grouping(data):
    events = generate_policy_events(data, min_companies=2,
                                    start=pd.Timestamp("2021-01-01"),
                                    end=pd.Timestamp("2023-01-01"))
    # One theme, one cluster at 2022-01-01 (the 2023-06-01 edge is outside window
    # and would be a separate cluster if in window).
    assert len(events) == 1
    assert events[0]["date"] == pd.Timestamp("2022-01-01")
    assert events[0]["n_touched"] >= 2


def test_anchor_names_exist():
    nodes = ["commodity:crude", "commodity:usdinr", "supply_theme:logistics"]
    assert validate_anchors(nodes)  # real BLACK_SWANS anchors all present
    assert {a["node_id"] for a in BLACK_SWANS} <= set(nodes)
    with pytest.raises(ValueError, match="crude_brent"):
        validate_anchors(["commodity:usdinr"],
                         anchors=[{"node_id": "commodity:crude_brent"}])


def test_direction_zero_never_carries_sign():
    rows = [
        _edge("company:INE000A01001", "policy_theme:test_policy",
              "policy_exposure", 0, 1.0),
        _edge("company:INE000B01002", "policy_theme:test_policy",
              "policy_exposure", 0, 1.0),
        _edge("sector:textiles", "policy_theme:test_policy",
              "policy_exposure", 0, 1.0),
        _edge("company:INE000A01001", "sector:textiles", "sector_membership"),
        _edge("company:INE000F01006", "sector:textiles", "sector_membership"),
        _edge("company:INE000A01001", "company:INE000C01003", "supplier_customer"),
    ]
    data = SpotterData(pd.DataFrame(rows), _nodes(), QuantityStore(_qty()), None)
    df = spot({"event_type": "policy", "node_id": "policy_theme:test_policy"},
              T, data)
    assert len(df) > 0  # exposure exists...
    assert (df["score"] == 0).all()  # ...but no sign anywhere, incl. 2-hop C
    assert (df["sign"] == 0).all()


def test_neutralisation_removes_planted_size_effect():
    acc = NeutralisedAccumulator()
    # Large size tercile returns +10% for everyone; small tercile 0%.
    # Winners concentrate in large, losers in small (raw spread +8pp), but
    # within every bucket winners == losers, so neutralised spread is 0.
    for i in range(18):
        acc.add_pair("2022-01", "2021-2023", "6m", "e1", "textiles", 2, 1, True, 0.10)
        acc.add_pair("2022-01", "2021-2023", "6m", "e1", "textiles", 0, 1, False, 0.0)
    for i in range(2):
        acc.add_pair("2022-01", "2021-2023", "6m", "e1", "textiles", 2, 1, False, 0.10)
        acc.add_pair("2022-01", "2021-2023", "6m", "e1", "textiles", 0, 1, True, 0.0)
    monthly = acc.monthly()
    assert monthly[("2022-01", "2021-2023", "6m")] == pytest.approx(0.0, abs=1e-12)
    # Tercile helper: NaN lands in the middle, ranks are monotone.
    assert assign_terciles([1.0, np.nan, 3.0, 2.0]) == [0, 1, 2, 1]


def test_event_dedupe_merges_same_month_overlap():
    def ev(eid, date):
        return {"event_id": eid, "date": pd.Timestamp(date)}
    events = [ev("e1", "2022-01-05"), ev("e2", "2022-01-20"),
              ev("e3", "2022-01-10"), ev("e4", "2022-02-05")]
    exposed = {"e1": {"a", "b", "c", "d"}, "e2": {"a", "b", "c", "x"},
               "e3": {"y", "z"}, "e4": {"a", "b", "c", "d"}}
    reps, assign = dedupe_events(events, exposed)
    assert reps == ["e1", "e3", "e4"]
    assert assign["e2"] == "e1" and assign["e4"] == "e4"


def test_panel_data_pickles_for_workers():
    import pickle
    from reality_engine.research.event_spotter import PanelData
    frame = pd.DataFrame([
        {"entity_id": "ENT_A", "isin": "INE000A01001",
         "date": pd.Timestamp("2022-01-31"), "sector": "Textiles",
         "adv_20d": 1e7, "mcap": 5e9, "ret_ex_6m": 0.1, "ret_ex_12m": 0.2,
         "ret_ex_24m": 0.3, "ttm_rev": 1e8, "op_margin": 0.1},
    ])
    loaded = pickle.loads(pickle.dumps(PanelData(frame)))
    row = loaded.row("ENT_A", pd.Timestamp("2022-01-31"))
    assert row.sector == "Textiles" and row.mcap == 5e9


def test_spotter_data_pickles_for_workers(data):
    import pickle
    loaded = pickle.loads(pickle.dumps(data))
    a = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
              "change": 0.10}, T, data)
    b = spot({"event_type": "commodity", "node_id": "commodity:crude_brent",
              "change": 0.10}, T, loaded)
    assert list(a["company"]) == list(b["company"])
    assert list(a["score"]) == list(b["score"])


def test_commodity_event_generation_pit():
    # Monthly series: calm history then a spike; event only at the spike's
    # known date, with the change signed by the spike direction.
    dates = pd.date_range("2018-01-31", periods=48, freq="ME")
    # Alternating +/-1% log levels: 1m changes are +/-0.02 (z = +/-1, no event);
    # the final +0.30 log spike then has |z| >> 2 against that history.
    lc = np.array([0.01 if i % 2 else -0.01 for i in range(48)])
    lc[-1] += 0.30
    closes = 100.0 * np.exp(lc)
    rows = []
    for d, c in zip(dates, closes):
        rows.append({"series_code": "daily_crude_brent", "obs_date": d,
                     "close": float(c), "known_at": d + pd.Timedelta(days=1)})
    macro = pd.DataFrame(rows)
    events = generate_commodity_events(
        macro, series_map={"crude_brent": "daily_crude_brent"},
        start=pd.Timestamp("2021-01-01"), end=pd.Timestamp("2026-01-01"))
    assert len(events) == 1
    assert events[0]["date"] == dates[-1] + pd.Timedelta(days=1)
    assert events[0]["change"] > 0
    # No event can be emitted before enough trailing history exists.
    early = generate_commodity_events(
        macro, series_map={"crude_brent": "daily_crude_brent"},
        start=pd.Timestamp("2018-01-01"), end=pd.Timestamp("2019-01-01"))
    assert early == []


# --------------------------------------------------------------------------- #
# Monthly sector event feature (T-315): window sums, NaN-vs-0, PIT
# --------------------------------------------------------------------------- #
def _toy_panel():
    rows = []
    for d in ("2022-01-31", "2022-06-30", "2022-07-31"):
        for ent, isin, sec in (
            ("ENT_A", "INE000A01001", "Textiles"),
            ("ENT_F", "INE000F01006", "Textiles"),
            ("ENT_B", "INE000B01002", "Metals & Mining"),
            ("ENT_C", "INE000C01003", "Chemicals"),
        ):
            rows.append({"date": pd.Timestamp(d), "entity_id": ent,
                         "isin": isin, "sector": sec})
    return pd.DataFrame(rows)


def _toy_events():
    return [
        (pd.Timestamp("2021-06-15"), {"textiles": 10.0}),
        (pd.Timestamp("2022-01-15"), {"textiles": 0.5, "metals_mining": -0.2}),
        (pd.Timestamp("2022-06-30"), {"textiles": -0.5}),
        (pd.Timestamp("2022-07-15"), {"textiles": 2.0}),
    ]


def _feat_at(frame, date, ent):
    row = frame[(frame["date"] == pd.Timestamp(date))
                & (frame["entity_id"] == ent)]
    assert len(row) == 1
    return row.iloc[0]


def test_feature_window_sums():
    out = monthly_sector_event_feature(_toy_panel(), _toy_events())
    # D=2022-01-31, textiles: 6m window holds only 2022-01-15 (+0.5);
    # 12m also holds 2021-06-15 (+10) -> 10.5 over 2 events.
    a = _feat_at(out, "2022-01-31", "ENT_A")
    assert a["w7_sector_event_6m"] == pytest.approx(0.5)
    assert a["w7_sector_event_12m"] == pytest.approx(10.5)
    assert a["w7_sector_event_n12m"] == pytest.approx(2.0)
    # D=2022-06-30, textiles: 6m/12m both hold +0.5 and -0.5 (2021-06-15 is
    # outside the 12m window) -> sum 0.0 over 2 events.
    a = _feat_at(out, "2022-06-30", "ENT_A")
    assert a["w7_sector_event_6m"] == pytest.approx(0.0)
    assert a["w7_sector_event_12m"] == pytest.approx(0.0)
    assert a["w7_sector_event_n12m"] == pytest.approx(2.0)
    # Metals at D=2022-06-30: only the 2022-01-15 event scored the sector.
    b = _feat_at(out, "2022-06-30", "ENT_B")
    assert b["w7_sector_event_12m"] == pytest.approx(-0.2)
    assert b["w7_sector_event_n12m"] == pytest.approx(1.0)
    # D=2022-07-31, textiles: 6m drops 2022-01-15 (-0.5 + 2.0 = 1.5);
    # 12m holds three events (0.5 - 0.5 + 2.0 = 2.0).
    a = _feat_at(out, "2022-07-31", "ENT_A")
    assert a["w7_sector_event_6m"] == pytest.approx(1.5)
    assert a["w7_sector_event_12m"] == pytest.approx(2.0)
    assert a["w7_sector_event_n12m"] == pytest.approx(3.0)


def test_feature_nan_vs_zero():
    out = monthly_sector_event_feature(_toy_panel(), _toy_events())
    # Chemicals is never scored by any event: NaN, never imputed to 0.
    c = _feat_at(out, "2022-06-30", "ENT_C")
    assert pd.isna(c["w7_sector_event_6m"])
    assert pd.isna(c["w7_sector_event_12m"])
    assert pd.isna(c["w7_sector_event_n12m"])
    # Textiles at 2022-06-30 IS scored but its means cancel: 0.0, not NaN.
    a = _feat_at(out, "2022-06-30", "ENT_A")
    assert a["w7_sector_event_6m"] == 0.0 and not pd.isna(a["w7_sector_event_6m"])
    # Every company in a scored sector gets the same sector value.
    f = _feat_at(out, "2022-06-30", "ENT_F")
    assert f["w7_sector_event_12m"] == a["w7_sector_event_12m"]


def test_feature_pit_no_future_event():
    out = monthly_sector_event_feature(_toy_panel(), _toy_events())
    # The 2022-07-15 textiles event (+2.0) must not enter any row at
    # D=2022-06-30 (12m is 0.0 there, not 2.0), and known_at == D always.
    a = _feat_at(out, "2022-06-30", "ENT_A")
    assert a["w7_sector_event_12m"] == pytest.approx(0.0)
    assert (out["known_at"] == out["date"]).all()
    assert set(out.columns) == {"date", "known_at", "entity_id", "isin",
                                *FEATURE_COLUMNS}


def test_feature_sector_means_and_column_names():
    means = _sector_mean_scores(
        {"ENT_A": 2.0, "ENT_F": 4.0, "ENT_B": -1.0, "ENT_X": 9.0},
        {"ENT_A": "textiles", "ENT_F": "textiles",
         "ENT_B": "metals_mining", "ENT_X": None})
    assert means == {"textiles": pytest.approx(3.0),
                     "metals_mining": pytest.approx(-1.0)}
    # Column names pass factor_loop's future-outcome refusal.
    from reality_engine.research.factor_loop import reject_future_outcome_column
    for col in FEATURE_COLUMNS:
        assert reject_future_outcome_column(col, "extra feature") == col
        assert not col.startswith(("ret_", "fwd_", "score_"))


# --------------------------------------------------------------------------- #
# Fix round 1 (T-315, 10 Dec): panel-only as-of sector assignment (PIT)
# --------------------------------------------------------------------------- #
def _asof_panel():
    rows = [
        # ENT_A changes label after the January panel date.
        ("2022-01-31", "ENT_A", "INE000A01001", "Textiles"),
        ("2022-02-28", "ENT_A", "INE000A01001", "Metals & Mining"),
        ("2022-01-31", "ENT_B", "INE000B01002", "Metals & Mining"),
        # ENT_F has no panel row at the January date (graph fallback would
        # have supplied a label under the old rule; panel-only must not).
        ("2022-02-28", "ENT_F", "INE000F01006", "Textiles"),
        # ENT_C has a row but no sector label at the as-of date.
        ("2022-01-31", "ENT_C", "INE000C01003", None),
        ("2022-02-28", "ENT_C", "INE000C01003", "Chemicals"),
    ]
    return pd.DataFrame(rows, columns=["date", "entity_id", "isin", "sector"]) \
        .assign(date=lambda d: pd.to_datetime(d["date"]))


def test_asof_sector_assignments_latest_on_or_before_event():
    from reality_engine.research.event_spotter import asof_sector_assignments
    panel = _asof_panel()
    # Event 2022-02-15: latest panel date <= event is 2022-01-31, so ENT_A
    # is textiles (its February metals_mining label is AFTER the event and
    # must never be used). ENT_F has no row at the as-of date and ENT_C has
    # no label there: both excluded, no graph fallback.
    m = asof_sector_assignments(panel, pd.Timestamp("2022-02-15"))
    assert m == {"ENT_A": "textiles", "ENT_B": "metals_mining"}
    # Event after the February panel date uses February labels.
    m2 = asof_sector_assignments(panel, pd.Timestamp("2022-03-01"))
    assert m2["ENT_A"] == "metals_mining"
    assert "ENT_B" not in m2  # no ENT_B panel row at 2022-02-28
    assert m2["ENT_F"] == "textiles" and m2["ENT_C"] == "chemicals"
    # Event before the first panel date: no as-of date, no assignments.
    assert asof_sector_assignments(panel, pd.Timestamp("2022-01-15")) == {}


def test_feature_sector_as_of_feature_month():
    # Rule 3: at feature month D the company's sector is its panel sector
    # at the latest panel date <= D (here each row's own month). A company
    # whose label changes gets each month's own sector value, and an event
    # mean grouped under the as-of-event sector never lands under the
    # later label.
    panel = pd.DataFrame([
        ("2022-01-31", "ENT_A", "INE000A01001", "Textiles"),
        ("2022-02-28", "ENT_A", "INE000A01001", "Metals & Mining"),
    ], columns=["date", "entity_id", "isin", "sector"]) \
        .assign(date=lambda d: pd.to_datetime(d["date"]))
    events = [
        (pd.Timestamp("2022-01-15"), {"textiles": 1.0}),
        (pd.Timestamp("2022-02-15"), {"metals_mining": 5.0}),
    ]
    out = monthly_sector_event_feature(panel, events)
    jan = _feat_at(out, "2022-01-31", "ENT_A")
    feb = _feat_at(out, "2022-02-28", "ENT_A")
    assert jan["w7_sector_event_12m"] == pytest.approx(1.0)
    # February textiles mean is out of the metals window for this company;
    # its 12m value is the metals mean only (5.0), never 1.0 + 5.0.
    assert feb["w7_sector_event_12m"] == pytest.approx(5.0)
    assert feb["w7_sector_event_n12m"] == pytest.approx(1.0)
