"""One receipt for a checked set of files and an exact, committed day. Never update market rows."""

import datetime as dt
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from reality_engine.db.readonly import connect_ro

from . import daily_checks as checks
from .board_meeting_isin import BoardMeetingIsinResolver
from .daily_checks import SOURCES, TABLES, Day, Files, Row, Table, require
from .daily_guard import atomic, step
from .daily_originals import digest, original, preserve, published_top

Fetch = Callable[[str, Day], bytes]
Checkpoint = Callable[[str], None]


def _day_query(table: Table, day: Day) -> tuple[str, tuple[str, ...]]:
    day_text = str(day)
    if table.date_filter:
        following = str(Day.fromisoformat(day_text) + dt.timedelta(days=1))
        return f"FROM {table.name} WHERE {table.date_filter}" + table.where, (day_text, following)
    return f"FROM {table.name} WHERE {table.date_sql}=?" + table.where, (day_text,)


def rows(db: sqlite3.Connection, table: Table, day: Day) -> list[Row]:
    sql, args = _day_query(table, day)
    return sorted(db.execute(f"SELECT {table.select()} {sql}", args).fetchall())


def fingerprint(groups: list[list[Row]]) -> str:
    return digest(json.dumps(groups, allow_nan=False, separators=(",", ":")).encode())


def read_files(home: Path, feed: str, hashes: dict) -> Files:
    expected = set(SOURCES[feed])
    require(set(hashes) == expected or (feed == "cash" and set(hashes) == {"moneycontrol"}), "source list")
    return {name: original(home, sha) for name, sha in hashes.items()}


def verified(db: sqlite3.Connection, home: Path, feed: str, day: Day) -> bool:
    return verification_issue(db, home, feed, day, count_missing=False) is None


def verification_issue(
    db: sqlite3.Connection, home: Path, feed: str, day: Day, *, count_missing: bool = True
) -> str | None:
    """Keep receipt, source and store failures distinct. None is the only pass."""
    issue = "receipt unreadable"
    try:
        try:
            receipt = json.loads((home / "receipts" / feed / f"{day}.json").read_bytes())
        except FileNotFoundError:
            if not count_missing:
                return "receipt missing"
            issue = "receipt missing, store unreadable"
            count = 0
            for table in TABLES[feed]:
                sql, args = _day_query(table, day)
                count += db.execute(f"SELECT count(*) {sql}", args).fetchone()[0]
            return f"receipt missing, {count} {'row' if count == 1 else 'rows'} held"
        if (receipt["feed"], receipt["session"], receipt["checks"]) != (feed, str(day), "passed"):
            return "receipt mismatch"
        if feed == "nse_tri" and receipt.get("conflicts"):
            return "TRI receipt records conflicts"
        issue = "original missing or invalid"
        read_files(home, feed, receipt["hashes"])
        issue = "store unreadable"
        held = [rows(db, t, day) for t in TABLES[feed]]
        issue = "stored rows disagree with receipt"
        if (
            receipt["expected"] == receipt["loaded"] == list(map(len, held))
            and all(batch or table.empty_ok for table, batch in zip(TABLES[feed], held, strict=True))
            and all(
                not table.canonical or len({table.key(r) for r in batch}) == len(batch)
                for table, batch in zip(TABLES[feed], held, strict=True)
            )
            and fingerprint(held) == receipt["rows_sha256"]
        ):
            return None
    except (OSError, KeyError, TypeError, ValueError, sqlite3.Error):
        # A timed-out or locked read is "not verified" (behind), never a crash:
        # audit() and look() must survive a cold, unindexed scan.
        return issue
    return issue


def fetch_files(home: Path, feed: str, day: Day, fetch: Fetch, checkpoint: Checkpoint) -> dict[str, str]:
    hashes = {}

    def get(key: str) -> str:
        step("fetch " + key, 155 if key == "delivery" else 80)  # delivery: page, form and up to two redirects
        data = fetch(key, day)
        checkpoint("fetched")
        sha = preserve(home, data)
        checkpoint("preserved")
        return sha

    for key in SOURCES[feed]:
        hashes[key] = get(key)
    if feed == "cash":
        # NSE publishes the latest session only. A malformed answer must never select the fallback.
        items = json.loads(original(home, hashes["cash"]))
        require(len(items) == 2 and {r["category"] for r in items} == {"DII", "FII/FPI"}, "cash categories")
        (latest,) = {dt.datetime.strptime(x["date"], "%d-%b-%Y").date() for x in items}
        if latest > day:
            hashes = {"moneycontrol": get("moneycontrol")}
    return hashes


def extend(db: sqlite3.Connection, prices: list[Row], day: Day, prior: Day, at: str) -> list[Row]:
    """The preceding exchange session is mandatory, including across weekends."""
    previous, tri = TABLES["bse_benchmarks"]
    inputs = {r[1]: r for r in rows(db, previous, prior)}
    bases = {r[0]: r for r in rows(db, tri, prior)}
    held = {r[0]: r for r in rows(db, tri, day)}
    out = []
    for price in prices:
        code = price[1]
        _, name = checks.BSE[code]
        base = bases[name]
        last = inputs[code]
        require(
            base[5] == "derived" and base[3] == last[6] == price[7] and last[10] is not None and last[10] >= 0,
            "missing or inconsistent prior inputs",
        )
        if name not in held:
            require(
                not db.execute(
                    "SELECT 1 FROM index_tri WHERE index_name=? AND date>? LIMIT 1", (name, str(day))
                ).fetchone(),
                "later TRI exists",
            )
        value = (
            checks.positive(base[2])
            * (price[6] / checks.positive(base[3]))
            * (1 + 0.8 * last[10] / 100 / 365 * (day - prior).days)
        )
        stamp = held[name][6] if name in held else at
        out.append(
            (name, str(day), checks.positive(value), price[6], "bseindia.com price + div_yield", "derived", stamp)
        )
    return out


def bse_symbol_map(main: sqlite3.Connection) -> dict[str, str]:
    symbols: dict[str, str] = {}
    for query in (
        "SELECT bse_code, nse_symbol FROM security_master WHERE bse_code IS NOT NULL",
        "SELECT bse_code, nse_symbol FROM master_companies WHERE bse_code IS NOT NULL",
    ):
        try:
            found = main.execute(query).fetchall()
        except sqlite3.Error:
            found = []
        for code, symbol in found:
            if code is not None and symbol:
                symbols.setdefault(str(code), symbol)
    return symbols


def parse(
    db: sqlite3.Connection,
    feed: str,
    files: Files,
    day: Day,
    prior: Day,
    at: str,
    symbols: dict[str, str] | None = None,
    ann: dict | None = None,
    odd: list | None = None,
) -> list[list[Row]]:
    match feed:
        case "nse_full":
            return [checks.nse(files, day)]
        case "bse_equity":
            return list(checks.bse(files, day, odd))
        case "nse_index":
            return [checks.indices(files["indices"], day)]
        case "nse_tri":
            stamps = {(r[0], r[1]): r[6] for r in rows(db, TABLES["nse_tri"][0], day)}
            return [checks.nse_tri(files["nse_tri"], day, at, stamps)]
        case "bse_benchmarks":
            prices = checks.benchmarks(files, day)
            return [prices, extend(db, prices, day, prior, at)]
        case "cash":
            nifty = db.execute(
                "SELECT * FROM mkt_nse_index_daily WHERE date=? AND index_name='Nifty 50'", (str(day),)
            ).fetchone()
            return [checks.cash(files, day, nifty)]
        case "participant_volume":
            return [checks.volume(files["volume"], day)]
        case "nse_deals":
            return [
                checks.nse_deals(files["nse_bulk"], day, "BULK"),
                checks.nse_deals(files["nse_block"], day, "BLOCK"),
            ]
        case "bse_deals":
            return [
                checks.bse_deals(files["bse_bulk"], day, "BULK"),
                checks.bse_deals(files["bse_block"], day, "BLOCK"),
            ]
        case "nse_pit":
            return [
                checks.pit_filings(files["nse_pit_eq"], day, "equities"),
                checks.pit_filings(files["nse_pit_sme"], day, "sme"),
            ]
        case "bse_announcements":
            read = (ann or {}).get("read")
            if not isinstance(read, checks.AnnouncementRead):
                read = checks.announcement_read(files["bse_ann"], day, symbols or {})
            return [read.rows]
        case "corporate_actions":
            merged = checks.corporate_actions(files["corp_eq"], day, False) + checks.corporate_actions(
                files["corp_sme"], day, True
            )
            require(len(set(merged)) == len(merged), "duplicate corporate action")
            return [merged]
        case "results_calendar":
            # Each segment reply is validated on its own (list shape, fields, window
            # dates) inside results_calendar(); an empty segment is normal.  Only the
            # joined list being empty on a session fails: both segments answered for
            # the window yet together intimated nothing that day.
            resolver = BoardMeetingIsinResolver(db)
            merged = checks.results_calendar(files["bm_eq"], day, "equities", resolver) + checks.results_calendar(
                files["bm_sme"], day, "sme", resolver
            )
            require(len({(r[2], r[3], r[4], r[0]) for r in merged}) == len(merged), "duplicate board meeting")
            require(bool(merged), "no board meeting intimation for session")
            return [merged]
        case "price_bands":
            return [checks.price_bands(files["bands"], day)]
        case "participant_oi":
            return [checks.participant_oi(files["oi"], day)]
        case _:
            raise ValueError(feed)


#: Tables whose exchange file is published in stages: a stored row absent from a later copy is no conflict.
STAGED_TABLES = ("mkt_nse_index_daily",)
#: A name held by any session this many days back is expected again.
ROSTER_DAYS = 15
#: Number of recent sessions checked and backfilled each evening by `nse_tri`.
NSE_TRI_WINDOW = 10


def nse_tri_sessions(db: sqlite3.Connection, day: Day, limit: int = NSE_TRI_WINDOW) -> list[str]:
    """Up to `limit` most recent exchange sessions ending at `day` (from Nifty 50 index rows)."""
    day_text = str(day)
    has_idx = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='mkt_nse_index_daily'"
    ).fetchone()
    found: set[str] = {day_text}
    if has_idx:
        for (d,) in db.execute(
            "SELECT DISTINCT date FROM mkt_nse_index_daily "
            "WHERE index_name='Nifty 50' AND date<=? ORDER BY date DESC LIMIT ?",
            (day_text, limit),
        ):
            found.add(str(d))
    return sorted(found)[-limit:]


def nse_tri_missing_window(db: sqlite3.Connection, day: Day, limit: int = NSE_TRI_WINDOW) -> list[str]:
    """Sorted `date:index_name` labels absent from `index_tri` across the recent session window."""
    sessions = nse_tri_sessions(db, day, limit)
    if not sessions:
        return []
    marks = ",".join("?" * len(sessions))
    name_marks = ",".join("?" * len(checks.NSE_TRI))
    held = {
        (str(d), str(n))
        for d, n in db.execute(
            f"SELECT date, index_name FROM index_tri WHERE method='official' "
            f"AND date IN ({marks}) AND index_name IN ({name_marks})",
            (*sessions, *checks.NSE_TRI),
        )
    }
    return sorted(f"{d}:{n}" for d in sessions for n in checks.NSE_TRI if (d, n) not in held)


def covering_tri_original(db_path: Path, home: Path, day: Day, latest: Day) -> bytes | None:
    """Use a verified later original only if it covers the earlier day's entire check window."""
    feed = "nse_tri"
    try:
        with closing(connect_ro(str(db_path))) as db:
            if open_items(home, feed, latest) or not verified(db, home, feed, latest):
                return None
            receipt = read_json(home / "receipts" / feed / f"{latest}.json")
            if not isinstance(receipt, dict) or receipt.get("complete") is not True:
                return None
            body = read_files(home, feed, receipt["hashes"])[feed]
            values = checks.nse_tri_map(body)
            if all((name, d) in values for d in nse_tri_sessions(db, day) for name in checks.NSE_TRI):
                return body
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
        pass  # Optional reuse failed. Fetch the earlier session normally.
    return None


def _plan_nse_tri_window(
    db: sqlite3.Connection, home: Path, body: bytes, day: Day, at: str, limit: int = NSE_TRI_WINDOW
) -> tuple[list[Row], list[str]]:
    """Backfill additions and missing labels for earlier sessions inside the 10-session window.

    Raises on any conflict against a held value (never overwrites). Returns (rows_to_insert, missing_labels)
    for sessions strictly before `day`; `day` itself is validated and inserted by `plan()`.
    """
    day_text = str(day)
    earlier = [d for d in nse_tri_sessions(db, day, limit) if d < day_text]
    if not earlier:
        return [], []
    values = checks.nse_tri_map(body)
    marks = ",".join("?" * len(earlier))
    name_marks = ",".join("?" * len(checks.NSE_TRI))
    held = {
        (str(r[0]), str(r[1])): r
        for r in db.execute(
            f"SELECT index_name, date, tri, price, source, method, fetched_at FROM index_tri "
            f"WHERE date IN ({marks}) AND index_name IN ({name_marks})",
            (*earlier, *checks.NSE_TRI),
        )
    }
    additions, conflicts, missing = [], [], []
    for d in earlier:
        for name in checks.NSE_TRI:
            key = (name, d)
            incoming_tri = values.get(key)
            existing = held.get(key)
            if existing is not None:
                if incoming_tri is not None:
                    incoming_row = (name, d, incoming_tri, None, "niftyindices.com", "official", existing[6])
                    if incoming_row != existing:
                        conflicts.append({"table": "index_tri", "held": existing, "incoming": incoming_row})
            elif incoming_tri is not None:
                additions.append((name, d, incoming_tri, None, "niftyindices.com", "official", at))
            else:
                missing.append(f"{d}:{name}")
    if conflicts:
        file_conflicts(home, "nse_tri", day, conflicts)
        raise ValueError(f"{len(conflicts)} conflicts")
    return sorted(additions), sorted(missing)


def missing_index_names(db: sqlite3.Connection, held: list[Row], day: Day) -> list[str]:
    """Index names earlier sessions held that this session does not hold yet."""
    earlier = db.execute(
        "SELECT DISTINCT index_name FROM mkt_nse_index_daily WHERE date>=? AND date<?",
        (str(day - dt.timedelta(days=ROSTER_DAYS)), str(day)),
    )
    return sorted({name for (name,) in earlier} - {row[1] for row in held})


def mark_open(home: Path, feed: str, day: Day, reason: str) -> None:
    """A durable note that a feed-day still has to be read; only a later complete read removes it."""
    atomic(home / "open" / feed / f"{day}.json", {"reason": reason})


def listing(folder: Path) -> list[Path]:
    """Files under feed folders; unlike glob, an unreadable folder raises."""
    try:
        feeds = sorted(folder.iterdir())
    except FileNotFoundError:
        return []
    return [path for feed in feeds for path in sorted(feed.iterdir()) if path.suffix == ".json"]


def read_json(path: Path) -> object:
    """The file's content, None when there is no file; any other failure raises."""
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return None


def open_items(home: Path, feed: str, day: Day | str) -> dict:
    """Why a feed-day is not complete, from its receipt and open mark; empty when neither says so."""
    item = {}
    try:
        receipt = read_json(home / "receipts" / feed / f"{day}.json")
        mark = read_json(home / "open" / feed / f"{day}.json")
        if mark is not None:
            item["reason"] = mark["reason"]
        if receipt is not None:
            if receipt.get("missing_names"):
                item["missing_names"] = receipt["missing_names"]
            elif receipt.get("complete") is False:
                held = receipt.get("held")
                published = receipt.get("published")
                more = type(held) is int and type(published) is int and held > published
                reason = receipt.get("reason")
                item["reason"] = (
                    reason
                    if isinstance(reason, str) and reason
                    else "more ids held than published"
                    if more
                    else "list not read whole"
                )
                if "seen" in receipt:
                    item["seen"], item["published"] = receipt["seen"], receipt["published"]
                if "held" in receipt:
                    item["held"] = receipt["held"]
    except (OSError, ValueError, AttributeError, KeyError, TypeError):
        return {"reason": "receipt unreadable"}
    return item


def open_conflicts(home: Path) -> dict[str, int]:
    """Filed conflicts nobody has reviewed, as feed/day -> rows. Review: rename to <day>.reviewed.json."""
    out = {}
    for path in listing(home / "conflicts"):
        if ".reviewed" in path.name:
            continue
        try:
            out[f"{path.parent.name}/{path.stem}"] = len(json.loads(path.read_bytes()))
        except (OSError, ValueError, TypeError):
            out[f"{path.parent.name}/{path.stem}"] = 1
    return out


def file_conflicts(home: Path, feed: str, day: Day, conflicts: list[dict]) -> None:
    """Append what is new; earlier evidence is never replaced."""
    folder = home / "conflicts" / feed
    reviewed = [row for path in sorted(folder.glob(f"{day}.reviewed*.json")) for row in json.loads(path.read_bytes())]
    current = read_json(folder / f"{day}.json") or []
    new = []
    for item in json.loads(json.dumps(conflicts)):
        if item not in reviewed and item not in current and item not in new:
            new.append(item)
    if new:
        atomic(folder / f"{day}.json", current + new)


def usable_for_cash(db: sqlite3.Connection, home: Path, day: Day) -> bool:
    """The index day is stored and checked, with Nifty 50 and every core name, whether or not complete."""
    if not verified(db, home, "nse_index", day):
        return False
    held = {row[1] for row in rows(db, TABLES["nse_index"][0], day)}
    return "Nifty 50" in held and checks.CORE_INDICES <= held


#: Disclosure feeds keep arriving after the 20:00 fetch (rows stamped 21:00-23:59
#: on the session day).  Their previous session is re-fetched on the next evening
#: and only new keys are added (see `ingest(..., refresh=True)`).
REFRESH_FEEDS = ("bse_announcements", "nse_pit", "results_calendar")


def history_pairs(feed: str, files: Files, day: Day, groups: list[list[Row]]) -> list[tuple[str, str, str]]:
    """(exchange, symbol, ISIN) traded on `day`, for extending symbol_isin_history.

    NSE pairs come from the CM file's ISIN column (the full report has none),
    restricted to symbols in the day's printed panel.  BSE pairs come from the
    equity rows themselves, which carry both scrip code and ISIN.
    """
    if feed == "nse_full":
        keys = {(r[1], r[2]) for r in groups[0]}
        return [("NSE", symbol, isin) for symbol, isin in checks.nse_cm_pairs(files["cm"], day, keys)]
    if feed == "bse_equity":
        return [("BSE", str(r[1]), r[2]) for r in groups[0] if r[2]]
    return []


def extend_history(
    db: sqlite3.Connection, pairs: list[tuple[str, str, str]], day: Day, skipped: list | None = None
) -> int:
    """Add-only extension of symbol_isin_history for one session.  Inserts only.

    One new one-day run row per (exchange, symbol, ISIN) not already covered on
    `day`; rows are never updated or deleted and a re-run inserts nothing.  (The
    full rebuild in build_security_master collapses these runs again; the daily
    runner itself never drops or rewrites the table.)  Stores without the table
    are skipped: readers fall back to the newest mapping.  One symbol names one
    ISIN on a day, as in every row held so far: pairs come share series first, a
    second ISIN of that symbol and day is skipped and named in `skipped`.
    """
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='symbol_isin_history'"
    ).fetchone():
        return 0
    text = str(day)
    added = 0
    for exchange, symbol, isin in dict.fromkeys(pairs):
        clash = db.execute(
            "SELECT isin FROM symbol_isin_history WHERE exchange=? AND symbol=? "
            "AND first_date<=? AND last_date>=? AND isin<>? LIMIT 1",
            (exchange, symbol, text, text, isin),
        ).fetchone()
        if clash is not None:
            if skipped is not None:
                skipped.append([exchange, symbol, isin, clash[0]])
            continue
        covered = db.execute(
            "SELECT 1 FROM symbol_isin_history WHERE exchange=? AND symbol=? AND isin=? "
            "AND first_date<=? AND last_date>=? LIMIT 1",
            (exchange, symbol, isin, text, text),
        ).fetchone()
        if covered is None:
            db.execute(
                "INSERT INTO symbol_isin_history(exchange,symbol,isin,first_date,last_date,n_days) "
                "VALUES (?,?,?,?,?,?)",
                (exchange, symbol, isin, text, text, 1),
            )
            added += 1
    return added


def _only_derived_differs(held_row: Row, incoming_row: Row, table: Table | tuple[int, ...]) -> bool:
    """True when two rows for one exchange id differ only in our own derived columns."""
    if incoming_row is None or len(held_row) != len(incoming_row):
        return False
    if isinstance(table, Table):
        derived = set(table.derived_columns(held_row)) | set(table.derived_columns(incoming_row))
    else:
        derived = set(table)
    return all(i in derived or a == b for i, (a, b) in enumerate(zip(held_row, incoming_row, strict=True)))


def plan(
    db: sqlite3.Connection,
    home: Path,
    feed: str,
    day: Day,
    groups: list[list[Row]],
    refresh: bool = False,
    complete: bool = True,
    held_back: frozenset = frozenset(),
    missing_ok: bool = False,
) -> tuple[list[list[Row]], list[list[Row]], int, list[dict]]:
    """(additions, expected held groups, derived_differs count, filed conflicts).

    A stored row is recognised by its exchange id (the table key).  On a normal
    ingest any difference from a held row is a conflict and aborts the batch.
    On a refresh re-fetch of a disclosure session (rows may have been stored
    earlier by the old loader): a difference in only our derived columns is
    counted as derived_differs — never a conflict, never rewritten — while a
    difference in a filed column stays a reported conflict for that row, and
    new ids are still added.  A held row the incoming list does not hold is no
    conflict when the file is published in stages or was not read whole.
    Expected groups are the held rows as stored plus the new ids.
    """
    additions, expected, conflicts = [], [], []
    derived_differs = 0
    for table, batch in zip(TABLES[feed], groups, strict=True):
        incoming = {table.key(r): r for r in batch}
        require(
            (len(incoming) == len(batch) > 0 or (table.empty_ok and not batch))
            and all(str(r[table.date_column]).startswith(str(day)) for r in batch),
            "duplicate, empty or wrong date",
        )
        held = rows(db, table, day)
        have = set()
        for row in held:
            key = table.key(row)
            have.add(key)
            if key[0] in held_back:
                continue
            new = incoming.get(key)
            filed = (key[0], *row[1:]) if table.canonical else row
            if new == filed or (
                new is None and (table.name in STAGED_TABLES or not complete or missing_ok)
            ):
                continue
            if refresh and _only_derived_differs(filed, new, table):
                derived_differs += 1
            else:
                conflicts.append({"table": table.name, "held": row, "incoming": new})
        additions.append(sorted(incoming[k] for k in incoming.keys() - have))
        expected.append(sorted([*held, *additions[-1]]))
    if conflicts:
        file_conflicts(home, feed, day, conflicts)
        if not refresh or feed == "nse_tri":
            raise ValueError(f"{len(conflicts)} conflicts")
    return additions, expected, derived_differs, conflicts


def ingest(
    db_path: Path,
    home: Path,
    feed: str,
    day: Day,
    prior: Day,
    fetch: Fetch,
    checkpoint: Checkpoint = lambda _: None,
    main_db: Path | None = None,
    refresh: bool = False,
    late: bool = False,
    today: Day | None = None,
) -> int:
    """Append one session.  With refresh=True (disclosure feeds, see REFRESH_FEEDS, and an
    nse_index day with missing_names)
    the session is re-fetched even when a receipt exists, so rows published after the
    previous fetch are added; held rows are never rewritten.  A held row differing
    only in our derived columns is counted as derived_differs in the receipt; a
    filed-column difference is reported per row in conflicts/<feed>/<day>.json and
    counted in the receipt, while new ids are still added.  The receipt is
    rewritten for the enlarged day.  A closed bse_announcements day may complete by
    count against held ids when page 1 was stable (proof "count"); today is that run's date."""
    step("check " + feed)
    if refresh:
        mark_open(home, feed, day, "late read not finished")
    if not refresh:
        with closing(connect_ro(str(db_path))) as reader:
            if verified(reader, home, feed, day):
                return 0
    stage = home / "prepared" / feed / f"{day}.json"
    prepared = None
    if not refresh:
        try:
            prepared = json.loads(stage.read_bytes())
            hashes = prepared["hashes"]
            files = read_files(home, feed, hashes)
        except (OSError, ValueError, TypeError, KeyError):
            prepared = None
    if prepared is None:
        hashes = fetch_files(home, feed, day, fetch, checkpoint)
        files = read_files(home, feed, hashes)
        prepared = {"hashes": hashes, "at": dt.datetime.now().isoformat(timespec="seconds")}
    symbols = None
    if feed == "bse_announcements":
        with closing(connect_ro(str(main_db or db_path))) as main:
            symbols = bse_symbol_map(main)
    prior_receipt = home / "receipts" / feed / f"{prior}.json"
    prior_count = None
    if feed == "price_bands" and prior_receipt.exists():
        try:
            prior_doc = json.loads(prior_receipt.read_bytes())
            earlier = prior_doc.get("hashes")
            loaded = prior_doc.get("loaded")
            prior_count = loaded[0] if isinstance(loaded, list) and loaded and type(loaded[0]) is int else None
        except (OSError, ValueError, TypeError):
            earlier = None
        require(hashes != earlier, "same file as prior session")
    ann_read = None
    ann_prior = None
    step("validate and append " + feed, 45)
    with closing(sqlite3.connect(db_path.resolve().as_uri() + "?mode=rw", uri=True, timeout=5)) as db, db:
        db.execute("PRAGMA synchronous=FULL")
        db.execute("BEGIN IMMEDIATE")
        ann_options: dict | None = None
        if feed == "bse_announcements":
            previous = read_json(home / "receipts" / feed / f"{day}.json")
            ann_prior = previous.get("page1") if isinstance(previous, dict) else None
            # A read that failed left no receipt, but the count it saw still binds every proof.
            ann_prior = ann_prior if isinstance(ann_prior, dict) else {}
            told = ann_prior.get("max_total")
            ann_prior["max_total"] = max(told if type(told) is int else 0, published_top(home, day))
            ann_read = checks.announcement_read(files["bse_ann"], day, symbols or {})
            ann_options = {"read": ann_read}
        odd: list = []
        groups = parse(db, feed, files, day, prior, prepared["at"], symbols, ann_options, odd)
        if feed == "price_bands" and prior_count:
            # The bands file carries no stated count, and a cut exactly at a line
            # end parses cleanly.  The listed universe is stable day to day, so
            # more than 5% fewer rows than the prior session marks the file short:
            # the original stays preserved, nothing is stored, no receipt.
            if len(groups[0]) * 20 < prior_count * 19:
                atomic(
                    home / "short" / feed / f"{day}.json",
                    {
                        "feed": feed,
                        "session": str(day),
                        "rows": len(groups[0]),
                        "prior_session": str(prior),
                        "prior_rows": prior_count,
                        "reason": "short",
                    },
                )
                raise ValueError("short price band file")
        complete, divergent, seen, published, proof_used = True, [], 0, 0, None
        if feed == "bse_announcements":
            # Completeness is decided once after the write from the stored ids read back below.
            complete = False
            divergent, seen, published = ann_read.divergent, ann_read.seen, ann_read.published
        if divergent:  # filed first: the other ids are stored, these are held until reviewed
            file_conflicts(home, feed, day, divergent)
        held_back = frozenset(item["held"][0] for item in divergent)
        additions, expected, derived_differs, conflicts = plan(
            db, home, feed, day, groups, refresh, complete, held_back,
            missing_ok=feed == "bse_announcements",
        )
        tri_window_add, tri_window_missing = [], []
        if feed == "nse_tri":
            tri_window_add, tri_window_missing = _plan_nse_tri_window(
                db, home, files["nse_tri"], day, prepared["at"]
            )
        skipped: list = []
        checkpoint("checked")
        atomic(stage, prepared)
        checkpoint("prepared")
        for table, batch in zip(TABLES[feed], additions, strict=True):
            if batch:
                target = f"{table.name} ({','.join(table.columns)})" if table.columns else table.name
                db.executemany(f"INSERT INTO {target} VALUES ({','.join('?' * len(batch[0]))})", batch)
                checkpoint("inserted")
        if tri_window_add:
            db.executemany("INSERT INTO index_tri VALUES (?,?,?,?,?,?,?)", tri_window_add)
            checkpoint("inserted")
        if feed in ("nse_full", "bse_equity"):
            extend_history(db, history_pairs(feed, files, day, groups), day, skipped)
        held = [rows(db, t, day) for t in TABLES[feed]]
        require(held == [sorted(g) for g in expected], "readback mismatch")
        stored_count = None
        if feed == "bse_announcements":
            table = TABLES[feed][0]
            stored_ids = {table.key(row)[0] for row in held[0]}
            stored_count = len(stored_ids)
            complete, proof_used, ann_reason = checks.announcement_verdict(
                day, ann_read, stored_ids, prior_page1=ann_prior, today=today
            )
        missing = (
            missing_index_names(db, held[0], day)
            if feed == "nse_index"
            else tri_window_missing
            if feed == "nse_tri"
            else []
        )
        checkpoint("readback")
    checkpoint("committed")
    receipt: dict = {
        "feed": feed,
        "session": str(day),
        "hashes": hashes,
        "expected": list(map(len, expected)),
        "loaded": list(map(len, held)),
        "rows_sha256": fingerprint(held),
        "checks": "passed",
        "complete": complete and not missing,
    }
    if missing:
        receipt["missing_names"] = missing
    if proof_used is not None:
        receipt["proof"] = proof_used
    if feed == "bse_announcements":
        page1 = checks.announcement_summary(files["bse_ann"])
        earlier = ann_prior.get("max_total") if isinstance(ann_prior, dict) else None
        if type(earlier) is not int:
            earlier = 0
        if page1 is not None:
            page1["max_total"] = max(page1["max_total"], earlier)
            receipt["page1"] = page1
    if not complete:
        receipt["seen"], receipt["published"] = seen, published
        if feed == "bse_announcements":
            receipt["held"] = stored_count
            if ann_reason is not None:
                receipt["reason"] = ann_reason
    if late:
        receipt["late_read"] = True
    if skipped:
        receipt["symbol_second_isin_skipped"] = skipped
    if odd:
        receipt["average_price_outside_range"] = odd
    if refresh:
        receipt["derived_differs"] = derived_differs
        if conflicts or divergent:
            receipt["conflicts"] = len(conflicts) + len(divergent)
    atomic(home / "receipts" / feed / f"{day}.json", receipt)
    if receipt["complete"]:
        (home / "open" / feed / f"{day}.json").unlink(missing_ok=True)
    checkpoint("receipt")
    return sum(map(len, additions)) + len(tri_window_add)
