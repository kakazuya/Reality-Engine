"""Synthetic, store-free regression checks for the paired document bridge."""
from copy import deepcopy
from urllib.parse import quote

import pytest

from reality_engine.scripts import paired_filings as paired


@pytest.mark.parametrize("given,target,ok", [(101,100,True),(101.01,100,False),
    (-100,100,False),(-99,-100,True),(0,0,True),(1,0,False),("NaN",100,False)])
def test_numeric_tolerance(given,target,ok):
    assert paired.within_one_percent(given,target) is ok


def test_second_turn_is_bound_to_original_thread_and_packet():
    child = "thread:example"
    a = dict(key="turn",thread=child,material=True,packet_hash="digest",task_id="send",
             target=dict(providerInstanceId="account",model="m",options={"effort":"high"}),
             reserved_at="2026-10-01T00:00:00Z",deadline="2026-10-01T00:01:00Z")
    identity = dict(status="completed",providerInstanceId="account",model="m",executedModel="m-high")
    run = dict(**identity,ordinal=2,runId="run:thread:"+quote(child,safe="")+":ordinal:2",
               requestedAt="2026-10-01T00:00:01Z",startedAt="2026-10-01T00:00:02Z",
               completedAt="2026-10-01T00:01:20Z")
    raw=dict(**identity,taskId="send",childThreadId=child,link="t3-thread://local/"+child,
             runs=[run],summary="reply",options=[{"id":"effort","value":"high"}],
             items=[dict(type="user_message",packet_hash="digest",status="completed"),
                    dict(type="assistant_message",text="reply",status="completed")])
    assert paired.matches(a,raw)
    for change in [{"childThreadId":"other"},{"summary":"altered"},{"options":[]},{"providerInstanceId":"b"}]:
        assert not paired.matches(a,raw|change)
    wrong=deepcopy(raw)
    wrong["items"][0]["packet_hash"]="other"
    assert not paired.matches(a,wrong)
    wrong=deepcopy(raw)
    wrong["items"].append(dict(type="command_execution",status="completed"))
    assert not paired.matches(a,wrong)


def test_no_duplicate_claim_or_arbitrary_issuer():
    with pytest.raises(ValueError):
        paired.init({"already":"claimed"}, paired.REQUEST)
    with pytest.raises(ValueError):
        paired.init({}, "publish everything")
