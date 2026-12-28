"""A second speaker's label left inside another person's turn (docs/CALLS_READER.md, "Unsplit labels").

Pure: turns (speaker, printed_label, role, text, page_start, page_end) and the PDF rows go in,
findings come out. A name counts only at the start of a printed row and only when the call already
knows it. It is split only on positive proof: the name is proved by a sure turn or the attendee
list, the row has the same shape, indent and weight as at least two labels of sure turns of this
document, the page layout shows the words before it ended, and what follows is speech, not a list.
Anything less is `sure=False`: the text stays whole and the speaker is unsure. Unsure turns are
never evidence.

Build: `call_turns.parse_document` calls `find` and `split`. Stored calls: `plan` (read only),
`apply`, `undo`; a split turn's label moves to `printed_label`, so no word is lost.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sqlite3
from collections import Counter, defaultdict
from statistics import median

try:
    from reality_engine.scripts import call_furniture
except ImportError:  # run as a plain script
    import call_furniture

REASON = "a speaker label may stand unsplit in the speech"

_HON = r"(?:(?:mr|mrs|ms|dr|shri|smt|sri|prof|ca)(?:\.\s*|\s+))?"
_HON_RE = re.compile("(?i)^" + _HON)
_BULLET = r"(?:[-–—•·]\s*)?"
_ROLES = ("moderator", "operator", "management", "analyst")
# Words of headers, stamps and firms: a "speaker" made of them is not a person to open a turn for.
_NOT_PERSON = set("""limited ltd pvt private inc llp conference call earnings transcript transcripts data
classification public confidential internal page date subject re india capital securities bank group hotels
industries technologies relations company factory note disclaimer""".split())
_LEGAL = frozenset({"limited", "ltd", "private", "pvt", "llp", "inc", "corp"})
_FIRM = re.compile(r"(?i)\b(?:securities|capital|limited|ltd|advisors|partners|research|asset management|mutual fund)\b")
# A printed line that opens like a label, known name or not; and a line that is nothing but a label.
_LOOKS_LABEL = re.compile(r"^[A-Z][a-zA-Z.'’]*(?: [A-Z][a-zA-Z.'’]*){0,2}\s*(?:[:~;]|[-–—] )")
_LABEL_ONLY = re.compile(r"^[A-Z][a-zA-Z.'’]*(?: [A-Z][a-zA-Z.'’]*){0,3}\s*[:~;]$")
_ABBREV = re.compile(r"(?i)\b(?:mr|mrs|ms|dr|shri|smt|sri|prof|ca)\.$")
# Dotted abbreviations (e.g. i.e.) and short capitalised abbreviations (Ltd. Rs. No. Assoc. Co. St.) or "vs."
_SHORT_STOP = re.compile(r"(?:\b(?:[A-Z][a-z]{0,4}|vs)\.[\"'”’)\]]*$|(?i:(?<![a-zA-Z])(?:[a-z]\.){2,})[\"'”’)\]]*$)")
# Any short word with a full stop (up to 6 letters) followed by no new paragraph is not a sentence end.
_SHORT_WORD_STOP = re.compile(r"(?<![a-zA-Z.])[A-Za-z]{1,6}\.[\"'”’)\]]*$")
# Shorter end-abbreviation check for speech after a label (keeps "Right.", "Sorry." as speech).
_SPEECH_ABBR_END = re.compile(r"(?:\b(?:[A-Z][a-z]{0,3}|vs)\.[\"'”’)\]]*$|(?i:(?<![a-zA-Z])(?:[a-z]\.){2,})[\"'”’)\]]*$)")
# Closed-class finite auxiliaries/modals and contractions marking a verb-like clause.
_CLAUSE = re.compile(
    r"(?:\b(?:am|is|are|was|were|have|has|had|do|does|did|can|could|will|would|shall|should|may|might|must)\b"
    r"|\b[A-Za-z]+['’](?:m|s|re|ve|ll|d|t)\b"
    r"|[.?!]\s+[A-Z])"
)
# A row that opens with a name and a separator, known name or not (lists of people).
# Dots inside a name are initials (1-2 chars, e.g. P.K.), never a sentence stop ("Railways. So,").
_NAME_ROW = re.compile(r"^(?:[-–—•·]\s*)?(?:(?:Mr|Mrs|Ms|Dr|Shri|Smt|Sri|Prof|CA)\.?\s+)?"
                       r"[A-Z][a-zA-Z'’]*\.?(?: (?:[A-Z]\.|[A-Z][a-zA-Z'’]+)){0,2}\s*(?:[,:~;|(]|[-–—] )(?P<rest>.*)$")
_END = re.compile(r"[.?!…][\"'”’)\]]*$")
_DESIG = re.compile(r"(?i)^(?:(?:managing|whole[- ]?time|executive|non[- ]executive|independent|joint|co|deputy|"
                    r"senior|vice|group|chief|director|president|chairman|chairperson|chairwoman|officer|founder|"
                    r"promoter|head|general|manager|financial|finance|operating|investor|relations|company|"
                    r"secretary|ceo|cfo|coo|md|and|of|the|ir|limited|ltd|analyst|moderator|management)\b[\s,&.\-–—()/]*)+$")


def name_form(s: str) -> str:
    """The person's words from a speaker or printed label: no honorific, firm or designation."""
    s = " ".join(str(s or "").split()).strip(" -–—•·")
    s = re.split(r"\s*(?::|\(|,| [-–—] |[–—])", s)[0]
    return _HON_RE.sub("", s).strip(" .")


def _key(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def _firm_tokens(s: str) -> tuple[str, ...]:
    toks = tuple(re.findall(r"[a-z0-9]+", (s or "").lower()))
    while len(toks) > 1 and toks[-1] in _LEGAL:
        toks = toks[:-1]
    return toks


def _label_firms(printed_label: str, name: str) -> list[tuple[str, ...]]:
    """Whole-token firm/role phrases carried by a sure turn's printed label (never the person's name)."""
    raw = " ".join(str(printed_label or "").split()).strip(" -–—•·:")
    if not raw:
        return []
    m = re.match(r"^(?:[-–—•·]\s*)?" + _HON + r"\s*" + r"\s*".join(re.escape(w) for w in name.split()), raw, re.I)
    tail = raw[m.end():].strip(" -–—,:;()") if m else ""
    if not tail:
        return []
    out = []
    whole = _firm_tokens(tail)
    if whole:
        out.append(whole)
    if "," in tail:
        seg = _firm_tokens(tail.rsplit(",", 1)[-1])
        if seg and seg != whole:
            out.append(seg)
    return out


def _firm_match(firm_toks: tuple[str, ...], known: list[tuple[str, ...]], announced: list[str],
                allow_announced: bool) -> bool:
    """Whole-token firm match; never matches a 1-2 letter piece or a substring of a firm name."""
    if not firm_toks or sum(len(w) for w in firm_toks) < 3 or max(len(w) for w in firm_toks) < 3:
        return False
    if any(firm_toks == kf for kf in known):
        return True
    if not allow_announced:
        return False
    phrase = r"\s+".join(re.escape(w) for w in firm_toks)
    pat = re.compile(
        rf"(?<![a-z0-9])from\s+(?:the\s+)?{phrase}"
        r"(?:\s+(?:ltd|limited|pvt|private|llp|inc|corp))?\s*(?:[.,;]|please\b|to\b|$)",
        re.I,
    )
    return any(pat.search(txt) for txt in announced)


def known_names(turns, participants=()) -> dict[str, dict]:
    """key -> {name, speaker, role, proven, firms}: everybody the call names. Only sure turns and the
    attendee list prove a name (`proven`), give it a role or give it a firm."""
    out: dict[str, dict] = {}
    roles = defaultdict(Counter)

    def add(k, name, speaker, proven):
        e = out.setdefault(k, {"name": name, "speaker": speaker, "role": "unknown", "proven": False, "firms": []})
        e["proven"] |= proven
        return e

    for t in turns:
        sure = bool(t.get("speaker_sure"))
        for f in {name_form(t.get("speaker")), name_form(t.get("printed_label"))}:
            k = _key(f)
            if len(k) < 3 or k in ("unknownspeaker", "unknown", "speaker", "participant"):
                continue
            # One word is a name only where the document itself labels with it.
            if " " not in f and k not in _ROLES and f != name_form(t.get("printed_label")):
                continue
            e = add(k, f, t.get("speaker") or f, sure)
            if sure:
                e["firms"].extend(_label_firms(t.get("printed_label") or "", f))
                if t.get("role") not in (None, "unknown"):
                    roles[k][t["role"]] += 1
    for p in participants or ():
        f = name_form(p.get("name") if isinstance(p, dict) else p)
        k = _key(f)
        if len(k) < 3 or " " not in f:
            continue
        e = add(k, f, f, True)
        if isinstance(p, dict):
            ft = _firm_tokens(p.get("firm") or "")
            if ft:
                e["firms"].append(ft)
            if p.get("role") not in (None, "unknown"):
                roles[k][p["role"]] += 1
    for k, seen in roles.items():
        top = seen.most_common(2)
        if len(top) == 1 or top[0][1] > top[1][1]:
            out[k]["role"] = top[0][0]
    return out


def _pattern(names: dict) -> re.Pattern | None:
    forms = sorted({n["name"] for n in names.values()} | {r.title() for r in _ROLES}, key=len, reverse=True)
    if not forms:
        return None
    alts = "|".join(r"\s*".join(re.escape(w) for w in f.split()) for f in forms)
    return re.compile(rf"^{_BULLET}{_HON}(?P<name>{alts})(?![\w'’])(?P<tail>.*)$", re.I)


def shape(row, m) -> tuple[str, int] | None:
    """(shape, characters of the row that are the label), or None for an ordinary mention."""
    text, tail, at = row["text"], m["tail"], m.start("tail")
    cells = row.get("cells") or []
    if (hit := re.match(r"\s*:", tail)):
        return "colon", at + hit.end()
    if (hit := re.match(r"\s*\((?P<inner>[^)]{1,60})\)\s*:", tail)):
        inner = hit["inner"].strip()
        if _DESIG.match(inner):
            return "colon", at + hit.end()
        if _FIRM.search(inner):
            return "affiliation colon", at + hit.end()
        words = inner.split()
        if (len(words) >= 2
                and all(w[:1].isupper() or w.lower() in ("of", "and", "the", "for", "&") for w in words)):
            return "affiliation colon", at + hit.end()
        return None
    if (hit := re.match(r"\s*(?:[-–—]|,)\s*(?P<firm>[^:?.!]{1,60}):", tail)) and hit["firm"].strip()[:1].isupper():
        return "affiliation colon", at + hit.end()
    if re.fullmatch(r"\s*(?:\([^)]{0,80}\))?\s*[-–—]?\s*", tail):
        return "bare", len(text)
    if (len(cells) >= 2 and _key(name_form(cells[0]["text"])) == _key(m["name"])
            and cells[1]["x0"] - cells[0]["x0"] >= 45):
        return "column", len(cells[0]["text"])
    if (hit := re.match(r"\s*,\s*", tail)) and _DESIG.match(tail[hit.end():]):
        return "designation", len(text)
    if (hit := re.match(r"\s*[-–—]\s+", tail)):
        if _DESIG.match(tail[hit.end():]):
            return "designation", len(text)
        return "dash", at + hit.end()
    return None


def _label_rows(turns, by_page, pat) -> list[tuple]:
    """(shape, x0, bold) of the rows where the reader did split a sure turn."""
    seen = []
    for t in turns:
        if not t.get("speaker_sure"):
            continue
        key = _key(name_form(t.get("printed_label") or t.get("speaker")))
        head = " ".join((t.get("text") or "").split())[:12]
        first = min((p for _, _, p in t.get("spans") or []), default=t.get("page_start") or 0)
        for row in by_page.get(first, []) + by_page.get(first - 1, [])[-3:]:
            m = pat.match(row["text"])
            if not m or _key(m["name"]) != key:
                continue
            found = shape(row, m)
            if not found:
                continue
            after = row["text"][found[1]:].strip()
            if after and not after.startswith(head[:len(after)]) and not head.startswith(after[:12]):
                continue
            seen.append((found[0], row["x0"], bool(row.get("bold"))))
            break
    return seen


def _rows_in(text: str, rows):
    """(row, offset) for the rows that stand in this turn's text, in order."""
    cursor = 0
    for row in rows:
        line = row["text"]
        probe = line if len(line) <= 40 else line[:40]
        at = text.find(probe, cursor)
        while at > 0 and not text[at - 1].isspace():
            at = text.find(probe, at + 1)
        if at < 0:
            continue
        yield row, at
        cursor = at + len(probe)


def _speech(s: str) -> bool:
    """Positive sign that words are said, not a firm, a designation or another entry of a list."""
    s = s.strip()
    ended = bool(_END.search(s))
    if not s or _DESIG.match(s) or (_FIRM.search(s) and (not ended or not _CLAUSE.search(s))):
        return False
    if ended:
        if _ABBREV.search(s) or re.search(r"(?i:(?<![a-zA-Z])(?:[a-z]\.){2,})[\"'”’)\]]*$", s):
            return False
        if _CLAUSE.search(s):
            return True
        if _SPEECH_ABBR_END.search(s):
            # "Thank you Sir." / "All the best, Sir." / "Yes, fine." have ordinary lowercase words;
            # "Acme Ltd." or "Pine Inc." does not.
            body = re.sub(r"[A-Za-z]+\.[\"'”’)\]]*$", "", s)
            return bool(set(re.findall(r"(?<![\w'’])[a-z]{2,}", body)) - {"of", "and", "the", "for"})
        return True
    return bool(_CLAUSE.search(s))


def _name_rest(row, pat) -> str | None:
    """None when the row does not open with a name; else the words after the name."""
    if (m := pat.match(row["text"])) and (found := shape(row, m)):
        return row["text"][found[1]:].strip()
    hit = _NAME_ROW.match(row["text"])
    return hit["rest"].strip() if hit else None


def _in_list(flat, i, size, pat) -> bool:
    """The words after the label are not speech, or the row is one entry among other name rows."""
    row = flat[i]
    rest = row["text"][size:].strip()
    # A label alone on its row: what is said starts on the next row, and may run on to one more.
    if not rest and i + 1 < len(flat):
        rest = flat[i + 1]["text"]
        if not _END.search(rest) and i + 2 < len(flat) and _name_rest(flat[i + 2], pat) is None:
            rest += " " + flat[i + 2]["text"]
    elif rest and not _END.search(rest) and i + 1 < len(flat) and _name_rest(flat[i + 1], pat) is None:
        rest = rest + " " + flat[i + 1]["text"]
    if not _speech(rest):
        return True
    near = [_name_rest(flat[j], pat) if 0 <= j < len(flat) else None for j in (i - 1, i + 1)]
    if all(x is not None and not _speech(x) for x in near):
        return True
    # Any unfinished row (of any length) beside another non-speech name row is a list entry.
    if not _END.search(row["text"]) and any(x is not None and not _speech(x) for x in near):
        return True
    # "Name - head of sales": a short unfinished row beside another name row.
    return (len(row["text"]) < 60 and not (_END.search(row["text"]) or row["text"].endswith(","))
            and any(x is not None for x in near))


def _follows(before: str, prev) -> bool:
    return " ".join(before.split()).endswith(" ".join(prev["text"].split())[-15:])


def _layout_ends(before: str, flat, i, right: dict, gap: float) -> bool:
    """The page itself shows the words before row i were finished: a new paragraph, a step back to the
    label margin, or a previous row so short that the label's first word would have fitted on it."""
    if not i or not _END.search(before) or _ABBREV.search(before) or _SHORT_STOP.search(before):
        return False
    row, prev = flat[i], flat[i - 1]
    if not _follows(before, prev):
        return False
    if prev["pno"] == row["pno"] and gap and row["y0"] - prev["y0"] > 1.45 * gap:
        return True
    if _SHORT_WORD_STOP.search(before):
        return False
    x1 = prev.get("x1") or max((c.get("x1", 0) for c in prev.get("cells") or []), default=0)
    if prev["x0"] - row["x0"] >= 8:
        return True
    width = (row.get("x1") or 0) - row["x0"]
    first = width / max(len(row["text"]), 1) * (len(row["text"].split()[0]) + 1)
    return bool(x1 and width > 0 and x1 + 1.5 * first <= right[prev["pno"]])


def find(turns: list[dict], rows: list[dict], participants=()) -> list[dict]:
    """Findings in turn order: {turn (index), at, end, page, before_page, label, speaker, role, shape,
    sure, why}. text[at:end] is the label; end is where the second speaker's words start."""
    names = known_names(turns, participants)
    pat = _pattern(names)
    if not pat:
        return []
    by_page = defaultdict(list)
    copies = defaultdict(set)
    for r in rows:
        by_page[r["pno"]].append(r)
        copies[(r["text"], round(r["y0"] / 6))].add(r["pno"])
    furniture = call_furniture.furniture_ids(rows)
    flat = [r for r in rows if id(r) not in furniture]
    place = {id(r): i for i, r in enumerate(flat)}
    right = defaultdict(float)
    for r in flat:
        right[r["pno"]] = max(right[r["pno"]], r.get("x1") or 0,
                              max((c.get("x1", 0) for c in r.get("cells") or []), default=0))
    gaps = [b["y0"] - a["y0"] for a, b in zip(flat, flat[1:]) if a["pno"] == b["pno"] and b["y0"] - a["y0"] > 1]
    gap = median(gaps) if len(gaps) >= 4 else 0
    # Firms a sure moderator announces: "... from the line of X from <firm>".
    announced = [t.get("text") or "" for t in turns
                 if t.get("speaker_sure") and t.get("role") == "moderator"]
    labels = _label_rows(turns, by_page, pat)
    out = []
    for i, t in enumerate(turns):
        text = t.get("text") or ""
        seen = [p for _, _, p in t.get("spans") or []]
        first = min(seen, default=t.get("page_start") or 0)
        last = max(seen, default=t.get("page_end") or 0)
        span = [r for p in range(first, last + 1) for r in by_page.get(p, [])]
        # Who holds the floor at this point of the turn, and the finding that gave it to them.
        holder, opened = _key(name_form(t.get("speaker"))), None
        for row, at in _rows_in(text, span):
            m = pat.match(row["text"])
            found = shape(row, m) if m else None
            if not found:
                # Somebody the call does not name takes over inside a split piece.
                if opened and _LOOKS_LABEL.match(row["text"]):
                    opened["tail_doubt"] = True
                continue
            kind, size = found
            key = _key(m["name"])
            who = names.get(key) or {"name": m["name"].title(), "speaker": m["name"].title(),
                                     "role": "unknown", "proven": False, "firms": []}
            label = row["text"][:size]
            if not text.startswith(label, at):
                continue
            end = at + size
            while end < len(text) and text[end] == " ":
                end += 1
            before = text[:at].rstrip()
            bold = bool(row.get("bold"))
            alike = sum(s == kind and abs(x - row["x0"]) <= 8 and b == bold for s, x, b in labels)
            after = text[end:end + 200].lstrip()
            own = holder == key
            # A label row may repeat: take the copy that the words before really lead up to.
            j = next((k for r in span if r["text"] == row["text"] and (k := place.get(id(r)))
                      and _follows(before, flat[k - 1])), place.get(id(row)))
            row = flat[j] if j is not None else row
            # "... from Mr." has not finished its sentence.
            ends = not before or bool(_END.search(before) and not _ABBREV.search(before))
            starts = bool(after) and (after[0].isupper() or after[0].isdigit() or after[0] in "\"'“‘")
            listed = j is None or _in_list(flat, j, size, pat)
            # Plainly a mention, not a label: nothing is split and nothing is doubted.
            if (own
                    or (kind in ("bare", "designation") and after and not starts)
                    or (not ends and ("colon" not in kind) and after and not starts)
                    or (alike < 2 and ("colon" not in kind) and (
                        not ends or (after and not starts) or kind == "designation" or listed))):
                continue
            words = re.findall(r"[a-z]+", who["speaker"].lower())
            following = flat[j + 1]["text"] if j is not None and j + 1 < len(flat) else ""
            firm_toks: tuple[str, ...] = ()
            if kind == "affiliation colon":
                firm_raw = re.sub(r"^\s*(?:[-–—]|,|\()", "", row["text"][m.start("tail"):size]).rstrip(" ):")
                firm_toks = _firm_tokens(firm_raw)
            why = None
            if not who["proven"]:
                why = "no sure turn or attendee list proves this name"
            elif alike < 2:
                why = "unlike the labels of this document"
            elif j is None or (len(copies[(row["text"], round(row["y0"] / 6))]) >= 3 and row["y0"] < 90):
                why = "repeats at the top of pages"
            elif at == 0:
                why = "stands at the start of the turn"
            elif not starts:
                why = "no new sentence follows"
            elif size == len(row["text"]) and _LABEL_ONLY.match(following):
                why = "labels follow each other"
            elif listed:
                why = "a list of people"
            elif not _layout_ends(before, flat, j, right, gap):
                why = "the words before are not shown to have ended"
            elif kind == "affiliation colon" and not _firm_match(
                    firm_toks, who["firms"], announced, key not in ("moderator", "operator")):
                why = "the call does not give this firm"
            elif kind in ("bare", "designation") and not (bold and alike >= 3):
                why = "a name alone, not set off as a label"
            elif kind == "dash" and alike < 3:
                why = "dash after a name"
            elif key not in ("moderator", "operator") and (len(words) < 2 or _NOT_PERSON.intersection(words)):
                why = "the name does not read as a person's"
            out.append({"turn": i, "at": at, "end": end, "page": row["pno"],
                        "before_page": flat[j - 1]["pno"] if j else row["pno"], "label": label,
                        "speaker": who["speaker"], "role": who["role"], "shape": kind,
                        "sure": why is None, "why": why})
            if why is None:
                holder, opened = key, out[-1]
    return out


def pieces(text: str, found: list[dict]) -> list[tuple[int, int, dict | None]]:
    """(start, end, finding that opens the piece) after the sure splits; None = the turn's own speaker."""
    out, start, opener = [], 0, None
    for f in sorted((f for f in found if f["sure"]), key=lambda f: f["at"]):
        stop = len(text[:f["at"]].rstrip())
        if stop <= start or f["end"] >= len(text):
            continue
        out.append((start, stop, opener))
        start, opener = f["end"], f
    out.append((start, len(text), opener))
    return out


def doubt(turn: dict) -> None:
    old = [x for x in (turn.get("speaker_reason") or "").split(", ") if x]
    turn["speaker_sure"] = 0
    turn["speaker_reason"] = ", ".join(dict.fromkeys(old + [REASON]))


def split(turns: list[dict], found: list[dict]) -> list[dict]:
    """New turn list. Each result carries `_src` (index of the turn it came from), `_start`/`_end`
    (its words in that turn's text) and `_label` (the printed label that opened it, or None).
    A turn with nothing to do is returned as it is, plus those keys. Nobody gains certainty."""
    by_turn = defaultdict(list)
    for f in found:
        by_turn[f["turn"]].append(f)
    said = {name_form(f["speaker"]) for f in found} | {name_form(t.get("speaker")) for t in turns}
    said = [r"\s*".join(map(re.escape, n.split())) for n in said if len(n) > 2]
    # A label run into the middle of a line: the words after it are somebody else's.
    names = re.compile(rf"(?i)(?<![\w])(?:{'|'.join(said)})\s*(?::|[-–—] )") if said else None
    out = []
    for i, t in enumerate(turns):
        text = t.get("text") or ""
        for start, end, opener in pieces(text, by_turn.get(i, [])):
            new = dict(t, _src=i, _start=start, _end=end, _label=opener["label"] if opener else None,
                       text=text[start:end])
            if opener:
                role = opener["role"]
                new.update(speaker=opener["speaker"], role=role, role_source="same call" if role != "unknown" else "none",
                           role_proof=None, printed_label=opener["label"].rstrip(" :;-–—"), speaker_hint=None,
                           speaker_hint_reason=None, kind=None, kind_proof=None, question_no=None,
                           answers_question=None, page_start=opener["page"])
            if start or end < len(text):
                nxt = [f for f in by_turn[i] if f["sure"] and f["at"] >= end]
                if nxt:
                    new["page_end"] = max(new.get("page_start") or 0, min(f["before_page"] for f in nxt))
                new["struck"] = [dict(m, start=max(m["start"], start) - start, end=min(m["end"], end) - start)
                                 for m in t.get("struck") or [] if m["start"] < end and m["end"] > start]
                new["spans"] = [[max(a, start) - start, min(b, end) - start, p]
                                for a, b, p in t.get("spans") or [] if a < end and b > start]
            split_turn = start or end < len(text)
            if (any(not f["sure"] and start <= f["at"] < end for f in by_turn.get(i, []))
                    or (opener and opener.get("tail_doubt"))
                    or (split_turn and names and names.search(new["text"]))):
                doubt(new)
            out.append(new)
    return out


# ---------------------------------------------------------------------------------------------
# repair of stored calls
# ---------------------------------------------------------------------------------------------

_COLS = ("turn_id", "doc_id", "turn_no", "speaker", "role", "speaker_sure", "speaker_reason", "printed_label",
         "speaker_hint", "speaker_hint_reason", "role_source", "role_proof", "kind", "kind_proof", "question_no",
         "answers_question", "page_start", "page_end", "text", "struck_json")


def plan_document(conn: sqlite3.Connection, doc_id: int, rows: list[dict], participants=()) -> dict | None:
    """The changes for one stored call from its freshly extracted rows. Reads only."""
    old = [dict(zip(_COLS, r)) for r in conn.execute(
        f"SELECT {','.join(_COLS)} FROM turns WHERE doc_id=? ORDER BY turn_no", (doc_id,))]
    turns = [dict(t, struck=json.loads(t["struck_json"] or "[]")) for t in old]
    found = find(turns, rows, participants)
    if not found:
        return None
    new = split(turns, found)
    by_page = defaultdict(list)
    for r in rows:
        by_page[r["pno"]].append(r)
    for n, t in enumerate(new, 1):
        t["turn_no"] = n
        if t["_label"]:
            t["turn_id"] = None
        t["struck_json"] = json.dumps(t["struck"], ensure_ascii=False) if t["struck"] != turns[t["_src"]]["struck"] \
            else old[t["_src"]]["struck_json"]
    stmts, emptied, marks = [], 0, {}
    for stmt_id, turn_no, page, a, b in conn.execute(
            "SELECT stmt_id, turn_no, page, offset_start, offset_end FROM statements WHERE doc_id=? ORDER BY stmt_id",
            (doc_id,)):
        src = next((i for i, t in enumerate(old) if t["turn_no"] == turn_no), None)
        if src is None:
            continue
        mine = [t for t in new if t["_src"] == src]
        piece = max((t for t in mine if t["_start"] <= a), key=lambda t: t["_start"], default=mine[0])
        size = len(piece["text"])
        x, y = (min(max(v - piece["_start"], 0), size) for v in (a, b))
        # Never shortened: a statement that runs over a split is emptied whole (its row stays). Only
        # management makes statements, so words that turn out to be somebody else's are emptied too.
        if a < b and (any(a < t["_start"] < b for t in mine) or b > piece["_start"] + size and len(mine) > 1
                      or piece["_label"] and piece["role"] != "management"):
            y = x
            emptied += 1
        now = page
        if piece["_label"]:
            if src not in marks:
                t = old[src]
                span = [r for p in range(t["page_start"] or 0, (t["page_end"] or 0) + 1) for r in by_page.get(p, [])]
                marks[src] = [(at, row["pno"]) for row, at in _rows_in(t["text"] or "", span)]
            now = max((p for at, p in marks[src] if at <= a), default=piece["page_start"])
            now = max(now, piece["page_start"] or now)
        if (piece["turn_no"], x, y, now) != (turn_no, a, b, page):
            stmts.append([stmt_id, [turn_no, a, b, page], [piece["turn_no"], x, y, now]])
    before = {t["turn_id"]: t for t in old}
    changed = [t for t in new if t["turn_id"] is None
               or any(t[c] != before[t["turn_id"]][c] for c in _COLS)]
    gone = {t["turn_id"] for t in changed if t["turn_id"] is not None}
    if not changed:
        return None
    return {"doc_id": doc_id, "old": [t for t in old if t["turn_id"] in gone],
            "new": [{c: t[c] for c in _COLS} for t in changed], "statements": stmts,
            "splits": sum(t["turn_id"] is None for t in changed), "n_turns": [len(old), len(new)],
            "before": _state(old), "after": _state(new), "emptied": emptied, "findings": found}


def _state(turns) -> str:
    """Fingerprint of every turn of a document: text, speaker, sure flag, role, struck and the rest."""
    rows = sorted(([t[c] for c in _COLS if c != "turn_id"] for t in turns), key=lambda r: r[1])
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()


def _write(conn: sqlite3.Connection, doc: dict, forward: bool) -> None:
    src, dst = ("old", "new") if forward else ("new", "old")
    doc_id, side = doc["doc_id"], (1, 2) if forward else (2, 1)
    every = [dict(zip(_COLS, r)) for r in conn.execute(
        f"SELECT {','.join(_COLS)} FROM turns WHERE doc_id=?", (doc_id,))]
    if _state(every) != doc["before" if forward else "after"]:
        raise ValueError(f"doc {doc_id}: a turn is not as the plan saw it")
    for stmt_id, *ends in doc["statements"]:
        row = conn.execute("SELECT turn_no, offset_start, offset_end, page FROM statements WHERE stmt_id=?",
                           (stmt_id,)).fetchone()
        if not row or list(row) != ends[0 if forward else 1]:
            raise ValueError(f"doc {doc_id} statement {stmt_id}: not as the plan saw it")
    stored = {}
    for t in doc[src]:
        row = conn.execute(f"SELECT {','.join(_COLS)} FROM turns WHERE doc_id=? AND turn_no=?",
                           (doc_id, t["turn_no"])).fetchone()
        now = dict(zip(_COLS, row)) if row else {}
        if any(now.get(c) != t[c] for c in _COLS if c != "turn_id"):
            raise ValueError(f"doc {doc_id} turn {t['turn_no']}: stored row is not the planned row")
        stored[t["turn_no"]] = now
    texts = dict(conn.execute("SELECT turn_no, text FROM turns WHERE doc_id=?", (doc_id,)).fetchall())
    for stmt_id, *ends in doc["statements"]:
        turn_no, a, b, _ = ends[side[0] - 1]
        if a < b:
            conn.execute("INSERT INTO statements_fts(statements_fts, rowid, sentence) VALUES('delete',?,?)",
                         (stmt_id, texts[turn_no][a:b]))
    for now in stored.values():
        conn.execute("INSERT INTO turns_fts(turns_fts, rowid, text, speaker) VALUES('delete',?,?,?)",
                     (now["turn_id"], now["text"], now["speaker"]))
        conn.execute("DELETE FROM turns WHERE turn_id=?", (now["turn_id"],))
    for t in doc[dst]:
        cur = conn.execute(f"INSERT INTO turns({','.join(_COLS)}) VALUES({','.join('?' * len(_COLS))})",
                           [t[c] for c in _COLS])
        conn.execute("INSERT INTO turns_fts(rowid, text, speaker) VALUES(?,?,?)",
                     (cur.lastrowid, t["text"], t["speaker"]))
    texts = dict(conn.execute("SELECT turn_no, text FROM turns WHERE doc_id=?", (doc_id,)).fetchall())
    for stmt_id, *ends in doc["statements"]:
        turn_no, a, b, page = ends[side[1] - 1]
        conn.execute("UPDATE statements SET turn_no=?, offset_start=?, offset_end=?, page=? WHERE stmt_id=?",
                     (turn_no, a, b, page, stmt_id))
        if a < b:
            conn.execute("INSERT INTO statements_fts(rowid, sentence) VALUES(?,?)", (stmt_id, texts[turn_no][a:b]))
    conn.execute("UPDATE documents SET n_turns=? WHERE doc_id=?", (doc["n_turns"][side[1] - 1], doc_id))


def run_plan(db, plan: dict, forward: bool = True) -> int:
    """Apply (or undo) a plan in one transaction; a row that changed since the plan stops all of it."""
    conn = db if isinstance(db, sqlite3.Connection) else sqlite3.connect(db)  # ssd-ok: planned turns only
    try:
        with conn:
            for doc in plan["docs"]:
                _write(conn, doc, forward)
            call_furniture.note_applied(conn, "unsplit", plan["plan_id"], [d["doc_id"] for d in plan["docs"]], forward)
    finally:
        if conn is not db:
            conn.close()
    return len(plan["docs"])


def make_plan(db_path: str, doc_ids=None, extract=None) -> dict:
    """Plan the repair of stored calls. The store is opened read only."""
    if extract is None:
        try:
            from reality_engine.scripts.call_turns import extract_lines as extract
        except ImportError:  # run as a plain script
            from call_turns import extract_lines as extract
    conn = sqlite3.connect("file:" + db_path.replace("\\", "/") + "?mode=ro", uri=True)
    docs, failed = [], []
    try:
        for doc_id in doc_ids or [r[0] for r in conn.execute("SELECT doc_id FROM documents ORDER BY doc_id")]:
            known = conn.execute("SELECT source_path, participants_json FROM documents WHERE doc_id=?",
                                 (doc_id,)).fetchone()
            if not known:
                failed.append({"doc_id": doc_id, "error": "no such document in this store"})
                continue
            path, people = known
            try:
                rows = [r for page in extract(path) for r in page]
                if doc := plan_document(conn, doc_id, rows, json.loads(people or "[]")):
                    docs.append(doc)
            except (OSError, RuntimeError, ValueError) as exc:
                failed.append({"doc_id": doc_id, "error": f"{type(exc).__name__}: {exc}"})
    finally:
        conn.close()
    digest = hashlib.sha256(json.dumps(docs, sort_keys=True).encode()).hexdigest()[:16]
    return {"plan_id": digest, "docs": docs, "failed": failed}


def summary(plan: dict) -> dict:
    return {"plan_id": plan["plan_id"], "docs_changed": len(plan["docs"]),
            "turns_added": sum(d["splits"] for d in plan["docs"]),
            "turns_newly_unsure": sum(1 for d in plan["docs"] for t in d["new"]
                                      if t["turn_id"] is not None and REASON in (t["speaker_reason"] or "")
                                      and any(o["turn_id"] == t["turn_id"] and o["speaker_sure"] for o in d["old"])),
            "statements_emptied": sum(d["emptied"] for d in plan["docs"]),
            "failed": len(plan["failed"])}


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description="Unsplit speaker labels inside stored call turns.")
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
