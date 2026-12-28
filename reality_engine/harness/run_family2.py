"""Run the second family (H01_v3, H06_v2, H09): its own ledger and its own freeze.

``python -m reality_engine.harness.run_family2 --dry-signals`` counts signals and
exclusions; no outcome is read. ``--freeze`` once (refused while the book stop
setting is OPEN), ``--card H09`` per card, ``--correction`` once, then
``--final CARD``: the one 2026 run, which prints nothing.
"""
import argparse
import json
from pathlib import Path

from . import ledger, multiple, step5, step5_data
from .adapter import load_indexes, load_tax
from .bookrun import book_stops
from .cut_snapshot import release_rows
from .data import ROOT, file_sha256
from .evaluate import Market, is_avoid, placebo, statistics
from .gates import development_gates, final_gates
from .run_step5 import dry_report, load, write_report
from .signals import H07_SERIES, band_map
from .signals_f2 import build, releases_of
from .splits import DEV, FINAL_TEST, FIT, TUNE

PLAN_HASHES = ROOT / "tasks/backtests/PLAN_HASHES_F2.json"
INPUTS = ROOT / "tasks/backtests/STEP5_INPUTS_F2.json"
LEDGER = ledger.LEDGER.with_name("ledger_step5_f2.duckdb")
OUT = Path("D:/RealityEngine/experiments")
PLACEBO_DRAWS = 499
# H01's matched controls: at least 5 per event; above 20% of events without any, insufficient.
H01_POOL_RULE = {"min_pool": 5, "max_unmatched": 0.20}
CARDS = sorted(step5.CARD_IDS_F2)


def _sealed(ledger_path, plan_hashes_path, inputs_path, october_path=None):
    return dict(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path, inputs_path=inputs_path,
                october_path=october_path)


def _market(snapshot, spec, panel):
    return Market(panel, load_indexes(snapshot.connection, end_date=spec["cut_date"]),
                  load_tax(snapshot.connection), band_map(snapshot.connection, H07_SERIES),
                  step5.adjusting_action_days(snapshot.connection))


def evaluate_card(card_id, market, variants, *, data_end, stop, draws=PLACEBO_DRAWS):
    """``({split: [ledger rows]}, exclusions)`` of the development grids."""
    out = {FIT: [], TUNE: [], DEV: []}
    excluded, end = {}, step5.dev_period(card_id).end
    for vid, settings in step5.variants(card_id):
        v, avoid = variants[vid], is_avoid(card_id, settings)
        parts, _ = market.rows(card_id, vid, v.signals, data_end=data_end, dev=False)
        fillable = {}
        dev, counts = market.rows(card_id, vid, v.signals, data_end=data_end, dev=True, fillable=fillable)
        excluded[vid] = {y: dict(c) for y, c in sorted(counts.items())}
        specs = {s.name: s for s in step5.periods(card_id, data_end, horizon=settings.get("horizon"))}
        specs[DEV] = step5.dev_period(card_id)
        for split, rows in {**parts, **dev}.items():
            row = statistics(market, card_id, vid, split, rows, specs[split])
            if split == DEV:
                row.update(placebo(market, card_id, settings, rows, v.pools, period_end=end, draws=draws,
                                   **placebo_rule(card_id)))
                row["book"] = None
                if not avoid and rows:
                    row["book"] = book_stops(market, fillable[DEV], first_day=step5.DATA_START, last_day=end)
                row["gates"] = {}
            out[split].append(row)
    for n, (vid, settings) in enumerate(step5.variants(card_id)):
        out[DEV][n]["gates"] = development_gates(out[DEV][n], out[FIT][n], out[TUNE][n],
                                                 avoid=is_avoid(card_id, settings), stop=stop)
    return out, excluded


def placebo_rule(card_id):
    return H01_POOL_RULE if step5.card_family(card_id) == "H01" else {}


def dry_all(card_ids=CARDS, *, out_dir=None, inputs_path=INPUTS, root=step5_data.ROOT):
    out_dir = Path(out_dir or OUT / "step5b_dry_20261226")
    snapshot, spec = step5_data.open_development(inputs_path, root=root)
    with snapshot:
        panel, universes = load(snapshot, spec)
        releases = releases_of(snapshot.connection)
        return {card_id: dry_report(card_id, panel, universes,
                                    build(card_id, panel, universes, snapshot.connection, releases),
                                    out_dir)
                for card_id in card_ids}


def run(card_id, *, out_dir=None, inputs_path=INPUTS, root=step5_data.ROOT, ledger_path=LEDGER,
        plan_hashes_path=PLAN_HASHES, october_path=None, draws=None, no_write=False):
    """One card's development grids. Refused without the freeze record."""
    if draws not in (None, PLACEBO_DRAWS) and not no_write:
        raise ValueError(f"A ledger run uses {PLACEBO_DRAWS} draws; other values need no_write")
    if card_id not in step5.CARD_IDS_F2:
        raise ValueError(f"{card_id} is not of the second family")
    out_dir = Path(out_dir or OUT / "step5b_development")
    sealed = _sealed(ledger_path, plan_hashes_path, inputs_path, october_path)
    ledger.verify_freeze(**sealed)
    stop = ledger.book_stop(plan_hashes_path)
    snapshot, spec = step5_data.open_development(inputs_path, root=root)
    with snapshot:
        panel, universes = load(snapshot, spec)
        variants = build(card_id, panel, universes, snapshot.connection, releases_of(snapshot.connection))
        rows, excluded = evaluate_card(card_id, _market(snapshot, spec, panel), variants,
                                       data_end=spec["cut_date"], stop=stop, draws=draws or PLACEBO_DRAWS)
    if not no_write:
        ledger.append_grids(rows, card_id=card_id, coverage={"label": universes["label"]}, **sealed)
    write_report(card_id, out_dir, universes, variants, rows, excluded)
    return rows


def final_row(card_id, variant_id, snapshot, spec, releases, stop):
    """The sealed variant's 2026 row, and the coverage label."""
    panel, universes = load(snapshot, spec)
    v = build(card_id, panel, universes, snapshot.connection, releases)[variant_id]
    market = _market(snapshot, spec, panel)
    settings = step5.variant_settings(card_id, variant_id)
    data_end, avoid = spec["cut_date"], is_avoid(card_id, settings)
    fillable = {}
    parts, _ = market.rows(card_id, variant_id, v.signals, data_end=data_end, dev=False,
                           fillable=fillable, split=FINAL_TEST)
    spec26 = {s.name: s for s in step5.periods(card_id, data_end,
                                               horizon=settings.get("horizon"))}[FINAL_TEST]
    rows = parts[FINAL_TEST]
    row = statistics(market, card_id, variant_id, FINAL_TEST, rows, spec26)
    row["book"] = None
    if not avoid and rows:
        row["book"] = book_stops(market, fillable[FINAL_TEST], first_day=spec26.start,
                                 last_day=spec26.end)
    row["gates"] = final_gates(row, avoid=avoid, stop=stop)
    return row, universes["label"]


def final(card_id, *, inputs_path=INPUTS, root=step5_data.ROOT, ledger_path=LEDGER,
          plan_hashes_path=PLAN_HASHES, october_path=None):
    """The one 2026 run of one card. Writes one row and returns nothing.

    Everything that can be checked without the full file is checked first. From
    the reservation on, a failure uses the permission up; it is reported by its
    type only, so that no figure reaches the screen.
    """
    if card_id not in step5.CARD_IDS_F2:
        raise ValueError(f"{card_id} is not of the second family")
    sealed = _sealed(ledger_path, plan_hashes_path, inputs_path, october_path)
    ledger.verify_freeze(**sealed)
    stop = ledger.book_stop(plan_hashes_path)
    named = step5_data.load_inputs(inputs_path, root=root)
    if file_sha256(named["release"]["path"]) != named["release"]["sha256"]:
        raise ValueError("The release table differs from the named one")
    if file_sha256(named["full"]["path"]) != named["full"]["sha256"]:
        raise ValueError("The full file differs from the sealed one")
    seal = ledger.reserve_final_test(card_id, **sealed)
    try:
        releases, _ = release_rows(named["release"]["path"], until=named["data_end"])
        snapshot, spec = step5_data.open_full(card_id, seal["seal_id"], inputs_path, root=root,
                                              ledger_path=ledger_path,
                                              plan_hashes_path=plan_hashes_path,
                                              october_path=october_path)
        with snapshot:
            row, label = final_row(card_id, seal["variant_id"], snapshot, spec, releases, stop)
        ledger.append_variants([row], card_id=card_id, split=FINAL_TEST, seal_id=seal["seal_id"],
                               coverage={"label": label}, **sealed)
    except BaseException as exc:
        note = (f"{card_id}: the one 2026 run failed ({type(exc).__name__}); "
                "its permission is used up and it cannot be repeated")
        ledger.append_run_note(seal["seal_id"], note, ledger_path=ledger_path)
        raise SystemExit(note) from None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--card", choices=CARDS)
    parser.add_argument("--dry-signals", action="store_true")
    parser.add_argument("--freeze", action="store_true")
    parser.add_argument("--correction", action="store_true")
    parser.add_argument("--final", choices=CARDS)
    parser.add_argument("--out")
    args = parser.parse_args(argv)
    if args.freeze:
        print("freeze", ledger.freeze(ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES, inputs_path=INPUTS))
    elif args.correction:
        result = multiple.run_correction(ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES,
                                         inputs_path=INPUTS)
        print(json.dumps({v: r for v, r in result["variants"].items() if r["passes"]}, indent=1))
    elif args.final:
        final(args.final)
    elif args.dry_signals:
        for card_id, report in dry_all([args.card] if args.card else CARDS, out_dir=args.out).items():
            print(card_id, json.dumps({vid: sum(c["signals_by_year"].values())
                                       for vid, c in report["variants"].items()}))
    elif args.card:
        result = run(args.card, out_dir=args.out)
        print(f"{args.card}: ledger written for {', '.join(result)}")
    else:
        parser.error("nothing to do")


if __name__ == "__main__":
    main()
