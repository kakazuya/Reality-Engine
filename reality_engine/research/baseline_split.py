"""Split membership, leakage checks and a persistent one-use final replay gate."""
import os
import ast
from importlib.util import resolve_name
from collections import Counter
from dataclasses import dataclass
from datetime import date
from hashlib import sha256
from itertools import combinations
import json
from pathlib import Path

from .baseline_inputs import local

DEFAULT_REGISTRY = Path("D:/RealityEngine/forecasts/final_seals")
POOL_DIGEST = "4a46bc3d1e122a2744edb2576092a419dc75ec0a20eb484e734d406e41bed226"
# Separate review pin: this module itself is part of method_hash.
POOL_RUNTIME = Path(__file__).with_name("baseline_pool.sha256")
PHASES = ("fit", "tune", "final")
# Inclusive origin dates. Each window may mature in the following gap, never the next phase.
EVENT = (("2021-01-01", "2024-12-31"), ("2025-01-01", "2025-12-31"),
         ("2026-01-01", "2026-12-15"))
DATES = {
    "D1": EVENT, "D5": EVENT,
    "6M": (("2021-01-01", "2023-12-31"), ("2024-07-01", "2025-06-30"),
           ("2026-01-01", "2026-06-30")),
    "12M": (("2021-01-01", "2022-06-30"), ("2023-07-01", "2023-12-31"),
            ("2025-01-01", "2025-12-31")),
}
LIMIT = date(2026, 12, 31)


def phase(origin):
    day = local(origin.seal).date().isoformat()
    for name, (begin, last) in zip(PHASES, DATES[origin.horizon]):
        if begin <= day <= last:
            return name
    return None


def boundary(horizon, name):
    """Exclusive upper bound on covered outcome days."""
    if name == "final":
        return date(2027, 1, 1)
    return date.fromisoformat(DATES[horizon][PHASES.index(name)+1][0])


def overlaps(parts):
    """Count intersections on actual date intervals, including both price endpoints."""
    days, keys = {}, {}
    for part, rows in parts.items():
        days[part], keys[part] = set(), set()
        for row in rows:
            keys[part].add(row.origin.key)
            days[part].update(range(local(row.start).date().toordinal(),
                                    local(row.end).date().toordinal()+1))
    return {a+"-"+b: {"days": len(days[a] & days[b]), "rows": len(keys[a] & keys[b])}
            for a, b in combinations(parts, 2)}


class LeakageError(ValueError):
    def __init__(self, report):
        self.report = report
        super().__init__(json.dumps(report, sort_keys=True))


def check_disjoint(parts, first_seals, report):
    report["overlap"] = overlaps(parts)
    report["publication"] = {}
    for i, name in enumerate(PHASES[1:], 1):
        latest = max((local(x.available) for earlier in PHASES[:i] for x in parts[earlier]),
                     default=None)
        first = first_seals.get(name)
        report["publication"][name] = {
            "prior_latest": latest.isoformat() if latest else None,
            "first_seal": first.isoformat() if first else None,
            "ok": latest < first if latest and first else None,
        }
    if (any(v["days"] or v["rows"] for v in report["overlap"].values())
            or any(v["ok"] is False for v in report["publication"].values())):
        raise LeakageError(report)


def partition(horizon, origins, observations, cutoff, registry=DEFAULT_REGISTRY):
    """Return per-period scoreable rows and counters. Never infer a missing endpoint."""
    last = local(cutoff)
    if last.date() > LIMIT:
        raise ValueError("data cutoff outside evidence window")
    origins = tuple(origins)
    counts = Counter()
    first = {}
    parts = {name: [] for name in PHASES}
    supplied = set()
    for o in origins:
        if o.horizon != horizon:
            raise ValueError("mixed horizons")
        name = phase(o)
        counts[name or "gap"] += 1
        if name:
            if not o.features.exclusion and o.features.adv20:
                counts["adv20_"+name] += 1
            first[name] = min(first.get(name, local(o.seal)), local(o.seal))
    for x in observations:
        if x.origin.horizon != horizon or x.origin.key in supplied:
            raise ValueError("duplicate or mismatched outcome")
        supplied.add(x.origin.key)
        name = phase(x.origin)
        if not name:
            continue
        if local(x.end).date() >= boundary(horizon, name):
            counts["crossing"] += 1
        elif local(x.available) > last:
            counts["pending"] += 1
        else:
            parts[name].append(x)
    report = {
        "registry": registry.as_posix(),
        "registry_type": "default" if registry == DEFAULT_REGISTRY else "test registry",
        "variant": "empirical_unanimous_half_count",
        "horizon": horizon, "as_of": last.isoformat(), "descriptive_only": True,
        "prior_exposure": ["results drift and bulk deals 2021-25", "earlier 2026 price trials"],
        "periods": {n: {"forecast_dates": d, "outcome_before": str(boundary(horizon, n)),
                        "origins": counts[n], "adv20_origins": counts["adv20_"+n], "rows": len(parts[n])}
                    for n, d in zip(PHASES, DATES[horizon])},
        "gap_origins": counts["gap"], "crossing": counts["crossing"], "pending": counts["pending"],
    }
    report["without_observation"] = sum(o.key not in supplied for o in origins
                                         if phase(o) and not o.features.exclusion)
    check_disjoint(parts, first, report)
    return parts, report


def frozen_rules():
    return {
        "methods": ["pool", "sector", "sector_vol", "own"],
        "features": ["weekly_adv", "vol60"],
        "thresholds": [50, 10, 12],
        "bands": [0, .2, .4, .6, .8, 1],
    }


def project_hashes():
    """Follow static imports, including relative imports and package initializers."""
    root = Path(__file__).resolve().parents[2]
    todo = [Path(__file__).with_name(name).resolve() for name in
            ("baseline_replay.py", "baseline_snapshot.py", "baseline_split.py",
             "january_pool.py", "forecast_log.py", "first_release.py", "freshness.py")]
    todo.append(root / "reality_engine/scripts/results_calendar.py")
    hashes = {}
    while todo:
        path = todo.pop()
        key = path.relative_to(root).as_posix()
        if key in hashes:
            continue
        # Line endings differ between checkouts and must not change the seal.
        raw = path.read_bytes().replace(b"\r\n", b"\n")
        hashes[key] = sha256(raw).hexdigest()
        package = ".".join(path.relative_to(root).parts[:-1])
        for parent in path.relative_to(root).parents:
            init = root / parent / "__init__.py"
            if parent.parts and init.is_file():
                todo.append(init)
        for node in ast.walk(ast.parse(raw)):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                base = resolve_name("." * node.level + (node.module or ""), package)
                names = [base] + [base + "." + a.name for a in node.names if a.name != "*"]
            else:
                continue
            for name in names:
                if name.split(".")[0] != "reality_engine":
                    continue
                target = root.joinpath(*name.split("."))
                for candidate in (target.with_suffix(".py"), target / "__init__.py"):
                    if candidate.is_file():
                        todo.append(candidate)
    return hashes


def method_hash(config):
    """Include the actual code and explicit method choices, never a per-run nonce."""
    required = {"methods", "features", "thresholds", "bands"}
    if set(config) != required or not all(config.values()):
        raise ValueError("incomplete freeze")
    code = project_hashes()
    body = json.dumps([code, DATES, config], sort_keys=True, allow_nan=False, separators=(",", ":"))
    return sha256(body.encode()).hexdigest()


@dataclass(frozen=True)
class Freeze:
    registry: Path
    config: dict
    digest: str

    @classmethod
    def production(cls, config, digest):
        return cls(DEFAULT_REGISTRY, config, digest)

    def validate(self):
        """Bind the original development identity to exactly the reviewed replay code."""
        runtime = method_hash(self.config)
        if self.digest == POOL_DIGEST:
            if runtime not in POOL_RUNTIME.read_text(encoding="ascii").splitlines():
                raise ValueError("pool method changed after freeze")
        elif (self.registry.resolve() == DEFAULT_REGISTRY.resolve()
              or self.digest != runtime or runtime != method_hash(frozen_rules())):
            # Retain four-method research regressions only in a test registry.
            raise ValueError("method changed after freeze")
        return runtime

    def reserve(self):
        """Exclusive file creation before final predictions. A crash consumes the attempt."""
        runtime = self.validate()
        methods = tuple(self.config["methods"])
        with (self.registry / (self.digest+".json")).open("x", encoding="utf8") as stream:
            json.dump({"hash": self.digest, "runtime_hash": runtime, "config": self.config},
                      stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        return methods
