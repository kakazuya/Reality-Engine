"""Offline tier routing with real role and provider restrictions."""

from datetime import datetime, timedelta

import pytest

from reality_engine.scripts import role_router as rr

NOW = datetime.fromisoformat("2026-12-22T18:00:00+05:30")


@pytest.fixture
def state():
    cfg = rr.read(rr.POLICY)
    windows = {
        k: {
            "remaining_pct": 90,
            "observed_at": NOW.isoformat(),
            "resets_at": (NOW + timedelta(hours=h)).isoformat(),
        }
        for s in cfg["targets"].values()
        for k in s["costs"]
        for h in [rr.qa.duration(cfg["allocator"], k) / 2]
    }
    return cfg, windows


def pick(state, **kw):
    return rr.rank(*state, {}, "review", NOW, **kw)


def test_opt_in_and_floor(state):
    baseline = pick(state)
    assert baseline == pick(state, tier=None, damage=None)
    assert "tier_cost" not in baseline["ranked"][0]

    result = pick(state, tier=4, damage="medium")
    assert result.pop("shadow")["reason"] == "too few"
    assert result == baseline
    assert not pick(state, tier=4, damage="low", author="gpt", model="gpt-6.3-astra")[
        "target"
    ]


def test_thin_commando_and_reset(state):
    args = {"tier": 2, "damage": "low", "model": "gpt-6.3-astra"}
    assert pick(state, **args)["shadow"]["reason"] == "commando"
    state[1]["codex/primary"]["resets_at"] = (NOW + timedelta(minutes=15)).isoformat()
    assert pick(state, **args)["shadow"]["reason"] == "too few"


def test_retry_and_input(state):
    for kw in [
        {"tier": True, "damage": "high"},
        {"tier": 2},
        {"tier": 2, "damage": "low", "attempt": 3},
        {"tier": 3, "damage": "low", "attempt": 3, "previous": "unknown"},
    ]:
        with pytest.raises(ValueError):
            pick(state, **kw)
    result = pick(state, tier=3, damage="low", attempt=3, previous="astra")
    assert result["target"] and result["shadow"]["choice"] is None


def test_plan_reserve_and_thin_pin(state):
    cfg, w = state
    w["opencode/go_weekly"]["remaining_pct"] = 11.5
    req = {
        "role": "implementation",
        "tier": 5,
        "damage": "medium",
        "allowed_models": ["deepseek"],
    }

    def plan():
        return rr.plan(cfg, [req, req], NOW, (w, {}, {}, {}, {}, {}))

    assert plan()["assigned"] == 2
    assert plan()["shadow"]["assigned"] == 1
    w["opencode/go_weekly"]["remaining_pct"] = 10
    assert plan()["shadow"]["assigned"] == 0


def test_floor_then_cost_and_no_third_same_level(state):
    cfg, _ = state
    rt = rr.router_tier
    ranks = pick(state)["ranked"]
    rows = [r for r in ranks if r["name"] in ("astra", "sonnet56", "hydrogen")]
    assert len(rows) == 3
    data = {"version": 1, "models": {}}
    for name, first, points in [
        ("astra", 10, 2),
        ("sonnet56", 8, 1),
        ("hydrogen", 5, 0.01),
    ]:
        model = cfg["targets"][name]["target"]["model"]
        data["models"][model] = {
            "4": {
                "decided": 10,
                "first": first,
                "success": first / 10,
                "points_per_try": points,
                "prior_only": False,
            }
        }

    def choice(damage, **kw):
        return rt.propose(cfg, rows, rt.card(cfg, 4, damage, **kw), data)[0]["choice"]

    assert choice("medium") == "sonnet56"
    assert choice("high") == "astra"
    assert choice("low", attempt=3, previous="sonnet56") == "astra"
    assert choice("low", attempt=4, previous="astra") is None


def test_missing_table_never_blocks_live(state, tmp_path, monkeypatch):
    monkeypatch.setattr(rr.router_tier, "TABLE", tmp_path / "missing.json")
    result = pick(state, tier=3, damage="high")
    assert result.pop("shadow")["reason"] == "invalid tier evidence"
    assert result == pick(state)


def test_reservation_freezes_parent_without_changing_holds(
    state, monkeypatch, tmp_path
):
    cfg, w = state
    monkeypatch.setattr(rr, "inputs", lambda *a, **k: (w, {}, {}, {}, {}, {}))
    jobs = {}

    def reserve(name, tier):
        return rr.route(
            cfg,
            tmp_path,
            jobs,
            NOW,
            "review",
            reserve=name,
            tier=tier,
            damage="low",
            goal="parent",
        )

    result = reserve("one", 3)
    assert jobs["one"]["before"]["shadow"] == result["shadow"]
    assert jobs["one"]["expected"][0] == result["target"]["providerInstanceId"]
    with pytest.raises(ValueError, match="goal changed"):
        reserve("two", 4)
    assert "two" not in jobs
    rr.settle(jobs, "one", NOW, cancelled=True)
    with pytest.raises(ValueError, match="goal changed"):
        reserve("after_cancel", 4)
    assert jobs == {"one": "cancelled"}


def test_goal_costs_prior_and_holdout():
    from reality_engine.scripts import build_router_tier as bt
    from reality_engine.scripts import replay_router_tier as replay

    ledger = [
        {
            "goal": str(i),
            "job": str(i),
            "model": "m",
            "pool": "p",
            "kind": "first",
            "points": 1,
        }
        for i in range(5)
    ]
    ratings = [{"goal": str(i), "tier": 3} for i in range(5)]
    outcomes = [{"goal": str(i), "status": "returned"} for i in range(5)]
    ledger.extend(
        [
            dict(ledger[0], job="fix", kind="repair"),
            dict(ledger[0], job="check", pool="q", kind="review"),
        ]
    )
    data = list(bt.goals(ledger, outcomes, ratings))
    assert bt.coverage(data) == {"matched_goals": 5, "charged_repairs": 1,
                                 "charged_reviews": 1, "charged_retries": 0,
                                 "unlinked_work": "unknown"}
    assert len(data) == 5 and data[0]["charges"] == {"p": 2, "q": 1}
    assert all(
        r["reason"] == "too few" and r["peers"] == 4 for r in replay.replay(data)
    )
    data[0]["status"] = "used"
    cell = bt.build(data, "2026-12-23", "fixture")["models"]["m"]["3"]
    assert cell["first"] == 0 and cell["verdict_used"] == 1
    assert cell["decided"] == 4 and cell["prior_only"] and cell["success"] == 0.5
    with pytest.raises(ValueError):
        list(bt.goals(ledger + ledger[:1], outcomes, ratings))


def test_non_go_weekly_reserve(state):
    cfg, w = state
    request = dict(role="review", tier=4, damage="medium", allowed_models=["astra"])
    for remaining, expected in [(20, 1), (10, 0)]:
        w["codex/primary"]["remaining_pct"] = remaining
        result = rr.plan(cfg, [request], NOW, (w, {}, {}, {}, {}, {}))
        assert result["shadow"]["assigned"] == expected
