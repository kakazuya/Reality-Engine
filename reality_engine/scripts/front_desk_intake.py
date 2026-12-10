"""Front desk intake (T-319): file Shivam's asks as tickets, store his answers.

One cheap-model thread is the front desk. Shivam drops thoughts, questions
and images there at any time; this script is the only write path it uses, so
nothing is lost across threads:

* ``ticket`` files a ticket through ``task_board add`` with Shivam's words
  verbatim in ``why`` (dated, IST) and ``from: Shivam <date> front desk``.
  Images are copied to ``tasks/ticket_files/T-<id>/`` and linked on the row.
  A near-duplicate title (token overlap >= 0.6 against ``tasks/TASKS.md``)
  is printed and refused unless ``--force`` is given.
* ``answer`` stores Shivam's answer to a question. One-off answers go to
  ``tasks/decisions/answers.jsonl``. Standing (rule-shaped) answers go to
  ``docs/rulings/proposed_rules.jsonl`` with status ``proposed`` -- never to
  ``docs/rulings/rules.jsonl``, which needs Neon curation and Shivam's
  confirmation first.
* ``search`` checks the stored answers (and ``rules.jsonl`` when present)
  before a thread asks Shivam the same question again.

Usage: ``python -m reality_engine.scripts.front_desk_intake <command> ...``
See ``docs/FRONT_DESK.md``.
"""
from __future__ import annotations

import argparse
import datetime
import json
import re
import shutil
import sys
from pathlib import Path

from reality_engine.scripts import task_board

ROOT = Path(__file__).resolve().parents[2]

ANSWERS_RELATIVE = Path("tasks") / "decisions" / "answers.jsonl"
PROPOSED_RELATIVE = Path("docs") / "rulings" / "proposed_rules.jsonl"
RULES_RELATIVE = Path("docs") / "rulings" / "rules.jsonl"
TICKET_FILES_RELATIVE = Path("tasks") / "ticket_files"

DEFAULT_SECTION = "Workspace"
DEFAULT_PRIORITY = "P2"
DEFAULT_ACCEPT = "Shivam"
DEFAULT_CLOSE_WHEN = "Shivam reviews the ticket and marks it done or dropped"
DUPLICATE_THRESHOLD = 0.6

_TOKEN = re.compile(r"[a-z0-9]+")
_RULE_LIKE = re.compile(r"\b(always|never|every worker must)\b", re.I)


class FrontDeskError(Exception):
    """An intake refusal the desk thread can show Shivam as-is."""


class DuplicateTicket(FrontDeskError):
    """The title is a near-duplicate of an open ticket (use --force to file anyway)."""

    def __init__(self, candidate_id: str, candidate_title: str, score: float):
        super().__init__(
            f"near-duplicate of {candidate_id} ({candidate_title!r}, overlap {score:.2f}); "
            "refusing to file (pass --force to file anyway)")
        self.candidate_id = candidate_id
        self.candidate_title = candidate_title
        self.score = score


def today_ist() -> str:
    """Today's date in Asia/Kolkata as YYYY-MM-DD (IST has no DST)."""
    try:
        from zoneinfo import ZoneInfo

        return datetime.datetime.now(ZoneInfo("Asia/Kolkata")).date().isoformat()
    except Exception:  # no tzdata on this host: IST is a fixed UTC+05:30
        ist = datetime.timezone(datetime.timedelta(hours=5, minutes=30))
        return datetime.datetime.now(ist).date().isoformat()


def _path(root, relative) -> Path:
    return (Path(root) / relative) if root is not None else ROOT / relative


def tokens(text: str) -> set[str]:
    return set(_TOKEN.findall((text or "").lower()))


def overlap(a: set[str], b: set[str]) -> float:
    """Overlap coefficient: shared tokens over the smaller token set."""
    if not a or not b:
        return 0.0
    return len(a & b) / min(len(a), len(b))


def clean_one_line(text: str) -> str:
    """Collapse to one line and drop pipes (task_board row fields forbid both)."""
    return " ".join((text or "").replace("|", "/").split())


def default_title(text: str) -> str:
    title = clean_one_line(text)
    if len(title) > 70:
        cut = title.rfind(" ", 0, 71)
        title = title[:cut] if cut > 20 else title[:70]
    title = _RULE_LIKE.sub("", title).strip(" ,")
    title = clean_one_line(title)
    return title[:1].upper() + title[1:] if title else "Shivam front desk ask"


def existing_titles(root=None) -> list[tuple[str, str]]:
    """(id, title) pairs from tasks/TASKS.md, topped up from tickets.jsonl."""
    found: dict[str, str] = {}
    tasks_md = _path(root, task_board.LIVE_RELATIVE)
    if tasks_md.exists():
        for line in tasks_md.read_text(encoding="utf-8", errors="replace").splitlines():
            if not line.startswith("- T-"):
                continue
            parts = [p.strip() for p in line[2:].split(" | ")]
            if len(parts) >= 4 and task_board.ROW_ID.match(parts[0]):
                found[parts[0]] = parts[3]
    jsonl = _path(root, task_board.JSONL_RELATIVE)
    if jsonl.exists():
        for line in jsonl.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            row_id, title = obj.get("id", ""), obj.get("title", "")
            if row_id and title:
                found[row_id] = title
    return sorted(found.items())


def find_duplicate(title: str, root=None) -> tuple[str, str, float] | None:
    """Best near-duplicate (id, title, score) for title, or None below threshold."""
    wanted = tokens(title)
    best: tuple[str, str, float] | None = None
    for row_id, candidate in existing_titles(root):
        score = overlap(wanted, tokens(candidate))
        if score >= DUPLICATE_THRESHOLD and (best is None or score > best[2]):
            best = (row_id, candidate, score)
    return best


def _validate_images(images) -> list[Path]:
    paths = [Path(p) for p in (images or [])]
    for path in paths:
        if not path.is_file():
            raise FrontDeskError(f"image not found: {path}")
    return paths


def _copy_images(root, ticket_id: str, images: list[Path]) -> list[str]:
    dest_dir = _path(root, TICKET_FILES_RELATIVE) / ticket_id
    dest_dir.mkdir(parents=True, exist_ok=True)
    links: list[str] = []
    taken: set[str] = set()
    for src in images:
        name = src.name
        stem, suffix = src.stem, src.suffix
        counter = 1
        while name in taken:
            counter += 1
            name = f"{stem}-{counter}{suffix}"
        taken.add(name)
        shutil.copy2(src, dest_dir / name)
        links.append((TICKET_FILES_RELATIVE / ticket_id / name).as_posix())
    return links


def _attach_links(root, ticket_id: str, links: list[str]) -> None:
    with task_board.file_lock(root):
        rows = task_board._load_all(root)
        for row in rows:
            if row.id == ticket_id:
                row.links = links
                break
        task_board._save_all(root, rows)


def file_ticket(*, text: str, title: str | None = None, section: str = DEFAULT_SECTION,
                priority: str = DEFAULT_PRIORITY, accept: str | None = None,
                close_when: str | None = None, images=(), force: bool = False,
                root=None) -> str:
    """File one front-desk ticket; returns the new ticket id (T-<n>)."""
    if not (text or "").strip():
        raise FrontDeskError("ticket text must not be empty: pass Shivam's words verbatim")
    title = clean_one_line(title) if title else default_title(text)
    if not title:
        raise FrontDeskError("ticket title must not be empty")
    image_paths = _validate_images(images)
    if not force:
        duplicate = find_duplicate(title, root=root)
        if duplicate:
            raise DuplicateTicket(*duplicate)
    today = today_ist()
    why = f"Shivam, {today} IST: {text.strip()}"
    try:
        ticket_id = task_board.add(
            section=section, title=title, accept=accept or DEFAULT_ACCEPT,
            why=why, close_when=clean_one_line(close_when or DEFAULT_CLOSE_WHEN),
            source=f"Shivam {today} front desk", priority=priority, root=root)
    except task_board.BoardError as exc:
        raise FrontDeskError(str(exc)) from exc
    if image_paths:
        links = _copy_images(root, ticket_id, image_paths)
        _attach_links(root, ticket_id, links)
    return ticket_id


def _append_jsonl(root, relative: Path, record: dict) -> Path:
    path = _path(root, relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path


def record_answer(*, question: str, text: str, kind: str, asked_by: str = "",
                  root=None) -> Path:
    """Store Shivam's answer; returns the file written.

    ``one_off`` -> tasks/decisions/answers.jsonl. ``standing`` ->
    docs/rulings/proposed_rules.jsonl with status "proposed"; the live
    rules file is never written here.
    """
    if not (question or "").strip():
        raise FrontDeskError("answer question must not be empty")
    if not (text or "").strip():
        raise FrontDeskError("answer text must not be empty: pass Shivam's words verbatim")
    if kind not in ("one_off", "standing"):
        raise FrontDeskError(f"kind must be one_off or standing, not {kind!r}")
    record = {"date": today_ist(), "question": question.strip(), "text": text,
              "kind": kind, "asked_by": (asked_by or "").strip()}
    if kind == "standing":
        record["status"] = "proposed"
        return _append_jsonl(root, PROPOSED_RELATIVE, record)
    return _append_jsonl(root, ANSWERS_RELATIVE, record)


def _read_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    records = []
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        if isinstance(obj, dict):
            records.append(obj)
    return records


def _record_text(obj: dict) -> str:
    for key in ("text", "rule", "answer"):
        if obj.get(key):
            return str(obj[key])
    return ""


def _record_question(obj: dict) -> str:
    for key in ("question", "title"):
        if obj.get(key):
            return str(obj[key])
    return ""


def search_answers(*, query: str, root=None) -> list[dict]:
    """Stored answers matching query tokens, best first (then newest file order)."""
    wanted = tokens(query)
    if not wanted:
        raise FrontDeskError("search text must not be empty")
    sources = ((ANSWERS_RELATIVE, "answers"), (PROPOSED_RELATIVE, "proposed_rules"),
               (RULES_RELATIVE, "rules"))
    hits: list[dict] = []
    for relative, source in sources:
        for obj in _read_jsonl(_path(root, relative)):
            haystack = tokens(f"{_record_question(obj)} {_record_text(obj)}")
            score = len(wanted & haystack) / len(wanted)
            if score > 0:
                hits.append({
                    "source": source, "date": str(obj.get("date", "")),
                    "question": _record_question(obj), "text": _record_text(obj),
                    "kind": str(obj.get("kind", "")), "status": str(obj.get("status", "")),
                    "asked_by": str(obj.get("asked_by", "")), "score": round(score, 3)})
    hits.sort(key=lambda hit: -hit["score"])  # stable: file order breaks ties
    return hits


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m reality_engine.scripts.front_desk_intake")
    parser.add_argument("--root", default=None,
                        help="checkout root to write into (default: this repo; tests pass a temp copy)")
    commands = parser.add_subparsers(dest="command", required=True)

    ticket = commands.add_parser("ticket", help="file a ticket from Shivam's words")
    ticket.add_argument("--text", required=True, help="Shivam's words, verbatim")
    ticket.add_argument("--image", action="append", default=[], metavar="PATH",
                        help="image to copy onto the ticket (repeatable)")
    ticket.add_argument("--section", default=DEFAULT_SECTION, choices=task_board.SECTIONS)
    ticket.add_argument("--priority", default=DEFAULT_PRIORITY, choices=task_board.PRIORITIES)
    ticket.add_argument("--title", default=None, help="plain title (default: from the text)")
    ticket.add_argument("--accept", default=None, help="accept command, or Shivam (default)")
    ticket.add_argument("--close-when", dest="close_when", default=None)
    ticket.add_argument("--force", action="store_true",
                        help="file even when a near-duplicate title exists")

    answer = commands.add_parser("answer", help="store Shivam's answer to a question")
    answer.add_argument("--question", required=True)
    answer.add_argument("--text", required=True, help="Shivam's answer, verbatim")
    answer.add_argument("--kind", required=True, choices=("one_off", "standing"))
    answer.add_argument("--asked-by", dest="asked_by", default="")

    search = commands.add_parser("search", help="check stored answers before asking again")
    search.add_argument("--text", required=True)
    return parser


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "ticket":
            ticket_id = file_ticket(
                text=args.text, title=args.title, section=args.section,
                priority=args.priority, accept=args.accept, close_when=args.close_when,
                images=args.image, force=args.force, root=args.root)
            print(ticket_id)
        elif args.command == "answer":
            path = record_answer(question=args.question, text=args.text, kind=args.kind,
                                 asked_by=args.asked_by, root=args.root)
            print(f"stored in {path}")
        elif args.command == "search":
            hits = search_answers(query=args.text, root=args.root)
            if not hits:
                print("no stored answer matches")
            for hit in hits:
                question = " ".join(hit["question"].split())
                text = " ".join(hit["text"].split())
                print(f"{hit['source']} {hit['date']} score={hit['score']:.2f} "
                      f"{question} :: {text}")
    except DuplicateTicket as exc:
        print(f"front desk: duplicate candidate {exc.candidate_id} "
              f"{exc.candidate_title!r} (overlap {exc.score:.2f}); refusing --force to file anyway",
              file=sys.stderr)
        return 1
    except FrontDeskError as exc:
        print(f"front desk: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
