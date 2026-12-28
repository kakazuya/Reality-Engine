"""Data-through dates: a reader of January data refuses what is older than N exchange sessions (T-266)."""

import datetime as dt
import json
from pathlib import Path

CALENDAR_FILE = Path(__file__).resolve().parents[1] / "data/exchange_calendar.json"
PUBLISHED = dt.time(21, 30)  # today's session is expected only after the evening commands have run
MAX_SESSIONS = 1


class Stale(ValueError):
    pass


def due_sessions(now: dt.datetime, calendar_file: Path = CALENDAR_FILE) -> list[dt.date]:
    days = [dt.date.fromisoformat(d) for d in json.loads(Path(calendar_file).read_bytes())["sessions"]]
    if now.date() > days[-1]:
        raise Stale(f"exchange calendar ends {days[-1]}: age cannot be judged")
    return [d for d in days if dt.datetime.combine(d, PUBLISHED) <= now]


def require_fresh(
    what: str, data_through: str | None, now: dt.datetime | None = None, max_sessions: int = MAX_SESSIONS,
    calendar_file: Path = CALENDAR_FILE,
) -> None:
    """Raise Stale when more than `max_sessions` due sessions are newer than `data_through`."""
    if not data_through:
        raise Stale(f"{what}: no data-through date")
    through = dt.date.fromisoformat(data_through[:10])
    missed = [d for d in due_sessions(now or dt.datetime.now(), calendar_file) if d > through]
    if len(missed) > max_sessions:
        raise Stale(f"{what}: data through {through}, {len(missed)} sessions behind (allowed {max_sessions})")
