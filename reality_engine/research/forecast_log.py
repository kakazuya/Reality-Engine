"""Sealed forecast log (T-266): the seal files hold every row and rebuild the log. See docs/FORECAST_LOG.md."""
from __future__ import annotations

import csv
import hashlib
import importlib
import json
import math
import os
import re
import sqlite3
import uuid
from bisect import bisect_left, bisect_right
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path

DEFAULT_STORE = Path("D:/RealityEngine/forecasts/forecast_log.sqlite")
CALENDAR = Path(__file__).resolve().parents[1] / "data" / "exchange_calendar.json"
GENESIS = "0" * 64
IST = timezone(timedelta(hours=5, minutes=30))
HORIZONS = {"D1": 0, "D5": 4}  # sessions after the first close that follows the release
STATUSES = ("resolved", "void", "suspended", "delisted", "no_price", "no_filing")
QUARTER_ENDS = ("03-31", "06-30", "09-30", "12-31")
ROW_KEYS = ("isin", "event", "horizon", "target", "benchmark", "sector", "p_positive", "q10", "q50", "q90",
            "data_cutoff", "data_used", "replaces", "seal_by", "pool_proof")
EVENT_KEYS = ("isin", "event", "not_before", "public_by", "state", "source", "reason", "revision_of", "evidence")
OUTCOME_KEYS = ("isin", "event", "horizon", "status", "source", "reason", "revision_of", "known_at", "sessions",
                "prices", "evidence")
DATA_KEYS = ("snapshot", "snapshot_size", "snapshot_created_at", "method", "git_commit", "input_hash")
PRICE_KEYS = ("start_price", "end_price", "benchmark_start", "benchmark_end")
SCHEMA = (
    "CREATE TABLE batches (seal_no INTEGER PRIMARY KEY, batch_id TEXT NOT NULL UNIQUE, seal_bytes BLOB NOT NULL)",
    "CREATE TRIGGER no_update BEFORE UPDATE ON batches BEGIN SELECT RAISE(ABORT, 'append-only'); END",
    "CREATE TRIGGER no_delete BEFORE DELETE ON batches BEGIN SELECT RAISE(ABORT, 'append-only'); END",
)

class ForecastRefused(ValueError):
    """A forecast, event, outcome or verification rule failed."""

def _now() -> datetime:
    return datetime.now(timezone.utc)

def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()

def _canon(value) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)

def seal_name(number: int) -> str:
    return f"seal_{number}.txt"

def seal_folder(store) -> Path:
    return Path(store).parent / "seals"

def _ts(value, name: str) -> datetime:
    if isinstance(value, str) and len(value) > 10:
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise ForecastRefused(f"{name}: invalid timestamp") from exc
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ForecastRefused(f"{name}: timestamp with time and timezone required")
    return value.astimezone(timezone.utc)

def _num(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ForecastRefused(f"{name}: finite number required")
    return float(value)

def _text(value, name: str) -> str:
    if not isinstance(value, str) or not value or value != value.strip():
        raise ForecastRefused(f"{name}: required, without surrounding spaces")
    return value

def _isin_ok(isin) -> bool:
    if not isinstance(isin, str) or not re.fullmatch(r"[A-Z]{2}[A-Z0-9]{9}[0-9]", isin):
        return False
    digits = "".join(str(int(char, 36)) for char in isin)
    doubled = (int(char) * (2 if index % 2 else 1) for index, char in enumerate(reversed(digits)))
    return sum(value - 9 if value > 9 else value for value in doubled) % 10 == 0

def _fields(row, allowed: tuple[str, ...]) -> dict:
    if not isinstance(row, dict):
        raise ForecastRefused("row must be an object")
    unknown = sorted(set(row) - set(allowed))
    if unknown:
        raise ForecastRefused(f"not accepted: {', '.join(unknown)}")
    return row

def _isin_event(row: dict, horizon=False) -> tuple[str, str]:
    isin, event = row.get("isin"), row.get("event")
    if not _isin_ok(isin):
        raise ForecastRefused(f"invalid isin: {isin}")
    match = isinstance(event, str) and re.fullmatch(r"results:(\d{4})-(\d\d-\d\d)", event)
    if not match or match.group(2) not in QUARTER_ENDS:
        raise ForecastRefused("event: must be results:<quarter end date>")
    if horizon and row.get("horizon") not in HORIZONS:
        raise ForecastRefused("horizon: must be D1 or D5")
    return isin, event

def _same(history: list[dict], key: tuple) -> list[dict]:
    """Forecast and outcome rows of one (isin, event, horizon)."""
    rows = (r for r in history if r["kind"] in ("forecast", "outcome"))
    return [r for r in rows if (r["isin"], r["event"], r["horizon"]) == key]

def latest_events(records: list[dict]) -> dict:
    return {(r["isin"], r["event"]): r for r in records if r["kind"] == "event"}

def _require_automatic_event(history, isin, event) -> dict:
    """Only a reader window can authorize session selection, including during replay."""
    for r in reversed(history):
        if r["kind"] == "event" and r["source"] == "release_window" and (r["isin"], r["event"]) == (isin, event):
            return r
    raise ForecastRefused("record the event with the automatic release_window reader before its outcome")

def fits(sessions: list[str], event: dict, horizon: str) -> bool:
    """True if the sealed session closes still bracket the event's release window for this horizon."""
    closes = [_ts(value, "session") for value in sessions]
    end = len(closes) - 1 - HORIZONS[horizon]  # the first close after public_by
    return (end >= 1 and closes[0] < _ts(event["not_before"], "not_before") <= closes[1]
            and closes[end - 1] <= _ts(event["public_by"], "public_by") < closes[end])

def _check_forecast(row, made_at, history) -> dict:
    """Like the other validators: a pure function of the row, its time and earlier rows. Writing and verify use it."""
    _fields(row, ROW_KEYS)
    isin, event = _isin_event(row, horizon=True)
    horizon = row["horizon"]
    target = row.get("target")
    if target not in ("excess_return", "stock_return"):
        raise ForecastRefused("unknown forecast target")
    if any(r["target"] != target for r in history if r["kind"] == "forecast"):
        raise ForecastRefused("one target per log")
    timing = {}
    if target == "stock_return":
        deadline = _ts(row.get("seal_by"), "seal_by")
        if deadline.astimezone(IST).time() != time(15, 30) or made_at >= deadline:
            raise ForecastRefused("stock forecast must precede the seal_by close")
        from .baseline_split import POOL_DIGEST
        proof = row.get("pool_proof")
        approved = [r["sha256"] for r in history if r["kind"] == "calendar"]
        if (event != "results:2026-12-31" or not isinstance(proof, dict) or not approved
                or proof.get("calendar") != approved[-1] or proof.get("digest") != POOL_DIGEST
                or not re.fullmatch("[0-9a-f]{64}", str(proof.get("runtime")))
                or _ts(proof.get("notice"), "notice") > made_at
                or date.fromisoformat(proof["meeting"]) <= deadline.astimezone(IST).date()):
            raise ForecastRefused("invalid January pool proof or unapproved calendar")
        timing.update(seal_by=deadline.isoformat(), pool_proof=proof)
    elif row.get("pool_proof") is not None:
        raise ForecastRefused("pool proof requires a stock_return target")
    elif row.get("seal_by") is not None:
        raise ForecastRefused("seal_by requires a stock_return target")
    benchmark = _text(row.get("benchmark"), "benchmark")
    probability = _num(row.get("p_positive"), "p_positive")
    if not 0.0 < probability < 1.0:
        raise ForecastRefused("p_positive must be strictly between 0 and 1")
    quantiles = [row.get(key) for key in ("q10", "q50", "q90")]
    if any(q is not None for q in quantiles):
        quantiles = [_num(q, "q10, q50, q90 (give all three or none)") for q in quantiles]
        if quantiles != sorted(quantiles):
            raise ForecastRefused("quantiles must be ordered q10 <= q50 <= q90")
    data = row.get("data_used")
    if not isinstance(data, dict) or set(data) != set(DATA_KEYS):
        raise ForecastRefused(f"data_used: needs exactly {', '.join(DATA_KEYS)}")
    if type(data["snapshot_size"]) is not int or data["snapshot_size"] < 0:
        raise ForecastRefused("data_used.snapshot_size: non-negative integer required")
    for key in ("snapshot", "method", "git_commit", "input_hash"):
        _text(data[key], f"data_used.{key}")
    if target == "stock_return" and (data["method"] != "base-rate" or row.get("replaces") is not None
            or not re.fullmatch("[0-9a-f]{64}", data["input_hash"])):
        raise ForecastRefused("January requires a first, frozen pool forecast")
    created = _ts(data["snapshot_created_at"], "data_used.snapshot_created_at")
    cutoff = _ts(row.get("data_cutoff"), "data_cutoff")
    if not created <= cutoff <= made_at:
        raise ForecastRefused("needed: snapshot_created_at <= data_cutoff <= the time of sealing")
    known = latest_events(history).get((isin, event))
    if known and _ts(known["not_before"], "not_before") <= made_at:
        raise ForecastRefused("event already past")
    same = _same(history, (isin, event, horizon))
    if any(r["kind"] == "outcome" for r in same):
        raise ForecastRefused("outcome already recorded for this company, quarter and horizon")
    if any(r["benchmark"] != benchmark for r in same):
        raise ForecastRefused("benchmark differs from the one already logged for this company, quarter and horizon")
    previous = [r for r in same if r["method"] == data["method"]]
    replaces = row.get("replaces")
    if replaces != (previous[-1]["forecast_id"] if previous else None):
        raise ForecastRefused("one forecast per (isin, quarter, horizon, method): "
                              "a further row needs replaces=<latest forecast_id>, a first row must not have it")
    return {"kind": "forecast", "isin": isin, "event": event, "horizon": horizon, "target": target, **timing,
            "benchmark": benchmark, "sector": row.get("sector"), "method": data["method"],
            "p_positive": probability, "q10": quantiles[0], "q50": quantiles[1], "q90": quantiles[2],
            "data_cutoff": cutoff.isoformat(), "data_used": {**data, "snapshot_created_at": created.isoformat()},
            "replaces": replaces}

def _check_event(row, made_at, history) -> dict:
    _fields(row, EVENT_KEYS)
    isin, event = _isin_event(row)
    prior = latest_events(history).get((isin, event))
    if row.get("revision_of") != (prior["event_id"] if prior else None):
        raise ForecastRefused("revision_of must name the latest event row (and be absent for the first)")
    early, late = _ts(row.get("not_before"), "not_before"), _ts(row.get("public_by"), "public_by")
    if not early <= late <= made_at:
        raise ForecastRefused("needed: not_before <= public_by <= now (an event is recorded after the filing)")
    quarter = date.fromisoformat(event.split(":")[1])
    if not (quarter < early.astimezone(IST).date() and (late.astimezone(IST).date() - quarter).days <= 180):
        raise ForecastRefused("release outside days 1..180 after quarter end")
    source, evidence, state = row.get("source"), row.get("evidence"), row.get("state")
    if source == "manual":
        _text(row.get("reason"), "reason (manual entry)")
        state = "usable" if early == late else "wide"
    elif source != "release_window" or not isinstance(evidence, dict):
        raise ForecastRefused("event: comes from release_window, or is source=manual with a reason")
    if state not in ("usable", "wide", "text_only"):
        raise ForecastRefused("invalid release state")
    return {"kind": "event", "isin": isin, "event": event, "not_before": early.isoformat(),
            "public_by": late.isoformat(), "state": _text(state, "state"), "source": source,
            "reason": row.get("reason"), "revision_of": row.get("revision_of"), "evidence": evidence}

def _check_calendar(row, made_at, history) -> dict:
    """An approval of one calendar file, by its SHA-256. The latest one counts."""
    _fields(row, ("sha256",))
    if not re.fullmatch(r"[0-9a-f]{64}", str(row.get("sha256"))):
        raise ForecastRefused("calendar: sha256 required")
    return {"kind": "calendar", "sha256": row["sha256"]}

def _returns(prices) -> tuple[float, float]:
    """Signed stock return and index-relative diagnostic in percent, rounded separately."""
    if not isinstance(prices, dict) or set(prices) != set(PRICE_KEYS):
        raise ForecastRefused(f"prices: needs exactly {', '.join(PRICE_KEYS)}")
    start, end, base_start, base_end = (Decimal(repr(_num(prices[key], key))) for key in PRICE_KEYS)
    if min(start, end, base_start, base_end) <= 0:
        raise ForecastRefused("prices must be positive")
    return float(round(100 * (end / start - 1), 6)), float(round(100 * (end / start - base_end / base_start), 6))

def _check_outcome(row, made_at, history) -> dict:
    _fields(row, OUTCOME_KEYS)
    isin, event = _isin_event(row, horizon=True)
    horizon = row["horizon"]
    same = _same(history, (isin, event, horizon))
    if not any(r["kind"] == "forecast" for r in same):
        raise ForecastRefused("no forecast for this company, quarter and horizon")
    prior = [r for r in same if r["kind"] == "outcome"]
    if row.get("revision_of") != (prior[-1]["outcome_id"] if prior else None):
        raise ForecastRefused("revision_of must name the latest outcome (and be absent for the first)")
    status, source, value = row.get("status"), row.get("source"), None
    if status not in STATUSES:
        raise ForecastRefused(f"status: must be one of {', '.join(STATUSES)}")
    known, sessions = _ts(row.get("known_at"), "known_at"), row.get("sessions")
    if status == "no_filing":
        quarter = date.fromisoformat(event.split(":")[1])
        due = quarter + timedelta(days=61 if quarter.month == 3 else 46)
        if (isin, event) in latest_events(history) or sessions is not None:
            raise ForecastRefused("no_filing is for a company with no recorded event")
        if made_at.astimezone(IST).date() < due:
            raise ForecastRefused(f"too early for no_filing: from {due}")
        if known > made_at or known.astimezone(IST).date() < due:
            raise ForecastRefused("needed: day after deadline <= known_at <= now")
    else:
        released = _require_automatic_event(history, isin, event)
        if not isinstance(sessions, list) or not sessions or not fits(sessions, released, horizon):
            raise ForecastRefused("sessions do not fit the release window")
        closes = [_ts(item, "session") for item in sessions]
        if closes != sorted(set(closes)):
            raise ForecastRefused("sessions must be in order")
        if not closes[-1] <= known <= made_at:
            raise ForecastRefused(f"needed: end session close {closes[-1].isoformat()} <= known_at <= now")
        approved = [r["sha256"] for r in history if r["kind"] == "calendar"]
        if not approved or (row.get("evidence") or {}).get("calendar_sha256") != approved[-1]:
            raise ForecastRefused("calendar file is not the approved one: check it, then run init --calendar")
    if status != "resolved":
        if source != "declared" or row.get("prices") is not None:
            raise ForecastRefused("an unresolved outcome carries no prices")
    diagnostic = {}
    if status == "resolved":
        if source == "manual":
            _text(row.get("reason"), "reason (manual entry)")
        elif source != "price_file" or not isinstance(row.get("evidence"), dict):
            raise ForecastRefused("outcome: prices come from the price file, or are source=manual with a reason")
        stock, excess = _returns(row.get("prices"))
        if same[0]["target"] == "stock_return":
            value = stock
            diagnostic["diagnostic_excess_return"] = excess
        else:
            value = excess
    return {"kind": "outcome", **diagnostic, "isin": isin, "event": event, "horizon": horizon, "status": status, "source": source,
            "reason": row.get("reason"), "revision_of": row.get("revision_of"), "known_at": known.isoformat(),
            "sessions": sessions, "prices": row.get("prices"), "evidence": row.get("evidence"), "value": value}

CHECKS = {"forecast": (_check_forecast, ROW_KEYS), "event": (_check_event, EVENT_KEYS),
          "outcome": (_check_outcome, OUTCOME_KEYS), "calendar": (_check_calendar, ("sha256",))}

def _row_id(batch_id: str, index: int) -> str:
    return _sha(f"{batch_id}:{index}".encode())[:32]

def _replay(seals, failures: list[str]) -> list[dict]:
    """Seal chain, then every row again through its validator. Returns the rows with their batch data."""
    records, previous = [], GENESIS
    if not seals:
        failures.append("uninitialized log: missing calendar seal")
    last_time = None
    for expected, (number, batch_id, blob) in enumerate(seals, 1):
        try:
            data = json.loads(blob)
            intact = (number == expected == data["seal_no"] and data["batch_id"] == batch_id
                      and data["prev_seal_hash"] == previous and blob == (_canon(data) + "\n").encode())
            if not intact:
                failures.append(f"seal {expected}: chain or bytes do not agree")
                return records
            previous, made_at = _sha(blob), _ts(data["made_at"], "made_at")
            if not data["rows"] or (expected == 1 and data["rows"][0]["kind"] != "calendar"):
                raise ForecastRefused("empty batch or missing initial calendar")
            if last_time and made_at < last_time:
                raise ForecastRefused("clock moved backwards")
            last_time = made_at
            for index, stored in enumerate(data["rows"]):
                check, keys = CHECKS[stored["kind"]]
                again = check({key: stored.get(key) for key in keys}, made_at, records)
                again[f"{stored['kind']}_id"] = _row_id(batch_id, index)
                if again != stored:
                    failures.append(f"seal {number} row {index + 1}: stored values do not follow from its inputs")
                    return records
                records.append({**stored, "seal_no": number, "made_at": data["made_at"]})
        except (ForecastRefused, ValueError, KeyError, TypeError) as exc:
            failures.append(f"seal {expected}: {exc}")
            return records
    return records

def _seals(store) -> list[tuple[int, str, bytes]]:
    """All batches in one read transaction."""
    con = sqlite3.connect(Path(store).resolve().as_uri() + "?mode=ro", uri=True)
    try:
        schema = {sql for sql, in con.execute("SELECT sql FROM sqlite_master WHERE tbl_name='batches'")}
        if not set(SCHEMA) <= schema:
            raise sqlite3.DatabaseError("missing or altered batches schema or append-only triggers")
        return con.execute("SELECT seal_no, batch_id, seal_bytes FROM batches ORDER BY seal_no").fetchall()
    finally:
        con.close()

def _create(store: Path, seals=()) -> None:
    store.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a closed, committed database. A competing creator must never be overwritten.
    staging = store.with_name(f"{store.name}.{uuid.uuid4().hex}.tmp")
    try:
        _populate(staging, seals)
        os.link(staging, store)
    finally:
        staging.unlink(missing_ok=True)

def _populate(path, seals):
    con = sqlite3.connect(path, isolation_level=None)
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.execute("BEGIN IMMEDIATE")
        for statement in SCHEMA:
            con.execute(statement)
        con.executemany("INSERT INTO batches VALUES (?,?,?)", seals)
        con.execute("COMMIT")
    finally:
        con.close()

def init(store, calendar=CALENDAR) -> dict:
    """One time only: a new store whose first seal approves the calendar. Refuses if anything is already here."""
    store = Path(store)
    if store.exists() or any(seal_folder(store).glob("seal_*.txt")):
        raise ForecastRefused("init refused: a store or seal files already exist here (use rebuild)")
    seal_folder(store).mkdir(parents=True, exist_ok=True)
    return approve_calendar(store, calendar, _initial=True)

def approve_calendar(store, calendar, *, _initial=False) -> dict:
    """Seal the SHA-256 of a calendar file. Outcomes are refused with any other file."""
    row = {"sha256": load_calendar(calendar)[1]}
    return _commit(store, "calendar", f"calendar-{uuid.uuid4().hex}", [row], lambda row, *_: row, initial=_initial)

def rebuild(folder, store, outside) -> int:
    """Make a new store from seal files that agree exactly with a fresh Drive listing."""
    store, folder = Path(store), Path(folder)
    if store.exists():
        raise ForecastRefused(f"rebuild needs a new store path: {store} exists")
    local = {p.name for p in folder.glob("seal_*.txt")}
    outside = list(outside)
    listed = {name: digest for name, digest, _ in outside}
    if len(listed) != len(outside):
        raise ForecastRefused("rebuild refused: duplicate Drive receipt")
    if set(listed) - local:
        raise ForecastRefused(f"rebuild refused: the folder lacks {', '.join(sorted(set(listed) - local))}")
    if local - set(listed):
        raise ForecastRefused(f"rebuild refused: Drive lacks {', '.join(sorted(local - set(listed)))}; run copy")
    numbers = sorted(int(name[5:-4]) for name in local if name[5:-4].isdigit())
    if not numbers or numbers != list(range(1, len(local) + 1)):
        raise ForecastRefused("seal files must run from seal_1.txt without a gap")
    blobs = [(folder / seal_name(number)).read_bytes() for number in numbers]
    for number, blob in zip(numbers, blobs):
        if listed[seal_name(number)] != _sha(blob):
            raise ForecastRefused(f"rebuild refused: {seal_name(number)} differs from the Drive copy")
    if {p.name for p in seal_folder(store).glob("seal_*.txt")} - local:
        raise ForecastRefused("rebuild refused: the new store's seal folder holds other seals")
    failures: list[str] = []
    try:
        seals = [(number, json.loads(blob)["batch_id"], blob) for number, blob in zip(numbers, blobs)]
    except (ValueError, KeyError, TypeError) as exc:
        raise ForecastRefused(f"unreadable seal file: {exc}") from exc
    _replay(seals, failures)
    if failures:
        raise ForecastRefused("rebuild refused: " + failures[0])
    times = {name: _ts(when, "Drive time") for name, _, when in outside}
    for number, _, blob in seals:
        if times[seal_name(number)] < _ts(json.loads(blob)["made_at"], "made_at"):
            raise ForecastRefused("rebuild refused: Drive time earlier than creation")
    _create(store, seals)
    write_seals(store)
    return len(seals)

def write_seals(store) -> list[str]:
    """Make missing or partial seal files again from the database. Safe to repeat after any crash."""
    folder, written, different = seal_folder(store), [], []
    folder.mkdir(exist_ok=True)
    for number, _, blob in _seals(store):
        path = folder / seal_name(number)
        have = path.read_bytes() if path.is_file() else None
        if have is not None and (have == blob or not blob.startswith(have)):
            different += [] if have == blob else [path.name]
            continue
        temporary = folder / f"{path.name}.{uuid.uuid4().hex[:8]}.tmp"
        with open(temporary, "wb") as handle:
            handle.write(blob)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        written.append(path.name)
    if different:
        raise ForecastRefused(f"seal file differs from the database, not overwritten: {', '.join(different)}")
    return written

def _in_step(store, seals) -> None:
    """Refuse to write when the database and the seal folder are not at the same point."""
    files = {p.name: p for p in seal_folder(store).glob("seal_*.txt")}
    behind = []
    for number, _, blob in seals:
        path = files.pop(seal_name(number), None)
        have = path.read_bytes() if path else b""
        if have != blob:
            if not blob.startswith(have):
                raise ForecastRefused(f"not saved: {seal_name(number)} differs from the database")
            behind.append(seal_name(number))
    if files:
        raise ForecastRefused(f"not saved: the seal folder is ahead of the database ({sorted(files)[0]}); rebuild")
    elif behind:
        raise ForecastRefused(f"not saved: seal files are behind the database ({behind[0]}); run the seals step")

@contextmanager
def _locked(store, initial=False):
    """One writer at a time, from reading the history until its seal file is written."""
    if (not initial and not Path(store).is_file()) or not seal_folder(store).is_dir():
        raise ForecastRefused("not saved: store or seal folder is missing (init once, or rebuild)")
    lock = sqlite3.connect(f"{store}.lock", timeout=60, isolation_level=None)
    try:
        lock.execute("BEGIN EXCLUSIVE")
        if initial and Path(store).exists():
            raise ForecastRefused("init refused: store already exists")
        yield
    finally:
        lock.close()

def _commit(store, kind, batch_id, rows, prepare, *, initial=False) -> dict:
    """All rows or none. The same batch id with the same rows returns the first receipt."""
    _text(batch_id, "batch_id")
    if not isinstance(rows, list) or not rows:
        raise ForecastRefused("rows: non-empty list required")
    saved = False
    try:
        request = _sha(_canon([kind, rows]).encode())
        with _locked(store, initial):
            seals = [] if initial else _seals(store)
            found = next((blob for _, batch, blob in seals if batch == batch_id), None)
            if found is not None:
                data = json.loads(found)
                if data["request"] != request:
                    raise ForecastRefused(f"not saved: batch_id {batch_id} already used with other rows")
                saved = True
                write_seals(store)
                return _receipt(data, found)
            _in_step(store, seals)
            failures: list[str] = []
            history = [] if initial else _replay(seals, failures)
            if failures:
                raise ForecastRefused("not saved: the store does not verify: " + failures[0])
            if kind == "january":
                # The request hash above covers the inputs. An idempotent retry never
                # creates a second seal or re-fits against a later calendar.
                rows, made_at = _january_rows(rows[0])
                kind = "forecast"
            else:
                if kind == "forecast" and any(isinstance(r, dict) and r.get("target") == "stock_return" for r in rows):
                    raise ForecastRefused("January stock rows must be computed by log_january")
                made_at = _ts(_now(), "clock")
            added = []
            for index, row in enumerate(rows):
                record = CHECKS[kind][0](prepare(row, made_at, history), made_at, history)
                record[f"{kind}_id"] = _row_id(batch_id, index)
                history.append(record)
                added.append(record)
            if seals and made_at < _ts(json.loads(seals[-1][2])["made_at"], "made_at"):
                raise ForecastRefused("clock moved backwards")
            data = {"seal_no": len(seals) + 1, "batch_id": batch_id, "request": request, "rows": added,
                    "prev_seal_hash": _sha(seals[-1][2]) if seals else GENESIS, "made_at": made_at.isoformat()}
            blob = (_canon(data) + "\n").encode()
            if initial:
                _create(Path(store), [(1, batch_id, blob)])
            else:
                con = sqlite3.connect(store, timeout=60, isolation_level=None)
                try:
                    con.execute("INSERT INTO batches VALUES (?,?,?)", (data["seal_no"], batch_id, blob))
                finally:
                    con.close()
            saved = True
            write_seals(store)
            return _receipt(data, blob)
    except ForecastRefused:
        raise
    except (sqlite3.Error, OSError, TypeError, ValueError) as exc:
        state = "saved, copy pending" if saved else "not saved"
        raise ForecastRefused(f"{state}: {exc}; run the same command again") from exc

def _receipt(data, blob) -> dict:
    return {"batch_id": data["batch_id"], "seal_no": data["seal_no"], "seal_name": seal_name(data["seal_no"]),
            "seal_hash": _sha(blob), "records": data["rows"]}

def log_batch(store, batch_id, rows, *, known_isins) -> dict:
    """Legacy excess returns only. Stock rows are created inside the January writer."""
    def prepare(row, made_at, history):
        isin = _fields(row, ROW_KEYS).get("isin")
        if not (known_isins(isin) if callable(known_isins) else isin in known_isins):
            raise ForecastRefused(f"unknown isin: {isin}")
        return row

    return _commit(store, "forecast", batch_id, rows, prepare)

def log_january(store, batch_id, inputs) -> dict:
    """The caller supplies turnover and provenance only. Derive both horizons under the log lock."""
    keys = ("turnover", "benchmark", "snapshot", "snapshot_created_at", "snapshot_size", "git_commit")
    if set(_fields(inputs, keys)) != set(keys) or not isinstance(inputs["turnover"], dict):
        raise ForecastRefused("January requires turnover, benchmark and snapshot provenance")
    if any(not isinstance(days, dict) for days in inputs["turnover"].values()):
        raise ForecastRefused("turnover requires session values per ISIN")
    return _commit(store, "january", batch_id, [inputs], lambda row, *_: row)


def _january_rows(inputs):
    from . import first_release as fr, january_pool as jp
    from reality_engine.scripts import results_calendar as rc

    jp.check_live_method()
    start = _ts(_now(), "clock").astimezone(IST)
    if (start.year, start.month) != (2027, 1):
        raise ForecastRefused("outside January 2027")
    # Read the current table before building so any replacement, including
    # a release against another linked ISIN, invalidates this whole attempt.
    table = fr.load_table(fresh_at=start.replace(tzinfo=None))
    calendar, summary = rc.build_calendar()
    cutoff = _ts(_now(), "clock")
    forecasts, skipped = jp.prepare(
        calendar, summary, inputs["turnover"], jp.DEVELOPMENT, now=cutoff,
        benchmark=inputs["benchmark"], snapshot=inputs["snapshot"],
        snapshot_created=_ts(inputs["snapshot_created_at"], "snapshot_created_at"),
        snapshot_size=inputs["snapshot_size"], revision=inputs["git_commit"])
    if not forecasts:
        raise ForecastRefused(f"no eligible January forecasts after release and calendar checks ({len(skipped)} skipped)")
    made = _ts(_now(), "clock")
    if not table or fr.load_table(fresh_at=made.astimezone(IST).replace(tzinfo=None)) is not table:
        raise ForecastRefused("release evidence missing or changed during preparation")
    for isin in {r["isin"] for r in forecasts}:
        evidence = table.get((isin, date.fromisoformat(jp.PERIOD)))
        if not evidence:
            raise ForecastRefused(f"no current release coverage for {isin}")
        if evidence.get("public_by") or evidence.get("state") != "none":
            raise ForecastRefused(f"release already recorded for {isin}")
    return forecasts, made


def record_events(store, batch_id, rows) -> dict:
    """Release windows read from first_release.release_window; source=manual rows carry their own."""
    table = None

    def prepare(row, made_at, history):
        nonlocal table
        _fields(row, ("isin", "event", "source", "reason", "revision_of", "not_before", "public_by"))
        if row.get("source") == "manual":
            return {**row, "evidence": None}
        if {"not_before", "public_by", "source"} & set(row):
            raise ForecastRefused("release times are never typed: omit them, or use source=manual")
        isin, event = _isin_event(row)
        try:
            resolver = importlib.import_module("reality_engine.research.first_release")
        except ImportError as exc:
            raise ForecastRefused("not saved: January first_release reader and freshness module required") from exc
        if table is None:
            # January freshness compares against naive local session deadlines.
            table = resolver.load_table(fresh_at=made_at.astimezone(IST).replace(tzinfo=None))
        found = resolver.release_window(isin, event.split(":")[1], as_of=made_at, table=table)
        times = ("not_before", "public_by", "state")
        if not found or not all(found.get(key) for key in times):
            raise ForecastRefused(f"no release window for {isin} {event}")
        rest = {key: value for key, value in found.items() if key not in times}
        return {**row, **{key: found[key] for key in times}, "source": "release_window",
                "evidence": json.loads(json.dumps(rest, default=str))}

    return _commit(store, "event", batch_id, rows, prepare)

def load_calendar(path=CALENDAR) -> tuple[list[datetime], str]:
    """Normal session closes (15:30 IST). The evening Diwali session is left out. Every weekday must be listed."""
    raw = Path(path).read_bytes()
    data = json.loads(raw)
    days = sorted(date.fromisoformat(d) for d in data["sessions"])
    known = {*data["sessions"], *data.get("holidays", {})}
    for offset in range((days[-1] - days[0]).days):
        day = days[0] + timedelta(days=offset)
        if day.weekday() < 5 and day.isoformat() not in known:
            raise ForecastRefused(f"calendar: {day} is neither a session nor a holiday")
    evening = {d for d in data.get("special_sessions", ()) if data["holidays"].get(d, "").startswith("Diwali")}
    closes = [datetime.combine(d, time(15, 30), IST) for d in days if d.isoformat() not in evening]
    return closes, _sha(raw)

def window(closes: list[datetime], not_before: datetime, public_by: datetime, horizon: str) -> list[str]:
    """From the last close before not_before to the first (D1) or fifth (D5) close after public_by."""
    first = bisect_left(closes, not_before)
    end = bisect_right(closes, public_by) + HORIZONS[horizon]
    if first == 0 or end >= len(closes):
        raise ForecastRefused("the exchange calendar does not cover this window")
    return [close.isoformat() for close in closes[first - 1:end + 1]]

def _load_prices(path) -> tuple[dict, str]:
    """A price file: columns date,id,close (id = ISIN, or the benchmark's name). A blank close means none."""
    raw = Path(path).read_bytes()
    lines = [line for line in csv.reader(raw.decode("utf-8-sig").splitlines()) if line]
    header = lines[0] if lines else []
    if len(set(header)) != len(header) or not {"date", "id", "close"} <= set(header):
        raise ForecastRefused("price file: needs the columns date,id,close, each once")
    prices: dict = {}
    for line in lines[1:]:
        if len(line) != len(header):
            raise ForecastRefused(f"price file: wrong number of fields in {line}")
        row = dict(zip(header, line))
        if row["close"].strip():
            prices.setdefault((row["date"], row["id"]), set()).add(row["close"])
    return prices, _sha(raw)

def record_outcomes(store, batch_id, rows, *, prices=None, calendar=CALENDAR) -> dict:
    """One outcome per (isin, quarter, horizon), with prices read from the price file."""
    loaded: list = []

    def prepare(row, made_at, history):
        _fields(row, ("isin", "event", "horizon", "status", "source", "reason", "revision_of", "known_at", "prices"))
        isin, event = _isin_event(row, horizon=True)
        status = row.get("status", "resolved")
        full = {**row, "status": status, "known_at": row.get("known_at") or made_at.isoformat()}
        if status == "no_filing":
            return {**full, "source": "declared", "sessions": None, "evidence": None}
        released = _require_automatic_event(history, isin, event)
        if not loaded:
            loaded.extend(load_calendar(calendar))
        times = (_ts(released[key], key) for key in ("not_before", "public_by"))
        sessions = window(loaded[0], *times, row["horizon"])
        wanted = (sessions[0][:10], sessions[-1][:10])
        full.update(sessions=sessions, evidence={"calendar_sha256": loaded[1]})
        if status != "resolved":
            return {**full, "source": "declared"}
        if row.get("source") == "manual":
            given = dict(row.get("prices") or {})
            if (given.pop("start_date", None), given.pop("end_date", None)) != wanted:
                raise ForecastRefused(f"manual prices must be for start_date {wanted[0]} and end_date {wanted[1]}")
            return {**full, "prices": given}
        if "prices" in row or "source" in row or prices is None:
            raise ForecastRefused("prices are never typed: give the price file, or source=manual")
        if len(loaded) == 2:
            loaded.extend(_load_prices(prices))
        benchmark = next((r["benchmark"] for r in _same(history, (isin, event, row["horizon"]))), None)
        keys = ((wanted[0], isin), (wanted[1], isin), (wanted[0], benchmark), (wanted[1], benchmark))
        closes = [{float(text) for text in loaded[2].get(key, ())} for key in keys]
        if any(len(found) != 1 for found in closes):
            raise ForecastRefused(f"price file needs one close for {isin} and {benchmark} on {' and '.join(wanted)}")
        full["evidence"].update(price_file=str(prices), price_sha256=loaded[3])
        return {**full, "source": "price_file", "prices": dict(zip(PRICE_KEYS, (found.pop() for found in closes)))}

    return _commit(store, "outcome", batch_id, rows, prepare)

def verify(store, outside=None) -> dict:
    """Replay the store and compare it with its seal files and a fresh Drive listing: (seal name, sha256, time
    Drive received it) entries. Each returned row has drive_time: when its seal reached Drive, or None."""
    failures: list[str] = []
    report = {"ok": False, "failures": failures, "records": [], "seals": 0}
    try:
        seals = _seals(store)
    except sqlite3.Error as exc:
        failures.append(f"missing or unreadable store {store}: {exc}")
        return report
    records = _replay(seals, failures)
    hashes = {seal_name(number): _sha(blob) for number, _, blob in seals}
    made = {seal_name(r["seal_no"]): r["made_at"] for r in records}
    local = {p.name: _sha(p.read_bytes()) for p in seal_folder(store).glob("seal_*.txt")}
    failures += [f"local seal file missing or different: {name}" for name in hashes if local.get(name) != hashes[name]]
    failures += [f"the database is behind the local seal files: {name}" for name in sorted(set(local) - set(hashes))]
    listed: dict = {}
    for name, digest, when in outside or ():
        when = _ts(when, "outside time")
        if name in listed:
            failures.append(f"duplicate outside entry: {name}")
        elif name not in hashes:
            failures.append(f"outside seal not in the database: {name}")
        elif digest != hashes[name]:
            failures.append(f"outside hash mismatch: {name}")
        elif name in made and when < _ts(made[name], "made_at"):
            failures.append(f"Drive time of {name} is earlier than the seal was made")
        listed[name] = when
    for record in records:
        record["drive_time"] = listed.get(seal_name(record["seal_no"]))
    report.update(ok=not failures, records=records, seals=len(seals))
    return report
