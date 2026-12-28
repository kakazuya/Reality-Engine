"""Step 5 cards: the fixed rules the plans in ``tasks/backtests/`` name.

No function here reads an outcome. Runners call these so that the plan and the
code cannot drift: registered card ids, variant lists and their order, periods,
the 2026 variant rule, fills and exits.
"""
from bisect import bisect_left, bisect_right
from datetime import date, time
from itertools import product
import math

from .data import IST, as_date, as_ist
from .inference import MIN_TUNE_EVENTS
from .splits import DEV, FINAL_TEST, FIT, TUNE, SplitSpec

UNIVERSES = ("U_10cr_covered", "U_10cr_all")
U2_UNIVERSES = ("U2_10cr_covered", "U2_10cr_all")
MARKET_OPEN_IST = time(9, 15)
TICK = 0.05
DATA_START = date(2021, 1, 1)
DEV_END = date(2025, 12, 31)


def _grid(card, **axes):
    names = tuple(axes)
    return [("|".join([card, *map(str, combo)]), dict(zip(names, combo)))
            for combo in product(*axes.values())]


# family: (variants in listed order, primary measure, may go to 2026, minimum tune events)
CARDS = {
    "H03": (_grid("H03", universe=U2_UNIVERSES, signal_form=("level", "change"),
                  volume_weight=("total", "delivery"), horizon=(20,)),
            "mean_monthly_excess", lambda v: True, MIN_TUNE_EVENTS),
    "H04": (_grid("H04", universe=UNIVERSES, horizon=(30, 90, 180),
                  formation=("matched", "canonical_12m_1m")),
            "mean_monthly_excess", lambda v: v["horizon"] in (90, 180), MIN_TUNE_EVENTS),
    "H05": (_grid("H05", universe=U2_UNIVERSES, spike_threshold=(2.0, 3.0, 5.0), horizon=(5, 20)),
            "mean_monthly_excess", lambda v: True, MIN_TUNE_EVENTS),
    "H07": (_grid("H07", universe=UNIVERSES, high_low=("H", "L"), horizon=(3, 5, 20),
                  delivery_filter=("all", "high_delivery")),
            "mean_monthly_excess", lambda v: not (v["high_low"] == "H" and v["horizon"] == 20),
            MIN_TUNE_EVENTS),
    # Second family (T-266, 26 Dec): tasks/backtests/STEP5_FAMILY2_protocol_preregistration.md
    "H01": (_grid("H01", universe=UNIVERSES, horizon=(20, 60), measure=("PAT", "revenue"),
                  sign=("positive", "negative")),
            "mean_net_excess", lambda v: v["sign"] == "positive", MIN_TUNE_EVENTS),
    "H06": (_grid("H06", universe=UNIVERSES, filter=("all", "late_1530", "late_2100")),
            "mean_monthly_excess", lambda v: False, MIN_TUNE_EVENTS),
    "H09": (_grid("H09", universe=UNIVERSES, horizon=(20, 60)),
            "mean_monthly_excess",
            lambda v: v["universe"] == "U_10cr_all" and v["horizon"] == 20, MIN_TUNE_EVENTS),
}
# The one registered list: card id (a plan version) -> family. A changed plan is
# a new version added here. H01_v2, H06 and H08 are parked: no grid, no ledger row.
# The second family has its own ledger, freeze and runner (run_family2).
CARD_IDS = {"H03": "H03", "H04": "H04", "H05": "H05", "H07": "H07"}
CARD_IDS_F2 = {"H01_v3": "H01", "H06_v2": "H06", "H09": "H09"}
FAMILIES = {1: CARD_IDS, 2: CARD_IDS_F2}


def card_family(card_id):
    known = {**CARD_IDS, **CARD_IDS_F2}
    if card_id not in known:
        raise ValueError(f"Unregistered card {card_id!r}; registered: {sorted(known)}")
    return known[card_id]


def _card(card_id):
    return CARDS[card_family(card_id)]


def wild_block(card_id, settings):
    """Months per block of the second family's wild bootstrap (``None``: first
    family, registered p only). Longer than one month when the horizon is."""
    if card_id not in CARD_IDS_F2:
        return None
    return max(1, math.ceil(settings.get("horizon", 1) / 21))


def variants(card_id):
    """``(variant_id, settings)`` in listed order; the id carries the card version."""
    return [(card_id + vid[vid.index("|"):], settings) for vid, settings in _card(card_id)[0]]


def variant_settings(card_id, variant_id):
    return dict(dict(variants(card_id))[variant_id])


def choose_primary_variant(card_id, tune_by_variant):
    """Best tune value of the card's primary measure, after costs.

    Only variants allowed into 2026 and with the minimum number of events count;
    a tie goes to the variant listed first. Every allowed variant must have a
    logged tune row, so the choice cannot be made from a part of the grid.
    """
    _, measure, allowed, minimum = _card(card_id)
    listed = variants(card_id)
    eligible = [vid for vid, settings in listed if allowed(settings)]
    missing = [vid for vid in eligible if vid not in tune_by_variant]
    if missing:
        raise ValueError(f"{card_id}: {len(missing)} variants have no tune row, e.g. {missing[0]}")
    best, best_value = None, None
    for vid in eligible:
        row = tune_by_variant[vid]
        value = row.get(measure)
        if (row.get("state", "ok") != "ok" or (row.get("n_events") or 0) < minimum
                or value is None or not math.isfinite(value)):
            continue
        if best_value is None or value > best_value:
            best, best_value = vid, value
    if best is None:
        raise ValueError(f"{card_id}: no variant has {minimum} tune events; no 2026 run")
    return best


def periods(card_id, data_end, *, horizon=None):
    """The card's periods. ``forecast_end``/``end``: last forecast and last outcome.

    The 2026 period exists only when the data reaches into 2026.
    """
    family, data_end = card_family(card_id), as_date(data_end)
    if family == "H04" and horizon == 180:
        out = [SplitSpec(FIT, DATA_START, date(2024, 6, 30), date(2023, 12, 31)),
               SplitSpec(TUNE, date(2024, 7, 1), DEV_END, date(2025, 6, 30))]
        final_forecast_end = date(2026, 6, 30)
    else:
        out = [SplitSpec(FIT, DATA_START, date(2024, 12, 31)),
               SplitSpec(TUNE, date(2025, 1, 1), DEV_END)]
        final_forecast_end = None
    if data_end > DEV_END:
        out.append(SplitSpec(FINAL_TEST, date(2026, 1, 1), data_end, final_forecast_end))
    return out


def dev_period(card_id):
    """The whole development window 2021-2025, for p-values and the gates."""
    card_family(card_id)
    return SplitSpec(DEV, DATA_START, DEV_END)


def lookback_sessions(card_id, settings):
    """Sessions up to and including the signal day that the features read."""
    family = card_family(card_id)
    if family in ("H01", "H06", "H09"):
        return 21
    if family == "H03":
        return 40 if settings["signal_form"] == "change" else 20
    if family == "H05":
        return 61
    if family == "H07":
        return 61 if settings["delivery_filter"] == "high_delivery" else 21
    horizon, matched = settings["horizon"], settings["formation"] == "matched"
    if matched:
        return max(horizon + 6, 21)
    return 22 if horizon == 30 else 252 + 21 + 1


def forward_exit(traded, entry_date, scheduled_exit, period_end, entry_price):
    """Exit of an entered position; it is never dropped for a later pause.

    ``traded``: sorted ``[(date, close)]`` of actual positive closes. No trade on
    the scheduled day: the next traded close up to the period's end. None there:
    ``last_price`` at the last close since entry, or at the entry price if there
    was none, with a second value of zero. ``quote_date`` is the real date of
    the price used.
    """
    entry, scheduled, end = as_date(entry_date), as_date(scheduled_exit), as_date(period_end)
    if not entry <= scheduled <= end:
        raise ValueError(f"need entry {entry} <= scheduled exit {scheduled} <= period end {end}")
    days = [d for d, _ in traded]
    i = bisect_right(days, scheduled)
    if i and days[i - 1] == scheduled:
        status, day, price, quoted = "scheduled", scheduled, traded[i - 1][1], scheduled
    elif i < len(days) and days[i] <= end:
        status, (day, price), quoted = "next_traded", traded[i], days[i]
    else:
        since_entry = i and days[i - 1] >= entry
        status, day = "last_price", scheduled
        quoted, price = traded[i - 1] if since_entry else (entry, entry_price)
    return {"exit_date": day, "exit_price": price, "status": status, "quote_date": quoted,
            "second_price": 0.0 if status == "last_price" else price}


def position_exit(traded, raw, entry_date, scheduled_exit, period_end, entry_price, breaks=()):
    """``forward_exit`` plus the rule for a price break after entry.

    A break ``b`` with ``entry < b <= exit``: the row stays. Main figure: the
    last traded close before ``b``. Second figure: the raw (unadjusted) move
    across the break taken as if real when it is a fall. It is taken on
    ``loss_date``: the first raw quote from ``b`` up to the release, which is
    the later of the scheduled exit and ``b``; with no quote pair it is zero,
    on the release. Both raw quotes lie between entry and release.
    ``raw``: ``{date: raw close}``.
    """
    out = forward_exit(traded, entry_date, scheduled_exit, period_end, entry_price)
    entry, scheduled = as_date(entry_date), as_date(scheduled_exit)
    out["release_date"] = max(out["exit_date"], scheduled)
    out["crosses_break"], out["break_date"], out["loss_date"] = False, None, None
    last = out["exit_date"] if out["status"] != "last_price" else scheduled
    crossed = sorted(d for d in map(as_date, breaks) if entry < d <= last)
    if not crossed:
        return out
    b = crossed[0]
    before = [(d, p) for d, p in traded if entry <= d < b]
    quoted, price = before[-1] if before else (entry, entry_price)
    release = max(scheduled, b)
    raw_days = sorted(d for d, p in raw.items()
                      if entry <= d <= release and math.isfinite(p) and p > 0)
    k = bisect_left(raw_days, b)
    second, loss = 0.0, release
    if k and k < len(raw_days):
        second = price * min(1.0, raw[raw_days[k]] / raw[raw_days[k - 1]])
        loss = raw_days[k]
    out.update(exit_date=quoted, quote_date=quoted, exit_price=price, second_price=second,
               status="price_break", crosses_break=True, break_date=b, loss_date=loss,
               release_date=release)
    return out


def holding_value(row, key, day):
    """What a position is worth on ``day`` when no market quote may say so.

    ``None``: use the day's own quote. ``key``: ``exit_price`` or
    ``second_price``. The one rule for the daily series and the cash book:
    nothing from after ``day`` is used. After the last quote the last price
    stands; a break's loss applies from ``loss_date``; a missing quote's zero
    applies on the release date only.
    """
    if day == row["release_date"]:
        return row[key]
    if row["status"] not in ("price_break", "last_price") or day <= row["quote_date"]:
        return None
    if row["status"] == "price_break" and day >= row["loss_date"]:
        return row[key]
    return row["exit_price"]


def first_open_after(calendar, public_at):
    """First session whose 09:15 IST open is strictly after ``public_at``."""
    stamp = as_ist(public_at)
    day = stamp.date()
    i = bisect_right(calendar.days, day)
    if i and calendar.days[i - 1] == day and stamp.time() < MARKET_OPEN_IST:
        return day
    return calendar.days[i] if i < len(calendar.days) else None


def h01_entry(calendar, first_public_at, figures_public_at):
    """H01 enters only once the figures themselves are public before the open."""
    if first_public_at is None or figures_public_at is None:
        return None
    return first_open_after(calendar, max(as_ist(first_public_at), as_ist(figures_public_at)))


def h06_release(calendar, meeting_date, filing_public_at=None):
    """Meeting day + 10 sessions, or earlier after a filing public before an open.

    Uses nothing later than the release open itself.
    """
    i = bisect_right(calendar.days, as_date(meeting_date)) + 9
    cap = calendar.days[i] if i < len(calendar.days) else None
    if filing_public_at is None:
        return cap
    after = first_open_after(calendar, filing_public_at)
    if after is None or cap is None:
        return after or cap
    return min(after, cap)


def upper_circuit_limit(prev_close, band, *, adjustment=1.0):
    """Exchange limit, rounded down to the tick. ``None``: no band.

    ``adjustment``: on a split, bonus, rights or demerger ex-date, the factor
    that turns the previous raw close into the exchange's reference price.
    A missing, unreadable or non-positive band is 5%.
    """
    if str(band).strip().lower() == "no band":
        return None
    try:
        pct = float(band)
    except (TypeError, ValueError):
        pct = 5.0
    if not math.isfinite(pct) or pct <= 0:
        pct = 5.0
    if not math.isfinite(prev_close * adjustment):
        return math.nan
    limit = prev_close * adjustment * (1 + pct / 100)
    return math.floor(round(limit / TICK, 6)) * TICK


def opens_at_upper_circuit(open_price, prev_close, band, *, adjustment=1.0):
    """Known at the fill moment: did the stock open locked at its upper circuit?

    Raw prices. An unusable open or reference price counts as not filled,
    whatever the band.
    """
    reference = prev_close * adjustment
    if not all(math.isfinite(x) and x > 0 for x in (open_price, reference)):
        return True
    limit = upper_circuit_limit(prev_close, band, adjustment=adjustment)
    return limit is not None and open_price >= limit - 1e-6


def lower_circuit_limit(prev_close, band, *, adjustment=1.0):
    """Lower limit, rounded up to the tick; ``None``: no band. Unknown band: 5%."""
    upper = upper_circuit_limit(1.0, band)
    if upper is None:
        return None
    try:
        pct = float(band)
    except (TypeError, ValueError):
        pct = 5.0
    if not math.isfinite(pct) or pct <= 0:
        pct = 5.0
    return math.ceil(round(prev_close * adjustment * (1 - pct / 100) / TICK, 6)) * TICK


def split_ex_sessions(connection):
    """``{(issuer, ex_date)}`` of splits and bonuses, public from the ex-date itself.

    Announcement dates are not held for past years and are not used.
    """
    rows = connection.execute("""
        SELECT DISTINCT s.issuer, c.ex_date FROM corporate_actions c
        JOIN security_master s ON s.isin=c.isin
        WHERE c.action_type IN ('SPLIT','BONUS') AND c.ex_date IS NOT NULL""").fetchall()
    return {(issuer, as_date(day)) for issuer, day in rows}


def adjusting_action_days(connection):
    """``{(issuer, ex_date)}`` of actions that move the exchange's reference price."""
    rows = connection.execute("""
        SELECT DISTINCT s.issuer, c.ex_date FROM corporate_actions c
        JOIN security_master s ON s.isin=c.isin
        WHERE c.action_type IN ('SPLIT','BONUS','RIGHTS','DEMERGER','MERGER')
          AND c.ex_date IS NOT NULL""").fetchall()
    if connection.execute("SELECT count(*) FROM duckdb_tables() WHERE table_name='adj_factor'").fetchone()[0]:
        # Also factors without a recorded action; its entity is the issuer.
        rows += connection.execute("SELECT entity_id, ex_date FROM adj_factor "
                                   "WHERE ex_date IS NOT NULL").fetchall()
    return {(issuer, as_date(day)) for issuer, day in rows}
