"""Hermetic tests for research/index_history.py (no network, no live stores).

Covers: derived-TRI arithmetic (hand-computed), proxy splice chaining and
continuity, canonical assembly labels (kind/proxy/source), and overlap
validation (exact match passes, a perturbed value is flagged).
"""

from __future__ import annotations

import datetime as dt

import pytest

from reality_engine.research import index_history as ih


def D(s):
    return dt.date.fromisoformat(s)


def _toy_series():
    nifty = {d: {D("2019-01-01"): 100.0, D("2019-01-02"): 110.0, D("2019-01-03"): 121.0}
             for d in ih.CANONICAL}.copy()
    tri = {
        "NIFTY 500": {D("2019-01-01"): 100.0, D("2019-01-02"): 101.0},
        "NIFTY MIDCAP 150": {D("2019-01-01"): 200.0, D("2019-01-02"): 202.0},
        "NIFTY SMALLCAP 250": {D("2019-01-01"): 300.0, D("2019-01-02"): 330.0,
                               D("2019-01-03"): 363.0},
    }
    bse = {
        "BSE Sensex": {D("2019-01-01"): 1000.0, D("2019-01-02"): 1010.0},
        "BSE IPO": {D("2019-01-01"): 50.0, D("2019-01-02"): 51.0},
        "BSE 250 SmallCap": {D("2019-01-03"): 726.0, D("2019-01-04"): 726.0},
    }
    return tri, bse


def test_derive_tri_hand_computed():
    rows = [("2019-01-01", 100.0, 3.65), ("2019-01-11", 110.0, None),
            ("2019-01-21", 121.0, 0.0)]
    out = dict(ih.derive_tri(rows))
    assert out["2019-01-01"] == 100.0
    # 100 * (110/100) * (1 + 0.8*3.65/100/365*10) = 110 * 1.0008
    assert out["2019-01-11"] == pytest.approx(110.088)
    # None yield treated as 0: 110.088 * (121/110) * (1 + 0) = 121.0968
    assert out["2019-01-21"] == pytest.approx(121.0968)
    # missing price rows are skipped, never interpolated
    out2 = dict(ih.derive_tri([("2019-01-01", 100.0, 0.0), ("2019-01-02", None, 0.0),
                               ("2019-01-03", 100.0, 0.0)]))
    assert list(out2) == ["2019-01-01", "2019-01-03"]


def test_splice_proxy_chaining():
    actual = {D("2019-01-03"): 726.0, D("2019-01-04"): 726.0}
    proxy = {D("2019-01-01"): 300.0, D("2019-01-02"): 330.0, D("2019-01-03"): 363.0}
    rows = ih.splice_proxy(actual, proxy, "NIFTY SMALLCAP 250", D("2019-01-01"))
    # factor = 726/363 = 2; proxy rows strictly before the splice only
    assert rows == [(D("2019-01-01"), 600.0, "tri", "NIFTY SMALLCAP 250"),
                    (D("2019-01-02"), 660.0, "tri", "NIFTY SMALLCAP 250")]
    with pytest.raises(ValueError):
        ih.splice_proxy(actual, {D("2019-01-01"): 1.0}, "X", D("2019-01-01"))


def test_assemble_labels_and_splice():
    tri, bse = _toy_series()
    df = ih.assemble(tri, bse, D("2019-01-01"), D("2019-01-04"))
    assert list(df.columns) == ["index_name", "date", "value", "kind", "source", "proxy"]
    small = df[df["index_name"] == "BSE 250 SmallCap"].sort_values("date")
    assert list(small["proxy"].dropna().unique()) == ["NIFTY SMALLCAP 250"]
    assert set(small["kind"]) == {"tri"}
    # continuity: last proxy value day before splice, then actual at splice
    vals = dict(zip(small["date"], small["value"]))
    assert vals[D("2019-01-02")] == pytest.approx(660.0)
    assert vals[D("2019-01-03")] == pytest.approx(726.0)
    assert (df["kind"] == "tri").all()
    assert set(df[df["proxy"].isna()]["index_name"]) == set(ih.CANONICAL)


def test_validate_overlap_flags_perturbation():
    tri, bse = _toy_series()
    df = ih.assemble(tri, bse, D("2019-01-01"), D("2019-01-04"))
    snap = {n: {r.date: r.value for r in g.itertuples()}
            for n, g in df.groupby("index_name")}
    ok = ih.validate_overlap(df, snap, "2019-01-01", "2019-01-04")
    assert all(v["n_mismatch_gt_tol"] == 0 for v in ok.values())
    snap["NIFTY 500"][D("2019-01-01")] *= 1.001  # 0.1% off: must flag
    bad = ih.validate_overlap(df, snap, "2019-01-01", "2019-01-04")
    assert bad["NIFTY 500"]["n_mismatch_gt_tol"] == 1
    assert bad["NIFTY 500"]["max_rel_diff"] == pytest.approx(0.001 / 1.001)


def test_parse_tri_payload():
    body = b'[{"Date": "04 Jan 2010", "TotalReturnsIndex": "1,234.5"},' \
           b' {"Date": "05 Jan 2010", "TotalReturnsIndex": "-"}]'
    assert ih.parse_tri_payload(body) == {D("2010-01-04"): 1234.5}
