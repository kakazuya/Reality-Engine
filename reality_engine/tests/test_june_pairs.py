"""Model-free checks for the offline June trial."""
import pytest

from reality_engine.scripts import june_pairs as trial, june_pairs_replay as replay


def test_partition():
    data = {"docs": [{"s": str(i//2), "t": str(i % 2), "company": "test",
                     "known": "2026-08-01", "pages": ["context"]} for i in range(20)],
            "refs": {"private": "DO_NOT_LEAK"}}
    groups = [trial.group(data, lane) for lane in trial.LANES]
    assert sorted(int(x["s"])*2+int(x["t"]) for g in groups for x in g) == list(range(20))
    for lane, group in zip(trial.LANES, groups):
        assert len({x["s"] for x in group}) == len(group)
        text = trial.packet(data, lane)
        assert "DO_NOT_LEAK" not in text and "April-June 2026" in text
        assert "[RE_PROPOSAL_ONLY]" in text and "July-September" not in text


@pytest.mark.parametrize("value,valid,expected", [
    ("99", True, "within 1%"), ("101.01", True, "conflict"),
    ("-100", True, "conflict"), ("100", False, "unverified"),
])
def test_scope_before_number(value, valid, expected):
    answer = {"scope": "consolidated", "unit": "INR crore", "v": value}
    ref = {"R": 1_000_000_000, "unit": "INR", "end": trial.QUARTER}
    assert replay.corroboration("R", answer, ref, valid) == expected
    assert replay.corroboration("K", answer, ref, valid) == "unverified"
    assert replay.corroboration("R", answer, dict(ref, end="2026-09-30"), valid) == "unverified"
    assert replay.corroboration("R", dict(answer, scope="standalone"), ref, valid) == "unverified"


def test_page_and_exact_quote():
    doc = {"pages": ["Outlook: • subject to permission", "cell production 259"]}
    assert replay.literal(doc, {"p": 2, "q": "cell production 259"})
    for p in (True, -1, 0, 1, 3):
        assert not replay.literal(doc, {"p": p, "q": "cell production 259"})
    assert not replay.literal(doc, {"p": 1, "q": "Outlook: subject to permission"})
    assert not replay.literal(doc, {"p": 1, "q": ""})


def test_unknown_assignment_has_no_side_effects():
    with pytest.raises(ValueError):
        trial.init({}, "publish")
    with pytest.raises(ValueError):
        trial.init({"a": {}}, trial.REQUEST)



def test_preflight_capacity_and_separation():
    docs = [dict(s=str(i//2), isin=str(i//2), sha=str(i), company="test", t=str(i%2),
                 known="2026-08-01", pages=["test"]) for i in range(20)]
    trial.check_groups({"docs": docs})
    docs[0]["pages"] = ["🚀"*60000]
    with pytest.raises(ValueError, match="message limit"):
        trial.check_groups({"docs": docs})
    docs[0]["pages"] = ["test"]
    docs[0]["isin"] = docs[2]["isin"]
    with pytest.raises(ValueError, match="paired"):
        trial.check_groups({"docs": docs})


@pytest.mark.skipif(not (trial.BASE/"pregrade.json").exists(), reason="PC-only receipt archive")
def test_offline_binding():
    rows = replay.replay()
    assert len(rows) == 80
    data = trial.rr.read(trial.BASE/"frozen.json")
    jobs = trial.rr.read(trial.BASE/"pregrade.json")["jobs"]
    holds = trial.rr.read(trial.BASE/"holds.json")
    jobs["a"]["attempts"][1]["evidence"]["summary"] = "{}"
    with pytest.raises(ValueError, match="receipt mismatch"):
        replay.readings(data, jobs, holds)
