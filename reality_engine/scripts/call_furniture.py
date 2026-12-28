"""Page headers and footers in conference calls (docs/CALLS_READER.md).

Rule, by repetition and position only, no list of names: a row is page furniture when the same
words (page counters ignored, other figures not) stand at the same height on more than half of the
document's pages (at least 3) AND every row between it and the top (or bottom) edge of its page is
furniture too. A question, a sentence without a figure, a `Moderator: ...` style line, a line over 200 characters and a label
the caller knows to be a speaker's are never furniture. A repeated row that does not meet this is kept.

Build: `call_turns.parse_document` marks these rows as page_header_footer, so they stay stored as
leftovers. Stored calls: `plan` (read only), `apply`, `undo`. A stored turn is cut only where the
rows printed before and after the furniture prove where it stands; otherwise it is flagged and kept.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import defaultdict

Y_TOL = 4.0
_PAGE_WORD = r"(?:page|p\s+a\s+g\s+e)"
_PAGE_MARK = re.compile(rf"(?i)^(?:{_PAGE_WORD}\s*[-–—‐|]?\s*\d+(?:\s*(?:of|[|/])\s*\d+)?|"
                        rf"\d{{1,3}}\s*[|/]\s*{_PAGE_WORD}|\d{{1,3}}|[-–—]\s*\d+\s*[-–—])$")
# A speaker label says who spoke: never furniture, however it repeats.
_ROLE = re.compile(r"(?i)^(?:(?:moderator|operator|host|coordinator|management|analyst|participant|speaker|"
                   r"answer|question|a|q)\s*:|(?:moderator|operator|answer|question)$)")
_COUNTER = re.compile(rf"(?i)\b{_PAGE_WORD}\s*[-–—‐|]?\s*\d+(?:\s*[-–—‐]?\s*(?:of|[|/])\s*\d+)?|"
                      rf"\b\d{{1,3}}\s*[|/]\s*{_PAGE_WORD}\b|\b\d+\s+of\s+\d+\b|"
                      r"[-–—‐|]\s*\d{1,3}\s*(?:[-–—‐|]|$)|^\d{1,3}\b|\b\d{1,3}$")


# A sentence without a figure was said by somebody; a company suffix is not a full stop.
_SENTENCE = re.compile(r"^(?!.*\b(?:Ltd|Limited|Inc)\.$)\D*[.!]$")


def _norm(s: str) -> str:
    return " ".join(str(s or "").split())


def _key(s: str) -> str:
    return _COUNTER.sub("#", _norm(s).lower())


def furniture_ids(lines: list[dict], keep=frozenset()) -> set[int]:
    """id() of the rows that are page furniture. Rows need pno, y0 and text; `keep` holds id()s never taken."""
    pages = defaultdict(list)
    seen = defaultdict(list)
    for r in lines:
        pages[r["pno"]].append(r)
        seen[_key(r["text"])].append((r["y0"], r["pno"]))
    need = max(3, len(pages) // 2 + 1)
    if len(pages) < 3:
        return set()

    def repeated(r):
        text = _norm(r["text"])
        if not text or id(r) in keep or len(text) > 200 or _ROLE.match(text) or text.endswith((":", "?")) or _SENTENCE.match(text):
            return False
        return len({p for y, p in seen[_key(text)] if abs(y - r["y0"]) <= Y_TOL}) >= need

    out: set[int] = set()
    for rows in pages.values():
        rows = sorted(rows, key=lambda r: r["y0"])
        for edge in (rows, rows[::-1]):
            for r in edge:
                if repeated(r):
                    out.add(id(r))
                elif not _PAGE_MARK.match(_norm(r["text"])):
                    break
    return out


def find_cuts(text: str, stream: list[tuple[str, bool, int]]) -> tuple[list[tuple[int, int, int]], list[str]]:
    """Where the furniture of `stream` (row text, is furniture, page) stands inside one turn's text.

    Returns (spans (start, end, page) to remove, furniture rows seen in the text but not proven)."""
    stream = [(_norm(t), f, p) for t, f, p in stream if _norm(t)]
    spans: list[tuple[int, int, int]] = []
    i = 0
    while i < len(stream):
        if not stream[i][1]:
            i += 1
            continue
        j = i
        while j < len(stream) and stream[j][1]:
            j += 1
        before = stream[i - 1][0][-20:] if i else None
        after = stream[j][0][:20] if j < len(stream) else None
        run = stream[i:j]
        for a in range(len(run)):
            for m in re.finditer(r"(?<!\S)" + re.escape(run[a][0]) + r"(?!\S)", text):
                s, e = m.start(), m.end()
                for row, _, _ in run[a + 1:]:
                    if text.startswith(" " + row, e) and text[e + 1 + len(row):e + 2 + len(row)] in ("", " "):
                        e += 1 + len(row)
                head, tail = text[:s].rstrip(), text[e:].lstrip()
                left = bool(before) and head.endswith(before)
                right = bool(after) and tail.startswith(after)
                if (left and (right or not tail)) or (right and (left or not head)):
                    if not any(s < y and x < e for x, y, _ in spans):
                        spans.append((s, e, run[a][2]))
        i = j
    spans.sort()
    # An unproven one: a long furniture row still standing in the text outside every cut.
    rest = text
    for s, e, _ in reversed(spans):
        rest = rest[:s] + " " + rest[e:]
    unproven = sorted({t for t, f, _ in stream if f and len(t) >= 12 and t in rest})
    return spans, unproven


def apply_cuts(text: str, spans) -> tuple[str, list[tuple[int, int]]]:
    """New text, and the (start, end) actually removed from the old text (one joining space included)."""
    gone = []
    for s, e, *_ in spans:
        if e < len(text) and text[e] == " ":
            e += 1
        elif s and text[s - 1] == " ":
            s -= 1
        gone.append((s, e))
    out = text
    for s, e in reversed(gone):
        out = out[:s] + out[e:]
    return out, gone


def shift(pos: int, gone) -> int:
    return pos - sum(min(pos, e) - s for s, e in gone if s < pos)


def plan_document(conn: sqlite3.Connection, doc_id: int, pages: list[list[dict]]) -> dict:
    """The changes for one stored call from its freshly extracted rows. Reads only."""
    lines = [r for pg in pages for r in pg]
    furn = furniture_ids(lines)
    out = {"doc_id": doc_id, "turns": [], "flagged": []}
    if not furn:
        return out
    turns = conn.execute("SELECT turn_id, turn_no, page_start, page_end, text, struck_json FROM turns "
                         "WHERE doc_id=? ORDER BY turn_no", (doc_id,)).fetchall()
    for turn_id, turn_no, first, last, text, struck in turns:
        stream = [(r["text"], id(r) in furn, r["pno"]) for r in lines if first - 1 <= r["pno"] <= last + 1]
        spans, unproven = find_cuts(text or "", stream)
        new, gone = apply_cuts(text or "", spans)
        if unproven or (spans and not new.strip()):
            out["flagged"].append({"turn_no": turn_no, "rows": unproven or ["turn is only furniture"]})
        if not spans or not new.strip():
            continue
        marks = [dict(x, start=shift(x["start"], gone), end=shift(x["end"], gone))
                 for x in json.loads(struck or "[]")]
        statements = [{"stmt_id": sid, "old": [a, b], "new": [shift(a, gone), shift(b, gone)]}
                      for sid, a, b in conn.execute(
                          "SELECT stmt_id, offset_start, offset_end FROM statements WHERE doc_id=? AND turn_no=?",
                          (doc_id, turn_no))]
        out["turns"].append({
            "turn_id": turn_id, "turn_no": turn_no, "page_start": first, "page_end": last,
            "old": text, "new": new, "old_struck": struck, "new_struck": json.dumps(marks, ensure_ascii=False),
            "removed": [{"at": s, "text": text[s:e], "page": span[2]} for (s, e), span in zip(gone, spans)],
            "statements": [s for s in statements if s["old"] != s["new"]],
        })
    return out


def _write(conn: sqlite3.Connection, doc_id: int, turn: dict, forward: bool) -> None:
    src, dst = ("old", "new") if forward else ("new", "old")
    row = conn.execute("SELECT text, speaker FROM turns WHERE turn_id=? AND doc_id=?",
                       (turn["turn_id"], doc_id)).fetchone()
    if not row or row[0] != turn[src]:
        raise ValueError(f"doc {doc_id} turn {turn['turn_no']}: stored text is not the planned text")
    speaker = row[1]
    conn.execute("INSERT INTO turns_fts(turns_fts, rowid, text, speaker) VALUES('delete',?,?,?)",
                 (turn["turn_id"], turn[src], speaker))
    conn.execute("UPDATE turns SET text=?, struck_json=? WHERE turn_id=?",
                 (turn[dst], turn[dst + "_struck"], turn["turn_id"]))
    conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)", (turn["turn_id"], turn[dst], speaker))
    for s in turn["statements"]:
        a, b = s[src]
        x, y = s[dst]
        if a < b:
            conn.execute("INSERT INTO statements_fts(statements_fts, rowid, sentence) VALUES('delete',?,?)",
                         (s["stmt_id"], turn[src][a:b]))
        # A statement that was nothing but furniture stays with an empty position, so undo restores it.
        conn.execute("UPDATE statements SET offset_start=?, offset_end=? WHERE stmt_id=?", (x, y, s["stmt_id"]))
        if x < y:
            conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(?,?)", (s["stmt_id"], turn[dst][x:y]))


def note_applied(conn: sqlite3.Connection, kind: str, plan_id: str, doc_ids, forward: bool) -> None:
    """Which repair plans stand on which documents, in the order applied (also used by call_unsplit)."""
    conn.execute("CREATE TABLE IF NOT EXISTS applied_plans(seq INTEGER PRIMARY KEY AUTOINCREMENT,"
                 " kind TEXT, plan_id TEXT, doc_id INTEGER)")
    if forward:
        conn.executemany("INSERT INTO applied_plans(kind, plan_id, doc_id) VALUES(?,?,?)",
                         [(kind, plan_id, d) for d in doc_ids])
    else:
        conn.executemany("DELETE FROM applied_plans WHERE kind=? AND plan_id=? AND doc_id=?",
                         [(kind, plan_id, d) for d in doc_ids])


def _split_stands(conn: sqlite3.Connection, plan_id: str, doc_id: int) -> bool:
    """A speaker-label repair applied after this header repair (or after one older than the table)."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='applied_plans'").fetchone():
        return False
    return bool(conn.execute(
        "SELECT 1 FROM applied_plans WHERE kind='unsplit' AND doc_id=? AND seq > coalesce((SELECT max(seq)"
        " FROM applied_plans WHERE kind='furniture' AND plan_id=? AND doc_id=?), 0)",
        (doc_id, plan_id, doc_id)).fetchone())


def run_plan(db_path: str, plan: dict, forward: bool = True) -> int:
    """Apply (or undo) a plan in one transaction. Removed words are also recorded in furniture_cuts."""
    conn = sqlite3.connect(db_path)  # ssd-ok: one transaction over the planned turns only
    n = 0
    try:
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS furniture_cuts(plan_id TEXT, doc_id INTEGER, turn_no INTEGER,"
                         " at INTEGER, page INTEGER, removed TEXT)")
            for doc in plan["docs"]:
                if not forward and doc["turns"] and _split_stands(conn, plan["plan_id"], doc["doc_id"]):
                    raise ValueError(f"doc {doc['doc_id']}: undo the speaker-label repair (call_unsplit) first")
                for turn in doc["turns"]:
                    _write(conn, doc["doc_id"], turn, forward)
                    n += 1
                    if forward:
                        conn.executemany("INSERT INTO furniture_cuts VALUES(?,?,?,?,?,?)",
                                         [(plan["plan_id"], doc["doc_id"], turn["turn_no"], r["at"], r["page"],
                                           r["text"]) for r in turn["removed"]])
            note_applied(conn, "furniture", plan["plan_id"], [d["doc_id"] for d in plan["docs"] if d["turns"]], forward)
            if not forward:
                conn.execute("DELETE FROM furniture_cuts WHERE plan_id=?", (plan["plan_id"],))
    finally:
        conn.close()
    return n


def make_plan(db_path: str, doc_ids=None, extract=None) -> dict:
    """Plan the repair of stored calls. The store is opened read only."""
    if extract is None:
        from reality_engine.scripts.call_turns import extract_lines as extract
    conn = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
    try:
        docs, failed = [], []
        ids = doc_ids or [r[0] for r in conn.execute("SELECT doc_id FROM documents ORDER BY doc_id")]
        for doc_id in ids:
            path = conn.execute("SELECT source_path FROM documents WHERE doc_id=?", (doc_id,)).fetchone()[0]
            try:
                doc = plan_document(conn, doc_id, extract(path))
            except (OSError, RuntimeError, ValueError) as exc:
                failed.append({"doc_id": doc_id, "error": f"{type(exc).__name__}: {exc}"})
                continue
            if doc["turns"] or doc["flagged"]:
                docs.append(doc)
    finally:
        conn.close()
    digest = hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()[:16]
    return {"plan_id": digest, "docs": docs, "failed": failed}


def summary(plan: dict) -> dict:
    turns = [t for d in plan["docs"] for t in d["turns"]]
    return {"plan_id": plan["plan_id"], "docs_changed": sum(bool(d["turns"]) for d in plan["docs"]),
            "turns_changed": len(turns),
            "chars_removed": sum(len(t["old"]) - len(t["new"]) for t in turns),
            "turns_flagged": sum(len(d["flagged"]) for d in plan["docs"]), "failed": len(plan["failed"])}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Page headers and footers inside stored call turns.")
    ap.add_argument("cmd", choices=("plan", "apply", "undo"))
    ap.add_argument("--db", required=True)
    ap.add_argument("--plan", required=True, help="plan file (written by plan, read by apply and undo)")
    ap.add_argument("--docs", help="comma-separated doc_id list; default all")
    a = ap.parse_args(argv)
    if a.cmd == "plan":
        plan = make_plan(a.db, [int(x) for x in a.docs.split(",")] if a.docs else None)
        with open(a.plan, "x", encoding="utf-8") as f:
            json.dump(plan, f, ensure_ascii=False)
        print(json.dumps(summary(plan)))
    else:
        with open(a.plan, encoding="utf-8") as f:
            plan = json.load(f)
        print(json.dumps({a.cmd: run_plan(a.db, plan, a.cmd == "apply"), "plan_id": plan["plan_id"]}))


if __name__ == "__main__":
    main()
