"""Development gates of one variant (shared protocol section 5.2 and 5.4).

Gate 1 (Benjamini-Hochberg and the reality check) belongs to the whole manifest
and is read from ``multiple.manifest_results`` once all four cards are written.
Each gate is ``pass``, ``fail`` or ``insufficient``; only ``pass`` passes.
"""
PASS, FAIL, INSUFFICIENT = "pass", "fail", "insufficient"
MIN_REGIME_MONTHS = 12


def _mark(ok):
    return PASS if ok else FAIL


def development_gates(dev, fit, tune, *, avoid, stop=None):
    """``dev``, ``fit``, ``tune``: the variant's rows as logged.

    Monthly figures are of the calendar-time series (live months). ``stop``:
    the second family logs both books; the gate reads this one.
    """
    sign = -1.0 if avoid else 1.0
    out = {}
    observed, p, mean = dev.get("placebo_observed"), dev.get("placebo_p"), dev.get("placebo_mean")
    out["placebo"] = (INSUFFICIENT if None in (observed, p, mean)
                      else _mark(p <= 0.05 and abs(mean) < 0.5 * abs(observed)))
    years = [v for v in dev.get("per_year", {}).values() if v is not None]
    halves = (fit.get("mean_monthly_excess"), tune.get("mean_monthly_excess"))
    states = [row.get("state") for row in (dev, fit, tune)]
    if states != ["ok"] * 3 or len(years) < 4 or None in halves:
        out["stability"] = INSUFFICIENT
    else:
        out["stability"] = _mark(sum(sign * v > 0 for v in years) >= 4
                                 and (avoid or all(h > 0 for h in halves)))
    regimes = dev.get("regimes", {})
    if any(regimes.get(k, {}).get("months", 0) < MIN_REGIME_MONTHS for k in ("up", "down")):
        out["regime"] = INSUFFICIENT
    else:
        out["regime"] = _mark(all(sign * regimes[k]["mean"] > 0 for k in ("up", "down")))
    second = dev.get("mean_monthly_excess_second")
    pooled = dev.get("mean_monthly_excess")
    event = dev.get("mean_net_excess_second")
    if avoid:
        out["pooled_mean"] = INSUFFICIENT if dev.get("state") != "ok" else _mark(pooled < 0)
        out["conservative"] = (INSUFFICIENT if None in (second, event)
                               else _mark(second < 0 and event < 0))
        return out
    book = dev.get("book")
    if book and stop:
        book = book[stop]
    if not book:
        out["book"] = out["conservative"] = INSUFFICIENT
        return out
    main = book["main"]
    if None in (main["sharpe"], main["b5_sharpe"]):
        out["book"] = INSUFFICIENT
    else:
        out["book"] = _mark(main["excess_cagr"] > 0 and main["sharpe"] > main["b5_sharpe"]
                            and not main["unresolved_holdings"] and not main["kill_date"])
    out["conservative"] = (INSUFFICIENT if None in (second, event) else
                           _mark(second > 0 and event > 0 and book["second"]["excess_cagr"] > 0))
    return out


def final_gates(row, *, avoid, stop):
    """The one 2026 row (shared protocol 5.4): monthly excess of the right sign,
    with the second values too, and for a long variant no kill in its book."""
    main, second = row.get("mean_monthly_excess"), row.get("mean_monthly_excess_second")
    if row.get("state") != "ok" or main is None or second is None:
        return {"confirmation": INSUFFICIENT}
    sign = -1.0 if avoid else 1.0
    out = {"confirmation": _mark(sign * main > 0 and sign * second > 0)}
    if not avoid:
        book = row.get("book")
        out["book_stop"] = (INSUFFICIENT if not book else
                            _mark(not book[stop]["main"]["kill_date"] and not book[stop]["second"]["kill_date"]))
    return out


def all_pass(gates):
    return all(v == PASS for v in gates.values())
