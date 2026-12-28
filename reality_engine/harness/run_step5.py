"""Run one Step 5 card on the development file.

``--freeze`` once, before the first development run; then each card; then
``--correction`` once over the whole manifest.

``python -m reality_engine.harness.run_step5 --card H04 --split development``
computes outcomes: refused unless the card's plan and the protocol are reviewed.
``--dry-signals`` writes signals, universe sizes and exclusion counts only and
reads no price after a signal.
"""
import argparse
import csv
import json
from pathlib import Path
import subprocess

from . import ledger, multiple, step5, step5_data
from .adapter import load_indexes, load_tax
from .bookrun import book
from .evaluate import Market, is_avoid, placebo, statistics
from .gates import development_gates
from .signals import H07_SERIES, band_map, build
from .splits import DEV, FIT, TUNE

OUT = Path("D:/RealityEngine/experiments")
PLACEBO_DRAWS = 499


def dry_report(card_id, panel, universes, variants, out_dir):
    out_dir.mkdir(parents=True, exist_ok=True)
    with (out_dir / f"{card_id}_signals.csv").open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(("variant_id", "signal_date", "entity_id", "score"))
        for vid, v in variants.items():
            writer.writerows((vid, panel.calendar.days[i], panel.entities[j], f"{score:.6g}")
                             for i, j, score, *_ in v.signals)
    counts = {}
    for vid, v in variants.items():
        per_year = {}
        for i, *_ in v.signals:
            year = panel.calendar.days[i].year
            per_year[year] = per_year.get(year, 0) + 1
        counts[vid] = {"signals_by_year": per_year,
                       "excluded": {y: dict(c) for y, c in sorted(v.excluded.items())}}
    report = {"card": card_id, "mode": "dry-signals",
              "universe_companies_by_year": universes["companies_by_year"],
              "universe_issuer_days_by_year": universes["issuer_days_by_year"],
              "documents_without_proven_time_or_status": universes["documents_without_proven_time_or_status"],
              "ambiguous_company_links": universes["ambiguous_company_links"],
              "variants": counts}
    (out_dir / f"{card_id}_dry.json").write_text(json.dumps(report, indent=1, default=str), encoding="utf-8")
    return report


def evaluate_card(card_id, market, variants, *, data_end, draws=PLACEBO_DRAWS):
    """``{split: [ledger rows]}`` and the exclusion counts of the development rows."""
    ledger_rows = {FIT: [], TUNE: [], DEV: []}
    excluded = {}
    for vid, settings in step5.variants(card_id):
        v = variants[vid]
        parts, _ = market.rows(card_id, vid, v.signals, data_end=data_end, dev=False)
        fillable = {}
        dev, counts = market.rows(card_id, vid, v.signals, data_end=data_end, dev=True, fillable=fillable)
        excluded[vid] = {y: dict(c) for y, c in sorted(counts.items())}
        horizon = settings["horizon"]
        specs = {s.name: s for s in step5.periods(card_id, data_end, horizon=horizon)}
        specs[DEV] = step5.dev_period(card_id)
        for split, rows in {**parts, **dev}.items():
            row = statistics(market, card_id, vid, split, rows, specs[split])
            if split == DEV:
                end = step5.dev_period(card_id).end
                null = placebo(market, card_id, settings, rows, v.pools, period_end=end, draws=draws)
                row.update(null)
                row["book"] = None
                if not is_avoid(card_id, settings) and rows:
                    row["book"] = book(market, fillable[DEV], first_day=step5.DATA_START, last_day=end)
            if split == DEV:
                row["gates"] = {}
            ledger_rows[split].append(row)
    for n, (vid, settings) in enumerate(step5.variants(card_id)):
        dev_row = ledger_rows[DEV][n]
        dev_row["gates"] = development_gates(dev_row, ledger_rows[FIT][n], ledger_rows[TUNE][n],
                                             avoid=is_avoid(card_id, settings))
    return ledger_rows, excluded


def write_report(card_id, out_dir, universes, variants, ledger_rows, excluded):
    out_dir.mkdir(parents=True, exist_ok=True)
    signal_excluded = {vid: {y: dict(c) for y, c in sorted(v.excluded.items())}
                       for vid, v in variants.items()}
    report = {"card": card_id, "label": universes["label"],
              "universe_companies_by_year": universes["companies_by_year"],
              "universe_issuer_days_by_year": universes["issuer_days_by_year"],
              "documents_without_proven_time_or_status": universes["documents_without_proven_time_or_status"],
              "ambiguous_company_links": universes["ambiguous_company_links"],
              "excluded_signal_stage": signal_excluded, "excluded_outcome_stage": excluded,
              "splits": ledger_rows}
    (out_dir / f"{card_id}_development.json").write_text(
        json.dumps(report, indent=1, default=str), encoding="utf-8")
    lines = [f"# {card_id} development, 2021-2025", "",
             f"Universe label: {universes['label']}. Delisted history of calls and announcements is thin.",
             "Gate 1 (multiple testing) is decided once, over the whole manifest.", "",
             "| variant | n | monthly excess | per event | second value | lower circuit | t | placebo p | exits | gates not passed |",
             "|---|---:|---:|---:|---:|---:|---:|---:|---|---|"]

    def show(value):
        return "-" if value is None else f"{value:.4f}"

    for row in ledger_rows[DEV]:
        failed = ", ".join(f"{k}: {v}" for k, v in row["gates"].items() if v != "pass") or "none"
        exits = ", ".join(f"{k} {n}" for k, n in sorted(row["exit_status"].items()))
        lines.append("| " + " | ".join([
            row["variant_id"].replace("|", " "), str(row["n_events"]), show(row["mean_monthly_excess"]),
            show(row["mean_net_excess"]), show(row["mean_net_excess_second"]),
            show(row["mean_net_excess_lower_circuit"]), show(row["t_stat"]), show(row["placebo_p"]),
            exits, failed]) + " |")
    lines += ["", "Excluded counts by year and every other count: the JSON beside this file."]
    (out_dir / f"{card_id}_development.md").write_text("\n".join(lines) + "\n", encoding="utf-8")


def load(snapshot, spec):
    panel = step5_data.load_panel(snapshot, spec)
    return panel, step5_data.u10cr_covered(snapshot.connection, panel)


def dry_all(card_ids, *, out_dir=None, inputs_path=step5_data.INPUTS, root=step5_data.ROOT):
    """Signals of several cards from one load of the development file. No outcome."""
    out_dir = Path(out_dir or OUT / "step5_dry_20261226")
    snapshot, spec = step5_data.open_development(inputs_path, root=root)
    with snapshot:
        panel, universes = load(snapshot, spec)
        return {card_id: dry_report(card_id, panel, universes,
                                    build(card_id, panel, universes, snapshot.connection), out_dir)
                for card_id in card_ids}


def run(card_id, *, out_dir=None, inputs_path=step5_data.INPUTS, root=step5_data.ROOT,
        ledger_path=ledger.LEDGER, plan_hashes_path=ledger.PLAN_HASHES, draws=None, no_write=False,
        **sealed):
    """One card's development grids. Refused without the freeze record.

    A run that writes the ledger uses the registered draws; any other number
    needs ``no_write``.
    """
    if draws not in (None, PLACEBO_DRAWS) and not no_write:
        raise ValueError(f"A ledger run uses {PLACEBO_DRAWS} draws; other values need no_write")
    step5.card_family(card_id)
    out_dir = Path(out_dir or OUT / "step5_development")
    checks = dict(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path, inputs_path=inputs_path, **sealed)
    ledger.verify_freeze(**checks)
    snapshot, spec = step5_data.open_development(inputs_path, root=root)
    with snapshot:
        panel, universes = load(snapshot, spec)
        variants = build(card_id, panel, universes, snapshot.connection)
        market = Market(panel, load_indexes(snapshot.connection, end_date=spec["cut_date"]),
                        load_tax(snapshot.connection), band_map(snapshot.connection, H07_SERIES),
                        step5.adjusting_action_days(snapshot.connection))
        rows, excluded = evaluate_card(card_id, market, variants, data_end=spec["cut_date"],
                                       draws=draws or PLACEBO_DRAWS)
    if not no_write:  # the ledger first: a refused write leaves the earlier report alone
        ledger.append_grids(rows, card_id=card_id, coverage={"label": universes["label"]}, **checks)
    write_report(card_id, out_dir, universes, variants, rows, excluded)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--card", choices=[*sorted(step5.CARD_IDS), "all"], help="all: dry-signals only")
    parser.add_argument("--split", choices=("development",), default="development")
    parser.add_argument("--dry-signals", action="store_true")
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--correction", action="store_true")
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if args.freeze:
        print("freeze", ledger.freeze())
    elif args.correction:
        result = multiple.run_correction()
        print(json.dumps({v: r for v, r in result["variants"].items() if r["passes"]}, indent=1))
    elif args.card is None:
        parser.error("--card is required")
    elif args.dry_signals:
        cards = sorted(step5.CARD_IDS) if args.card == "all" else [args.card]
        for card_id, report in dry_all(cards, out_dir=args.out).items():
            print(card_id, json.dumps({vid: sum(c["signals_by_year"].values())
                                       for vid, c in report["variants"].items()}))
    elif args.card == "all":
        parser.error("outcomes are computed one card at a time")
    else:
        result = run(args.card, out_dir=args.out)
        print(f"{args.card}: ledger written for {', '.join(result)}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        raise SystemExit(f"git failed: {exc}")
