"""Daily feed: the day's structured results filings (NSE 'Integrated Filing - Financials') into results_xbrl.db (T-266).

    python -B -m reality_engine.scripts.daily_results
    python -B -m reality_engine.scripts.daily_results --undo <receipt.json>

The discipline of the daily ingest, with one difference: the number of files is not fixed (none, or hundreds on a
peak day), so it keeps its own receipts instead of a `daily_ingest` source. One run:
  1. reads the exchange's own list for the days since the last complete run, less `OVERLAP_DAYS`, so late and revised
     filings of earlier days are picked up (a revision is a new file name);
  2. downloads each listed XBRL file that `filings` does not hold, preserves every byte and confirms it on Drive;
  3. parses, and adds `filings`, `facts` and `filings_isin` rows in one transaction, read back before commit.
A file that is refused, unreadable or not yet confirmed on Drive is not added; the receipt names it, the run fails and
the next run asks again. A filing whose filed ISIN names another issuer than its trading symbol is added, held with
`same_issuer=0` and named under `flagged`: refusing it would stop the release table for every company. Rows already
held are never changed.
"""

import argparse
import datetime as dt
import hashlib
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
from contextlib import closing
from pathlib import Path
from urllib.parse import urlparse

from reality_engine import config as cfg
from reality_engine.db.readonly import connect_ro
from reality_engine.scripts import daily_originals as originals
from reality_engine.scripts import parse_nse_results_xbrl as xbrl
from reality_engine.scripts import resolve_results_isin as isins
from reality_engine.scripts.daily_guard import NO_WINDOW, atomic, lock

HOME = Path(os.environ.get("REALITY_DAILY_RESULTS_HOME", r"D:\RealityEngine\controller\daily_results"))
DB = cfg.DATA_DIR / "results_xbrl.db"
EQ_DB = cfg.DATA_DIR / "equity_intelligence.db"
REMOTE = os.environ.get("REALITY_DAILY_REMOTE", originals.DEFAULT_REMOTE)
FIRST_FROM = dt.date(2026, 12, 16)  # the last hand run was 23 December 01:11
OVERLAP_DAYS = 7
PAGE_SIZE = 500
NSE = "https://www.nseindia.in/"
LIST = (NSE + "api/integrated-filing-results?index={index}&type=Integrated%20Filing-%20Financials"
        "&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}&page={page}&size=" + str(PAGE_SIZE))
XBRL_HOSTS = {"nsearchives.nseindia.com", "nsearchives.nseindia.in"}
XML_NAME = re.compile(r"[A-Za-z0-9_\-.]+\.xml")


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def window_start(home: Path) -> dt.date:
    done = [dt.date.fromisoformat(r["to"]) for p in (home / "receipts").glob("*.json")
            if (r := json.loads(p.read_bytes()))["complete"] and not r.get("undone")]
    return max(done) - dt.timedelta(days=OVERLAP_DAYS) if done else FIRST_FROM


def folded(entry: dict) -> dict:
    """An entry with letter case removed: the two boards spell the same company name and revision month differently."""
    return {key: str(value).casefold() for key, value in entry.items()}


def listed(exchange, home: Path, start: dt.date, end: dt.date) -> tuple[dict, list[str]]:
    """{file name: list entry} over both boards, and the hashes of the preserved list pages."""
    found: dict = {}
    pages: list[str] = []
    for index in ("equities", "sme"):
        page, total = 1, None
        seen = set()
        while total is None or (page - 1) * PAGE_SIZE < total:
            body = exchange.request(LIST.format(index=index, a=start, b=end, page=page), NSE)
            pages.append(originals.preserve(home, body))
            answer = json.loads(body)
            require(isinstance(answer, dict) and isinstance(answer.get("data"), list), "list: unexpected reply")
            count = int(answer["totalCount"])
            require(count >= 0 and total in (None, count), "list: changing count")
            total = count
            require(len(answer["data"]) == min(PAGE_SIZE, total - (page - 1) * PAGE_SIZE),
                    "list: incomplete page")
            require(total == 0 or bool(answer["data"]), "list: a page inside the count is empty")
            for entry in answer["data"]:
                url = str(entry.get("xbrl") or "")
                if not url.endswith(".xml"):
                    continue
                name = url.rsplit("/", 1)[1]
                require(urlparse(url).hostname in XBRL_HOSTS and bool(XML_NAME.fullmatch(name)), "list: odd file link")
                require(name not in seen, "list: repeated file on one board")
                seen.add(name)
                require(name not in found or folded(found[name]) == folded(entry), "list: conflicting file metadata")
                found.setdefault(name, entry)
            page += 1
    return found, pages


def confirm(home: Path, hashes: list[str], remote: str, run=subprocess.run) -> set[str]:
    """Upload the originals in one copy and one listing; return the hashes Drive holds with the same digest."""
    queued = {p.name for p in originals.queue(home, remote)}
    wanted = sorted(set(hashes) & queued)
    held = set(hashes) - queued
    if not wanted or not remote:
        return held
    with tempfile.TemporaryDirectory(dir=home) as folder:
        names = Path(folder) / "names.txt"
        names.write_text("\n".join(wanted) + "\n", encoding="ascii")

        def rclone(*args: str) -> bytes:
            done = run(["rclone", *args, "--files-from", str(names)], capture_output=True, check=False,
                       timeout=1800, creationflags=NO_WINDOW)
            require(done.returncode == 0, f"rclone exit {done.returncode}")
            return done.stdout

        rclone("copy", str(home / "objects"), remote, "--immutable", "--checksum")
        answer = json.loads(rclone("lsjson", remote, "--hash", "--hash-type", "MD5", "--files-only"))
    md5 = {item["Name"]: item.get("Hashes", {}).get("md5") for item in answer}
    for sha in wanted:
        if md5.get(sha) == hashlib.md5(originals.original(home, sha)).hexdigest():
            atomic(home / "confirmed" / sha, {"path": f"{remote}/{sha}", "md5": md5[sha]})
            held.add(sha)
    return held


def isin_maps(eq_db: Path) -> tuple[dict, dict, set]:
    with closing(connect_ro(str(eq_db))) as main:
        return (isins.windows(main, "NSE"), isins.windows(main, "BSE"),
                {r[0] for r in main.execute("SELECT isin FROM security_master")})


def append(db_path: Path, parsed: list[tuple], maps: tuple, prepare=None) -> list[str]:
    """One transaction: the filings not held yet, their facts and trading ISINs, read back before commit."""
    added = []
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True, timeout=120)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        if "suspect" not in {r[1] for r in db.execute("PRAGMA table_info(facts)")}:
            db.execute("ALTER TABLE facts ADD COLUMN suspect INTEGER DEFAULT 0")
        if "isin_at_date" not in {r[1] for r in db.execute("PRAGMA table_info(filings_isin)")}:
            db.execute("ALTER TABLE filings_isin ADD COLUMN isin_at_date TEXT")
        nse, bse, known = maps
        current = isins.current_isins((isin, start, end) for history in (nse, bse)
                                      for windows in history.values() for start, end, isin in windows)
        for row, facts in parsed:
            name = row[0]
            if db.execute("SELECT 1 FROM filings WHERE file=?", (name,)).fetchone():
                continue
            db.execute("INSERT INTO filings VALUES (" + ",".join("?" * len(row)) + ")", row)
            db.executemany("INSERT INTO facts (file,concept,context,period_start,period_end,instant,value,unit,decimals,suspect) VALUES (?,?,?,?,?,?,?,?,?,?)", [(name, *f) for f in facts])
            resolved = isins.resolve_row(*maps, name, row[3], row[4], row[5], row[12], row[17])
            at_date = resolved[2]
            latest = current.get(at_date[:7], at_date) if at_date else None
            db.execute(isins.INSERT, (*resolved[:2], latest, *resolved[3:], at_date))
            count = db.execute("SELECT COUNT(*) FROM facts WHERE file=?", (name,)).fetchone()[0]
            require(count == len(facts) == row[20], "readback mismatch")
            added.append(name)
        if prepare and added:
            prepare(added)
    return added


def held_files(db_path: Path, names) -> set[str]:
    with closing(connect_ro(str(db_path))) as db:
        return {n for n in names if db.execute("SELECT 1 FROM filings WHERE file=?", (n,)).fetchone()}


def ingest(db_path: Path, eq_db: Path, home: Path, exchange, today: dt.date, remote: str = REMOTE,
           upload=confirm) -> dict:
    """One run; the receipt is returned and written to `home/receipts`."""
    start = window_start(home)
    entries, pages = listed(exchange, home, start, today)
    have = held_files(db_path, entries)
    bodies, errors = {}, {}
    for name in sorted(set(entries) - have):
        try:
            body = exchange.request(entries[name]["xbrl"], NSE)
            bodies[name] = (originals.preserve(home, body), body)
        except PermissionError:
            raise
        except Exception as exc:  # noqa: BLE001 - one bad file must not stop the others
            errors[name] = f"{type(exc).__name__}: {str(exc)[:80]}"
    drive = upload(home, pages + [sha for sha, _ in bodies.values()], remote)
    maps = isin_maps(eq_db) if bodies else None
    parsed, flagged = [], {}
    for name, (sha, body) in bodies.items():
        if sha not in drive:
            errors[name] = "original not confirmed on Drive"
            continue
        row, facts = xbrl.filing_row(name, xbrl.integrated_meta(entries[name]), io.BytesIO(body), strict=True)
        if row[21] != "ok":
            errors[name] = row[21]
            continue
        resolved = isins.resolve_row(*maps, name, row[3], row[4], row[5], row[12], row[17])
        if resolved[4] == 0:
            flagged[name] = "filed and trading issuers disagree"  # held with same_issuer=0, as the hand loader does
        parsed.append((row, facts))
    path = home / "receipts" / f"{dt.datetime.now():%Y%m%d-%H%M%S-%f}.json"
    receipt = {
        "at": dt.datetime.now().isoformat(timespec="seconds"), "from": str(start), "to": str(today),
        "database": str(db_path.resolve()), "listed": len(entries), "held_before": len(have),
        "originals": {name: sha for name, (sha, _) in bodies.items()}, "list_pages": pages,
    }

    def prepare(names):
        # Persist the exact undo set under the writer transaction before SQLite can commit.
        atomic(path, receipt | {"added": names, "complete": False, "pending": True})

    added = append(db_path, parsed, maps, prepare) if parsed else []
    missing = sorted(set(entries) - held_files(db_path, entries))
    receipt.update(added=added, flagged={n: flagged[n] for n in added if n in flagged}, missing={n: errors.get(n, "not added") for n in missing},
                   complete=not missing and set(pages) <= drive)
    atomic(path, receipt)
    return receipt


def undo(db_path: Path, receipt_path: Path) -> int:
    """Take out exactly the files one run added. The originals stay."""
    receipt_path = receipt_path.resolve()
    receipt = json.loads(receipt_path.read_bytes())
    require(receipt.get("database") == str(db_path.resolve()), "undo: different or unknown database")
    require(not receipt.get("undone"), "undo: already undone")
    for other in receipt_path.parent.glob("*.json"):
        if other.name > receipt_path.name and not json.loads(other.read_bytes()).get("undone"):
            raise ValueError("undo: undo later runs first")
    if receipt.get("pending"):
        held = held_files(db_path, receipt["added"])
        require(not held or held == set(receipt["added"]), "undo: partial pending batch")
        receipt["added"] = sorted(held)
    # Invalidate freshness before deletion. A power cut may require a replay, never a false success.
    atomic(receipt_path, receipt | {"undone": True, "complete": False})
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True, timeout=120)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        for table in ("facts", "filings_isin", "filings"):
            db.executemany(f"DELETE FROM {table} WHERE file=?", [(n,) for n in receipt["added"]])
    return len(receipt["added"])


def data_through(home: Path = HOME) -> str | None:
    """The day of the newest complete run: every filing the exchange listed up to that run is held."""
    done = [r["to"] for p in (home / "receipts").glob("*.json")
            if (r := json.loads(p.read_bytes()))["complete"] and not r.get("undone")]
    return max(done, default=None)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=DB)
    parser.add_argument("--eq-db", type=Path, default=EQ_DB)
    parser.add_argument("--home", type=Path, default=HOME)
    parser.add_argument("--undo", type=Path, help="receipt of the run to take out")
    args = parser.parse_args(argv)
    args.home.mkdir(parents=True, exist_ok=True)
    with lock(args.home / "run.lock"):
        if args.undo:
            require(args.undo.resolve().parent == (args.home / "receipts").resolve(), "undo: foreign receipt")
            print(json.dumps({"removed": undo(args.db, args.undo)}))
            return 0
        now = dt.datetime.now()
        receipt = ingest(args.db, args.eq_db, args.home, originals.Exchange(args.home, now.date(), now), now.date())
    print(json.dumps({"from": receipt["from"], "to": receipt["to"], "listed": receipt["listed"],
                      "added": len(receipt["added"]), "missing": len(receipt["missing"]),
                      "complete": receipt["complete"]}))
    return 0 if receipt["complete"] else 1


if __name__ == "__main__":
    sys.exit(main())
