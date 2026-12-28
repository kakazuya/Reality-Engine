"""Advisory comparison only. Never edits routing costs or starts a worker."""
from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
import json
from pathlib import Path
import sys

if __package__:
    from . import role_router as router
else:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import role_router as router

Record = dict[str, object]
MAX_INTERVAL = timedelta(minutes=10)
HISTORY = timedelta(days=30)
LAG = timedelta(seconds=router.SETTLE_SECONDS)


def estimate(prior: float, deltas: list[float]) -> Record:
    """A conservative suggestion in percentage points. Never lower the configured prior."""
    router.require(isinstance(deltas, list) and
                   all(router.number(n) and n > 0 for n in (prior, *deltas)), "invalid advisory inputs")
    n = len(deltas)
    out = {"n": n, "prior_pct": prior, "suggested_pct": prior, "source": "prior",
           "max_delta_pct": max(deltas, default=None)}
    if n >= 5:
        p90 = sorted(deltas)[(9 * n + 9) // 10 - 1]
        out.update(suggested_pct=max(prior, min(100, p90 + 1)), source="p90_plus_one")
    return out


def confounded(jobs: dict, name: str, first: datetime, last: datetime) -> bool:
    """Exclude any possible same-pool activity during the *meter* interval, including lag."""
    provider = jobs[name]["expected"][0]
    for key, other in jobs.items():
        if key == name or other == "cancelled":
            continue
        # Different models on one provider may share meters even after window
        # renames. A mismatched/unknown execution could affect another provider.
        if other.get("verified") is True and all(
                not k.startswith(provider + "/") for k in other["costs"]):
            continue
        if router.instant(other["started"]) <= last:
            if other["finished"] is None or router.instant(other["finished"]) >= first - MAX_INTERVAL:
                return True
    return False


def compare(jobs: dict, name: str, after: dict, now: datetime, max_age: int) -> tuple[str, dict]:
    job = jobs[name]
    if not job["finished"] or job.get("verified") is not True:
        return "not_verified_terminal", {}
    start = router.instant(job["started"])
    end = router.instant(job["finished"])
    before = job["before"]["windows"]
    deltas = {}
    shared = False
    for key, row in before.items():
        a = after[key]
        first = router.instant(row["observed_at"])
        last = router.instant(a["observed_at"])
        if not first <= start <= end < last <= now:
            return "clock_or_wait_for_refresh", {}
        if start - first >= timedelta(seconds=max_age) or now - last >= timedelta(seconds=max_age):
            return "stale", {}
        if last - end <= LAG:
            return "waiting_for_settlement", {}
        if last - end > MAX_INTERVAL:
            return "late_reading", {}
        reset = router.instant(row["resets_at"])
        if router.instant(a["resets_at"]) != reset or reset <= now:
            return "reset_changed_or_passed", {}
        shared |= confounded(jobs, name, first, last)
        remaining = a["remaining_pct"]
        if not router.number(remaining) or not 0 < remaining < row["remaining_pct"]:
            return "saturation_flat_or_rollback", {}
        deltas[key] = float(Decimal(str(row["remaining_pct"])) - Decimal(str(remaining)))
    return ("shared_activity" if shared else "candidate"), deltas


def observe(cfg: dict, directory: Path, jobs: dict, name: str, now: datetime, *, isolated=False) -> Record:
    """Sample a single confirmed isolated job under the router's ledger lock."""
    router.validate(cfg)
    job = jobs.get(name)
    router.require(isinstance(job, dict) and "before" in job, "no reservation baseline")
    principals = {}
    windows, errors = router.snapshot(cfg, directory, identities=principals)
    router.outstanding(jobs, windows, now)  # validate old and new ledger entries
    before = job["before"]
    alias = before["alias"]
    spec = cfg["targets"].get(alias)
    router.require(spec and spec["subscription_only"] and alias in cfg["roles"].get(before["role"], []),
                   "policy no longer admits target")
    t = spec["target"]
    level = next(iter(t["options"].values()))
    provider = t["providerInstanceId"]
    principal = principals.get(provider)
    expected = [provider, t["model"] + ("-" + level if spec.get("effort_suffix") else ""), level]
    router.require(job["expected"] == expected and spec["costs"] == job["costs"], "target or prior changed")
    pool = {key: [] for key in job["costs"]}
    interval = {}
    if alias in errors or not pool.keys() <= windows.keys():
        reason = "unavailable"
    elif not router.same_identity(before, principal):
        reason = "identity_unknown_or_changed"
    elif "sample" in job:
        reason = "already_recorded"
    else:
        try:
            reason, deltas = compare(jobs, name, windows, now, cfg["max_age_seconds"])
        except (ValueError, TypeError, OverflowError):
            reason = "invalid_evidence"
        if reason in {"candidate", "shared_activity"}:
            interval = {
                key: {"drop_pct_points": round(delta, 6), "seconds": (
                    router.instant(windows[key]["observed_at"])
                    - router.instant(before["windows"][key]["observed_at"])
                ).total_seconds()}
                for key, delta in deltas.items()
            }
        if reason == "candidate":
            reason = "isolation_not_confirmed"
            if isolated is True:
                job["sample"] = {"version": 1, "observed": now.isoformat(),
                                 "after": {k: windows[k] for k in pool}}
                reason = "recorded"
    excluded = 0
    for key, row in jobs.items():
        if row == "cancelled" or "sample" not in row or row.get("verified") is not True:
            continue
        meta = row["before"]
        if (meta["role"] != before["role"] or meta["alias"] != alias or row["expected"] != expected
                or row["costs"] != spec["costs"] or not router.same_identity(meta, principal)):
            continue
        sample = row["sample"]
        captured = router.instant(sample["observed"])
        router.require(sample["version"] == 1 and captured <= now, "invalid sample")
        if now - captured > HISTORY:
            continue
        status, deltas = compare(jobs, key, sample["after"], captured, cfg["max_age_seconds"])
        if status != "candidate":
            excluded += 1
            continue
        for window in pool:
            pool[window].append(deltas[window])
    return {"version": 1, "advisory_only": True, "reason": reason, "excluded_records": excluded,
            "aggregate_meter_movement": interval,
            "windows": {k: estimate(job["costs"][k], vals) for k, vals in pool.items()}}


def main(argv=None) -> int:
    cli = router.RouterParser(description=__doc__, allow_abbrev=False)
    cli.add_argument("job")
    cli.add_argument("--record-isolated", action="store_true",
                     help="confirm no outside work in the full interval and record once")
    args = cli.parse_args(argv)
    try:
        with router.ledger(router.LEDGER, write=args.record_isolated) as jobs:
            result = observe(router.read(router.POLICY), router.CACHE, jobs, args.job,
                             datetime.now(router.UTC), isolated=args.record_isolated)
        print(json.dumps(result, allow_nan=False))
        return 0 if result["reason"] in {"recorded", "already_recorded", "isolation_not_confirmed"} else 2
    except (KeyError, AttributeError, ValueError, OverflowError, TypeError, OSError) as exc:
        print(json.dumps({"status": "error", "reason": str(exc) if isinstance(exc, router.RouterError)
                          else "invalid evidence or ledger unavailable"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
