"""Front desk intake (T-319): tickets filed verbatim, answers stored, search.

Every test works on a throwaway checkout root under .tmp (the pattern from
test_task_board.py), so the real tasks/TASKS.md is never touched. The suite
conftest already points REALITY_DATA_ROOT at an empty scratch dir (T-255).
"""
from __future__ import annotations

import datetime
import json
import sys
from pathlib import Path

import pytest

from reality_engine.scripts import front_desk_intake as fd
from reality_engine.scripts import task_board

REPO = Path(__file__).resolve().parents[2]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
sys.path.insert(0, str(FIXTURES))

from dsh_worker_testenv import make_temp_dir, remove_tree  # noqa: E402


@pytest.fixture()
def root():
    """A sandbox-safe temp checkout root: inherited ACL, unlike tempfile's mode-0700 dir."""
    path = make_temp_dir(REPO / ".tmp" / "front-desk-tests", "desk-")
    yield path
    remove_tree(path)


def _board(root: Path, rows: dict[str, list[str]] | None = None) -> Path:
    tasks = root / "tasks"
    tasks.mkdir(parents=True, exist_ok=True)
    lines = ["# Tickets", "", "One row per line, kept in its section.", ""]
    for section in task_board.SECTIONS:
        lines.extend([f"## {section}", ""])
        lines.extend((rows or {}).get(section, []))
        lines.append("")
    (tasks / "TASKS.md").write_text("\n".join(lines), encoding="utf-8")
    (tasks / "TASKS_DONE.md").write_text("# Done tickets\n", encoding="utf-8")
    return root


def _row(row_id="T-001", title="seed ticket", section_line=""):
    today = datetime.date.today().isoformat()
    return (f"- {row_id} | OPEN | P2 | {title} | accept: Shivam | "
            f"from: test | opened {today}")


def _load(root: Path):
    live, _done = task_board.load_rows(root)
    return {row.id: row for row in live}


TEXT = "please check whether the s10 snapshot still holds the old dividend rows"


def test_ticket_filed_with_verbatim_why(root):
    _board(root)
    ticket_id = fd.file_ticket(text=TEXT, section="Data", priority="P1", root=root)
    assert ticket_id == "T-001"
    row = _load(root)["T-001"]
    assert TEXT in row.why, "Shivam's words go into why verbatim"
    assert fd.today_ist() in row.why, "why carries the IST date"
    assert row.source == f"Shivam {fd.today_ist()} front desk"
    assert row.section == "Data" and row.priority == "P1"
    assert row.accept == "Shivam"
    assert "s10 snapshot" in row.title.lower()


def test_image_copied_onto_ticket(root):
    _board(root)
    src = root / "incoming.png"
    src.parent.mkdir(parents=True, exist_ok=True)
    payload = b"\x89PNG front desk test bytes"
    src.write_bytes(payload)
    ticket_id = fd.file_ticket(text=TEXT, images=[str(src)], root=root)
    copied = root / "tasks" / "ticket_files" / ticket_id / "incoming.png"
    assert copied.read_bytes() == payload
    assert _load(root)[ticket_id].links == [f"tasks/ticket_files/{ticket_id}/incoming.png"]


def test_missing_image_files_nothing(root):
    _board(root)
    with pytest.raises(fd.FrontDeskError, match="image not found"):
        fd.file_ticket(text=TEXT, images=[str(root / "nope.png")], root=root)
    assert _load(root) == {}


def test_near_duplicate_refused_unless_forced(root):
    _board(root, {"Data": [_row(title="fix login timeout bug")]})
    with pytest.raises(fd.DuplicateTicket) as caught:
        fd.file_ticket(text="the login page keeps timing out for me",
                       title="fix login timeout bug now", root=root)
    assert caught.value.candidate_id == "T-001"
    assert caught.value.score >= fd.DUPLICATE_THRESHOLD
    assert [row.title for row in _load(root).values()] == ["fix login timeout bug"], \
        "a refused duplicate files nothing"
    forced = fd.file_ticket(text="the login page keeps timing out for me",
                            title="fix login timeout bug now", force=True, root=root)
    assert forced == "T-002"


def test_cli_refuses_duplicate_with_candidate(root, capsys):
    _board(root, {"Data": [_row(title="fix login timeout bug")]})
    code = fd.main(["--root", str(root), "ticket", "--text",
                    "the login page keeps timing out for me",
                    "--title", "fix login timeout bug now"])
    assert code == 1
    err = capsys.readouterr().err
    assert "T-001" in err and "fix login timeout bug" in err


def test_standing_answer_goes_to_proposed_only(root):
    _board(root)
    path = fd.record_answer(question="which benchmark for drawdown?",
                             text="always measure drawdown against Midcap 150",
                             kind="standing", root=root)
    assert path == root / "docs" / "rulings" / "proposed_rules.jsonl"
    records = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    assert records[-1]["status"] == "proposed"
    assert records[-1]["text"] == "always measure drawdown against Midcap 150"
    assert records[-1]["date"] == fd.today_ist()
    assert not (root / "docs" / "rulings" / "rules.jsonl").exists(), \
        "standing answers never write the live rules file"
    assert not (root / "tasks" / "decisions" / "answers.jsonl").exists()


def test_one_off_answer_and_search_finds_both(root):
    _board(root)
    fd.record_answer(question="what is the snapshot date?",
                     text="the current snapshot is truth_2026-12-12",
                     kind="one_off", asked_by="thread:quota", root=root)
    fd.record_answer(question="which benchmark for drawdown?",
                     text="measure snapshot drawdown against Midcap 150",
                     kind="standing", root=root)
    answers = root / "tasks" / "decisions" / "answers.jsonl"
    rows = [json.loads(line) for line in answers.read_text(encoding="utf-8").splitlines()]
    assert rows[-1]["kind"] == "one_off" and rows[-1]["asked_by"] == "thread:quota"

    hits = fd.search_answers(query="snapshot drawdown benchmark", root=root)
    sources = {hit["source"] for hit in hits}
    assert sources == {"answers", "proposed_rules"}, hits
    standing = next(hit for hit in hits if hit["source"] == "proposed_rules")
    assert standing["status"] == "proposed"
    assert fd.search_answers(query="zzqqxx nonexistent", root=root) == []
