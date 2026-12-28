"""Descriptive scorer (T-266). Nothing leaves the score: a due row not resolved and proven is scored at its worst."""
from __future__ import annotations

import json
import math
from datetime import time
from pathlib import Path

from . import baseline_replay as br
from . import baseline_split as bs
from .forecast_log import IST, STATUSES, ForecastRefused, _ts, fits, verify

BANDS = ((0.0, 0.2), (0.2, 0.4), (0.4, 0.6), (0.6, 0.8), (0.8, 1.0))
WORST_BOUND = 100.0  # percentage points
BASE = "base-rate"  # the method the others are set beside
STATES = (*STATUSES, "missing")
FAULTS = ("unproven", "unchecked", "late_seal", "unlisted_outcome", "stale_outcome",
          "timing_unproven")

def _mean(rows, value):
    """Equal weight to each issuer within a date, then to each date."""
    by_date: dict = {}
    for row in rows:
        by_date.setdefault(row["date"], {}).setdefault(row["isin"], []).append(value(row))
    days = [sum(sum(v) / len(v) for _, v in sorted(issuers.items())) / len(issuers)
            for _, issuers in sorted(by_date.items())]
    return sum(days) / len(days) if days else None

def _interval_loss(q10, q90, y):
    return (q90 - q10) + 10.0 * (max(q10 - y, 0.0) + max(y - q90, 0.0))

def _evaluate(item: dict, bound: float) -> dict:
    """Give one due row its scored outcome: the real one if resolved and proven, else the worst."""
    record, value = item["record"], item["value"]
    real = item["status"] == "resolved" and item["fault"] is None
    probability, quantiles = record["p_positive"], None
    row = {"date": item["made"].astimezone(IST).date().isoformat(), "isin": record["isin"], "record": record,
           "state": item["status"] or "missing", "fault": item["fault"], "real": real, "release": item["release"],
           "p": probability, "qs": quantiles, "y": None, "value": None}
    row["exclude_comparison"] = item.get("exclude_comparison", False)
    if real:
        row["y"] = 1.0 if value > 0.0 else 0.0
    elif probability is not None:
        row["y"] = 1.0 if probability < 0.5 else 0.0
    if record["q10"] is not None:
        low, high = record["q10"], record["q90"]
        if not real:
            value = max((-bound, bound), key=lambda y: _interval_loss(low, high, y))
        row.update(qs=(low, high), value=value, covered=float(real and low <= value <= high),
                   loss=_interval_loss(low, high, value))
        if row["y"] is None:
            row["y"] = 1.0 if value > 0.0 else 0.0
    return row

def _figures(rows) -> dict:
    with_p = [r for r in rows if r["p"] is not None]
    ranged = [r for r in rows if r["qs"] is not None]
    return {"n": len(rows), "brier": _mean(with_p, lambda r: (r["p"] - r["y"]) ** 2),
            "log_loss": _mean(with_p, lambda r: -math.log(r["p"] if r["y"] else 1.0 - r["p"])),
            "range_n": len(ranged), "coverage": _mean(ranged, lambda r: r["covered"]),
            "interval_loss": _mean(ranged, lambda r: r["loss"]),
            "miss_low": sum(r["value"] < r["qs"][0] for r in ranged),
            "miss_high": sum(r["value"] > r["qs"][1] for r in ranged)}

def _bands(rows) -> list[dict]:
    table = []
    for low, high in BANDS:
        inside = [r for r in rows if r["p"] is not None and (low <= r["p"] < high or r["p"] == high == 1.0)]
        table.append({"band": f"{low:.1f}-{high:.1f}", "count": len(inside),
                      "mean_forecast": _mean(inside, lambda r: r["p"]), "observed": _mean(inside, lambda r: r["y"])})
    return table

def _name(record) -> str:
    return "|".join((record["isin"], record["event"], record["horizon"], record["method"]))

def _table(items, bound) -> dict:
    """One method and one horizon. The first forecast of a company's quarter is the one scored."""
    firsts: dict = {}
    abstained = 0
    for item in sorted(items, key=lambda item: item["order"]):
        firsts.setdefault((item["record"]["isin"], item["record"]["event"]), item)
    due = []
    for _, item in sorted(firsts.items()):
        if item["record"]["p_positive"] is None and item["record"]["q10"] is None:
            abstained += 1
        elif not item["void"]:
            due.append(item)
    rows = [_evaluate(item, bound) for item in due]
    resolved = [_evaluate({**item, "fault": None}, bound) for item in due
                if item["status"] == "resolved" and item["value"] is not None]
    typed = [_name(item["record"]) for item in due if item.get("typed_only")]
    manual = [f"{_name(item['record'])} ({', '.join(item['manual'])})" for item in due if item["manual"]]
    counts = {"forecasts": len(items), "scored": len(rows), "worst_case": sum(not r["real"] for r in rows)}
    counts.update({state: sum(r["state"] == state for r in rows) for state in STATES})
    counts.update({fault: sum(r["fault"] == fault for r in rows) for fault in FAULTS})
    counts.update(removed=sum(bool(item["void"]) for item in firsts.values()), abstained=abstained,
                  manual=len(manual), issuers=len({r["isin"] for r in rows}),
                  release_days=len({r["release"] for r in rows if r["release"]}),
                  issuer_quarters=len({(r["isin"], r["record"]["event"]) for r in rows}))
    wide = [f"{_name(item['record'])} ({item['wide']})" for item in due if item.get("wide")]
    counts["wide"] = len(wide)
    return {"counts": counts, **_figures(rows), "resolved_only": _figures(resolved), "bands": _bands(rows),
            "manual": manual, "wide": wide, "timing_unproven": typed, "rows": {"with worst case": rows, "resolved only": resolved}}

def _compare(tables) -> list[str]:
    """Each method beside the base-rate method, on the keys both have. A negative difference is a lower Brier."""
    lines = []
    for (method, horizon), table in tables.items():
        base = tables.get((BASE, horizon))
        if method == BASE or base is None:
            continue
        for label, rows in table["rows"].items():
            ours, theirs = ({(r["isin"], r["record"]["event"]): r for r in found
                             if r["p"] is not None and not r["exclude_comparison"]}
                            for found in (rows, base["rows"][label]))
            common = sorted(set(ours) & set(theirs))
            mine, other = (_mean([found[key] for key in common], lambda r: (r["p"] - r["y"]) ** 2)
                           for found in (ours, theirs))
            if common:
                lines.append(f"{horizon} | {label} | {method} vs {BASE} | {len(common)} common | "
                             f"brier {mine:.6f} vs {other:.6f} | difference {mine - other:+.6f}")
    return lines

def _report(items, *, kind, bound, flagged, notes, receipt) -> dict:
    groups: dict = {}
    for item in items:
        groups.setdefault((item["record"]["method"], item["record"]["horizon"]), []).append(item)
    removed = sorted(f"{_name(i['record'])}: {i['void']}" for i in items if i["void"])
    tables = {key: _table(groups[key], bound) for key in sorted(groups)}
    compare = _compare(tables)
    for table in tables.values():
        del table["rows"]
    return {"status": "descriptive", "kind": kind, "bound": bound, "tables": tables, "compare": compare,
            "removed": removed, "flagged": flagged, "notes": notes, "guard_receipt": receipt}

def _notes(records) -> list[str]:
    """Event and outcome revisions, so that a changed history is visible in the report."""
    seen, notes = {}, []
    for r in (r for r in records if r["kind"] in ("event", "outcome")):
        key = (r["kind"], r["isin"], r["event"], r.get("horizon") or "")
        now = r["not_before"] + " to " + r["public_by"] if r["kind"] == "event" else (r["status"], r["value"])
        now = f"{now} ({r['source']}, {r['reason']})"
        if key in seen:
            notes.append(f"{r['kind']}_revision {' '.join(key[1:])}: {seen[key]} -> {now}")
        seen[key] = now
    return notes

def score(store, *, outside=None) -> dict:
    """Verify the sealed store read-only and describe how its forecasts did."""
    if not isinstance(store, (str, Path)):
        raise ForecastRefused("score requires a verified log file path, not loose dicts")
    checked = verify(store, outside=outside)
    if not checked["ok"]:
        raise ForecastRefused("verification failed: " + "; ".join(checked["failures"][:3]))
    records = checked["records"]
    # Timing comes from automatic (release_window) events only: a typed event never changes a score.
    typed, reads, earliest, automatic = set(), {}, {}, {}
    for r in (r for r in records if r["kind"] == "event"):
        key = (r["isin"], r["event"])
        if r["source"] != "release_window":
            typed.add(key)
            continue
        reads[key] = r  # the latest read window
        if r["drive_time"] is not None:
            automatic[key] = _ts(r["not_before"], "not_before")  # the latest listed; only this can remove a row
            earliest[key] = min(automatic[key], earliest.get(key, automatic[key]))
    outcomes, stale_ids = {}, set()
    # A moved window invalidates every affected price, including prior revisions used for the
    # interval bound. Moving back cannot revive an old price without a new outcome.
    prices = {}
    for r in records:
        if r["kind"] == "outcome":
            key = (r["isin"], r["event"])
            outcomes[(*key, r["horizon"])] = r
            if r["sessions"]:
                prices.setdefault(key, []).append(r)
        elif r["kind"] == "event" and r["source"] == "release_window":
            for old in prices.get((r["isin"], r["event"]), ()):
                if not fits(old["sessions"], r, old["horizon"]):
                    stale_ids.add(old["outcome_id"])
    replaced = {r["replaces"] for r in records if r["kind"] == "forecast"}
    items, flagged = [], []
    for order, record in enumerate(records):
        if record["kind"] != "forecast":
            if record["drive_time"] is None:
                what = record.get("sha256") or f"{record['isin']} {record['event']}"
                flagged.append(f"unlisted {record['kind']}: {what}")
            continue
        made, sealed = _ts(record["made_at"], "made_at"), record["drive_time"]
        key = (record["isin"], record["event"])
        event, early = reads.get(key), earliest.get(key)
        released = _ts(event["public_by"], "public_by") if event else None
        typed_only = event is None and key in typed
        outcome = outcomes.get((*key, record["horizon"]))
        if sealed is None:
            fault = "unproven"
        elif typed_only:
            fault = "timing_unproven"
        elif event is None:
            fault = None if outcome and outcome["status"] == "no_filing" else "unchecked"
        elif event["drive_time"] is None:
            fault = "unchecked"
        else:
            fault = "late_seal" if sealed >= early else None
        void = None
        read = automatic.get(key)
        if read and read <= made:
            void = f"not_before {read.isoformat()} <= made {made.isoformat()}"
        stale = outcome is not None and outcome["outcome_id"] in stale_ids
        if stale:
            fault = fault or "stale_outcome"
            flagged.append(f"stale outcome: {_name(record)} (record a corrected outcome)")
        listed = outcome is not None and outcome["drive_time"] is not None
        if outcome and not listed:
            fault = fault or "unlisted_outcome"
        manual = [kind for kind, used in (("event", typed_only), ("outcome", outcome and outcome["source"] == "manual"))
                  if used]
        invalid_stock = False
        if record["target"] == "stock_return":
            # A Drive copy must beat both the announced deadline and the actual entry.
            deadline = _ts(record["seal_by"], "seal_by")
            if outcome and outcome["sessions"]:
                deadline = min(deadline, _ts(outcome["sessions"][0], "entry close"))
            if sealed and sealed >= deadline:
                fault = fault or "late_seal"
            if event and (event["state"] != "usable" or any(
                    _ts(event[k], k).astimezone(IST).time() == time(15, 30)
                    for k in ("not_before", "public_by"))):
                fault = fault or "timing_unproven"
            invalid_stock = fault is not None
        if fault in ("unproven", "late_seal") or (early and sealed and sealed >= early):
            flagged.append(f"{'unlisted' if sealed is None else 'late'} forecast: {_name(record)}")
        if record["forecast_id"] in replaced:
            flagged.append(f"replaced forecast: {_name(record)} {record['forecast_id']}")
        items.append({"record": record, "order": order, "made": made, "void": void, "fault": fault, "manual": manual,
                      "typed_only": typed_only,
                      "exclude_comparison": invalid_stock or stale or bool(outcome and not listed),
                      "release": released.astimezone(IST).date().isoformat() if released else None,
                      "wide": event["state"] if event and event["state"] != "usable" else None,
                      "status": outcome["status"] if outcome else None,
                      "value": outcome["value"] if listed and not stale and not invalid_stock else None})
    bound = max([WORST_BOUND, *(abs(r["value"]) for group in prices.values() for r in group
                                 if r["value"] is not None and r["outcome_id"] not in stale_ids)])
    report = _report(items, kind="sealed", bound=bound, flagged=flagged, notes=_notes(records), receipt=None)
    report["without_wide"] = _report([i for i in items if not i["wide"]], kind="sealed", bound=bound,
                                     flagged=[], notes=[], receipt=None)
    target = next((r["target"] for r in records if r["kind"] == "forecast"), None)
    report["target"] = report["without_wide"]["target"] = target
    return report

def score_replay(estimates, observations, *, horizon, cutoff, phase_name=None, registry=bs.DEFAULT_REGISTRY) -> dict:
    """Describe baseline_replay objects; the guard receipt is recomputed here by baseline_split."""
    estimates, observations = list(estimates), list(observations)
    typed = ((estimates, br.Estimate), (observations, br.Observation))
    if any(not isinstance(item, kind) for found, kind in typed for item in found):
        raise ForecastRefused("score_replay requires baseline_replay Estimate and Observation objects")
    if len({(e.origin.key, e.method) for e in estimates}) != len(estimates):
        raise ForecastRefused("duplicate replay estimate")
    origins: dict = {}
    for item in (*estimates, *observations):
        if origins.setdefault(item.origin.key, item.origin) != item.origin:
            raise ForecastRefused(f"conflicting replay origin for {item.origin.key}")
    if phase_name is not None and phase_name not in bs.PHASES:
        raise ForecastRefused("phase_name must be fit, tune or final")
    try:
        parts, guard = bs.partition(horizon, origins.values(), observations, cutoff, registry=registry)
        digest = bs.method_hash(bs.frozen_rules())
    except (bs.LeakageError, ValueError) as exc:
        raise ForecastRefused(f"baseline_split rejected replay rows: {exc}") from exc
    present = sorted({bs.phase(e.origin) for e in estimates if bs.phase(e.origin) is not None})
    if phase_name is None and len(present) > 1:
        raise ForecastRefused(f"mixed split phases {present}; pass phase_name")
    chosen = phase_name or (present[0] if present else None)
    if chosen == "final":
        digest = bs.POOL_DIGEST
        try:
            receipt = json.loads((registry / (digest + ".json")).read_bytes())
            runtime = bs.Freeze(registry, receipt["config"], digest).validate()
            if (receipt["hash"] != digest or receipt["runtime_hash"] != runtime
                    or any(e.method != "pool" for e in estimates)):
                raise ValueError("receipt or methods differ")
        except (OSError, ValueError, KeyError, TypeError) as exc:
            raise ForecastRefused(f"final scoring requires a matching pool reservation: {exc}") from exc
    matured = {o.origin.key: o for o in parts[chosen]} if chosen else {}
    starts = {o.origin.key: o.start for o in observations}
    items = []
    for estimate in estimates:
        origin, features = estimate.origin, estimate.origin.features
        if chosen is None or bs.phase(origin) != chosen:
            continue
        outcome, start = matured.get(origin.key), starts.get(origin.key)
        q10, q50, q90 = estimate.quantiles or (None, None, None)
        record = {"isin": features.isin, "event": origin.event, "horizon": origin.horizon, "method": estimate.method,
                  "p_positive": estimate.probability, "q10": q10, "q50": q50, "q90": q90}
        void = f"outcome window {start.isoformat()} <= seal" if start and start <= origin.seal else None
        items.append({"record": record, "order": 0, "made": origin.seal, "void": void, "fault": None, "manual": [],
                      "release": start.astimezone(IST).date().isoformat() if start else None,
                      "status": "resolved" if outcome else None,
                      "value": round(outcome.value, 6) if outcome else None})
    bound = max([WORST_BOUND, *(abs(o.value) for o in observations if o.available <= cutoff)])
    receipt = {"split": chosen, "method_digest": digest, "overlap": guard["overlap"],
               "publication": guard["publication"]}
    return _report(items, kind="historical", bound=bound, flagged=[], notes=[], receipt=receipt)

def format_report(report) -> str:
    """Plain text. Figures only: no verdict and no confidence claim."""
    text = lambda figures: " ".join(f"{key}={value}" for key, value in figures.items())  # noqa: E731
    lines = [f"status: descriptive | kind: {report['kind']} | worst-case bound: +-{report['bound']} pp"]
    if report.get("target"):
        lines.append(f"target: {report['target']}")
    for (method, horizon), table in report["tables"].items():
        c = table["counts"]
        figures = {k: table[k] for k in ("brier", "log_loss", "range_n", "coverage", "interval_loss",
                                         "miss_low", "miss_high")}
        lines += [
            f"\n=== method: {method} | horizon: {horizon} ===",
            f"headline: {c['forecasts']} forecasts, {c['scored']} scored, {c['worst_case']} at worst case | "
            + ", ".join(f"{c[key]} {key}" for key in (*STATES, *FAULTS))
            + f" | {c['removed']} removed, {c['abstained']} abstained | {c['manual']} manual"
            + "".join(f" [{name}]" for name in table["manual"]),
            "counts: " + ", ".join(f"{c[k]} {k}" for k in ("issuers", "release_days", "issuer_quarters")),
            f"with worst case: {text(figures)}",
            f"resolved only: {text(table['resolved_only'])}",
            *(f"band {text(band)}" for band in table["bands"] if band["count"]),
        ]
    if report["compare"]:
        lines += ["\n=== beside the base rate, common keys ===", *report["compare"]]
    lines += [f"timing unproven: {line}" for table in report["tables"].values() for line in table["timing_unproven"]]
    lines += [f"wide release window: {name}" for table in report["tables"].values() for name in table["wide"]]
    lines += [f"removed: {text}" for text in report["removed"]]
    lines.extend([*report["flagged"], *report["notes"]])
    if "without_wide" in report:
        lines.extend(["\n=== without non-usable release windows ===", format_report(report["without_wide"])])
    return "\n".join(lines)
