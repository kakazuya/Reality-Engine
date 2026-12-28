"""Offline fixed-clock allocator tests."""
from datetime import datetime, timedelta
import json

import pytest

from reality_engine.scripts import quota_allocator as qa, role_router as rr
from reality_engine.tests import test_quota_observations as fixtures

NOW = datetime.fromisoformat("2026-12-22T18:00:00+05:30")


def window(left=90, hours=1, now=NOW):
    return dict(remaining_pct=left, resets_at=(now+timedelta(hours=hours)).isoformat(),
                observed_at=now.isoformat())


@pytest.fixture
def cfg():
    policy = rr.read(rr.POLICY)
    policy.pop("owner_hold", None)  # a live owner stop, tested in test_role_router.py
    return policy


def test_expiry_and_weekly_shadow_price(cfg):
    cfg["roles"]["test"] = ["helium_sv", "helium"]
    windows = {"antigravity/gemini-5h": window(85, .1), "antigravity_sv/gemini-5h": window(85, 3),
               "antigravity/gemini-weekly": window(70, 84), "antigravity_sv/gemini-weekly": window(70, 84)}
    def pick():
        return rr.rank(cfg, windows, {}, "test", NOW)["ranked"][0]["name"]
    assert pick() == "helium"
    windows["antigravity/gemini-weekly"] = window(20, 140)
    assert pick() == "helium_sv"


def test_weekly_only_stale_or_missing_reset(cfg):
    row = window(60, 85)
    def pick():
        return rr.rank(cfg, {"codex/primary": row}, {}, "complex_solo", NOW)
    assert pick()["ranked"][0]["finish_probability"] >= .95
    row["observed_at"] = (NOW-timedelta(hours=1)).isoformat()
    assert not pick()["target"]
    row.update(window())
    row.pop("resets_at")
    assert not pick()["target"]


@pytest.mark.parametrize("time,ok", [("06:29", True), ("06:30", False), ("09:29", False),
                                     ("09:30", True), ("11:30", False), ("15:30", True)])
def test_peak(cfg, time, ok):
    # Other OpenCode models share the meter but have no DeepSeek peak restriction.
    cfg["roles"]["implementation"] = ["deepseek"]
    now = datetime.fromisoformat("2026-12-22T"+time+":00+05:30")
    for clock in [now, now+timedelta(days=4)]:
        windows = {k: window(now=clock) for k in cfg["targets"]["deepseek"]["costs"]}
        result = rr.rank(cfg, windows, {}, "implementation", clock.astimezone(rr.UTC))
        assert bool(result["target"]) == (ok or clock.weekday() == 5)


def test_mode_latched_until_reset(cfg, tmp_path):
    windows = {qa.CLAUDE: window(20), "claudeAgent/seven_day": window()}
    assert rr.mode(windows, NOW, {}) == "work"
    assert rr.rank(cfg, windows, {}, "test", NOW)["target"]
    windows[qa.CLAUDE] = window(19.9)
    path = tmp_path/"samples"
    history = qa.readings(path, windows, NOW, True)
    assert rr.mode(windows, NOW, history) == "orchestrate_only"
    assert rr.rank(cfg, windows, {}, "planning", NOW)["target"]
    for role in ("test", "review", "implementation", "routine_research"):
        assert not rr.rank(cfg, windows, {}, role, NOW)["target"]
    windows[qa.CLAUDE] = window(21)
    assert rr.mode(windows, NOW, history) == "orchestrate_only"
    later = NOW + timedelta(hours=1)
    windows[qa.CLAUDE] = window(100, now=later)
    assert rr.mode(windows, later, history) == "work"


def test_exact_shared_window_and_constraints(cfg):
    windows = {"codex/primary": window(4), "muse/session": window(), "muse/weekly": window()}
    state = windows, {}, {}, {}, {}, {}
    jobs = [dict(role="test", allowed_models=["astra", "ember"]),
            dict(role="review", allowed_models=["astra_medium"]),
            dict(role="review", allowed_roles=["test"]),
            dict(role="test", deadline=NOW.isoformat())]
    result = rr.plan(cfg, jobs, NOW, state)
    assert result["method"] == "exact"
    assert result["assignments"] == ["ember", "astra_medium", None, None]
    jobs = [dict(role="complex_solo", size="small")]*7
    result = rr.plan(cfg, jobs, NOW, state)
    assert result["method"] == "greedy"
    assert result["assigned"] == 2 == result["count_upper"]
    assert result["score"] <= result["same_count_score_upper"]


def test_reservation_learning_and_append_once(tmp_path):
    cfg = fixtures.policy()
    cfg["allocator"] = dict(plan_units={}, window_hours={"short": 5, "week": 168}, blocked_ist={})
    jobs = {}
    path = tmp_path/"history"
    fixtures.seed(tmp_path, -1, 10)
    rr.route(cfg, tmp_path, jobs, fixtures.BASE, "test", reserve="first", sample_path=path)
    def preview(seconds):
        return rr.route(cfg, tmp_path, jobs, fixtures.at(seconds), "test", sample_path=path)
    reply = preview(1)
    assert reply["ranked"][0]["after_job_pct"]["local/short"] == 80
    assert len(path.read_text().splitlines()) == 2
    rr.settle(jobs, "first", fixtures.at(10), cancelled=False, actual=fixtures.ACTUAL)
    fixtures.seed(tmp_path, 80, 19)
    result = preview(90)
    assert not result["held_before_pct"]
    cost = result["ranked"][0]["windows"]["local/short"]
    assert cost["samples"] == 1 and cost["mean_pct"] == pytest.approx(5.8)
    assert cost["sd_pct"] > 0
    assert "private-fixture" not in path.read_text()
    assert set(json.loads(path.read_text().splitlines()[0])) == {"instance", "window", "time", "reset", "used"}
    jobs["overlap"] = dict(started=fixtures.at(5).isoformat(), finished=None, costs={"local/short": 1})
    assert preview(91)["ranked"][0]["windows"]["local/short"]["samples"] == 0


def test_ratio_excludes_reset():
    def sample(t, used, reset=10):
        return dict(time=t, used=used, reset=reset)
    short = [sample(1, 0), sample(2, 10), sample(3, 30, 20)]
    week = [sample(1, 10), sample(2, 11), sample(3, 40)]
    # Only one valid pair survives the reset change: below three pairs the prior wins.
    assert qa.weekly_ratio(short, week, .2) == pytest.approx(.2)


def _ratio_rows(pairs, base=NOW, step_hours=12):
    short, week = [], []
    for i, (s_used, w_used) in enumerate(pairs):
        t = (base + timedelta(hours=step_hours * i)).isoformat()
        short.append(dict(time=t, used=s_used, reset="R"))
        week.append(dict(time=t, used=w_used, reset="R"))
    return short, week


def test_weekly_ratio_raises_only_on_median_of_five_recent_pairs():
    # Interval ratios 0.1, 0.2, 10.0 (bad pair), 0.3, 0.25 -> median 0.25 raises the 0.2 prior.
    short, week = _ratio_rows([(0, 0), (10, 1), (20, 3), (30, 103), (40, 106), (50, 108.5)])
    assert qa.weekly_ratio(short, week, .2, now=NOW + timedelta(days=3)) == pytest.approx(.25)


def test_weekly_ratio_never_lowers_prior_and_flat_week_is_not_zero():
    short, week = _ratio_rows([(10 * i, 40) for i in range(6)])  # flat weekly meter
    assert qa.weekly_ratio(short, week, .2, now=NOW + timedelta(days=3)) == pytest.approx(.2)
    short, week = _ratio_rows([(10 * i, i) for i in range(6)])  # median ratio 0.1 below prior
    assert qa.weekly_ratio(short, week, .2, now=NOW + timedelta(days=3)) == pytest.approx(.2)


def test_weekly_ratio_three_bad_pairs_and_stale_pairs_give_prior():
    short, week = _ratio_rows([(0, 0), (10, 200), (20, 400), (30, 600)])  # ratio 20, only 3 pairs
    assert qa.weekly_ratio(short, week, .2, now=NOW + timedelta(days=3)) == pytest.approx(.2)
    # Five ratio-9 pairs ending 10 days ago are outside the 3-day window.
    old_base = NOW - timedelta(days=10)
    short, week = _ratio_rows([(10 * i, 90 * i) for i in range(6)], base=old_base)
    assert qa.weekly_ratio(short, week, .2, now=NOW) == pytest.approx(.2)


def test_weekly_ratio_caps_at_three_times_prior_and_survives_flat_short():
    short, week = _ratio_rows([(10 * i, 100 * i) for i in range(6)])  # ratio 10 throughout
    assert qa.weekly_ratio(short, week, .2, now=NOW + timedelta(days=3)) == pytest.approx(.6)
    short, week = _ratio_rows([(40, 10 * i) for i in range(6)])  # flat short meter: no ds to divide by
    assert qa.weekly_ratio(short, week, .2, now=NOW + timedelta(days=3)) == pytest.approx(.2)


def test_uncertainty_blocks_despite_buffer(cfg):
    windows = {"codex/primary": window(11)}
    samples = {(alias, "complex_solo", "standard"): {"codex/primary": [30]}
               for alias in ("astra", "astra_medium")}
    result = rr.rank(cfg, windows, {}, "complex_solo", NOW, samples=samples)
    assert all("finish_probability_below_threshold" in row["reasons"] for row in result["blocked"])
    assert not result["target"]


def test_cli_plan_board_and_mode(tmp_path, monkeypatch, capsys):
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return NOW.astimezone(tz)
    monkeypatch.setattr(rr, "datetime", Clock)
    monkeypatch.setattr(rr, "CACHE", tmp_path)
    monkeypatch.setattr(rr, "LEDGER", tmp_path/"jobs.json")
    plan = tmp_path/"plan.json"
    plan.write_text(json.dumps([dict(role="review")]))
    assert rr.main(["--plan", str(plan)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "preview" and result["assignments"] == [None]
    assert rr.main(["--mode", "claudeAgent"]) == 0
    assert capsys.readouterr().out.strip() == "orchestrate_only"
    assert rr.main(["--board"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert 1 < len(lines) < 25 and "refresh" in lines[-1]
    assert not rr.LEDGER.exists()


def test_batch_probability_and_non_greedy_optimum(cfg):
    # One flexible job must move to Muse to leave the single Codex slot free.
    windows = {"codex/primary": window(4), "muse/session": window(9), "muse/weekly": window(5)}
    requests = [dict(role="test"), dict(role="review")]
    result = rr.plan(cfg, requests, NOW, (windows, {}, {}, {}, {}, {}))
    assert result["assignments"][0] == "ember" and result["assigned"] == 2
    # Individually safe jobs can exceed the risk threshold together.
    windows = {"codex/primary": window(14)}
    jobs = [dict(role="complex_solo")]*2
    samples = {(alias, "complex_solo", "standard"): {"codex/primary": [15]}
               for alias in ("astra", "astra_medium")}
    result = rr.plan(cfg, jobs, NOW, (windows, {}, {}, {}, samples, {}))
    assert result["assigned"] == 1


def _reading_row(day_offset, used):
    t = NOW + timedelta(days=day_offset)
    return json.dumps(dict(instance="local", window="short", used=used,
                           reset=(NOW + timedelta(days=7)).isoformat(), time=t.isoformat()))


def test_readings_skip_and_count_corrupt_lines(tmp_path):
    path = tmp_path / "readings.jsonl"
    bad_time = dict(instance="local", window="short", used=5, reset="R", time=None)
    no_time = dict(instance="local", window="short", used=5, reset="R")
    junk_time = dict(bad_time, time="not-a-time")
    path.write_text("\n".join([_reading_row(-2, 10), "{not json",
                               '{"instance":"local","window":"shor',  # truncated
                               _reading_row(-1, 20), '{"foo": 1}',  # missing fields
                               json.dumps(bad_time), json.dumps(no_time), json.dumps(junk_time),
                               _reading_row(0, 30)]) + "\n")
    windows = {"local/short": window(70, 5)}
    history = qa.readings(path, windows, NOW, False)
    assert [r["used"] for r in history["local/short"]] == [10, 20, 30]
    assert history.corrupt_lines == 6


def test_readings_skip_times_that_would_stop_every_decision(tmp_path):
    """No reset, or a time without zone: job matching would raise on each later call (review of 7df291fd)."""
    path = tmp_path / "readings.jsonl"
    good = json.loads(_reading_row(-1, 20))
    naive = NOW.replace(tzinfo=None).isoformat()
    bad = [dict(good, reset=None), dict(good, time=naive), dict(good, reset=naive), dict(good, reset="soon")]
    path.write_text("\n".join(json.dumps(r) for r in bad + [good]) + "\n")
    history = qa.readings(path, {"local/short": window(70, 5)}, NOW, False)
    assert [r["used"] for r in history["local/short"]][:1] == [20]
    assert history.corrupt_lines == 4


def test_readings_compact_over_512kib_to_last_30_days(tmp_path):
    path = tmp_path / "readings.jsonl"
    old = [_reading_row(-40, i % 90) for i in range(6500)]  # >512 KiB of stale rows
    recent = _reading_row(-1, 42)
    path.write_text("\n".join(old + ["{corrupt", recent]) + "\n")
    assert path.stat().st_size > 524288
    windows = {"local/short": window(70, 5)}
    qa.readings(path, windows, NOW, True)
    assert path.stat().st_size < 524288
    lines = path.read_text().splitlines()
    assert "{corrupt" not in lines
    for line in lines:
        row = json.loads(line)
        assert datetime.fromisoformat(row["time"]) >= NOW - timedelta(days=30)
    assert _reading_row(-1, 42) in lines
    assert _reading_row(-40, 0) not in lines


def test_readings_compaction_needs_a_quarter_removed(tmp_path):
    path = tmp_path / "readings.jsonl"
    # Only ~10% stale: a writing call must leave the file byte-identical.
    lines = ([_reading_row(-40, i % 90) for i in range(700)]
             + [_reading_row(-1, i % 90) for i in range(6300)])
    path.write_text("\n".join(lines) + "\n")
    assert path.stat().st_size > 524288
    saved = path.read_bytes()
    qa.readings(path, {}, NOW, True)
    assert path.read_bytes() == saved
    # About half stale: compaction rewrites to the last 30 days.
    lines = ([_reading_row(-40, i % 90) for i in range(3000)]
             + [_reading_row(-1, i % 90) for i in range(3000)])
    path.write_text("\n".join(lines) + "\n")
    qa.readings(path, {}, NOW, True)
    assert path.stat().st_size < 524288
    assert all(datetime.fromisoformat(json.loads(l)["time"]) >= NOW - timedelta(days=30)
               for l in path.read_text().splitlines())


def _ample_windows(cfg, **overrides):
    wins = {}
    for spec in cfg["targets"].values():
        for k in spec["costs"]:
            hours = 100 if any(s in k for s in ("weekly", "seven_day", "primary", "monthly")) else 1
            wins[k] = window(90, hours)
    wins.update(overrides)
    return wins


def test_author_family_blocks_same_family_review(cfg):
    wins = _ample_windows(cfg)
    for author in ("gpt", "codex"):
        result = rr.rank(cfg, wins, {}, "review", NOW, author=author)
        blocked = {row["name"]: row["reasons"] for row in result["blocked"]}
        for name in ("astra_medium", "astra"):
            assert "author_family" in blocked[name]
        assert result["ranked"] and result["ranked"][0]["name"] not in ("astra_medium", "astra")
    result = rr.rank(cfg, wins, {}, "review", NOW, author="claude")
    blocked = {row["name"]: row["reasons"] for row in result["blocked"]}
    assert "author_family" in blocked["sonnet56"]
    result = rr.rank(cfg, wins, {}, "review", NOW, author="gemini")
    blocked = {row["name"]: row["reasons"] for row in result["blocked"]}
    assert "author_family" in blocked["helium"]


def test_plan_review_never_lands_on_build_family(cfg):
    # Only Codex windows can carry work, so an unconstrained plan puts both jobs on GPT.
    wins = _ample_windows(cfg)
    for k in list(wins):
        if not k.startswith("codex/"):
            wins[k] = window(6, 1)
    wins["codex/primary"] = window(90, 100)
    jobs = [dict(role="complex_solo"), dict(role="review")]
    result = rr.plan(cfg, jobs, NOW, (wins, {}, {}, {}, {}, {}))
    assert result["assignments"][0] in ("astra_medium", "astra")
    assert result["assignments"][1] is None
    assert result["assigned"] == 1


def test_plan_review_entry_author_blocks_family(cfg):
    wins = _ample_windows(cfg)
    jobs = [dict(role="review", author="gpt")]
    result = rr.plan(cfg, jobs, NOW, (wins, {}, {}, {}, {}, {}))
    assert result["assignments"][0] not in ("astra_medium", "astra")


def test_author_names_cover_every_provider_and_model_in_config(cfg):
    wins = _ample_windows(cfg)
    out = rr.rank(cfg, wins, {}, "review", NOW, author="opencode")
    blocked = {row["name"]: row["reasons"] for row in out["blocked"]}
    assert "author_family" in blocked["gemini_decision2"]
    out = rr.rank(cfg, wins, {}, "implementation", NOW, author="opencode")
    blocked = {row["name"]: row["reasons"] for row in out["blocked"]}
    assert "author_family" in blocked["deepseek"]
    out = rr.rank(cfg, wins, {}, "implementation", NOW, author="opencode-go/deepseek-v4.1-flash")
    blocked = {row["name"]: row["reasons"] for row in out["blocked"]}
    assert "author_family" in blocked["deepseek"]
    out = rr.rank(cfg, wins, {}, "review", NOW, author="opencode-go/deepseek-v4.1-flash")
    blocked = {row["name"]: row["reasons"] for row in out["blocked"]}
    assert "author_family" not in blocked.get("gemini_decision2", [])
    out = rr.rank(cfg, wins, {}, "review", NOW, author="antigravity_sv")
    blocked = {row["name"]: row["reasons"] for row in out["blocked"]}
    assert "author_family" in blocked["helium_sv"]


def test_unknown_author_is_an_error_listing_valid_names(cfg):
    wins = _ample_windows(cfg)
    with pytest.raises(rr.RouterError) as err:
        rr.rank(cfg, wins, {}, "review", NOW, author="anthropic")
    message = str(err.value)
    assert "anthropic" in message
    for valid in ("opencode", "deepseek", "gpt", "codex", "claudeAgent", "astra_medium"):
        assert valid in message


def _only_windows(cfg, keep_prefix):
    wins = _ample_windows(cfg)
    for k in list(wins):
        if not k.startswith(keep_prefix):
            wins[k] = window(2, 1)
    return wins


def test_plan_only_build_roles_set_the_review_author(cfg):
    # test does not author: both jobs may land on GPT.
    wins = _only_windows(cfg, "codex/")
    wins["codex/primary"] = window(90, 100)
    jobs = [dict(role="test"), dict(role="review")]
    result = rr.plan(cfg, jobs, NOW, (wins, {}, {}, {}, {}, {}))
    assert result["assignments"][0] in ("astra_medium", "astra")
    assert result["assignments"][1] in ("astra_medium", "astra")
    # planning does not author either: Claude may plan and review.
    wins = _only_windows(cfg, "claudeAgent/")
    jobs = [dict(role="planning"), dict(role="review")]
    result = rr.plan(cfg, jobs, NOW, (wins, {}, {}, {}, {}, {}))
    assert result["assignments"][0] in ("opus56", "opus56_high")
    assert result["assignments"][1] == "sonnet56"
    # routine_coding is a build role: its review must leave the GPT family.
    cfg["roles"]["routine_coding"] = ["astra"]
    wins = _only_windows(cfg, "codex/")
    wins["codex/primary"] = window(90, 100)
    jobs = [dict(role="routine_coding"), dict(role="review")]
    result = rr.plan(cfg, jobs, NOW, (wins, {}, {}, {}, {}, {}))
    assert result["assignments"][0] == "astra"
    assert result["assignments"][1] is None


def test_orchestrate_only_review_prefers_astra_when_not_gpt_authored(cfg):
    wins = _ample_windows(cfg)
    wins["claudeAgent/five_hour"] = window(10, 1)  # below 20 points: orchestrate_only
    wins["codex/primary"] = window(15, 100)
    assert rr.mode(wins, NOW, {}) == "orchestrate_only"
    result = rr.rank(cfg, wins, {}, "review", NOW, author="claude")
    names = [row["name"] for row in result["ranked"]]
    assert names[:2] == ["astra_medium", "astra"]
    # A GPT-authored review is blocked from GPT targets entirely, preference or not.
    result = rr.rank(cfg, wins, {}, "review", NOW, author="gpt")
    names = [row["name"] for row in result["ranked"]]
    assert "astra_medium" not in names and "astra" not in names
