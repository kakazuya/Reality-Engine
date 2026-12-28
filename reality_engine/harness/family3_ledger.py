"""Guarded third-family development entry points. No defaults for live data.

Freeze checks the independently pinned review and projects features only.
Score reconstructs from those same files, checks the actual candidate set,
then commits all 30 split rows and the single correction together.
"""
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from uuid import uuid4

from . import (correction_f3, count_family3, ledger, matching_f3, multiple,
               preflight_f3, run_family2, run_step5, score_family3, step5, step5_data)
from .data import ROOT, as_ist, file_sha256

COUNTS_HASH = "67fb38cf4e777af0485f1c4a3d878d11709a314c6eb53b01a879b11ca5d0a549"


@dataclass(frozen=True)
class Sources:
    development: Path
    reference: Path
    vintage: Path
    counts: Path
    second: Path
    review: Path
    review_sha256: str


def _code_digest():
    files = sorted((ROOT / "reality_engine/harness").rglob("*.py"))
    files.append(ROOT / "reality_engine/research/first_release.py")
    indexed = {p.relative_to(ROOT).as_posix(): ledger.plan_file_sha256(p) for p in files}
    return hashlib.sha256(json.dumps(indexed, sort_keys=True).encode()).hexdigest()


def pins(s):
    """Review inventory. Code-only review is not development approval."""
    count_family3.verify_plan()
    if ledger.plan_file_sha256(s.counts) != COUNTS_HASH:
        raise ValueError("count digest mismatch")
    if file_sha256(s.reference) != count_family3.CASH_HASH:
        raise ValueError("reference digest mismatch")
    return dict(commit=ledger.code_state(), code=_code_digest(), plan=count_family3.PLAN_HASH,
                development=count_family3.DEV_HASH, reference=count_family3.CASH_HASH,
                vintage=file_sha256(s.vintage), counts=COUNTS_HASH,
                october=multiple.OCTOBER_SHA256, first=multiple.STEP5_SHA256,
                second=file_sha256(s.second), second_freeze=correction_f3.SECOND_FREEZE)


def _review(s, path):
    raw = s.review.read_bytes()
    if hashlib.sha256(raw).hexdigest() != s.review_sha256:
        raise ValueError("review digest mismatch")
    approval = json.loads(raw)
    family = approval.get("model_family")
    reviewer = approval.get("reviewer")
    if (approval.get("decision") != "approve_development"
            or not isinstance(reviewer, str) or not reviewer.strip()
            or not isinstance(family, str) or not family.strip()
            or any(tag in family.casefold() for tag in ("gpt", "openai", "codex", "astra"))
            or not approval.get("reviewed_at")):
        raise ValueError("independent non-GPT development review required")
    as_ist(approval["reviewed_at"])
    if approval.get("ledger") != str(path.resolve()):
        raise ValueError("ledger path outside independent review")
    current = pins(s)
    if approval.get("pins") != current:
        raise ValueError("input or code pins differ from review")
    return current


def _inputs(s, current):
    reference = count_family3.cash(s.reference, current["reference"])
    vintage = s.vintage.read_bytes()
    if hashlib.sha256(vintage).hexdigest() != current["vintage"]:
        raise ValueError("vintage digest mismatch")
    expected = json.loads(s.counts.read_bytes())
    if (expected.get("trials") != 326 or expected.get("plan") != current["plan"]
            or expected.get("flows") != current["reference"]
            or expected.get("development") != current["development"]):
        raise ValueError("preflight inventory mismatch")
    history = correction_f3.earlier(multiple.OCTOBER_ROWS, multiple.STEP5_ROWS,
                                    s.second, current["second"])
    return reference, json.loads(vintage), expected["variants"], history


def _binding(s, path, current):
    return dict(family=3, ledger=str(path.resolve()), pins=current, review=s.review_sha256,
                variants=list(score_family3.GRID), stop="relative_b5")


def freeze(s, ledger_path):
    """Create a fresh third-family ledger only after all pre-score checks."""
    path = Path(ledger_path)
    if path.exists():
        raise ValueError("freeze requires a new ledger")
    current = _review(s, path)
    reference, records, expected, _ = _inputs(s, current)
    with step5_data.DevelopmentFile(s.development, current["development"]) as snapshot:
        _, events = preflight_f3.project(snapshot, reference, records, expected)
    if _review(s, path) != current or path.exists():
        raise ValueError("inputs changed or ledger already exists")
    freeze_id = str(uuid4())
    record = dict(_binding(s, path, current), freeze_id=freeze_id, events=events)
    with ledger._connect(path) as db:
        db.execute("INSERT INTO step5_freeze VALUES (1,?,?,?)",
                   [freeze_id, json.dumps(record), datetime.now(timezone.utc)])
    return freeze_id


def _read_freeze(s, path, current):
    rows = ledger._read(path, "SELECT freeze_id, record FROM step5_freeze")
    if len(rows) != 1:
        raise ValueError("need one family-three freeze")
    freeze_id, raw = rows[0]
    saved = json.loads(raw)
    events = saved.pop("events", {})
    if (not freeze_id or saved != dict(_binding(s, path, current), freeze_id=freeze_id)
            or set(events) != set(score_family3.GRID)):
        raise ValueError("ledger differs from frozen inputs")
    return freeze_id, events


def _empty(db):
    for table in ("step5_rows", "step5_correction", "step5_seals"):
        if db.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise ValueError("third-family ledger already used")


def score(s, ledger_path):
    """The only development runner. No caller-supplied panel, flows or event rows."""
    path = Path(ledger_path)
    if not path.is_file():
        raise ValueError("missing family-three freeze")
    current = _review(s, path)
    freeze_id, events = _read_freeze(s, path, current)
    with ledger._connect(path, read_only=True) as db:
        _empty(db)
    reference, records, expected, history = _inputs(s, current)
    spec = {"cut_date": step5.DEV_END.isoformat()}
    with step5_data.DevelopmentFile(s.development, current["development"]) as snapshot:
        panel, masks = run_step5.load(snapshot, spec)
        flows = preflight_f3.verify_vintage(panel.calendar, reference, records)
        prepared = matching_f3.prepare(snapshot.connection, panel, masks, flows)
        actual = preflight_f3.compare(panel.calendar, panel.entities, prepared.events, expected)
        if actual != events:
            raise ValueError("event identities differ from frozen preflight")
        market = run_family2._market(snapshot, spec, panel)
        grids = score_family3._score(market, prepared)
    result = dict(correction_f3.correct(grids, history), freeze_id=freeze_id)
    if _review(s, path) != current or _read_freeze(s, path, current) != (freeze_id, events):
        raise ValueError("frozen evidence changed during scoring")
    with ledger._connect(path) as db:
        db.execute("BEGIN TRANSACTION")
        try:
            _empty(db)
            stamp = datetime.now(timezone.utc)
            for vid, (card, universe) in score_family3.GRID.items():
                label = "rebuilt from publication dates" if universe == "covered" else "wider bias check"
                for split, row in grids[vid].items():
                    ledger._insert(db, freeze_id, card, split, [row], {"label": label}, stamp)
            db.execute("INSERT INTO step5_correction VALUES (?,?,?)",
                       [freeze_id, json.dumps(result, allow_nan=False), stamp])
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise
    return result
