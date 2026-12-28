"""Host-driven, non-publishing workflow for the three approved synthetic requests."""
from __future__ import annotations

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
import subprocess
import sys
from urllib.parse import unquote

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from reality_engine.scripts import role_router as rr
from reality_engine.scripts import workflow_context as wc

STORE = rr.LEDGER.parent.parent / "disposable_workflow" / "claims.json"
NEXT = {
    "claimed": "reserve implementation",
    "reserved": "reconcile this exact T3 request, never launch twice",
    "in_flight": "await terminal evidence for the bound T3 task",
    "submitted": "check the untrusted response",
    "pending_review": "reserve independent review",
    "dependency": "request certified v2.csv from the controller",
    "repair": "inspect failure before bounded retry",
    "accepted_offline": "stop, no publication",
    "invalid": "stop and obtain fresh authorisation",
}


def clock():
    return datetime.now(rr.UTC)


def router(*args: str) -> dict:
    p = subprocess.run([sys.executable, "-I", "-B", str(rr.POLICY.with_suffix(".py")), *args],
                       capture_output=True, text=True, check=False)
    out = json.loads(p.stdout, object_pairs_hook=rr.unique)
    rr.require(p.returncode in (0, 2, 3), "check router reservation or reconcile existing hold")
    return out


@dataclass(frozen=True)
class BatchRoute:
    """Only persist the user's constraints, never a previous worker's selected T3 target."""
    model: str
    effort: str
    provider: str | None  # None means an explicitly authorised equivalent account.
    runway_seconds: int

    def arguments(self):
        rr.require(rr.model_identifier(self.model) and rr.identifier(self.effort)
                   and (self.provider is None or rr.identifier(self.provider))
                   and type(self.runway_seconds) is int and self.runway_seconds > 0,
                   "invalid batch constraints")
        selection = ["--auto-provider"] if self.provider is None else ["--provider", self.provider]
        return [*selection, "--model", self.model, "--effort", self.effort,
                "--runway-seconds", str(self.runway_seconds)]

    def intake(self, role: str, setup_seconds: int):
        rr.require(type(setup_seconds) is int and setup_seconds >= 0, "invalid setup seconds")
        args = self.arguments()
        preview = router(role, *args, "--setup-seconds", str(setup_seconds))
        rr.require("intake" in preview, "invalid intake preview")
        return {"status": preview["status"], "role": role, "worker_args": args,
                "intake": preview["intake"], "blocked": preview["blocked"],
                "provisional": [r["name"] for r in preview["ranked"]]}

    def reserve(self, role: str, key: str):
        # Called anew even for review or repair of the same assignment.
        out = router(role, *self.arguments(), "--reserve", key)
        if out["status"] != "unavailable":
            t = out["target"]
            rr.require(out["status"] == "reserved" and t and
                       (self.provider is None or t["providerInstanceId"] == self.provider)
                       and t["model"] == self.model and list(t["options"].values()) == [self.effort],
                       "no matching launch receipt")
        return out


def context(job):
    ctx = wc.assemble(job["request"], expanded=len(job["contexts"]) > 1)
    rr.require(job["name"] == ctx.task.name and ctx.record() == job["contexts"][-1],
               "stale context, reauthorise")
    if ctx.supplement:
        rr.require(job["contexts"] == [wc.assemble(job["request"]).record(), ctx.record()],
                   "original context changed")
    rr.require(clock() < rr.instant(ctx.authorization_end), "authorisation expired")
    return ctx


def transition(job, state):
    job["stage"] = state
    job["history"].append({"state": state, "at": clock().isoformat()})


def matches(a, raw):
    """Verify the host-exported projection. This does not authenticate the host."""
    if len(raw["runs"]) != 1 or a["task_id"] != raw["taskId"]:
        return False
    run = raw["runs"][0]
    requested = rr.instant(run["requestedAt"])
    started = rr.instant(run["startedAt"])
    completed = rr.instant(run["completedAt"])
    expected_header = f"Act as the {a['role']} sub-agent for this task.\n\n"
    items = raw["items"]
    sent = [i["text"] for i in items if i["type"] == "user_message"]
    results = [i["text"] for i in items if i["type"] == "assistant_message"]
    return (raw["status"] == run["status"] == "completed"
                and raw["workState"] == "result_available" and raw["hasPendingChildRuns"] is False
                and raw["taskId"].replace("node:", "thread:", 1) == raw["childThreadId"]
                and raw["taskId"].endswith("%3A" + a["key"])
                and raw["childThreadId"] in raw["link"] and run["ordinal"] == 1
                and unquote(run["runId"]) == "run:thread:" + raw["childThreadId"] + ":ordinal:1"
                and rr.instant(a["reserved_at"]) <= requested < rr.instant(a["deadline"])
                and requested <= started <= completed <= clock()
                and [i["position"] for i in items] == list(range(len(items)))
                and items[-1]["type"] == "checkpoint" and items[0]["type"] == "user_message"
                and all(i["status"] == "completed" for i in items)
                and sent == [expected_header + a["packet"]]
                and results == [raw["summary"]]
                and all(i["type"] in {"user_message", "assistant_message", "reasoning", "checkpoint"}
                        for i in items)
                and run["providerInstanceId"] == raw["providerInstanceId"] == a["target"]["providerInstanceId"]
                and run["model"] == raw["model"] == a["target"]["model"]
                and run["executedModel"] == raw["executedModel"]
                and raw["options"] == [{"id": k, "value": v} for k, v in a["target"]["options"].items()])


def receipt(job, raw, *, verify=matches, recheck=context):
    """Settle a terminal T3 receipt. In-process adapters may enforce a stricter task contract."""
    a = job["attempts"][-1]
    rr.require(job["stage"] == "in_flight" and a["task_id"] == raw["taskId"], "wrong receipt")
    rr.require(raw["workState"] == "result_available" and raw["hasPendingChildRuns"] is False
               and raw["status"] in ("completed", "failed", "cancelled"), "not terminal")
    try:
        verified = verify(a, raw)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        verified = False
    # Recover after a crash between terminal settlement and saving the workflow.
    with rr.ledger(rr.LEDGER, write=False) as holds:
        hold = holds[a["key"]]
        rr.require(hold["started"] == a["reserved_at"], "mismatched reservation")
    actual = [raw["providerInstanceId"], raw["executedModel"], raw["options"][0]["value"]] if verified else []
    if not hold["finished"]:
        args = ["--provider", actual[0], "--model", actual[1], "--effort", actual[2]] if verified else ["--unverified"]
        out = router("--finish", a["key"], *args)
        verified = verified and out["status"] == "awaiting_fresh_usage"
    else:
        verified = verified and hold["verified"] and hold["expected"] == actual
    a.update(evidence=raw, evidence_hash=wc.digest(raw), verified=verified)
    try:
        recheck(job)
    except (ValueError, OSError):
        verified = False
    transition(job, "submitted" if verified else "invalid")


def checked(job, ctx):
    a = job["attempts"][-1]
    rr.require(a["verified"] and a["evidence_hash"] == wc.digest(a["evidence"])
               and a["context"] == wc.digest(ctx.record()) and matches(a, a["evidence"]), "evidence changed")
    return a["evidence"]["summary"]


def review_packet(ctx, key, author, dispute=None):
    submission = author["evidence"]["summary"]
    text = wc.packet(ctx, key, submission)
    if dispute is not None:
        rr.require(author["grade"] == wc.check(ctx, submission)
                   and matches(dispute, dispute["evidence"])
                   and dispute["evidence_hash"] == wc.digest(dispute["evidence"])
                   and dispute["verified"] and dispute["role"] == "review"
                   and dispute["packet"] == wc.packet(ctx, dispute["key"], submission)
                   and wc.parse(dispute["evidence"]["summary"])["verdict"] == "dependency",
                   "unbound clarification")
        text += (f"\nPrior review requested a dependency. Source: {ctx.evidence}, State and Log above."
                 f"\nDependency status: {ctx.task.dependency} supplied in that record."
                 "\nHost probes passed: " + ", ".join(author["grade"]["checks"]) +
                 ". Judge only the offline proposal. No release decision.")
    return text


def grade(job, ctx):
    a = job["attempts"][-1]
    text = checked(job, ctx)
    if a["role"] == "implementation":
        rr.require(a["packet"] == wc.packet(ctx, a["key"], repair=job.get("feedback", "")),
                   "submission context changed")
        a["grade"] = wc.check(ctx, text)
        transition(job, "repair" if a["grade"]["expected"] == "repair" else "pending_review")
        return
    dispute = job["attempts"][-2] if a.get("clarification") else None
    prior = job["attempts"][-3 if dispute else -2]
    submission = prior["evidence"]["summary"]
    expected = wc.check(ctx, submission)
    rr.require(prior["role"] == "implementation" and prior["verified"] and matches(prior, prior["evidence"])
               and prior["packet"] == wc.packet(ctx, prior["key"], repair=job.get("feedback", ""))
               and expected["expected"] in ("accept", "dependency")
               and prior["context"] == a["context"] and prior["task_id"] != a["task_id"]
               and wc.digest(prior["evidence"]) == prior["evidence_hash"]
               and expected == prior["grade"] and a["packet"] == review_packet(ctx, a["key"], prior, dispute),
               "review binding failed")
    try:
        result = wc.parse(text)
        rr.require(set(result) == {"why", "verdict"} and result["verdict"] == expected["expected"],
                   "independent review disagreed")
    except rr.RouterError as err:
        a["grade"] = {"failure": str(err)}
        transition(job, "repair")
        return
    a["grade"] = result
    if result["verdict"] == "accept":
        job["candidate"] = {"set": wc.parse(submission)["set"], "sha256": wc.digest(submission)}
        transition(job, "accepted_offline")
    else:
        transition(job, "dependency")


def reserve(job, ctx):
    review = job["stage"] == "pending_review"
    role = "review" if review else "implementation"
    attempts = job["attempts"]
    key = f"{job['id']}-{len(attempts)+1}"
    clarification = review and job.get("clarification", False)
    if review:
        checked(job, ctx)
        author = attempts[-2 if clarification else -1]
        packet = review_packet(ctx, key, author, attempts[-1] if clarification else None)
    else:
        packet = wc.packet(ctx, key, repair=job.get("feedback", ""))
    target = wc.TARGET
    rr.require(clock() + timedelta(seconds=240) < wc.EXPIRES, "too close to authorisation expiry")
    out = BatchRoute(**target, runway_seconds=180).reserve(role, key)
    if out["status"] == "unavailable":
        return {"blocked": out["blocked"]}
    attempts.append(dict(role=role, key=key, context=wc.digest(ctx.record()), packet=packet,
                         clarification=clarification,
                         reserved_at=out["as_of"], deadline=out["dispatch_before"], target=out["target"]))
    transition(job, "reserved")
    return {"dispatch": {"clientRequestId": key, "role": role, "task": packet,
                         "target": out["target"]}, "dispatch_before": out["dispatch_before"]}


def operate(jobs, job_id, owner, action, data=None):
    rr.require(rr.identifier(job_id) and len(job_id) <= 70 and rr.identifier(owner), "invalid job or owner")
    if action == "start":
        ctx = wc.assemble(data)
        rr.require(clock() < wc.EXPIRES, "authorisation expired")
        rr.require(job_id not in jobs and not any(j["name"] == ctx.task.name for j in jobs.values()),
                   "task or job already claimed")
        jobs[job_id] = dict(id=job_id, name=ctx.task.name, owner=owner, request=data, contexts=[ctx.record()],
                            history=[], attempts=[], repairs=0)
        transition(jobs[job_id], "claimed")
    job = jobs[job_id]
    rr.require(job["id"] == job_id and job["owner"] == owner, "ownership mismatch")
    stage = job["stage"]
    extra = {}
    if action == "resume":
        try:
            context(job)
            extra["current"] = True
        except (ValueError, OSError):
            extra["current"] = False
        if stage in ("reserved", "in_flight"):
            a = job["attempts"][-1]
            extra["reconcile"] = a.get("task_id", a["key"])
        if stage == "accepted_offline" and extra["current"]:
            replay = deepcopy(job)
            del replay["candidate"]
            grade(replay, context(job))
            rr.require(replay.get("candidate") == job["candidate"], "candidate changed")
            extra["candidate"] = replay["candidate"]
        if stage in ("claimed", "pending_review"):
            key = f"{job_id}-{len(job['attempts'])+1}"
            with rr.ledger(rr.LEDGER, write=False) as holds:
                if key in holds:
                    extra["reconcile"] = key
    elif action == "bind" and stage == "reserved":
        a = job["attempts"][-1]
        rr.require(re.fullmatch(r"node:delegated-task:command%3Amcp%3A[0-9a-f-]+%3Adelegate-task%3A"
                                + re.escape(a["key"]), data), "wrong T3 task")
        a["task_id"] = data
        transition(job, "in_flight")
    elif action == "capture":
        receipt(job, data)
    elif action == "reserve" and stage in ("claimed", "pending_review"):
        extra = reserve(job, context(job))
    elif action == "check" and stage == "submitted":
        grade(job, context(job))
    elif action == "retry" and stage == "repair":
        context(job)
        rr.require(job["repairs"] < 1, "repair budget exhausted")
        job["repairs"] += 1
        job["feedback"] = job["attempts"][-1]["grade"]["failure"]
        transition(job, "claimed")
    elif action == "clarify" and stage == "repair":
        ctx = context(job)
        rr.require(not job["repairs"] and ctx.task.name == "cutoff" and
                   data == wc.digest(ctx.history) and len(job["attempts"]) == 2,
                   "no authorised clarification")
        review_packet(ctx, "check", *job["attempts"])
        job.update(repairs=1, clarification=True)
        transition(job, "pending_review")
    elif action == "supply" and stage == "dependency":
        ctx = context(job)
        replay = deepcopy(job)
        replay["stage"] = "submitted"
        grade(replay, ctx)
        rr.require(replay["stage"] == "dependency", "dependency decision changed")
        rr.require(ctx.task.name == "units" and not ctx.supplement and data == wc.digest(wc.SUPPLEMENT),
                   "not an approved dependency")
        job["contexts"].append(wc.assemble(job["request"], expanded=True).record())
        transition(job, "claimed")
    elif action != "start":
        raise rr.RouterError("invalid transition")
    state = job["stage"]
    step = NEXT[state]
    if extra.get("current") is False:
        step = "historical only, no authorisation to continue"
    if "reconcile" in extra:
        step = "reconcile existing T3 attempt before any new work"
    if state == "repair" and job["repairs"]:
        step = "stop, repair budget exhausted"
    return dict(job=job_id, request=job["request"], stage=state, next=step,
                context=wc.digest(job["contexts"][-1]), published=False, **extra)


def intake(argv):
    parser = rr.RouterParser(description="Before preparing sources, check setup plus worker time.",
                             allow_abbrev=False)
    parser.add_argument("role")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--provider")
    group.add_argument("--auto-provider", action="store_true")
    parser.add_argument("--model", required=True)
    parser.add_argument("--effort", required=True)
    parser.add_argument("--setup-seconds", required=True, type=int)
    parser.add_argument("--runway-seconds", required=True, type=int)
    args = parser.parse_args(argv)
    try:
        wc.load_context.handoff()
        request = BatchRoute(args.model, args.effort, args.provider, args.runway_seconds)
        out = request.intake(args.role, args.setup_seconds)
        print(json.dumps(out))
        return 0 if out["status"] == "preview" else 2
    except (ValueError, OSError, KeyError):
        print(json.dumps({"status": "error", "reason": "invalid handoff, role or constraints"}))
        return 1


def main():
    if sys.argv[1:2] == ["intake"]:
        return intake(sys.argv[2:])
    if sys.argv[1:2] == ["plan"]:
        from reality_engine.scripts import context_planner
        return context_planner.cli(sys.argv[2:])
    if sys.argv[1:2] == ["review"]:
        from reality_engine.scripts import offline_review
        return offline_review.cli(sys.argv[2:])
    parser = rr.RouterParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("action", choices="preview start reserve bind capture check retry clarify supply resume".split())
    parser.add_argument("job", help="job slug, or the exact one-line request for preview")
    parser.add_argument("--owner")
    parser.add_argument("value", nargs="?")
    args = parser.parse_args()
    try:
        if args.action == "preview":
            rr.require(args.value is None and args.owner is None, "preview accepts only the request")
            ctx = wc.assemble(args.job)
            print(json.dumps({"version": 1, "status": "preview", "manifest": ctx.record(),
                              "context": wc.digest(ctx.record()), "published": False}))
            return 0
        data = args.value
        rr.require((data is not None) == (args.action in ("start", "bind", "supply", "clarify")), "argument mismatch")
        if args.action == "capture":
            b = sys.stdin.buffer.read(64001)
            rr.require(len(b) <= 64000, "receipt too large")
            data = json.loads(b, object_pairs_hook=rr.unique)
        with rr.ledger(STORE, write=args.action != "resume") as jobs:
            out = operate(jobs, args.job, args.owner, args.action, data)
        print(json.dumps(out, ensure_ascii=True))
        return 2 if "blocked" in out else 0
    except (KeyError, OSError, TypeError, AttributeError, ValueError, RecursionError) as err:
        print(json.dumps({"error": str(err) if isinstance(err, rr.RouterError) else "invalid state or evidence"}))
        return 1


if __name__ == "__main__":
    sys.exit(main())
