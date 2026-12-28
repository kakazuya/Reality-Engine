"""Command-line interface for the second-order deck calculation layer.

    python -m reality_engine.scripts.deck_second_order init --db SIDE.db
    python -m reality_engine.scripts.deck_second_order ingest-jsonl --db SIDE.db --jsonl labelled.jsonl
    python -m reality_engine.scripts.deck_second_order ingest-ans2 --db SIDE.db --ans2 ans2.db --max-facts 100
    python -m reality_engine.scripts.deck_second_order ingest-deck-store --db SIDE.db --deck-store DECKS.db \
        [--basis-match BASIS_MATCH.db] [--isins ...] [--max-decks N]
    python -m reality_engine.scripts.deck_second_order stats --db SIDE.db
    python -m reality_engine.scripts.deck_second_order trend --db SIDE.db --isin INE... --measure Revenue \
        --periods Q3FY25,Q4FY25 --basis consolidated --scope-kind company --nature actual
    python -m reality_engine.scripts.deck_second_order peer-rank --db SIDE.db --isins INE..,INE.. --measure Revenue \
        --period FY25 --basis consolidated --scope-kind company
    python -m reality_engine.scripts.deck_second_order quarter-diff --db SIDE.db --isin INE... --deck-a SHA --deck-b SHA
    python -m reality_engine.scripts.deck_second_order derived-ratio --db SIDE.db \
        --numerator '{"isin":"INE...","measure":"EBITDA","period":"FY25","basis":"consolidated","scope_kind":"company"}' \
        --denominator '{"isin":"INE...","measure":"Revenue","period":"FY25","basis":"consolidated","scope_kind":"company"}'

Decimals are emitted as exact strings in JSON.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from reality_engine.scripts.deck_second_order import calc, store
from reality_engine.scripts.deck_second_order import (
    cagr,
    delta,
    derived_ratio,
    derived_share,
    growth_qoq,
    growth_yoy,
    guidance_vs_actual,
    peer_compare,
    peer_rank,
    quarter_diff,
    to_jsonable,
    trend,
)


def _print(obj) -> None:
    print(json.dumps(to_jsonable(obj), indent=2, ensure_ascii=False))


def _parse_fx(values) -> dict:
    out = {}
    for item in values or []:
        if "=" in item:
            k, v = item.split("=", 1)
            out[k.strip()] = v.strip()
        else:
            raise ValueError(f"--fx expects PAIR=RATE, got {item!r}")
    return out


def _add_filters(p):
    p.add_argument("--isin", required=True)
    p.add_argument("--measure", required=True)
    p.add_argument("--basis", default=None)
    p.add_argument("--scope-kind", default=None)
    p.add_argument("--scope-name", default=None)
    p.add_argument("--nature", default="actual")
    p.add_argument("--as-of", default=None)
    p.add_argument("--fx", action="append", default=[], help="explicit FX rate, e.g. USD/INR=83")


def _load_json_arg(value: str):
    text = value.strip()
    if text.startswith("@"):
        return json.loads(Path(text[1:]).read_text(encoding="utf-8"))
    return json.loads(text)


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add_db(sp):
        sp.add_argument("--db", type=Path, default=store.DEFAULT_DB)
        return sp

    add_db(sub.add_parser("init"))
    add_db(sub.add_parser("stats"))

    ing = add_db(sub.add_parser("ingest-jsonl"))
    ing.add_argument("--jsonl", type=Path, required=True)
    ing.add_argument("--pages", type=Path, default=None)
    ing.add_argument("--decks", type=Path, default=None)
    ing.add_argument("--source-path", default="")
    ing.add_argument("--max-rows", type=int, default=None)

    ingp = add_db(sub.add_parser("ingest-pages"))
    ingp.add_argument("--jsonl", type=Path, required=True)

    inga = add_db(sub.add_parser("ingest-ans2"))
    inga.add_argument("--ans2", type=Path, required=True)
    inga.add_argument("--max-facts", type=int, default=200)
    inga.add_argument("--max-pages", type=int, default=200)
    inga.add_argument("--sha", default=None)

    ingd = add_db(sub.add_parser("ingest-deck-store"))
    ingd.add_argument("--deck-store", type=Path, required=True)
    ingd.add_argument("--basis-match", type=Path, default=None)
    ingd.add_argument("--isins", action="append", default=[])
    ingd.add_argument("--max-decks", type=int, default=None)

    for name in ("trend", "delta", "growth-yoy", "growth-qoq", "cagr"):
        sp = add_db(sub.add_parser(name))
        _add_filters(sp)
        sp.add_argument("--periods", default=None, help="comma-separated period specs, e.g. Q3FY25,Q4FY25 or FY24,FY25")

    gva = add_db(sub.add_parser("guidance-vs-actual"))
    _add_filters(gva)
    gva.add_argument("--period", required=True)

    qd = add_db(sub.add_parser("quarter-diff"))
    qd.add_argument("--isin", default=None)
    qd.add_argument("--deck-a", default=None)
    qd.add_argument("--deck-b", default=None)
    qd.add_argument("--measure", default=None)
    qd.add_argument("--basis", default=None)
    qd.add_argument("--scope-kind", default=None)
    qd.add_argument("--scope-name", default=None)
    qd.add_argument("--nature", default="actual")
    qd.add_argument("--text-query", default=None)
    qd.add_argument("--as-of", default=None)
    qd.add_argument("--fx", action="append", default=[])

    for name in ("peer-compare", "peer-rank"):
        sp = add_db(sub.add_parser(name))
        sp.add_argument("--isins", required=True, help="comma-separated ISINs or symbols")
        sp.add_argument("--measure", required=True)
        sp.add_argument("--period", default=None, help="period spec, or latest / latest_fy")
        sp.add_argument("--basis", default=None)
        sp.add_argument("--scope-kind", default=None)
        sp.add_argument("--scope-name", default=None)
        sp.add_argument("--nature", default="actual")
        sp.add_argument("--as-of", default=None)
        sp.add_argument("--allow-latest-fy", action="store_true")
        sp.add_argument("--fx", action="append", default=[])

    for name in ("derived-ratio", "derived-share"):
        sp = add_db(sub.add_parser(name))
        sp.add_argument("--numerator", required=True, help="operand JSON or @file")
        sp.add_argument("--denominator", required=True, help="operand JSON or @file")
        sp.add_argument("--scale", default="1")
        sp.add_argument("--as-of", default=None)
        sp.add_argument("--allow-different-periods", action="store_true")
        sp.add_argument("--allow-cross-company", action="store_true")
        sp.add_argument("--fx", action="append", default=[])
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "init":
        con = store.open_store(args.db)
        con.commit()
        con.close()
        _print({"db": str(args.db), "ok": True})
        return 0
    conn = store.open_store(args.db)
    try:
        if args.cmd == "stats":
            _print(store.stats(conn))
            return 0
        if args.cmd == "ingest-jsonl":
            _print(store.ingest_labeled_jsonl(conn, args.jsonl, decks_path=args.decks, pages_jsonl=args.pages,
                                              source_path=args.source_path, max_rows=args.max_rows))
            return 0
        if args.cmd == "ingest-pages":
            _print(store.ingest_pages_jsonl(conn, args.jsonl))
            return 0
        if args.cmd == "ingest-ans2":
            _print(store.ingest_ans2(conn, args.ans2, max_facts=args.max_facts, max_pages=args.max_pages, sha=args.sha))
            return 0
        if args.cmd == "ingest-deck-store":
            isins = []
            for item in args.isins or []:
                isins += [x.strip() for x in str(item).split(",") if x.strip()]
            _print(store.ingest_deck_store(conn, args.deck_store, basis_match_db=args.basis_match,
                                           isins=isins or None, max_decks=args.max_decks))
            return 0
        fx = _parse_fx(getattr(args, "fx", []))
        if args.cmd in ("trend", "delta", "growth-yoy", "growth-qoq", "cagr"):
            fn = {"trend": trend, "delta": delta, "growth-yoy": growth_yoy, "growth-qoq": growth_qoq, "cagr": cagr}[args.cmd]
            periods = args.periods.split(",") if args.periods else None
            res = fn(conn, isin=args.isin, measure=args.measure, periods_arg=periods, basis=args.basis,
                     scope_kind=args.scope_kind, scope_name=args.scope_name, nature=args.nature,
                     as_of=args.as_of, fx_rates=fx or None)
            _print(res)
            return 0
        if args.cmd == "guidance-vs-actual":
            res = guidance_vs_actual(conn, isin=args.isin, measure=args.measure, period=args.period,
                                     basis=args.basis, scope_kind=args.scope_kind, scope_name=args.scope_name,
                                     as_of=args.as_of, fx_rates=fx or None)
            _print(res)
            return 0
        if args.cmd == "quarter-diff":
            res = quarter_diff(conn, isin=args.isin, deck_a=args.deck_a, deck_b=args.deck_b, measure=args.measure,
                               basis=args.basis, scope_kind=args.scope_kind, scope_name=args.scope_name,
                               nature=args.nature, text_query=args.text_query, as_of=args.as_of, fx_rates=fx or None)
            _print(res)
            return 0
        if args.cmd in ("peer-compare", "peer-rank"):
            fn = peer_rank if args.cmd == "peer-rank" else peer_compare
            res = fn(conn, isins=[x.strip() for x in args.isins.split(",") if x.strip()], measure=args.measure,
                     period=args.period, basis=args.basis, scope_kind=args.scope_kind, scope_name=args.scope_name,
                     nature=args.nature, as_of=args.as_of, fx_rates=fx or None, allow_latest_fy=args.allow_latest_fy)
            _print(res)
            return 0
        if args.cmd in ("derived-ratio", "derived-share"):
            fn = derived_share if args.cmd == "derived-share" else derived_ratio
            res = fn(conn, numerator=_load_json_arg(args.numerator), denominator=_load_json_arg(args.denominator),
                     scale=args.scale, as_of=args.as_of, fx_rates=fx or None,
                     allow_different_periods=args.allow_different_periods,
                     allow_cross_company=args.allow_cross_company)
            _print(res)
            return 0
        return 2
    finally:
        conn.close()


if __name__ == "__main__":
    sys.exit(main())
