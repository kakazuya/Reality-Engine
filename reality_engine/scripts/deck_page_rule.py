"""Choose the presentation pages the strong reader must read.

    python -m reality_engine.scripts.deck_page_rule OUT.json CHOOSER_DIR [OCR_DIR] [--min-open 3] [--old OLD.db]

CHOOSER_DIR and OCR_DIR hold one file per deck, named <sha256>.json (deck_label_chooser read) or <sha256>.json.gz
(pages with their rows). OCR pages replace CPU pages, so run OCR on picture pages first. A picture page on which
OCR found no figure has nothing open and is not sent. A page is sent when the chooser is unsure of the metric of
--min-open or more figures. --old lets the October deck store confirm unsure figures and so send fewer pages; it is
off by default because hand grading found such rows right on value, metric and period only 22 times in 40.
OUT.json: {sha256: [page, ...]}. Measured trade-offs: docs/DECK_BULK_PLAN.md
"""

from __future__ import annotations

import argparse
import collections
import gzip
import hashlib
import json
from pathlib import Path

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts.deck_label_chooser import SURE, f1, first_period, nu, nv

MIN_OPEN = 3  # a page goes to the reader when this many figures are still open
CHECK = 0.06  # random share of the other pages also read, to keep measuring the rule


def old_pages(conn, sha):
    """{page: {digits: [(metric, period, unit)]}} of one deck."""
    out = collections.defaultdict(lambda: collections.defaultdict(list))
    for page, metric, period, raw, unit in conn.execute(
        "SELECT page_no, metric, period, raw_number, unit FROM facts WHERE sha256=? AND is_final=1", (sha,)
    ):
        out[page][nv(raw)].append((metric, period, unit))
    return out


def matched(rows, old):
    """(row, old entry or None); matched only when the number is printed once on the page in both, as measured."""
    seen = collections.Counter(nv(r["v"]) for r in rows)
    for r in rows:
        n = nv(r["v"])
        o = old.get(n, [])
        yield r, o[0] if len(n) > 1 and seen[n] == 1 and len(o) == 1 else None


def open_figures(rows, old):
    """Figures whose metric the chooser is unsure of and the old store does not confirm."""
    return sum(r["sure_metric"] < SURE and not (o and f1(o[0] or "", r["metric"]) >= 0.5) for r, o in matched(rows, old))


def fill(rows, old):
    """Labels to load for a page that is not sent to the reader.

    Where the two disagree the old store was right more often for: an unsure metric, any period, an unsure unit.
    `from_old` names the labels taken from the old store; such rows stay unverified. Hand grading of 9 changed rows
    showed no gain, so the command does not call this.
    """
    out = []
    for r, o in matched(rows, old):
        r = {**r, "from_old": []}
        if o:
            metric, per, unit = o
            if r["sure_metric"] < SURE and metric and f1(metric, r["metric"]) < 0.5:
                r["metric"] = metric
                r["from_old"].append("metric")
            if first_period(per) and first_period(per) != first_period(r["per"]):
                r["per"] = per
                r["from_old"].append("per")
            if r["sure_unit"] < SURE and nu(unit) and nu(unit) != nu(r["unit"]):
                r["unit"] = unit
                r["from_old"].append("unit")
        out.append(r)
    return out


def checked(sha, page, share=CHECK):
    """Fixed pseudo-random sample of pages."""
    return int(hashlib.sha256(f"{sha}:{page}".encode()).hexdigest()[:8], 16) < share * 2**32


def load_pages(path):
    """{page: rows} from either chooser file form."""
    b = path.read_bytes()
    d = json.loads(gzip.decompress(b) if path.suffix == ".gz" else b)
    if "rows" in d:
        out = collections.defaultdict(list)
        for r in d["rows"]:
            out[r["p"]].append(r)
        return out
    return {q["page"]: q["rows"] for q in d["pages"] if "rows" in q}


def plan(chooser_dir, ocr_dir=None, min_open=MIN_OPEN, check=CHECK, conn=None):
    out = {}
    for path in sorted(Path(chooser_dir).glob("*.json*")):
        sha = path.name.split(".")[0]
        pages = dict(load_pages(path))
        if ocr_dir and (extra := Path(ocr_dir) / path.name).exists():
            pages.update({p: r for p, r in load_pages(extra).items() if r})
        old = old_pages(conn, sha) if conn else {}
        out[sha] = [p for p, rows in sorted(pages.items()) if rows and (open_figures(rows, old.get(p, {})) >= min_open or checked(sha, p, check))]
    return out


def main(argv=None):
    a = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    a.add_argument("out")
    a.add_argument("chooser_dir")
    a.add_argument("ocr_dir", nargs="?")
    a.add_argument("--min-open", type=int, default=MIN_OPEN)
    a.add_argument("--old", help="deck_figures.db; its labels confirm unsure figures")
    args = a.parse_args(argv)
    out = plan(args.chooser_dir, args.ocr_dir, args.min_open, conn=connect_ro(args.old) if args.old else None)
    Path(args.out).write_text(json.dumps(out), encoding="utf-8")
    print(f"{len(out)} decks, {sum(map(len, out.values()))} pages for the reader")


if __name__ == "__main__":
    main()
