"""T-211: append one month-end section to ``docs/research/FACTOR_REWARDS_MONTHLY.md``.

Reads the three CSVs that :mod:`reality_engine.research.factor_rewards` writes
(``rewarded_by_date.csv``, ``mode.csv``, ``shifts.csv``) and renders the factors
rewarded at the month-end, the 70%-of-months mode, and the changes since the
previous month-end. Re-running for a month-end replaces its section in place.

    python -m reality_engine.research.factor_rewards_monthly --run-dir .tmp/t207
"""

from __future__ import annotations

import argparse
import re
from datetime import date
from pathlib import Path

import pandas as pd

from reality_engine.research.factor_rewards import (
    MAIN_WINDOW, MIN_KNOWN_MONTHS, SIGN_SHARE_MIN, STABLE_SHARE, T_MIN, mode_table,
)
from reality_engine.research.factor_weights import FACTORS, HORIZONS

# Split names exactly as factor_rewards.build_ic_table writes them.
SPLIT_ALL = "all"          # all companies use split="all", group="all"
SPLIT_SECTOR, SPLIT_SIZE, SPLIT_REGIME = "sector", "size", "regime"
SPLIT_OTHER = (SPLIT_SECTOR, SPLIT_SIZE, SPLIT_REGIME)
MAX_OTHER_ROWS = 40
KEYS = ["horizon", "split", "group", "factor"]
COLUMNS = {
    "rewarded_by_date": (
        "horizon split group factor window date rated rewarded sign mean_ic nw_t months sign_share"
    ).split(),
    "mode": (
        "horizon split group factor window rated_months rewarded_pos rewarded_neg share_rewarded "
        "share_pos share_neg dominant_sign stable_70 mean_ic median_abs_t mean_months_used"
    ).split(),
    "shifts": "horizon split group factor window date change from_sign to_sign".split(),
}


def _as_bool(values: pd.Series) -> pd.Series:
    """True/False from the CSV, whether pandas parsed it as bool, 0/1 or text."""
    if pd.api.types.is_bool_dtype(values):
        return values.fillna(False).astype(bool)
    if pd.api.types.is_numeric_dtype(values):
        return pd.to_numeric(values, errors="coerce").fillna(0) > 0
    return values.astype("string").str.strip().str.lower().isin(["true", "1", "yes"])


def load(run_dir) -> dict[str, pd.DataFrame]:
    """Read and type the three run CSVs; fail loudly on a partial or mixed folder."""
    root = Path(run_dir)
    frames: dict[str, pd.DataFrame] = {}
    for key, columns in COLUMNS.items():
        name = f"{key}.csv"
        path = root / name
        if not path.exists():
            raise FileNotFoundError(f"{path} not found: run factor_rewards.py --out {root} first")
        frame = pd.read_csv(path)
        if missing := [c for c in columns if c not in frame.columns]:
            raise ValueError(f"{name} lacks column(s) {missing}; expected {columns}")
        frames[key] = frame
    for key in ("rewarded_by_date", "shifts"):
        frames[key]["date"] = pd.to_datetime(frames[key]["date"])
    for frame in frames.values():
        frame["window"] = pd.to_numeric(frame["window"]).astype(int)
    rewarded = frames["rewarded_by_date"]
    rewarded["rated"] = _as_bool(rewarded["rated"])
    rewarded["rewarded"] = _as_bool(rewarded["rewarded"])
    rewarded["sign"] = pd.to_numeric(rewarded["sign"], errors="coerce")
    frames["mode"]["stable_70"] = _as_bool(frames["mode"]["stable_70"])
    frames["mode"]["dominant_sign"] = pd.to_numeric(frames["mode"]["dominant_sign"], errors="coerce")
    unknown = set(frames["shifts"]["date"].dropna()) - set(rewarded["date"].dropna())
    if unknown:
        raise ValueError(
            f"shifts.csv has {len(unknown)} date(s) absent from rewarded_by_date.csv "
            f"(mixed or partial run folder): {sorted(map(str, unknown))[:3]}"
        )
    return frames


def pick_month_ends(rewarded: pd.DataFrame, month_end=None) -> tuple[pd.Timestamp, pd.Timestamp]:
    """(t, prev): the latest date <= month_end (default latest) and the one before it."""
    dates = sorted(pd.Timestamp(d) for d in pd.to_datetime(rewarded["date"]).dropna().unique())
    if len(dates) < 2:
        raise ValueError(f"rewarded_by_date.csv has {len(dates)} month-end(s); need at least two")
    if month_end is None:
        chosen = dates[-1]
    else:
        cut = pd.Timestamp(month_end)
        earlier = [d for d in dates if d <= cut]
        if not earlier:
            raise ValueError(f"no month-end on or before {cut.date()}; first is {dates[0].date()}")
        chosen = earlier[-1]
    pos = dates.index(chosen)
    if pos == 0:
        raise ValueError(f"{chosen.date()} is the first month-end; there is nothing to compare it with")
    return chosen, dates[pos - 1]


def states_at(rewarded: pd.DataFrame, when, window: int = MAIN_WINDOW) -> pd.DataFrame:
    """Per cell: sign when rated and rewarded, 0 when rated and not, NaN when not rated.

    ``sign`` is already 0 for a rated-but-unrewarded cell (same as ``shifts_table``),
    so the state is the sign kept only on rated rows.
    """
    r = rewarded[(rewarded["window"] == window) & (rewarded["date"] == pd.Timestamp(when))]
    return r.assign(state=r["sign"].where(r["rated"]))[[*KEYS, "state"]]


def changes_between(
    rewarded: pd.DataFrame, prev, when, window: int = MAIN_WINDOW,
) -> pd.DataFrame:
    """Cells whose state differs between prev and t; not rated at either is no change."""
    a = states_at(rewarded, prev, window).set_index(KEYS)["state"].rename("from_sign")
    b = states_at(rewarded, when, window).set_index(KEYS)["state"].rename("to_sign")
    both = a.to_frame().join(b, how="outer")
    both = both[both["from_sign"].notna() & both["to_sign"].notna() & (both["from_sign"] != both["to_sign"])]
    out = both.reset_index()
    out["change"] = "flip"
    out.loc[out["from_sign"] == 0, "change"] = "enter"
    out.loc[out["to_sign"] == 0, "change"] = "leave"
    return out.sort_values(KEYS).reset_index(drop=True)


def rewarded_counts(rewarded: pd.DataFrame, when, window: int) -> dict[str, tuple[int, int, int]]:
    """horizon -> (rated, rewarded, not rated) for the all-companies cells at one date."""
    r = rewarded[
        (rewarded["split"] == SPLIT_ALL) & (rewarded["group"] == SPLIT_ALL)
        & (rewarded["window"] == window) & (rewarded["date"] == pd.Timestamp(when))
    ]
    out = {}
    for horizon in HORIZONS:
        g = r[r["horizon"] == horizon]
        if not g.empty:
            out[horizon] = (
                int(g["rated"].sum()), int((g["rated"] & g["rewarded"]).sum()), int((~g["rated"]).sum())
            )
    return out


def mode_at(rewarded: pd.DataFrame, when, window: int = MAIN_WINDOW) -> pd.DataFrame:
    """factor_rewards.mode_table over the month-ends up to ``when`` (one window)."""
    r = rewarded[(rewarded["window"] == window) & (rewarded["date"] <= pd.Timestamp(when))]
    return mode_table(r)


def _label(factor: str) -> str:
    return str(FACTORS.get(factor, factor))


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _pct(value) -> str:
    return "n/a" if value is None or pd.isna(value) else f"{100 * float(value):.1f}%"


def _sign(value) -> str:
    if value is None or pd.isna(value):
        return "n/a"
    return {1.0: "+", -1.0: "-", 0.0: "0"}.get(float(value), f"{float(value):+g}")


def _table(header: list[str], rows: list[list[str]]) -> list[str]:
    return [
        "| " + " | ".join(header) + " |",
        "|" + "|".join(["---"] * len(header)) + "|",
        *("| " + " | ".join(row) + " |" for row in rows),
    ]


def _mode_at(mode: pd.DataFrame, horizon: str, factor: str, window: int) -> pd.Series | None:
    m = mode[
        (mode["horizon"] == horizon) & (mode["split"] == SPLIT_ALL)
        & (mode["group"] == SPLIT_ALL) & (mode["window"] == window) & (mode["factor"] == factor)
    ]
    return m.iloc[0] if not m.empty else None


def render_section(
    data: dict[str, pd.DataFrame], t, prev, *, run_date: str, snapshot: str,
    window: int = MAIN_WINDOW,
) -> str:
    """The markdown section for month-end ``t`` (previous month-end ``prev``)."""
    rewarded = data["rewarded_by_date"]
    t, prev = pd.Timestamp(t), pd.Timestamp(prev)
    # Point in time: the mode is recomputed from month-ends <= t only. mode.csv covers the whole run, so it
    # would leak later months into an earlier --month-end; for the latest month-end the two are identical.
    mode = mode_at(rewarded, t, window)
    all_rows = rewarded[(rewarded["split"] == SPLIT_ALL) & (rewarded["group"] == SPLIT_ALL)]
    horizons = [h for h in HORIZONS if (all_rows["horizon"] == h).any()]
    out = [
        f"## Month-end {t.date()} (run {run_date}, snapshot {snapshot})", "",
        f"Main window {window} months of realised ICs. Rewarded = |Newey-West t| >= {T_MIN:g} "
        f"and the mean IC's sign in >= {SIGN_SHARE_MIN:.0%} of IC months; fewer than "
        f"{MIN_KNOWN_MONTHS} known months is not rated. Rules: `docs/research/T-207_factor_rewards.md`.",
        "",
    ]

    for horizon in horizons:
        r = all_rows[(all_rows["horizon"] == horizon) & (all_rows["window"] == window) & (all_rows["date"] == t)]
        if r.empty:
            continue
        out += [f"### {horizon}", ""]
        got = r[r["rated"] & r["rewarded"]].sort_values("mean_ic", ascending=False)
        if got.empty:
            out += ["No factor is rewarded at this month-end.", ""]
        else:
            rows = []
            for row in got.itertuples(index=False):
                cell = _mode_at(mode, horizon, row.factor, window)
                share = None if cell is None else (cell.share_pos if row.sign > 0 else cell.share_neg)
                rows.append([
                    _cell(_label(row.factor)), _sign(row.sign), f"{row.mean_ic:+.3f}", f"{row.nw_t:+.1f}",
                    str(int(row.months)), f"{100 * row.sign_share:.1f}%", _pct(share),
                    "n/a" if cell is None else str(int(cell.rated_months)),
                    "n/a" if cell is None else ("yes" if bool(cell.stable_70) else "no"),
                ])
            out += _table(
                ["Factor", "Sign", "Mean IC", "NW t", "IC months", "Sign share",
                 "Rewarded share (sign)", "Rated months", "Stable 70"],
                rows,
            ) + [""]
        out += [
            f"Rated {int(r['rated'].sum())} factors, rewarded {int((r['rated'] & r['rewarded']).sum())}, "
            f"not rated {int((~r['rated']).sum())}.", "",
        ]

    out += ["### Statistical mode", ""]
    stable = []
    for horizon in HORIZONS:
        m = mode[
            (mode["horizon"] == horizon) & (mode["split"] == SPLIT_ALL) & (mode["group"] == SPLIT_ALL)
            & (mode["window"] == window) & mode["stable_70"]
        ]
        stable += [
            (horizon, row.share_pos if row.dominant_sign > 0 else row.share_neg, row)
            for row in m.itertuples(index=False)
        ]
    if not stable:
        out += [f"No factor is rewarded in >= {STABLE_SHARE:.0%} of its rated months at this month-end.", ""]
    else:
        order = {h: i for i, h in enumerate(HORIZONS)}
        stable.sort(key=lambda item: (order.get(item[0], len(order)), -float(item[1]), str(item[2].factor)))
        out += _table(
            ["Horizon", "Factor", "Sign", "Share", "Rated months"],
            [[_cell(h), _cell(_label(row.factor)), _sign(row.dominant_sign), _pct(share),
              str(int(row.rated_months))] for h, share, row in stable],
        ) + [""]

    out += [f"### Changes since {prev.date()}", ""]
    changes = changes_between(rewarded, prev, t, window)
    for horizon in horizons:
        rows = changes[(changes["split"] == SPLIT_ALL) & (changes["horizon"] == horizon)]
        if rows.empty:
            out.append(f"**{horizon}**: no changes.")
            continue
        entering = [f"{_label(r.factor)} ({_sign(r.to_sign)})" for r in rows[rows["change"] == "enter"].itertuples()]
        leaving = [f"{_label(r.factor)} ({_sign(r.from_sign)})" for r in rows[rows["change"] == "leave"].itertuples()]
        flipping = [
            f"{_label(r.factor)} ({_sign(r.from_sign)} -> {_sign(r.to_sign)})"
            for r in rows[rows["change"] == "flip"].itertuples()
        ]
        out.append(
            f"**{horizon}**: entering: {', '.join(entering) or 'none'}; "
            f"leaving: {', '.join(leaving) or 'none'}; flipping: {', '.join(flipping) or 'none'}."
        )
    out.append("")

    other = changes[changes["split"].isin(SPLIT_OTHER)].assign(
        _s=lambda d: pd.Categorical(d["split"], SPLIT_OTHER, ordered=True),
        _h=lambda d: pd.Categorical(d["horizon"], list(HORIZONS), ordered=True),
    ).sort_values(["_s", "group", "_h", "factor"])
    if other.empty:
        out.append("No changes in the sector, size or regime splits (main window).")
    else:
        out += _table(
            ["Group", "Horizon", "Factor", "Change", "From -> to"],
            [[_cell(r.group), _cell(r.horizon), _cell(_label(r.factor)), r.change,
              f"{_sign(r.from_sign)} -> {_sign(r.to_sign)}"] for r in other.head(MAX_OTHER_ROWS).itertuples()],
        )
        if len(other) > MAX_OTHER_ROWS:
            out.append(f"Showing {MAX_OTHER_ROWS} of {len(other)} changes in these splits.")
    return "\n".join(out).rstrip() + "\n"


HEADER = """# Factor rewards, monthly (T-211)

One section per month-end: the factors the trailing IC window rewarded at that date, the 70% statistical mode, and what changed since the previous month-end. Newest section last.
Thresholds, windows and split definitions are in `docs/research/T-207_factor_rewards.md`; each section is generated, never hand-edited.
Read these as a description of what paid, not a selector: in T-207's walk-forward, choosing factors by their trailing reward (DYNAMIC) was ahead of the fixed equal-weight score at 12m without significance (t 1.5) and lost to it at 24m (2026-11-30 run: 24m DYNAMIC IC -0.052 vs EQUAL +0.013 over 9 months).

```bash
python -m reality_engine.scripts.build_truth_snapshot --date <today>   # full, never --prices-only
python -m reality_engine.research.factor_rewards --snapshot <truth_today.duckdb> --end <month-end> --rebuild-panel --out D:/RealityEngine/factor_monthly/<YYYY-MM>/t207
python -m reality_engine.research.factor_rewards_monthly --run-dir D:/RealityEngine/factor_monthly/<YYYY-MM>/t207 --snapshot <truth_today.duckdb>
```
"""


def upsert_section(text: str, section: str, month_end) -> str:
    """Replace the section for ``month_end`` in place, else append it at the end."""
    stamp = pd.Timestamp(month_end).date().isoformat()
    section = section.strip() + "\n"
    match = re.search(rf"(?m)^## Month-end {re.escape(stamp)}\b", text)
    if match is None:
        body = text.rstrip()
        return f"{body}\n\n{section}" if body else section
    nxt = re.search(r"(?m)^## ", text[match.end():])
    end = len(text) if nxt is None else match.end() + nxt.start()
    before, after = text[:match.start()].rstrip(), text[end:].strip()
    joined = f"{before}\n\n{section}" if before else section
    return f"{joined}\n{after}\n" if after else joined


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="T-211 monthly factor-reward section")
    ap.add_argument("--run-dir", required=True)
    ap.add_argument("--month-end", default=None, help="YYYY-MM-DD (default: latest date in the run)")
    ap.add_argument("--doc", default="docs/research/FACTOR_REWARDS_MONTHLY.md")
    ap.add_argument("--snapshot", default="not recorded")
    ap.add_argument("--window", type=int, default=MAIN_WINDOW)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args(argv)

    data = load(args.run_dir)
    rewarded = data["rewarded_by_date"]
    try:
        t, prev = pick_month_ends(rewarded, args.month_end)
    except ValueError as exc:
        raise SystemExit(f"error: {exc}") from None
    section = render_section(
        data, t, prev, run_date=date.today().isoformat(), snapshot=args.snapshot, window=args.window
    )
    doc = Path(args.doc)
    if args.dry_run:
        print(section)
        print(f"dry run: {t.date()} section not written to {doc}")
        return 0
    text = doc.read_text(encoding="utf-8") if doc.exists() else HEADER
    doc.parent.mkdir(parents=True, exist_ok=True)
    doc.write_text(upsert_section(text, section, t), encoding="utf-8", newline="\n")

    counts = rewarded_counts(rewarded, t, args.window)
    per_split = changes_between(rewarded, prev, t, args.window).groupby("split", observed=True).size()
    rewarded_txt = ", ".join(f"{h} {c[1]}" for h, c in counts.items())
    change_txt = ", ".join(f"{s} {int(per_split.get(s, 0))}" for s in (SPLIT_ALL, *SPLIT_OTHER))
    print(f"{t.date()} (previous {prev.date()}): rewarded {rewarded_txt}; changes {change_txt}; wrote {doc}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
