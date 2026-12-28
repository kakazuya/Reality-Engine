"""Market-wide BSE announcements by date -> analysis/bse_announcements.db table `ann` (2026-10-19).

The original harvest (analysis/bse_announcement_harvest.py) walks company by company and ends 2026-10-18. This fetches
ALL companies for each day in [start, end] (no scrip filter: ~870 rows on a results day, 50 per page), so the feed stays
current daily: order wins ('Award of Order / Receipt of Order', Reg. 30), concall transcripts, investor presentations,
results, board meetings, everything, each with BSE's dissemination time (DissemDT / DT_TM). Rows are keyed by NEWSID
(INSERT OR IGNORE), so re-runs and overlap with the per-company harvest are harmless. symbol = NSE symbol from
security_master when the ISIN-less row's scrip code is known.

    python -m reality_engine.scripts.fetch_bse_announcements_daily [--start 2026-10-10] [--end 2026-10-19]
"""

import argparse
import datetime as dt
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "analysis"))
from bse_announcement_harvest import COLS, URL, H, session

OUT = ROOT / "analysis/bse_announcements.db"
MAIN = ROOT / "reality_engine/data/equity_intelligence.db"


def day_rows(client, day: dt.date) -> list[dict]:
    """No caller receives a partial day, even when the server returns HTTP 200 and {}."""
    stamp = day.strftime("%Y%m%d")
    total = None
    seen = set()
    rows = []
    page = 1
    while True:
        response = client.get(URL.format(p=page, f=stamp, c="", t=stamp), headers=H, timeout=30)
        if response.status_code != 200:
            raise RuntimeError(f"{day} page {page} HTTP {response.status_code}")
        payload = response.json()
        (count,) = payload["Table1"]
        reported = int(count["ROWCNT"])
        if total is None:
            total = reported
        batch = payload["Table"]
        if reported != total or not isinstance(batch, list) or len(batch) != min(50, total - len(rows)):
            raise ValueError(f"{day} inconsistent page {page}")
        for item in batch:
            key = str(item["NEWSID"] or "").strip()
            if not key or key in seen or not item["SCRIP_CD"] or item["DT_TM"][:10] != str(day):
                raise ValueError(f"{day} invalid announcement on page {page}")
            seen.add(key)
            rows.append(item)
        if len(rows) == total:
            return rows
        page += 1
        time.sleep(1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--start", default=(dt.date.today() - dt.timedelta(days=7)).isoformat())
    ap.add_argument("--end", default=dt.date.today().isoformat())
    a = ap.parse_args()
    db = sqlite3.connect(OUT, timeout=120)
    sym = {}
    try:
        m = sqlite3.connect(f"file:{MAIN}?mode=ro", uri=True)
        for code, s in m.execute("SELECT bse_code, nse_symbol FROM security_master WHERE bse_code IS NOT NULL"):
            sym[str(code)] = s
        for code, s in m.execute("SELECT bse_code, nse_symbol FROM master_companies WHERE bse_code IS NOT NULL"):
            sym.setdefault(str(code), s)
    except sqlite3.Error:
        pass
    s = session()
    d = dt.date.fromisoformat(a.start)
    end = dt.date.fromisoformat(a.end)
    total_new = 0
    while d <= end:
        batch = day_rows(s, d)
        before = db.total_changes
        with db:
            db.executemany(
                f"INSERT OR IGNORE INTO ann({','.join(COLS)},symbol) VALUES({','.join('?' * (len(COLS) + 1))})",
                [tuple(x.get(c) for c in COLS) + (sym.get(str(x.get("SCRIP_CD"))),) for x in batch],
            )
        new, rows_day = db.total_changes - before, len(batch)
        print(f"{d} rows {rows_day} new {new}", flush=True)
        total_new += new
        d += dt.timedelta(days=1)
    print(f"done: {total_new} new announcements; feed max", db.execute("SELECT MAX(DT_TM) FROM ann").fetchone()[0])


if __name__ == "__main__":
    main()
