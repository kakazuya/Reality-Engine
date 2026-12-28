"""Replay the frozen June paired filing evidence. No launches, SQL or store updates."""
from __future__ import annotations

from collections import Counter
from decimal import Decimal
import json
from pathlib import Path
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from reality_engine.scripts import june_pairs as trial
from reality_engine.scripts import paired_filings as pair, role_router as rr
from reality_engine.scripts.workflow_context import digest

PIN = "4ee35db233993f30b6176d6868b1e3b6777cbe44a8c3d1c501aef1eff5441062"
SLOTS = "RPKG"


def literal(doc, answer, prefix=""):
    p, q = answer.get(prefix+"p"), answer.get(prefix+"q")
    return (type(p) is int and 1 <= p <= len(doc["pages"]) and isinstance(q, str)
            and bool(q.strip()) and q in doc["pages"][p-1])


def corroboration(slot, answer, ref, basis_ok):
    if slot not in "RP" or not answer or not basis_ok:
        return "unverified"
    if (answer["scope"].lower() != "consolidated" or ref["end"] != trial.QUARTER
            or ref["unit"] != "INR" or answer["unit"] not in ("INR crore", "INR million")):
        return "unverified"
    scale = 10_000_000 if answer["unit"] == "INR crore" else 1_000_000
    return ("within 1%" if pair.within_one_percent(Decimal(str(answer["v"])) * scale, ref[slot])
            else "conflict")


def readings(data, jobs, holds):
    rr.require(digest(data) == PIN and set(jobs) == set(trial.LANES), "wrong freeze or jobs")
    trial.check_groups(data)
    seen = set()
    out = {}
    for lane, j in jobs.items():
        rr.require(j["pin"] == PIN and j["lane"] == lane and j["owner"] == trial.OWNER
                   and len(j["attempts"]) == 4 and j["stage"] in ("pending_host_grade", "graded_offline"),
                   "incomplete lane")
        for index, a in enumerate(j["attempts"]):
            material = bool(index % 2)
            role = "review" if index >= 2 else "implementation"
            raw = a["evidence"]
            hold = holds[a["key"]]
            packet = trial.packet(data, lane) if material else trial.ACK
            rr.require(a["packet_hash"] == digest(packet) and a["verified"] is True
                       and a["evidence_hash"] == digest(raw) and a["role"] == role
                       and a["material"] is material and trial.matches(a, raw)
                       and raw["workState"] == "result_available" and raw["hasPendingChildRuns"] is False
                       and raw["providerInstanceId"] == "antigravity" and raw["model"] == "gemini-helium"
                       and raw["options"] == [{"id": "thought_level", "value": "high"}]
                       and hold["started"] == a["reserved_at"] and hold["verified"] is True
                       and hold["deadline"] == a["deadline"]
                       and hold["expected"] == ["antigravity", "gemini-helium-high", "high"]
                       and rr.instant(hold["finished"]) >= rr.instant(raw["runs"][0]["completedAt"]),
                       "receipt mismatch")
            thread = raw["childThreadId"]
            if not material:
                rr.require(thread not in seen and a["packet"] == packet, "reused worker")
                seen.add(thread)
                continue
            rr.require(thread == j["attempts"][index-1]["evidence"]["childThreadId"], "wrong continuation")
            rows = json.loads(raw["summary"], object_pairs_hook=rr.unique)["rows"]
            expected = {(x["s"], x["t"]) for x in trial.group(data, lane)}
            rr.require(len(rows) == len(expected) and {(r["s"],r["t"]) for r in rows} == expected,
                       "wrong coverage")
            for row in rows:
                key = row["s"], row["t"], role
                rr.require(key not in out and row["end"] == trial.QUARTER and set(SLOTS) <= row.keys(),
                           "duplicate or wrong quarter")
                out[key] = row
    rr.require(len(out) == 40 and len(seen) == 14, "missing review")
    return out

FILES = {
    "pregrade.json": "fdda212f617f99c9f2b29bd600cb832dc7e5394b07b986499dc3bd2a51403994",
    "holds.json": "83169bcf541eef7edad3e0506c3c3947e860accfdb90fa20c50d353c698e4e4e",
    "judgements.txt": "eeba81cb102cae1b236d2587863f7f64cecf734eaf55bdc587cb3423b84bd71e",
}

LABELS = dict(S="supported", A="justified omission", D="defective", U="unresolved", C="filing conflict")


def assess(data, results, notes):
    decisions = {}
    for line in notes.splitlines():
        s, t, codes, reason = line.split("|")
        rr.require((s, t) not in decisions and len(codes) == 4 and reason.strip(), "invalid grade")
        decisions[s, t] = (codes, reason)
    rr.require(len(decisions) == 20, "incomplete decisions")
    rows = []
    for doc in data["docs"]:
        s, t, isin = doc["s"], doc["t"], doc["isin"]
        ref = data["refs"][isin]
        codes, reason = decisions[s, t]
        first, second = (results[s, t, role] for role in ("implementation", "review"))
        for k, code in zip(SLOTS, codes):
            a, b = first[k], second[k]
            if code in "SAUC":
                rr.require(bool(a) == (code in "SC"), "answer inconsistent with decision")
            if code in "SC":
                rr.require(literal(doc, a) and (k not in "RP" or literal(doc, a, "basis_")),
                           "unsupported literal")
            if code == "A":
                rr.require(first["missing"].get(k), "no reason for abstention")
            status = corroboration(k, a, ref, code in "SC")
            if k in "RP" and code in "SC":
                rr.require(status == ("conflict" if code == "C" else "within 1%"), "wrong filing grade")
            rows.append(dict(symbol=s, isin=isin, source=t, quarter=trial.QUARTER, known_at=doc["known"],
                             question=k, decision=LABELS[code], filing_check=status,
                             filing_INR=ref.get(k), filing_at=ref["at"], note=reason,
                             first_page=(a or {}).get("p"), first_quote=(a or {}).get("q"),
                             first_reason=first["missing"].get(k),
                             first_literal=literal(doc, a) if a else None,
                             review_page=(b or {}).get("p"), review_quote=(b or {}).get("q"),
                             review_reason=second["missing"].get(k),
                             review_literal=literal(doc, b) if b else None,
                             same_presence=bool(a) == bool(b),
                             first_json=json.dumps(a, ensure_ascii=False),
                             review_json=json.dumps(b, ensure_ascii=False), source_key=doc["doc"],
                             source_sha=doc["sha"], filing=ref["url"]))
    return rows


def replay(base=trial.BASE):
    for filename, expected in FILES.items():
        rr.require(pair.sha(base/filename) == expected, "changed " + filename)
    data = rr.read(base/"frozen.json")
    jobs = rr.read(base/"pregrade.json")["jobs"]
    results = readings(data, jobs, rr.read(base/"holds.json"))
    return assess(data, results, (base/"judgements.txt").read_text("utf8"))


def finalise():
    rows = replay()
    original = rr.read(trial.BASE/"pregrade.json")["jobs"]
    with rr.ledger(trial.STORE, write=True) as jobs:
        rr.require(jobs == original, "changed or already graded")
        for j in jobs.values():
            trial.current(j)
            j["assessment"] = digest(rows)
            j["next"] = "Retain for offline audit only. No publication."
            trial.flow.transition(j, "graded_offline")
    return rows


if __name__ == "__main__":
    rr.require(sys.argv[1:] in ([], ["finalise"]), "use no arguments for replay")
    rows = finalise() if sys.argv[1:] else replay()
    print(json.dumps(dict(rows=len(rows), decisions=Counter(r["decision"] for r in rows),
                          filing=Counter(r["filing_check"] for r in rows),
                          presence_agreement=sum(r["same_presence"] for r in rows))))
