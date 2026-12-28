"""Shared board of the command structure: who owns which area, what is reported, what waits for a decision.

One owner per area, so two threads never do the same work. See docs/COMMAND_STRUCTURE.md. Any thread may read it.
  show [--all]                                    open areas and open questions
  claim AREA --by NAME --under opus|neon GOAL     take an area; refused while another thread holds it
  note  AREA --by NAME TEXT                       progress in one line
  stuck AREA --by NAME TEXT                       two honest attempts failed; the commander hands it to Astra
  done  AREA --by NAME TEXT                       result and where it is
  ask   --by NAME --to opus|neon TEXT             a decision outside the asker's scope
  answer N --by opus|neon TEXT
"""
from __future__ import annotations

import argparse
import datetime
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from reality_engine.scripts.role_router import ledger  # noqa: E402  same locked, replaced-in-one-step JSON file

BOARD = Path("D:/RealityEngine/controller/command/board.json")
COMMANDERS = ("opus", "neon")


def act(board: dict, do: str, *, by: str, text: str, area: str = "", under: str = "", now: str = "") -> str:
    now = now or datetime.datetime.now().strftime("%m-%d %H:%M")
    line = f"{now} {by}: {text}"
    if do == "ask":
        n = f"?{1 + sum(k.startswith('?') for k in board)}"
        board[n] = {"by": by, "to": under, "status": "open", "log": [line]}
        return n
    if do == "answer":
        if area not in board or not area.startswith("?"):
            raise ValueError(f"no question {area}")
        if by not in COMMANDERS:
            raise ValueError("only a commander answers")
    if do == "claim":
        held = board.get(area)
        if held and held["status"] != "done" and held["by"] != by:
            raise ValueError(f"{area} is held by {held['by']} under {held['to']}")
        board[area] = {"by": by, "to": under, "status": "open", "log": (held or {}).get("log", []) + [line]}
        return area
    if area not in board:
        raise ValueError(f"nobody has claimed {area}")
    row = board[area]
    if do != "answer" and by not in (row["by"], *COMMANDERS):
        raise ValueError(f"{area} belongs to {row['by']}")
    row["status"] = {"note": "open", "stuck": "stuck", "done": "done", "answer": "done"}[do]
    row["log"].append(line)
    return area


def show(board: dict, everything: bool = False) -> str:
    out = []
    for key, row in sorted(board.items(), key=lambda x: (x[1]["to"], x[0])):
        if everything or row["status"] != "done":
            log = row["log"] if everything else row["log"][:1] + row["log"][1:][-1:]
            out += [f"[{row['status']}] {key} | {row['by']} -> {row['to']}", *("    " + x for x in log)]
    return "\n".join(out) or "nothing open"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--board", type=Path, default=BOARD)
    sub = p.add_subparsers(dest="do", required=True)
    sub.add_parser("show").add_argument("--all", action="store_true")
    for do in ("claim", "note", "stuck", "done", "ask", "answer"):
        s = sub.add_parser(do)
        if do != "ask":
            s.add_argument("area")
        s.add_argument("--by", required=True)
        if do in ("claim", "ask"):
            s.add_argument("--under" if do == "claim" else "--to", dest="under", choices=COMMANDERS, required=True)
        s.add_argument("text")
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # notes carry the rupee sign; a Windows console page would crash on it
    if a.do == "show":
        with ledger(a.board, write=False) as board:
            print(show(board, a.all))
        return 0
    try:
        with ledger(a.board, write=True) as board:
            print(act(board, a.do, by=a.by, text=a.text, area=getattr(a, "area", ""), under=getattr(a, "under", "")))
    except ValueError as error:
        print(f"refused: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
