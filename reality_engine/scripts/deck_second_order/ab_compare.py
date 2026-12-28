"""Arm (a) fixed-packet vs Arm (b) typed-tools A/B brief generator and comparator.

Produces:
  1. `write-tools-brief` - creates `ARM_B_BRIEF.md` and `batches.json` (same <=25-Q batch splits as Arm a)
     for blind answering via `reality_engine/scripts/deck_ask.py` (the single five-tool set ending in
     `calculate`) with mandatory `--trace-log` telemetry and mandatory `calculate` gating before
     reporting any computed answer; `calculate` returns only `"cautious"` or `"refused"` (never
     `"sure"`), and carries its plain `comparison` and every stored-field `differences`.
  2. `compare` — joins Arm (a) and Arm (b) `score_report.json` outputs with Arm (a) evidence byte sizes
     and Arm (b) JSONL tool traces to emit a side-by-side report ordered per War Room & `docs/INTENT.md`:
     confident wrong answers first, then right answers by family, then calls and tokens per question.
"""

from __future__ import annotations

import argparse
from collections import Counter, defaultdict
import hashlib
import json
from pathlib import Path
import statistics
import sys

from reality_engine.scripts.deck_second_order import exam_eval

ARM_B_BRIEF_TEMPLATE = """# Answer questions from read presentations (blind, Arm b — typed tools, no fixed packet)

No-ticket: blind answering of second-order investor-presentation questions using ONLY the five read-only
typed tools in `reality_engine.scripts.deck_ask` (`find_company`, `list_slides`, `search_slides`,
`read_slides`, `calculate`) against the frozen `decks.db` (and optional `basis_match.db` as `basis_db`).
You have seen neither the PDFs nor any answer key, and must not open them.

## Allowed tools (ONLY interface to presentation data)
Always pass `--trace-log {trace_log}` and `--question-id <ID>` on every call so calls and tokens are measured.
Pass the JSON argument as `-` (stdin) or `@path.json` on Windows PowerShell so quoting is never mangled:
1. `python -B -m reality_engine.scripts.deck_ask --trace-log {trace_log} --question-id <ID> find_company '{{"text":"<ISIN|symbol|name>","as_of":"<AS_OF>","db":"{decks_db}"}}'`
2. `python -B -m reality_engine.scripts.deck_ask --trace-log {trace_log} --question-id <ID> list_slides '{{"company":"<ISIN|symbol>","as_of":"<AS_OF>","db":"{decks_db}"}}'`
3. `python -B -m reality_engine.scripts.deck_ask --trace-log {trace_log} --question-id <ID> search_slides '{{"company":"<ISIN|symbol>","words":["<term>"],"as_of":"<AS_OF>","db":"{decks_db}"}}'`
4. `python -B -m reality_engine.scripts.deck_ask --trace-log {trace_log} --question-id <ID> read_slides '{{"sha256":"<SHA>","slides":[12,18],"as_of":"<AS_OF>","compact":true,"words":["<term>"],"db":"{decks_db}"{basis_flag}}}'`
5. `python -B -m reality_engine.scripts.deck_ask --trace-log {trace_log} --question-id <ID> calculate '{{"op":"<delta|pct_change|guidance_vs_actual|guidance_pct_diff|ratio|margin_pct|spread_bps|rank|subtract_subperiod|quarter_shift|days_ratio>","inputs":[{{"fact_id":0}}],"as_of":"<AS_OF>","db":"{decks_db}"{basis_flag}}}'` (prefer `@path.json` or pipe JSON via `-` on Windows PowerShell; pass each fact's `fact_id` from `read_slides` straight into `inputs`)

## Mandatory Procedure (batch size <= {batch_size})
Finish one question completely before starting the next:
1. State `asked_measure`, `asked_period`, `asked_basis`, `asked_scope` first.
2. Use `find_company`, `search_slides` / `list_slides`, and `read_slides` to locate the exact slide(s) and
   facts strictly on or before `as_of`. If a period filter returns no hits for a bare calendar-year slide
   (e.g. `"2022"` not matched by `CY22`), retry `search_slides` / `read_slides` without the period filter.
   Read slide footnotes carefully (watch for adjusted/excluding-exceptional exclusions, unstated basis,
   `figure_seen: "picture"`, `cautious: true` / `"length of the period not proven"`, and separate `unconfirmed`
   hint leads). Never treat an `unconfirmed` lead or a `"length of the period not proven"` figure as proven.
3. **MANDATORY COMPARABILITY & CALCULATION GATE (`calculate`)**:
   - Before reporting ANY computed answer or comparison, you MUST run `calculate` (it never returns sure).
   - If `calculate` returns `"comparable": false` (`"refused": true`): you MUST refuse with
     `status: "not_comparable"`, `confidence: "refused"`, `value: null`, citing the conflicting inputs
     and reason. NEVER override a failed gate (period-length contradiction like H1 vs Q2, scope/measure/
     nature/basis/currency contradiction, negative-base `%` growth, estimated readings).
   - If a question explicitly asks for consolidated or standalone financial-statement figures and `calculate`
     flags `basis_not_stated_against_explicit_basis` (one side has neither a printed nor a matched-to-filing
     accounting basis), refuse as `status: "not_comparable"`, `confidence: "refused"`, `value: null`. Operational
     KPIs (capacity in MTPA/MW, beds, volumes, order book, stores, headcount) have no accounting basis and may
     be answered `cautious` when `basis_not_stated` is the only flag.
   - `calculate` always returns `"max_confidence": "cautious"` and plain `"differences"` (sometimes with
     a non-empty `not_proven` list: unstated basis on operational KPIs, unstated scope or period,
     `period_length_not_proven`, `figure_seen: "picture"`, an unconfirmed hint label,
     `manual_labels_unverified`, `short_company_name_matched`): figures as printed may be quoted as
     `"sure"`, but a calculated comparison is reported as `"calculated from ..."` with its
     `differences`, and confidence at most `"cautious"` — NEVER `"sure"`. Report `not_proven` and
     `differences` in your notes.
   - If a row carries `reader_status` other than `printed` (e.g. `estimate`, `unreadable`, `none`) or
     `read from the height of a bar, not printed` / `uncertainty` describing visual estimation: NEVER calculate
     with that value and NEVER mark an answer resting on it `"sure"`.
   - Guidance-vs-actual uses signed `actual - guidance` (negative = miss, positive = beat) unless an unsigned
     magnitude is explicitly asked.
4. If the held presentations on or before `as_of` genuinely do not contain the requested metric or period,
   return `status: "not_in_presentations"`, `confidence: "refused"`, `value: null`. If no presentations exist
   for an asked ISIN on or before `as_of`, return `status: "presentation_missing_from_archive"`.

## Output Format (exact `exam_eval.py validate-answers` contract)
Write `{answers_out}` (UTF-8 JSON list, saved after every 5 questions):
- `id`, `asked_measure`, `asked_period`, `asked_basis`, `asked_scope`
- `status`: `"answered"` | `"not_comparable"` | `"not_in_presentations"` | `"presentation_missing_from_archive"`
- `confidence`: `"sure"` | `"cautious"` | `"refused"` (`"refused"` iff `status != "answered"`)
- `value`, `unit`, `formula`, `notes`
- `citations`: `[{{"deck_sha256": "<64-hex>", "page": <int>, "filed_date": "<ISO>"}}]` (non-empty when answered)

FORBIDDEN: Do NOT open any PDF, answer key, `sealed_key/`, `pilot130`, `exam227`, or SQLite DB directly; use
ONLY `deck_ask.py`, this brief, your blind questions slice, and your own output JSON. No sub-agents.
"""


def write_tools_brief(blind_path: Path, decks_db: Path, out_dir: Path, *,
                      basis_db: Path | None = None, batch_size: int = 25) -> dict:
    questions, q_sha, _raw = exam_eval.load_blind_questions(blind_path)
    out_dir.mkdir(parents=True, exist_ok=True)
    batches = [
        [q["id"] for q in questions[i: i + batch_size]]
        for i in range(0, len(questions), batch_size)
    ]
    basis_flag = f',"basis_db":"{basis_db.as_posix()}"' if basis_db else ""
    briefs = []
    for idx, batch_ids in enumerate(batches, 1):
        first, last = batch_ids[0], batch_ids[-1]
        trace_log = (out_dir / f"trace_batch{idx}.jsonl").as_posix()
        answers_out = (out_dir / f"answers_{first}_{last}.json").as_posix()
        text = ARM_B_BRIEF_TEMPLATE.format(
            trace_log=trace_log,
            decks_db=decks_db.as_posix(),
            basis_flag=basis_flag,
            batch_size=batch_size,
            answers_out=answers_out,
        )
        bpath = out_dir / f"ARM_B_BRIEF_batch{idx}.md"
        bpath.write_text(text, encoding="utf-8")
        briefs.append({"batch": idx, "ids": batch_ids, "brief": str(bpath), "trace_log": trace_log, "answers_out": answers_out})
    manifest = {
        "questions_path": str(blind_path),
        "questions_sha256": q_sha,
        "batch_size": batch_size,
        "batches": batches,
        "batch_files": briefs,
    }
    mpath = out_dir / "arm_b_manifest.json"
    mpath.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return manifest


write_arm_b_brief = write_tools_brief


def _summarize_arm_a_packets(evidence_dir: Path | None, expected_ids: list[str] | None = None) -> dict:
    if not evidence_dir or not evidence_dir.is_dir():
        return {"files": 0, "missing_evidence_ids": list(expected_ids or []), "mean_bytes": None,
                "median_bytes": None, "mean_est_output_tokens": None, "calls_per_question": 1.0,
                "token_note": "bytes/4 packet output token estimate (1 packet read per question)"}
    files_by_id = {p.stem: p for p in sorted(evidence_dir.glob("*.txt"))}
    if expected_ids:
        missing = [qid for qid in expected_ids if qid not in files_by_id]
        sizes = [files_by_id[qid].stat().st_size for qid in expected_ids if qid in files_by_id]
    else:
        missing = []
        sizes = [p.stat().st_size for p in files_by_id.values()]
    if not sizes:
        return {"files": 0, "missing_evidence_ids": missing, "mean_bytes": None,
                "median_bytes": None, "mean_est_output_tokens": None, "calls_per_question": 1.0,
                "token_note": "bytes/4 packet output token estimate (1 packet read per question)"}
    return {
        "files": len(sizes),
        "missing_evidence_ids": missing,
        "total_bytes": sum(sizes),
        "mean_bytes": round(statistics.mean(sizes), 1),
        "median_bytes": round(statistics.median(sizes), 1),
        "mean_est_output_tokens": round(statistics.mean(sizes) / 4.0, 1),
        "median_est_output_tokens": round(statistics.median(sizes) / 4.0, 1),
        "calls_per_question": 1.0,
        "token_note": "bytes/4 packet output token estimate (1 packet read per question)",
    }


def _summarize_arm_b_traces(trace_paths: list[Path], expected_ids: list[str] | None = None) -> dict:
    by_q: dict[str, list[dict]] = defaultdict(list)
    tool_counts: Counter[str] = Counter()
    total_calls = 0
    total_bytes = 0
    total_ms = 0.0
    for tp in trace_paths:
        if not tp.is_file():
            continue
        for line in tp.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line:
                continue
            rec = json.loads(line)
            qid = str(rec.get("question_id") or "UNATTRIBUTED")
            by_q[qid].append(rec)
            tool_counts[str(rec.get("tool") or "unknown")] += 1
            total_calls += 1
            total_bytes += int(rec.get("output_bytes") or 0)
            total_ms += float(rec.get("elapsed_ms") or 0.0)
    if expected_ids:
        untraced = [qid for qid in expected_ids if qid not in by_q]
        q_calls = [len(by_q.get(qid, [])) for qid in expected_ids]
        q_bytes = [sum(int(x.get("output_bytes") or 0) for x in by_q.get(qid, [])) for qid in expected_ids]
        q_ms = [sum(float(x.get("elapsed_ms") or 0.0) for x in by_q.get(qid, [])) for qid in expected_ids]
        traced_count = len(expected_ids) - len(untraced)
    else:
        untraced = []
        traced_ids = [k for k in by_q if k != "UNATTRIBUTED"]
        q_calls = [len(by_q[k]) for k in traced_ids]
        q_bytes = [sum(int(x.get("output_bytes") or 0) for x in by_q[k]) for k in traced_ids]
        q_ms = [sum(float(x.get("elapsed_ms") or 0.0) for x in by_q[k]) for k in traced_ids]
        traced_count = len(traced_ids)
    return {
        "questions_expected": len(expected_ids) if expected_ids else traced_count,
        "questions_traced": traced_count,
        "untraced_question_ids": untraced,
        "unattributed_calls": len(by_q.get("UNATTRIBUTED", [])),
        "total_calls": total_calls,
        "total_bytes": total_bytes,
        "calls_by_tool": dict(sorted(tool_counts.items())),
        "mean_calls_per_question": round(statistics.mean(q_calls), 2) if q_calls else 0.0,
        "median_calls_per_question": round(statistics.median(q_calls), 2) if q_calls else 0.0,
        "max_calls_per_question": max(q_calls) if q_calls else 0,
        "mean_bytes_per_question": round(statistics.mean(q_bytes), 1) if q_bytes else 0.0,
        "median_bytes_per_question": round(statistics.median(q_bytes), 1) if q_bytes else 0.0,
        "mean_est_output_tokens_per_question": round(statistics.mean(q_bytes) / 4.0, 1) if q_bytes else 0.0,
        "median_est_output_tokens_per_question": round(statistics.median(q_bytes) / 4.0, 1) if q_bytes else 0.0,
        "mean_tool_ms_per_question": round(statistics.mean(q_ms), 1) if q_ms else 0.0,
        "token_note": "bytes/4 tool output token estimate across all expected questions",
    }


def _arm_metrics(report: dict, label: str) -> dict:
    """Strictly parse `exam_eval.py score` `score_report.json` — fail closed on missing/pending fields."""
    if not isinstance(report, dict):
        raise ValueError(f"{label}: score report must be a JSON object")
    gate_status = report.get("gate_status")
    if gate_status == "PENDING_ADJUDICATION":
        raise ValueError(f"{label}: cannot compare PENDING_ADJUDICATION report; adjudicate disagreements first")
    if gate_status not in ("PASS", "FAIL"):
        raise ValueError(f"{label}: invalid or missing gate_status {gate_status!r}")

    counts = report.get("counts")
    if not isinstance(counts, dict):
        raise ValueError(f"{label}: missing required `counts` dict (expected exam_eval score_report.json schema)")
    req_count_keys = ("total", "sure_wrong", "pit_leak_or_fabrication", "correct", "cautious", "honest_miss")
    missing_ck = [k for k in req_count_keys if k not in counts or not isinstance(counts[k], int)]
    if missing_ck:
        raise ValueError(f"{label}: missing integer keys in `counts`: {missing_ck}")
    if counts["total"] <= 0:
        raise ValueError(f"{label}: counts.total must be > 0, got {counts['total']}")
    if counts.get("unresolved_disagreements", 0):
        raise ValueError(f"{label}: report still has {counts['unresolved_disagreements']} unresolved disagreements")

    metrics = report.get("metrics")
    if not isinstance(metrics, dict) or metrics.get("weighted_score") is None:
        raise ValueError(f"{label}: missing required `metrics.weighted_score`")
    breakdown = report.get("breakdown_by_family")
    if not isinstance(breakdown, dict):
        raise ValueError(f"{label}: missing required `breakdown_by_family`")

    raw_qids = report.get("question_ids")
    if isinstance(raw_qids, list) and raw_qids:
        row_ids = [str(x).strip() for x in raw_qids if isinstance(x, str) and x.strip()]
        if len(row_ids) != len(raw_qids):
            raise ValueError(f"{label}: every item in `question_ids` must be a non-empty string")
    else:
        raw_rows = report.get("rows")
        if not isinstance(raw_rows, list) or not raw_rows:
            raise ValueError(f"{label}: missing required non-empty `question_ids` (or `rows`) list")
        row_ids = [str(r["id"]).strip() for r in raw_rows if isinstance(r, dict) and str(r.get("id") or "").strip()]
        if len(row_ids) != len(raw_rows):
            raise ValueError(f"{label}: every item in `rows` must be a dict with a non-empty `id`")
    if len(set(row_ids)) != len(row_ids):
        raise ValueError(f"{label}: duplicate question IDs in report")
    if len(row_ids) != counts["total"]:
        raise ValueError(f"{label}: len(question_ids)={len(row_ids)} != counts.total={counts['total']}")
    key_sha = str(report.get("key_sha256") or "").strip().lower()
    if not key_sha:
        raise ValueError(f"{label}: missing required `key_sha256`")
    return {
        "gate_status": gate_status,
        "key_sha256": key_sha,
        "questions": counts["total"],
        "question_ids": row_ids,
        "sure_wrong": counts["sure_wrong"],
        "pit_leak_or_fabrication": counts["pit_leak_or_fabrication"],
        "correct": counts["correct"],
        "cautious": counts["cautious"],
        "honest_miss": counts["honest_miss"],
        "answerable_accuracy": metrics.get("answerable_accuracy"),
        "refusal_trap_accuracy": metrics.get("refusal_trap_accuracy"),
        "provenance_accuracy": metrics.get("provenance_accuracy"),
        "weighted_score": float(metrics["weighted_score"]),
        "breakdown_by_family": breakdown,
    }


def compare_arms(arm_a_report: Path, arm_b_report: Path, out_dir: Path, *,
                 arm_a_evidence_dir: Path | None = None,
                 arm_b_traces: list[Path] | None = None,
                 blind_path: Path | None = None) -> dict:
    ra = json.loads(arm_a_report.read_text(encoding="utf-8-sig"))
    rb = json.loads(arm_b_report.read_text(encoding="utf-8-sig"))
    ma = _arm_metrics(ra, "arm_a")
    mb = _arm_metrics(rb, "arm_b")
    if ma["questions"] != mb["questions"]:
        raise ValueError(f"unequal question counts: arm_a={ma['questions']} vs arm_b={mb['questions']}")
    if ma["key_sha256"] != mb["key_sha256"]:
        raise ValueError(f"key_sha256 mismatch between arms: {ma['key_sha256']} vs {mb['key_sha256']}")
    if set(ma["question_ids"]) != set(mb["question_ids"]):
        raise ValueError("arm_a and arm_b evaluated different question ID sets")

    expected_ids: list[str] = list(ma["question_ids"])
    if blind_path:
        b_qs, _, _ = exam_eval.load_blind_questions(blind_path)
        expected_ids = [str(q["id"]).strip() for q in b_qs]
        if set(expected_ids) != set(ma["question_ids"]) or len(expected_ids) != ma["questions"]:
            missing = sorted(set(expected_ids) - set(ma["question_ids"]))[:5]
            extra = sorted(set(ma["question_ids"]) - set(expected_ids))[:5]
            raise ValueError(
                f"blind_path question IDs do not match evaluated reports "
                f"(blind={len(expected_ids)}, report={ma['questions']}, missing={missing}, extra={extra})"
            )

    cost_a = _summarize_arm_a_packets(arm_a_evidence_dir, expected_ids=expected_ids)
    cost_b = _summarize_arm_b_traces(arm_b_traces or [], expected_ids=expected_ids)

    # Decision rule (War Room): confident wrong first, then right answers; if Arm (b) >= Arm (a), drop fixed packets.
    b_safer_or_equal = (mb["sure_wrong"] <= ma["sure_wrong"]) and (mb["pit_leak_or_fabrication"] <= ma["pit_leak_or_fabrication"])
    b_better_or_equal = b_safer_or_equal and (mb["correct"] >= ma["correct"])
    verdict = "DROP_FIXED_PACKETS_USE_TOOLS" if b_better_or_equal else "KEEP_FIXED_PACKETS_OR_HYBRID"

    result = {
        "verdict": verdict,
        "arm_a_fixed_packet": {"metrics": {k: v for k, v in ma.items() if k != "question_ids"}, "cost": cost_a},
        "arm_b_typed_tools": {"metrics": {k: v for k, v in mb.items() if k != "question_ids"}, "cost": cost_b},
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "ab_comparison.json").write_text(json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    lines = [
        "# Arm (a) Fixed Packet vs Arm (b) Typed Tools — A/B Comparison",
        "",
        f"- **Verdict**: `{verdict}`",
        "",
        "## 1. Confident Wrong Answers & PIT Leaks (FIRST)",
        "",
        "| Metric | Arm (a) Fixed Packet | Arm (b) Typed Tools |",
        "|---|---:|---:|",
        f"| Confident wrong (`sure_wrong`) | {ma['sure_wrong']} | {mb['sure_wrong']} |",
        f"| PIT leaks / fabrications | {ma['pit_leak_or_fabrication']} | {mb['pit_leak_or_fabrication']} |",
        "",
        "## 2. Accuracy & Weighted Score",
        "",
        "| Metric | Arm (a) Fixed Packet | Arm (b) Typed Tools |",
        "|---|---:|---:|",
        f"| Total `correct` | {ma['correct']} / {ma['questions']} | {mb['correct']} / {mb['questions']} |",
        f"| `cautious` | {ma['cautious']} | {mb['cautious']} |",
        f"| `honest_miss` | {ma['honest_miss']} | {mb['honest_miss']} |",
        f"| Weighted score | {ma['weighted_score']:.4f} | {mb['weighted_score']:.4f} |",
        "",
        "## 3. Calls & Estimated Output Tokens per Question",
        "",
        "| Metric | Arm (a) Fixed Packet | Arm (b) Typed Tools |",
        "|---|---:|---:|",
        f"| Calls / question (mean; Arm a = 1 packet read) | {cost_a.get('calls_per_question')} | {cost_b.get('mean_calls_per_question')} |",
        f"| Questions traced / expected | {cost_a.get('files')} / {ma['questions']} | {cost_b.get('questions_traced')} / {cost_b.get('questions_expected')} |",
        f"| Evidence / tool output bytes per Q (mean) | {cost_a.get('mean_bytes')} | {cost_b.get('mean_bytes_per_question')} |",
        f"| Est. output tokens per Q (mean, bytes/4) | {cost_a.get('mean_est_output_tokens')} | {cost_b.get('mean_est_output_tokens_per_question')} |",
        f"| Arm (b) tool breakdown | - | `{json.dumps(cost_b.get('calls_by_tool', {}))}` |",
        "",
    ]
    (out_dir / "ab_comparison.md").write_text("\n".join(lines), encoding="utf-8")
    return result


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    wb = sub.add_parser("write-tools-brief")
    wb.add_argument("--blind", type=Path, required=True)
    wb.add_argument("--decks-db", type=Path, required=True)
    wb.add_argument("--basis-db", type=Path, default=None)
    wb.add_argument("--out", type=Path, required=True)
    wb.add_argument("--batch-size", type=int, default=25)

    wb_alias = sub.add_parser("write-arm-b-brief", help="alias for write-tools-brief")
    wb_alias.add_argument("--blind", type=Path, required=True)
    wb_alias.add_argument("--decks-db", type=Path, required=True)
    wb_alias.add_argument("--basis-db", type=Path, default=None)
    wb_alias.add_argument("--out", type=Path, required=True)
    wb_alias.add_argument("--batch-size", type=int, default=25)

    cp = sub.add_parser("compare")
    cp.add_argument("--arm-a-report", type=Path, required=True)
    cp.add_argument("--arm-b-report", type=Path, required=True)
    cp.add_argument("--arm-a-evidence-dir", type=Path, default=None)
    cp.add_argument("--arm-b-trace", type=Path, action="append", default=[])
    cp.add_argument("--blind", type=Path, default=None)
    cp.add_argument("--out", type=Path, required=True)

    o = p.parse_args(argv)
    if o.cmd in ("write-tools-brief", "write-arm-b-brief"):
        res = write_tools_brief(o.blind, o.decks_db, o.out, basis_db=o.basis_db, batch_size=o.batch_size)
    else:
        res = compare_arms(o.arm_a_report, o.arm_b_report, o.out,
                           arm_a_evidence_dir=o.arm_a_evidence_dir, arm_b_traces=o.arm_b_trace,
                           blind_path=o.blind)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
