"""Explicit pre-live contract. All gates must fail until delivery exists.

live_tick(root, card, inspect, send) must commit attempts.json before send.
Its key is the stable card key, its value a unique positive attempt number.
send(number, alias) calls receive_once(root, number, alias, accept), whose
durable deduplication must survive a fresh process. Fake ports only.

live_tick must also compare each read with the card: the reviewer's state
family must differ from the card author's family and state generation must
equal the card's generation. Two different cards sent concurrently each get
one delivery with distinct positive attempt numbers.
"""

from concurrent.futures import ThreadPoolExecutor
import json
from multiprocessing import get_context

import pytest

from reality_engine.scripts import dispatch

STATE = dict(pc_online=True, generation=4, owner="PC", fresh=True, reset=False,
             alias="astra", family="gpt", held=True, permitted=True)
JOB = dict(id="review1", attempt=1, revision=1, author="claude", role="review",
           owner="captain", deadline="2099-01-01T00:00:00Z", generation=4)


def receiver(root, number, alias):
    receive = getattr(dispatch, "receive_once", None)
    assert callable(receive), "BLOCK LIVE: no durable receiver"

    def accept():
        with (root / "accepted").open("a", encoding="ascii") as stream:
            stream.write(f"{number} {alias}\n")
        return True

    return receive(root, number, alias, accept)


def exercise(root, change=None, lose=False, job=None, always=None, state=None):
    tick = getattr(dispatch, "live_tick", None)
    assert callable(tick), "BLOCK LIVE: no fault-tested live adapter"
    card = JOB if job is None else job
    base = STATE | (state or {})
    count = 0

    def inspect():
        nonlocal count
        count += 1
        if always is not None:
            return base | always
        return base | (change if count > 1 and change else {})

    def send(number, alias):
        # Count even failed sends. A receiver rejection cannot hide a resend.
        with (root / "sent").open("a", encoding="ascii") as stream:
            stream.write(f"{number} {alias}\n")
        assert count >= 2 and type(number) is int and number > 0
        attempts = json.loads((root / "attempts.json").read_text())
        assert attempts[dispatch.key(card)] == number
        assert receiver(root, number, alias) is True
        if lose:
            raise TimeoutError("acknowledgment lost after receiver accepted")
        return True

    return tick(root, card, inspect, send)


def once(root):
    sent = (root / "sent").read_text().splitlines()
    assert len(sent) == 1 and sent[0].endswith(" astra")
    assert (root / "accepted").read_text().splitlines() == sent
    return int(sent[0].split()[0])


def test_two_dispatchers_one_delivery(tmp_path):
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(exercise, [tmp_path, tmp_path]))
    once(tmp_path)
    # A second card and attempt 2 are distinct delivery numbers, not 1 again.
    second = dict(JOB, id="review2")
    again = dict(JOB, attempt=2, previous="astra")
    exercise(tmp_path, job=second)
    exercise(tmp_path, job=again)
    sent = (tmp_path / "sent").read_text().splitlines()
    assert len(sent) == 3
    numbers = [int(line.split()[0]) for line in sent]
    assert len(set(numbers)) == 3 and all(number > 0 for number in numbers)
    attempts = json.loads((tmp_path / "attempts.json").read_text())
    assert attempts[dispatch.key(JOB)] == numbers[0]
    assert attempts[dispatch.key(second)] == numbers[1]
    assert attempts[dispatch.key(again)] == numbers[2]
    assert (tmp_path / "accepted").read_text().splitlines() == sent
    # Two different cards sent concurrently: both delivered once, distinct numbers.
    different = tmp_path / "different-cards"
    different.mkdir()
    left = dict(JOB, id="review-a")
    right = dict(JOB, id="review-b")
    with ThreadPoolExecutor(2) as pool:
        list(pool.map(lambda item: exercise(different, job=item), [left, right]))
    sent = (different / "sent").read_text().splitlines()
    assert len(sent) == 2
    numbers = [int(line.split()[0]) for line in sent]
    assert len(set(numbers)) == 2 and all(number > 0 for number in numbers)
    attempts = json.loads((different / "attempts.json").read_text())
    assert set(attempts) == {dispatch.key(left), dispatch.key(right)}
    assert (different / "accepted").read_text().splitlines() == sent


def test_lost_start_never_resends(tmp_path):
    assert exercise(tmp_path, lose=True) == "reconcile"
    number = once(tmp_path)
    with get_context("spawn").Pool(1) as fresh:
        assert fresh.apply_async(exercise, (tmp_path,)).get(20) == "reconcile"
    assert once(tmp_path) == number
    with get_context("spawn").Pool(1) as fresh:
        assert fresh.apply_async(receiver, (tmp_path, number, "astra")).get(20) is False
    once(tmp_path)


@pytest.mark.parametrize(
    "change",
    [{"reset": True}, {"fresh": False}, {"family": "claude"}, {"pc_online": False},
     {"generation": 5}, {"held": False}, {"permitted": False}],
    ids=["reset", "stale", "family", "partition", "handover", "lost-hold", "policy"],
)
def test_recheck_at_launch(tmp_path, change):
    control = tmp_path / "control"
    control.mkdir()
    exercise(control)
    once(control)
    assert exercise(tmp_path, change) == "refused"
    assert not (tmp_path / "sent").exists()
    # A bad state on both reads is refused, never accepted because they agree.
    bad = tmp_path / "both-bad"
    bad.mkdir()
    assert exercise(bad, always=change) == "refused"
    assert not (bad / "sent").exists()
    if change == {"family": "claude"}:
        # Family is compared with the card, both ways, not hard-coded.
        reverse = tmp_path / "reverse-family"
        reverse.mkdir()
        exercise(reverse, job=dict(JOB, author="gpt"), state={"family": "claude"})
        once(reverse)
        same = tmp_path / "same-family"
        same.mkdir()
        assert exercise(same, job=dict(JOB, author="gpt"), state={"family": "gpt"}) == "refused"
        assert not (same / "sent").exists()
    if change == {"generation": 5}:
        stale = tmp_path / "stale-generation"
        stale.mkdir()
        assert exercise(stale, job=dict(JOB, generation=3)) == "refused"
        assert not (stale / "sent").exists()
