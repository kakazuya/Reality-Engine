"""January 2027 D1/D5 pool. Prepare rows only. No registry, log, exchange or Drive writes."""
import gzip
import json
from bisect import bisect_left
from collections import Counter
from datetime import date, datetime, time
from fractions import Fraction
from hashlib import sha256
from math import isfinite
from pathlib import Path

from . import first_release as fr, freshness
from .baseline_split import EVENT, Freeze, POOL_DIGEST
from .forecast_log import load_calendar

MANIFEST_SHA256 = "8e7d3bfd3da9e7ff417109513a82e830cf6aa0496b9adf9bffd283e29ba35970"
DEVELOPMENT = Path("D:/RealityEngine/controller/rnd/experiments/prob26")
PERIOD = "2026-12-31"
HORIZONS = ("D1", "D5")


def fit(panel: bytes) -> tuple[float, float, float, float]:
    """Read the pinned baseline_driver price-panel schema, with an exact weighted CDF."""
    values = {}
    for line in gzip.decompress(panel).splitlines():
        phase, day, start, end, available, value, _, _, issuer, *_ = json.loads(line)
        if phase not in ("fit", "tune"):
            raise ValueError("development phases only")
        lo, hi = EVENT[0 if phase == "fit" else 1]
        if not (lo <= day <= hi and start < end and date.fromisoformat(day) < date.fromisoformat(available)
                < date(2027, 1, 1) and isfinite(value)):
            raise ValueError("invalid or immature development observation")
        if (day, issuer) in values:
            raise ValueError("duplicate issuer on a seal date")
        values[day, issuer] = value
    n = len(values)
    if n < 50 or len({issuer for _, issuer in values}) < 10:
        raise ValueError("sparse pool, abstain")
    counts = Counter(day for day, _ in values)
    total = positive = Fraction(0)
    quantiles = []
    for (day, _), value in sorted(values.items(), key=lambda x: x[1]):
        weight = Fraction(1, len(counts) * counts[day])
        total += weight
        if value > 0:
            positive += weight
        while len(quantiles) < 3 and total * 10 >= (1, 5, 9)[len(quantiles)]:
            quantiles.append(value)
    p = (n * int(positive) + .5) / (n + 1) if positive in (0, 1) else float(positive)
    return p, *quantiles


def _verified_rates(folder: Path) -> tuple[dict, str]:
    """Only the original, file-hash-verified D1 and D5 FIT/TUNE panels may enter."""
    check_live_method()
    raw = (folder / "freeze.json").read_bytes()
    if sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError("development manifest changed")
    manifest = json.loads(raw)
    runtime = Freeze.production(manifest["config"], manifest["digest"]).validate()
    rates = {}
    for horizon in HORIZONS:
        name = horizon + "price.gz"
        blob = (folder / name).read_bytes()
        if sha256(blob).hexdigest() != manifest["files"][name]:
            raise ValueError(f"development panel changed: {name}")
        rates[horizon] = fit(blob)
    return rates, runtime


def development_rates(folder: Path) -> dict:
    return _verified_rates(folder)[0]


def prepare(rows, summary, turnover, folder: Path, *, now: datetime, benchmark: str,
            snapshot: str, snapshot_created: datetime, snapshot_size: int, revision: str):
    """Return forecast_log rows and a reason per skipped ISIN. Turnover maps ISIN to ISO session to INR."""
    if now.utcoffset() is None or snapshot_created.utcoffset() is None or snapshot_created > now:
        raise ValueError("invalid snapshot clock")
    now = now.astimezone(fr.IST)
    as_of, _ = fr.parse_ist(summary["as_of"])
    if (now.year != 2027 or now.month != 1 or summary["period_end"] != PERIOD
            or summary["cohort_size"] != len(rows) or summary["stale_warning"]
            or summary["release_check_status"] != "active_first_release"
            or not as_of or as_of > now or not summary["release_data_through"]
            or date.fromisoformat(summary["release_data_through"][:10]) > as_of.date()):
        raise ValueError("incomplete, future or stale January calendar")
    local_now = now.replace(tzinfo=None)
    freshness.require_fresh("calendar", as_of.date().isoformat(), local_now, max_sessions=0)
    freshness.require_fresh("releases", summary["release_data_through"], local_now)
    fits, runtime = _verified_rates(folder)
    closes, calendar_hash = load_calendar()
    forecasts, skipped, seen = [], {}, set()
    for row in rows:
        isin = row["isin"]
        if isin in seen or row["period_end"] != PERIOD:
            raise ValueError("duplicate issuer or wrong quarter")
        seen.add(isin)
        if row["status"] != "announced" or row["date_kind"] != "announced" or row["date_source"] != "board_meetings":
            skipped[isin] = "no announcement"
            continue
        if row["release_state"] != "none" or row["first_public_at"] or not row["seal_by"]:
            skipped[isin] = "release evidence or missing deadline"
            continue
        notice, precision = fr.parse_ist(row["intimated_at"])
        meeting = datetime.combine(date.fromisoformat(row["calendar_date"]), time.min, fr.IST)
        i = bisect_left(closes, meeting) - 1
        if (not notice or precision != "second" or notice > as_of or i < 5 or meeting > closes[-1]
                or closes[i].isoformat() != row["seal_by"] or not closes[i-1] <= now < closes[i]):
            skipped[isin] = "outside notice or prior-close window"
            continue
        days = [c.date().isoformat() for c in closes[i-5:i]]
        values = [turnover.get(isin, {}).get(day) for day in days]
        if (snapshot_created < closes[i-1] or
                any(type(x) not in (int, float) or not isfinite(x) or x < 0 for x in values)
                or sum(values) / 5 < 100_000_000):
            skipped[isin] = "missing, stale or insufficient turnover"
            continue
        evidence = [POOL_DIGEST, MANIFEST_SHA256, calendar_hash, row, days, values, fits, summary, benchmark]
        fingerprint = sha256(json.dumps(evidence, sort_keys=True, allow_nan=False).encode()).hexdigest()
        data = dict(snapshot=snapshot, snapshot_size=snapshot_size, snapshot_created_at=snapshot_created.isoformat(),
                    method="base-rate", git_commit=revision, input_hash=fingerprint)
        proof = dict(digest=POOL_DIGEST, runtime=runtime, calendar=calendar_hash,
                     meeting=row["calendar_date"], notice=notice.isoformat(),
                     releases_through=summary["release_data_through"])
        for horizon in HORIZONS:
            p, lo, median, hi = fits[horizon]
            forecasts.append(dict(isin=isin, event="results:" + PERIOD, horizon=horizon,
                                  target="stock_return", benchmark=benchmark, seal_by=row["seal_by"],
                                  p_positive=p, q10=lo, q50=median, q90=hi,
                                  data_cutoff=now.isoformat(), data_used=data, pool_proof=proof))
    return forecasts, skipped


# Disk hashes alone cannot notice a replaced callable inside a long-lived process.
_LIVE = tuple((fn, fn.__code__) for fn in (fit, _verified_rates, development_rates, prepare))


def check_live_method():
    for current, (original, code) in zip((fit, _verified_rates, development_rates, prepare), _LIVE, strict=True):
        if current is not original or current.__code__ is not code:
            raise ValueError("live pool method changed since import")
