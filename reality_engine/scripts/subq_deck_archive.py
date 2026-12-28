"""Raw archive of investor presentations read by the free SubQ Savant 1.4 on OpenCode Go (T-347, 18 Dec 2026).

Reads decks newest first by exchange publication time, a few page images per request, and keeps every reply exactly as it
came. Raw capture only: nothing here loads a store, tags, chunks or embeds. Method, layout and stop rules:
``docs/DECK_READER.md``.

    python -m reality_engine.scripts.subq_deck_archive inventory --bse-db <bse_announcements.db> --since 2020-01-01
    python -m reality_engine.scripts.subq_deck_archive refresh            # last days of both exchange feeds
    python -m reality_engine.scripts.subq_deck_archive run [--workers 4]  # resumable; one instance only
    python -m reality_engine.scripts.subq_deck_archive status
    python -m reality_engine.scripts.subq_deck_archive read <pdf> --out <folder> --prompt <file>   # blind tests
    python -m reality_engine.scripts.subq_deck_archive verify             # re-read the archive, check hashes and dedup

Fail-closed cost rule, applied to EVERY request: the Go model list must show this exact model with a cost block whose
every price is 0, and the reply must name the same model, ``billing_source`` go and cost, list cost and allowance 0.
Anything else (unknown price, lost access, other route, any spend) writes ``STOPPED.json`` and ends the job. There is no
fallback model and no second gateway. Failed quality checks never stop the job; see ``Job.quality_warning``.
"""
from __future__ import annotations

import argparse
import base64
import datetime as dt
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import threading
import time
import uuid
import zlib
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import Any, Iterator

try:
    from reality_engine import reader_input_guard as guard
except ImportError:              # the flat copy in a laptop's folder
    import reader_input_guard as guard

MODEL = "subq-savant-1.4-free"
HY4_REMOVED = "2026-12-25"          # a hy4-flash record of this day or later is flagged
MODELS_URL = "https://opencode.ai/zen/go/v1/models"
API_URL = "https://opencode.ai/inference/go/openai/v1/responses"
ROUTE = "opencode-go/" + MODEL
EFFORT = "high"
MAX_OUTPUT = 200_000
BATCH = 3                           # with 7 dense pages in one reply the reader ended early; a failed batch is re-read page by page
WIDTH = 2048
ROOT = Path(os.environ.get("SUBQ_DECKS_ROOT", r"D:\RealityEngine\subq_decks"))
PROMPT = Path(__file__).resolve().parents[1] / "prompts" / "deck_raw_v6.txt"
# prompt versions that passed the two-deck blind test (docs/DECK_READER.md)
TESTED_PROMPTS = {"40d6d5ec02ace789d12fab17608f57cd3edfbfccc78868d7e738bd5866a64345"}
MIN_FREE_GB = 30
MIN_PAGES = 3                       # a one or two page filing is a cover letter, not a deck
MIN_INK = 12                        # colour steps between the lightest and darkest pixel of a word that can be seen
MIN_TEXT_PX = 8                     # text lower than this on the 2048 px page is a dot or a smear, not a figure
MECH_TRIES, RECALL_TRIES = 3, 2     # attempts per batch before it stays in quarantine
MISSING_OK, MISSING_SHARE = 2, 0.05  # text-layer figures a page may lack (page number, stray mark) before it is read again
WARN_WINDOW, WARN_SHARE = 40, 0.25    # a high share of failed batches is printed, it never stops the reading
ASK_LIMIT_S = 660                     # total time of one request; 3,867 valid replies: half within 130 s, 99% within 431 s, 2 over 600 s
READ_IDLE_S = 240                     # longest silence on the connection
SERVICE_ROUNDS = 12                   # rounds of hung requests blamed on the service before they count against the pages
HUNG_RETRIES = 3                      # a hung request is sent again alone this often before everybody backs off
TROUBLE_RUN = 10                      # this many slow or broken pages in a row, none read between: rest, do not stop
RECOVERY_STEP_DIVISOR = 4             # restore max//4 workers per 20 good replies after a back-off (was max//16)


def recovery_step(max_workers: int) -> int:
    """Workers restored after 20 good replies once the service answers again."""
    return max(1, max_workers // RECOVERY_STEP_DIVISOR)
STATUS_WORDS = {"printed", "estimate", "unreadable"}
# Sent as the API "instructions" field. The reading prompt itself is sent unchanged apart from its four path/page slots.
FIELDS = tuple(f"{i}_{k}" for i, k in enumerate(
    "page region metric amount unit currency period basis entity series qualifiers status uncertainty evidence other".split(), 1))
# Named cells, asked for in words. As bare arrays the reader lost count (14 or 16 cells in most batches); with the endpoint's
# enforced JSON schema it kept the shape but stopped early and returned 0 to 25% of the rows (tests/runs/v1*, v1t2*).
TRANSPORT_NOTE = (
    "The page images are attached to this message, each one after a line with its file name. There is no file system "
    "and there are no tools here. Give the complete contents of the JSON file as your reply itself, starting with [ and "
    "ending with ], instead of writing it to the path. To keep the 15 cells of a row apart, write each row as one object on "
    "its own line with all 15 cells in order under these names, null where a cell is empty: " + json.dumps(dict.fromkeys(FIELDS)) +
    ". Cover every page down to its last row before you end. Leave out the closing rows-per-page message."
)
FITZ = threading.Lock()                        # PyMuPDF is not thread safe


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def now() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


class Stop(Exception):
    """Permanent stop: free access or price can no longer be proven. Never raised for quality."""


class Refused(ValueError):
    """The service refused this request (HTTP 400 and the like). Five in a row end the job."""


class TooSlow(Exception):
    """A request hung: past its total time limit, silent too long, or its stream broke."""


class Backoff(Exception):
    def __init__(self, why: str, wait_s: float | None = None):
        super().__init__(why)
        self.wait_s = wait_s


class Hanging(Backoff):
    """The service accepts requests and does not answer them."""


# ---------------------------------------------------------------- free-only route
def prices(node: Any) -> list[float]:
    """Every number inside a cost block; a non-number price (None, text) counts as unknown (NaN)."""
    if isinstance(node, dict):
        return [p for v in node.values() for p in prices(v)]
    if isinstance(node, list):
        return [p for v in node for p in prices(v)]
    if isinstance(node, (int, float)) and not isinstance(node, bool):
        return [float(node)]
    return [float("nan")]


def check_entry(models: list[dict]) -> dict:
    """The model's own list entry if it is provably free, else Stop."""
    entry = next((m for m in models if m.get("id") == MODEL), None)
    if entry is None:
        raise Stop(f"{MODEL} is no longer in the Go model list")
    p = prices(entry.get("cost")) if entry.get("cost") else []
    if not p or any(x != 0 for x in p):
        raise Stop(f"price of {MODEL} is unknown or not zero: {json.dumps(entry.get('cost'))[:300]}")
    return entry


def check_reply(resp: dict) -> dict:
    """Usage of a finished reply; Stop if the route was substituted or anything was charged."""
    u = resp.get("usage") or {}
    if not isinstance(u, dict) or not isinstance(u.get("opencode") or {}, dict):
        raise Stop("reply is not proven free: its usage is unreadable")
    oc = u.get("opencode") or {}
    if resp.get("model") != MODEL:
        raise Stop(f"reply came from another model: {resp.get('model')!r}")
    money = {"cost": u.get("cost"), "list_cost": oc.get("list_cost"), "allowance": oc.get("allowance")}
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) or v != 0 for v in money.values()) or oc.get("billing_source") != "go":
        raise Stop(f"reply is not proven free: {money}, billing_source={oc.get('billing_source')!r}")
    return u


def check_failed(resp: dict) -> None:
    """A failed reply often carries no usage. Stop if what it does carry names another model or any charge."""
    u = resp.get("usage") or {}
    oc = u.get("opencode") or {}
    if resp.get("model") not in (None, MODEL):
        raise Stop(f"failed reply came from another model: {resp.get('model')!r}")
    if any(v not in (None, 0) for v in (u.get("cost"), oc.get("list_cost"), oc.get("allowance"))):
        raise Stop("a failed reply was charged")


class Route:
    def __init__(self, key: str, http=None):
        import requests
        if not key:
            raise Stop("no OpenCode Go key is set")
        self.http = http or requests
        self.head = {"Authorization": f"Bearer {key}", "Content-Type": "application/json",
                     "x-opencode-session": uuid.uuid4().hex, "User-Agent": "python-requests"}

    @staticmethod
    def _status(r, body: str) -> None:
        c = r.status_code
        if c == 200:
            return
        if c in (401, 402, 403, 404):
            raise Stop(f"HTTP {c}: {body[:300]}")
        ra = r.headers.get("Retry-After") or ""
        if c in (408, 409, 425, 429) or c >= 500:
            raise Backoff(f"HTTP {c}: {body[:200]}", float(ra) if re.fullmatch(r"\d+(\.\d+)?", ra) else None)
        raise Refused(f"HTTP {c}: {body[:300]}")

    def price_check(self) -> dict:
        import requests
        try:
            r = self.http.get(MODELS_URL, headers=self.head, timeout=30)
        except requests.RequestException as e:
            raise Backoff(f"price list not reachable: {type(e).__name__}") from e
        self._status(r, r.text)
        try:
            j = r.json()
        except ValueError as e:
            raise Backoff("price list is not JSON") from e
        models = j.get("data") if isinstance(j, dict) else j
        if not isinstance(models, list) or not models:
            raise Backoff("price list is empty")  # no request goes out without a proven price
        e = check_entry([m for m in models if isinstance(m, dict)])
        return {"checked_at": now(), "url": MODELS_URL, "cost": e["cost"], "canonical_id": e.get("canonical_id"),
                "entry_sha256": sha(json.dumps(e, sort_keys=True).encode())}

    def ask(self, body: dict) -> dict:
        """One streamed request. Returns the exact final event text and the bookkeeping around it."""
        import requests
        gate, t0 = self.price_check(), time.time()
        out: dict[str, Any] = {"price_check": gate, "requested_at": now(), "final_event": None, "final_type": None, "partial_text": None}
        parts: list[str] = []
        try:
            with self.http.post(API_URL, headers=self.head, json={**body, "stream": True}, stream=True, timeout=(30, READ_IDLE_S)) as r:
                out["request_ids"] = {k: r.headers[k] for k in ("x-opencode-log-id", "x-zen-model", "CF-RAY", "x-request-id") if k in r.headers}
                if r.status_code != 200:
                    self._status(r, r.text)
                if out["request_ids"].get("x-zen-model", MODEL) != MODEL:
                    raise Stop(f"route served {out['request_ids']['x-zen-model']!r}")
                for raw in r.iter_lines():
                    if time.time() - t0 > ASK_LIMIT_S:        # every line: keep-alive lines alone must not hold it open
                        raise TooSlow(f"no full reply in {ASK_LIMIT_S} s")
                    if not raw.startswith(b"data:"):
                        continue
                    data = raw[5:].strip().decode("utf-8")
                    if data == "[DONE]":
                        break
                    if len(data) < 20_000 and '"response.output_text.delta"' in data:
                        ev = json.loads(data)
                        if ev.get("type") == "response.output_text.delta":
                            parts.append(ev.get("delta", ""))
                            continue
                    if re.search(r'"type"\s*:\s*"(response\.(completed|incomplete|failed)|error)"', data):
                        ev = json.loads(data)
                        if ev.get("type") in ("response.completed", "response.incomplete", "response.failed", "error"):
                            out["final_event"], out["final_type"] = data, ev["type"]
        except TooSlow:
            if out["final_event"] is None:
                raise
        except requests.RequestException as e:
            if out["final_event"] is None:
                # a hung or broken stream is this request's trouble; a refused or missing connection is everybody's
                if not isinstance(e, requests.ConnectTimeout) and (
                        isinstance(e, (requests.ReadTimeout, requests.exceptions.ChunkedEncodingError)) or "timed out" in str(e)):
                    raise TooSlow(f"hung: {type(e).__name__}") from e
                raise Backoff(f"connection: {type(e).__name__}") from e
        out["seconds"] = round(time.time() - t0, 1)
        out["completed_at"] = now()
        if out["final_event"] is None:
            out["partial_text"] = "".join(parts)
        return out


# ---------------------------------------------------------------- pages and prompt
def unseen_numbers(p: Any, pix: Any, z: float) -> list[str]:
    """Figures of the text layer that leave no mark on the page image, such as chart axis labels in the background colour
    or typed a pixel or two high.
    The reader cannot see them, so the reply checks must not ask for them."""
    import numpy as np
    import pymupdf as f
    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.stride)[:, :pix.width * pix.n].reshape(pix.height, pix.width, pix.n)
    seen: set[str] = set()
    unseen: set[str] = set()
    for w in p.get_text("words"):
        if not numbers(w[4]):
            continue
        q = f.Rect(w[:4]) * p.rotation_matrix * f.Matrix(z, z)
        small = min(q.width, q.height)
        dx, dy = q.width / 5, q.height / 5         # only the middle of the word: a tick mark or grid line at its edge is not ink
        q = f.Rect(q.x0 + dx, q.y0 + dy, q.x1 - dx, q.y1 - dy)
        box = img[max(0, int(q.y0)):max(0, int(q.y1) + 1), max(0, int(q.x0)):max(0, int(q.x1) + 1)]
        ink = small >= MIN_TEXT_PX and box.size and int((box.max(axis=(0, 1)).astype(int) - box.min(axis=(0, 1))).max()) >= MIN_INK
        (seen if ink else unseen).update(numbers(w[4]))
    return sorted(unseen - seen)


def render(pdf: bytes, first: int, last: int) -> list[dict]:
    """PNG pages 2048 px wide, the rule of every earlier slide test. Kept in memory only; the hash is archived."""
    import pymupdf as f
    out = []
    with FITZ, f.open(stream=pdf, filetype="pdf") as doc:
        for n in range(first, last + 1):
            p = doc[n - 1]
            z = WIDTH / p.rect.width
            pix = p.get_pixmap(matrix=f.Matrix(z, z))
            png = pix.tobytes("png")
            out.append({"page": n, "png": png, "sha256": sha(png), "width": pix.width, "height": pix.height, "text": p.get_text("text"),
                        "unseen": unseen_numbers(p, pix, z)})
    return out


def probe(pdf: bytes) -> dict:
    import pymupdf as f
    with FITZ, f.open(stream=pdf, filetype="pdf") as doc:
        if doc.needs_pass:
            raise ValueError("password protected")
        text = [re.sub(r"\s+", "", p.get_text("text")) for p in doc]
    joined = "\f".join(text)
    return {"pages": len(text), "text_sha256": sha(joined.encode()) if len(joined) > 1500 else None}


def spans(n: int) -> list[tuple[int, int]]:
    return [(a, min(a + BATCH - 1, n)) for a in range(1, n + 1, BATCH)]


def fill(template: str, first: int, last: int) -> str:
    files = "\n".join(f"pages/{i:02}.png" for i in range(first, last + 1))
    return (template.replace("{FIRST}", str(first)).replace("{LAST}", str(last)).replace("{FILES}", files)
            .replace("{OUT}", f"out/pages_{first:02}_{last:02}.json"))


def payload(prompt: str, pages: list[dict]) -> dict:
    c: list[dict] = [{"type": "input_text", "text": prompt}]
    for p in pages:
        c += [{"type": "input_text", "text": f"pages/{p['page']:02}.png"},
              {"type": "input_image", "detail": "high", "image_url": "data:image/png;base64," + base64.b64encode(p["png"]).decode()}]
    return {"model": MODEL, "instructions": TRANSPORT_NOTE, "reasoning": {"effort": EFFORT}, "max_output_tokens": MAX_OUTPUT,
            "input": [{"role": "user", "content": c}]}


# ---------------------------------------------------------------- mechanical checks (no repair of any kind)
def reply_text(resp: dict) -> str:
    return "".join(c.get("text", "") for o in resp.get("output", []) if o.get("type") == "message"
                   for c in o.get("content", []) if c.get("type") == "output_text")


def parse_rows(text: str) -> list | None:
    """The reply's rows as 15-cell arrays in field order; None when it is not the agreed JSON. Nothing is repaired."""
    try:
        rows = json.loads(text)
    except ValueError:
        return None
    if not isinstance(rows, list):
        return None
    return [[r[k] for k in FIELDS] if isinstance(r, dict) and tuple(r) == FIELDS else r for r in rows]


def numbers(s: str) -> set[str]:
    """Stand-alone figures. Digits inside codes (Q2, signature hashes, e-mail names) and clock times are left out.
    Sizes such as 6×19 count as two figures, whether the sign is × or a typed x."""
    s = re.sub(r"(?<=\d)(?: ?× ?|[xX])(?=\d)", " ", s or "")
    return {re.sub(r"[,\s]", "", x).rstrip(".") for x in re.findall(r"(?<![A-Za-z0-9=+/_.,])(?<!\d:)\d[\d,]*(?:\.\d+)?(?![A-Za-z0-9=+/_]|\.\d|:\d)", s)}


def one_digit_off(a: str, b: str) -> bool:
    """Same length, at least three digits, exactly one digit different: a misread, not another figure."""
    return len(a) == len(b) and sum(c.isdigit() for c in a) >= 3 and sum(x != y for x, y in zip(a, b)) == 1 and all(
        x == y or x.isdigit() and y.isdigit() for x, y in zip(a, b))


def joined_cells(s: str | None) -> bool:
    """Several table cells packed into one amount cell, such as "1,617.68; 1,270.37". Each figure needs its own row."""
    parts = [p.strip() for p in (s or "").split(";")]
    return len(parts) > 1 and all(re.fullmatch(r"[-–—]|[(+\-–~₹$]*\s*\d[\d,.]*\s*[%x)]*", p) for p in parts)


def validate(rows: list | None, pages: list[dict]) -> dict:
    """Problems that send a batch to quarantine, plus measures kept with the record."""
    v: dict[str, Any] = {"problems": [], "notes": []}
    if rows is None:
        v["problems"].append("not_a_json_array")
        return v
    bad = sum(not (isinstance(r, list) and len(r) == 15 and all(c is None or isinstance(c, str) for c in r)) for r in rows)
    v["rows"], v["bad_shape_rows"] = len(rows), bad
    if bad:
        v["problems"].append("row_shape")
        return v
    want = {str(p["page"]): p for p in pages}
    by: dict[str, list] = {}
    for r in rows:
        by.setdefault((r[0] or "").strip(), []).append(r)
    v["rows_per_page"] = {k: len(by.get(k, [])) for k in want}
    if set(by) - set(want):
        v["problems"].append("page_outside_batch")
    empty = [k for k in want if not by.get(k)]
    def figure(k: str) -> bool:           # printed figures that nobody can see are not asked for
        n = numbers(want[k]["text"])
        return guard.has_figure(want[k]["text"], int(k)) and not (n and n <= set(want[k].get("unseen", ())))

    if empty and (len(pages) > 1 or any(len(want[k]["text"].split()) >= 5 or figure(k) for k in empty)):
        v["problems"].append("page_missing")  # a scan has no text layer, so an empty page is believed only when it was asked for alone
    elif empty:
        v["notes"].append("pages without rows and without text layer: " + ",".join(empty))
    other = {(r[11] or "").strip().lower() for r in rows} - STATUS_WORDS
    if other:
        v["notes"].append("other status words: " + ", ".join(sorted(other))[:120])
    dup = len(rows) - len({json.dumps(r) for r in rows})
    v["identical_rows"] = dup
    if len(rows) > 100 and dup > 0.5 * len(rows):
        v["problems"].append("repeating_rows")
    packed = [r for r in rows if joined_cells(r[3])]
    if packed:
        v["problems"].append("joined_cells")
        v["notes"].append(f"{len(packed)} rows hold several table cells, first: p{packed[0][0]} {packed[0][3]}"[:200])
    unseen = sum(len(p.get("unseen", ())) for p in pages)
    if unseen:
        v["notes"].append(f"{unseen} figures of the page text are invisible on the page and were not asked for")
    tot = hit = 0
    slips, low, gone, alone = [], [], [], []
    for k, p in want.items():
        t, have = numbers(p["text"]) - set(p.get("unseen", ())), numbers(" ".join(c for r in by.get(k, []) for c in r[1:] if c))
        tot, hit = tot + len(t), hit + len(t & have)
        gone += [f"p{k}: {x}" for x in sorted(t - have) if ("." in x or len(x) >= 3) and not re.fullmatch(r"(19|20)\d\d", x)]
        if len(t - have) > max(MISSING_OK, MISSING_SHARE * len(t)):
            low.append(k)
        stated = set().union(*(numbers(r[3] or "") for r in by.get(k, []) if (r[11] or "").strip().lower() == "printed"), set())
        alone += [f"p{k}: {x}" for x in sorted(stated - t)] if t else []
        slips += [f"p{k}: read {a}, page text {b}" for a in sorted(stated - t) for b in sorted(t - have) if one_digit_off(a, b)]
    v["text_numbers"], v["text_numbers_found"] = tot, hit
    if low:
        v["problems"].append("low_number_recall")
        v["notes"].append("figures of the page text missing on: " + ",".join(low))
    if gone:                     # enough to read a batch again page by page; on a single page it is only noted
        v["notes"].append(("figures of the page text not read: " + ", ".join(gone))[:300])
        if len(pages) > 1:
            v["problems"].append("figure_missing")
    if alone:                    # printed inside a picture, or misread: the page text cannot tell which
        v["notes"].append(("printed figures not in the page text: " + ", ".join(alone))[:300])
    if slips:
        v["problems"].append("digit_mismatch")
        v["notes"].append("; ".join(slips)[:300])
    return v


# ---------------------------------------------------------------- append-only archive
class Archive:
    """One gzip member per record, flushed to disk before the checkpoint moves. A new file per start and per day, so a
    torn last record can never damage later ones."""

    def __init__(self, root: Path):
        self.root, self.lock, self.day = root, threading.Lock(), ""
        self.paths: dict[str, Path] = {}

    def add(self, kind: str, rec: dict) -> str:
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace") + b"\n"
        with self.lock:
            day = f"{dt.date.today():%Y%m%d}"
            if day != self.day:
                self.day, self.paths = day, {}
            if kind not in self.paths:
                d = self.root / kind
                d.mkdir(parents=True, exist_ok=True)
                self.paths[kind] = d / f"{kind}_{dt.datetime.now():%Y%m%d_%H%M%S_%f}.jsonl.gz"
            with open(self.paths[kind], "ab") as f:
                f.write(gzip.compress(line, 6))
                f.flush()
                os.fsync(f.fileno())
            return self.paths[kind].name


def replace_file(t: Path, to: Path) -> None:
    """os.replace, tried again for a moment: Windows refuses it while somebody reads the old file."""
    for _ in range(20):
        try:
            return os.replace(t, to)
        except PermissionError:
            time.sleep(0.1)
    os.replace(t, to)


def write_stopped(root: Path, e: Exception) -> None:
    """Whole or not at all: a half-written stop file must not break `status`."""
    t = root / "STOPPED.json.tmp"
    t.write_text(json.dumps({"at": now(), "reason": str(e)}, indent=1), encoding="utf-8")
    replace_file(t, root / "STOPPED.json")


def records(path: Path) -> Iterator[dict]:
    """Records of one archive file, one gzip member each. A damaged or torn member is skipped and the search goes on at the
    next one, so a power cut never hides the good records before or after it."""
    with open(path, "rb") as f:
        data = f.read()
    at = 0
    while 0 <= at < len(data):
        d, out, pos = zlib.decompressobj(31), [], at
        try:
            while not d.eof and pos < len(data):
                part = data[pos:pos + 65536]
                out.append(d.decompress(part))
                pos += len(part) - len(d.unused_data)
            if not d.eof:
                raise zlib.error("torn member")
        except zlib.error:
            at = data.find(b"\x1f\x8b\x08", at + 1)
            continue
        at = pos
        for line in b"".join(out).split(b"\n"):
            if line:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass


# ---------------------------------------------------------------- reading one batch
def read_batch(route: Route, pdf: bytes, doc: dict, span: tuple[int, int], template: str, attempt: int) -> tuple[dict, list | None]:
    import pymupdf
    pages = render(pdf, *span)
    prompt = fill(template, *span)
    got = route.ask(payload(prompt, pages))
    resp: dict | None = None
    if got["final_event"]:
        ev = json.loads(got["final_event"])
        resp = ev.get("response") or {}
        if got["final_type"] in ("response.failed", "error"):
            check_failed(resp)
            raise Backoff("model error: " + json.dumps(resp.get("error") or ev)[:300])
    usage = check_reply(resp) if resp is not None else None
    rows = parse_rows(reply_text(resp)) if resp else None
    val = validate(rows, pages)
    if resp is None:
        val["problems"].insert(0, "stream_cut")
    elif got["final_type"] != "response.completed" or resp.get("status") != "completed":
        val["problems"].insert(0, "incomplete_reply")
    rec = {"schema": "subq_deck_raw/1", "record_id": uuid.uuid4().hex, "kind": "valid" if not val["problems"] else "quarantine",
           "doc": doc, "pages": {"first": span[0], "last": span[1], "of": doc["pages"]},
           "images": [{k: p[k] for k in ("page", "sha256", "width", "height")} for p in pages],
           "render": {"rule": f"PyMuPDF {WIDTH}px wide PNG", "pymupdf": pymupdf.__version__},
           "prompt": {"template_sha256": sha(template.encode()), "filled_sha256": sha(prompt.encode()),
                      "transport_note_sha256": sha(TRANSPORT_NOTE.encode())},
           "model": {"route": ROUTE, "endpoint": API_URL, "requested": MODEL, "served": (resp or {}).get("model"), "effort": EFFORT,
                     "max_output_tokens": MAX_OUTPUT, "response_id": (resp or {}).get("id"), "request_ids": got["request_ids"],
                     "price_check": got["price_check"], "usage": usage},
           "attempt": attempt, "requested_at": got["requested_at"], "completed_at": got["completed_at"], "seconds": got["seconds"],
           "checks": val, "raw_final_event": got["final_event"], "raw_partial_text": got["partial_text"],
           "reply_sha256": sha(reply_text(resp).encode()) if resp else None, "verification": "unverified raw reading"}
    return rec, rows


class Held(Exception):
    """No new attempt: waiting, blank, or a terminal image loss recorded by the feeder."""

    def __init__(self, status: str, why: str, job: str | None = None):
        super().__init__(why)
        self.status, self.why, self.job = status, why, job


def image_config(root: Path) -> dict | None:
    """``image_reader.json`` in the capture folder or the one above it: {"queue": folder, "models": [names]}."""
    for base in (root, root.parent):
        p = base / "image_reader.json"
        if p.exists():
            v = json.loads(p.read_text(encoding="utf-8-sig"))
            return {"queue": base / v["queue"], "models": list(v["models"])}
    return None


def batch_status(rec: dict, pages: int) -> str:
    """The checkpoint state a reply record leads to."""
    if rec["kind"] == "valid":
        return "valid"
    if pages > 1:
        return "split"
    tries = RECALL_TRIES if rec["checks"]["problems"] == ["low_number_recall"] else MECH_TRIES
    return "quarantined" if rec.get("final") or rec["attempt"] >= tries else "retry"


# ---------------------------------------------------------------- queue
SCHEMA = """
CREATE TABLE IF NOT EXISTS filing(key TEXT PRIMARY KEY, exchange TEXT, source_id TEXT, symbol TEXT, scrip TEXT, isin TEXT,
  isin_source TEXT, company TEXT, known_at TEXT, title TEXT, url TEXT, status TEXT DEFAULT 'new', sha256 TEXT, pages INT,
  text_sha256 TEXT, tries INT DEFAULT 0, retry_at REAL DEFAULT 0, note TEXT, done_at TEXT);
CREATE INDEX IF NOT EXISTS ix_f ON filing(status, known_at);
CREATE INDEX IF NOT EXISTS ix_s ON filing(sha256);
CREATE TABLE IF NOT EXISTS batch(sha256 TEXT, prompt_sha TEXT, first INT, last INT, status TEXT, attempts INT DEFAULT 0, problems TEXT,
  record_id TEXT, file TEXT, rows INT, seconds REAL, finished_at TEXT, PRIMARY KEY(sha256, prompt_sha, first, last));
"""
NSE_YES = re.compile(r"(investor|corporate|earnings?|results?|analyst|company|business)s?['’]?\s*(meet\s*)?presentation|investor\s*deck", re.I)
NOT_DECK = re.compile(r"transcript|audio|video|recording|newspaper|schedule of|notice of", re.I)


def known(*times: str | None) -> str | None:
    """The first usable exchange time, as sortable IST text."""
    for s in times:
        s = (s or "").strip()[:20].split(".")[0].replace("T", " ")
        for f in ("%d-%b-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                return dt.datetime.strptime(s, f).isoformat()
            except ValueError:
                pass
    return None


def nse_rows(rows: list[dict]) -> Iterator[dict]:
    for a in rows:
        url, t = a.get("attchmntFile") or "", f"{a.get('desc') or ''} | {a.get('attchmntText') or ''}"
        if not url.lower().endswith(".pdf") or not NSE_YES.search(t) or NOT_DECK.search(t):
            continue
        isin = a.get("sm_isin") or None
        yield {"key": "NSE:" + str(a.get("seq_id") or url.rsplit("/", 1)[-1]), "exchange": "NSE", "source_id": str(a.get("seq_id")),
               "symbol": a.get("symbol"), "scrip": None, "isin": isin, "isin_source": "NSE announcement sm_isin" if isin else None,
               "company": a.get("sm_name"), "known_at": known(a.get("exchdisstime"), a.get("an_dt"), a.get("sort_date")),
               "title": t[:400], "url": url}


def bse_is_deck(sub: str | None, text: str) -> bool:
    return sub == "Investor Presentation" or (sub == "Analyst / Investor Meet" and "presentation" in text.lower() and not NOT_DECK.search(text))


def bse_company(a: dict, code: str) -> str | None:
    """The issuer's name, never the announcement title (NEWSSUB often carries only the title)."""
    m = re.match(rf"(.+?)\s+-\s+{re.escape(code)}\s+-\s", a.get("NEWSSUB") or "")
    return (m.group(1) if m else (a.get("SLONGNAME") or "")).strip() or None


def bse_rows(rows: list[dict], isin: dict) -> Iterator[dict]:
    for a in rows:
        name, text = a.get("ATTACHMENTNAME") or "", f"{a.get('NEWSSUB') or ''} | {a.get('HEADLINE') or ''}"
        if not name.lower().endswith(".pdf") or not bse_is_deck(a.get("SUBCATNAME"), text):
            continue
        code = str(a.get("SCRIP_CD"))
        i, sym = isin.get(code, (None, None))
        yield {"key": "BSE:" + a["NEWSID"], "exchange": "BSE", "source_id": a["NEWSID"], "symbol": sym or a.get("symbol"), "scrip": code,
               "isin": i, "isin_source": "BSE scrip list (code to current ISIN)" if i else None, "company": bse_company(a, code),
               "known_at": known(a.get("DissemDT"), a.get("DT_TM")), "title": text[:400], "url": "bse:" + name}


class Queue:
    def __init__(self, root: Path):
        root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.con = sqlite3.connect(root / "state.db", check_same_thread=False, timeout=60)
        self.con.row_factory = sqlite3.Row
        self.con.execute("PRAGMA journal_mode=WAL")
        self.con.execute("PRAGMA synchronous=NORMAL")
        self.con.executescript(SCHEMA)

    def do(self, q: str, *a) -> None:
        with self.lock, self.con:
            self.con.execute(q, a)

    def all(self, q: str, *a) -> list[sqlite3.Row]:
        with self.lock:
            return self.con.execute(q, a).fetchall()

    def add(self, rows) -> int:
        c = "key exchange source_id symbol scrip isin isin_source company known_at title url".split()
        with self.lock, self.con:
            n = self.con.total_changes
            self.con.executemany(f"INSERT OR IGNORE INTO filing({','.join(c)}) VALUES({','.join('?' * len(c))})", [tuple(r[k] for k in c) for r in rows])
            return self.con.total_changes - n

    def take(self) -> sqlite3.Row | None:
        rows = self.all("SELECT * FROM filing WHERE status='new' AND retry_at<=? ORDER BY known_at DESC, key LIMIT 1", time.time())
        return rows[0] if rows else None

    def mark_batch(self, d: str, p: str, span, rec: dict, file: str, final: str) -> None:
        self.do("INSERT OR REPLACE INTO batch VALUES(?,?,?,?,?,?,?,?,?,?,?,?)", d, p, span[0], span[1], final, rec["attempt"],
                ",".join(rec["checks"]["problems"]), rec["record_id"], file, rec["checks"].get("rows"), rec["seconds"], rec["completed_at"])


# ---------------------------------------------------------------- exchange feeds and files
BSE_LIST = "https://api.bseindia.com/BseIndiaAPI/api/ListofScripData/w?Group=&Scripcode=&industry=&segment={seg}&status={st}"
BSE_ANN = ("https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w?pageno={p}&strCat=Company+Update"
           "&strPrevDate={a:%Y%m%d}&strScrip=&strSearch=P&strToDate={b:%Y%m%d}&strType=C&subcategory={sub}")
BSE_SUBS = ("Investor+Presentation", "Analyst+%2F+Investor+Meet")
BSE_H = {"Referer": "https://www.bseindia.com/", "Accept": "application/json, text/plain, */*", "Origin": "https://www.bseindia.com"}
NSE_ANN = "https://www.nseindia.com/api/corporate-announcements?index={i}&from_date={a:%d-%m-%Y}&to_date={b:%d-%m-%Y}"
HOME = {"nse": "https://www.nseindia.com/companies-listing/corporate-filings-announcements", "bse": "https://www.bseindia.com/corporates/ann.html"}


class Web:
    """Public exchange sites through a browser-like session, paced; repeated refusals rest that site for ten minutes."""

    def __init__(self):
        self.s: dict[str, Any] = {}
        self.rest = {"nse": 0.0, "bse": 0.0}
        self.lock = threading.Lock()

    def get(self, site: str, url: str, timeout: int = 60):
        from curl_cffi import requests as cr
        with self.lock:
            if time.time() < self.rest[site]:
                raise Backoff(f"{site} resting after a refusal", self.rest[site] - time.time())
            for k in range(3):
                try:
                    if site not in self.s:
                        self.s[site] = cr.Session(impersonate="chrome")
                        self.s[site].get(HOME[site], timeout=40)
                    r = self.s[site].get(url, headers=BSE_H if site == "bse" else {"Referer": HOME["nse"]}, timeout=timeout)
                except Exception:
                    self.s.pop(site, None)
                    time.sleep(3 * (k + 1))
                    continue
                time.sleep(0.4)
                if r.status_code in (401, 403, 429):
                    self.s.pop(site, None)
                    if k == 2:
                        self.rest[site] = time.time() + 600
                    time.sleep(5)
                    continue
                return r
        raise Backoff(f"{site} not reachable")

    def pdf(self, url: str) -> bytes:
        tries = ([("nse", url)] if not url.startswith("bse:") else
                 [("bse", f"https://www.bseindia.com/xml-data/corpfiling/{d}/{url[4:]}") for d in ("AttachLive", "AttachHis")])
        code = None
        for site, u in tries:
            r = self.get(site, u, 180)
            code = r.status_code
            if code == 200 and b"%PDF" in r.content[:1024]:
                return r.content
        raise ValueError(f"HTTP {code}, not a PDF")


def bse_isins(web: Web) -> dict:
    out = {}
    for st in ("Delisted", "Suspended", "Active"):           # Active last so it wins
        for seg in ("Equity", "SME"):
            try:
                for x in web.get("bse", BSE_LIST.format(seg=seg, st=st)).json():
                    if re.fullmatch(r"IN[A-Z0-9]{10}", x.get("ISIN_NUMBER") or ""):
                        out[str(x["SCRIP_CD"])] = (x["ISIN_NUMBER"], x.get("scrip_id"))
            except (ValueError, Backoff) as e:
                print(f"BSE scrip list {seg}/{st}: {e}", flush=True)
    return out


def isin_cache(root: Path, web: Web) -> dict:
    p = root / "bse_scrip_isin.json"
    if not p.exists() or time.time() - p.stat().st_mtime > 7 * 86400:
        m = bse_isins(web)
        if len(m) > 3000:
            p.write_text(json.dumps(m), encoding="utf-8")
    return {k: tuple(v) for k, v in json.loads(p.read_text(encoding="utf-8")).items()} if p.exists() else {}


def pull_nse(q: Queue, web: Web, a: dt.date, b: dt.date) -> int:
    n = 0
    while a <= b:
        e = min(a + dt.timedelta(days=6), b)
        for i in ("equities", "sme"):
            j = web.get("nse", NSE_ANN.format(i=i, a=a, b=e)).json()
            n += q.add(nse_rows(j if isinstance(j, list) else j.get("data", [])))
        a = e + dt.timedelta(days=1)
    return n


def pull_bse(q: Queue, web: Web, isin: dict, a: dt.date, b: dt.date) -> int:
    n = 0
    while a <= b:
        e = min(a + dt.timedelta(days=4), b)
        for sub in BSE_SUBS:
            p, got, total = 1, 0, 1
            while got < total:
                j = web.get("bse", BSE_ANN.format(p=p, a=a, b=e, sub=sub)).json()
                t = j.get("Table", [])
                total = (j.get("Table1") or [{}])[0].get("ROWCNT") or 0
                if not t and got < total:
                    raise Backoff(f"BSE feed cut at {got} of {total}")
                got, p = got + len(t), p + 1
                n += q.add(bse_rows(t, isin))
        a = e + dt.timedelta(days=1)
    return n


def load_bse_history(q: Queue, db: Path, isin: dict, since: str) -> int:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    rows = [dict(r) for r in c.execute("SELECT * FROM ann WHERE DissemDT>=? AND SUBCATNAME IN ('Investor Presentation','Analyst / Investor Meet')", (since,))]
    c.close()
    return q.add(bse_rows(rows, isin))


# ---------------------------------------------------------------- the job
class Job:
    def __init__(self, root: Path, route: Route | None, web: Web, template: str, workers: int, max_docs: int | None = None):
        self.root, self.route, self.web, self.template, self.max = root, route, web, template, workers
        self.q, self.arc = Queue(root), Archive(root / "archive")
        self.psha = sha(template.encode())
        self.pause_until, self.fail_run, self.limit, self.good, self.bad_request_run = 0.0, 0, workers, 0, 0
        self.incident_at = 0.0                               # when the service last pushed back
        self.busy = self.waiting = 0                         # requests under way; batches waiting for their turn
        self.outcomes: deque[tuple[float, tuple, bool]] = deque(maxlen=5000)   # when, which batch, answered or hung
        self.lock, self.started, self.last, self.max_docs = threading.Lock(), now(), "starting", max_docs
        self.recent: list[bool] = []
        self.warned = False
        self.trouble_run = 0

    def quality_warning(self) -> None:
        """Quality never halts reading (Owner, 22 Dec 2026): a failed page keeps its reply in quarantine and reading goes on."""
        bad = self.recent.count(False)
        high = len(self.recent) == WARN_WINDOW and bad > WARN_SHARE * WARN_WINDOW
        if high and not self.warned:
            print(now(), f"QUALITY WARNING, still reading: {bad} of the last {WARN_WINDOW} batches failed the checks", flush=True)
        self.warned = high

    def reconcile(self) -> int:
        """A record that reached the disk but not the checkpoint is adopted, never read again: valid or quarantined."""
        n = 0
        for kind in ("valid", "quarantine"):
            for i, f in enumerate(sorted((self.root / "archive" / kind).glob("*.gz"), reverse=True)):
                before = n
                for r in records(f):
                    k = (r["doc"]["sha256"], r["prompt"]["template_sha256"], r["pages"]["first"], r["pages"]["last"])
                    old = self.q.all("SELECT status,attempts FROM batch WHERE sha256=? AND prompt_sha=? AND first=? AND last=?", *k)
                    if old and (old[0]["status"] == "valid" or kind == "quarantine" and
                                (old[0]["status"] not in ("retry", "waiting") or old[0]["attempts"] >= r["attempt"])):
                        continue
                    self.q.mark_batch(k[0], k[1], k[2:], r, f.name, batch_status(r, k[3] - k[2] + 1))
                    n += 1
                if i >= 2 and n == before:  # newest first; an older file with nothing missing ends the search
                    break
        return n

    def status(self, state: str) -> dict:
        f = {r[0]: r[1] for r in self.q.all("SELECT status,COUNT(*) FROM filing GROUP BY 1")}
        b = {r[0]: {"batches": r[1], "pages": r[2], "rows": r[3]} for r in self.q.all("SELECT status,COUNT(*),SUM(last-first+1),SUM(rows) FROM batch GROUP BY 1")}
        hr = self.q.all("SELECT COUNT(*),SUM(last-first+1) FROM batch WHERE status='valid' AND finished_at>=?",
                        (dt.datetime.now().astimezone() - dt.timedelta(hours=1)).isoformat(timespec="seconds"))[0]
        ten = self.q.all("SELECT SUM(last-first+1) FROM batch WHERE status IN ('valid','quarantined') AND finished_at>=?",
                         (dt.datetime.now().astimezone() - dt.timedelta(minutes=10)).isoformat(timespec="seconds"))[0]
        s = {"state": state, "last_10_min": {"pages": ten[0] or 0}, "at": now(), "pid": os.getpid(), "started": self.started, "route": ROUTE, "prompt_sha256": self.psha,
             "last": self.last, "filings": f, "batches": b, "last_hour": {"batches": hr[0], "pages": hr[1] or 0},
             "next_known_at": self.q.all("SELECT MAX(known_at) m FROM filing WHERE status='new'")[0]["m"], "workers_now": self.limit,
             "backing_off_s": max(0, round(self.pause_until - time.time()))}
        t = self.root / "status.json.tmp"
        t.write_text(json.dumps(s, indent=1), encoding="utf-8")
        for _ in range(5):
            try:
                os.replace(t, self.root / "status.json")
                break
            except PermissionError:
                time.sleep(0.2)
        return s

    def back_off(self, e: Backoff, sent: float | None = None) -> None:
        """Pause everybody and halve the workers, once per incident: requests that were already under way when the service
        pushed back fail together, and 47 echoes of one refusal must not take 48 workers down to 1."""
        with self.lock:
            if sent is not None and sent <= self.incident_at:
                self.pause_until = max(self.pause_until, time.time() + (e.wait_s or 0))
                return
            self.incident_at = time.time()
            if isinstance(e, Hanging):       # a hung request already waits for minutes, so it cannot flood the service:
                floor = max(1, self.max // 4)       # a quarter of the workers goes on trying, with a short rest
                self.limit, self.good, w = max(min(self.limit, floor), self.limit // 2), 0, 30
            else:
                self.fail_run += 1
                self.limit, self.good = max(1, self.limit // 2), 0
                w = max(e.wait_s or 0, min(1800, 20 * 2 ** min(self.fail_run, 7)))
            self.pause_until = max(self.pause_until, time.time() + w)
            self.last = f"backing off {w:.0f}s: {e}"
        print(now(), self.last, flush=True)

    def enter(self) -> float:
        """Wait for the pause to end and for a free place under the current limit; returns the moment the request starts.
        Batches already handed to a worker wait here too, so a halved limit holds for them and not only for new ones."""
        with self.lock:
            self.waiting += 1
        try:
            while not self.halted():
                with self.lock:
                    left = self.pause_until - time.time()
                    if left <= 0 and self.busy < self.limit:
                        self.busy += 1
                        return time.time()
                time.sleep(min(5, max(0.1, left)))
            raise InterruptedError
        finally:
            with self.lock:
                self.waiting -= 1

    def leave(self) -> None:
        with self.lock:
            self.busy -= 1

    def fault(self, batch: tuple, since: float) -> str:
        """Who is to blame for a batch that hung again and again: its own "pages" when the other batches were clearly being
        answered in that time, the "service" when they hung as well or are still kept waiting by an earlier refusal,
        "unclear" when no other batch is left."""
        with self.lock:
            waiting = self.waiting
            # each other batch once, by its latest outcome: a few bad batches hang many times and must not outvote the good
            others = {b: good for at, b, good in self.outcomes if at >= since and b != batch}
        good = sum(others.values())
        hung = len(others) - good
        if not others:
            return "service" if waiting else "unclear"
        return "pages" if good >= 4 * hung else "service"

    def halted(self) -> bool:
        return (self.root / "STOP").exists() or (self.root / "STOPPED.json").exists()

    def spans(self, doc: dict) -> list[tuple[int, int]]:
        """The page batches of a deck to read."""
        return spans(doc["pages"])

    def finished(self, key: str, doc: dict) -> None:
        """Called once a deck's every batch is in a final state."""

    def one(self, pdf: bytes, doc: dict, span: tuple[int, int]) -> bool:
        """Read one batch to a final state. True = valid."""
        d = doc["sha256"]
        old = self.q.all("SELECT status,attempts,file FROM batch WHERE sha256=? AND prompt_sha=? AND first=? AND last=?", d, self.psha, *span)
        if old and old[0]["status"] in ("valid", "quarantined", "blank"):
            return old[0]["status"] != "quarantined"
        if old and old[0]["status"] == "waiting" and old[0]["file"]:
            ready = getattr(getattr(self.route, "image", None), "ready", None)
            if ready and not ready(old[0]["file"]):
                return True  # still counted as waiting, without rendering or replacing the job
        pages = range(span[0], span[1] + 1)
        if old and old[0]["status"] == "split":
            return all([self.one(pdf, doc, (p, p)) for p in pages])
        n = old[0]["attempts"] if old else 0
        hung, hung_from, rounds, batch = 0, 0.0, 0, (d, *span)
        while True:
            sent = self.enter()
            try:
                try:
                    rec, _ = read_batch(self.route, pdf, doc, span, self.template, n + 1)
                except Backoff as e:
                    self.back_off(e, sent)                    # before the place is free, or another request slips in
                    continue
                finally:
                    self.leave()
            except (Stop, InterruptedError):
                raise
            except Held as e:                             # no new attempt
                self.q.do("INSERT OR REPLACE INTO batch(sha256,prompt_sha,first,last,status,attempts,problems,file,finished_at) VALUES(?,?,?,?,?,?,?,?,?)",
                          d, self.psha, *span, e.status, n, e.why, e.job, now())
                return e.status != "quarantined"
            except Refused as e:                          # HTTP 400 and the like: this request, not the route
                with self.lock:
                    self.bad_request_run += 1
                    if self.bad_request_run >= 5:
                        raise Stop(f"five refused requests in a row: {e}") from e
                n += 1
                if n >= MECH_TRIES or len(pages) > 1:
                    self.q.do("INSERT OR REPLACE INTO batch(sha256,prompt_sha,first,last,status,attempts,problems,finished_at) VALUES(?,?,?,?,?,?,?,?)",
                              d, self.psha, *span, "split" if len(pages) > 1 else "quarantined", n, f"request refused: {e}"[:300], now())
                    return len(pages) > 1 and all([self.one(pdf, doc, (p, p)) for p in pages])
                continue
            except Exception as e:  # anything else is this page's trouble (a page that cannot be drawn, a hung request)
                slow, own, why = isinstance(e, TooSlow), False, f"{type(e).__name__}: {e}"[:300]
                if slow:
                    with self.lock:
                        self.outcomes.append((time.time(), batch, False))
                    hung += 1
                    hung_from = hung_from or sent
                    if hung <= HUNG_RETRIES:  # this request alone: nobody else pauses or slows
                        print(now(), f"one request hung and is sent again, {doc.get('symbol')} pages {span[0]}-{span[1]}: {why}", flush=True)
                        continue
                    blame = self.fault(batch, hung_from)
                    own, hung, hung_from = blame == "pages", 0, 0.0
                    if not own:
                        self.back_off(Hanging(f"{HUNG_RETRIES + 1} hung requests for one page batch: {why}"), sent)
                    if blame == "service" and rounds < SERVICE_ROUNDS:
                        rounds += 1                   # an outage never costs a good page its tries
                        continue
                n += 1
                print(now(), f"page trouble, {doc.get('symbol')} pages {span[0]}-{span[1]}, try {n}: {why}", flush=True)
                self.arc.add("errors", {"schema": "subq_deck_error/1", "at": now(), "sha256": d, "symbol": doc.get("symbol"),
                                        "first": span[0], "last": span[1], "attempt": n, "reason": why})
                with self.lock:
                    self.trouble_run += not slow
                    rest = not slow and self.trouble_run % TROUBLE_RUN == 0
                if rest:
                    self.back_off(Backoff(f"{self.trouble_run} pages in a row failed: {why}"), sent)
                split = len(pages) > 1 and (not slow or own or n >= MECH_TRIES)
                final = not split and len(pages) == 1 and n >= MECH_TRIES
                self.q.do("INSERT OR REPLACE INTO batch(sha256,prompt_sha,first,last,status,attempts,problems,finished_at) VALUES(?,?,?,?,?,?,?,?)",
                          d, self.psha, *span, "split" if split else "quarantined" if final else "retry", n, why, now())
                if split:
                    return all([self.one(pdf, doc, (p, p)) for p in pages])
                if final:
                    return False
                continue
            n += 1
            ok = rec["kind"] == "valid"
            file = self.arc.add("valid" if ok else "quarantine", rec)
            state = batch_status(rec, len(pages))
            split, final = state == "split", state in ("valid", "quarantined")
            self.q.mark_batch(d, self.psha, span, rec, file, state)
            with self.lock:
                self.bad_request_run = self.trouble_run = 0
                self.outcomes.append((time.time(), batch, True))
                if sent > self.incident_at:             # a late answer to a request sent before the refusal proves nothing
                    self.fail_run = 0
                    self.good += 1
                if self.good >= 20 and self.limit < self.max:
                    self.limit, self.good = min(self.max, self.limit + recovery_step(self.max)), 0
                if final:
                    self.recent = (self.recent + [ok])[-WARN_WINDOW:]
                    self.quality_warning()
            if split:
                return all([self.one(pdf, doc, (p, p)) for p in pages])
            if final:
                return ok

    def open_doc(self, f: sqlite3.Row) -> tuple[bytes, dict] | None:
        """Fetch, identify and deduplicate one filing. None = nothing to read."""
        try:
            pdf = self.web.pdf(f["url"])
            p = probe(pdf)
        except Backoff as e:
            self.q.do("UPDATE filing SET retry_at=?, note=? WHERE key=?", time.time() + max(600, e.wait_s or 0), str(e), f["key"])
            return None
        except Exception as e:
            t = f["tries"] + 1
            self.q.do("UPDATE filing SET tries=?, retry_at=?, status=?, note=? WHERE key=?", t, time.time() + 3600 * 4 ** t,
                      "fetch_failed" if t >= 4 else "new", f"{type(e).__name__}: {e}"[:300], f["key"])
            return None
        d = sha(pdf)
        ids = {k: f[k] for k in ("key", "exchange", "source_id", "symbol", "scrip", "isin", "isin_source", "company", "known_at", "title")}
        ids["source_url"] = f["url"] if not f["url"].startswith("bse:") else "https://www.bseindia.com/xml-data/corpfiling/AttachHis/" + f["url"][4:]
        self.q.do("UPDATE filing SET sha256=?, pages=?, text_sha256=? WHERE key=?", d, p["pages"], p["text_sha256"], f["key"])
        twin = self.q.all("""SELECT key,sha256 FROM filing WHERE key<>? AND status IN ('done','partial','waiting','reading') AND (sha256=? OR
            (text_sha256=? AND pages=? AND (isin=? OR symbol=?))) LIMIT 1""", f["key"], d, p["text_sha256"], p["pages"], f["isin"], f["symbol"])
        kind = "not_deck" if p["pages"] < MIN_PAGES else "duplicate" if twin else "read"
        self.arc.add("documents", {"schema": "subq_deck_document/1", "at": now(), "decision": kind, "same_as": dict(twin[0]) if twin else None,
                                   "sha256": d, "size_bytes": len(pdf), **p, **ids})
        if kind != "read":
            self.q.do("UPDATE filing SET status=?, note=?, done_at=? WHERE key=?", kind, twin[0]["key"] if kind == "duplicate" else f"{p['pages']} pages", now(), f["key"])
            return None
        path = self.root / "pdfs" / d[:2] / f"{d}.pdf"
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(pdf)
            os.replace(tmp, path)
        self.q.do("UPDATE filing SET status='reading' WHERE key=?", f["key"])
        return pdf, {"sha256": d, "size_bytes": len(pdf), **p, **ids}

    def run(self) -> None:
        self.q.do("UPDATE filing SET status='new' WHERE status='reading'")
        adopted = self.reconcile()
        if adopted:
            print(now(), "adopted from archive:", adopted, flush=True)
        open_docs: dict[str, dict] = {}
        todo: list[tuple[str, tuple[int, int]]] = []
        futs: dict[Any, str] = {}
        feed_at = beat = 0.0
        taken, feed = 0, None
        with ThreadPoolExecutor(self.max + 1) as ex:
            def submit() -> None:
                while todo and len(futs) < self.limit:
                    k, s = todo.pop(0)
                    futs[ex.submit(self.one, open_docs[k]["pdf"], open_docs[k]["doc"], s)] = k

            try:
                while not self.halted():
                    if feed is None and time.time() > feed_at and self.max_docs is None:
                        feed = ex.submit(self.refresh)
                    if feed is not None and feed.done():
                        feed_at, feed = time.time() + 1800, None
                    if time.time() > beat:
                        self.status("running" if time.time() >= self.pause_until else "backing_off")
                        beat = time.time() + 20
                    room = shutil.disk_usage(self.root).free >= MIN_FREE_GB * 1e9
                    if not room:
                        self.last = f"paused: under {MIN_FREE_GB} GB free on the drive"
                    while room and len(todo) < self.limit and (self.max_docs is None or taken < self.max_docs):
                        f = self.q.take()
                        if f is None:
                            break
                        got = self.open_doc(f)
                        if got:
                            taken += 1
                            sp = self.spans(got[1])
                            open_docs[f["key"]] = {"pdf": got[0], "doc": got[1], "left": len(sp), "bad": 0}
                            todo += [(f["key"], s) for s in sp]
                            submit()          # idle workers do not wait for the next deck to be opened
                        if time.time() > beat:
                            break
                    submit()
                    if not futs:
                        if self.max_docs is not None and not todo:
                            break
                        time.sleep(5)
                        continue
                    for fu in wait(futs, timeout=5, return_when=FIRST_COMPLETED)[0]:
                        k = futs.pop(fu)
                        o = open_docs[k]
                        try:
                            o["bad"] += not fu.result()
                        except (Stop, InterruptedError, OSError, sqlite3.Error):
                            raise
                        except Exception as e:  # never one deck's fault to end the run
                            print(now(), f"batch of {o['doc'].get('symbol')} failed: {type(e).__name__}: {e}"[:300], flush=True)
                            o["bad"] += 1
                        o["left"] -= 1
                        if not o["left"]:
                            held = self.q.all("SELECT COUNT(*) FROM batch WHERE sha256=? AND prompt_sha=? AND status='waiting'",
                                              o["doc"]["sha256"], self.psha)[0][0]
                            self.q.do("UPDATE filing SET status=?, done_at=?, note=? WHERE key=?",
                                      "waiting" if held else "partial" if o["bad"] else "done", now(),
                                      f"{held} pages wait for the image reader" if held else
                                      f"{o['bad']} batches in quarantine" if o["bad"] else None, k)
                            self.last = f"finished {o['doc']['symbol']} {o['doc']['known_at']} ({o['doc']['pages']} pages)"
                            print(now(), self.last, flush=True)
                            self.finished(k, o["doc"])
                            del open_docs[k]
            except Stop as e:
                self.last = f"STOPPED: {e}"
                write_stopped(self.root, e)
                print(now(), self.last, flush=True)
            except InterruptedError:
                pass
        self.status("stopped" if self.halted() else "finished")

    def refresh(self) -> None:
        t = dt.date.today()
        for what, fn in (("NSE", lambda: pull_nse(self.q, self.web, t - dt.timedelta(days=3), t)),
                         ("BSE", lambda: pull_bse(self.q, self.web, isin_cache(self.root, self.web), t - dt.timedelta(days=2), t))):
            try:
                print(now(), what, "feed: new decks", fn(), flush=True)
            except Exception as e:        # a feed outage never stops the reading
                print(now(), what, "feed failed:", type(e).__name__, str(e)[:200], flush=True)


def one_instance(root: Path):
    """Hold an OS lock for the life of the process; None when another run holds it."""
    root.mkdir(parents=True, exist_ok=True)
    f = open(root / "run.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def verify(root: Path) -> dict:
    """Read the whole archive back: every record parses, hashes match, no batch is stored valid twice, cost is 0."""
    seen: set[tuple] = set()
    out = dict.fromkeys("files valid quarantine duplicates hash_mismatch not_free unlisted_model pages rows not_in_checkpoint".split(), 0)
    listed = set((image_config(root) or {}).get("models", ()))
    q = Queue(root)
    for kind in ("valid", "quarantine"):
        for f in sorted((root / "archive" / kind).glob("*.gz")):
            out["files"] += 1
            for r in records(f):
                out[kind] += 1
                resp = json.loads(r["raw_final_event"])["response"] if r["raw_final_event"] else None
                if resp:
                    out["hash_mismatch"] += sha(reply_text(resp).encode()) != r["reply_sha256"]
                    if r["model"].get("route") == "image-queue":                     # our own reader: only a model the config lists
                        out["unlisted_model"] += resp.get("model") not in listed
                    elif resp.get("model") in ("beam-contributor", "hy4-flash"):     # deck_two_lane: the plan's allowance, no money
                        u = resp.get("usage") or {}
                        oc = u.get("opencode") or {}
                        money = [u.get("cost")]
                        if resp["model"] == "hy4-flash":                             # paid lane removed; old records stay readable
                            out["unlisted_model"] += not r.get("completed_at") or r["completed_at"][:10] >= HY4_REMOVED
                        else:
                            money += [oc.get("list_cost"), oc.get("allowance")]
                        out["not_free"] += oc.get("billing_source") != "go" or any(
                            isinstance(v, bool) or not isinstance(v, (int, float)) or v != 0 for v in money)
                    else:
                        try:
                            check_reply(resp)
                        except Stop:
                            out["not_free"] += 1
                if kind == "valid":
                    k = (r["doc"]["sha256"], r["prompt"]["template_sha256"], r["pages"]["first"])
                    out["duplicates"] += k in seen
                    seen.add(k)
                    out["pages"] += r["pages"]["last"] - r["pages"]["first"] + 1
                    out["rows"] += r["checks"]["rows"]
                    out["not_in_checkpoint"] += not q.all("SELECT 1 FROM batch WHERE record_id=?", r["record_id"])
    return out


def go_key() -> str:
    """The Go key in use (one fixed name, so a refusal stops the job instead of trying another account). Never printed."""
    from reality_engine.llm_go import GO_KEY_ENV, stored_env
    return stored_env().get(GO_KEY_ENV, "")


class LocalFile:
    def __init__(self, data: bytes):
        self.data = data

    def pdf(self, url: str) -> bytes:
        return self.data


def blind_read(pdf_path: Path, out: Path, template: str, workers: int) -> int:
    """Read one local deck through the production job into its own folder (quality tests); rows.json is only for grading."""
    job = Job(out, Route(go_key()), LocalFile(pdf_path.read_bytes()), template, workers, 1)
    job.q.add([dict(key="test:" + pdf_path.parent.name, exchange="test", source_id=None, symbol=None, scrip=None, isin=None, isin_source=None,
                    company=None, known_at="2026-01-01T00:00:00", title=None, url=str(pdf_path))])
    job.run()
    recs = sorted((r for f in (out / "archive" / "valid").glob("*.gz") for r in records(f)), key=lambda r: r["pages"]["first"])
    rows = [x for r in recs for x in parse_rows(reply_text(json.loads(r["raw_final_event"])["response"])) or []]
    (out / "rows.json").write_text(json.dumps(rows, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(job.status("finished")["batches"]), len(rows), "rows", [tuple(b) for b in job.q.all("SELECT first,last,status,attempts,problems,rows,seconds FROM batch ORDER BY 1,2")])
    return int(job.q.all("SELECT status FROM filing")[0][0] != "done")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("inventory")
    a.add_argument("--bse-db", type=Path)
    a.add_argument("--since", default="2020-01-01")
    a.add_argument("--nse-since")
    a.add_argument("--nse-until")
    a.add_argument("--bse-live-since")
    sub.add_parser("refresh")
    a = sub.add_parser("run")
    a.add_argument("--workers", type=int, default=4)
    a.add_argument("--max-docs", type=int)
    a.add_argument("--prompt", type=Path, default=PROMPT)
    sub.add_parser("status")
    sub.add_parser("verify")
    a = sub.add_parser("read")
    a.add_argument("pdf", type=Path)
    a.add_argument("--out", type=Path, required=True)
    a.add_argument("--workers", type=int, default=4)
    a.add_argument("--prompt", type=Path, default=PROMPT)
    o = ap.parse_args(argv)
    if o.cmd == "status":
        p = ROOT / "status.json"
        s = json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"state": "never run"}
        s["process_alive"] = one_instance(ROOT) is None
        if (ROOT / "STOPPED.json").exists():
            s["stopped"] = json.loads((ROOT / "STOPPED.json").read_text(encoding="utf-8"))
        print(json.dumps(s, indent=1))
        return 0
    if o.cmd == "verify":
        v = verify(ROOT)
        print(json.dumps(v, indent=1))
        return int(any(v[k] for k in ("duplicates", "hash_mismatch", "not_free", "unlisted_model")))
    if o.cmd == "inventory":
        q, web, t = Queue(ROOT), Web(), dt.date.today()
        isin = isin_cache(ROOT, web)
        print("BSE codes with ISIN", len(isin), flush=True)
        if o.bse_db:
            print("BSE history added", load_bse_history(q, o.bse_db, isin, o.since), flush=True)
        if o.bse_live_since:
            print("BSE live added", pull_bse(q, web, isin, dt.date.fromisoformat(o.bse_live_since), t), flush=True)
        if o.nse_since:
            print("NSE added", pull_nse(q, web, dt.date.fromisoformat(o.nse_since), dt.date.fromisoformat(o.nse_until) if o.nse_until else t), flush=True)
        for r in q.all("SELECT exchange,COUNT(*),SUM(isin IS NOT NULL),MIN(known_at),MAX(known_at) FROM filing GROUP BY 1"):
            print(*r)
        return 0
    template = o.prompt.read_text(encoding="utf-8") if o.cmd in ("run", "read") else ""
    if o.cmd == "read":
        return blind_read(o.pdf, o.out, template, o.workers)
    if o.cmd == "refresh":
        Job(ROOT, None, Web(), "", 1).refresh()
        return 0
    lock = one_instance(ROOT)
    if lock is None:
        print("already running")
        return 0
    if sha(template.encode()) not in TESTED_PROMPTS:
        print("this prompt version has not passed the blind test; production refuses it")
        return 1
    halt = [p.name for p in (ROOT / "STOPPED.json", ROOT / "STOP") if p.exists()]
    if halt:
        print("stop file present: " + ", ".join(halt))
        return 0
    try:
        route = Route(go_key())
    except Stop as e:
        write_stopped(ROOT, e)
        return 1
    Job(ROOT, route, Web(), template, o.workers, o.max_docs).run()
    lock.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
