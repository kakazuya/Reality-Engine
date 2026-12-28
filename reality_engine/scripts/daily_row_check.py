"""Compare 10 stored rows per feed with the preserved originals, decoded here and not by the loader.
Read only. Covers the feeds that missed the first evening: nse_index, cash, bse_announcements,
corporate_actions.  python -B -m reality_engine.scripts.daily_row_check --date 2026-12-23"""

import argparse
import csv
import datetime as dt
import io
import json
import sys
from contextlib import closing
from pathlib import Path

from reality_engine.db.readonly import connect_ro

from .daily_ingest import DB, HOME
from .daily_checks import canonical_id
from .daily_originals import original

ANN = ("SCRIP_CD", "ATTACHMENTNAME", "NEWSSUB", "HEADLINE", "CATEGORYNAME", "DT_TM")


def spread(items: list, size: int = 10) -> list:
    return items[:: max(1, len(items) // size)][:size]


def number(text) -> float | None:
    return None if text in ("-", "", None) else float(str(text).replace(",", ""))


def nse_index(db, files: dict, day: str) -> list[tuple]:
    source = {r[0].strip(): r[2:] for r in csv.reader(io.StringIO(files["indices"].decode("utf-8-sig")))}
    held = db.execute("SELECT * FROM mkt_nse_index_daily WHERE date=? ORDER BY index_name", (day,)).fetchall()
    return [(r[1], tuple(r[2:]), tuple(number(v.strip()) for v in source.get(r[1], []))) for r in spread(held)]


def cash(db, files: dict, day: str) -> list[tuple]:
    held = db.execute("SELECT * FROM mkt_fii_dii_cash WHERE date=?", (day,)).fetchall()
    if "moneycontrol" in files:
        from .fetch_fiidii_moneycontrol import decode_cash

        (x,) = decode_cash(files["moneycontrol"])
        keys = ("fii_purchase", "fii_sales", "fii_net", "dii_purchase", "dii_sale", "dii_net")
        flows = tuple(number(x[k]) for k in keys)
    else:
        by = {x["category"]: x for x in json.loads(files["cash"])}
        flows = tuple(number(by[c][k]) for c in ("FII/FPI", "DII") for k in ("buyValue", "sellValue", "netValue"))
    return [(r[0], tuple(r[1:7]), flows) for r in held]


def bse_announcements(db, files: dict, day: str) -> list[tuple]:
    source = {
        canonical_id(x["NEWSID"]): x
        for line in files["bse_ann"].split(b"\n")
        if line.strip()
        for x in json.loads(line).get("Table", [])  # the round marker holds none
    }
    following = str(dt.date.fromisoformat(day) + dt.timedelta(days=1))
    held = db.execute(
        f"SELECT NEWSID,{','.join(ANN)} FROM ann WHERE DT_TM>=? AND DT_TM<? ORDER BY NEWSID", (day, following)
    ).fetchall()
    return [(r[0], tuple(r[1:]), tuple(source.get(canonical_id(r[0]), {}).get(k) for k in ANN)) for r in spread(held)]


def corporate_actions(db, files: dict, day: str) -> list[tuple]:
    source = {
        (x["isin"], x["subject"].strip()): (x["symbol"], x["comp"], x.get("series"), number(x.get("faceVal")))
        for name in ("corp_eq", "corp_sme")
        for x in json.loads(files[name])
    }
    held = db.execute(
        "SELECT isin,subject,symbol,company_name,series,face_value FROM corporate_actions WHERE ex_date=? "
        "ORDER BY isin,subject",
        (day,),
    ).fetchall()
    return [(r[:2], tuple(r[2:]), source.get((r[0], r[1]))) for r in spread(held)]


CHECKS = {f.__name__: f for f in (nse_index, cash, bse_announcements, corporate_actions)}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--date", required=True)
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--home", type=Path, default=HOME)
    opts = parser.parse_args(argv)
    bad = 0
    for feed, check in CHECKS.items():
        try:
            receipt = json.loads((opts.home / "receipts" / feed / f"{opts.date}.json").read_bytes())
        except OSError:
            print(f"{feed}: NO RECEIPT")
            bad += 1
            continue
        files = {name: original(opts.home, sha) for name, sha in receipt["hashes"].items()}
        target = opts.db.parent / "bse_announcements.db" if feed == "bse_announcements" else opts.db
        with closing(connect_ro(str(target))) as db:
            rows = check(db, files, opts.date)
        wrong = [(key, held, filed) for key, held, filed in rows if held != filed]
        bad += len(wrong) + (not rows and any(receipt["loaded"]))
        print(f"{feed}: {len(rows) - len(wrong)} of {len(rows)} sampled rows match; loaded {receipt['loaded']}")
        for item in wrong[:3]:
            print("  differs:", item)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
