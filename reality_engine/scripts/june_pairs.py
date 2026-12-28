"""Offline, host-mediated June paired filing trial. Never publishes or launches T3."""
from __future__ import annotations

import json
from pathlib import Path
import re
import sys

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from reality_engine.db.readonly import connect_ro
from reality_engine.scripts import load_context, paired_filings as pair, role_router as rr
from reality_engine.scripts import task_board, workflow as flow
from reality_engine.scripts.workflow_context import digest

BASE = Path("D:/RealityEngine/reports/2026-12-20_june_pairs")
STORE = BASE / "claims.json"
DATA = Path("reality_engine/data")
SHARDS = Path("D:/RealityEngine/tg_build/measure10")
REQUEST = ("Build and run Reality Engine’s end-to-end workflow to check investor decks and "
           "earnings-call transcripts for ten stocks in one new quarter, using fresh parallel "
           "AGY Neo Gemini Helium High subagents (permission: offline pilot only).")
ROUTE = flow.BatchRoute("gemini-helium", "high", "antigravity", 360)
OWNER = "june20-neo"
QUARTER = "2026-06-30"
PROMPT = pair.PROMPT.replace("July-September", "April-June") + """
Include t (deck or transcript) on each row. Scope must be evidenced in this document.
For R and P also give basis_p and basis_q, page and short literal quote supporting consolidated scope.
A loose reference to revenue, sales, net profit or total income alone does not establish the precise line.
Never infer that a number is consolidated merely from proximity. For missing evidence use null."""
RULES = pair.RULES.replace("July-September", "April-June").replace(
    "original pages", "stored page text").replace("Prioritise original PDF over extracted order.",
    "No image certification. Leave ambiguous page reading order unresolved.")
ACK = pair.HEADER + " Wait for numbered filing text. Reply READY only."
LANES = tuple("abcdefg")


def context():
    rows = [r.to_json() for r in task_board.load_rows()[0] if r.id in pair.TICKETS]
    rr.require(len(rows) == 4 and all(r["status"].startswith("OPEN") for r in rows), "board drift")
    return dict(board=rows, handoff=load_context.handoff(), request=REQUEST,
                policy=[pair.sha(Path(p)) for p in ("tasks/RULINGS.md", "docs/CONTROLLER.md",
                                                    "AGENTS.md", pair.__file__, flow.__file__)],
                prompt=PROMPT, rules=RULES, route=ROUTE.arguments(), ack=ACK)


def sources():
    """First ten ordered stores with one substantial pair and one same-quarter group filing."""
    docs, refs, log = [], {}, {}
    with connect_ro(DATA/"results_xbrl.db") as xb, connect_ro(DATA/"equity_intelligence.db") as eq:
        for folder in sorted(SHARDS.glob("c[0-9][0-9]")):
            f = folder / (folder.name + ".db")
            if not f.exists():
                continue
            with connect_ro(f) as db:
                rows = db.execute("""select symbol,doc_type,pages,known_at,isin,doc_key,sha256
                    from doc where filing_date between '2026-07-01' and '2026-09-01'
                    and doc_type in ('deck','transcript') and pages>4 order by doc_type limit 3""").fetchall()
                if [r[1] for r in rows] != ["deck", "transcript"] or rows[0][4] != rows[1][4]:
                    log[f.stem] = "no unique pair"
                    continue
                isin = rows[0][4]
                issuer = eq.execute("select nse_symbol, company_name from master_companies "
                                    "where isin=? and is_active=1", (isin,)).fetchone()
                filings = xb.execute("""select file,dissem_ts,xbrl_url from filings where isin=?
                    and period_start='2026-04-01' and period_end='2026-06-30'
                    and fy_start='2026-04-01' and status='ok' and consolidated='Consolidated' limit 2""",
                                     (isin,)).fetchall()
                if not issuer or len(filings) != 1 or isin in refs:
                    log[f.stem] = "issuer or group filing not unique"
                    continue
                key, at, url = filings[0]
                ref = dict(file=key, at=at, url=url, unit="INR", end=QUARTER)
                for slot, concept in (("R", "RevenueFromOperations"), ("P", "ProfitLossForPeriod")):
                    values = xb.execute("""select value from facts where file=? and context='OneD'
                         and concept=? and period_start='2026-04-01' and period_end='2026-06-30'
                         and unit='INR' limit 2""", (key, concept)).fetchall()
                    rr.require(len(values) == 1 and values[0][0] is not None, "ambiguous reference")
                    ref[slot] = values[0][0]
                for s, t, n, known, _, doc, sha in rows:
                    pages = db.execute("select page,text,method from doc_page where doc_key=? "
                                       "order by page limit 301", (doc,)).fetchall()
                    texts = [" ".join((v or "").split()) for i, v, m in pages]
                    rr.require(s == issuer[0] and [i for i, v, m in pages] == list(range(1, n+1))
                               and re.fullmatch("[a-f0-9]{64}", sha) and known[:10] <= "2026-09-01"
                               and re.search(r"Q1\W*(?:FY)?\W*(?:20)?27|June.{0,10}2026",
                                             " ".join(texts), re.I), "identity, period or page gap")
                    docs.append(dict(s=s, t=t, isin=isin, company=issuer[1], known=known, doc=doc,
                                     shard=f.stem, sha=sha, pages=texts, methods=[r[2] for r in pages]))
                refs[isin] = ref
                log[f.stem] = issuer[0]
                if len(refs) == 10:
                    break
    rr.require(len(refs) == 10 and len({d["sha"] for d in docs}) == 20, "incomplete cohort")
    return dict(docs=docs, refs=refs, selection=log)


def group(data, lane):
    # Keep a company's two sources in different worker contexts.
    k = LANES.index(lane)
    indices = ((0, 2, 5), (4, 6, 9), (8, 10, 13), (12, 14, 17), (16, 18, 1, 3),
               (7, 11), (15, 19))
    return [data["docs"][i] for i in indices[k]]


def packet(data, lane):
    lines = [pair.HEADER, PROMPT]
    for d in group(data, lane):
        lines.append(f"BEGIN {d['s']} {d['company']} {d['t']} filed IST {d['known']}")
        lines.extend(f"[PDF {i}] {v}" for i, v in enumerate(d["pages"], 1))
        lines.append("END " + d["s"])
    return "\n".join(lines)


def check_groups(data):
    seen = set()
    for lane in LANES:
        docs = group(data, lane)
        rr.require(len({d["isin"] for d in docs}) == len(docs), "paired sources in one packet")
        rr.require(len(packet(data, lane).encode("utf-16-le")) <= 240000, "T3 message limit")
        seen.update(d["sha"] for d in docs)
    rr.require(len(seen) == len(data["docs"]) == 20, "incomplete partition")


def current(job):
    data = rr.read(BASE/"frozen.json")
    rr.require(job["owner"] == OWNER and job["pin"] == digest(data)
               and digest(context()) == digest(data["context"]), "stale context")
    return data


def init(jobs, request):
    rr.require(not jobs and request == REQUEST, "already claimed or unsupported assignment")
    ctx = context()
    previews = [ROUTE.intake(r, sec) for r, sec in (("implementation", 720), ("review", 1000))]
    rr.require(all(p["status"] == "preview" and p["worker_args"] == ROUTE.arguments()
                   for p in previews), "intake blocked")
    data = dict(context=ctx, previews=previews, **sources())
    check_groups(data)
    with (BASE/"frozen.json").open("x", encoding="utf8") as out:
        json.dump(data, out)
    pin = digest(data)
    for lane in LANES:
        j = dict(owner=OWNER, lane=lane, pin=pin, attempts=[], history=[], role="implementation")
        flow.transition(j, "claimed")
        jobs[lane] = j
    return dict(pin=pin, pages=sum(len(d["pages"]) for d in data["docs"]),
                sizes=[len(packet(data, k)) for k in LANES], intake=previews)


def matches(a, raw):
    return (pair.matches(a, raw) and raw["executedModel"] == "gemini-helium-high"
            and raw["taskId"].endswith("%3A" + a["key"]))


def operate(jobs, op, lane, value):
    if op == "init":
        return init(jobs, lane)
    j = jobs[lane]
    rr.require(j["lane"] == lane, "invalid claim")
    role, stage = j["role"], j["stage"]
    if op == "reserve":
        data = current(j)
        rr.require(stage in ("claimed", "pending_review", "ready"), "not dispatchable")
        material = stage == "ready"
        text = packet(data, lane) if material else ACK
        rr.require(len(text.encode("utf-16-le")) <= 240000, "T3 message limit")
        key = f"{OWNER}-{lane}-{role[:3]}-{len(j['attempts'])+len(j.get('cancelled', []))+1}"
        out = ROUTE.reserve(role, key)
        if out["status"] == "unavailable":
            return dict(blocked=out["blocked"])
        a = dict(role=role, key=key, material=material, packet_hash=digest(text),
                 reserved_at=out["as_of"], deadline=out["dispatch_before"], target=out["target"])
        if material:
            a["thread"] = j["attempts"][-1]["evidence"]["childThreadId"]
        else:
            a["packet"] = text
        j["attempts"].append(a)
        flow.transition(j, "reserved")
        return a
    a = j["attempts"][-1]
    if op == "packet":
        text = packet(current(j), lane)
        rr.require(stage == "reserved" and a["material"] and digest(text) == a["packet_hash"], "packet")
        return text
    if op == "bind":
        rr.require(stage == "reserved" and value.startswith("node:delegated-task:")
                   and value.endswith("%3A"+a["key"]), "wrong task")
        a["task_id"] = value
        flow.transition(j, "in_flight")
    elif op == "capture":
        raw = json.loads(sys.stdin.buffer.read(), object_pairs_hook=rr.unique)
        flow.receipt(j, raw, verify=matches, recheck=current)
        if j["stage"] == "submitted":
            if not a["material"]:
                flow.transition(j, "ready")
            elif role == "implementation":
                j["role"] = "review"
                flow.transition(j, "pending_review")
            else:
                flow.transition(j, "pending_host_grade")
    elif op != "status":
        raise ValueError("invalid action")
    return dict(lane=lane, stage=j["stage"], role=j["role"], key=a["key"])


if __name__ == "__main__":
    op, lane, *args = sys.argv[1:]
    with rr.ledger(STORE, write=op not in ("packet", "status")) as jobs:
        result = operate(jobs, op, lane, args[0] if args else None)
    print(json.dumps(result))
