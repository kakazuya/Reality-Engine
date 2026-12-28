"""Read-only replay of this dated synthetic T3 study. No launch, approval or release."""
import json
import hashlib
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from reality_engine.scripts import workflow as flow
from reality_engine.scripts import workflow_context as wc
from reality_engine.scripts.role_router import instant, require

BASE = Path("D:/RealityEngine/reports/2026-12-20_workflow")
PIN = "f8f896f1b476d2f3b457bc446727d7a99f89089678443898d4609776ce98a8e2"
CHECKER = "0b1c3ff768c90c26e0c63a0aa9e10627f9c685d93997b016477f9a86030f7ead"
STEPS = {"signed": ["pending_review", "accepted_offline"],
         "cutoff": ["pending_review", "repair", "accepted_offline"],
         "units": ["pending_review", "dependency", "pending_review", "accepted_offline"]}


def read(name):
    return json.loads((BASE / (name + ".json")).read_bytes())


def verify():
    source = Path(wc.__file__).read_bytes().replace(b"\r\n", b"\n")
    require(hashlib.sha256(source).hexdigest() == CHECKER, "changed checker")
    data = (BASE / "events.json").read_bytes()
    require(hashlib.sha256(data).hexdigest() == PIN, "changed workflow evidence")
    jobs = json.loads(data)["jobs"]
    require(set(jobs) == {"wf20-" + n for n in STEPS}, "assignment mismatch")
    holds = read("holds")
    seen = set()
    for name, outcomes in STEPS.items():
        job = jobs["wf20-" + name]
        require(job["stage"] == "accepted_offline" and job["name"] == name, "bad final state")
        original = job["contexts"][0]
        require(len(job["contexts"]) == (2 if name == "units" else 1), "unexpected expansion")
        if name == "units":
            require(job["contexts"][1] == original | {"supplement": wc.SUPPLEMENT}, "scope drift")
            require(read("held")["context"] == wc.digest(original) and
                    read("held")["stage"] == "dependency" and "error" in read("rejected-supply"),
                    "missing dependency checkpoint")
        require(job["repairs"] == int(name == "cutoff"), "unexpected repair")
        require(len(job["attempts"]) == len(outcomes), "unexpected attempts")
        expected = ["claimed"]
        for i, (a, outcome) in enumerate(zip(job["attempts"], outcomes, strict=True)):
            # The current handoff no longer authorises these tasks. Verify the
            # original fingerprint chain without reactivating any permission.
            expanded = name == "units" and i >= 2
            ctx = replace(wc.assemble(job["request"], expanded=expanded),
                          handoff_hash=original["handoff_hash"],
                          acceptance_hash=original["acceptance_hash"])
            require(ctx.record() == job["contexts"][int(expanded)], "changed acceptance or task")
            raw, hold = a["evidence"], holds[a["key"]]
            require(a["key"] == job["id"] + "-" + str(i+1) and a["task_id"] not in seen,
                    "duplicate or wrong attempt")
            seen.add(a["task_id"])
            require(hold["verified"] is True and a["verified"] is True and hold["role"] == a["role"]
                    and hold["start"] == a["reserved_at"] and hold["deadline"] == a["deadline"]
                    and hold["expected"] == [raw["providerInstanceId"], raw["executedModel"],
                                             raw["options"][0]["value"]]
                    and instant(raw["runs"][0]["completedAt"]) <= instant(hold["end"]) < wc.EXPIRES,
                    "unverified reservation")
            draft = {"attempts": deepcopy(job["attempts"][:i+1]), "history": []}
            flow.grade(draft, ctx)
            require(draft["stage"] == outcome and draft["attempts"][-1]["grade"] == a["grade"],
                    "replay failed")
            if i == 2:
                require(a.get("clarification", False) == (name == "cutoff"), "wrong clarification")
                expected.append("pending_review" if name == "cutoff" else "claimed")
            expected.extend(["reserved", "in_flight", "submitted", outcome])
        require(expected == [event["state"] for event in job["history"]], "state sequence")
        result = read(name + "-resume")
        require(result["published"] is False and result["current"] is True and
                result["candidate"] == job["candidate"] == draft["candidate"], "restart mismatch")
    require(len(seen) == 9, "unmatched worker count")
    advisers = read("advisers")
    require(len(advisers) == 5 and len(holds) == 14, "supporting jobs")
    for row in advisers:
        h = holds[row["key"]]
        require(row["status"] == "completed" and h["verified"] and
                h["expected"] == [row["provider"], row["executedModel"], row["options"][0]["value"]]
                and instant(h["start"]) <= instant(row["requestedAt"]) < instant(h["deadline"])
                and instant(row["completedAt"]) <= instant(h["end"]) < wc.EXPIRES,
                "supporting receipt")
    return {"assignments": 3, "submissions": 4, "reviews": 5, "advisers": 5,
            "accepted_offline": 3, "published": 0}


if __name__ == "__main__":
    print(json.dumps(verify()))
