"""Size and power of the second family's monthly p on made-up noise.

The calendar of each pattern (which company is held on which sessions) comes
from the signals on the development file; no price after a signal is read. The
portfolio's daily excess is drawn as normal noise with variance
``IDIO**2 / positions + COMMON**2``, independent across days.
"""
import json
import sys

import numpy as np

from . import run_family2, signals_f2, step5, step5_data
from .evaluate import Market
from .inference import WILD_DRAWS, derive, months_between, newey_west_t, wild_p
from .run_step5 import load
from .stats import student_p

PATTERNS = {"H01_60": ("H01_v3", "H01_v3|U_10cr_all|60|PAT|positive"),
            "H06": ("H06_v2", "H06_v2|U_10cr_all|all"),
            "H09_20": ("H09", "H09|U_10cr_all|20"),
            "H09_60": ("H09", "H09|U_10cr_all|60")}
IDIO, COMMON = 0.02, 0.007
REPS, SEED, POWER_DRAWS = 1000, 20261226, 19_999
BARS = {"0.05": 0.05, "0.10/316": 0.10 / 316}


def positions(card_id, variant_id, panel, cells):
    """Live positions per session of 2021-2025, by the evaluator's own split and admission.

    No price is read: every name is taken to fill and to be held to its
    scheduled session.
    """
    days = panel.calendar.days
    market = Market.__new__(Market)
    market.panel, market.index = panel, {d: i for i, d in enumerate(days)}
    market.fill_block = lambda *a: False
    market.outcome = lambda i, j, horizon, *a, **k: {"entry": days[i + 1], "release_date": days[i + 1 + horizon]}
    rows, _ = market.rows(card_id, variant_id, cells, data_end=step5.DEV_END, dev=True)
    count = np.zeros(len(days))
    for row in next(iter(rows.values())):
        count[market.index[row["entry"]]:market.index[row["release_date"]] + 1] += 1
    return count


def noise_months(count, days, spec, reps=REPS):
    """``(reps x live months, block month indexes)`` of noise monthly excess."""
    names = months_between(spec.start, spec.end)
    held = np.flatnonzero(count)
    month = np.array([names.index(days[i].strftime("%Y-%m")) for i in held])
    live = np.unique(month)
    sd = np.sqrt(IDIO ** 2 / count[held] + COMMON ** 2)
    daily = np.random.default_rng(SEED).standard_normal((reps, len(held))) * sd
    starts = np.searchsorted(month, live)
    return np.add.reduceat(daily, starts, axis=1), live


def p_values(x, blocks, draws, bar=None):
    """``(registered, used)``; with ``bar`` the bootstrap is skipped once it cannot matter."""
    t = newey_west_t(x)
    registered = 1.0 if t is None else student_p(t, len(x) - 1)
    if bar is not None and registered > bar:
        return registered, registered
    return registered, max(registered, wild_p(x, blocks, draws=draws))


def calibrate(monthly, live, block):
    blocks = live // block
    p = np.array([p_values(x, blocks, WILD_DRAWS) for x in monthly])
    out = {"reps": len(monthly), "live_months": len(live), "month_sd": float(monthly.std())}
    for name, column in (("registered", p[:, 0]), ("used", p[:, 1])):
        out[name] = {"at_5pct": float((column <= 0.05).mean()), "at_1pct": float((column <= 0.01).mean())}
    out["passes"] = out["used"]["at_5pct"] <= 0.065 and out["used"]["at_1pct"] <= 0.016
    return out


def power(monthly, live, block, bar, share=0.8):
    """Smallest excess added to every live month that ``share`` of replications find."""
    blocks, low, high = live // block, 0.0, 10 * float(monthly.std())
    for _ in range(9):
        middle = (low + high) / 2
        found = np.mean([x.mean() > 0 and p_values(x, blocks, POWER_DRAWS, bar)[1] <= bar
                         for x in monthly + middle])
        low, high = (low, middle) if found >= share else (middle, high)
    return high


def main(name):
    card_id, variant_id = PATTERNS[name]
    snapshot, spec = step5_data.open_development(run_family2.INPUTS, root=step5_data.ROOT)
    with snapshot:
        panel, universes = load(snapshot, spec)
        releases = signals_f2.releases_of(snapshot.connection)
        cells = signals_f2.build(card_id, panel, universes, snapshot.connection, releases)[variant_id].signals
    period = step5.dev_period(card_id)
    count = positions(card_id, variant_id, panel, cells)
    monthly, live = noise_months(count, panel.calendar.days, period)
    block = step5.wild_block(card_id, step5.variant_settings(card_id, variant_id))
    held = count[count > 0]
    out = {"pattern": name, "variant_id": variant_id, "block_months": block, "signals": len(cells),
           "live_days": len(held), "median_positions": float(np.median(held)),
           "size": calibrate(monthly, live, block)}
    print(json.dumps(out), flush=True)
    if out["size"]["passes"]:
        out["power_80"] = {key: power(monthly, live, block, bar) for key, bar in BARS.items()}
    path = run_family2.OUT / "step5b_20261226" / f"calibration_{name}.json"
    path.write_text(json.dumps(out, indent=1), encoding="utf-8")
    print(json.dumps(out), flush=True)


if __name__ == "__main__":
    main(sys.argv[1])
