import datetime as dt
import json

from reality_engine.scripts.stale_sweep import doc_proposals, render, ticket_proposals

TODAY = dt.date(2026, 12, 10)


def _row(ticket, status, title, close_when="manual check", opened="2026-11-01", last="2026-11-02"):
    return {"id": ticket, "status": status, "priority": "P2", "title": title,
            "accept": "python reality_engine/scripts/doc_gate.py --sweep", "source": "test",
            "opened": opened, "tail": "", "section": "Workspace", "why": "x" * 40,
            "close_when": close_when, "owner": "", "links": [],
            "history": [{"when": last, "who": "test", "from": "", "to": status, "reason": "t"}]}


def _board(root, rows):
    (root / "tasks").mkdir(parents=True, exist_ok=True)
    (root / "tasks" / "tickets.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")


def test_ticket_proposals_flag_stale_and_close_when_holds(tmp_path):
    _board(tmp_path, [
        _row("T-001", "OPEN", "stale one"),
        _row("T-002", "DONE", "finished one", last="2026-12-01"),
        _row("T-003", "OPEN", "recent", opened="2026-12-09", last="2026-12-09"),
        _row("T-004", "OPEN", "waited on T-002", close_when="closes when T-002 lands",
             opened="2026-12-09", last="2026-12-09"),
    ])
    proposals = ticket_proposals(tmp_path, TODAY, ticket_last={"T-003": TODAY, "T-004": TODAY})
    by_ticket = {p["ticket"]: p["reason"] for p in proposals}
    assert "T-001" in by_ticket and "no commit naming T-001" in by_ticket["T-001"]
    assert "T-004" in by_ticket and "T-002" in by_ticket["T-004"]
    assert "T-003" not in by_ticket


def test_doc_proposals_flag_only_stale_unreferenced(tmp_path):
    _board(tmp_path, [_row("T-001", "OPEN", "one")])
    (tmp_path / "tasks" / "STATE.md").write_text("see plan_ref.md", encoding="utf-8")
    (tmp_path / "tasks" / "OBJECTIVE.md").write_text("", encoding="utf-8")
    (tmp_path / "tasks" / "plan_old.md").write_text("old plan", encoding="utf-8")
    (tmp_path / "tasks" / "plan_ref.md").write_text("referenced plan", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "design_new.md").write_text("new design", encoding="utf-8")
    touched = {"tasks/plan_old.md": dt.date(2026, 10, 1),
               "tasks/plan_ref.md": dt.date(2026, 10, 1),
               "docs/design_new.md": dt.date(2026, 12, 9)}
    proposals = doc_proposals(tmp_path, TODAY, last_touch=touched)
    assert [p["path"] for p in proposals] == ["tasks/plan_old.md"]


def test_render_counts_each_list(tmp_path):
    text = render(TODAY, [{"ticket": "T-001", "title": "x", "reason": "r"}], [], ["a.md:1: hit"])
    assert "Tickets proposed close/moot: 1" in text
    assert "Docs proposed for `tasks/archive/`: 0" in text
    assert "Live docs stating retired wording as current: 1" in text
    assert "PROPOSALS ONLY" in text
