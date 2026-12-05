"""T-211 monthly factor-reward report writer: synthetic run folders, no store reads."""

from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from reality_engine.research import factor_rewards_monthly as fm

REWARDED_COLS = fm.COLUMNS["rewarded_by_date"]
MODE_COLS = fm.COLUMNS["mode"]
SHIFTS_COLS = fm.COLUMNS["shifts"]
BEFORE, AFTER = "2026-09-30", "2026-10-31"


def _cell(factor: str, when: str, *, rated: bool = True, rewarded: bool = True, sign: int = 1, **kw) -> dict:
    row = {
        "horizon": "6m", "split": "all", "group": "all", "factor": factor, "window": 24,
        "date": when, "rated": rated, "rewarded": rewarded, "sign": sign,
        "mean_ic": 0.05, "nw_t": 2.5, "months": 20, "sign_share": 0.7,
    }
    row.update(kw)
    return row


def _mode(factor: str, *, rated: int = 20, pos: int = 15, neg: int = 2, stable: bool = True,
          dominant: int = 1) -> dict:
    row = {
        "horizon": "6m", "split": "all", "group": "all", "factor": factor, "window": 24,
        "rated_months": rated, "rewarded_pos": pos, "rewarded_neg": neg,
        "share_rewarded": (pos + neg) / rated if rated else np.nan,
        "share_pos": pos / rated if rated else np.nan,
        "share_neg": neg / rated if rated else np.nan,
        "dominant_sign": dominant, "stable_70": stable, "mean_ic": 0.05,
        "median_abs_t": 2.4, "mean_months_used": 20.0,
    }
    return row


def _write_run(root, rewarded, mode=(), shifts=()):
    pd.DataFrame(rewarded, columns=REWARDED_COLS).to_csv(root / "rewarded_by_date.csv", index=False)
    pd.DataFrame(list(mode), columns=MODE_COLS).to_csv(root / "mode.csv", index=False)
    pd.DataFrame(list(shifts), columns=SHIFTS_COLS).to_csv(root / "shifts.csv", index=False)
    return root


def _frame(rows) -> pd.DataFrame:
    """A rewarded frame typed the way ``load`` leaves it (dates, window, bools)."""
    frame = pd.DataFrame(rows, columns=REWARDED_COLS)
    frame["date"] = pd.to_datetime(frame["date"])
    frame["window"] = frame["window"].astype(int)
    frame["rated"] = frame["rated"].astype(bool)
    frame["rewarded"] = frame["rewarded"].astype(bool)
    return frame


def _steady_run(root) -> None:
    """Two month-ends, unchanged states: one rewarded, one rated-unrewarded, one not rated."""
    rewarded = [
        _cell("earnings_yield", BEFORE),
        _cell("earnings_yield", AFTER),
        _cell("ps_ratio", BEFORE, rewarded=False, sign=0),
        _cell("ps_ratio", AFTER, rewarded=False, sign=0),
        _cell("size", BEFORE, rated=False, rewarded=False, sign=0, mean_ic=np.nan, nw_t=np.nan,
              months=3, sign_share=np.nan),
        _cell("size", AFTER, rated=False, rewarded=False, sign=0, mean_ic=np.nan, nw_t=np.nan,
              months=3, sign_share=np.nan),
    ]
    mode = [
        _mode("earnings_yield"),
        _mode("ps_ratio", pos=6, neg=5, stable=False),
        _mode("size", rated=0, pos=0, neg=0, stable=False, dominant=0),
    ]
    _write_run(root, rewarded, mode)


# --------------------------------------------------------------------------- #
# States and changes
# --------------------------------------------------------------------------- #
def test_changes_are_enter_leave_flip_only_when_rated_at_both_dates():
    rewarded = _frame(
        [
            # enter: 0 -> +1
            _cell("enter", BEFORE, rewarded=False, sign=0), _cell("enter", AFTER, sign=1),
            # leave: +1 -> 0
            _cell("leave", BEFORE, sign=1), _cell("leave", AFTER, rewarded=False, sign=0),
            # flip: +1 -> -1
            _cell("flip", BEFORE, sign=1), _cell("flip", AFTER, sign=-1),
            # unchanged: +1 -> +1
            _cell("same", BEFORE, sign=1), _cell("same", AFTER, sign=1),
            # not rated at prev, rated now: NOT a change
            _cell("new", BEFORE, rated=False, rewarded=False, sign=0), _cell("new", AFTER, sign=1),
            # rated now, not rated before as well as after: NOT a change
            _cell("gone", BEFORE, rated=False, rewarded=False, sign=0),
            _cell("gone", AFTER, rated=False, rewarded=False, sign=0),
        ],
    )
    got = fm.changes_between(rewarded, BEFORE, AFTER, window=24)
    assert list(got["factor"]) == ["enter", "flip", "leave"]
    assert dict(zip(got["factor"], got["change"])) == {"enter": "enter", "flip": "flip", "leave": "leave"}
    flip = got.set_index("factor").loc["flip"]
    assert (flip["from_sign"], flip["to_sign"]) == (1, -1)
    before = fm.states_at(rewarded, BEFORE).set_index("factor")["state"]
    assert pd.isna(before["new"]) and before["enter"] == 0


def test_states_are_nan_only_when_not_rated():
    rewarded = _frame(
        [
            _cell("on", AFTER, sign=-1),
            _cell("off", AFTER, rewarded=False, sign=0),
            _cell("thin", AFTER, rated=False, rewarded=False, sign=0),
        ],
    )
    state = fm.states_at(rewarded, AFTER).set_index("factor")["state"]
    assert state["on"] == -1 and state["off"] == 0 and pd.isna(state["thin"])


# --------------------------------------------------------------------------- #
# Month-end selection
# --------------------------------------------------------------------------- #
def test_month_end_selection_takes_the_latest_date_on_or_before_it():
    rewarded = pd.DataFrame({"date": pd.to_datetime(["2026-09-30", "2026-10-31", "2026-11-30"])})
    assert fm.pick_month_ends(rewarded) == (pd.Timestamp("2026-11-30"), pd.Timestamp("2026-10-31"))
    assert fm.pick_month_ends(rewarded, "2026-11-15") == (pd.Timestamp("2026-10-31"), pd.Timestamp("2026-09-30"))
    assert fm.pick_month_ends(rewarded, "2026-10-31") == (pd.Timestamp("2026-10-31"), pd.Timestamp("2026-09-30"))


def test_month_end_selection_errors_when_there_is_nothing_before_or_after():
    one = pd.DataFrame({"date": pd.to_datetime(["2026-10-31"])})
    with pytest.raises(ValueError, match="need at least two"):
        fm.pick_month_ends(one)
    two = pd.DataFrame({"date": pd.to_datetime(["2026-09-30", "2026-10-31"])})
    with pytest.raises(ValueError, match="no month-end on or before 2026-09-01"):
        fm.pick_month_ends(two, "2026-09-01")
    with pytest.raises(ValueError, match="first month-end"):
        fm.pick_month_ends(two, "2026-09-30")


def test_other_split_table_shows_forty_rows_and_states_the_cut(tmp_path):
    rewarded = [_cell("earnings_yield", BEFORE), _cell("earnings_yield", AFTER)]
    for i in range(50):
        rewarded += [
            _cell("earnings_yield", BEFORE, split="sector", group=f"G{i:02d}", rewarded=False, sign=0),
            _cell("earnings_yield", AFTER, split="sector", group=f"G{i:02d}", sign=1),
        ]
    _write_run(tmp_path, rewarded, [_mode("earnings_yield")])
    data = fm.load(tmp_path)
    t, prev = fm.pick_month_ends(data["rewarded_by_date"])
    text = fm.render_section(data, t, prev, run_date="2026-12-05", snapshot="s")

    assert "| G00 | 6m | TTM earnings yield | enter | 0 -> + |" in text
    assert "| G39 | 6m |" in text
    assert "| G40 | 6m |" not in text
    assert "Showing 40 of 50 changes in these splits." in text


# --------------------------------------------------------------------------- #
# Section rendering
# --------------------------------------------------------------------------- #
def test_render_section_has_rewarded_table_mode_and_no_changes(tmp_path):
    _steady_run(tmp_path)
    data = fm.load(tmp_path)
    t, prev = fm.pick_month_ends(data["rewarded_by_date"])
    text = fm.render_section(data, t, prev, run_date="2026-12-05", snapshot="truth_x.duckdb")

    assert text.startswith("## Month-end 2026-10-31 (run 2026-12-05, snapshot truth_x.duckdb)")
    # mode is recomputed point in time from the two month-ends held, so 2 rated months, never stable (< 12)
    assert "| TTM earnings yield | + | +0.050 | +2.5 | 20 | 70.0% | 100.0% | 2 | no |" in text
    assert "Rated 2 factors, rewarded 1, not rated 1." in text
    assert "No factor is rewarded in >= 70% of its rated months at this month-end." in text
    assert "**6m**: no changes." in text
    assert "No changes in the sector, size or regime splits (main window)." in text


def test_render_section_reports_each_change_kind(tmp_path):
    rewarded = [
        _cell("earnings_yield", BEFORE, rewarded=False, sign=0), _cell("earnings_yield", AFTER, sign=1),
        _cell("ps_ratio", BEFORE, sign=1), _cell("ps_ratio", AFTER, rewarded=False, sign=0),
        _cell("mom_12_1", BEFORE, sign=1), _cell("mom_12_1", AFTER, sign=-1),
        # one sector change, so the compact table appears
        _cell("earnings_yield", BEFORE, split="sector", group="Banks", rewarded=False, sign=0),
        _cell("earnings_yield", AFTER, split="sector", group="Banks", sign=1),
    ]
    mode = [_mode("earnings_yield"), _mode("ps_ratio", stable=False), _mode("mom_12_1", stable=False)]
    _write_run(tmp_path, rewarded, mode)
    data = fm.load(tmp_path)
    t, prev = fm.pick_month_ends(data["rewarded_by_date"])
    text = fm.render_section(data, t, prev, run_date="2026-12-05", snapshot="s")

    assert "**6m**: entering: TTM earnings yield (+); leaving: log P/S (market cap / TTM sales) (+);" in text
    assert "flipping: 12-1 month momentum (+ -> -)." in text
    assert "| Banks | 6m | TTM earnings yield | enter | 0 -> + |" in text


# --------------------------------------------------------------------------- #
# Doc upsert
# --------------------------------------------------------------------------- #
def test_upsert_replaces_the_same_month_and_appends_a_new_one():
    text = (
        "# Doc\n\nIntro.\n\n"
        "## Month-end 2026-09-30 (run 1, snapshot s)\n\nSTALE\n\n"
        "## Month-end 2026-10-31 (run 1, snapshot s)\n\nSECOND\n"
    )
    fresh = "## Month-end 2026-09-30 (run 2, snapshot s)\n\nFRESH\n"
    got = fm.upsert_section(text, fresh, "2026-09-30")
    assert "STALE" not in got and "FRESH" in got
    assert got.count("## Month-end 2026-09-30") == 1
    assert got.index("FRESH") < got.index("SECOND")
    assert fm.upsert_section(got, fresh, "2026-09-30") == got

    third = "## Month-end 2026-11-30 (run 2, snapshot s)\n\nTHIRD\n"
    got3 = fm.upsert_section(got, third, "2026-11-30")
    assert got3.rstrip().endswith("THIRD")
    assert got3.index("SECOND") < got3.index("THIRD")


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def test_load_names_the_missing_file_and_the_missing_columns(tmp_path):
    with pytest.raises(FileNotFoundError, match="rewarded_by_date.csv"):
        fm.load(tmp_path)
    pd.DataFrame({"date": ["2026-10-31"]}).to_csv(tmp_path / "rewarded_by_date.csv", index=False)
    with pytest.raises(ValueError, match="rewarded_by_date.csv lacks"):
        fm.load(tmp_path)


def test_main_creates_the_doc_with_a_header_and_is_idempotent(tmp_path):
    _steady_run(tmp_path)
    doc = tmp_path / "docs" / "FACTOR_REWARDS_MONTHLY.md"
    argv = ["--run-dir", str(tmp_path), "--doc", str(doc), "--snapshot", "truth_x.duckdb"]
    assert fm.main(argv) == 0
    text = doc.read_text(encoding="utf-8")
    assert text.startswith("# Factor rewards, monthly (T-211)")
    assert "docs/research/T-207_factor_rewards.md" in text
    assert text.count("## Month-end 2026-10-31") == 1

    assert fm.main(argv) == 0
    assert doc.read_text(encoding="utf-8") == text


def test_dry_run_prints_the_section_and_writes_nothing(tmp_path, capsys):
    _steady_run(tmp_path)
    doc = tmp_path / "docs" / "FACTOR_REWARDS_MONTHLY.md"
    argv = ["--run-dir", str(tmp_path), "--doc", str(doc), "--dry-run"]
    assert fm.main(argv) == 0
    out = capsys.readouterr().out
    assert "## Month-end 2026-10-31" in out
    assert "dry run" in out
    assert not doc.exists()


def test_month_end_flag_picks_an_earlier_section(tmp_path):
    rewarded = [
        _cell("earnings_yield", BEFORE),
        _cell("earnings_yield", AFTER, rewarded=False, sign=0),
        _cell("earnings_yield", "2026-11-30", rewarded=True, sign=1),
    ]
    _write_run(tmp_path, rewarded, [_mode("earnings_yield", stable=False)])
    doc = tmp_path / "MONTHLY.md"
    argv = ["--run-dir", str(tmp_path), "--doc", str(doc), "--month-end", "2026-11-15"]
    assert fm.main(argv) == 0
    assert "## Month-end 2026-10-31" in doc.read_text(encoding="utf-8")


def test_mode_at_ignores_later_month_ends():
    """An earlier --month-end must not see the months after it (point in time)."""
    from reality_engine.research.factor_rewards_monthly import mode_at

    dates = pd.to_datetime(["2026-08-31", "2026-09-30", "2026-10-30", "2026-11-30"])
    rows = [
        {"horizon": "6m", "split": "all", "group": "all", "factor": "ttm_rev_yoy", "window": 24, "date": d,
         "rated": True, "rewarded": rew, "sign": 1 if rew else 0, "mean_ic": 0.05, "nw_t": 3.0, "months": 20,
         "sign_share": 0.7}
        for d, rew in zip(dates, [True, True, False, False])
    ]
    r = pd.DataFrame(rows)
    early = mode_at(r, "2026-09-30", 24).iloc[0]
    late = mode_at(r, "2026-11-30", 24).iloc[0]
    assert early["rated_months"] == 2 and early["share_pos"] == 1.0
    assert late["rated_months"] == 4 and late["share_pos"] == 0.5
