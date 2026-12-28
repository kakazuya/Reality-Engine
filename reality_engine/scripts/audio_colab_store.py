"""The search store for audio text: its own folder and database, never a source of facts (T-263).

  python -m reality_engine.scripts.audio_colab_store DIR/turns [--db PATH]

Same tables as the call transcript store, so `call_ask` can search it. Who spoke and in what
role is not stored: speakers are "unsure" numbers. The store is recognised by its folder,
its name and a table of its own, so nothing depends on a flag inside a row.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from reality_engine.scripts import call_turns as ct
from reality_engine.scripts.audio_colab_check import AUDIO_FOLDER, AUDIO_SUFFIX, AUDIO_TABLE, flaw, read_json

DEFAULT = Path(__file__).resolve().parents[1] / "data" / AUDIO_FOLDER / f"calls_audio{AUDIO_SUFFIX}"


def add(conn, doc: dict) -> None:
    if reason := flaw(doc):
        raise ValueError(reason)
    turns = [(n, str(t["text"])) for n, t in enumerate(doc["turns"], 1)]
    chars = sum(len(t[1]) for t in turns)
    known = doc.get("call_date") not in (None, "", "unknown")
    printed = None if known else f"unknown: {doc.get('call_date_note') or 'the source gave no date'}"
    cur = conn.execute(
        "INSERT INTO documents(doc_hash, source_path, symbol, company_printed, call_date_iso, call_date_printed, status, n_turns,"
        " n_unknown_role, n_statements, total_chars, turn_chars, leftover_chars, call_format, n_leftovers)"
        " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (doc["sha256"], f"audio:{doc['id']}", doc.get("isin"), doc.get("company") or doc.get("isin"),
         doc["call_date"] if known else None, printed, "ok", len(turns), len(turns), 0, chars, chars, 0, "call", 0))
    for number, text in turns:
        row = conn.execute(
            "INSERT INTO turns(doc_id, turn_no, speaker, role, speaker_sure, speaker_reason, printed_label, kind,"
            " page_start, page_end, text, struck_json) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (cur.lastrowid, number, "unsure", "unknown", 0, "heard from audio", "", "audio", None, None,
             text, "[]"))
        conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)", (row.lastrowid, text, "unsure"))


def build(folder: Path, db: Path = DEFAULT) -> tuple[int, list[str]]:
    """A fresh store from every readable call in `folder`; returns calls stored and files refused."""
    db.parent.mkdir(parents=True, exist_ok=True)
    temp = db.with_name("building" + AUDIO_SUFFIX)
    temp.unlink(missing_ok=True)
    conn = ct.connect_build(str(temp))
    for statement in [*ct.SCHEMA, f"CREATE TABLE {AUDIO_TABLE}(note TEXT)"]:
        conn.execute(statement)
    conn.execute(f"INSERT INTO {AUDIO_TABLE} VALUES('audio text: search only')")
    conn.commit()
    done, bad = 0, []
    for path in sorted(folder.glob("*.json")):
        doc = read_json(path)
        try:
            conn.execute("BEGIN")
            add(conn, doc)
            conn.execute("COMMIT")
            done += 1
        except Exception as err:
            conn.execute("ROLLBACK")
            bad.append(f"{path.name} ({type(err).__name__})")
    for statement in ct.INDEXES:
        conn.execute(statement)
    conn.commit()
    conn.close()
    temp.replace(db)
    return done, bad


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("turns", type=Path)
    parser.add_argument("--db", type=Path, default=DEFAULT)
    args = parser.parse_args()
    if not args.db.name.endswith(AUDIO_SUFFIX):
        raise SystemExit(f"an audio store's name ends in {AUDIO_SUFFIX}")
    done, bad = build(args.turns, args.db)
    print(json.dumps({"stored": done, "refused": bad, "db": str(args.db)}))
    if bad:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
