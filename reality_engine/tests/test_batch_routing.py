"""Historical rollover replay. No calls to the live cache, ledger or provider."""
from copy import deepcopy
from datetime import datetime, timedelta
import json

import pytest

from reality_engine.scripts import role_router as rr, workflow, workflow_context


def ist(time):
    return datetime.fromisoformat("2026-12-20T" + time + "+05:30")


BEFORE = ist("18:59:28")
RESET = ist("19:04:38")
AFTER = ist("19:05:50")
MODEL = "gemini-helium"
SV, NEO = "antigravity_sv", "antigravity"
PIN = {"model": MODEL, "effort": "high"}


def fixture(folder, now, *, previous=False, neo_left=40.98, neo_age=1):
    cfg = rr.read(rr.POLICY)
    # Historical replay pins the 2026-12-20 role membership and SV preference;
    # live routing flips (e.g. 21 Dec Claude 5.6 policy) must not rewrite it.
    cfg["max_age_seconds"] = 600  # the limit of that day
    cfg["roles"] = {
        "planning": ["astra", "sonnet", "ember"],
        "implementation": ["ember", "sonnet", "helium", "astra", "helium_sv"],
        "review": ["sonnet", "astra", "ember", "helium", "helium_sv"],
        "routine_research": ["helium", "ember", "sonnet", "helium_sv"],
        "test": ["ember", "helium", "sonnet", "helium_sv", "astra"],
    }
    cfg["preference"] = {
        "name": "helium_sv",
        "roles": ["implementation", "test", "review"],
        "window": "antigravity_sv/gemini-weekly",
        "from": "2026-12-20T17:53:00+05:30",
        "until": "2026-12-20T19:04:38+05:30",
    }
    for alias, provider in [("helium", NEO), ("helium_sv", SV)]:
        spec = cfg["targets"][alias]
        assert spec["target"]["providerInstanceId"] == provider
        old = now < RESET or previous
        near = provider == NEO
        weekly = ist("23:44:17") if near else RESET if old else RESET + timedelta(days=7)
        short = ist("00:23:27")+timedelta(days=1) if near else ist("22:11:12")
        rem = neo_left if near else 16.7946 if old else 100
        stamp = now - timedelta(seconds=neo_age if near else 1)
        if previous and not near:
            stamp = RESET-timedelta(seconds=1)
        info = {"instanceId":provider, "enabled":True, "installed":True, "status":"ready",
                "models":[{"slug":MODEL,"isCustom":False,"capabilities":{"optionDescriptors":[
                    {"id":"thought_level","options":[{"id":"high"}]}]}}],
                "usageLimits":{"checkedAt":stamp.isoformat(),"windows":[
                    {"id":"gemini-5h","resetsAt":short.isoformat(),"usedPercent":0 if near else 23.37},
                    {"id":"gemini-weekly","resetsAt":weekly.isoformat(),"usedPercent":100-rem}]}}
        (folder/(provider+".json")).write_text(json.dumps(info))
    return cfg


def test_observed_order_and_setup_miss(tmp_path):
    cfg = fixture(tmp_path, BEFORE)
    req = dict(**PIN, runway_seconds=300)
    brief = rr.route(cfg,tmp_path,{},BEFORE,"implementation",**req)
    assert brief["target"]["providerInstanceId"] == SV
    long = rr.route(cfg,tmp_path,{},BEFORE,"implementation",**req,auto_provider=True,setup_seconds=572)
    assert long["target"]["providerInstanceId"] == NEO
    assert long["intake"]["required_seconds"] == 872
    miss, = long["intake"]["warnings"]
    assert miss["seconds_to_reset"] == 310 and miss["reason"] == "insufficient_runway"
    assert rr.instant(miss["start_before"]) == ist("18:50:06")
    pinned = rr.route(cfg,tmp_path,{},BEFORE,"implementation",**req,provider=SV,setup_seconds=572)
    assert pinned["target"] is None and pinned["intake"]["warnings"] == [miss]


@pytest.mark.parametrize("role", ["implementation","test","review","routine_research"])
def test_fresh_reset_favours_neo_despite_score(tmp_path,role):
    cfg = fixture(tmp_path, AFTER)
    for explicit in (False,True):
        rows = rr.route(cfg,tmp_path,{},AFTER,role,**PIN,auto_provider=explicit,runway_seconds=300)
        assert rows["target"]["providerInstanceId"] == NEO
        first,second = rows["ranked"]
        assert first["score"] < second["score"]
        assert not first["preferred"] and not second["preferred"]
        assert first["expiry_priority_at"] and not second["expiry_priority_at"]
    exact = rr.route(cfg,tmp_path,{},AFTER,role,provider=SV,**PIN)
    assert exact["target"]["providerInstanceId"] == SV
    assert len(exact["ranked"]) == 1


def test_pre_reset_observation_never_refills(tmp_path):
    cfg = fixture(tmp_path, AFTER, previous=True)
    before_refresh = rr.route(cfg,tmp_path,{},AFTER,"review",provider=SV,**PIN)
    assert not before_refresh["target"]
    assert any("reset_needs_refresh" in r for b in before_refresh["blocked"] for r in b["reasons"])
    cfg = fixture(tmp_path, AFTER, neo_age=601)
    assert rr.route(cfg,tmp_path,{},AFTER,"review",**PIN)["target"]["providerInstanceId"] == SV
    cfg = fixture(tmp_path, AFTER, neo_left=3.9)
    assert rr.route(cfg,tmp_path,{},AFTER,"review",**PIN)["target"]["providerInstanceId"] == SV


def test_no_unrelated_fallback_or_pin_override(tmp_path):
    cfg = fixture(tmp_path, AFTER,previous=True,neo_left=0)
    assert rr.route(cfg,tmp_path,{},AFTER,"review",**PIN,auto_provider=True)["target"] is None
    for args in ({"provider":SV, **PIN},{"model":MODEL},{"effort":"high"},{}):
        with pytest.raises(rr.RouterError):
            rr.route(cfg,tmp_path,{},AFTER,"review",auto_provider=True,**args)
    with pytest.raises(rr.RouterError):
        rr.route(cfg,tmp_path,{},AFTER,"review",**PIN,setup_seconds=3,runway_seconds=4,reserve="no")
    assert not rr.route(cfg,tmp_path,{},AFTER,"planning",**PIN)["target"]
    wrong = fixture(tmp_path, AFTER)
    wrong["targets"]["helium"]["subscription_only"]=False
    assert rr.route(wrong,tmp_path,{},AFTER,"review",**PIN)["target"]["providerInstanceId"] == SV


def test_same_batch_rechecks_on_review_and_retains_original_hold(tmp_path, monkeypatch):
    cfg=fixture(tmp_path, BEFORE)
    jobs={}
    moment=[BEFORE]
    def fake(role,*args):
        params=dict(zip(args[1::2],args[2::2]))
        assert args[0]=="--auto-provider" and "--provider" not in args
        return rr.route(cfg,tmp_path,jobs,moment[0],role,**PIN,auto_provider=True,
                        runway_seconds=int(params["--runway-seconds"]),
                        setup_seconds=int(params["--setup-seconds"]) if "--setup-seconds" in params else None,
                        reserve=params.get("--reserve"))
    monkeypatch.setattr(workflow,"router",fake)
    batch=workflow.BatchRoute(MODEL,"high",None,300)
    plan=batch.intake("implementation",572)
    assert plan["provisional"]==["helium"] and NEO not in plan["worker_args"]
    first=batch.reserve("implementation","first")
    assert first["target"]["providerInstanceId"]==SV
    frozen=deepcopy(jobs["first"])
    moment[0]=AFTER
    fixture(tmp_path,AFTER)
    second=batch.reserve("review","second")
    assert second["target"]["providerInstanceId"]==NEO
    assert jobs["first"]==frozen and second["held_before_pct"][SV+"/gemini-weekly"]==1
    assert rr.settle(jobs,"first",AFTER,cancelled=False,actual=[SV,MODEL+"-high","high"])["status"]=="awaiting_fresh_usage"


def test_historical_contract_remains_exact_and_expired(monkeypatch):
    assert workflow_context.TARGET==dict(**PIN,provider=SV)
    assert workflow_context.EXPIRES==RESET
    monkeypatch.setattr(workflow,"clock",lambda:AFTER)
    monkeypatch.setattr(workflow,"router",lambda *a:pytest.fail("expired route attempted"))
    with pytest.raises(ValueError,match="authorisation"):
        workflow.reserve({"stage":"claimed","attempts":[],"id":"prior"},
                         type("Ctx",(),{"brief":lambda _: "old"})())


def test_only_declared_long_windows_win_and_every_limit_binds():
    spec=lambda name: dict(target=dict(providerInstanceId=name,model="same",options={"effort":"high"}),
                           subscription_only=True, costs={name+"/short":5,name+"/month":1},expiry_windows=["month"])
    cfg=dict(roles={"test":["a","b"]},targets={"a":spec("a"),"b":spec("b")},version=1,
             max_age_seconds=600,buffer_pct=3)
    def reading(left,hours):
        return dict(remaining_pct=left,observed_at=AFTER.isoformat(),resets_at=(AFTER+timedelta(hours=hours)).isoformat())
    windows={"a/short":reading(100,.25),"a/month":reading(99,400),
             "b/short":reading(35,3),"b/month":reading(15,5)}
    def pick():
        return rr.rank(cfg,windows,{},"test",AFTER,model="same",effort="high")["target"]["providerInstanceId"]
    assert pick()=="b"
    windows["b/short"]=reading(7,3)
    assert pick()=="a"
    cfg["targets"]["a"]["expiry_windows"]=["missing"]
    with pytest.raises(ValueError):
        rr.validate(cfg)


def test_batch_route_accepts_slashed_model_name():
    batch = workflow.BatchRoute("opencode-go/deepseek-v4.1-flash", "max", None, 300)
    assert batch.arguments() == ["--auto-provider", "--model",
                                  "opencode-go/deepseek-v4.1-flash", "--effort", "max",
                                  "--runway-seconds", "300"]
