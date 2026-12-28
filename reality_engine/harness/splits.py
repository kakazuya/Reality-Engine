"""Strict 3-period temporal split assignment and leak-refusal validation.

``assign_and_validate_splits`` is the one validating function. A row belongs to a
period only if its forecast date lies in the period's forecast window and its
outcome window [entry_date, scheduled exit_date] ends by the period's end.
Any other row is excluded and counted per reason, never a refusal of the run.
The run is refused only for real overlap between scored rows of two periods.
``exit_date`` is the SCHEDULED exit: a later fill after a pause or delisting
never moves a row out of its period (see ``step5.forward_exit``).
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Mapping, Sequence

from .data import as_date

FIT = "fit"
TUNE = "tune"
DEV = "dev_2021_2025"
FINAL_TEST = "final_test_2026"
SPLIT_LABELS = (FIT, TUNE, DEV, FINAL_TEST)


@dataclass(frozen=True)
class SplitSpec:
    name: str
    start: date
    end: date
    forecast_end: date | None = None

    def __post_init__(self) -> None:
        s = as_date(self.start)
        e = as_date(self.end)
        if e < s:
            raise ValueError(f"Split {self.name!r}: end ({e}) < start ({s})")
        object.__setattr__(self, "start", s)
        object.__setattr__(self, "end", e)
        object.__setattr__(self, "forecast_end",
                           e if self.forecast_end is None else as_date(self.forecast_end))

    def contains(self, forecast_d: date, entry_d: date, exit_d: date) -> bool:
        return (self.start <= forecast_d <= self.forecast_end
                and forecast_d <= entry_d <= exit_d <= self.end)


def _event_row_id(event: Mapping[str, Any]) -> Any:
    if "row_id" in event:
        return event["row_id"]
    if "entity" in event and "trigger" in event:
        return (event["entity"], event["trigger"])
    raise ValueError("Event must provide 'row_id' or both 'entity' and 'trigger'")


def _normalize_event(event: Mapping[str, Any]) -> dict[str, Any]:
    return {
        **event,
        "row_id": _event_row_id(event),
        "forecast_date": as_date(event["forecast_date"]),
        "entry_date": as_date(event["entry_date"]),
        "exit_date": as_date(event["exit_date"]),
    }


def _iter_dates(start: date, end: date):
    cur = start
    step = timedelta(days=1)
    while cur <= end:
        yield cur
        cur += step


def _compute_audit(splits: Mapping[str, Sequence[Mapping[str, Any]]],
                   specs: Sequence[SplitSpec],
                   excluded: Mapping[str, Sequence[Mapping[str, Any]]]) -> tuple[dict[str, Any], list[str]]:
    errors: list[str] = []
    spec_by_name = {sp.name: sp for sp in specs}

    outcome_day_splits: dict[date, set[str]] = defaultdict(set)
    row_id_splits: dict[Any, set[str]] = defaultdict(set)
    rows_per_period: dict[str, int] = {}

    for sp in specs:
        evs = splits.get(sp.name, ())
        rows_per_period[sp.name] = len(evs)
        for ev in evs:
            rid = _event_row_id(ev)
            entry_d = as_date(ev["entry_date"])
            exit_d = as_date(ev["exit_date"])
            forecast_d = as_date(ev["forecast_date"])
            if exit_d < entry_d:
                errors.append(f"split {sp.name!r} row {rid!r}: exit_date ({exit_d}) < entry_date ({entry_d})")
                continue
            if forecast_d > entry_d:
                errors.append(f"split {sp.name!r} row {rid!r}: forecast_date ({forecast_d}) > entry_date ({entry_d})")
            if forecast_d < sp.start or forecast_d > sp.forecast_end or exit_d > sp.end:
                errors.append(
                    f"split {sp.name!r} row {rid!r}: [{entry_d}, {exit_d}] crosses [{sp.start}, {sp.end}]"
                )
            row_id_splits[rid].add(sp.name)
            for d in _iter_dates(entry_d, exit_d):
                outcome_day_splits[d].add(sp.name)

    unknown_splits = set(splits.keys()) - set(spec_by_name.keys())
    if unknown_splits:
        errors.append(f"unknown split names in assignment: {sorted(unknown_splits)}")

    shared_outcome_days = sum(1 for names in outcome_day_splits.values() if len(names) > 1)
    shared_forecast_rows = sum(1 for names in row_id_splits.values() if len(names) > 1)

    if shared_outcome_days > 0:
        errors.append(f"shared_outcome_days={shared_outcome_days} > 0")
    if shared_forecast_rows > 0:
        errors.append(f"shared_forecast_rows={shared_forecast_rows} > 0")

    def max_exit(names: Sequence[str]) -> date | None:
        vals = [as_date(ev["exit_date"]) for n in names for ev in splits.get(n, ())]
        return max(vals) if vals else None

    def min_forecast(names: Sequence[str]) -> date | None:
        vals = [as_date(ev["forecast_date"]) for n in names for ev in splits.get(n, ())]
        return min(vals) if vals else None

    spec_names = [sp.name for sp in specs]
    latest_fit_outcome = max_exit(["fit"]) if "fit" in spec_by_name else None
    first_tune_forecast = min_forecast(["tune"]) if "tune" in spec_by_name else None

    test_names = [n for n in (FINAL_TEST,) if n in spec_by_name]
    train_names = [n for n in (FIT, TUNE) if n in spec_by_name]
    if not train_names and test_names:
        train_names = [n for n in spec_names if n not in test_names]
    latest_train_outcome = max_exit(train_names) if train_names else None
    first_test_forecast = min_forecast(test_names) if test_names else None

    if latest_fit_outcome is not None and first_tune_forecast is not None:
        if latest_fit_outcome >= first_tune_forecast:
            errors.append(
                f"latest_fit_outcome ({latest_fit_outcome}) >= first_tune_forecast ({first_tune_forecast})"
            )
    if latest_train_outcome is not None and first_test_forecast is not None:
        if latest_train_outcome >= first_test_forecast:
            errors.append(
                f"latest_train_outcome ({latest_train_outcome}) >= first_test_forecast ({first_test_forecast})"
            )

    audit = {
        "split_dates": {sp.name: (sp.start, sp.end) for sp in specs},
        "rows_per_period": rows_per_period,
        "excluded_boundary_crossing": len(excluded.get("boundary_crossing", ())),
        "excluded_by_reason": {reason: len(rows) for reason, rows in excluded.items()},
        "shared_outcome_days": shared_outcome_days,
        "shared_forecast_rows": shared_forecast_rows,
        "latest_fit_outcome": latest_fit_outcome,
        "first_tune_forecast": first_tune_forecast,
        "latest_train_outcome": latest_train_outcome,
        "first_test_forecast": first_test_forecast,
        "checks_passed": not errors,
    }
    return audit, errors


def validate_split_assignment(assigned: Mapping[str, Any]) -> dict[str, Any]:
    """Recompute and enforce zero temporal overlap and boundary containment.

    Raises ``ValueError`` if any leak, overlap, or boundary crossing exists.
    """
    specs = assigned["specs"]
    splits = assigned["splits"]
    excluded = assigned.get("excluded", {})
    audit, errors = _compute_audit(splits, specs, excluded)
    if errors:
        raise ValueError("Split validation failed: " + "; ".join(errors))
    return audit


def assign_and_validate_splits(events: Sequence[Mapping[str, Any]], card_id: str, *,
                               variant_id: str, calendar: Any, data_end: Any,
                               dev: bool = False) -> dict[str, Any]:
    """Assign a card's events to its own periods (``step5.periods``) and validate.

    A caller cannot hand in periods. ``entry_date`` must be the first session
    after ``forecast_date``; any other row is excluded as ``invalid_dates``.
    ``dev``: the one 2021-2025 development window instead of fit/tune/final.
    """
    from . import step5
    horizon = step5.variant_settings(card_id, variant_id)["horizon"]
    specs = [step5.dev_period(card_id)] if dev else step5.periods(card_id, data_end, horizon=horizon)
    return _assign(events, specs, calendar, horizon)


def _assign(events: Sequence[Mapping[str, Any]], specs: Sequence[SplitSpec],
            calendar: Any = None, horizon: int | None = None) -> dict[str, Any]:
    """Assign events strictly into non-overlapping temporal splits and validate."""
    specs_tuple = tuple(specs)
    names = [sp.name for sp in specs_tuple]
    if set(names) - set(SPLIT_LABELS):
        raise ValueError(f"Unknown split labels: {sorted(set(names) - set(SPLIT_LABELS))}")
    if len(set(names)) != len(names):
        raise ValueError(f"Duplicate split spec names: {names}")

    splits: dict[str, list[dict[str, Any]]] = {sp.name: [] for sp in specs_tuple}
    excluded: dict[str, list[dict[str, Any]]] = {
        "boundary_crossing": [],
        "invalid_dates": [],
        "outside_specs": [],
    }

    for raw_ev in events:
        # A scheduled exit beyond the calendar is unknown: the row crosses its period.
        if raw_ev.get("exit_date") is None:
            excluded["boundary_crossing"].append(dict(raw_ev, forecast_date=as_date(raw_ev["forecast_date"])))
            continue
        ev = _normalize_event(raw_ev)
        forecast_d, entry_d, exit_d = ev["forecast_date"], ev["entry_date"], ev["exit_date"]
        if exit_d < entry_d or forecast_d >= entry_d or (
                calendar is not None and calendar.next_session(forecast_d) != entry_d) or (
                horizon is not None and calendar.offset(entry_d, horizon) != exit_d):
            excluded["invalid_dates"].append(ev)
            continue
        contained_in = [sp for sp in specs_tuple if sp.contains(forecast_d, entry_d, exit_d)]
        if len(contained_in) == 1:
            splits[contained_in[0].name].append(ev)
            continue
        if len(contained_in) > 1:
            # Ambiguous overlapping specs: keep all matches so validator refuses loudly.
            for sp in contained_in:
                splits[sp.name].append(ev)
            continue
        overlaps_any = any(forecast_d <= sp.end and exit_d >= sp.start for sp in specs_tuple)
        if overlaps_any:
            excluded["boundary_crossing"].append(ev)
        else:
            excluded["outside_specs"].append(ev)

    assigned = {
        "specs": specs_tuple,
        "splits": splits,
        "excluded": excluded,
    }
    assigned["audit"] = validate_split_assignment(assigned)
    return assigned
