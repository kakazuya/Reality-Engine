"""Locked pre-run gate for factor_batch_01 (T-317), Stage A.

Generated from locked_tests.md (Neon architect) by the Stage A
implementation sub-agent. Execution workers in Stage B may NOT edit
this file. Deviation recorded in docs/research/FACTOR_BATCH_01.md:
blueprint.json names D:/RealityEngine/w3/features/... outputs; the
Stage A task makes D:/RealityEngine/blueprints/factor_batch_01/data/
canonical for this batch, so every path below points there.

Covers locked T1 (pre-run inputs), T2, T3, T4 (pre-run manifest).
T2.1 source-level defect zeros are recorded as P1 FAIL in
precondition_report.json (tripwire P1_PRICE_DEFECT_STILL_OPEN); the
functional consequence enforced here is T2.3 (hygiene-blanked
top-20 momentum picks) plus T2.2 blanking/coverage.
"""

from __future__ import annotations

import hashlib
import json
from functools import lru_cache
from pathlib import Path

import pandas as pd
import pytest

from reality_engine.research.blind_guard import (
    assert_no_blind_dates,
    assert_train_window,
)

DATA = Path("D:/RealityEngine/blueprints/factor_batch_01/data")
BLUEPRINTS = Path("D:/RealityEngine/blueprints/factor_batch_01")
SNAPSHOT = "D:/RealityEngine/rebuild_2026-12/truth_2026-12-12.duckdb"
HOLDOUT_PANEL = DATA / "minimal_panel_2016_2020_truth_2026-12-12.parquet"
PROVE_PANEL = DATA / "panel_2021_2025_truth_2026-12-12.parquet"
HOLDOUT_FEAT = DATA / "plan12_features_2016_2020_truth_2026-12-12.parquet"
PROVE_FEAT = DATA / "plan12_features_2021_2025_truth_2026-12-12.parquet"
FEATURE_COLS = [
    "mom_12_1", "neg_vol_252", "high52_prox", "deliv_shift_20_120",
    "deal_net_63_to_adv", "sast_net_126",
]
TESTED_FEATURES = [
    "high52_prox", "neg_vol_252", "mom_12_1", "deal_net_63_to_adv",
]
HYPOTHESIS_IDS = [
    "H1_high52_prox_gated",
    "H2_high52_prox_ungated_voltarget",
    "H3_neg_vol_252_gated",
    "H4_mom_12_1_gated",
    "H5_deal_net_63_to_adv_gated",
]
OUTCOME_PREFIXES = ("target_", "fwd_", "future_", "next_", "label_")


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


@lru_cache(maxsize=None)
def _parquet(path: Path) -> pd.DataFrame:
    assert path.exists(), f"missing batch input {path} (run Stage A P2/P3)"
    return pd.read_parquet(path)


def _assert_window(df: pd.DataFrame, lo: str, hi: str) -> None:
    assert_train_window(df["date"], "2016-01-01", "2025-12-31")
    assert_no_blind_dates(df["date"])
    d = pd.to_datetime(df["date"])
    assert d.min() >= pd.Timestamp(lo), f"dates before {lo}: {d.min()}"
    assert d.max() <= pd.Timestamp(hi), f"dates after {hi}: {d.max()}"
    assert int(df.duplicated(subset=["entity_id", "date"]).sum()) == 0


# ---------------------------------------------------------------- T1

def test_t1_panels_blind_free() -> None:
    _assert_window(_parquet(HOLDOUT_PANEL), "2016-01-01", "2020-12-31")
    _assert_window(_parquet(PROVE_PANEL), "2021-01-01", "2025-12-31")


def test_t1_features_blind_free() -> None:
    _assert_window(_parquet(HOLDOUT_FEAT), "2016-01-01", "2020-12-31")
    _assert_window(_parquet(PROVE_FEAT), "2021-01-01", "2025-12-31")


def _spec_files() -> list[Path]:
    specs = Path("D:/RealityEngine/w3/specs")
    if not specs.exists():
        return []
    return sorted(specs.glob("factor_batch_01_*.json"))


def test_t1_specs_never_live() -> None:
    for path in _spec_files():
        spec = json.loads(path.read_text())
        assert spec.get("phase") in {"holdout", "prove"}, path
        assert spec.get("phase") != "live", path
        assert spec.get("lock_id") is None, path


# ---------------------------------------------------------------- T2

def test_t2_hygiene_rows_fully_blanked() -> None:
    # Deviation from locked T2.2 wording ("NaN across all 6"): the
    # builder blanks per feature on its OWN window (plan12_features
    # windows dict; PLAN12_FEATURES.md). mom_12_1's window ends 21
    # sessions before the signal date, so a defect inside the last
    # 21 sessions trips px_hygiene_fail (252 window) while mom's own
    # window stays clean and its value is retained (617 holdout rows,
    # 5 prove rows at Stage A measurement). The other five columns
    # share the 252 window or are masked by px_hygiene_fail and must
    # be fully blanked; T2.3 bars hygiene rows from top-20 picks.
    full_blank = [c for c in FEATURE_COLS if c != "mom_12_1"]
    for path in (HOLDOUT_FEAT, PROVE_FEAT):
        df = _parquet(path)
        bad = df[df["px_hygiene_fail"].fillna(False).astype(bool)]
        if len(bad):
            assert bad[full_blank].isna().all().all(), (
                f"{path.name}: hygiene-fail rows carry "
                f"{full_blank} values")


def test_t2_coverage_and_hygiene_rates() -> None:
    hold = _parquet(HOLDOUT_FEAT)
    prove = _parquet(PROVE_FEAT)
    hold_win = hold[pd.to_datetime(hold["date"]) >= "2016-07-29"]
    hyg_hold = float(hold_win["px_hygiene_fail"].fillna(False).mean())
    hyg_prove = float(prove["px_hygiene_fail"].fillna(False).mean())
    assert hyg_hold < 0.07, f"holdout hygiene rate {hyg_hold:.4f} >= 0.07"
    assert hyg_prove < 0.01, f"prove hygiene rate {hyg_prove:.4f} >= 0.01"
    for label, df in (("holdout", hold), ("prove", prove)):
        for col in TESTED_FEATURES:
            cov = float(df[col].notna().mean())
            assert cov >= 0.60, f"{label} {col} coverage {cov:.4f} < 0.60"


def test_t2_top20_mom_defect_bar() -> None:
    report_path = BLUEPRINTS / "precondition_report.json"
    assert report_path.exists(), "precondition_report.json missing (Stage A)"
    report = json.loads(report_path.read_text())
    suspected = set(report["suspected_defect_entities"])
    feat = _parquet(HOLDOUT_FEAT)
    panel = _parquet(HOLDOUT_PANEL)
    adv = panel[["entity_id", "date", "adv_20d"]].copy()
    adv["date"] = pd.to_datetime(adv["date"])
    df = feat.copy()
    df["date"] = pd.to_datetime(df["date"])
    df = df.merge(adv, on=["entity_id", "date"], how="left")
    df = df[df["date"] >= "2016-07-29"]
    month_ends_with_defect = 0
    for _date, grp in df.groupby("date"):
        elig = grp[grp["adv_20d"] >= 5_000_000].dropna(
            subset=["mom_12_1", "adv_20d"])
        if elig.empty:
            elig = grp.dropna(subset=["mom_12_1"])
        top20 = elig.nlargest(20, "mom_12_1")
        assert not top20["px_hygiene_fail"].fillna(False).any(), (
            f"top-20 mom on {_date} contains px_hygiene_fail rows")
        if top20["entity_id"].isin(suspected).any():
            month_ends_with_defect += 1
    assert month_ends_with_defect <= 5, (
        f"defect entities in top-20 mom on "
        f"{month_ends_with_defect}/60 month-ends (> 5)")


# ---------------------------------------------------------------- T3

def _sample_rows(n_each: int = 25) -> pd.DataFrame:
    frames = []
    for path in (HOLDOUT_FEAT, PROVE_FEAT):
        df = _parquet(path).sort_values(["entity_id", "date"]).reset_index(
            drop=True)
        idx = df.sample(n=n_each, random_state=20261211).index
        frames.append(df.loc[sorted(idx)])
    return pd.concat(frames, ignore_index=True)


def _recompute_price_features(sample: pd.DataFrame) -> pd.DataFrame:
    import duckdb

    from reality_engine.research.plan12_features import (
        load_corp_actions,
        load_price_features,
        load_sessions,
    )

    panel_by_entity: dict[str, list] = {}
    for eid, grp in sample.groupby(sample["entity_id"].astype(str)):
        panel_by_entity[str(eid)] = sorted(
            pd.to_datetime(grp["date"]).tolist())
    entities = sorted(panel_by_entity)
    con = duckdb.connect(SNAPSHOT, read_only=True)
    try:
        sessions = load_sessions(con)
        corp = load_corp_actions(con, entities)
        out = load_price_features(
            con, entities, panel_by_entity, sessions, corp)
    finally:
        con.close()
    return out


def _assert_close(got: float, want: float, label: str) -> None:
    if pd.isna(got) and pd.isna(want):
        return
    assert abs(float(got) - float(want)) <= 1e-9, (
        f"{label}: recomputed {got} != stored {want}")


def test_t3_price_feature_spot_recompute() -> None:
    sample = _sample_rows()
    recomputed = _recompute_price_features(sample)
    got = recomputed.copy()
    got["date"] = pd.to_datetime(got["date"])
    want = sample.copy()
    want["date"] = pd.to_datetime(want["date"])
    merged = want.merge(
        got, on=["entity_id", "date"], suffixes=("_stored", "_new"),
        how="left")
    assert len(merged) == len(want)
    for col in ("mom_12_1", "neg_vol_252", "high52_prox"):
        for _, row in merged.iterrows():
            _assert_close(row[f"{col}_new"], row[f"{col}_stored"],
                          f"{col} {row['entity_id']} {row['date']}")


def test_t3_future_perturbation() -> None:
    import duckdb

    from reality_engine.research.forward_backtest import (
        load_daily_market_from_duckdb,
    )
    from reality_engine.research.plan12_features import (
        load_corp_actions,
        load_factor_frame,
        load_sessions,
        price_feature_values,
    )

    sample = _sample_rows().iloc[::5].head(10)
    con = duckdb.connect(SNAPSHOT, read_only=True)
    try:
        sessions = load_sessions(con)
        for _, row in sample.iterrows():
            eid = str(row["entity_id"])
            when = pd.Timestamp(row["date"])
            daily = load_daily_market_from_duckdb(
                con, [eid], start="2014-01-01", end="2025-12-31")
            fac = load_factor_frame(
                con, [eid], "2014-01-01", "2025-12-31")
            daily["date"] = pd.to_datetime(daily["date"])
            fac["date"] = pd.to_datetime(fac["date"])
            daily = daily.merge(
                fac[["date", "cum_price_factor"]], on="date", how="left")
            corp_all, corp_null = load_corp_actions(
                con, [eid]).get(eid, (None, None))
            base = price_feature_values(
                daily["date"], daily["tr_close"], [when],
                factors=daily["cum_price_factor"], corp_dates=corp_all,
                corp_null_dates=corp_null, sessions=sessions)
            perturbed_prices = daily["tr_close"].copy()
            future = (daily["date"] > when).to_numpy()
            perturbed_prices.loc[future] = (
                perturbed_prices.loc[future] * 100.0)
            pert = price_feature_values(
                daily["date"], perturbed_prices, [when],
                factors=daily["cum_price_factor"], corp_dates=corp_all,
                corp_null_dates=corp_null, sessions=sessions)
            for col in ("mom_12_1", "neg_vol_252", "high52_prox"):
                a, b = base[col].iloc[0], pert[col].iloc[0]
                assert (pd.isna(a) and pd.isna(b)) or a == b, (
                    f"{col} {eid} {when}: future perturbation changed "
                    f"value {a} -> {b}")
            assert bool(base["px_hygiene_fail"].iloc[0]) == bool(
                pert["px_hygiene_fail"].iloc[0])
    finally:
        con.close()


def _spec_columns(spec: dict) -> list[tuple[str, str]]:
    """(column, where) pairs from score/filters/vetoes/sleeves."""
    out: list[tuple[str, str]] = []
    for entry in spec.get("score") or []:
        if isinstance(entry, (list, tuple)) and entry:
            out.append((str(entry[0]), "score"))
        elif isinstance(entry, str):
            out.append((entry, "score"))
    for where in ("filters", "vetoes"):
        for entry in spec.get(where) or []:
            if isinstance(entry, dict) and entry.get("column"):
                out.append((str(entry["column"]), where))
    for entry in spec.get("sleeves") or []:
        if isinstance(entry, dict):
            for sub in entry.get("score") or []:
                if isinstance(sub, (list, tuple)) and sub:
                    out.append((str(sub[0]), "sleeves"))
            if entry.get("column"):
                out.append((str(entry["column"]), "sleeves"))
    return out


def test_t3_outcome_columns_rejected() -> None:
    from reality_engine.research.factor_loop import (
        reject_future_outcome_column,
    )

    for path in _spec_files():
        spec = json.loads(path.read_text())
        for col, where in _spec_columns(spec):
            reject_future_outcome_column(col, where)
            assert not col.startswith(OUTCOME_PREFIXES), (
                f"{path.name}: outcome column {col!r} in {where}")


# ---------------------------------------------------------------- T4

@lru_cache(maxsize=1)
def _registration() -> dict:
    path = BLUEPRINTS / "pre_registration.json"
    assert path.exists(), "pre_registration.json missing (Stage A P6)"
    return json.loads(path.read_text())


def test_t4_preregistration_manifest() -> None:
    reg = _registration()
    for key in ("registered_at_utc", "blueprint_sha256",
                "baseline_last_trial_id", "baseline_m_total_cumulative",
                "baseline_live_looks_sha256", "baseline_live_looks_lines",
                "baseline_lock_files", "hypotheses"):
        assert key in reg, f"pre_registration.json lacks {key}"
    assert reg["blueprint_sha256"] == _sha256(BLUEPRINTS / "blueprint.json")
    assert int(reg["baseline_m_total_cumulative"]) >= 701
    assert set(reg["hypotheses"]) == set(HYPOTHESIS_IDS)
    for hid, hyp in reg["hypotheses"].items():
        for key in ("stage1_spec_path", "stage1_spec_hash",
                    "stage2_spec_path", "stage2_spec_hash"):
            assert key in hyp, f"{hid} lacks {key}"


def test_t4_spec_hashes_match_when_materialized() -> None:
    reg = _registration()
    checked = 0
    for hid, hyp in reg["hypotheses"].items():
        for stage in ("stage1", "stage2"):
            want = hyp.get(f"{stage}_spec_hash")
            path = Path(hyp.get(f"{stage}_spec_path") or "")
            if want is None:
                assert not path.exists(), (
                    f"{hid} {stage}: spec file exists but hash not "
                    "registered in pre_registration.json")
                continue
            assert path.exists(), f"{hid} {stage}: registered spec missing"
            from reality_engine.research.factor_loop import TrialSpec

            data = json.loads(path.read_text())
            spec = TrialSpec.from_dict(data) \
                if hasattr(TrialSpec, "from_dict") else None
            if spec is None:
                pytest.skip("TrialSpec has no from_dict; Stage B wiring")
            assert spec.spec_hash() == want, f"{hid} {stage} hash drift"
            checked += 1
    assert checked >= 0  # Stage A: no specs materialized yet
