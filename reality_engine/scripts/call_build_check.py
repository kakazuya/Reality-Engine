"""Blocking build check for calls_v5.

A build fails (nonzero exit) if:
  (0) any call that is status='ok' in the live store or v2 is refused/missing in
      the new store, or has fewer than 60% of its former turn text (by doc_hash);
  (a) any stored printed_label carries a spoken remainder (it must be only the
      printed speaker name and optional printed designation/company);
  (b) any word of the page body (repeated running headers/footers and bare
      page numbers excluded) is absent from turns, leftovers, and labels that
      are only name + designation.  Label words count as accounted ONLY when
      the label passes the name/designation check; a label with speech does not
      cover its words.
"""
from __future__ import annotations
import argparse, collections, json, os, re, sqlite3, sys
from pathlib import Path

ROOT = Path("C:/RE/calls_full")
LIVE_DB = ROOT / "calls.sqlite"
V2_DB = ROOT / "calls_v2.sqlite"
DEFAULT_NEW = ROOT / "calls_v5.sqlite"
THRESHOLD = 0.60

WORD_RE = re.compile(r"[a-z0-9]+")


def _words(text) -> list[str]:
    return WORD_RE.findall((text or "").lower())


_SENT_ABBREV_RE = re.compile(
    r"(?i)\b(mr|ms|mrs|dr|shri|smt|sri|prof|ca|capt|cmde|col|lt|gen|maj|sgt|flt|insp|sub|surg|brig|adm|"
    r"rev|hon|retd|dy|jt|sr|jr|asst|addl|gm|dgm|agm|vp|svp|evp|avp|md|ceo|cfo|coo|cto|ed|ir|pr|"
    r"ch|mohd|mrs|kr|regd|reg|corp|off|rd|blvd|sec|pvt|ltd|co|inc|corp|llp|no|st|rs|vs|etc)\.(?=\s|$)")
_DASH_GLUE = set("and or of the for in on at to by a an from with de du da van von pvt ltd limited private inc incorporated llp co company &".split())
_ROLE_WORDS = {"moderator", "moderators", "operator", "host", "coordinator", "management", "analyst",
               "analysts", "investor", "investors", "participant", "participants", "speaker", "speakers",
               "admin", "administrator", "representative", "relations", "ir", "questioner", "caller",
               "audience", "company", "team", "senior", "q", "a", "r"}
_PRONOUN_WORDS = {"i", "im", "i'm", "i've", "i'll", "i'd", "we", "we're", "we've", "you", "you're",
                  "myself", "himself", "herself", "ourselves", "themselves", "yourself"}


def _sent_period(text: str) -> bool:
    tmp = _SENT_ABBREV_RE.sub(lambda m: m.group(1), text)
    tmp = re.sub(r"\.(?=\s+[A-Z]\.)", "", tmp)
    tmp = re.sub(r"(?<=\b[A-Z])\.", "", tmp)
    # periods in short tokens (initials/abbreviations, OCR names) are not sentence ends
    tmp = re.sub(r"\b[A-Za-z]{1,5}\.", "", tmp)
    tmp = re.sub(r"\.{2,}", "", tmp)
    return bool(re.search(r"\.\s+[A-Za-z]{3,}", tmp))


def _label_head_ok(_ct, head: str, plain_ok) -> bool:
    h = head.strip(" ,.;:–—-")
    if not h:
        return False
    if h.lower() in _ROLE_WORDS or h.lower() in _ct.LABEL_WORDS or h.lower() in _ct.MODERATOR_WORDS:
        return True
    if re.fullmatch(r"[qar]", h.lower()):
        return True
    toks = h.split()
    first = toks[0].lower().strip(".,;:–—-")
    if first in _PRONOUN_WORDS:
        return False
    if _ct._label_name(h):
        return True
    if not (1 <= len(toks) <= 6):
        return False
    for t in toks:
        tt = t.strip(".,;:–—-")
        if not tt or not re.fullmatch(r"[A-Za-z][A-Za-z.'’\-]*", tt):
            return False
        low = tt.lower()
        if low in _PRONOUN_WORDS:
            return False
        w = re.sub(r"[^A-Za-z]", "", low)
        if tt[0].islower() and (w in _ct.NON_NAME_STOP or w in _ct.FUNC_WORDS) \
                and w not in _DASH_GLUE and w not in _ct.DESIGNATION_WORDS and w not in _ct.ORG_WORDS:
            return False
    return True


def _tail_label_ok(_ct, tail: str) -> bool:
    t = tail.strip(" ,;:–—-")
    if not t:
        return True
    low = t.lower().strip(".")
    if low in _ct.LABEL_WORDS or low in _ct.MODERATOR_WORDS or low in _ROLE_WORDS \
            or low in _ct.DESIGNATION_WORDS or low in _ct.ORG_WORDS:
        return True
    if _ct._tail_is_label_part(tail):
        return True
    toks = re.findall(r"[A-Za-z][A-Za-z.'’\-]*", t)
    if not toks:
        return False
    core_toks = []
    for w in toks:
        ww = _SENT_ABBREV_RE.sub(lambda m: m.group(1), w)
        core_toks.extend(re.findall(r"[A-Za-z][A-Za-z'’\-]*", ww))
    if not core_toks:
        return False
    if all(w[0].isupper() or w.lower().strip(".") in (_DASH_GLUE | _ct.DESIGNATION_WORDS | _ct.ORG_WORDS | _ROLE_WORDS)
           for w in core_toks):
        return True
    if all(w.lower().strip(".") in (_ct.DESIGNATION_WORDS | _ct.ORG_WORDS | _DASH_GLUE | _ROLE_WORDS)
           for w in core_toks):
        return True
    return False


def _plain_label_ok(_ct, core: str) -> bool:
    low = core.lower().strip(".")
    if low in _ROLE_WORDS or low in _ct.LABEL_WORDS or low in _ct.MODERATOR_WORDS:
        return True
    toks = core.split()
    if not toks or len(toks) > 12:
        return False
    first = toks[0].lower().strip(".,")
    if first in _PRONOUN_WORDS:
        return False
    if len(toks) == 1:
        return True
    if len(toks) <= 4:
        return True
    # multi-word plain labels: reject an obvious lowercase prose word unless it
    # is a connector/designation/org word or a short OCR fragment/name token
    for t in toks:
        if t[:1].islower() and not any(ch.isupper() for ch in t[1:]):
            w = re.sub(r"[^A-Za-z]", "", t).lower()
            if not w or len(w) <= 2:
                continue
            if w in _DASH_GLUE or w in _ct.DESIGNATION_WORDS or w in _ct.ORG_WORDS or w in _ROLE_WORDS:
                continue
            if w in _ct.NON_NAME_STOP or w in _ct.FUNC_WORDS or w in _PRONOUN_WORDS:
                return False
    return True


def label_name_designation(label) -> tuple[bool, list[str]]:
    """Return (ok, words). ok is True only when label text is a printed speaker
    name plus optional printed designation/company, with no spoken remainder
    after a separator. A label with speech returns [] so its words are not
    counted as accounted."""
    try:
        from reality_engine.scripts import call_turns as _ct
    except ImportError:  # run as a plain script
        import call_turns as _ct
    s = " ".join(str(label or "").split()).strip()
    if not s:
        return True, []
    body = re.sub(r"^[-–—•·]\s*", "", s).strip()
    body = re.sub(r"\s+\.", ".", body)
    body = re.sub(r"^\.\s*", "", body)
    if not body:
        return True, []
    tm = re.search(r"\s*\[\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:\s*[-–—]\s*\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?)?\]\s*:?\s*$", body)
    if tm:
        prefix = body[:tm.start()].strip()
        if prefix:
            ok, _ = label_name_designation(prefix)
            return (True, _words(s)) if ok else (False, [])
        return True, _words(s)
    if re.fullmatch(r"[\[(]\s*\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?(?:\s*[-–—]\s*\d{1,2}:\d{2}(?::\d{2})?(?:\.\d+)?)?\s*[\])]?:?", body) \
            or re.fullmatch(r"\d{1,2}:\d{2}(?::\d{2})?", body):
        return True, _words(s)
    core = body.rstrip(":;,. ").strip()
    if not core:
        return True, []
    if re.search(r"[?!]", body.rstrip(":")):
        return False, []
    # OCR often splits a name with a stray comma ("Nitin Awasth,i")
    core = re.sub(r"(?<=[A-Za-z]),(?=[A-Za-z])", " ", core)
    body = re.sub(r"(?<=[A-Za-z]),(?=[A-Za-z])", " ", body)
    ended_colon = body.rstrip().endswith(":")
    if not core.split():
        return True, []
    if len(core.split()) <= 2 and not re.search(r":\s+\S", core):
        return True, _words(s)
    if not ended_colon and len(core.split()) > 4 and _sent_period(core):
        return False, []
    # tight dash between a printed name and an uppercase designation
    # ("NAME-MD & CEO, COMPANY") is a separator only when its tail is a
    # designation/company; otherwise keep it as part of a hyphenated name
    tdm = re.search(r"(?<=[A-Z])[-–—](?=[A-Z])", body)
    if tdm:
        left_t = body[:tdm.start()].strip()
        tail_t = body[tdm.end():].strip()
        if _label_head_ok(_ct, left_t, _plain_label_ok) and _tail_label_ok(_ct, tail_t):
            return True, _words(s)
    # bracket label: Name (role/description) when no dash precedes the bracket
    bm = re.fullmatch(r"([^()]*?)\(([^()]*)\)\s*:?\s*\.?", core)
    if bm and not re.search(r"\s[-–—]\s", bm.group(1)):
        prefix = bm.group(1).strip()
        inside = bm.group(2).strip()
        if re.fullmatch(r"[A-Z][A-Z0-9.&]{1,9}", inside):
            return True, _words(s)
        if not (_label_head_ok(_ct, prefix, _plain_label_ok) or _plain_label_ok(_ct, prefix)):
            return False, []
        if re.search(r"[?!]", inside) or len(inside.split()) > 18:
            return False, []
        return True, _words(s)
    # dash label
    for left, tail in _ct._dash_separators(body):
        head = left.strip()
        if _label_head_ok(_ct, head, _plain_label_ok):
            if tail and not _tail_label_ok(_ct, tail):
                return False, []
            return True, _words(s)
    # internal colon name: designation
    if ":" in core:
        left, right = core.split(":", 1)
        if not _label_head_ok(_ct, left, _plain_label_ok):
            return False, []
        if not _tail_label_ok(_ct, right):
            return False, []
        return True, _words(s)
    # comma label
    if "," in core:
        left, tail = core.split(",", 1)
        if not _label_head_ok(_ct, left, _plain_label_ok):
            return False, []
        if not _tail_label_ok(_ct, tail):
            return False, []
        return True, _words(s)
    if not _plain_label_ok(_ct, core):
        return False, []
    return True, _words(s)


def _baseline(db_path: Path):
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        return {
            h: {"doc_id": d, "symbol": s, "status": st, "turn_chars": tc,
                "n_turns": nt}
            for d, h, s, st, tc, nt in conn.execute(
                "SELECT doc_id,doc_hash,symbol,status,turn_chars,n_turns FROM documents")
        }
    finally:
        conn.close()


def _new(new_db: Path):
    conn = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
    try:
        return {
            h: {"doc_id": d, "symbol": s, "status": st, "turn_chars": tc,
                "n_turns": nt}
            for d, h, s, st, tc, nt in conn.execute(
                "SELECT doc_id,doc_hash,symbol,status,turn_chars,n_turns FROM documents")
        }
    finally:
        conn.close()


def _pdf_words(path: str) -> set[str]:
    """Words of the page body: the PDF's extracted visual rows (the same
    extract_lines rows the parser reads), which avoids raw text-layer shard
    artifacts and includes exactly the lines the call parser processes."""
    try:
        from reality_engine.scripts import call_turns as _ct
    except ImportError:  # run as a plain script
        import call_turns as _ct
    words = set()
    for page_rows in _ct.extract_lines(path):
        for row in page_rows:
            words.update(_words(row.get("text") or ""))
    return words


def _word_doc_check(conn, has_left, doc_id, sym, status, source_path) -> list[dict]:
    failures = []
    if not source_path:
        return [{"failure": "no_source_path", "doc_id": doc_id, "symbol": sym}]
    if not os.path.exists(source_path):
        return [{"failure": "source_pdf_missing", "doc_id": doc_id, "symbol": sym, "path": source_path}]
    try:
        src = _pdf_words(source_path)
    except Exception as e:
        return [{"failure": "source_pdf_unreadable", "doc_id": doc_id, "symbol": sym,
                 "error": f"{type(e).__name__}: {e}"}]
    acc = set()
    for (txt,) in conn.execute("SELECT text FROM turns WHERE doc_id=?", (doc_id,)):
        acc.update(_words(txt))
    for (lab,) in conn.execute("SELECT printed_label FROM turns WHERE doc_id=?", (doc_id,)):
        ok, lw = label_name_designation(lab)
        if ok:  # count label words only for valid name+designation labels
            acc.update(lw)
    if has_left:
        for (txt,) in conn.execute("SELECT text FROM leftovers WHERE doc_id=?", (doc_id,)):
            acc.update(_words(txt))
    missing = sorted(src - acc)
    if missing:
        failures.append({
            "failure": "body_word_not_in_turn_leftover_or_label",
            "doc_id": doc_id, "symbol": sym, "status": status,
            "missing_count": len(missing), "missing_sample": missing[:20],
        })
    return failures


def _word_check_batch(args) -> list[dict]:
    new_db, has_left, batch = args
    conn = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
    out = []
    try:
        for doc_id, sym, status, source_path in batch:
            out.extend(_word_doc_check(conn, has_left, doc_id, sym, status, source_path))
    finally:
        conn.close()
    return out


def check_labels_and_words(new_db: Path) -> list[dict]:
    """Build checks (a) printed_label carries no spoken remainder, and (b) every
    word of the page body is accounted in turns, leftovers, or a name/designation
    label.  Skipped only for minimal test DBs lacking turns/source_path."""
    conn = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
    failures = []
    verify_words = True
    try:
        cols = {r[1] for r in conn.execute("PRAGMA table_info(documents)")}
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "source_path" not in cols or "turns" not in tables:
            verify_words = False
        # (a) printed labels
        docs = []
        if verify_words:
            bad_labels = {}
            for doc_id, sym, turn_no, label in conn.execute(
                    "SELECT d.doc_id,d.symbol,t.turn_no,t.printed_label FROM turns t "
                    "JOIN documents d ON d.doc_id=t.doc_id"):
                ok, _ = label_name_designation(label)
                if not ok:
                    bad_labels.setdefault(doc_id, []).append((turn_no, label))
                    if len(failures) < 1000:
                        failures.append({
                            "failure": "label_carries_spoken_remainder",
                            "doc_id": doc_id, "symbol": sym, "turn_no": turn_no,
                            "printed_label": (label or "")[:240],
                        })
            docs = conn.execute(
                "SELECT doc_id,symbol,status,source_path FROM documents ORDER BY doc_id").fetchall()
            has_left = "leftovers" in tables
    finally:
        conn.close()
    if verify_words:
        if len(docs) >= 100:
            from concurrent.futures import ProcessPoolExecutor
            workers = min(6, os.cpu_count() or 2)
            chunks = [docs[i:i + 300] for i in range(0, len(docs), 300)]
            with ProcessPoolExecutor(max_workers=workers) as ex:
                for part in ex.map(_word_check_batch, [(str(new_db), has_left, c) for c in chunks]):
                    failures.extend(part)
        else:
            conn = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
            try:
                for doc_id, sym, status, source_path in docs:
                    failures.extend(_word_doc_check(conn, has_left, doc_id, sym, status, source_path))
            finally:
                conn.close()
    return failures


def check_build(new_db: Path = DEFAULT_NEW, live_db: Path = LIVE_DB,
                v2_db: Path = V2_DB) -> dict:
    new = _new(Path(new_db))
    failures = []
    checked = {}
    for label, path in (("live", live_db), ("v2", v2_db)):
        base = _baseline(Path(path))
        ok = {h: r for h, r in base.items() if r["status"] == "ok"}
        checked[label] = len(ok)
        for h, old in ok.items():
            cur = new.get(h)
            if not cur or cur["status"] != "ok":
                failures.append({
                    "baseline": label, "doc_hash": h, "live_or_v2_doc_id": old["doc_id"],
                    "symbol": old["symbol"], "failure": "refused_or_missing",
                    "old_status": old["status"], "old_turns": old["n_turns"],
                    "old_turn_chars": old["turn_chars"],
                    "new_doc_id": None if not cur else cur["doc_id"],
                    "new_status": None if not cur else cur["status"],
                    "new_turns": None if not cur else cur["n_turns"],
                    "new_turn_chars": None if not cur else cur["turn_chars"],
                })
            elif old["turn_chars"] and cur["turn_chars"] < THRESHOLD * old["turn_chars"]:
                failures.append({
                    "baseline": label, "doc_hash": h, "live_or_v2_doc_id": old["doc_id"],
                    "symbol": old["symbol"], "failure": "turn_text_under_60pct",
                    "old_status": old["status"], "old_turns": old["n_turns"],
                    "old_turn_chars": old["turn_chars"], "new_doc_id": cur["doc_id"],
                    "new_status": cur["status"], "new_turns": cur["n_turns"],
                    "new_turn_chars": cur["turn_chars"],
                    "ratio": round(cur["turn_chars"] / old["turn_chars"], 4),
                })
    extra = check_labels_and_words(Path(new_db))
    failures.extend(extra)
    return {
        "new_db": str(new_db), "threshold": THRESHOLD,
        "baseline_ok_docs": checked,
        "new_docs": len(new),
        "label_or_word_failures": len(extra),
        "failures": failures,
        "passed": not failures,
    }


DEFAULT_V4 = ROOT / "calls_v4.sqlite"
DEFAULT_V6 = ROOT / "calls_v6.sqlite"


def _q_turn(t):
    return (t[1] == "Unknown Speaker" and (t[2] or "").strip().lower().startswith("question")
            and int(t[4] or 0) == 0)


def _turn_stream(conn):
    """Yield (doc_hash, symbol, status, turn_chars, turn tuple) ordered by hash, turn_no."""
    cur = conn.execute(
        "SELECT d.doc_hash,d.symbol,d.status,d.turn_chars,t.turn_no,t.speaker,t.printed_label,"
        "t.page_start,t.speaker_sure,t.text FROM turns t JOIN documents d ON d.doc_id=t.doc_id "
        "ORDER BY d.doc_hash,t.turn_no")
    cur_hash = None; rows = []; meta = None
    for r in cur:
        if r[0] != cur_hash:
            if cur_hash is not None:
                yield cur_hash, meta, rows
            cur_hash = r[0]; meta = (r[1], r[2], r[3]); rows = []
        rows.append((r[4], r[5], r[6], r[7], r[8], r[9]))
    if cur_hash is not None:
        yield cur_hash, meta, rows


def check_v6_vs_v4(new_db: Path, v4_db: Path = DEFAULT_V4, live_db: Path = LIVE_DB,
                   v2_db: Path = V2_DB, new_only: bool = False) -> dict:
    """v6 build check: no turn whose speaker or start differs from v4 except by
    rules (b) [6949 anchored remarks] and (2) [Question line new unknown turn];
    every stored printed_label is a name/designation only; every word of every
    changed document's PDF body is in turns, leftovers or a valid label; no
    v4/live/v2 ok call lost; no word lost from v4 in a changed doc."""
    new_conn = sqlite3.connect(f"file:{new_db}?mode=ro", uri=True)
    failures, diffs = [], []
    counts = {"documents": 0, "turns": 0, "labels_bad": 0, "changed_docs": 0,
              "first_line_cure": 0, "question_rule2": 0, "remarks_heading_6949": 0,
              "unclip_words_16495": 0, "front_matter_right_cell": 0, "other_text_change": 0}
    try:
        # 1. every printed_label valid
        bad_labels = []
        for did, sym, tn, lab in new_conn.execute(
                "SELECT d.doc_id,d.symbol,t.turn_no,t.printed_label FROM turns t "
                "JOIN documents d ON d.doc_id=t.doc_id"):
            ok, _ = label_name_designation(lab)
            if not ok:
                bad_labels.append({"failure": "label_carries_spoken_remainder", "doc_id": did,
                                   "symbol": sym, "turn_no": tn, "printed_label": (lab or "")[:240]})
                if len(bad_labels) <= 50:
                    failures.append(bad_labels[-1])
        counts["labels_bad"] = len(bad_labels)
        counts["documents"] = new_conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        counts["turns"] = new_conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]

        if not new_only:
            # 2. no v4/live/v2 ok call lost; no v4 doc status changed except 6949
            new_docs = {h: (st, tc, n) for h, st, tc, n in new_conn.execute(
                "SELECT doc_hash,status,turn_chars,n_turns FROM documents")}
            v4_conn = sqlite3.connect(f"file:{v4_db}?mode=ro", uri=True)
            v4_docs = {h: (d, sym, st, tc, n) for d, h, sym, st, tc, n in v4_conn.execute(
                "SELECT doc_id,doc_hash,symbol,status,turn_chars,n_turns FROM documents")}
            for h, (d, sym, st, tc, n) in v4_docs.items():
                cur = new_docs.get(h)
                if st == "ok" and (not cur or cur[0] != "ok"):
                    failures.append({"failure": "v4_ok_call_lost", "doc_id": d, "symbol": sym,
                                     "old_status": st, "new_status": None if not cur else cur[0]})
                elif st != "ok" and (not cur or cur[0] != st) and d != 6949:
                    failures.append({"failure": "v4_status_changed", "doc_id": d, "symbol": sym,
                                     "old_status": st, "new_status": None if not cur else cur[0]})
                elif tc and cur and cur[1] < 0.60 * tc:
                    failures.append({"failure": "turn_text_under_60pct", "doc_id": d, "symbol": sym,
                                     "old_turn_chars": tc, "new_turn_chars": cur[1]})
            v4_conn.close()
            # 3. turn speaker/start comparison (stream both stores)
            v4_conn = sqlite3.connect(f"file:{v4_db}?mode=ro", uri=True)
            g4 = _turn_stream(v4_conn)
            for h, meta, rows in _turn_stream(new_conn):
                old = next(g4, None)
                while old is not None and old[0] < h:
                    failures.append({"failure": "v4_doc_missing_in_v6", "doc_hash": old[0]})
                    old = next(g4, None)
                if old is None or old[0] != h:
                    # new doc not in v4 only possible in new_only; flag in full build
                    failures.append({"failure": "unexpected_new_doc", "doc_hash": h})
                    continue
                _, ometa, orows = old
                new_doc_id = new_conn.execute("SELECT doc_id FROM documents WHERE doc_hash=?", (h,)).fetchone()[0]
                old_did = v4_docs[h][0]
                sym = meta[0]
                # align
                i = j = 0; q_added = q_replaced = 0; bad_align = None
                label_changed = text_changed = 0
                while i < len(orows) and j < len(rows):
                    a, b = orows[i], rows[j]
                    if a[1] == b[1]:
                        if a[3] != b[3]:
                            bad_align = f"start/page_start differs v4 turn {a[0]} ({a[3]}) v6 turn {b[0]} ({b[3]})"
                            break
                        if (a[2] or "") != (b[2] or ""):
                            label_changed += 1
                        if (a[5] or "") != (b[5] or ""):
                            text_changed += 1
                        i += 1; j += 1
                    elif _q_turn(b) and a[1] != "Unknown Speaker" and \
                            re.match(r"(?i)^\s*Question\s*(?::|[-–—/]\s+)", a[5] or ""):
                        # old turn started with a Question line: rule 2 replaced its speaker
                        q_replaced += 1; i += 1; j += 1
                    elif _q_turn(b):
                        q_added += 1; j += 1
                    else:
                        bad_align = (f"speaker differs v4 turn {a[0]} {a[1]!r} vs v6 turn {b[0]} {b[1]!r}")
                        break
                if bad_align is None:
                    while j < len(rows) and _q_turn(rows[j]):
                        q_added += 1; j += 1
                    if i < len(orows) or j < len(rows):
                        bad_align = f"turn count differs v4 {len(orows)} v6 {len(rows)} at v4#{i} v6#{j}"
                if bad_align:
                    failures.append({"failure": "turn_speaker_or_start_differs_from_v4",
                                     "doc_hash": h, "doc_id": v4_docs[h][0], "symbol": sym,
                                     "why": bad_align[:300]})
                    continue
                kinds = []
                if v4_docs[h][0] == 6949 and ometa[1] != meta[1]:
                    kinds.append("remarks_heading_6949"); counts["remarks_heading_6949"] += 1
                if q_added or q_replaced:
                    kinds.append("question_rule2"); counts["question_rule2"] += 1
                if label_changed:
                    kinds.append("first_line_cure"); counts["first_line_cure"] += 1
                if v4_docs[h][0] == 16495 and text_changed:
                    kinds.append("unclip_words_16495"); counts["unclip_words_16495"] += 1
                if text_changed and not label_changed and not q_added and not q_replaced \
                        and v4_docs[h][0] != 16495:
                    kinds.append("front_matter_right_cell"); counts["front_matter_right_cell"] += 1
                if not kinds:
                    # document-level front-matter/leftover rows changed with speakers intact
                    mcols = ("n_statements,n_leftovers,leftover_chars,total_chars,accounting_json,"
                             "header_json,participants_json")
                    m4 = v4_conn.execute(f"SELECT {mcols} FROM documents WHERE doc_id=?", (old_did,)).fetchone()
                    m6 = new_conn.execute(f"SELECT {mcols} FROM documents WHERE doc_id=?", (new_doc_id,)).fetchone()
                    if m4 != m6:
                        kinds.append("front_matter_right_cell"); counts["front_matter_right_cell"] += 1
                if kinds:
                    # word loss check for changed doc: v4 turn+leftover words must all remain
                    counts["changed_docs"] += 1
                    def wc(conn, did, include_leftovers):
                        from collections import Counter
                        import re as _re
                        c = Counter()
                        for (txt,) in conn.execute("SELECT text FROM turns WHERE doc_id=?", (did,)):
                            c.update(_re.findall(r"[a-z0-9]+", (txt or "").lower()))
                        if include_leftovers:
                            for (txt,) in conn.execute("SELECT text FROM leftovers WHERE doc_id=?", (did,)):
                                c.update(_re.findall(r"[a-z0-9]+", (txt or "").lower()))
                        for (lab,) in conn.execute("SELECT printed_label FROM turns WHERE doc_id=?", (did,)):
                            c.update(_re.findall(r"[a-z0-9]+", (lab or "").lower()))
                        return c
                    oldwc = wc(v4_conn, old_did, False); newwc = wc(new_conn, new_doc_id, True)
                    lost = oldwc - newwc
                    if lost:
                        failures.append({"failure": "words_lost_vs_v4", "doc_hash": h, "doc_id": old_did,
                                         "symbol": sym, "lost_words": dict(list(lost.items())[:20]),
                                         "lost_total": sum(lost.values())})
                    # body words of a freshly parsed changed PDF must be accounted;
                    # label-cure-only docs keep v4 stored turns, whose words are checked above
                    if set(kinds) - {"first_line_cure"}:
                        row = new_conn.execute("SELECT doc_id,symbol,status,source_path FROM documents WHERE doc_id=?",
                                               (new_doc_id,)).fetchone()
                        wf = _word_doc_check(new_conn, True, *row)
                        failures.extend(wf)
                    diffs.append({"doc_hash": h, "v4_doc_id": old_did, "v6_doc_id": new_doc_id,
                                  "symbol": sym, "kinds": kinds, "v4_status": ometa[1], "v6_status": meta[1],
                                  "v4_turns": len(orows), "v6_turns": len(rows),
                                  "label_changed_turns": label_changed, "text_changed_turns": text_changed,
                                  "rule2_added": q_added, "rule2_replaced": q_replaced,
                                  "v4_turn_no_sha": None})
            # any remaining v4 docs absent from v6 stream
            for h, ometa, orows in g4:
                failures.append({"failure": "v4_doc_missing_in_v6", "doc_hash": h})
            v4_conn.close()
            # 4. live / v2 ok calls not lost (by doc_hash, same as v5 gate)
            for label, path in (("live", live_db), ("v2", v2_db)):
                if path is None or not Path(path).exists():
                    continue
                base = _baseline(Path(path))
                for h, old in base.items():
                    if old["status"] != "ok":
                        continue
                    cur = new_docs.get(h)
                    if not cur or cur[0] != "ok":
                        failures.append({"failure": f"{label}_ok_call_lost", "doc_hash": h,
                                         "old_doc_id": old["doc_id"], "symbol": old["symbol"]})
    finally:
        new_conn.close()
    return {"new_db": str(new_db), "new_only": new_only, "counts": counts,
            "differences": diffs, "failures": failures, "passed": not failures}


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("new_db", nargs="?", default=str(DEFAULT_V6))
    ap.add_argument("--live", default=str(LIVE_DB))
    ap.add_argument("--v2", default=str(V2_DB))
    ap.add_argument("--v4", default=str(DEFAULT_V4))
    ap.add_argument("--new-only", action="store_true")
    ap.add_argument("--out")
    args = ap.parse_args(argv)
    if args.new_only:
        # still run label check and full body word check on the new-only store
        new_conn = sqlite3.connect(f"file:{args.new_db}?mode=ro", uri=True)
        bad = []
        for did, sym, tn, lab in new_conn.execute(
                "SELECT d.doc_id,d.symbol,t.turn_no,t.printed_label FROM turns t JOIN documents d ON d.doc_id=t.doc_id"):
            ok, _ = label_name_designation(lab)
            if not ok:
                bad.append({"failure": "label_carries_spoken_remainder", "doc_id": did, "symbol": sym,
                            "turn_no": tn, "printed_label": (lab or "")[:240]})
        n_docs = new_conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        n_turns = new_conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0]
        new_conn.close()
        words = check_labels_and_words(Path(args.new_db)) if n_docs else []
        failures = bad[:50] + [w for w in words if w.get("failure") != "label_carries_spoken_remainder"]
        res = {"new_db": args.new_db, "new_only": True,
               "counts": {"documents": n_docs, "turns": n_turns, "labels_bad": len(bad)},
               "failures": failures, "passed": not failures}
    else:
        res = check_v6_vs_v4(Path(args.new_db), Path(args.v4), Path(args.live), Path(args.v2), False)
    text = json.dumps(res, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(json.dumps({k: v for k, v in res.items() if k not in ("failures", "differences")},
                     ensure_ascii=False, indent=1))
    if res["failures"]:
        print(f"BUILD CHECK FAILED: {len(res['failures'])} failure(s)", file=sys.stderr)
        for f in res["failures"][:10]:
            print(" ", json.dumps(f, ensure_ascii=False)[:400], file=sys.stderr)
        return 1
    print("BUILD CHECK PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
