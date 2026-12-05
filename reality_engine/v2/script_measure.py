"""Measure script-read cells against model-verified cells (T-226 / T-227 close-out, 5 Dec 2026).

Read-only on the store.  For every page that carries both a served ``script_cell`` row and a model ``page_cell`` row
with ``status='verified'``, each script cell is paired with the model cell printed on the same box (the centre of
one box inside the other, widened by ``TOL`` points; the largest shared area wins); when either side has no box, a script cell pairs with the one
model cell on that page printing the same figure (unique on both sides).  Counts:

- ``agree``: same box, same figure (sign, digits; separators and brackets normalised);
- ``disagree``: same box, another figure (the rows are listed for a hand read: either side may be wrong);
- ``script_only``: a served script cell with no model-verified pair (the model never read or never verified it);
- ``model_only``: a model-verified cell on a results page with no served script cell (script coverage lost).

``precision_vs_model`` = agree / (agree + disagree): an upper bound on wrong, not a grade, since a disagreement may
be the model's error (19 Nov: all 27 were).  ``coverage_of_model`` = agree / model-verified cells on results pages.

The model cells may sit in a separate reader database (the T-225 blend runs wrote ``page_cell`` to scratch DBs such
as ``D:/RealityEngine/t225_blend/c09``): pass ``<store.db>::<reader.db>`` and ``page_cell`` is read from the reader
DB, document types still from the store's ``doc`` table.

    python -m reality_engine.v2.script_measure <store.db>[::<reader.db>] ... [--json out.json] [--status verified]
"""
from __future__ import annotations

import argparse
import json
import sqlite3
from collections import defaultdict
from pathlib import Path
from typing import Any

from reality_engine.v2 import cell_judge as cj

TOL = 2.0


def _fig(text: str | None) -> float | None:
    """The printed figure's value (sign kept; "4.10" equals "4.1"), None for a dash or text."""
    n = cj.number(text)
    return round(n[0], 6) if n else None


def _boxed(r: dict[str, Any]) -> bool:
    return all(r.get(k) is not None for k in ("x0", "y0", "x1", "y1")) and (r["x1"] or 0) > (r["x0"] or 0)


def _inside(a: dict[str, Any], b: dict[str, Any]) -> bool:
    """Centre of ``a`` inside ``b`` widened by TOL, or centre of ``b`` inside ``a``."""
    def c_in(p: dict[str, Any], q: dict[str, Any]) -> bool:
        cx, cy = (p["x0"] + p["x1"]) / 2, (p["y0"] + p["y1"]) / 2
        return q["x0"] - TOL <= cx <= q["x1"] + TOL and q["y0"] - TOL <= cy <= q["y1"] + TOL
    return c_in(a, b) or c_in(b, a)


def _overlap(a: dict[str, Any], b: dict[str, Any]) -> float:
    """Shared area of two boxes; a pair whose centres meet only through the slack scores a token 1e-9."""
    w = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
    h = min(a["y1"], b["y1"]) - max(a["y0"], b["y0"])
    return w * h if w > 0 and h > 0 else 1e-9


def pair_page(script: list[dict[str, Any]], model: list[dict[str, Any]]) -> tuple[list[tuple], list[dict], list[dict]]:
    """(pairs as (script, model, "box"|"figure"), script_unpaired, model_unpaired) for one page; each model cell
    pairs at most once."""
    used: set[int] = set()
    pairs: list[tuple] = []
    left: list[dict[str, Any]] = []
    for s in script:
        hit = None
        if _boxed(s):
            # the largest overlap wins, never the first touch: a 12 pt glyph box reaches 2 pt into the row above
            # (5 Dec, c16 p9: script 337.43 first paired with the 45.07 cell over it and counted as a disagreement)
            best = 0.0
            for j, m in enumerate(model):
                if j not in used and _boxed(m) and _inside(s, m) and (area := _overlap(s, m)) > best:
                    hit, best = j, area
        if hit is None:
            left.append(s)
        else:
            used.add(hit)
            pairs.append((s, model[hit], "box"))
    # figure fallback: a figure printed once among the leftovers on each side
    s_by: dict[Any, list[dict]] = defaultdict(list)
    m_by: dict[Any, list[int]] = defaultdict(list)
    for s in left:
        if (f := _fig(s["value_text"])) is not None:
            s_by[f].append(s)
    for j, m in enumerate(model):
        if j not in used and (f := _fig(m["value_text"])) is not None:
            m_by[f].append(j)
    paired_fallback = set()
    for f, ss in s_by.items():
        if len(ss) == 1 and len(m_by.get(f, ())) == 1:
            used.add(m_by[f][0])
            pairs.append((ss[0], model[m_by[f][0]], "figure"))
            paired_fallback.add(id(ss[0]))
    s_left = [s for s in left if id(s) not in paired_fallback]
    return pairs, s_left, [m for j, m in enumerate(model) if j not in used]


def measure_store(store_db: str | Path, status: str | None = None, samples: int = 25,
                  model_db: str | Path | None = None) -> dict[str, Any]:
    con = sqlite3.connect(f"file:{Path(store_db).as_posix()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        out: dict[str, Any] = {"store": str(store_db)}
        pc = "page_cell"
        if model_db and not Path(model_db).is_file():
            out["error"] = f"missing reader db {model_db}"
            return out
        if model_db:
            con.execute("ATTACH DATABASE ? AS m", (f"file:{Path(model_db).as_posix()}?mode=ro",))
            out["model_db"] = str(model_db)
            if "page_cell" in {r[0] for r in con.execute("SELECT name FROM m.sqlite_master WHERE type='table'")}:
                tables.add("page_cell")
            else:
                tables.discard("page_cell")
            pc = "m.page_cell"
        if "script_cell" not in tables or "page_cell" not in tables:
            out["error"] = "missing " + " and ".join(t for t in ("script_cell", "page_cell") if t not in tables)
            return out
        out["version"] = (con.execute("SELECT version FROM script_cell_run ORDER BY run_at DESC LIMIT 1").fetchone()
                          or [None])[0] if "script_cell_run" in tables else None
        st = " AND status=?" if status else ""
        script = [dict(r) for r in con.execute(
            f"SELECT doc_key, page, row_label, col_header, value_text, status, witness, x0, y0, x1, y1 "
            f"FROM script_cell WHERE status IN ('verified','unverified'){st}", (status,) if status else ())]
        model = [dict(r) for r in con.execute(
            "SELECT c.doc_key, c.page, c.reader, c.row_label, c.col_header, c.value_text, c.x0, c.y0, c.x1, c.y1 "
            f"FROM {pc} c JOIN main.doc d ON d.doc_key=c.doc_key "
            "WHERE c.status='verified' AND d.doc_type='results'")]
    finally:
        con.close()
    by_page: dict[tuple, list[list[dict]]] = defaultdict(lambda: [[], []])
    for s in script:
        by_page[(s["doc_key"], s["page"])][0].append(s)
    for m in model:
        by_page[(m["doc_key"], m["page"])][1].append(m)
    agree = disagree = script_only = model_only = by_box = 0
    by_status: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    dis_rows: list[dict[str, Any]] = []
    for (doc, pg), (ss, mm) in sorted(by_page.items()):
        pairs, s_left, m_left = pair_page(ss, mm)
        for s, m, how in pairs:
            by_box += how == "box"
            same = _fig(s["value_text"]) is not None and _fig(s["value_text"]) == _fig(m["value_text"])
            if same:
                agree += 1
                by_status[s["status"]]["agree"] += 1
            else:
                disagree += 1
                by_status[s["status"]]["disagree"] += 1
                if len(dis_rows) < samples:
                    dis_rows.append({"doc_key": doc, "page": pg, "status": s["status"], "witness": s["witness"],
                                     "script_label": s["row_label"], "script_header": s["col_header"],
                                     "script_value": s["value_text"], "model_reader": m["reader"],
                                     "model_label": m["row_label"], "model_header": m["col_header"],
                                     "model_value": m["value_text"]})
        script_only += len(s_left)
        for s in s_left:
            by_status[s["status"]]["script_only"] += 1
        model_only += len(m_left)
    out.update(script_served=len(script), model_verified=len(model), agree=agree, disagree=disagree,
               script_only=script_only, model_only=model_only, paired_by_box=by_box,
               precision_vs_model=round(agree / (agree + disagree), 4) if agree + disagree else None,
               coverage_of_model=round(agree / len(model), 4) if model else None,
               by_status={k: dict(v) for k, v in by_status.items()}, disagree_rows=dis_rows)
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("stores", nargs="+")
    ap.add_argument("--status", choices=["verified", "unverified"])
    ap.add_argument("--json")
    a = ap.parse_args(argv)
    res = [measure_store(s.split("::")[0], a.status, model_db=(s.split("::") + [None])[1]) for s in a.stores]
    tot = {k: sum(r.get(k, 0) for r in res) for k in
           ("script_served", "model_verified", "agree", "disagree", "script_only", "model_only", "paired_by_box")}
    tot["precision_vs_model"] = round(tot["agree"] / (tot["agree"] + tot["disagree"]), 4) \
        if tot["agree"] + tot["disagree"] else None
    tot["coverage_of_model"] = round(tot["agree"] / tot["model_verified"], 4) if tot["model_verified"] else None
    for r in res:
        print(json.dumps({k: v for k, v in r.items() if k not in ("disagree_rows", "by_status")}))
    print(json.dumps({"TOTAL": tot}))
    if a.json:
        Path(a.json).write_text(json.dumps({"total": tot, "stores": res}, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
