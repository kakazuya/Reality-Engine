"""Seeded seven-day offline replay. No provider, cache, or ledger access."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from random import Random
from . import role_router as rr
from . import quota_allocator as qa

SEED = 258
START = datetime(2026, 12, 22, tzinfo=timezone.utc)
NAMES = ["hydrogen", "hydrogen_sv", "astra_medium", "ember"]


def simulate(method: str, seed: int = SEED) -> dict:
    rng = Random(seed)
    cfg = rr.read(rr.POLICY)
    cfg["roles"]["test"] = NAMES
    policy = cfg["allocator"]
    pools = {}
    for name in NAMES:
        for key in cfg["targets"][name]["costs"]:
            period = qa.duration(policy, key)
            fraction = rng.random()
            pools[key] = [START + timedelta(hours=period*fraction), 100*(1-fraction)*rng.uniform(.3, 1)]
    now = START
    refused = cut = cursor = arrivals = 0
    unused = worst = 0.
    stop = START + timedelta(days=7)
    while now < stop:
        now = min(stop, now + timedelta(hours=rng.expovariate(3)))
        windows = {}
        for key, pool in pools.items():
            while pool[0] <= now:
                unused += 100-pool[1]
                pool[0] += timedelta(hours=qa.duration(policy, key))
                pool[1] = 0.
            windows[key] = dict(remaining_pct=100-pool[1], observed_at=now.isoformat(),
                                resets_at=pool[0].isoformat())
        if now == stop:
            break
        arrivals += 1
        size = rng.choice(["small", "standard", "standard", "large"])
        # Same random task difficulty and meter shocks for all three policies.
        difficulty = rng.lognormvariate(-.125, .5)
        shocks = {key: rng.uniform(.85, 1.15) for key in pools}
        choices = {}
        for name in NAMES:
            costs = {k: v*qa.SIZE[size] for k, v in cfg["targets"][name]["costs"].items()}
            result = rr.assess(windows, costs, {}, now, cfg["max_age_seconds"], cfg["buffer_pct"])
            if result["eligible"]:
                choices[name] = result["score"]
        if method == "allocator":
            rows = rr.rank(cfg, windows, {}, "test", now, size=size)["ranked"]
            name = rows[0]["name"] if rows else None
        elif method == "today":
            name = max(choices, key=choices.get, default=None)
        elif method == "round-robin":
            name = next((n for n in NAMES[cursor:]+NAMES[:cursor] if n in choices), None)
            if name:
                cursor = (NAMES.index(name)+1) % len(NAMES)
        else:
            raise ValueError("unknown method")
        if not name:
            refused += 1
            continue
        charge = {k: v*qa.SIZE[size]*difficulty*shocks[k] for k, v in cfg["targets"][name]["costs"].items()}
        fraction = min([1.] + [(100-pools[k][1])/v for k, v in charge.items()])
        cut += int(fraction < 1)
        for key, cost in charge.items():
            worst = max(worst, pools[key][1]+cost-100)
            pools[key][1] = min(100., pools[key][1]+cost*fraction)
    return dict(arrivals=arrivals, refused=refused, cut=cut, unused_pct=round(unused, 2),
                worst_overrun_pct=round(worst, 2))


if __name__ == "__main__":
    for method in ("allocator", "today", "round-robin"):
        print(method, simulate(method))
        total = Counter()
        for seed in range(1000, 1020):
            result = simulate(method, seed)
            worst = result.pop("worst_overrun_pct")
            total.update(result)
            total["worst_overrun_pct"] = max(worst, total["worst_overrun_pct"])
        total["unused_pct"] = round(total["unused_pct"], 2)
        print("  validation", dict(total))
