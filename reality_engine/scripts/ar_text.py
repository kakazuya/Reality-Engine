"""Fetch, cache, and search the verbatim text layer of annual-report PDFs.

PDFs stream from Drive into memory (``rclone cat``), are SHA-256 checked against
``ar_docs.sha256``, and never touch disk. Text blocks are ordered safely (never
``sort=True``) and cached as zlib JSON under ``AR_TEXT_CACHE`` (500 MB LRU cap).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import time
import zlib
from collections import Counter
from pathlib import Path
from typing import Callable

from reality_engine import config, raw_store
from reality_engine.db.readonly import connect_ro

DEFAULT_CACHE = "D:/RealityEngine/controller/command/ar_text_cache"
DEFAULT_LOCATIONS = "D:/RealityEngine/drive_index/doc_locations.db"
MAX_CACHE_BYTES, FETCH_TIMEOUT_S, ZLIB_LEVEL, CACHE_FORMAT, STALE_TMP_S = 500 * 1024 * 1024, 120, 6, 3, 3600
_MIN_PASSAGE, _MAX_PASSAGE, _MAX_CLAUSE, _MAX_EXTENDED = 400, 900, 2400, 3600

STOPWORDS = frozenset(
    "a an and are as at by did do does for from had has have how in is it its many much of on "
    "or that the their there this to was were what when which who with company".split()
)
_TOKEN_RE = re.compile(r"\d+(?:\.\d+)+|\d+[a-z]?-[a-z]{1,3}(?![a-z0-9-])|[a-z0-9]+")
_DEHYPHEN_RE = re.compile(r"([A-Za-z])-[ \t]*\r?\n[ \t]*([a-z])")
_CARO_ROMANS = ("i", "ii", "iii", "iv", "v", "vi", "vii", "viii", "ix", "x", "xi",
                "xii", "xiii", "xiv", "xv", "xvi", "xvii", "xviii", "xix", "xx", "xxi")
_CARO_POS = {r: i for i, r in enumerate(_CARO_ROMANS, 1)}
_CARO_ALT = "|".join(reversed(_CARO_ROMANS))
_CARO_MARKER_RE = re.compile(
    rf"(?:3[ \t]*[.)]?[ \t]*)?(?:\(({_CARO_ALT})\)[ \t\x07]*|({_CARO_ALT})[.)][ \t\x07]+)"
    r"(?:(?=[A-Z(\[\x27\"\u201c]|[a-f][ \t]*[.)])|\r?\n[ \t\x07]*(?:\([a-f]\)|[a-f][.)]|[A-Z]))", re.I,
)
_CARO_HEAD_RE = re.compile(
    r"companies\s*\(\s*auditor[\x27\u2018\u2019]?s?\s+report\s*\)\s+order|\bcaro\b[,\s]*20(?:16|20|23|24|25)|"
    rf"clause\s+3\s*\(\s*(?:{_CARO_ALT})\s*\)(?:\s*\([a-z0-9]+\))?\s+of\s+the\s+order", re.I,
)
_ANNEX_LEGAL_RE = re.compile(
    r"annexure.{0,60}independent\s+auditor|report\s+on\s+other\s+legal\s+and\s+regulatory\s+requirements", re.I)
_CONTD_RE = re.compile(r"\(\s*contd?\.?\s*\)|\bcontinued\b", re.I)
_NEW_SECTION_RE = re.compile(
    # a heading starts with a capital; a table line such as "balance sheet date - Others" is not one
    r"^\s*(?=(?-i:[A-Z]))(?:standalone\s+|consolidated\s+)?(?:balance\s+sheet(?!\s+date)|statement\s+of\s+(?:profit\s+and\s+loss|"
    r"cash\s+flows|changes\s+in\s+equity)|(?:board|directors)[\x27\u2018\u2019]?s?\s+report|corporate\s+"
    r"(?:governance|social\s+responsibility)|management\s+discussion|business\s+responsibility|"
    r"internal\s+financial\s+controls|notice\b|glossary\b|form\s+(?:aoc-1|no\.))", re.I | re.M,
)
_AUDITOR_ONLY_RE = re.compile(r"independent\s+auditor[\x27\u2018\u2019]?s?\s+report", re.I)
# Strictly line-start anchored heading patterns: words inside a sentence never count.
_BASIS_HEADING_RES = (
    re.compile(r"^(?:annexure\b.{0,120}?auditor[\x27\u2018\u2019]?s?\s+report|independent\s+auditor"
               r"[\x27\u2018\u2019]?s?\s+report).{0,120}?\b(standalone|consolidated)\b", re.I | re.S),
    re.compile(r"^(?:notes\s+(?:to|forming\s+part\s+of)|forming\s+part\s+of|report\s+on\s+the\s+audit\s+of)"
               r"\s+(?:the\s+)?(?:audited\s+)?(standalone|consolidated)\s+financial\s+statements", re.I | re.S),
    re.compile(r"^(standalone|consolidated)\s+(?:balance\s+sheet|statement\s+of|financial\s+statements?|"
               r"cash\s+flows?|ind\s*as\s+financial\s+statements?)\b", re.I),
)
_ANNEX_REF_BASIS_RE = re.compile(
    r"^referred\s+to\s+in\s+paragraph\b.{0,160}?\b(standalone|consolidated)\s+financial\s+statements", re.I | re.S)
_TAB_NAV_RE = re.compile(r"\b(overview|statutory\s+reports|financial\s+statements|standalone|consolidated)\b", re.I)
_KEEP_RUNNING_RE = re.compile(
    r"^(?:notes\b|forming\s+part\b|standalone\b|consolidated\b|annexure\b|independent\s+auditor|"
    r"\(?all\s+amounts\b|particulars\b|total\b|description\b)", re.I)
_BARE_PNUM_RE = re.compile(r"^\s*(?:[A-Z]-?)?\d{1,4}\s*$")
_SENT_END_RE = re.compile(r"(?<=[.!?])[ \t\r\n]+(?=[A-Z0-9(\"\x27\u201c])")
_PARA_BREAK_RE = re.compile(r"\n{2,}")
_EXCEPT_RE = re.compile(
    r"(?:except\s+(?:the\s+following|as\s+(?:follows|below|under|detailed|stated|mentioned|given|disclosed|set\s+out)"
    r"|for\s+the\s+following)|other\s+than\s+(?:the\s+following|as\s+(?:follows|below|under))|"
    r"details\s+(?:are\s+)?(?:as\s+)?(?:follows|below|under|given\s+below)|"
    r"following\s+(?:are\s+)?(?:the\s+)?(?:details|exceptions|cases|instances|dues|properties)|"
    r"as\s+(?:follows|below|under))[:.\s]*$", re.I)
_EXCEPT_INSIDE_RE = re.compile(
    r"except\s+(?:the\s+following|as\s+(?:follows|below|under)|for\s+the\s+following)|"
    r"details\s+(?:are\s+)?(?:as\s+)?follows|as\s+follows\s*:", re.I)
_TOC_DOTS_RE = re.compile(r"\.{4,}\s*\d+\s*$")
_SUFFIXES = frozenset(
    " s es ed d ing ings er ers or ors ar ation ations ition itions tion tions sion sions "
    "ication ications ization isation ize ise ized ised izing ising izes ises ment ments "
    "ness ity ities al als ally ly able ible ance ances ence ences ancy ency ant ent e y "
    "ie ies ied ying ory ary ive ative itive ous ful less est en ish ration rations".split(" ")
)
_QUI_PAIRS = frozenset({("re", "sition"), ("sition", "re"), ("ring", "sition"), ("sition", "ring"),
                        ("re", "sitions"), ("sitions", "re"), ("ring", "sitions"), ("sitions", "ring")})


class TextFetchError(RuntimeError):
    """Raised when report text cannot be fetched, verified, or decoded (refusal, never not-found)."""


# ---------------------------------------------------------------- fetch & cache
def cache_dir() -> Path:
    return Path(os.environ.get("AR_TEXT_CACHE") or DEFAULT_CACHE)


def cache_path(doc_id: int, folder: Path | None = None) -> Path:
    return (folder or cache_dir()) / f"{int(doc_id)}.zlib"


def _rclone_exe() -> str:
    if found := shutil.which("rclone"):
        return found
    winget = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\rclone.exe")
    if Path(winget).is_file():
        return winget
    raise TextFetchError("rclone executable not found on PATH or WinGet Links")


def rclone_cmd(drive_path: str, exe: str | None = None) -> list[str]:
    clean = str(drive_path or "").strip().lstrip("/")
    if not clean:
        raise TextFetchError("empty Drive path")
    binary, (top, _, rest) = exe or _rclone_exe(), clean.partition("/")
    if top == raw_store.ARCH17_TOP:
        if not rest:
            raise TextFetchError(f"incomplete arch17 Drive path: {drive_path!r}")
        return [binary, "cat", f"{raw_store.ARCH17_REMOTE}{rest}",
                f"--drive-root-folder-id={raw_store.ARCH17_ROOT_ID}"]
    return [binary, "cat", f"{raw_store.ARCHIVE}/{clean}"]


def doc_meta(doc_id: int) -> tuple[str, str]:
    """Return ``(drive_path, sha256)`` for an annual report ``doc_id``."""
    def _one(path: Path, what: str, sql: str, timeout: int):
        if not path.is_file():
            raise TextFetchError(f"{what} not found: {path}")
        try:
            con = connect_ro(path, timeout_s=timeout)
            try:
                return con.execute(sql, (doc_id,)).fetchone()
            finally:
                con.close()
        except (sqlite3.Error, OSError) as exc:
            raise TextFetchError(f"could not read {what} for doc {doc_id}: {exc}") from exc

    facts_p = Path(os.environ.get("AR_FACTS_DB") or (config.DATA_DIR / "ar_facts.db"))
    locs_p = Path(os.environ.get("AR_LOCATIONS_DB") or DEFAULT_LOCATIONS)
    row = _one(facts_p, "annual report facts database", "SELECT sha256 FROM ar_docs WHERE doc_id=?", 30)
    if not row or not row[0]:
        raise TextFetchError(f"no sha256 recorded in ar_docs for doc {doc_id}; cannot verify PDF")
    loc = _one(locs_p, "Drive locations database",
               "SELECT drive_path FROM doc_location WHERE source_table='corporate_documents' AND doc_id=?", 15)
    if not loc or not loc[0]:
        raise TextFetchError(f"no Drive path recorded for doc {doc_id}")
    return str(loc[0]).strip(), str(row[0]).strip().lower()


def fetch_pdf(drive_path: str, timeout_s: int = FETCH_TIMEOUT_S) -> bytes:
    """Stream a PDF from Drive into memory via ``rclone cat`` (never writes to disk)."""
    try:
        proc = subprocess.run(rclone_cmd(drive_path), capture_output=True, timeout=timeout_s,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired as exc:
        raise TextFetchError(f"Drive fetch timed out after {timeout_s}s for {drive_path}") from exc
    except OSError as exc:
        raise TextFetchError(f"Drive fetch could not start rclone for {drive_path}: {exc}") from exc
    if proc.returncode != 0:
        err = (proc.stderr or b"").decode("utf-8", errors="replace").strip()[:300]
        raise TextFetchError(f"Drive fetch failed (rclone exit {proc.returncode}) for {drive_path}" + (f": {err}" if err else ""))
    if not proc.stdout:
        raise TextFetchError(f"Drive fetch returned empty PDF for {drive_path}")
    return proc.stdout


def _order_columns(band: list[tuple]) -> list[tuple]:
    """Order a band column-by-column when vertical gutters cleanly separate prose columns."""
    prose = [b for b in band if len(b[4]) >= 15]
    merged: list[list[float]] = []
    if len(prose) >= 2:
        for x0, x1 in sorted((b[0], b[2]) for b in prose):
            if merged and x0 <= merged[-1][1] + 2.0:
                merged[-1][1] = max(merged[-1][1], x1)
            else:
                merged.append([x0, x1])
    if len(merged) >= 2 and all(s1 - e0 >= 5.0 for (_, e0), (s1, _) in zip(merged, merged[1:])):
        cols: list[list[tuple]] = [[] for _ in merged]
        ok = True
        for b in band:
            cx = (b[0] + b[2]) / 2.0
            idx = next((i for i, (gx0, gx1) in enumerate(merged) if gx0 - 10.0 <= cx <= gx1 + 10.0), None)
            if idx is None or b[0] < merged[idx][0] - 12.0 or b[2] > merged[idx][1] + 12.0:
                ok = False; break
            cols[idx].append(b)
        nonempty = [c for c in cols if c]
        if (ok and len(nonempty) >= 2
                and sum(1 for c in nonempty if len(t := " ".join(b[4] for b in c)) >= 60
                        and sum(ch.isalpha() for ch in t) / len(t) >= 0.52) >= 2
                and any(min(max(b[3] for b in a), max(b[3] for b in b_)) > max(min(b[1] for b in a), min(b[1] for b in b_))
                        for a, b_ in zip(nonempty, nonempty[1:]))):
            return [b for c in nonempty for b in sorted(c, key=lambda x: (x[1], x[0]))]
    # No clean column split: keep stream order if any blocks sit side-by-side; else vertical (y0, x0)
    side_by_side = any(
        a[1] < b[3] - 2.0 and b[1] < a[3] - 2.0 and (a[2] <= b[0] + 5.0 or b[2] <= a[0] + 5.0)
        for i, a in enumerate(band) for b in band[i + 1:]
    )
    return band if side_by_side else sorted(band, key=lambda x: (x[1], x[0]))


def _order_region(blocks: list[tuple], width: float) -> list[tuple]:
    ordered, band = [], []
    for b in sorted(blocks, key=lambda x: (x[1], x[0])):
        if b[2] - b[0] >= width * 0.65:
            ordered.extend(_order_columns(sorted(band, key=lambda x: x[5]))) if band else None
            band = []
            ordered.append(b)
        else:
            band.append(b)
    if band:
        ordered.extend(_order_columns(sorted(band, key=lambda x: x[5])))
    return ordered


def _extract_page_text(page) -> str:
    raw = [(float(b[0]), float(b[1]), float(b[2]), float(b[3]), str(b[4]).strip(), int(b[5]))
           for b in page.get_text("blocks") if b[6] == 0 and str(b[4]).strip()]
    if not raw:
        return ""
    width, height = float(page.rect.width or 595.0), float(page.rect.height or 842.0)
    if width > height * 1.2:
        mid = width / 2.0
        lp = [b for b in raw if (b[0] + b[2]) / 2.0 < mid and b[2] <= mid + 14.0]
        rp = [b for b in raw if (b[0] + b[2]) / 2.0 >= mid and b[0] >= mid - 14.0]
        sp = [b for b in raw if b not in lp and b not in rp]
        if lp and rp and len(sp) <= 2:
            rp_n = [(b[0] - mid, b[1], b[2] - mid, b[3], b[4], b[5]) for b in rp]
            return "\n\n".join(b[4] for b in _order_region(lp, mid) + _order_region(rp_n, mid)
                               + sorted(sp, key=lambda x: (x[1], x[0])))
    return "\n\n".join(b[4] for b in _order_region(raw, width))


def extract_pages(pdf_bytes: bytes) -> list[str]:
    import pymupdf
    try:
        with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
            return [_extract_page_text(page) for page in doc]
    except Exception as exc:
        raise TextFetchError(f"could not extract text layer from PDF: {exc}") from exc


def prune_cache(folder: Path, max_bytes: int = MAX_CACHE_BYTES, keep: Path | None = None,
                stale_tmp_s: int = STALE_TMP_S) -> int:
    if not folder.is_dir():
        return 0
    now = time.time()
    for tmp in folder.glob("*.tmp"):
        try:
            if now - tmp.stat().st_mtime > stale_tmp_s:
                tmp.unlink()
        except OSError:
            pass
    entries, total, keep_res = [], 0, keep.resolve() if keep is not None else None
    for path in folder.glob("*.zlib"):
        try:
            st = path.stat()
            total += st.st_size
            entries.append((st.st_mtime, st.st_size, path))
        except OSError:
            pass
    for _mtime, size, path in sorted(entries):
        if total <= max_bytes:
            break
        if keep_res is None or path.resolve() != keep_res:
            try:
                path.unlink()
                total -= size
            except OSError:
                pass
    return total


def _read_cache(path: Path, expected_sha: str) -> list[str] | None:
    if not path.is_file():
        return None
    try:
        p = json.loads(zlib.decompress(path.read_bytes()).decode("utf-8"))
        if isinstance(p, dict) and p.get("v") == CACHE_FORMAT and p.get("sha256") == expected_sha and isinstance(p.get("pages"), list):
            try:
                os.utime(path, None)
            except OSError:
                pass
            return [str(x) for x in p["pages"]]
    except Exception:
        pass
    return None


def _write_cache(path: Path, doc_id: int, expected_sha: str, page_texts: list[str],
                 max_bytes: int = MAX_CACHE_BYTES) -> int:
    folder = path.parent
    folder.mkdir(parents=True, exist_ok=True)
    blob = zlib.compress(json.dumps(
        {"v": CACHE_FORMAT, "doc_id": int(doc_id), "sha256": expected_sha, "pages": page_texts},
        ensure_ascii=False, separators=(",", ":")).encode("utf-8"), level=ZLIB_LEVEL)
    tmp = folder / f".{int(doc_id)}.{os.getpid()}.{time.monotonic_ns()}.tmp"
    try:
        tmp.write_bytes(blob)
        os.replace(tmp, path)
    except OSError as exc:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise TextFetchError(f"could not write text cache {path}: {exc}") from exc
    prune_cache(folder, max_bytes=max_bytes, keep=path)
    return len(blob)


def pages(doc_id: int, *, drive_path: str | None = None, sha256: str | None = None,
          fetcher: Callable[[str], bytes] | None = None, max_cache_bytes: int = MAX_CACHE_BYTES) -> list[str]:
    """Return verbatim text of every page of report ``doc_id`` (v3 zlib cache + SHA-256 check)."""
    if drive_path is None or sha256 is None:
        mp, ms = doc_meta(doc_id)
        drive_path, sha256 = (mp if drive_path is None else drive_path), (ms if sha256 is None else sha256.strip().lower())
    else:
        sha256 = sha256.strip().lower()
    if not sha256:
        raise TextFetchError(f"no sha256 provided for doc {doc_id}; cannot verify PDF")
    target = cache_path(doc_id)
    if (cached := _read_cache(target, sha256)) is not None:
        return cached
    pdf_bytes = (fetcher or fetch_pdf)(drive_path)
    if (actual_sha := hashlib.sha256(pdf_bytes).hexdigest().lower()) != sha256:
        raise TextFetchError(f"SHA-256 mismatch for doc {doc_id}: expected {sha256[:12]}..., got {actual_sha[:12]}...")
    page_texts = extract_pages(pdf_bytes)
    _write_cache(target, doc_id, sha256, page_texts, max_bytes=max_cache_bytes)
    return page_texts


# ---------------------------------------------------------------- tokens & word forms
def _plural_stem(w: str) -> str:
    if len(w) > 4 and w.endswith("ies"):
        return w[:-3] + "y"
    if len(w) > 4 and w.endswith(("sses", "ches", "shes", "xes")):
        return w[:-2]
    return w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith(("ss", "us", "is")) else w


def _raw_tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(str(text or "").lower())


def _is_word_form(q: str, d: str) -> bool:
    if len(q) < 5 or len(d) < 5 or not q.isalpha() or not d.isalpha():
        return False
    k = 0
    while k < min(len(q), len(d)) and q[k] == d[k]:
        k += 1
    return k >= 5 and ((q[k:], d[k:]) in _QUI_PAIRS or (q[k:] in _SUFFIXES and d[k:] in _SUFFIXES))


def _norm_with_map(text: str) -> tuple[str, list[int] | None]:
    matches = list(_DEHYPHEN_RE.finditer(text))
    if not matches:
        return text, None
    out, pos, cursor = [], [], 0
    for m in matches:
        out.extend((text[cursor:m.start()], m.group(1), m.group(2)))
        pos.extend((*range(cursor, m.start()), m.start(1), m.start(2)))
        cursor = m.end()
    out.append(text[cursor:])
    pos.extend((*range(cursor, len(text)), len(text)))
    return "".join(out), pos


def _raw_span(pos_map: list[int] | None, s: int, e: int) -> tuple[int, int]:
    if pos_map is None:
        return s, e
    rs = pos_map[min(max(0, s), len(pos_map) - 1)]
    return rs, max(rs, pos_map[min(max(0, e), len(pos_map) - 1)])


def _match_tokens(text: str) -> list[str]:
    norm, pm = _norm_with_map(text)
    return _raw_tokens(norm) + (_raw_tokens(text) if pm is not None else [])


def _rt_entries(value) -> list[str]:
    out = []
    for item in ([] if value is None else (value if isinstance(value, (list, tuple)) else [value])):
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, (list, tuple)):
            if s := " ".join(str(x).strip() for x in item if str(x).strip()):
                out.append(s)
        elif not isinstance(item, str):
            raise ValueError("words and any_of must be text or lists of text")
    return out


def _term_lists(entries: list[str]) -> list[str]:
    return list(dict.fromkeys(t for e in entries for t in _raw_tokens(e) if t not in STOPWORDS))


def _build_matchers(terms: list[str], vocab: set[str]) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
    exact_map, form_map = {}, {}
    for t in terms:
        ps = t if ("." in t or "-" in t) else _plural_stem(t)
        exact = {w for w in vocab if w == t or (not ("." in w or "-" in w) and _plural_stem(w) == ps)}
        exact_map[t] = exact
        form_map[t] = {w for w in vocab if w not in exact and _is_word_form(t, w)} if len(t) >= 5 and t.isalpha() else set()
    return exact_map, form_map


def _phrase_regex(phrase: str) -> re.Pattern | None:
    toks = _raw_tokens(phrase)
    if len(toks) < 2:
        return None
    parts = [re.escape(t) if ("." in t or "-" in t) else (
        re.escape(t[:5]) + r"[a-z]*" if len(t) >= 5 and t.isalpha() else
        re.escape(_plural_stem(t)) + r"[a-z]{0,3}" if len(t) >= 4 else re.escape(t)) for t in toks]
    return re.compile(r"(?<![a-z0-9])" + r"(?:[\s,;:–—\-/()]+)".join(parts) + r"(?![a-z0-9])", re.I)


# ---------------------------------------------------------------- running lines, structure & clauses
def _is_tab_bar(text: str) -> bool:
    tl = text.lower()
    if "standalone" in tl and "consolidated" in tl:
        return True
    nav = {m.lower() for m in _TAB_NAV_RE.findall(text)}
    return len(nav) >= 2 and (bool(re.search(r"[|•>]", text)) or ("overview" in nav and "\n" in text) or ("statutory reports" in nav and "\n" in text))


def _norm_running(line: str) -> str:
    s = re.sub(r"\s+", " ", line).strip().lower()
    if not s or re.search(r"\d,\d", s) or _KEEP_RUNNING_RE.search(s):
        return ""
    if _BARE_PNUM_RE.match(line):
        return "#" if re.search(r"[a-z]", s) else ""
    s = re.sub(r"\b\d{1,4}\b", "#", re.sub(r"\b\d{4}[-–]\d{2,4}\b", "#-#", s))
    return s if sum(ch.isalpha() for ch in s) >= 3 else ""


def _running_lines(page_texts: list[str]) -> tuple[set[str], bool]:
    counts, pnum_pages = Counter(), 0
    for text in page_texts:
        lns = [ln.strip() for ln in text.splitlines() if ln.strip()]
        if lns:
            pnum_pages += int(bool(_BARE_PNUM_RE.match(lns[0]) or _BARE_PNUM_RE.match(lns[-1])))
            counts.update({n for ln in (lns[:3] + lns[-3:]) if (n := _norm_running(ln))})
    return {k for k, v in counts.items() if v >= 5}, pnum_pages >= 5


def _strip_running(text: str, running: set[str], strip_edge_pnum: bool) -> str:
    if not running and not strip_edge_pnum:
        return text
    blocks = []
    for blk in _PARA_BREAK_RE.split(text):
        lns = [ln for ln in blk.splitlines() if ln.strip()]
        flags = [bool((n := _norm_running(ln)) and n in running) for ln in lns]
        kept = [ln for i, ln in enumerate(lns) if not flags[i] and not (
            _BARE_PNUM_RE.match(ln) and ((i > 0 and flags[i - 1]) or (i + 1 < len(lns) and flags[i + 1])))]
        if kept:
            blocks.append("\n".join(kept))
    if strip_edge_pnum:
        for idx, cut in ((0, slice(1, None)), (-1, slice(None, -1))):
            if blocks and _BARE_PNUM_RE.match((ls := blocks[idx].splitlines())[idx]):
                rem = "\n".join(ls[cut])
                if rem:
                    blocks[idx] = rem
                else:
                    blocks.pop(idx)
    return "\n\n".join(blocks)


def _page_heading(text: str, running: set[str]) -> str | None:
    for blk in _PARA_BREAK_RE.split(text)[:6]:
        for ln in blk.splitlines():
            s = ln.strip()
            if (s and len(s) <= 160 and not _is_tab_bar(s) and not _BARE_PNUM_RE.match(s)
                    and not ((n := _norm_running(s)) and n in running)
                    and not s[0].islower() and s[0] not in "(*•-"
                    and not re.match(r"^(?:referred\s+to|http)", s, re.I)
                    and not _CARO_MARKER_RE.match(s) and not s.endswith((",", ";"))
                    and sum(ch.isalpha() for ch in s) >= 3):
                return s
    return None


def _heading_basis(text: str, running: set[str]) -> tuple[str | None, str | None]:
    raw_lines = [ln.strip() for ln in text.splitlines()[:20] if ln.strip()]
    bare_st = any(re.fullmatch(r"standalone\s+financial\s+statements?", ln, re.I) for ln in raw_lines)
    bare_co = any(re.fullmatch(r"consolidated\s+financial\s+statements?", ln, re.I) for ln in raw_lines)
    split_tab = bare_st and bare_co
    blocks = []
    for blk in _PARA_BREAK_RE.split(text)[:8]:
        if _is_tab_bar(blk):
            continue
        lns = [ln.strip() for ln in blk.splitlines()
               if ln.strip() and not _is_tab_bar(ln) and not _BARE_PNUM_RE.match(ln)
               and not (split_tab and re.fullmatch(r"(?:standalone|consolidated)\s+financial\s+statements?", ln, re.I))
               and not ((n := _norm_running(ln)) and n in running)]
        if lns:
            blocks.append(" ".join(lns[:3])[:260])
    has_annex, found = any(re.match(r"^annexure\b", b, re.I) for b in blocks[:3]), []
    for idx, b in enumerate(blocks[:6]):
        for pi, pat in enumerate(_BASIS_HEADING_RES):
            if m := pat.match(b):
                found.append((m.group(1).lower(), "annex" if pi == 0 else ("notes" if pi == 1 else "stmt")))
                break
        else:
            if has_annex and idx < 4 and (m := _ANNEX_REF_BASIS_RE.match(b)):
                found.append((m.group(1).lower(), "annex"))
    vals = {v for v, _ in found}
    return (None, None) if not vals else ((next(iter(vals)), found[0][1]) if len(vals) == 1 else ("ambiguous", None))


def _iter_caro_markers(text: str):
    pos = 0
    for line in text.splitlines(keepends=True):
        if not _TOC_DOTS_RE.search(line):
            lead = len(line) - len(line.lstrip(" \t"))
            seen = set()
            for st in [lead] + [gm.end() for gm in re.finditer(r"   +|\t", line) if lead != gm.end() < len(line)]:
                if st not in seen:
                    seen.add(st)
                    if m := _CARO_MARKER_RE.match(text, pos + st):
                        rom = (m.group(1) or m.group(2)).lower()
                        yield pos + st, rom, _CARO_POS[rom]
        pos += len(line)


def _page_structure(raw_pages: list[str], running: set[str]):
    bases, caro_flags, caro_reset, headings = [], [], [], []
    cur_basis, basis_kind, in_caro, caro_ttl = None, None, False, 0
    for text in raw_pages:
        head = text[:1600]
        hb, hkind = _heading_basis(head, running)
        headings.append(_page_heading(head, running))
        norm_top, _ = _norm_with_map(head[:600])
        norm_scan, _ = _norm_with_map(text[:3500])
        is_ifc = bool(re.search(r"internal\s+financial\s+controls", norm_top, re.I))
        is_new_sec = bool(_NEW_SECTION_RE.search(norm_top))
        is_plain_aud = bool(_AUDITOR_ONLY_RE.search(norm_top)) and "annexure" not in norm_top.lower()
        markers = list(_iter_caro_markers(text))
        is_caro_start = (not is_ifc) and (bool(_CARO_HEAD_RE.search(norm_scan))
                                          or (bool(_ANNEX_LEGAL_RE.search(norm_scan[:1800])) and len(markers) >= 2))
        if hb == "ambiguous":
            cur_basis, basis_kind = None, None
        elif hb in ("standalone", "consolidated"):
            cur_basis, basis_kind = hb, hkind
        elif is_new_sec or is_plain_aud or (basis_kind != "annex" and not in_caro):
            cur_basis, basis_kind = None, None
        reset_here = False
        if is_ifc:
            in_caro, caro_ttl = False, 0
            if hb is None:
                cur_basis, basis_kind = None, None
        elif is_caro_start:
            reset_here, in_caro, caro_ttl = (not _CONTD_RE.search(norm_top) or not in_caro), True, 8
        elif in_caro:
            if is_new_sec and not markers:
                in_caro, caro_ttl = False, 0
            else:
                caro_ttl = max(caro_ttl - 1, 3) if markers else caro_ttl - 1
                in_caro = caro_ttl > 0
        bases.append(cur_basis); caro_flags.append(in_caro); caro_reset.append(reset_here)
    return bases, caro_flags, caro_reset, headings


def _needs_extension(text: str) -> bool:
    s = text.rstrip()
    return bool(s) and (s.endswith(":") or bool(_EXCEPT_RE.search(s[-140:])))


def _has_list_marker(text: str) -> bool:
    return _needs_extension(text) or bool(_EXCEPT_INSIDE_RE.search(text))


def _clean_clause_label(txt: str, label: str | None) -> str | None:
    return None if (not label or any(off > 5 and pos >= 4 for off, _r, pos in _iter_caro_markers(txt))) else label


def _caro_clauses(page_texts: list[str], caro_flags: list[bool], caro_reset: list[bool],
                  bases: list[str | None]) -> dict[int, list[dict]]:
    out, last_idx, open_clause, open_basis = {}, 0, None, None
    for pi, text in enumerate(page_texts):
        if not caro_flags[pi]:
            last_idx, open_clause, open_basis = 0, None, None
            continue
        if caro_reset[pi] or (open_basis and bases[pi] and bases[pi] != open_basis):
            last_idx, open_clause = 0, None
        open_basis, found, clauses = bases[pi], [], []
        for off, rom, pos in _iter_caro_markers(text):
            if pos > last_idx or pos >= 4:
                found.append((off, rom, pos))
                last_idx = max(last_idx, pos)
        lead_end = found[0][0] if found else len(text)
        if open_clause and len(lead_txt := text[:lead_end].strip()) >= 30:
            clauses.append({"clause": _clean_clause_label(lead_txt, open_clause), "start": 0, "end": lead_end,
                            "text": lead_txt, "page_end": pi + 1, "continues": _needs_extension(lead_txt), "next_page": pi + 1})
        for k, (start, rom, _pos) in enumerate(found):
            end = found[k + 1][0] if k + 1 < len(found) else len(text)
            raw = text[start:end].strip()
            if (sm := _NEW_SECTION_RE.search(raw[10:])) is not None:
                raw, end = raw[:10 + sm.start()].strip(), start + 10 + sm.start()
            page_end, continues, next_page = pi + 1, False, pi + 1
            if (k == len(found) - 1 and end == len(text) and pi + 1 < len(page_texts) and caro_flags[pi + 1]
                    and not caro_reset[pi + 1] and (not bases[pi] or not bases[pi + 1] or bases[pi] == bases[pi + 1])):
                nxt = page_texts[pi + 1]
                cut = next((noff for noff, _nr, npos in _iter_caro_markers(nxt) if npos > last_idx or npos >= 4), len(nxt))
                if cont := nxt[:cut].strip():
                    if len(raw) + len(cont) + 2 <= (_MAX_EXTENDED if _has_list_marker(raw) else _MAX_CLAUSE):
                        raw, page_end = raw + "\n\n" + cont, pi + 2
                    else:
                        continues, next_page = True, pi + 2
            clauses.append({"clause": _clean_clause_label(raw, f"({rom})"), "start": start, "end": end, "text": raw,
                            "page_end": page_end, "continues": continues or _needs_extension(raw),
                            "next_page": next_page if continues else (min(pi + 2, len(page_texts)) if _needs_extension(raw) else page_end)})
            open_clause = f"({rom})"
        if clauses:
            out[pi] = clauses
    return out


# ---------------------------------------------------------------- windowing & scoring
def _boundaries(text: str) -> list[int]:
    pts = {0, len(text)}
    for m in _SENT_END_RE.finditer(text):
        pts.update((m.start(), m.end()))
    for m in _PARA_BREAK_RE.finditer(text):
        if (text[:m.start()].rstrip(" \t\r\n\"'\u201d)")[-1:] in ".!?:;"
                and not text[m.end():].lstrip()[:1].islower()):
            pts.update((m.start(), m.end()))
    return sorted(pts)


def _snap_window(text: str, start: int, end: int, lo: int = _MIN_PASSAGE,
                 hi: int = _MAX_PASSAGE) -> tuple[int, int, bool]:
    n = len(text)
    if n <= hi:
        s, e = len(text) - len(text.lstrip()), len(text.rstrip())
        return s, e, _needs_extension(text[s:e])
    pts, mid = _boundaries(text), (start + end) // 2
    s = max((p for p in pts if p <= max(0, start)), default=0)
    e = min((p for p in pts if p >= min(n, end)), default=n)
    while (e - s) < lo:
        lp = next((p for p in reversed(pts) if p < s), None)
        rp = next((p for p in pts if p > e), None)
        if lp is not None and (mid - lp) <= ((rp - mid) if rp is not None else 10 ** 9) and (e - lp) <= hi:
            s = lp
        elif rp is not None and (rp - s) <= hi:
            e = rp
        elif lp is not None and (e - lp) <= hi:
            s = lp
        else:
            break
    continues = False
    if _has_list_marker(text[s:e]):
        for np in (p for p in pts if p > e):
            if np - s > _MAX_EXTENDED:
                continues = True
                break
            chunk = text[e:np].strip()
            e = np
            if (chunk and "|" not in chunk and "\t" not in chunk and len(chunk) > 160
                    and re.search(r"[.!?]$", chunk) and not _has_list_marker(chunk)):
                break
    cap = _MAX_EXTENDED if _has_list_marker(text[s:e]) else hi
    while (e - s) > cap:
        il, ir = [p for p in pts if s < p <= start], [p for p in pts if end <= p < e]
        if ir and (not il or (e - ir[-1]) <= (il[0] - s)):
            e, continues = ir[-1], True
        elif il:
            s = il[0]
        else:
            break
    if (e - s) > cap:
        base = max(0, min(mid - cap // 2, n - cap))
        s, e = base, min(n, base + cap)
        s = ws + 1 if s > 0 and (ws := text.find(" ", s, mid)) != -1 else s
        if e < n and (ws := text.rfind(" ", mid, e)) != -1:
            e, continues = ws, True
    s, e = s + (len(text[s:e]) - len(text[s:e].lstrip())), e - (len(text[s:e]) - len(text[s:e].rstrip()))
    if (e < n and not text[s:e].rstrip().endswith((".", "!", "?", '"', "'", "\u201d", ")"))) or _needs_extension(text[s:e]):
        continues = True
    return s, e, continues


def _best_window(raw: str, term_hit_words: dict[str, set[str]], phrase_res: list[re.Pattern],
                 hi: int = _MAX_PASSAGE) -> tuple[int, int, bool]:
    norm, pm = _norm_with_map(raw)
    spans = [(*_raw_span(pm, m.start(), m.end()), 6.0, f"__p{i}")
             for i, pr in enumerate(phrase_res) for m in pr.finditer(norm)]
    spans.extend((*_raw_span(pm, m.start(), m.end()), 1.0, t)
                 for t, words in term_hit_words.items() for w in words
                 for m in re.finditer(r"(?<![a-z0-9])" + re.escape(w) + r"(?![a-z0-9])", norm, re.I))
    if not spans:
        return _snap_window(raw, 0, min(len(raw), hi), hi=hi)
    spans.sort(key=lambda x: x[0])
    best_key, best_span, counts, left, win_wt = (-1, -1.0, -10 ** 9), (spans[0][0], spans[0][1]), Counter(), 0, 0.0
    for s0, e0, w0, tag in spans:
        counts[tag] += 1; win_wt += w0
        while left < len(spans) and e0 - spans[left][0] > hi - 100:
            lt = spans[left][3]
            counts[lt] -= 1
            if counts[lt] == 0:
                del counts[lt]
            win_wt -= spans[left][2]; left += 1
        key = (sum(1 for k in counts if not k.startswith("__p")), win_wt, -(e0 - spans[left][0]))
        if key > best_key:
            best_key, best_span = key, (spans[left][0], e0)
    return _snap_window(raw, best_span[0], best_span[1], hi=hi)


def _score_text(raw: str, must_terms: list[str], any_terms: list[str], exact_map, form_map,
                phrase_res: list[re.Pattern], idf: dict[str, float]) -> tuple[float, set[str], int]:
    norm, _ = _norm_with_map(raw)
    toks, all_terms = Counter(_match_tokens(raw)), list(dict.fromkeys(must_terms + any_terms))
    matched, exact_count, size, bm25 = set(), 0, sum(toks.values()) or 1, 0.0
    for t in all_terms:
        ex_tf, fm_tf = sum(toks.get(w, 0) for w in exact_map[t]), sum(toks.get(w, 0) for w in form_map[t])
        if ex_tf or fm_tf:
            matched.add(t); exact_count += int(bool(ex_tf)); eff = ex_tf + 0.65 * fm_tf
            bm25 += (1.0 if ex_tf else 0.65) * idf.get(t, 1.0) * eff * 2.2 / (eff + 1.2 * (0.25 + 0.75 * size / 180.0))
    if not matched or (must_terms and not (matched & set(must_terms))) or (any_terms and not (matched & set(any_terms))):
        return 0.0, set(), 0
    cov = len(matched) / max(len(all_terms), 1)
    score = (bm25 * (0.5 + 0.5 * cov * cov)
             + sum(3.0 * sum(idf.get(t, 1.0) for t in all_terms) for pr in phrase_res if pr.search(norm))
             + 0.5 * sum(idf.get(t, 1.0) for t in matched if any(toks.get(w, 0) for w in exact_map[t])))
    return score + (2.0 * sum(idf.get(t, 1.0) for t in must_terms) if len(must_terms) >= 2 and set(must_terms) <= matched else 0.0), matched, exact_count


def _page_candidates(page_texts, page_token_sets, bases, headings, clauses_by_page, must_terms, any_terms,
                     exact_map, form_map, phrase_res, idf, min_must: int) -> list[dict]:
    term_hit_words = {t: exact_map[t] | form_map[t] for t in dict.fromkeys(must_terms + any_terms)}
    must_set, any_set, cands, n_pages = set(must_terms), set(any_terms), [], len(page_texts)

    def _add(pi, txt, basis, clause, page_end, span, continues, next_page=None, truncated=False):
        sc, matched, ex_n = _score_text(txt, must_terms, any_terms, exact_map, form_map, phrase_res, idf)
        if sc <= 0 or (must_terms and len(matched & must_set) < min_must) or (any_terms and not (matched & any_set)):
            return
        cont = continues or _needs_extension(txt)
        np = next_page if next_page is not None else (page_end if page_end > pi + 1 else min(pi + 2, n_pages))
        cands.append({"score": sc, "matched_n": len(matched), "exact": ex_n, "page": pi + 1, "page_end": page_end,
                      "page_heading": headings[pi], "basis": basis, "clause": clause, "text": txt, "span": span,
                      "continues": cont, "next_page": np if cont else None, "truncated": truncated})

    for pi, pset in enumerate(page_token_sets):
        if (must_terms and sum(1 for t in must_terms if pset & term_hit_words[t]) < min_must) or (
                any_terms and not any(pset & term_hit_words[t] for t in any_terms)):
            continue
        raw, basis = page_texts[pi], bases[pi]
        if pi in clauses_by_page:
            fs = clauses_by_page[pi][0]["start"]
            if fs >= 40 and len(pre := raw[:fs].strip()) >= 40:
                sw, ew, cont = _best_window(pre, term_hit_words, phrase_res)
                _add(pi, pre[sw:ew].strip(), basis, None, pi + 1, (sw, ew), cont, pi + 1 if ew < len(pre) - 10 else min(pi + 2, n_pages))
            for cl in clauses_by_page[pi]:
                txt, trunc, cont, clbl, np = cl["text"], False, cl["continues"], cl["clause"], cl["next_page"]
                cap = _MAX_EXTENDED if _has_list_marker(txt) else _MAX_CLAUSE
                if len(txt) > cap:
                    sw, ew, _wc = _best_window(txt, term_hit_words, phrase_res, hi=cap)
                    txt, cont, trunc, np = txt[sw:ew].strip(), True, True, pi + 1
                    m = _CARO_MARKER_RE.match(txt.lstrip()) if clbl else None
                    if clbl and not (m and (m.group(1) or m.group(2)).lower() == clbl.strip("()").lower()):
                        clbl = None
                _add(pi, txt, basis, clbl, cl["page_end"], (cl["start"], cl["end"]), cont, np, trunc)
        else:
            sw, ew, cont = _best_window(raw, term_hit_words, phrase_res)
            _add(pi, raw[sw:ew].strip(), basis, None, pi + 1, (sw, ew), cont, pi + 1 if ew < len(raw) - 10 else min(pi + 2, n_pages))
    return cands


# ---------------------------------------------------------------- public tool modes
def read_pages(page_texts: list[str], wanted: list[int], head: dict, *, offset: int, max_chars: int) -> dict:
    budget, items, how_parts = max_chars - 1200, [], []
    for idx, p in enumerate(wanted):
        if p > len(page_texts):
            items.append({"page": p, "text": None, "error": f"page {p} exceeds report length ({len(page_texts)} pages)"})
            continue
        full = page_texts[p - 1]
        sl = full[offset:] if len(wanted) == 1 and offset else full
        if idx == 0 and len(sl) > budget:
            nl = sl.rfind("\n", int(budget * 0.7), budget)
            end, off0 = (nl if nl != -1 else budget), (offset if len(wanted) == 1 else 0)
            items.append({"page": p, "text": sl[:end], "truncated": True, "char_offset": off0, "char_total": len(full)})
            how_parts.append(f"call report_text with pages=[{p}], offset={off0 + end} for the rest of page {p}")
            if idx + 1 < len(wanted):
                how_parts.append(f"call report_text with pages={json.dumps(wanted[idx + 1:])}")
            break
        if items and sum(len(x.get("text") or "") for x in items) + len(sl) > budget:
            how_parts.append(f"call report_text with pages={json.dumps(wanted[idx:])} for the remaining pages")
            break
        items.append({"page": p, "text": sl})
    out = {"found": any(x.get("text") is not None for x in items), **head, "pages": items}
    if how_parts:
        out["how"] = "; ".join(how_parts)
    return out


def search_pages(page_texts: list[str], must_entries: list[str], any_entries: list[str], head: dict, *,
                 offset: int, limit: int, max_chars: int, jlen: Callable[[dict], int]) -> dict:
    running, strip_pnum = _running_lines(page_texts)
    clean_pages = [_strip_running(t, running, strip_pnum) for t in page_texts]
    must_terms, any_terms = _term_lists(must_entries), _term_lists(any_entries)
    all_terms = list(dict.fromkeys(must_terms + any_terms))
    phrase_res = [r for e in (must_entries + any_entries) if (r := _phrase_regex(e)) is not None]
    page_token_sets = [set(_match_tokens(t)) for t in clean_pages]
    exact_map, form_map = _build_matchers(all_terms, set().union(*page_token_sets) if page_token_sets else set())
    n_pages = len(clean_pages) or 1
    df = {t: sum(1 for s in page_token_sets if s & (exact_map[t] | form_map[t])) for t in all_terms}
    idf = {t: math.log(1 + (n_pages - d + 0.5) / (d + 0.5)) for t, d in df.items()}
    if absent := [t for t in all_terms if df[t] == 0]:
        head["words_with_no_hit"] = absent
    zero_msg = ("zero hits: not proof of absence; try other words or word forms, "
                "or call report_text with pages=[...] to read the page directly")
    if (must_terms and all(df[t] == 0 for t in must_terms)) or (not must_terms and all(df[t] == 0 for t in any_terms)):
        return {"found": False, **head, "words_used": all_terms, "message": zero_msg}

    bases, caro_flags, caro_reset, headings = _page_structure(page_texts, running)
    clauses_by_page = _caro_clauses(clean_pages, caro_flags, caro_reset, bases)
    strict_min = len(must_terms) if len(must_terms) <= 2 else math.ceil(0.75 * len(must_terms))
    cands, seen_keys = [], set()
    for min_must in ([strict_min] if len(must_terms) < 3 else [strict_min, 2]):
        for c in _page_candidates(clean_pages, page_token_sets, bases, headings, clauses_by_page,
                                  must_terms, any_terms, exact_map, form_map, phrase_res, idf, min_must):
            if (key := (c["page"], c["clause"], c["span"])) not in seen_keys:
                seen_keys.add(key); cands.append(c)
        if len(cands) >= limit:
            break
    if not cands:
        return {"found": False, **head, "words_used": all_terms, "message": zero_msg}

    cands.sort(key=lambda x: (-x["matched_n"], -x["exact"], -x["score"], x["page"], x["span"][0]))
    top_bases = {x["basis"] for x in cands[:limit] if x["basis"]}
    if len(top_bases) == 1:
        other = "consolidated" if next(iter(top_bases)) == "standalone" else "standalone"
        if (oh := next((x for x in cands[limit:] if x["basis"] == other), None)) is not None:
            cands.remove(oh); cands.insert(min(2, limit - 1), oh)

    hits, seen_pages = [], Counter()
    out = {"found": True, **head, "words_used": all_terms, "passages_total": len(cands), "offset": offset, "hits": []}
    for cand in cands[offset:]:
        if len(hits) >= limit:
            break
        if seen_pages[cand["page"]] >= 2 and not cand["clause"]:
            continue
        item = {"page": cand["page"], "text": cand["text"]}
        for k, out_k in (("page_end", "page_end"), ("page_heading", "page_heading"), ("clause", "clause"),
                         ("basis", "basis"), ("truncated", "clause_truncated"),
                         ("continues", "continues"), ("next_page", "next_page")):
            val = cand[k]
            if (k == "page_end" and val > cand["page"]) or (k != "page_end" and val):
                item[out_k] = val
        out["hits"].append(item)
        if jlen(out) > max_chars - 600 and len(out["hits"]) > 1:
            out["hits"].pop(); break
        hits.append(item); seen_pages[cand["page"]] += 1

    out["passages_shown"], how_parts = len(out["hits"]), []
    if offset + len(out["hits"]) < len(cands):
        how_parts.append(f"call report_text with offset={offset + len(out['hits'])}")
    if out["hits"]:
        h0, p0, np = out["hits"][0], out["hits"][0]["page"], out["hits"][0].get("next_page")
        how_parts.append(f"call report_text with pages={[p0] if np == p0 else [p0, np]} for the rest"
                         if h0.get("continues") else f"call report_text with pages=[{p0}] for the full page text")
    if how_parts:
        out["how"] = "; ".join(how_parts)
    return out
