"""Call audio (T-263): engine outputs to marked speaker turns, and their scoring. Model-free.

  python -m reality_engine.scripts.audio_colab_text merge --raw DIR --out DIR [options]
  python -m reality_engine.scripts.audio_colab_text refs  --pdfs DIR --out DIR
  python -m reality_engine.scripts.audio_colab_text score --turns DIR --refs DIR

No figure from audio is sure; each records only whether the engines agreed. A turn
carries a kind (operator, management, analyst) from the moderator's introductions.
See docs/CALLS_AUDIO.md.
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

from reality_engine.scripts.audio_colab_check import AUDIO_NOTE, flaw, seal

# ---------------------------------------------------------------- normalisation
UNITS = {"crores": "crore", "lakhs": "lakh", "lacs": "lakh", "lac": "lakh", "inr": "rs", "rupees": "rs",
         "rupee": "rs", "dollars": "usd", "dollar": "usd", "mn": "million", "bn": "billion", "basis": "bps",
         "percentage": "percent", "percentages": "percent", "ton": "tonne", "tons": "tonne", "tonnes": "tonne"}
FIGURE_UNITS = {"percent", "crore", "lakh", "million", "billion", "bps"}
ONES = dict(zip("zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                "sixteen seventeen eighteen nineteen".split(), range(20)))
TENS = dict(zip("twenty thirty forty fifty sixty seventy eighty ninety".split(), range(20, 100, 10)))
FILLERS = {"uh", "um", "uhm", "hmm", "mm", "er", "ah", "eh"}


def _number(tokens: list[str], i: int):
    j, total, current, used, fraction = i, 0, 0, False, ""
    while j < len(tokens):
        t = tokens[j]
        tail = current % 100
        if t in ONES and (not used or tail == 0 or (tail >= 20 and tail % 10 == 0 and 0 < ONES[t] < 10)):
            current += ONES[t]
        elif t in TENS and (not used or tail == 0):
            current += TENS[t]
        elif t == "hundred" and used:
            current = max(current, 1) * 100
        elif t == "thousand" and used:
            total, current = total + max(current, 1) * 1000, 0
        elif t == "and" and used and j + 1 < len(tokens) and (tokens[j + 1] in ONES or tokens[j + 1] in TENS):
            j += 1
            continue
        elif t == "point" and used:
            k = j + 1
            while k < len(tokens) and (tokens[k] in ONES and ONES[tokens[k]] < 10 or re.fullmatch(r"\d", tokens[k])):
                fraction += str(ONES.get(tokens[k], tokens[k]))
                k += 1
            if fraction:
                j = k
            break
        else:
            break
        used, j = True, j + 1
    if not used:
        return None
    return j, f"{total + current}.{fraction}" if fraction else str(total + current)


def prep(text: str) -> list[str]:
    s = text.lower().replace("’", "'")
    s = re.sub(r"(\d),(?=\d)", r"\1", s)
    s = re.sub(r"(\d)\s*%", r"\1 percent ", s).replace("%", " percent ")
    s = re.sub(r"\bper\s*cent\b", "percent", s)
    s = re.sub(r"\bbasis\s+points?\b", "bps", s)
    s = re.sub(r"\b([qh])\s*([1-4])\s*[-,]?\s*(?:fy\s*'?\s*(?:20)?|')(\d{2})\b", r"\1\2 fy\3", s)
    s = re.sub(r"\bfinancial\s+year\b|\bfiscal(?:\s+year)?\b", "fy", s)
    s = re.sub(r"(\d+)\s+and\s+(?:a\s+)?half\b", r"\1.5", s)
    s = re.sub(r"\bf[iy]?\s*'?(?=\d{2}\b)", "fy", s)  # "FI 26", "F 26" are how engines write FY26
    s = re.sub(r"\b([1-4])\s*q(?=\s*(?:fy|\d{2}\b|\b))", r"q\1 ", s)
    s = re.sub(r"\b20(\d{2})\s*[-\u2013]\s*(\d{2})\b", r"fy\1 \2", s)
    s = re.sub(r"\bfy\s*'?\s*(?:20)?(\d{2})\b", r"fy\1", s).replace("'", "")
    tokens = []
    for t in re.findall(r"[a-z0-9]+(?:\.[0-9]+)?", s):
        if t in FILLERS:
            continue
        for p in ([t] if re.fullmatch(r"(?:[qh][1-4]|fy\d{2})", t) else re.findall(r"[a-z]+|\d+(?:\.\d+)?", t)):
            tokens.append(UNITS.get(p, p))
    out, i = [], 0
    while i < len(tokens):
        t = tokens[i]
        if t in ("q", "h", "fy") and i + 1 < len(tokens):
            found = (i + 2, tokens[i + 1]) if tokens[i + 1].isdigit() else _number(tokens, i + 1)
            if found and len(found[1]) <= 2:
                out.append(t + found[1])
                i = found[0]
                continue
        found = _number(tokens, i) if t in ONES or t in TENS else None
        if found:
            out.append(found[1])
            i = found[0]
            continue
        out.append(t)
        i += 1
    return out


def counted_figures(tokens: list[str]) -> list[int]:
    """Numbers, units, quarters. A bare 0-4 is a count word unless a unit follows."""
    out = []
    for i, t in enumerate(tokens):
        if t in FIGURE_UNITS:
            out.append(i)
        elif re.search(r"\d", t):
            if re.fullmatch(r"[0-4]", t) and not (i + 1 < len(tokens) and tokens[i + 1] in FIGURE_UNITS):
                continue
            out.append(i)
    return out


def word_errors(ref: list[str], hyp: list[str]) -> int:
    """Word edit distance, one numpy row at a time (memory: two rows)."""
    import numpy as np
    ids = {w: n for n, w in enumerate({*ref, *hyp})}
    h = np.array([ids[w] for w in hyp], dtype=np.int32)
    base = np.arange(len(h) + 1, dtype=np.int32)
    row = base.copy()
    for i, word in enumerate(ref, 1):
        cand = np.empty_like(row)
        cand[0] = i
        cand[1:] = np.minimum(row[1:] + 1, row[:-1] + (h != ids[word]))
        row = np.minimum.accumulate(cand - base) + base
    return int(row[-1])


def blocks(a: list[str], b: list[str]):
    return difflib.SequenceMatcher(None, a, b, autojunk=False).get_matching_blocks()


def agreed(primary: list[str], other: list[str], min_block: int) -> set[int]:
    return {m.a + k for m in blocks(primary, other) if m.size >= min_block for k in range(m.size)}


# ---------------------------------------------------------------- speakers
INTRO = re.compile(r"(?i)\b(?:first|next|last|following)\s+(?:follow[- ]up\s+)?question\b|\bquestion (?:is |comes )?from\b|"
                   r"\bfrom the line of\b|\bwe have a question from\b")
MODERATOR = re.compile(r"(?i)\b(ladies and gentlemen|listen[- ]only|touch[- ]?tone|star (?:and|then) (?:one|1)|question[- ]and[- ]answer session|"
                       r"question queue|conference (?:is being|call is being) recorded|i now hand|hand(?:ing)? (?:the )?(?:conference )?over|"
                       r"closing comments)\b")
NAME = r"(?:Mr\.?\s+|Ms\.?\s+|Mrs\.?\s+|Dr\.?\s+)?((?:[A-Z][A-Za-z.'-]*)(?:\s+[A-Z][A-Za-z.'-]*){0,3})"
ASKER = re.compile(r"(?:(?i:line of|question (?:is |comes )?from|we have)\s+)" + NAME + r"(?:\s+(?i:from|with|of|at)\b)?")
BROKER = re.compile(r"(?i)\bon behalf of\b.{0,80}\b(securities|capital|broking|research|financial|equities|i welcome)\b")
ASKS = re.compile(r"(?i)\?|\b(question|wanted to|would like to|can you|could you|help us|any guidance|outlook)\b")
HANDOVER = re.compile(r"(?i:hand(?:ing)?\s+(?:the\s+)?(?:conference\s+|call\s+)?over\s+to)\s+" + NAME)


def speaker_of(words: list, segments: list) -> list[str]:
    """Each word takes the voice segment that overlaps it most, else the nearest one."""
    if not segments:
        return ["?"] * len(words)
    segments = sorted(segments)
    out, lo = [], 0
    for _, start, end in words:
        while lo < len(segments) - 1 and segments[lo][1] < start - 30:
            lo += 1
        best, score = None, None
        for a, b, who in segments[lo:]:
            if a > end + 30:
                break
            value = min(end, b) - max(start, a)
            if score is None or value > score:
                best, score = who, value
        out.append(best or segments[lo][2])
    return out


def turns_of(words: list, who: list[str]) -> list[dict]:
    who = list(who)
    for i in range(1, len(who) - 1):  # a single stray word inside one voice
        if who[i] != who[i - 1] and who[i - 1] == who[i + 1]:
            who[i] = who[i - 1]
    turns = []
    for (word, start, end), voice in zip(words, who):
        if turns and turns[-1]["cluster"] == voice:
            turns[-1]["text"] += " " + word
            turns[-1]["end"] = end
        else:
            turns.append({"cluster": voice, "start": start, "end": end, "text": word})
    return turns


def assign_kinds(turns: list[dict], known: list[str] = ()) -> None:
    hits = Counter()
    for t in turns:
        hits[t["cluster"]] += 2 * len(INTRO.findall(t["text"])) + len(MODERATOR.findall(t["text"]))
    host = hits.most_common(1)[0][0] if hits and hits.most_common(1)[0][1] >= 2 else None
    block, asker, names = 0, {}, {}
    for t in turns:
        intro = INTRO.search(t["text"])
        t["is_host"] = t["cluster"] == host or bool(intro and MODERATOR.search(t["text"]))
        if t["is_host"] and intro:
            block += 1
            found = ASKER.findall(t["text"])
            if found:
                names[block] = found[-1]
        t["block"] = block
    early, later, firsts, opened = Counter(), Counter(), Counter(), set()
    for t in turns:
        if t["is_host"]:
            continue
        if t["block"] == 0:
            early[t["cluster"]] += len(t["text"].split())
        elif t["block"] not in opened:  # the first voice after an introduction is the one asking
            opened.add(t["block"])
            firsts[t["cluster"]] += 1
            later[t["block"], t["cluster"]] = 0
        elif (t["block"], t["cluster"]) not in later:
            later[t["block"], t["cluster"]] = 1
    answers = Counter()
    for (_, c), answering in later.items():
        answers[c] += answering
    # one voice label can stand for several analysts, so speaking in many blocks is not enough
    management = {c for c, n in early.items() if n >= 30} | {c for c, n in answers.items() if n >= 2 and n > firsts[c]}
    brokers = {t["cluster"] for t in turns if t["block"] == 0 and not t["is_host"] and BROKER.search(t["text"])}
    management -= brokers  # the broker who hosts the call is an analyst, not the company
    for t in turns:
        if t["block"] and not t["is_host"] and t["cluster"] not in management | brokers:
            asker.setdefault(t["block"], t["cluster"])
    handed = {}
    for i, t in enumerate(turns[:12]):
        match = HANDOVER.search(t["text"])
        if match and i + 1 < len(turns):
            handed[turns[i + 1]["cluster"]] = match.group(1)
    order = {}
    for t in turns:
        order.setdefault(t["cluster"], len(order) + 1)
    total = defaultdict(float)
    for t in turns:
        total[t["cluster"]] += t["end"] - t["start"]
    for t in turns:
        c, reasons, name = t["cluster"], [], None
        if t["is_host"]:
            kind = "operator"
        elif c in brokers:
            kind = "analyst"
        elif c in management:
            kind, name = "management", handed.get(c)
        elif t["block"]:
            kind = "analyst"
            if asker.get(t["block"]) == c:
                name = names.get(t["block"])
            else:
                reasons.append("second_outsider_in_question")
        else:
            kind = "management"
            reasons.append("minor_opening_voice")
        if not block:
            reasons.append("no_question_introductions")
        if t["end"] - t["start"] < 2 or len(t["text"].split()) < 5:
            reasons.append("short_turn")
        if total[c] < 15:
            reasons.append("minor_voice")
        length = len(t["text"].split())
        if kind == "analyst" and (length > 120 or length > 40 and not ASKS.search(t["text"])):
            reasons.append("analyst_turn_without_question")
        if kind == "management" and t["block"] and t["text"].rstrip().endswith("?") and length > 12:
            reasons.append("management_turn_asks")
        if name and known:
            close = difflib.get_close_matches(name, known, 1, 0.8)
            name = close[0] if close else name
        t.update(kind=kind, kind_unsure=bool(reasons), unsure_reasons=reasons, speaker=name or f"speaker {order[c]}")
    for t in turns:
        del t["is_host"], t["block"]


# ---------------------------------------------------------------- merge
def mark_figures(turns: list[dict], others: list[list[str]], need: int, min_block: int) -> None:
    """A figure is `agreed` when at least `need` other engines have it in a run of `min_block` equal words.
    It is never sure."""
    stream, spans = [], []
    for t in turns:
        tokens = prep(t["text"])
        spans.append((len(stream), tokens))
        stream += tokens
    votes = Counter()
    for other in others:
        votes.update(agreed(stream, other, min_block))
    for t, (offset, tokens) in zip(turns, spans):
        # `agreed` says the engines matched; a figure heard from audio is never sure
        figures = [{"token": tokens[i], "unsure": True, "sure": False, "agreed": votes[offset + i] >= need,
                    "search_only": True, "audio_note": AUDIO_NOTE}
                   for i in counted_figures(tokens)]
        t["figures"] = figures
        t["sure"] = False
        doubtful = {f["token"] for f in figures}
        t["text_marked"] = " ".join(f"{w}[?]" if doubtful & set(prep(w)) else w for w in t["text"].split())


def merge(raw: dict, primary: str, others: list[str], diar: str, need: int, min_block: int, known=()) -> dict:
    """One sealed result to its turns, sealed again. A result without its hashes is refused."""
    if reason := flaw(raw):
        raise ValueError(reason)
    words = [w for w in raw["engines"][primary] if w[0]]
    turns = turns_of(words, speaker_of(words, raw["engines"][diar]))
    assign_kinds(turns, known)
    mark_figures(turns, [prep(" ".join(w[0] for w in raw["engines"][e])) for e in others], need, min_block)
    times = [0.0] + [t for w in words for t in w[1:]] + [raw["duration_s"]]
    for turn in turns:
        turn.update(search_only=True, audio_note=AUDIO_NOTE)
    # set here, never copied: audio text is for search, not for facts or attribution
    identity = {k: raw[k] for k in ("isin", "call_date", "call_date_note", "filed_at", "company", "sha256", "code_commit", "models",
                                     "recording_file")
                if k in raw}
    doc = {**identity, "search_only": True, "sure": False, "audio_note": AUDIO_NOTE,
            "id": raw["id"], "duration_s": raw["duration_s"], "sent_s": raw["sent_s"],
            "longest_silent_s": round(max(b - a for a, b in zip(times, times[1:])), 1),
            "primary": primary, "second": others, "diarizer": diar, "turns": turns}
    return doc | {"seal": seal(doc)}


def merge_folder(raw: Path, out: Path, primary: str, others: list[str], diar: str, need: int,
                 min_block: int) -> tuple[int, list[str]]:
    """Every call result in `raw`. A malformed one is moved aside and never stops the rest.

    `out` must hold no result yet: nothing is ever overwritten."""
    if any(out.glob("*.json")):
        raise ValueError(f"{out} already holds results; merge writes into a fresh folder")
    done, bad = 0, []
    for path in sorted(raw.glob("*.json")):
        if path.name.casefold() in ("failed.json", "duplicates.json"):
            continue
        try:
            doc = merge(json.loads(path.read_text(encoding="utf-8")), primary, others, diar, need, min_block)
            with open(out / path.name, "x", encoding="utf-8") as handle:
                handle.write(json.dumps(doc))
            done += 1
        except Exception as err:
            (raw / "_quarantine").mkdir(exist_ok=True)
            path.replace(raw / "_quarantine" / f"{path.name}.merge")
            bad.append(f"{path.name} ({type(err).__name__})")
    if bad:
        (out / "merge_rejected.txt").write_text("\n".join(bad), encoding="utf-8")
    return done, bad


# ---------------------------------------------------------------- references
NOISE = re.compile(r"(?i)^(page \d+ of \d+|\d+|cin\b.*|tel\b.*|telephone.*|e-?mail.*|website.*|https?://.*|www\..*|registered office.*)")
LABEL = re.compile(r"^([A-Z][A-Za-z.'&()\- ]{1,48}?)\s*:\s*(.*)$")
NOT_LABEL = {"subject", "ref", "encl", "note", "date", "sub", "dear", "symbol", "isin", "scrip"}
BAD_WORDS = {"to", "the", "on", "of", "and", "for", "from", "with", "coming", "moving", "now", "so", "also"}


def pdf_lines(path: Path) -> list[str]:
    import pymupdf
    broken = str.maketrans({"\u019f": "ti", "\u01a9": "tt", "\u014c": "ft"})  # ligatures some PDF fonts lose
    pages = [[" ".join(x.translate(broken).replace("\xa0", " ").split()) for x in page.get_text().splitlines() if x.strip()]
             for page in pymupdf.open(path)]
    repeats = Counter(x for page in pages for x in set(page))
    limit = max(4, len(pages) // 2)
    return [x for page in pages for x in page if not (repeats[x] >= limit and ":" not in x) and not NOISE.match(x)]


def clean_reference(turns: list[dict]) -> list[dict]:
    """Transcriber stamps and closing footnotes were never spoken."""
    for t in turns:
        text = re.sub(r"(?i)[\[(]?\b(inaudible|indiscernible|unclear)\b[\])]?[\s\[(-]*(?:\d{1,2}:\d{2}(?::\d{2})?)?[\])]?", " ", t["text"])
        t["text"] = re.split(r"(?i)\b(?:notes?\s*:\s*(?:1[.)]?\s*)?this document|this document has been edited|this is a transcription and may|disclaimer\s*:)", text)[0]
    return [t for t in turns if t["text"].strip()]


def reference_turns(lines: list[str]) -> list[dict]:
    start = next((i for i, x in enumerate(lines) if re.match(r"(?i)^(moderator|operator)\s*:", x)), None)
    if start is None:
        start = next((i for i, x in enumerate(lines) if (m := LABEL.match(x)) and len(m[2]) > 10
                      and len(m[1].split()) <= 4 and m[1].split()[0].lower() not in NOT_LABEL), None)
    if start is None:
        return []
    turns = []
    for line in lines[start:]:
        m = LABEL.match(line)
        words = set(m[1].lower().split()) if m else set()
        if m and len(m[1].split()) <= 5 and not words & BAD_WORDS and m[1].split()[0].lower() not in NOT_LABEL:
            label = " ".join(m[1].split())
            if turns and turns[-1]["speaker"].lower() == label.lower():
                turns[-1]["text"] += " " + m[2]
            else:
                turns.append({"speaker": label, "text": m[2]})
        elif turns:
            turns[-1]["text"] += " " + line
        else:
            turns.append({"speaker": "Moderator", "text": line})
    return clean_reference(turns)


def reference_kinds(turns: list[dict]) -> dict:
    """operator / management / analyst per transcript speaker; checked by eye before scoring."""
    block, seen, early = 0, defaultdict(set), Counter()
    kinds = {}
    for t in turns:
        if re.match(r"(?i)(moderator|operator)", t["speaker"]):
            kinds[t["speaker"]] = "operator"
            block += bool(INTRO.search(t["text"]))
        elif block == 0:
            early[t["speaker"]] += len(t["text"].split())
        else:
            seen[t["speaker"]].add(block)
    for speaker in {t["speaker"] for t in turns} - set(kinds):
        kinds[speaker] = "management" if early[speaker] >= 30 or len(seen[speaker]) >= 3 else "analyst"
    return kinds


# ---------------------------------------------------------------- scoring
def score_call(doc: dict, ref: dict) -> dict:
    ref_tokens, ref_speaker = [], []
    for t in ref["turns"]:
        tokens = prep(t["text"])
        ref_tokens += tokens
        ref_speaker += [t["speaker"]] * len(tokens)
    hyp, owner, unsure = [], [], {}
    for n, t in enumerate(doc["turns"]):
        tokens = prep(t["text"])
        for figure, i in zip(t["figures"], counted_figures(tokens)):
            unsure[len(hyp) + i] = not figure["agreed"]
        hyp += tokens
        owner += [n] * len(tokens)
    match = {m.b + k: m.a + k for m in blocks(ref_tokens, hyp) for k in range(m.size)}
    anchors = sorted(match)
    figures = {"figures": len(unsure), "marked": sum(unsure.values()), "unmarked": 0, "wrong": 0, "wrong_strict": 0,
               "examples": []}
    for i, doubtful in unsure.items():
        if doubtful:
            continue
        figures["unmarked"] += 1
        if i in match:
            continue
        figures["wrong_strict"] += 1
        near = min((a for a in anchors if abs(a - i) <= 12), key=lambda a: abs(a - i), default=None)
        at = match[near] + i - near if near is not None else None
        if at is None or hyp[i] not in ref_tokens[max(0, at - 8):at + 9]:
            figures["wrong"] += 1
            figures["examples"].append(" ".join(hyp[max(0, i - 5):i + 4]))
    per_turn = defaultdict(Counter)
    for i, r in match.items():
        per_turn[owner[i]][ref_speaker[r]] += 1
    speakers = {"turns": len(doc["turns"]), "marked": sum(t["kind_unsure"] for t in doc["turns"]),
                "scored": 0, "wrong": 0, "scored_words": 0, "wrong_words": 0, "named": 0, "named_wrong": 0}
    for n, t in enumerate(doc["turns"]):
        count = per_turn.get(n)
        if t["kind_unsure"] or not count or sum(count.values()) < 3:
            continue
        who = count.most_common(1)[0][0]
        words = sum(count.values())
        speakers["scored"] += 1
        speakers["scored_words"] += words
        if t["kind"] != ref["kinds"].get(who, "analyst"):
            speakers["wrong"] += 1
            speakers["wrong_words"] += words
        if not t["speaker"].startswith("speaker "):
            speakers["named"] += 1
            a, b = t["speaker"].lower().split(), who.lower().split()
            speakers["named_wrong"] += not ({a[0], a[-1]} & {b[0], b[-1]}
                                            or difflib.SequenceMatcher(None, " ".join(a), " ".join(b)).ratio() >= 0.8)
    return {"id": doc["id"], "hours": round(doc["duration_s"] / 3600, 3), "ref_words": len(ref_tokens),
            "errors": word_errors(ref_tokens, hyp), "covered": round(doc["sent_s"] / doc["duration_s"], 4),
            "longest_silent_s": doc["longest_silent_s"], "figures": figures, "speakers": speakers}


def agreed_against_reference(ref_tokens: list[str], engines: list[list[str]]) -> int:
    """Words where every engine says the same thing and the transcript differs: editing, not mishearing."""
    spans = []
    for tokens in engines:
        ops = difflib.SequenceMatcher(None, ref_tokens, tokens, autojunk=False).get_opcodes()
        spans.append({(i1, i2, tuple(tokens[j1:j2])) for tag, i1, i2, j1, j2 in ops if tag != "equal"})
    return sum(max(i2 - i1, len(said)) for i1, i2, said in set.intersection(*spans))


def total(scores: list[dict]) -> dict:
    add = lambda *path: sum(s[path[0]] if len(path) == 1 else s[path[0]][path[1]] for s in scores)
    return {"calls": len(scores), "hours": round(add("hours"), 2),
            "word_error_per_100": round(100 * add("errors") / add("ref_words"), 2),
            "figures_marked": f"{add('figures', 'marked')}/{add('figures', 'figures')}",
            "unmarked_figures_wrong": f"{add('figures', 'wrong')}/{add('figures', 'unmarked')}",
            "unmarked_figures_wrong_strict": f"{add('figures', 'wrong_strict')}/{add('figures', 'unmarked')}",
            "turns_marked": f"{add('speakers', 'marked')}/{add('speakers', 'turns')}",
            "unmarked_kind_wrong": f"{add('speakers', 'wrong')}/{add('speakers', 'scored')}",
            "unmarked_kind_wrong_words": f"{add('speakers', 'wrong_words')}/{add('speakers', 'scored_words')}",
            "named_wrong": f"{add('speakers', 'named_wrong')}/{add('speakers', 'named')}"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["merge", "refs", "score"])
    parser.add_argument("--raw", type=Path)
    parser.add_argument("--pdfs", type=Path)
    parser.add_argument("--turns", type=Path)
    parser.add_argument("--refs", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--primary", default="cohere")
    parser.add_argument("--second", default="whisper,parakeet")
    parser.add_argument("--diarizer", default="nemotron")
    parser.add_argument("--need", type=int, default=2)
    parser.add_argument("--min-block", type=int, default=3)
    args = parser.parse_args()
    if args.out:
        args.out.mkdir(parents=True, exist_ok=True)
    if args.command == "merge":
        done, bad = merge_folder(args.raw, args.out, args.primary, args.second.split(","), args.diarizer,
                                 args.need, args.min_block)
        print(f"merged {done}, quarantined {len(bad)}: {', '.join(bad)}")
        if bad:
            sys.exit(2)
    elif args.command == "refs":
        for path in sorted(args.pdfs.glob("*.pdf")):
            turns = reference_turns(pdf_lines(path))
            doc = {"turns": turns, "kinds": reference_kinds(turns)}
            (args.out / f"{path.stem}.json").write_text(json.dumps(doc, indent=1), encoding="utf-8")
            print(path.stem, len(turns), "turns", sum(len(t["text"].split()) for t in turns), "words", doc["kinds"])
    else:
        scores = []
        for path in sorted(args.turns.glob("*.json")):
            ref = args.refs / path.name
            if ref.exists():
                scores.append(score_call(json.loads(path.read_text(encoding="utf-8")),
                                         json.loads(ref.read_text(encoding="utf-8"))))
        for s in scores:
            print(json.dumps(total([s]) | {"id": s["id"], "covered": s["covered"], "silent_s": s["longest_silent_s"]}))
        print("TOTAL", json.dumps(total(scores)))
        if args.out:
            (args.out / "scores.json").write_text(json.dumps({"total": total(scores), "calls": scores}, indent=1),
                                                  encoding="utf-8")


if __name__ == "__main__":
    main()
