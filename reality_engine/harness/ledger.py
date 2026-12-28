"""The only writable database: the append-only test ledger.

Step 5: one ``freeze`` record before the first development run fixes the plan
hashes, the development file, the code commit and the earlier-row list. Every
development row, the one correction and the one final run per card carry that
freeze id, read here and never passed in. The database itself refuses a second
row for the same (freeze, card, split, variant).
"""
import hashlib
import json
import math
from datetime import datetime, timezone
from pathlib import Path
import re
import subprocess
from uuid import uuid4

from .data import file_sha256
from .inference import derive, months_between
from .splits import DEV, FINAL_TEST, FIT, SPLIT_LABELS, TUNE

ROOT = Path(__file__).resolve().parents[2]
LEDGER = Path(__file__).resolve().parents[1] / "data/backtests/ledger.duckdb"
PLAN_HASHES = ROOT / "tasks/backtests/PLAN_HASHES.json"
INPUTS = ROOT / "tasks/backtests/STEP5_INPUTS.json"
SHARED_CARD = "SHARED"
DEV_SPLITS = (FIT, TUNE, DEV)
_SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
BOOK_STOPS = ("absolute", "relative_b5")
_STOP_RE = re.compile(r"^BOOK_STOP_BASIS = (\S+)\s*$", re.M)


def family_of(plan_hashes_path=PLAN_HASHES):
    """1 unless the plan index names another registered family."""
    return int(json.loads(Path(plan_hashes_path).read_text(encoding="utf-8")).get("family", 1))


def family_cards(plan_hashes_path=PLAN_HASHES):
    from .step5 import FAMILIES
    return FAMILIES[family_of(plan_hashes_path)]


def book_stop(plan_hashes_path):
    """The one named book-stop setting of the second family's protocol; OPEN refuses."""
    index = Path(plan_hashes_path)
    entry = next(e for e in json.loads(index.read_text(encoding="utf-8"))["plans"]
                 if e["card"] == SHARED_CARD)
    found = _STOP_RE.findall((index.parent / entry["file"]).read_text(encoding="utf-8"))
    if len(found) != 1 or found[0] not in BOOK_STOPS:
        raise ValueError(f"BOOK_STOP_BASIS in {entry['file']} is {found}; it must be one of "
                         f"{BOOK_STOPS} before a freeze")
    return found[0]


def plan_file_sha256(path):
    """SHA-256 of a plan with CRLF read as LF, so every checkout agrees."""
    return hashlib.sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def reviewed_plan(card_id, *, plan_hashes_path=PLAN_HASHES):
    """The reviewed hash of ``card_id``'s plan; refuses unreviewed or edited plans."""
    index = Path(plan_hashes_path)
    entries = [e for e in json.loads(index.read_text(encoding="utf-8"))["plans"]
               if e.get("card") == card_id]
    if len(entries) != 1:
        raise ValueError(f"{card_id}: need exactly one entry in {index.name}, found {len(entries)}")
    entry = entries[0]
    sha = entry.get("sha256")
    if not isinstance(sha, str) or not _SHA256_RE.fullmatch(sha):
        raise ValueError(f"{card_id} sha256 in {index.name} is not a SHA-256")
    if not (entry.get("reviewer") and entry.get("date")):
        raise ValueError(f"{card_id}: plan has no recorded reviewer and date")
    if plan_file_sha256(index.parent / entry["file"]) != sha.lower():
        raise ValueError(f"{card_id}: {entry['file']} changed after review; make a new card version")
    return sha.lower()


def code_state(root=ROOT):
    """The committed code a freeze is tied to; uncommitted code or plans refuse."""
    def git(*args):
        return subprocess.run(["git", "-C", str(root), *args], check=True,
                              capture_output=True, text=True).stdout.strip()
    # Code and plans only: unrelated data and notes may sit uncommitted beside them.
    if git("status", "--porcelain", "--", ":(glob)reality_engine/**/*.py", "tasks/backtests"):
        raise ValueError(f"Working tree is not clean: {root}")
    return git("rev-parse", "HEAD")


def _connect(ledger_path, *, read_only=False):
    import duckdb
    path = Path(ledger_path)
    if not read_only:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = duckdb.connect(str(path), read_only=read_only)
    if not read_only:
        conn.execute('''CREATE TABLE IF NOT EXISTS step5_freeze (
            one INTEGER PRIMARY KEY CHECK (one = 1), freeze_id VARCHAR, record JSON,
            frozen_at TIMESTAMPTZ)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS step5_rows (
            freeze_id VARCHAR, card_id VARCHAR, split VARCHAR, variant_id VARCHAR,
            details JSON, written_at TIMESTAMPTZ,
            PRIMARY KEY (freeze_id, card_id, split, variant_id))''')
        conn.execute('''CREATE TABLE IF NOT EXISTS step5_correction (
            freeze_id VARCHAR PRIMARY KEY, results JSON, written_at TIMESTAMPTZ)''')
        conn.execute('''CREATE TABLE IF NOT EXISTS step5_seals (
            card_id VARCHAR PRIMARY KEY, freeze_id VARCHAR, seal_id VARCHAR, variant_id VARCHAR,
            settings JSON, reserved_at TIMESTAMPTZ, opened_at TIMESTAMPTZ, written_at TIMESTAMPTZ)''')
    return conn


def _read(ledger_path, sql, params=()):
    if not Path(ledger_path).exists():
        return []
    with _connect(ledger_path, read_only=True) as conn:
        tables = {r[0] for r in conn.execute("SHOW TABLES").fetchall()}
        if "step5_freeze" not in tables:
            return []
        return conn.execute(sql, list(params)).fetchall()


def _current(plan_hashes_path, inputs_path, october_path):
    from .multiple import STEP5_ROWS, october_list, step5_list
    extra = {}
    if family_of(plan_hashes_path) == 2:
        extra["book_stop"] = book_stop(plan_hashes_path)
        step5_list(STEP5_ROWS)
        extra["step5_rows_sha256"] = plan_file_sha256(STEP5_ROWS)
    inputs = json.loads(Path(inputs_path).read_text(encoding="utf-8"))
    october_list(october_path)
    return {"plans": {card: reviewed_plan(card, plan_hashes_path=plan_hashes_path)
                      for card in (SHARED_CARD, *family_cards(plan_hashes_path))},
            "development_sha256": file_sha256(ROOT / inputs["development"]["path"]),
            "inputs_sha256": plan_file_sha256(inputs_path),
            "plan_hashes_sha256": plan_file_sha256(plan_hashes_path),
            "code_commit": code_state(),
            "october_sha256": plan_file_sha256(october_path), **extra}


def freeze(*, ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES, inputs_path=INPUTS,
           october_path=None):
    """The one freeze record, written before the first development run."""
    from .multiple import OCTOBER_ROWS
    record = _current(plan_hashes_path, inputs_path, october_path or OCTOBER_ROWS)
    freeze_id = str(uuid4())
    with _connect(ledger_path) as conn:
        if conn.execute("SELECT count(*) FROM step5_freeze").fetchone()[0]:
            raise ValueError("This ledger is already frozen")
        conn.execute("INSERT INTO step5_freeze VALUES (1,?,?,?)",
                     [freeze_id, json.dumps(record), datetime.now(timezone.utc)])
    return freeze_id


def verify_freeze(*, ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES, inputs_path=INPUTS,
                  october_path=None):
    """The freeze record, after checking that nothing it fixed has changed."""
    from .multiple import OCTOBER_ROWS
    found = _read(ledger_path, "SELECT freeze_id, record FROM step5_freeze")
    if not found:
        raise ValueError("No freeze record: run freeze before the first development run")
    freeze_id, record = found[0][0], json.loads(found[0][1])
    now = _current(plan_hashes_path, inputs_path, october_path or OCTOBER_ROWS)
    for key in sorted(set(now) | set(record)):
        if now.get(key) != record.get(key):
            raise ValueError(f"{key} differs from the frozen one")
    return {"freeze_id": freeze_id, **record}


def split_rows(card_id, split, *, ledger_path=LEDGER):
    """``{variant_id: row}`` of one split's grid (empty if not written)."""
    found = _read(ledger_path, "SELECT variant_id, details FROM step5_rows WHERE card_id=? AND split=?",
                  (card_id, split))
    return {vid: json.loads(details) for vid, details in found}


def incomplete_cards(*, ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES):
    """Freezable card families still missing a development grid."""
    CARD_IDS = family_cards(plan_hashes_path)
    done = {CARD_IDS[card] for card in CARD_IDS
            if all(split_rows(card, split, ledger_path=ledger_path) for split in DEV_SPLITS)}
    return sorted(set(CARD_IDS.values()) - done)


def _finite(value):
    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, dict):
        return all(map(_finite, value.values()))
    if isinstance(value, (list, tuple)):
        return all(map(_finite, value))
    return True


_ROW_KEYS = ("variant_id", "params", "n_events", "exit_status", "monthly", "state", "t_stat", "p",
             "months", "live_months", "mean_monthly_excess", "mean_monthly_excess_second",
             "mean_net_excess", "median_net_excess", "mean_net_excess_second",
             "mean_net_excess_lower_circuit", "locked_exit_days", "per_year", "regimes",
             "non_overlapping")
_DEV_KEYS = ("placebo_p", "placebo_mean", "placebo_observed", "placebo_unmatched",
             "placebo_short", "gates", "book")


def _split_months(card_id, settings, split, data_end=None):
    from .step5 import dev_period, periods
    if split == DEV:
        spec = dev_period(card_id)
    else:
        data_end = (data_end or datetime(2026, 12, 31).date()) if split == FINAL_TEST \
            else datetime(2025, 12, 31).date()
        spec = {s.name: s for s in periods(card_id, data_end, horizon=settings.get("horizon"))}[split]
    return months_between(spec.start, spec.end)


def check_row(card_id, split, row, data_end=None):
    """The complete schema of one row: counts, series and the figures derived from it."""
    from .step5 import variant_settings, wild_block
    if split not in SPLIT_LABELS:
        raise ValueError(f"Unknown split label {split!r}; use one of {SPLIT_LABELS}")
    vid = row.get("variant_id")
    settings = variant_settings(card_id, vid)
    absent = [k for k in _ROW_KEYS + (_DEV_KEYS if split == DEV else ()) if k not in row]
    if absent:
        raise ValueError(f"{vid}: {split} row lacks {absent}")
    if split == DEV and not (isinstance(row["gates"], dict) and row["gates"]):
        raise ValueError(f"{vid}: gates missing")
    if row.get("params") != settings:
        raise ValueError(f"{vid}: params differ from the registered settings")
    n = row.get("n_events")
    if not isinstance(n, int) or isinstance(n, bool) or n < 0:
        raise ValueError(f"{vid}: n_events missing")
    if sum(row.get("exit_status", {}).values()) != n:
        raise ValueError(f"{vid}: exit statuses do not add up to n_events")
    monthly = row.get("monthly")
    if not isinstance(monthly, dict) or not _finite(row):
        raise ValueError(f"{vid}: missing series or non-finite value")
    months = _split_months(card_id, settings, split, data_end)
    if sorted(monthly) != months:
        raise ValueError(f"{vid}: the series must cover every month of {split}")
    if n == 0 and any(days for _, days in monthly.values()):
        raise ValueError(f"{vid}: live days without events")
    wanted = derive(split, monthly, n, wild_block(card_id, settings))
    for key, value in wanted.items():
        have = row.get(key)
        if isinstance(value, float):
            if not isinstance(have, (int, float)) or not math.isclose(have, value, rel_tol=1e-9, abs_tol=1e-12):
                raise ValueError(f"{vid}: {key} does not follow from the series")
        elif have != value:
            raise ValueError(f"{vid}: {key} does not follow from the series")
    for key in ("mean_net_excess", "median_net_excess", "mean_net_excess_second",
                "mean_net_excess_lower_circuit"):
        if n and not isinstance(row[key], (int, float)):
            raise ValueError(f"{vid}: {key} missing")


def _checked(card_id, split, rows, data_end=None):
    from .step5 import variants
    rows = list(rows)
    for row in rows:
        check_row(card_id, split, row, data_end)
    if split != FINAL_TEST and sorted(r["variant_id"] for r in rows) != sorted(v for v, _ in variants(card_id)):
        raise ValueError(f"{card_id}: a split is written as one complete grid")
    return rows


def _insert(conn, freeze_id, card_id, split, rows, coverage, stamp):
    for row in rows:
        conn.execute("INSERT INTO step5_rows VALUES (?,?,?,?,?,?)", [
            freeze_id, card_id, split, row["variant_id"],
            json.dumps({**row, "coverage": coverage}, default=str), stamp])


def _write(card_id, grids, coverage, freeze_id, ledger_path):
    """Development grids ``{split: rows}`` in one transaction."""
    import duckdb
    with _connect(ledger_path) as conn:
        conn.execute("BEGIN TRANSACTION")
        try:
            if conn.execute("SELECT count(*) FROM step5_seals WHERE card_id=?", [card_id]).fetchone()[0]:
                raise ValueError(f"{card_id}: no development write after the reservation")
            for split, rows in grids.items():
                _insert(conn, freeze_id, card_id, split, rows, coverage, datetime.now(timezone.utc))
            conn.execute("COMMIT")
        except duckdb.ConstraintException as exc:
            conn.execute("ROLLBACK")
            raise ValueError(f"{card_id}: a development grid is already written") from exc
        except Exception:
            conn.execute("ROLLBACK")
            raise


def append_grids(grids, *, card_id, coverage=None, ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES,
                 inputs_path=INPUTS, october_path=None):
    """One card's three development grids, together or not at all.

    Writing an identical completed set again does nothing; a different one is
    an error.
    """
    from .step5 import card_family
    card_family(card_id)
    frozen = verify_freeze(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path,
                           inputs_path=inputs_path, october_path=october_path)
    if sorted(grids) != sorted(DEV_SPLITS):
        raise ValueError(f"{card_id}: the development grids are {DEV_SPLITS}")
    grids = {split: _checked(card_id, split, rows) for split, rows in grids.items()}
    stored = {split: split_rows(card_id, split, ledger_path=ledger_path) for split in DEV_SPLITS}
    if any(stored.values()):
        given = {split: {r["variant_id"]: json.loads(json.dumps({**r, "coverage": coverage}, default=str))
                         for r in rows} for split, rows in grids.items()}
        if given != stored:
            raise ValueError(f"{card_id}: different development grids are already written")
        return frozen["freeze_id"]
    _write(card_id, grids, coverage, frozen["freeze_id"], ledger_path)
    return frozen["freeze_id"]


def append_variants(rows, *, card_id, split, coverage=None, seal_id=None, ledger_path=LEDGER,
                    plan_hashes_path=PLAN_HASHES, inputs_path=INPUTS, october_path=None):
    """The one final row of a card, against its opened seal."""
    if split != FINAL_TEST:
        raise ValueError(f"Only {FINAL_TEST!r} is written here; development grids go through append_grids")
    from .data import as_date
    from .step5 import card_family
    card_family(card_id)
    frozen = verify_freeze(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path,
                           inputs_path=inputs_path, october_path=october_path)
    data_end = as_date(json.loads(Path(inputs_path).read_text(encoding="utf-8"))["data_end"])
    rows = _checked(card_id, split, rows, data_end)
    stamp = datetime.now(timezone.utc)
    import duckdb
    with _connect(ledger_path) as conn:
        conn.execute("BEGIN TRANSACTION")
        try:
            seal = conn.execute("""SELECT seal_id, variant_id, opened_at, written_at
                                   FROM step5_seals WHERE card_id=?""", [card_id]).fetchone()
            if seal is None or seal_id is None or seal[0] != seal_id or seal[2] is None:
                raise ValueError(f"{card_id}: final test needs a reserved and opened seal")
            if seal[3] is not None:
                raise ValueError(f"{card_id}: the one final 2026 run is already written")
            if [r["variant_id"] for r in rows] != [seal[1]]:
                raise ValueError(f"{card_id}: only the sealed variant {seal[1]!r} may be written")
            conn.execute("UPDATE step5_seals SET written_at=? WHERE card_id=?", [stamp, card_id])
            _insert(conn, frozen["freeze_id"], card_id, split, rows, coverage, stamp)
            conn.execute("COMMIT")
        except duckdb.ConstraintException as exc:
            conn.execute("ROLLBACK")
            raise ValueError(f"{card_id}: the {split} grid is already written") from exc
        except Exception:
            conn.execute("ROLLBACK")
            raise
    return frozen["freeze_id"]


def store_correction(results, *, ledger_path=LEDGER):
    import duckdb
    with _connect(ledger_path) as conn:
        try:
            conn.execute("INSERT INTO step5_correction VALUES (?,?,?)", [
                results["freeze_id"], json.dumps(results), datetime.now(timezone.utc)])
        except duckdb.ConstraintException as exc:
            raise ValueError("The correction is already stored; it runs once") from exc


def correction(*, ledger_path=LEDGER):
    found = _read(ledger_path, "SELECT results FROM step5_correction")
    return json.loads(found[0][0]) if found else None


def reserve_final_test(card_id, *, ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES,
                       inputs_path=INPUTS, october_path=None):
    """Choose the card's one 2026 variant and record it. Needs the stored correction."""
    from .step5 import choose_primary_variant, variant_settings
    frozen = verify_freeze(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path,
                           inputs_path=inputs_path, october_path=october_path)
    if correction(ledger_path=ledger_path) is None:
        raise ValueError("No 2026 run before the correction over the whole manifest is stored")
    variant_id = choose_primary_variant(card_id, split_rows(card_id, TUNE, ledger_path=ledger_path))
    seal = {"seal_id": str(uuid4()), "card_id": card_id, "variant_id": variant_id,
            "settings": variant_settings(card_id, variant_id), "freeze_id": frozen["freeze_id"]}
    with _connect(ledger_path) as conn:
        if conn.execute("SELECT count(*) FROM step5_seals WHERE card_id=?", [card_id]).fetchone()[0]:
            raise ValueError(f"{card_id}: the one final 2026 run is already used")
        conn.execute("INSERT INTO step5_seals VALUES (?,?,?,?,?,?,NULL,NULL)", [
            card_id, seal["freeze_id"], seal["seal_id"], variant_id,
            json.dumps(seal["settings"]), datetime.now(timezone.utc)])
    return seal


def consume_reservation(card_id, seal_id, *, ledger_path=LEDGER, plan_hashes_path=PLAN_HASHES,
                        inputs_path=INPUTS, october_path=None):
    """Spend the permission to open the full file, BEFORE opening it.

    Everything sealed is compared first. A crash afterwards uses the card up;
    there is no retry.
    """
    verify_freeze(ledger_path=ledger_path, plan_hashes_path=plan_hashes_path,
                  inputs_path=inputs_path, october_path=october_path)
    inputs = json.loads(Path(inputs_path).read_text(encoding="utf-8"))
    if file_sha256(ROOT / inputs["full"]["path"]) != inputs["full"]["sha256"]:
        raise ValueError("The full file differs from the sealed one")
    with _connect(ledger_path) as conn:
        spent = conn.execute("""UPDATE step5_seals SET opened_at=? WHERE card_id=? AND seal_id=?
                                AND opened_at IS NULL RETURNING card_id""",
                             [datetime.now(timezone.utc), card_id, seal_id]).fetchall()
    if len(spent) != 1:
        raise ValueError(f"{card_id}: no unused reservation with this id; the full file stays shut")


def previous_tests(ledger_path=LEDGER):
    """All earlier tested rows of the old runners."""
    lp = Path(ledger_path)
    if not lp.exists():
        return []
    with _connect(lp, read_only=True) as conn:
        return conn.execute('SELECT run_id,p FROM variants ORDER BY run_timestamp,row_id').fetchall()


def append_run_note(run_id, note, *, ledger_path=LEDGER):
    """Append a correction annotation without rewriting any variant row."""
    import duckdb
    lp = Path(ledger_path)
    lp.parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(lp)) as conn:
        conn.execute('''CREATE TABLE IF NOT EXISTS run_notes (
            note_id VARCHAR PRIMARY KEY, run_id VARCHAR, noted_at TIMESTAMPTZ, note VARCHAR)''')
        conn.execute('INSERT INTO run_notes VALUES (?,?,?,?)',
                     [str(uuid4()), run_id, datetime.now(timezone.utc), note])


def annotate_superseded_h01_runs(corrected_run_id, *, ledger_path=LEDGER):
    """Keep defective tests in BH; append annotations, never update/delete."""
    import duckdb
    lp = Path(ledger_path)
    with duckdb.connect(str(lp), read_only=True) as conn:
        runs = [r[0] for r in conn.execute("""SELECT DISTINCT run_id FROM variants
            WHERE card_id='H01' AND json_extract_string(variant_params, '$.entry_timing') IS NULL
            ORDER BY run_id""").fetchall()]
    for run in runs:
        append_run_note(
            run,
            json.dumps({
                'status': 'superseded_by_bugfix',
                'corrected_run_id': corrected_run_id,
                'reason': 'special-weekend missing exits booked as total losses; timing sensitivity added',
            }),
            ledger_path=lp,
        )
    return runs


def append_legacy_refused(*_, **__):
    raise ValueError("The October H01/H02 runners are retired: they cannot write to the ledger")
