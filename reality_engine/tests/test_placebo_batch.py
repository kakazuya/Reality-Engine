"""T-307 tests for the resumable shuffled-date placebo batch (synthetic).

Reuses factor_loop's synthetic-frames pattern; runs n_jobs=1 (serial) so the
test is deterministic on any platform. Parallel paths share _reps().
"""

from __future__ import annotations

import pandas as pd
import pytest

from reality_engine.processing import trading_limits as tl
from reality_engine.research import factor_loop as fl
from reality_engine.research import placebo_batch as pb
from reality_engine.research import forward_backtest as fb

ENTS = [f"E{i:02d}" for i in range(20)]


def _data():
    days = [d.strftime("%Y-%m-%d") for d in pd.bdate_range("2020-12-01", "2021-03-31")]
    mkt = []
    for d in days:
        for ent in ENTS:
            px = 200.0 if (ent == "E00" and d >= "2021-01-15") else 100.0
            mkt.append({
                "entity_id": ent, "date": d, "raw_close": px, "tr_open": px,
                "tr_close": px, "adj_high": px * 1.01, "adj_low": px * 0.99,
                "adj_close": px, "value_inr": 100_000_000.0,
            })
    sig = [{"date": "2020-12-31", "entity_id": ent, "isin": f"ISIN{ent}",
            "sig": 100.0 - k, "sector": "TestSec", "size": float(20 - k)}
           for k, ent in enumerate(ENTS)]
    idx = {name: [(d, 100.0) for d in days] for name in tl.BENCHMARK_CANDIDATES}
    idx[fb.BENCHMARK] = [(d, 100.0 * (1.0005 ** i)) for i, d in enumerate(days)]
    return fl.build_engine_data_from_frames(pd.DataFrame(sig), pd.DataFrame(mkt), idx)


def _spec(**kw):
    base = dict(hypothesis="top sig wins", expected="placebo batch",
                score=(("sig", 1, 1.0),), n_stocks=15, weighting="equal",
                phase="prove")
    base.update(kw)
    return fl.TrialSpec(**base)


@pytest.fixture(scope="module")
def data():
    return _data()


def test_placebo_batch_rows_resume_and_extend(data, tmp_path):
    out = tmp_path / "W3-TEST_placebo.parquet"
    s = pb.run_book_placebos("W3-TEST", _spec(), data, out, n=6, n_jobs=1,
                             chunk_size=2, seed_base=4242)
    assert s["n_done"] == 6 and s["n_target"] == 6
    assert 0.0 <= s["placebo_p"] <= 1.0
    frame = pd.read_parquet(out)
    assert list(frame.columns) == pb.COLUMNS
    assert sorted(frame["rep_id"]) == list(range(6))
    assert set(frame["seed"]) == {4242 + r for r in range(6)}
    assert frame["null_excess_cagr"].notna().all()
    assert set(frame["placebo_basis"]) == {"pre_tax_cost_only"}
    # Resume: same n is a no-op (rows identical) ...
    again = pb.run_book_placebos("W3-TEST", _spec(), data, out, n=6, n_jobs=1,
                                 chunk_size=2, seed_base=4242)
    assert again["n_done"] == 6
    assert pd.read_parquet(out)["null_excess_cagr"].tolist() == \
        frame["null_excess_cagr"].tolist()
    # ... and a larger n extends with the same seeds for the old reps.
    ext = pb.run_book_placebos("W3-TEST", _spec(), data, out, n=8, n_jobs=1,
                               chunk_size=2, seed_base=4242)
    assert ext["n_done"] == 8
    grown = pd.read_parquet(out).sort_values("rep_id")
    assert grown["null_excess_cagr"].tolist()[:6] == \
        frame.sort_values("rep_id")["null_excess_cagr"].tolist()


def test_placebo_batch_seeds_are_deterministic(data, tmp_path):
    a = pb.run_book_placebos("W3-DET", _spec(), data, tmp_path / "a.parquet",
                             n=4, n_jobs=1, seed_base=99)
    b = pb.run_book_placebos("W3-DET", _spec(), data, tmp_path / "b.parquet",
                             n=4, n_jobs=1, seed_base=99)
    fa = pd.read_parquet(tmp_path / "a.parquet")["null_excess_cagr"].tolist()
    fb_ = pd.read_parquet(tmp_path / "b.parquet")["null_excess_cagr"].tolist()
    assert fa == fb_
    assert a["placebo_p"] == b["placebo_p"]


def test_placebo_batch_refuses_live_and_mismatched_file(data, tmp_path):
    with pytest.raises(ValueError, match="live"):
        pb.run_book_placebos("W3-LIVE", _spec(phase="live"), data,
                             tmp_path / "live.parquet", n=2)
    out = tmp_path / "W3-TEST_placebo.parquet"
    pb.run_book_placebos("W3-TEST", _spec(), data, out, n=2, n_jobs=1, seed_base=1)
    with pytest.raises(ValueError, match="different book"):
        pb.run_book_placebos("W3-TEST", _spec(n_stocks=20), data, out, n=2, n_jobs=1)


def test_load_books_roundtrip(tmp_path):
    doc = {"books": [{"book_id": "W3-0001", "label": "demo",
                      "spec": _spec().to_dict()}]}
    path = tmp_path / "books.json"
    path.write_text(__import__("json").dumps(doc), encoding="utf-8")
    books = pb.load_books(path)
    assert books[0]["book_id"] == "W3-0001"
    assert books[0]["spec"].score_cols == ("sig",)
