from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from reality_engine.scripts.deck_second_order import exam_eval


# ------------------------------------------------------------------ helpers

def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _write_json(path: Path, obj) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path


def _write_jsonl(path: Path, rows: list[dict]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    return path


def _question(qid: str, *, family: str = "first_order_lookup", as_of: str = "2025-03-31") -> dict:
    return {
        "id": qid,
        "question": f"What is the figure for question {qid}?",
        "as_of": as_of,
        "isins": ["INE000000001"],
        "family": family,
    }


def _answer(qid: str, *, status: str = "answered", confidence: str = "sure",
            filed_date: str = "2025-01-15", page=3) -> dict:
    answered = status == "answered"
    return {
        "id": qid,
        "asked_measure": "Revenue",
        "asked_period": "Q3 FY25",
        "asked_basis": "consolidated",
        "asked_scope": "company",
        "status": status,
        "confidence": confidence,
        "value": "1234.5" if answered else None,
        "unit": "INR Cr" if answered else None,
        "formula": None,
        "notes": "test row",
        "citations": (
            [{"deck_sha256": "a" * 64, "page": page, "filed_date": filed_date}]
            if answered else []
        ),
    }


def _write_blind(tmp_path: Path, questions: list[dict], name: str = "blind.json") -> Path:
    return _write_json(tmp_path / name, {"questions": questions})


def _key_row(qid: str, *, family: str = "first_order_lookup", expected_status: str = "answered",
             depends: bool = False, headline: bool | None = None, category: str | None = None) -> dict:
    row = {
        "id": qid,
        "family": family,
        "category": category if category is not None else family,
        "expected_status": expected_status,
        "depends_on_totals_check": depends,
        "expected_answer": "1234.5",
    }
    if headline is not None:
        row["is_headline_financial"] = headline
    return row


def _verdict(qid: str, *, outcome: str = "correct", provenance_exact=True,
             refusal_class_exact=None, is_headline_financial=False,
             needs_slide_image=False, rationale: str = "test") -> dict:
    return {
        "id": qid,
        "outcome": outcome,
        "provenance_exact": provenance_exact,
        "refusal_class_exact": refusal_class_exact,
        "is_headline_financial": is_headline_financial,
        "needs_slide_image": needs_slide_image,
        "rationale": rationale,
    }


def _run_score_case(tmp_path: Path, rows: list[dict], capsys, *, dual: bool = False,
                    mode: str = "release_300", allow_unadjudicated: bool = False,
                    adjudicated_rows: list[dict] | None = None,
                    g1_format: str = "json", g2_format: str = "json",
                    neon: bool = False, allow_single_grader_totals: bool = False) -> dict:
    """Build key/answers/verdicts from compact row specs and run the score CLI."""
    key_rows = []
    ans_rows = []
    g1_rows = []
    g2_rows = []
    neon_rows = []
    for i, spec in enumerate(rows, 1):
        qid = spec.get("id", f"q{i:03d}")
        family = spec.get("family", "first_order_lookup")
        expected_status = spec.get("expected_status", "answered")
        is_refusal = (
            expected_status in exam_eval.REFUSAL_STATUSES
            or exam_eval._normalize_status_token(expected_status) == "not_in_held_presentations")
        if expected_status == "not_in_held_presentations":
            default_status = "not_in_presentations"
        else:
            default_status = expected_status if is_refusal else "answered"
        default_conf = "refused" if is_refusal else "sure"
        status = spec.get("status", default_status)
        confidence = spec.get("confidence", default_conf)
        depends = spec.get("depends", False)
        headline = spec.get("headline")
        key_rows.append(_key_row(
            qid, family=family, expected_status=expected_status,
            depends=depends, headline=headline))
        ans = _answer(qid, status=status, confidence=confidence)
        ans_rows.append(ans)
        if "prov" in spec:
            prov = spec["prov"]
        else:
            prov = True if status == "answered" else None
        refc = spec.get("refusal_class_exact")
        g1_rows.append(_verdict(
            qid, outcome=spec.get("outcome", "correct"),
            provenance_exact=prov, refusal_class_exact=refc,
            is_headline_financial=bool(headline)))
        if neon and depends:
            neon_rows.append(_verdict(
                qid, outcome=spec.get("neon_outcome", spec.get("g2_outcome", spec.get("outcome", "correct"))),
                provenance_exact=spec.get("neon_prov", prov),
                refusal_class_exact=spec.get("neon_refusal_class_exact", refc),
                is_headline_financial=bool(headline)))
        if dual and not depends:
            g2_rows.append(_verdict(
                qid, outcome=spec.get("g2_outcome", spec.get("outcome", "correct")),
                provenance_exact=spec.get("g2_prov", prov),
                refusal_class_exact=spec.get("g2_refusal_class_exact", refc),
                is_headline_financial=bool(headline)))

    key_path = _write_json(tmp_path / "key.json", {"key": key_rows})
    answers_path = _write_json(tmp_path / "merged.json", {"answers": ans_rows})

    g1_path = tmp_path / "g1.json"
    if g1_format == "jsonl":
        _write_jsonl(g1_path, g1_rows)
    elif g1_format == "wrapper_items":
        _write_json(g1_path, {"items": g1_rows})
    elif g1_format == "wrapper_verdicts":
        _write_json(g1_path, {"verdicts": g1_rows})
    else:
        _write_json(g1_path, g1_rows)

    cmd = [
        "score",
        "--key", str(key_path),
        "--answers", str(answers_path),
        "--grader1", str(g1_path),
        "--out", str(tmp_path / "score_out"),
        "--mode", mode,
    ]
    if dual:
        g2_path = tmp_path / "g2.jsonl" if g2_format == "jsonl" else tmp_path / "g2.json"
        if g2_format == "jsonl":
            _write_jsonl(g2_path, g2_rows)
        elif g2_format == "wrapper_items":
            _write_json(g2_path, {"items": g2_rows})
        else:
            _write_json(g2_path, g2_rows)
        cmd += ["--grader2", str(g2_path)]
    if neon:
        neon_path = _write_json(tmp_path / "neon.json", neon_rows)
        cmd += ["--neon", str(neon_path)]
    if allow_single_grader_totals:
        cmd.append("--allow-single-grader-totals")
    if adjudicated_rows is not None:
        adj_path = _write_json(tmp_path / "adj.json", {"adjudicated": adjudicated_rows})
        cmd += ["--adjudicated", str(adj_path)]
    if allow_unadjudicated:
        cmd.append("--allow-unadjudicated")

    rc = exam_eval.main(cmd)
    captured = capsys.readouterr()
    out_dir = tmp_path / "score_out"
    report = None
    dis = None
    if (out_dir / "score_report.json").exists():
        report = json.loads((out_dir / "score_report.json").read_text(encoding="utf-8"))
    if (out_dir / "disagreements.json").exists():
        dis = json.loads((out_dir / "disagreements.json").read_text(encoding="utf-8"))
    return {
        "rc": rc,
        "report": report,
        "disagreements": dis,
        "out_dir": out_dir,
        "stdout": captured.out,
        "stderr": captured.err,
        "key_path": key_path,
        "answers_path": answers_path,
        "g1_path": g1_path,
    }


# ------------------------------------------------------------------ validate-answers

def test_validate_answers_happy_multi_batch_25_25(tmp_path, capsys):
    ids = [f"q{i:02d}" for i in range(1, 51)]
    blind = _write_blind(tmp_path, [_question(qid) for qid in ids])
    batch1 = _write_json(tmp_path / "answers_1_25.json",
                         [_answer(qid) for qid in ids[:25]])
    batch2 = _write_json(tmp_path / "answers_26_50.json",
                         {"items": [_answer(qid) for qid in ids[25:]]})

    packets_root = tmp_path / "packets"
    ev_dir = packets_root / "evidence"
    ev_dir.mkdir(parents=True)
    evidence = {}
    for qid in ids:
        f = ev_dir / f"{qid}.txt"
        f.write_text(f"evidence for {qid}\n", encoding="utf-8")
        evidence[qid] = {
            "file": f"evidence/{qid}.txt",
            "sha256": _sha_file(f),
            "bytes": f.stat().st_size,
        }
    batches = _write_json(packets_root / "batches.json", {
        "questions_file": str(blind),
        "questions_sha256": _sha_file(blind),
        "batch_size": 25,
        "question_count": 50,
        "batches": [ids[:25], ids[25:]],
        "evidence": evidence,
    })
    out = tmp_path / "merged.json"
    rc = exam_eval.main([
        "validate-answers", "--blind", str(blind),
        "--answers", str(batch1), str(batch2),
        "--out", str(out),
        "--batches-json", str(batches),
        "--evidence-dir", str(packets_root),
    ])
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    summary = json.loads(captured.out)
    assert summary["count"] == 50
    assert summary["pit_citation_flag_count"] == 0
    assert summary["batches_verified"] is True
    assert summary["evidence_verified"] is True

    merged = json.loads(out.read_text(encoding="utf-8"))
    assert merged["count"] == 50
    assert merged["questions_sha256"] == _sha_file(blind)
    assert merged["answers_sha256"] == summary["answers_sha256"]
    assert [a["id"] for a in merged["answers"]] == ids
    assert merged["pit_citation_flags"] == []
    # Deterministic bytes across a second run.
    first_bytes = out.read_bytes()
    rc2 = exam_eval.main([
        "validate-answers", "--blind", str(blind),
        "--answers", str(batch1), str(batch2),
        "--out", str(out),
        "--batches-json", str(batches),
        "--evidence-dir", str(packets_root),
    ])
    capsys.readouterr()
    assert rc2 == 0
    assert out.read_bytes() == first_bytes


def test_validate_answers_missing_unknown_duplicate_ids(tmp_path, capsys):
    blind = _write_blind(tmp_path, [_question("q1"), _question("q2")])
    out = tmp_path / "merged.json"

    missing_batch = _write_json(tmp_path / "missing.json", [_answer("q1")])
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(missing_batch), "--out", str(out)])
    err = capsys.readouterr().err
    assert rc != 0 and "missing" in err and "q2" in err
    assert not out.exists()

    unknown_batch = _write_json(tmp_path / "unknown.json", [_answer("q1"), _answer("q2"), _answer("q9")])
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(unknown_batch), "--out", str(out)])
    err = capsys.readouterr().err
    assert rc != 0 and "unknown" in err and "q9" in err

    dup_b1 = _write_json(tmp_path / "dup1.json", [_answer("q1"), _answer("q2")])
    dup_b2 = _write_json(tmp_path / "dup2.json", [_answer("q1")])
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(dup_b1), str(dup_b2), "--out", str(out)])
    err = capsys.readouterr().err
    assert rc != 0 and "duplicate" in err and "q1" in err


def test_validate_answers_forbidden_key_fields_fail_closed(tmp_path, capsys):
    blind = _write_json(tmp_path / "blind.json", {
        "questions": [_question("q1")],
        "meta": {"formula": "leaked"},
    })
    batch = _write_json(tmp_path / "b.json", [_answer("q1")])
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(tmp_path / "merged.json")])
    err = capsys.readouterr().err
    assert rc != 0 and "answer/key" in err and "formula" in err


def test_validate_answers_batches_refuses_batch_over_25_and_bad_question_sha(tmp_path, capsys):
    ids = [f"q{i:02d}" for i in range(1, 27)]
    blind = _write_blind(tmp_path, [_question(qid) for qid in ids])
    batch = _write_json(tmp_path / "answers.json", [_answer(qid) for qid in ids])
    out = tmp_path / "merged.json"

    batches_26 = _write_json(tmp_path / "batches26.json", {
        "questions_sha256": _sha_file(blind),
        "batches": [ids],
        "evidence": {},
    })
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers", str(batch),
                         "--out", str(out), "--batches-json", str(batches_26)])
    err = capsys.readouterr().err
    assert rc != 0 and "25" in err and not out.exists()

    wrong_sha = _write_json(tmp_path / "batches_badsha.json", {
        "questions_sha256": "0" * 64,
        "batches": [ids[:25], ids[25:]],
    })
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers", str(batch),
                         "--out", str(out), "--batches-json", str(wrong_sha)])
    err = capsys.readouterr().err
    assert rc != 0 and "questions_sha256 mismatch" in err and not out.exists()

    # Valid split but mismatched batch membership.
    bad_members = _write_json(tmp_path / "batches_members.json", {
        "questions_sha256": _sha_file(blind),
        "batches": [ids[:25], ids[24:]],
    })
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers", str(batch),
                         "--out", str(out), "--batches-json", str(bad_members)])
    err = capsys.readouterr().err
    assert rc != 0 and "duplicate question id" in err


def test_validate_answers_evidence_sha_verification(tmp_path, capsys):
    ids = ["q1", "q2"]
    blind = _write_blind(tmp_path, [_question(qid) for qid in ids])
    batch = _write_json(tmp_path / "answers.json", [_answer(qid) for qid in ids])
    ev_dir = tmp_path / "evidence"
    ev_dir.mkdir()
    evidence = {}
    for qid in ids:
        f = ev_dir / f"{qid}.txt"
        f.write_text(f"evidence {qid}\n", encoding="utf-8")
        evidence[qid] = {"file": f"evidence/{qid}.txt", "sha256": _sha_file(f)}
    batches = _write_json(tmp_path / "batches.json", {
        "questions_sha256": _sha_file(blind),
        "batches": [ids],
        "evidence": evidence,
    })
    out = tmp_path / "merged.json"
    # --evidence-dir pointing directly at the evidence folder works too.
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers", str(batch),
                         "--out", str(out), "--batches-json", str(batches),
                         "--evidence-dir", str(ev_dir)])
    capsys.readouterr()
    assert rc == 0
    out.unlink()

    (ev_dir / "q2.txt").write_text("tampered evidence\n", encoding="utf-8")
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers", str(batch),
                         "--out", str(out), "--batches-json", str(batches),
                         "--evidence-dir", str(ev_dir)])
    err = capsys.readouterr().err
    assert rc != 0 and "evidence sha256 mismatch" in err and "q2" in err
    assert not out.exists()


@pytest.mark.parametrize("mutate,fragment", [
    (lambda a: {**a, "confidence": "refused"}, "must not have confidence 'refused'"),
    (lambda a: {**a, "status": "not_comparable", "confidence": "sure"}, "must have confidence 'refused'"),
    (lambda a: {**a, "citations": []}, "requires at least one citation"),
    (lambda a: {**a, "citations": [{**a["citations"][0], "page": 0}]}, "positive integer"),
    (lambda a: {**a, "citations": [{**a["citations"][0], "page": "p.3"}]}, "invalid page"),
    (lambda a: {**a, "citations": [{**a["citations"][0], "filed_date": "not-a-date"}]}, "filed_date"),
    (lambda a: {**a, "citations": [{**a["citations"][0], "deck_sha256": ""}]}, "deck_sha256"),
    (lambda a: {**a, "value": None}, "non-null value"),
    (lambda a: {**a, "asked_basis": "   "}, "asked_basis"),
    (lambda a: {**a, "unit": 123}, "unit must be a string"),
])
def test_validate_answers_schema_violations(tmp_path, capsys, mutate, fragment):
    blind = _write_blind(tmp_path, [_question("q1")])
    bad = mutate(_answer("q1"))
    batch = _write_json(tmp_path / "bad.json", [bad])
    out = tmp_path / "merged.json"
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out)])
    err = capsys.readouterr().err
    assert rc != 0
    assert fragment in err
    assert not out.exists()


def test_validate_answers_accepts_multipage_values(tmp_path, capsys):
    blind = _write_blind(tmp_path, [_question("q1"), _question("q2")])
    a1 = _answer("q1")
    a1["citations"][0]["page"] = [3, 4]
    a2 = _answer("q2")
    a2["citations"][0]["page"] = "3-5"
    batch = _write_json(tmp_path / "b.json", [a1, a2])
    out = tmp_path / "merged.json"
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out)])
    capsys.readouterr()
    assert rc == 0


def test_validate_answers_pit_same_day_timestamp_precheck(tmp_path, capsys):
    questions = [
        _question("q1", as_of="2025-03-31"),
        _question("q2", as_of="2025-03-31"),
        _question("q3", as_of="2025-03-31"),
        _question("q4", as_of="2025-03-31T10:00:00"),
        _question("q5", as_of="2025-03-31T10:00:00"),
        _question("q6", as_of="2025-03-31"),
    ]
    blind = _write_blind(tmp_path, questions)
    answers = [
        _answer("q1", filed_date="2025-03-31"),             # date-only same day: pass
        _answer("q2", filed_date="2025-03-31T23:59:59"),    # same instant as EOD: pass
        _answer("q3", filed_date="2025-04-01"),             # next day: flag
        _answer("q4", filed_date="2025-03-31T10:00:01"),    # 1s after as_of timestamp: flag
        _answer("q5", filed_date="2025-03-31"),             # date-only filed = start of day: pass
        _answer("q6", filed_date="2025-03-31T23:59:59"),    # equal to date-only as_of EOD: pass
    ]
    batch = _write_json(tmp_path / "b.json", answers)
    out = tmp_path / "merged.json"

    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out)])
    captured = capsys.readouterr()
    assert rc == 1
    assert "PIT citation flag" in captured.err
    summary = json.loads(captured.out)
    assert summary["pit_citation_flag_count"] == 2
    assert [f["id"] for f in summary["pit_citation_flags"]] == ["q3", "q4"]
    merged = json.loads(out.read_text(encoding="utf-8"))
    assert [f["id"] for f in merged["pit_citation_flags"]] == ["q3", "q4"]
    assert all(f["reason"] == "citation_filed_after_as_of" for f in merged["pit_citation_flags"])

    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out), "--allow-pit-flags"])
    captured = capsys.readouterr()
    assert rc == 0
    assert json.loads(captured.out)["pit_citation_flag_count"] == 2
    assert len(json.loads(out.read_text(encoding="utf-8"))["pit_citation_flags"]) == 2


# ------------------------------------------------------------------ build-grading-packets

def _make_packet_inputs(tmp_path: Path, n: int = 5, depends_ids=("q2", "q4")):
    ids = [f"q{i}" for i in range(1, n + 1)]
    questions = [_question(qid, family="first_order_lookup") for qid in ids]
    blind = _write_blind(tmp_path, questions, "blind.json")
    answers = [_answer(qid, filed_date="2025-02-01") for qid in ids]
    answers_path = _write_json(tmp_path / "merged.json", {"answers": answers})
    key_rows = [
        _key_row(qid, family="second_order_trend" if i % 2 == 0 else "first_order_lookup",
                 depends=(qid in depends_ids))
        for i, qid in enumerate(ids, 1)
    ]
    key_path = _write_json(tmp_path / "key.json", {"key": key_rows})
    ev_root = tmp_path / "packets"
    (ev_root / "evidence").mkdir(parents=True)
    for qid in ids:
        (ev_root / "evidence" / f"{qid}.txt").write_text(f"packet evidence {qid}\n", encoding="utf-8")
    return ids, blind, answers_path, key_path, ev_root


def test_build_grading_packets_routing_manifest_prompts(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 5, ("q2", "q4"))
    freeze = tmp_path / "freeze.sha256"
    freeze.write_text(
        f"{_sha_file(key_path)}  key.json\n"
        f"{_sha_file(blind)}  blind.json\n",
        encoding="utf-8",
    )
    out_dir = tmp_path / "grading_out"
    rc = exam_eval.main([
        "build-grading-packets",
        "--blind", str(blind),
        "--answers", str(answers),
        "--key", str(key_path),
        "--out", str(out_dir),
        "--freeze-sha256", str(freeze),
        "--evidence-dir", str(ev_root),
        "--mode", "release_300",
    ])
    captured = capsys.readouterr()
    assert rc == 0, captured.err

    g1 = [json.loads(line) for line in (out_dir / "grader1_hydrogen_packets.jsonl")
          .read_text(encoding="utf-8").splitlines() if line.strip()]
    g2 = [json.loads(line) for line in (out_dir / "grader2_astra_packets.jsonl")
          .read_text(encoding="utf-8").splitlines() if line.strip()]
    totals = [json.loads(line) for line in (out_dir / "totals_check_neon_route.jsonl")
              .read_text(encoding="utf-8").splitlines() if line.strip()]
    assert [r["id"] for r in g1] == ids
    assert [r["id"] for r in g2] == ["q1", "q3", "q5"]
    assert [r["id"] for r in totals] == ["q2", "q4"]
    assert all(r["depends_on_totals_check"] is False for r in g2)
    assert all(r["depends_on_totals_check"] is True for r in totals)
    for row in g1:
        for required in ("id", "family", "category", "question", "as_of", "isins",
                         "frozen_answer", "key", "evidence_file", "pit_citation_flags",
                         "depends_on_totals_check"):
            assert required in row
        assert row["evidence_file"].endswith(f"{row['id']}.txt")
        assert Path(row["evidence_file"]).is_file()
        assert row["frozen_answer"]["id"] == row["id"]
    # Compact JSONL: one line per row, no pretty-print newlines.
    raw_g1 = (out_dir / "grader1_hydrogen_packets.jsonl").read_text(encoding="utf-8")
    assert len([x for x in raw_g1.splitlines() if x]) == 5
    assert ": " not in raw_g1.splitlines()[0]  # compact separators

    g1_prompt = (out_dir / "grader1_prompt.md").read_text(encoding="utf-8")
    g2_prompt = (out_dir / "grader2_compact_prompt.md").read_text(encoding="utf-8")
    for prompt in (g1_prompt, g2_prompt):
        for token in ("correct | cautious | honest_miss | sure_wrong | pit_leak_or_fabrication",
                      "provenance_exact", "refusal_class_exact", "is_headline_financial",
                      "needs_slide_image", "rationale"):
            assert token in prompt
    assert "totals" in g2_prompt.lower()

    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["mode"] == "release_300"
    assert manifest["counts"]["total"] == 5
    assert manifest["counts"]["grader1_hydrogen"] == 5
    assert manifest["counts"]["grader2_astra"] == 3
    assert manifest["counts"]["totals_check_neon_route"] == 2
    assert manifest["routing"]["grader2_excluded_totals_check_ids"] == ["q2", "q4"]
    assert manifest["routing"]["totals_check_neon_route_ids"] == ["q2", "q4"]
    assert manifest["inputs"]["blind"]["sha256"] == _sha_file(blind)
    assert manifest["inputs"]["answers"]["sha256"] == _sha_file(answers)
    assert manifest["inputs"]["key"]["sha256"] == _sha_file(key_path)
    assert manifest["inputs"]["freeze_sha256"]["sha256"] == _sha_file(freeze)
    for name, meta in manifest["outputs"].items():
        assert meta["sha256"] == _sha_file(out_dir / name)
        assert manifest["output_sha256"][name] == meta["sha256"]
    assert manifest["evidence_files"]["q1"]["sha256"] == _sha_file(ev_root / "evidence" / "q1.txt")


def test_build_grading_packets_pit_flags_embedded_per_row(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 2, ())
    # Rewrite merged answers with one future citation.
    ans_rows = [_answer("q1", filed_date="2025-04-01"), _answer("q2", filed_date="2025-02-01")]
    _write_json(answers, {"answers": ans_rows})
    out_dir = tmp_path / "out"
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(key_path), "--out", str(out_dir)])
    capsys.readouterr()
    assert rc == 0
    rows = [json.loads(x) for x in (out_dir / "grader1_hydrogen_packets.jsonl")
            .read_text(encoding="utf-8").splitlines()]
    assert len(rows[0]["pit_citation_flags"]) == 1
    assert rows[0]["pit_citation_flags"][0]["id"] == "q1"
    assert rows[1]["pit_citation_flags"] == []


def test_build_grading_packets_freeze_mismatch_fails_before_writing(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 2, ())
    out_dir = tmp_path / "out_never_created"

    bad_key_freeze = tmp_path / "freeze_badkey.sha256"
    bad_key_freeze.write_text(f"{'0' * 64}  key.json\n{_sha_file(blind)}  blind.json\n",
                              encoding="utf-8")
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(key_path), "--out", str(out_dir),
                         "--freeze-sha256", str(bad_key_freeze)])
    err = capsys.readouterr().err
    assert rc != 0 and "freeze-sha256 mismatch" in err and "key" in err
    assert not out_dir.exists()

    bad_blind_freeze = tmp_path / "freeze_badblind.sha256"
    bad_blind_freeze.write_text(f"{_sha_file(key_path)}  key.json\n{'1' * 64}  blind.json\n",
                                encoding="utf-8")
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(key_path), "--out", str(out_dir),
                         "--freeze-sha256", str(bad_blind_freeze)])
    err = capsys.readouterr().err
    assert rc != 0 and "freeze-sha256 mismatch" in err and "blind" in err
    assert not out_dir.exists()

    missing_key_entry = tmp_path / "freeze_unrelated.sha256"
    missing_key_entry.write_text(f"{_sha_file(blind)}  something_else.json\n", encoding="utf-8")
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(key_path), "--out", str(out_dir),
                         "--freeze-sha256", str(missing_key_entry)])
    err = capsys.readouterr().err
    assert rc != 0 and "no entry for key file" in err
    assert not out_dir.exists()


def test_build_grading_packets_freeze_json_format(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 2, ())
    freeze = _write_json(tmp_path / "freeze.json", {
        "files": {
            "key.json": {"sha256": _sha_file(key_path)},
            "blind.json": _sha_file(blind),
        }
    })
    out_dir = tmp_path / "out"
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(key_path), "--out", str(out_dir),
                         "--freeze-sha256", str(freeze)])
    capsys.readouterr()
    assert rc == 0
    assert (out_dir / "manifest.json").exists()


def test_build_grading_packets_join_missing_or_extra_ids_fail_closed(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 3, ())
    key_rows = json.loads(key_path.read_text(encoding="utf-8"))["key"]
    bad_key = _write_json(tmp_path / "bad_key.json", {"key": key_rows[:-1]})
    out_dir = tmp_path / "out"
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(bad_key), "--out", str(out_dir)])
    err = capsys.readouterr().err
    assert rc != 0 and "key missing" in err and "q3" in err
    assert not out_dir.exists()

    ans_rows = json.loads(answers.read_text(encoding="utf-8"))["answers"]
    bad_ans = _write_json(tmp_path / "bad_ans.json", {"answers": ans_rows[:-1]})
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(bad_ans), "--key", str(key_path), "--out", str(out_dir)])
    err = capsys.readouterr().err
    assert rc != 0 and "merged answers missing" in err and "q3" in err


def test_build_grading_packets_rejects_non_bool_totals_flag(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 1, ())
    key_rows = json.loads(key_path.read_text(encoding="utf-8"))["key"]
    key_rows[0]["depends_on_totals_check"] = "yes"
    bad_key = _write_json(tmp_path / "bad_key.json", {"key": key_rows})
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(bad_key), "--out", str(tmp_path / "out")])
    err = capsys.readouterr().err
    assert rc != 0 and "depends_on_totals_check must be a boolean" in err


# ------------------------------------------------------------------ score: dual grading + adjudication

def _dual_agreement_rows() -> list[dict]:
    rows = [{"id": f"q{i:02d}", "outcome": "correct"} for i in range(1, 9)]
    rows.append({"id": "q09", "outcome": "correct", "g2_outcome": "cautious"})
    rows.append({"id": "q10", "outcome": "cautious"})
    return rows


def test_score_dual_grader_agreement_kappa_and_allow_unadjudicated(tmp_path, capsys):
    result = _run_score_case(
        tmp_path, _dual_agreement_rows(), capsys, dual=True, mode="pilot_100",
        allow_unadjudicated=True, g1_format="wrapper_verdicts", g2_format="jsonl")
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    dis = result["disagreements"]
    assert report["gate_status"] == "PENDING_ADJUDICATION"
    assert report["metrics"]["agreement_rate"] == pytest.approx(0.9)
    assert report["metrics"]["cohen_kappa"] == pytest.approx(8 / 13)
    assert report["disagreement_summary"]["dual_graded_count"] == 10
    assert report["disagreement_summary"]["disagreement_count"] == 1
    assert report["disagreement_summary"]["unresolved_disagreement_count"] == 1
    assert report["pending_adjudication_ids"] == ["q09"]
    assert dis["dual_graded"] is True
    assert dis["agreement_rate"] == pytest.approx(0.9)
    assert dis["cohen_kappa"] == pytest.approx(8 / 13)
    assert dis["unresolved_disagreement_count"] == 1
    assert len(dis["disagreements"]) == 1
    entry = dis["disagreements"][0]
    assert entry["id"] == "q09"
    assert entry["fields"] == ["outcome"]
    assert entry["conservative_outcome"] == "cautious"
    assert entry["resolved"] is False
    assert dis["pending_adjudication_ids"] == ["q09"]
    # Conservative preview: q09 counts as cautious (not correct) and q10 is cautious -> 8/10 correct.
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(0.8)


def test_score_unresolved_disagreements_fail_closed_but_write_disagreements(tmp_path, capsys):
    result = _run_score_case(
        tmp_path, _dual_agreement_rows(), capsys, dual=True, mode="pilot_100",
        allow_unadjudicated=False)
    assert result["rc"] == 1
    assert "UNRESOLVED_DISAGREEMENTS" in result["stderr"]
    assert result["report"] is None
    assert not (result["out_dir"] / "score_report.json").exists()
    assert result["disagreements"] is not None
    assert result["disagreements"]["unresolved_disagreement_count"] == 1
    assert result["disagreements"]["pending_adjudication_ids"] == ["q09"]


def test_score_adjudicated_override_resolves_disagreement_and_flag(tmp_path, capsys):
    rows = [
        {"id": "q1", "outcome": "sure_wrong", "g2_outcome": "correct"},
        {"id": "q2", "outcome": "correct"},
    ]
    adjudicated = [{
        "id": "q1",
        "outcome": "correct",
        "provenance_exact": True,
        "refusal_class_exact": None,
        "adjudicator": "Command",
        "note": "raw slide checked",
    }]
    result = _run_score_case(
        tmp_path, rows, capsys, dual=True, mode="pilot_100",
        adjudicated_rows=adjudicated, allow_unadjudicated=False)
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    dis = result["disagreements"]
    assert report["gate_status"] == "PASS"
    assert report["all_gates_passed"] is True
    assert report["metrics"]["weighted_score"] == pytest.approx(1.0)
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(1.0)
    assert dis["disagreement_count"] == 1
    assert dis["unresolved_disagreement_count"] == 0
    assert dis["disagreements"][0]["resolved"] is True
    assert dis["disagreements"][0]["adjudicated"]["adjudicator"] == "Command"
    assert dis["mandatory_review_ids"] == ["q1"]
    assert dis["mandatory_review"][0]["final_outcome"] == "correct"
    assert dis["mandatory_review"][0]["adjudicated"] is True


def test_score_rejects_invalid_outcome(tmp_path, capsys):
    rows = [{"id": "q1", "outcome": "correct"}]
    result = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")
    assert result["rc"] == 0
    # Now corrupt the verdict file outcome and re-run.
    bad_g1 = _write_json(tmp_path / "bad_g1.json", [_verdict("q1", outcome="brilliant")])
    rc = exam_eval.main(["score", "--key", str(result["key_path"]),
                         "--answers", str(result["answers_path"]),
                         "--grader1", str(bad_g1), "--out", str(tmp_path / "out2")])
    err = capsys.readouterr().err
    assert rc != 0 and "invalid outcome" in err


# ------------------------------------------------------------------ score: routing breach + exact weights

def test_score_grader2_totals_check_routing_breach_fail_closed(tmp_path, capsys):
    key_rows = [
        _key_row("q1", depends=False),
        _key_row("q2", depends=True),
        _key_row("q3", depends=False),
    ]
    answers = [_answer("q1"), _answer("q2"), _answer("q3")]
    key_path = _write_json(tmp_path / "key.json", {"key": key_rows})
    ans_path = _write_json(tmp_path / "merged.json", {"answers": answers})
    g1_path = _write_json(tmp_path / "g1.json", [_verdict(q) for q in ("q1", "q2", "q3")])
    # Grader 2 wrongly grades totals-check q2.
    bad_g2 = _write_json(tmp_path / "bad_g2.json", [_verdict("q1"), _verdict("q2"), _verdict("q3")])
    out_dir = tmp_path / "out"
    rc = exam_eval.main(["score", "--key", str(key_path), "--answers", str(ans_path),
                         "--grader1", str(g1_path), "--grader2", str(bad_g2),
                         "--out", str(out_dir)])
    err = capsys.readouterr().err
    assert rc != 0 and "routing breach" in err and "q2" in err
    assert not (out_dir / "score_report.json").exists()

    # Grader 2 missing q3 (a non-totals-check row) also fails closed.
    missing_g2 = _write_json(tmp_path / "missing_g2.json", [_verdict("q1")])
    rc = exam_eval.main(["score", "--key", str(key_path), "--answers", str(ans_path),
                         "--grader1", str(g1_path), "--grader2", str(missing_g2),
                         "--out", str(out_dir)])
    err = capsys.readouterr().err
    assert rc != 0 and "grader2 missing" in err and "q3" in err

    # Valid split (q1, q3 for Grader 2; q2 for Neon) succeeds.
    ok_g2 = _write_json(tmp_path / "ok_g2.json", [_verdict("q1"), _verdict("q3")])
    neon_path = _write_json(tmp_path / "neon.json", [_verdict("q2")])
    rc = exam_eval.main(["score", "--key", str(key_path), "--answers", str(ans_path),
                         "--grader1", str(g1_path), "--grader2", str(ok_g2),
                         "--neon", str(neon_path), "--out", str(out_dir)])
    capsys.readouterr()
    assert rc == 0
    report = json.loads((out_dir / "score_report.json").read_text(encoding="utf-8"))
    assert report["counts"]["dual_graded"] == 3
    assert report["counts"]["neon_paired"] == 1
    assert report["counts"]["grader2_paired"] == 2
    assert report["gate_status"] == "PASS"


def test_score_exact_asymmetric_weights(tmp_path, capsys):
    rows = [
        {"id": "q1", "outcome": "correct"},
        {"id": "q2", "outcome": "cautious"},
        {"id": "q3", "outcome": "honest_miss"},
        {"id": "q4", "outcome": "sure_wrong"},
        {"id": "q5", "outcome": "pit_leak_or_fabrication"},
    ]
    result = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")
    assert result["rc"] == 0
    report = result["report"]
    assert report["gate_status"] == "FAIL"
    assert report["metrics"]["weighted_score"] == pytest.approx((1 + 0 - 1 - 5 - 10) / 5)
    assert report["counts"]["weighted_sum"] == -15
    assert report["counts"]["outcomes"] == {
        "correct": 1, "cautious": 1, "honest_miss": 1, "sure_wrong": 1,
        "pit_leak_or_fabrication": 1,
    }
    assert report["gates"]["weighted_score"]["passed"] is False
    assert report["gates"]["confident_wrong_rate"]["actual"] == pytest.approx(1 / 5)


# ------------------------------------------------------------------ score: clean all-pass cases

def _refusal_statuses() -> list[str]:
    return (["not_in_presentations"] * 20
            + ["presentation_missing_from_archive"] * 10
            + ["not_comparable"] * 15)


def test_score_clean_release_300_all_gates_pass(tmp_path, capsys):
    rows = []
    for i in range(150):
        rows.append({"id": f"fo_{i:03d}", "family": "first_order_lookup",
                     "expected_status": "answered", "outcome": "correct"})
    second_families = ["second_order_trend", "guidance_vs_actual", "quarter_diff",
                       "peer_rank", "derived_ratio"]
    for i in range(105):
        rows.append({"id": f"so_{i:03d}", "family": second_families[i % 5],
                     "expected_status": "answered", "outcome": "correct",
                     "depends": i < 10})
    for i, st in enumerate(_refusal_statuses()):
        rows.append({"id": f"rt_{i:02d}", "family": "refusal_trap",
                     "expected_status": st, "outcome": "correct",
                     "refusal_class_exact": True})
    assert len(rows) == 300
    result = _run_score_case(
        tmp_path, rows, capsys, dual=True, neon=True, mode="release_300",
        g1_format="wrapper_verdicts", g2_format="wrapper_items")
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    assert report["gate_status"] == "PASS"
    assert report["all_gates_passed"] is True
    assert report["weighted_score"] == pytest.approx(1.0)
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(1.0)
    assert report["metrics"]["second_order_accuracy"] == pytest.approx(1.0)
    assert report["metrics"]["refusal_trap_accuracy"] == pytest.approx(1.0)
    assert report["metrics"]["provenance_accuracy"] == pytest.approx(1.0)
    assert report["metrics"]["confident_wrong_rate"] == pytest.approx(0.0)
    assert report["metrics"]["pit_leak_or_fabrication_count"] == 0
    assert report["counts"]["refusal_sure_bogus"] == 0
    assert report["counts"]["dual_graded"] == 300
    assert report["counts"]["neon_paired"] == 10
    assert report["counts"]["grader2_paired"] == 290
    assert report["metrics"]["agreement_rate"] == pytest.approx(1.0)
    assert report["metrics"]["cohen_kappa"] == pytest.approx(1.0)
    assert report["gates"]["headline_confident_wrong_rate"]["applicable"] is False
    assert report["failures"] == []
    assert result["disagreements"]["disagreement_count"] == 0
    assert result["disagreements"]["mandatory_review"] == []
    md = (result["out_dir"] / "score_report.md").read_text(encoding="utf-8")
    assert "# Deck Exam Evaluation Report" in md
    assert "| confident_wrong_rate |" in md
    assert "| answerable_accuracy |" in md
    assert md.index("| confident_wrong_rate |") < md.index("| answerable_accuracy |")
    assert md.index("Confident wrong answers (reported first)") < md.index("Answerable share answered right")
    assert "| weighted_score |" in md
    assert "FAIL" not in md


def test_score_clean_pilot_100_all_gates_pass(tmp_path, capsys):
    families = ["trend", "guidance_vs_actual", "quarter_diff", "peer_compare", "derived_ratio"]
    rows = [
        {"id": f"p{i:03d}", "family": families[i % 5], "expected_status": "answered",
         "outcome": "correct", "headline": (i < 10)}
        for i in range(100)
    ]
    result = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100",
                             g1_format="jsonl")
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    assert report["gate_status"] == "PASS"
    assert report["all_gates_passed"] is True
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(1.0)
    assert report["metrics"]["second_order_accuracy"] == pytest.approx(1.0)
    assert report["metrics"]["second_order_accuracy"] == pytest.approx(
        report["metrics"]["answerable_accuracy"])
    assert report["gates"]["headline_confident_wrong_rate"]["applicable"] is True
    assert report["gates"]["headline_confident_wrong_rate"]["actual"] == pytest.approx(0.0)
    assert report["disagreement_summary"]["dual_graded_count"] == 0
    assert report["metrics"]["agreement_rate"] is None
    assert report["metrics"]["cohen_kappa"] is None


# ------------------------------------------------------------------ score: gate boundaries

def test_gate_single_pit_leak_blocks_release_even_at_high_accuracy(tmp_path, capsys):
    rows = [{"id": f"q{i:03d}", "outcome": "correct"} for i in range(299)]
    rows.append({"id": "q299", "outcome": "pit_leak_or_fabrication"})
    result = _run_score_case(tmp_path, rows, capsys, dual=False, mode="release_300")
    report = result["report"]
    assert result["rc"] == 0
    assert report["gate_status"] == "FAIL"
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(299 / 300)
    assert report["gates"]["answerable_accuracy"]["passed"] is True
    assert report["gates"]["weighted_score"]["passed"] is True
    assert report["gates"]["pit_leak_or_fabrication_count"]["actual"] == 1
    assert report["gates"]["pit_leak_or_fabrication_count"]["passed"] is False
    assert [f["gate"] for f in report["failures"]] == ["pit_leak_or_fabrication_count"]
    assert report["mandatory_review_ids"] == ["q299"]
    assert result["disagreements"]["mandatory_review"][0]["reasons"] == ["pit_leak_or_fabrication"]


def test_gate_answerable_accuracy_boundary(tmp_path, capsys):
    # 16 cautious of 300 => 284/300 = 94.67% < 95% fails; weighted 0.9467 still passes.
    rows = [{"id": f"q{i:03d}", "outcome": "correct"} for i in range(284)]
    rows += [{"id": f"q{i:03d}", "outcome": "cautious"} for i in range(284, 300)]
    report = _run_score_case(tmp_path, rows, capsys, dual=False, mode="release_300")["report"]
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(284 / 300)
    assert report["gates"]["answerable_accuracy"]["passed"] is False
    assert report["gates"]["weighted_score"]["passed"] is True
    assert report["gate_status"] == "FAIL"

    # 15 cautious of 300 => exactly 95.0% meets the bar (weighted 0.95 too).
    tmp2 = tmp_path / "boundary_pass"
    tmp2.mkdir()
    rows2 = [{"id": f"q{i:03d}", "outcome": "correct"} for i in range(285)]
    rows2 += [{"id": f"q{i:03d}", "outcome": "cautious"} for i in range(285, 300)]
    report2 = _run_score_case(tmp2, rows2, capsys, dual=False, mode="release_300")["report"]
    assert report2["metrics"]["answerable_accuracy"] == pytest.approx(0.95)
    assert report2["gates"]["answerable_accuracy"]["passed"] is True
    assert report2["gate_status"] == "PASS"


def test_gate_confident_wrong_1_of_100_meets_bar_2_fails(tmp_path, capsys):
    rows = [{"id": f"q{i:03d}", "family": "second_order_trend", "outcome": "correct"}
            for i in range(100)]
    rows[0] = {**rows[0], "outcome": "sure_wrong"}
    result = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")
    report = result["report"]
    assert report["metrics"]["confident_wrong_rate"] == pytest.approx(0.01)
    assert report["gates"]["confident_wrong_rate"]["passed"] is True
    assert report["gate_status"] == "PASS"

    tmp2 = tmp_path / "two_wrong"
    tmp2.mkdir()
    rows2 = [dict(r) for r in rows]
    rows2[1] = {**rows2[1], "outcome": "sure_wrong"}
    report2 = _run_score_case(tmp2, rows2, capsys, dual=False, mode="pilot_100")["report"]
    assert report2["metrics"]["confident_wrong_rate"] == pytest.approx(0.02)
    assert report2["gates"]["confident_wrong_rate"]["passed"] is False
    assert report2["gate_status"] == "FAIL"


def test_gate_headline_confident_wrong_boundary(tmp_path, capsys):
    rows = [{"id": f"q{i:03d}", "outcome": "correct", "headline": (i < 100)}
            for i in range(300)]
    rows[0] = {**rows[0], "outcome": "sure_wrong"}
    report = _run_score_case(tmp_path, rows, capsys, dual=False, mode="release_300")["report"]
    assert report["metrics"]["confident_wrong_rate"] == pytest.approx(1 / 300)
    assert report["gates"]["confident_wrong_rate"]["passed"] is True
    assert report["metrics"]["headline_confident_wrong_rate"] == pytest.approx(1 / 100)
    assert report["gates"]["headline_confident_wrong_rate"]["passed"] is False
    assert report["gate_status"] == "FAIL"


def test_gate_refusal_sure_bogus_and_refusal_accuracy(tmp_path, capsys):
    rows = (
        [{"id": f"a{i:03d}", "outcome": "correct"} for i in range(255)]
        + [{"id": f"r{i:02d}", "family": "refusal_trap",
            "expected_status": st, "outcome": "correct", "refusal_class_exact": True,
            "status": st, "confidence": "refused"}
           for i, st in enumerate(_refusal_statuses())]
    )
    # One refusal trap answered 'sure' with outcome sure_wrong.
    rows[255] = {
        **rows[255],
        "outcome": "sure_wrong",
        "refusal_class_exact": False,
        "status": "answered",
        "confidence": "sure",
    }
    report = _run_score_case(tmp_path, rows, capsys, dual=False, mode="release_300")["report"]
    assert report["metrics"]["refusal_trap_accuracy"] == pytest.approx(44 / 45)
    assert report["gates"]["refusal_trap_accuracy"]["passed"] is True  # 97.78% >= 95%
    assert report["metrics"]["refusal_sure_bogus_count"] == 1
    assert report["gates"]["refusal_sure_bogus_count"]["passed"] is False
    assert report["gate_status"] == "FAIL"

    # Refusal accuracy failure: 3 wrong refusal classes -> 42/45 = 93.33% < 95%.
    tmp2 = tmp_path / "refusal_acc"
    tmp2.mkdir()
    rows2 = [dict(r) for r in rows]
    rows2[255] = {**rows[255], "outcome": "correct", "refusal_class_exact": True,
                  "status": "not_comparable", "confidence": "refused"}
    for i in (256, 257, 258):
        rows2[i] = {**rows2[i], "outcome": "honest_miss", "refusal_class_exact": False,
                    "status": "not_comparable", "confidence": "refused"}
    report2 = _run_score_case(tmp2, rows2, capsys, dual=False, mode="release_300")["report"]
    assert report2["metrics"]["refusal_sure_bogus_count"] == 0
    assert report2["metrics"]["refusal_trap_accuracy"] == pytest.approx(42 / 45)
    assert report2["gates"]["refusal_trap_accuracy"]["passed"] is False
    assert report2["gate_status"] == "FAIL"


def test_gate_second_order_accuracy_below_92(tmp_path, capsys):
    rows = ([{"id": f"fo{i:03d}", "family": "first_order_lookup", "outcome": "correct"}
             for i in range(50)]
            + [{"id": f"so{i:03d}", "family": "second_order_trend",
                "outcome": "correct" if i < 45 else "cautious"}
               for i in range(50)])
    report = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")["report"]
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(0.95)
    assert report["gates"]["answerable_accuracy"]["passed"] is True
    assert report["metrics"]["second_order_accuracy"] == pytest.approx(0.90)
    assert report["gates"]["second_order_accuracy"]["passed"] is False
    assert report["metrics"]["weighted_score"] == pytest.approx(0.95)
    assert report["gates"]["weighted_score"]["passed"] is True
    assert [f["gate"] for f in report["failures"]] == ["second_order_accuracy"]
    assert report["gate_status"] == "FAIL"


def test_gate_weighted_score_below_090(tmp_path, capsys):
    rows = [{"id": f"q{i:03d}", "outcome": "correct"} for i in range(95)]
    rows.append({"id": "q095", "outcome": "sure_wrong"})
    rows += [{"id": f"q{i:03d}", "outcome": "honest_miss"} for i in range(96, 100)]
    report = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")["report"]
    assert report["metrics"]["answerable_accuracy"] == pytest.approx(0.95)
    assert report["gates"]["answerable_accuracy"]["passed"] is True
    assert report["metrics"]["confident_wrong_rate"] == pytest.approx(0.01)
    assert report["gates"]["confident_wrong_rate"]["passed"] is True
    assert report["metrics"]["weighted_score"] == pytest.approx(0.86)
    assert report["gates"]["weighted_score"]["passed"] is False
    assert [f["gate"] for f in report["failures"]] == ["weighted_score"]
    assert report["gate_status"] == "FAIL"


def test_gate_provenance_below_98(tmp_path, capsys):
    rows = [{"id": f"q{i:03d}", "outcome": "correct", "prov": (i >= 3)} for i in range(100)]
    report = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")["report"]
    assert report["metrics"]["provenance_accuracy"] == pytest.approx(0.97)
    assert report["gates"]["provenance_accuracy"]["passed"] is False
    assert report["metrics"]["weighted_score"] == pytest.approx(1.0)
    assert [f["gate"] for f in report["failures"]] == ["provenance_accuracy"]
    assert report["gate_status"] == "FAIL"


def test_build_grading_packets_prompts_mention_neon_route(tmp_path, capsys):
    ids, blind, answers, key_path, ev_root = _make_packet_inputs(tmp_path, 2, ("q2",))
    out_dir = tmp_path / "out"
    rc = exam_eval.main(["build-grading-packets", "--blind", str(blind), "--answers",
                         str(answers), "--key", str(key_path), "--out", str(out_dir)])
    capsys.readouterr()
    assert rc == 0
    g1_prompt = (out_dir / "grader1_prompt.md").read_text(encoding="utf-8")
    assert "totals_check_neon_route.jsonl" in g1_prompt
    assert "--neon" in g1_prompt
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["routing"]["totals_check_neon_route"]["file"] == "totals_check_neon_route.jsonl"
    assert manifest["routing"]["totals_check_neon_route"]["grader_pair"] == [
        "grader1_hydrogen", "neon"]
    assert manifest["routing"]["totals_check_neon_route"]["score_flag"] == "--neon"


def test_score_report_markdown_lists_failures_and_family_breakdown(tmp_path, capsys):
    rows = [
        {"id": "q1", "family": "first_order_lookup", "outcome": "correct"},
        {"id": "q2", "family": "second_order_trend", "outcome": "pit_leak_or_fabrication"},
    ]
    result = _run_score_case(tmp_path, rows, capsys, dual=False, mode="pilot_100")
    md = (result["out_dir"] / "score_report.md").read_text(encoding="utf-8")
    assert "Gate status: **FAIL**" in md
    assert "`pit_leak_or_fabrication_count`" in md
    assert "| first_order_lookup |" in md
    assert "| second_order_trend |" in md
    report = result["report"]
    assert report["breakdown_by_family"]["second_order_trend"]["outcomes"][
        "pit_leak_or_fabrication"] == 1
    assert report["breakdown_by_family"]["second_order_trend"]["weighted_score"] == pytest.approx(-10.0)


# ------------------------------------------------------------------ review regressions

def test_validate_answers_timezone_aware_pit_regression(tmp_path, capsys):
    questions = [
        _question("tz1", as_of="2025-05-10T18:30:00+05:30"),
        _question("tz2", as_of="2025-05-10T15:00:00Z"),
        _question("tz3", as_of="2025-05-10"),
        _question("tz4", as_of="2025-05-10"),
        _question("tz5", as_of="2025-05-10T12:00:00"),  # naive -> IST 12:00
        _question("tz6", as_of="2025-05-10T12:00:00"),  # naive -> IST 12:00 = 06:30Z
        _question("tz7", as_of="2025-05-10"),
        _question("tz8", as_of="2025-05-10"),
    ]
    blind = _write_blind(tmp_path, questions)
    answers = [
        # as_of 18:30+05:30 = 13:00Z; filed 18:00Z is 5h later -> FLAG.
        _answer("tz1", filed_date="2025-05-10T18:00:00Z"),
        # as_of 15:00Z; filed 18:00+05:30 = 12:30Z is 2.5h earlier -> SAFE.
        _answer("tz2", filed_date="2025-05-10T18:00:00+05:30"),
        # date-only as_of EOD IST; timestamp same day -> SAFE.
        _answer("tz3", filed_date="2025-05-10T18:00:00+05:30"),
        # next day 00:01+05:30 is after date-only as_of EOD -> FLAG.
        _answer("tz4", filed_date="2025-05-11T00:01:00+05:30"),
        # naive filed 12:30 IST = 07:00Z > naive as_of 12:00 IST = 06:30Z -> FLAG.
        _answer("tz5", filed_date="2025-05-10T12:30:00"),
        # explicit 06:00Z <= naive as_of 12:00 IST (06:30Z) -> SAFE.
        _answer("tz6", filed_date="2025-05-10T06:00:00Z"),
        _answer("tz7", filed_date="2025-05-10"),
        _answer("tz8", filed_date="2025-05-11"),
    ]
    batch = _write_json(tmp_path / "tz_answers.json", answers)
    out = tmp_path / "tz_merged.json"
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out), "--allow-pit-flags"])
    captured = capsys.readouterr()
    assert rc == 0, captured.err
    summary = json.loads(captured.out)
    assert [f["id"] for f in summary["pit_citation_flags"]] == ["tz1", "tz4", "tz5", "tz8"]

    merged = json.loads(out.read_text(encoding="utf-8"))
    flags_by_id = {f["id"]: f for f in merged["pit_citation_flags"]}
    assert flags_by_id["tz1"]["as_of"] == "2025-05-10T18:30:00+05:30"
    assert flags_by_id["tz1"]["filed_date"] == "2025-05-10T18:00:00Z"
    cites = {a["id"]: a["citations"][0] for a in merged["answers"]}
    assert cites["tz1"]["filed_date"] == "2025-05-10T18:00:00Z"
    assert cites["tz2"]["filed_date"] == "2025-05-10T18:00:00+05:30"
    assert cites["tz4"]["filed_date"] == "2025-05-11T00:01:00+05:30"
    assert cites["tz7"]["filed_date"] == "2025-05-10"

    # Invalid as_of and invalid/out-of-range offsets are rejected cleanly.
    bad_blind = _write_blind(tmp_path, [_question("bad_asof", as_of="2025-02-30")], "bad_blind.json")
    ok_batch = _write_json(tmp_path / "ok_batch.json", [_answer("bad_asof")])
    rc = exam_eval.main(["validate-answers", "--blind", str(bad_blind), "--answers",
                         str(ok_batch), "--out", str(tmp_path / "bad_merged.json")])
    err = capsys.readouterr().err
    assert rc != 0 and "as_of" in err

    bad_cit = _answer("q1", filed_date="2025-05-10T18:00:00+25:00")
    bad_batch = _write_json(tmp_path / "bad_cit_batch.json", [bad_cit])
    good_blind = _write_blind(tmp_path, [_question("q1")], "good_blind.json")
    rc = exam_eval.main(["validate-answers", "--blind", str(good_blind), "--answers",
                         str(bad_batch), "--out", str(tmp_path / "bad_cit_merged.json")])
    err = capsys.readouterr().err
    assert rc != 0 and "filed_date" in err


def test_validate_answers_citation_sha256_fallback(tmp_path, capsys):
    blind = _write_blind(tmp_path, [_question("q1"), _question("q2")])
    a1 = _answer("q1")
    a1["citations"] = [{"sha256": "b" * 64, "page": 2, "filed_date": "2025-01-15"}]
    a2 = _answer("q2")
    a2["citations"] = [{
        "deck_sha256": "a" * 64,
        "sha256": "b" * 64,
        "page": 4,
        "filed_date": "2025-01-15",
    }]
    batch = _write_json(tmp_path / "sha_batch.json", [a1, a2])
    out = tmp_path / "sha_merged.json"
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out)])
    capsys.readouterr()
    assert rc == 0
    merged = json.loads(out.read_text(encoding="utf-8"))
    by_id = {a["id"]: a for a in merged["answers"]}
    c1 = by_id["q1"]["citations"][0]
    c2 = by_id["q2"]["citations"][0]
    assert c1["deck_sha256"] == "b" * 64
    assert "sha256" not in c1
    assert c2["deck_sha256"] == "a" * 64
    assert "sha256" not in c2


def test_validate_answers_evidence_dir_without_batches_json_fails_closed(tmp_path, capsys):
    blind = _write_blind(tmp_path, [_question("q1")])
    batch = _write_json(tmp_path / "b.json", [_answer("q1")])
    ev_dir = tmp_path / "evidence"
    ev_dir.mkdir()
    (ev_dir / "q1.txt").write_text("evidence\n", encoding="utf-8")
    out = tmp_path / "merged.json"
    rc = exam_eval.main(["validate-answers", "--blind", str(blind), "--answers",
                         str(batch), "--out", str(out), "--evidence-dir", str(ev_dir)])
    err = capsys.readouterr().err
    assert rc != 0
    assert "--evidence-dir" in err and "--batches-json" in err
    assert not out.exists()


def test_score_neon_dual_grading_agreement(tmp_path, capsys):
    rows = [
        {"id": "q1", "outcome": "correct", "depends": False},
        {"id": "q2", "outcome": "correct", "depends": True},
        {"id": "q3", "outcome": "correct", "depends": True},
    ]
    result = _run_score_case(tmp_path, rows, capsys, dual=True, neon=True, mode="release_300")
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    assert report["gate_status"] == "PASS"
    assert report["counts"]["dual_graded"] == 3
    assert report["counts"]["grader2_paired"] == 1
    assert report["counts"]["neon_paired"] == 2
    assert report["metrics"]["agreement_rate"] == pytest.approx(1.0)
    assert report["metrics"]["cohen_kappa"] == pytest.approx(1.0)
    assert result["disagreements"]["dual_graded"] is True
    assert result["disagreements"]["neon_paired_count"] == 2
    assert result["disagreements"]["disagreement_count"] == 0


def test_score_neon_disagreement_flow_pending_and_adjudicated_override(tmp_path, capsys):
    rows = [
        {"id": "q1", "outcome": "correct", "depends": False},
        {"id": "q2", "outcome": "correct", "depends": True, "neon_outcome": "sure_wrong"},
    ]
    run1 = tmp_path / "run_fail_closed"
    result = _run_score_case(run1, rows, capsys, dual=True, neon=True, mode="release_300")
    assert result["rc"] == 1
    assert "UNRESOLVED_DISAGREEMENTS" in result["stderr"]
    assert result["report"] is None
    dis = result["disagreements"]
    assert dis["unresolved_disagreement_count"] == 1
    assert dis["pending_adjudication_ids"] == ["q2"]
    entry = dis["disagreements"][0]
    assert entry["id"] == "q2"
    assert entry["fields"] == ["outcome"]
    assert entry["second_grader"] == "neon"
    assert entry["grader1"]["outcome"] == "correct"
    assert entry["neon"]["outcome"] == "sure_wrong"
    assert entry["grader2"]["outcome"] == "sure_wrong"
    assert entry["resolved"] is False
    assert dis["mandatory_review_ids"] == ["q2"]
    assert dis["mandatory_review"][0]["second_grader"] == "neon"
    assert dis["mandatory_review"][0]["neon_outcome"] == "sure_wrong"

    run2 = tmp_path / "run_allow"
    result2 = _run_score_case(
        run2, rows, capsys, dual=True, neon=True, mode="release_300",
        allow_unadjudicated=True)
    assert result2["rc"] == 0, result2["stderr"]
    report2 = result2["report"]
    assert report2["gate_status"] == "PENDING_ADJUDICATION"
    assert report2["pending_adjudication_ids"] == ["q2"]
    assert report2["counts"]["sure_wrong"] == 1
    assert report2["metrics"]["answerable_accuracy"] == pytest.approx(0.5)
    assert report2["metrics"]["weighted_score"] == pytest.approx((1 - 5) / 2)

    run3 = tmp_path / "run_adjudicated"
    adj = [{
        "id": "q2",
        "outcome": "correct",
        "provenance_exact": True,
        "refusal_class_exact": None,
        "adjudicator": "Command",
        "note": "raw slide reviewed",
    }]
    result3 = _run_score_case(
        run3, rows, capsys, dual=True, neon=True, mode="release_300",
        adjudicated_rows=adj)
    assert result3["rc"] == 0, result3["stderr"]
    report3 = result3["report"]
    assert report3["gate_status"] == "PASS"
    assert report3["metrics"]["weighted_score"] == pytest.approx(1.0)
    dis3 = result3["disagreements"]
    assert dis3["unresolved_disagreement_count"] == 0
    assert dis3["disagreements"][0]["resolved"] is True
    assert dis3["mandatory_review"][0]["id"] == "q2"
    assert dis3["mandatory_review"][0]["adjudicated"] is True
    assert dis3["mandatory_review"][0]["final_outcome"] == "correct"


def test_score_neon_missing_non_totals_and_grader2_requires_neon(tmp_path, capsys):
    key_rows = [_key_row("q1", depends=False), _key_row("q2", depends=True)]
    answers = [_answer("q1"), _answer("q2")]
    key_path = _write_json(tmp_path / "key.json", {"key": key_rows})
    ans_path = _write_json(tmp_path / "merged.json", {"answers": answers})
    g1_path = _write_json(tmp_path / "g1.json", [_verdict("q1"), _verdict("q2")])
    g2_path = _write_json(tmp_path / "g2.json", [_verdict("q1")])
    base = ["score", "--key", str(key_path), "--answers", str(ans_path),
            "--grader1", str(g1_path), "--grader2", str(g2_path),
            "--mode", "pilot_100"]

    # Neon missing the totals-check row.
    neon_empty = _write_json(tmp_path / "neon_empty.json", [])
    rc = exam_eval.main(base + ["--neon", str(neon_empty),
                                "--out", str(tmp_path / "out_missing")])
    err = capsys.readouterr().err
    assert rc != 0 and "neon missing totals-check" in err and "q2" in err

    # Neon grading a non-totals-check row.
    neon_non_totals = _write_json(
        tmp_path / "neon_non_totals.json", [_verdict("q1"), _verdict("q2")])
    rc = exam_eval.main(base + ["--neon", str(neon_non_totals),
                                "--out", str(tmp_path / "out_non_totals")])
    err = capsys.readouterr().err
    assert rc != 0 and "neon routing mismatch" in err and "q1" in err
    assert "non-totals-check" in err

    # Grader 2 supplied + totals rows exist, but no --neon -> fail closed.
    rc = exam_eval.main(base + ["--out", str(tmp_path / "out_no_neon")])
    err = capsys.readouterr().err
    assert rc != 0 and "--neon" in err and "totals-check" in err

    # Explicit --allow-single-grader-totals permits single-graded totals rows.
    out_ok = tmp_path / "out_allow_single"
    rc = exam_eval.main(base + ["--allow-single-grader-totals", "--out", str(out_ok)])
    capsys.readouterr()
    assert rc == 0
    report = json.loads((out_ok / "score_report.json").read_text(encoding="utf-8"))
    assert report["counts"]["dual_graded"] == 1
    assert report["counts"]["grader2_paired"] == 1
    assert report["counts"]["neon_paired"] == 0

    # --neon-verdicts alias works for the valid Grader 1 + Neon pairing.
    neon_ok = _write_json(tmp_path / "neon_ok.json", [_verdict("q2")])
    out_alias = tmp_path / "out_alias"
    rc = exam_eval.main(base + ["--neon-verdicts", str(neon_ok), "--out", str(out_alias)])
    capsys.readouterr()
    assert rc == 0
    report_alias = json.loads((out_alias / "score_report.json").read_text(encoding="utf-8"))
    assert report_alias["counts"]["dual_graded"] == 2
    assert report_alias["counts"]["neon_paired"] == 1


def test_score_missing_provenance_on_answered_rows_counts_as_false(tmp_path, capsys):
    rows = [
        {"id": "q1", "outcome": "correct", "prov": True},
        {"id": "q2", "outcome": "correct", "prov": None},
    ]
    result = _run_score_case(tmp_path, rows, capsys, mode="pilot_100")
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    assert report["metrics"]["provenance_accuracy"] == pytest.approx(0.5)
    gate = report["gates"]["provenance_accuracy"]
    assert gate["applicable"] is True
    assert gate["passed"] is False
    assert gate["actual"] == pytest.approx(0.5)
    assert report["counts"]["provenance_missing"] == 1
    assert report["missing_provenance_verdict_ids"] == ["q2"]
    assert report["warnings"] == ["missing_provenance_verdict: q2"]
    assert result["disagreements"]["missing_provenance_verdict_ids"] == ["q2"]
    assert result["disagreements"]["missing_provenance_verdict"] == [
        {"id": "q2", "flag": "missing_provenance_verdict"}]
    assert report["gate_status"] == "FAIL"

    # All answered rows missing provenance => 0/1 FAIL, never PASS (n/a).
    result2 = _run_score_case(
        tmp_path / "all_missing", [{"id": "q1", "outcome": "correct", "prov": None}],
        capsys, mode="pilot_100")
    report2 = result2["report"]
    gate2 = report2["gates"]["provenance_accuracy"]
    assert gate2["applicable"] is True
    assert gate2["passed"] is False
    assert gate2["actual"] == pytest.approx(0.0)
    assert report2["metrics"]["provenance_accuracy"] == pytest.approx(0.0)
    md2 = (result2["out_dir"] / "score_report.md").read_text(encoding="utf-8")
    provenance_line = next(line for line in md2.splitlines() if line.startswith("| provenance_accuracy |"))
    assert "n/a" not in provenance_line
    assert "FAIL" in provenance_line


def test_score_refusal_trap_sure_pit_leak_counts_as_bogus(tmp_path, capsys):
    rows = (
        [{"id": f"a{i:03d}", "outcome": "correct"} for i in range(55)]
        + [{"id": f"r{i:02d}", "family": "refusal_trap",
            "expected_status": st, "outcome": "correct", "refusal_class_exact": True,
            "status": st, "confidence": "refused"}
           for i, st in enumerate(_refusal_statuses())]
    )
    rows[55] = {
        **rows[55],
        "outcome": "pit_leak_or_fabrication",
        "refusal_class_exact": False,
        "status": "answered",
        "confidence": "sure",
    }
    report = _run_score_case(tmp_path, rows, capsys, mode="release_300")["report"]
    assert report["counts"]["refusal_sure_bogus"] == 1
    assert report["metrics"]["refusal_sure_bogus_count"] == 1
    assert report["gates"]["refusal_sure_bogus_count"]["passed"] is False
    assert report["metrics"]["pit_leak_or_fabrication_count"] == 1
    assert report["gates"]["pit_leak_or_fabrication_count"]["passed"] is False
    assert report["gate_status"] == "FAIL"


def test_score_expected_status_validation_alias_and_refusal_fallback(tmp_path, capsys):
    bad = _run_score_case(
        tmp_path / "bad_status",
        [{"id": "q1", "expected_status": "mystery_status", "outcome": "correct"}],
        capsys, mode="pilot_100")
    assert bad["rc"] != 0
    assert "unknown expected_status" in bad["stderr"]
    assert "mystery_status" in bad["stderr"]

    rows = [
        {"id": "r1", "family": "refusal_trap",
         "expected_status": "not_in_held_presentations",
         "status": "not_in_presentations", "confidence": "refused",
         "outcome": "correct", "refusal_class_exact": None},
        {"id": "r2", "family": "refusal_trap",
         "expected_status": "not_in_presentations",
         "status": "not_comparable", "confidence": "refused",
         "outcome": "correct", "refusal_class_exact": None},
        {"id": "r3", "family": "refusal_trap",
         "expected_status": "not_in_presentations",
         "status": "not_in_held_presentations", "confidence": "refused",
         "outcome": "correct", "refusal_class_exact": None},
    ]
    result = _run_score_case(tmp_path / "alias", rows, capsys, mode="pilot_100")
    assert result["rc"] == 0, result["stderr"]
    report = result["report"]
    assert report["counts"]["refusal_traps"] == 3
    assert report["counts"]["refusal_exact"] == 2
    assert report["metrics"]["refusal_trap_accuracy"] == pytest.approx(2 / 3)
    assert report["gates"]["refusal_trap_accuracy"]["passed"] is False
    assert report["metrics"]["refusal_sure_bogus_count"] == 0
    assert report["gate_status"] == "FAIL"


def test_score_adjudicated_provenance_none_rejected_on_provenance_disagreement(tmp_path, capsys):
    rows = [{"id": "q1", "outcome": "correct", "prov": True, "g2_prov": False}]
    adj_none = [{
        "id": "q1",
        "outcome": "correct",
        "provenance_exact": None,
        "refusal_class_exact": None,
        "adjudicator": "Command",
        "note": "cannot decide provenance",
    }]
    bad = _run_score_case(
        tmp_path / "adj_none", rows, capsys, dual=True, mode="pilot_100",
        adjudicated_rows=adj_none)
    assert bad["rc"] != 0
    assert "boolean provenance_exact" in bad["stderr"]
    assert bad["report"] is None
    assert not (bad["out_dir"] / "disagreements.json").exists()

    adj_true = [{**adj_none[0], "provenance_exact": True, "note": "checked slide"}]
    ok = _run_score_case(
        tmp_path / "adj_true", rows, capsys, dual=True, mode="pilot_100",
        adjudicated_rows=adj_true)
    assert ok["rc"] == 0, ok["stderr"]
    report = ok["report"]
    assert report["gate_status"] == "PASS"
    assert report["metrics"]["provenance_accuracy"] == pytest.approx(1.0)
    assert ok["disagreements"]["disagreements"][0]["fields"] == ["provenance_exact"]
    assert ok["disagreements"]["disagreements"][0]["resolved"] is True


