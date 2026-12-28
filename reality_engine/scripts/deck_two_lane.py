"""Two-lane reader for investor presentations: replaces ``subq-savant-1.4-free``, withdrawn on 24 Dec 2026.

    lane "text"   beam-contributor (free on Go): the page as text pieces and filled shapes with box, size and colour
    lane "image"  our own image reader (none yet): the 2048 px picture; pages without usable text, and every page the text lane
                  failed. Without a reader, or before its reply, the page waits; that costs no attempt. No paid model reads pictures.

Prompt V6, checks, archive and queue stay those of ``subq_deck_archive``. Test and numbers: ``docs/DECK_READER.md``.
``install(job options)`` puts the lanes behind ``subq_deck_archive.read_batch``; ``deck_full_run.py run`` calls it.
"""
from __future__ import annotations

import contextlib
import json
import math
import os
import re
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path
from typing import Any

try:
    from reality_engine.scripts import subq_deck_archive as s
except ImportError:              # the flat copy in a laptop's folder
    import subq_deck_archive as s
try:
    from reality_engine import reader_input_guard as guard
except ImportError:
    import reader_input_guard as guard

URL = "https://opencode.ai/inference/go/openai/v1/chat/completions"
PRICE_LIST = "https://opencode.ai/inference/go/v1/models"
TEXT, IMAGE = "beam-contributor", "image"
EFFORT = "high"                            # beam with less thinking leaves out table cells
MAX_TOKENS = 60_000
PRICE_AGE_S = 300                          # the price list is read again after this time; every reply is checked as well
MIN_WORDS = 15                             # fewer words than this beside a picture: the page is a picture
HIDDEN = 0.5                               # share of invisible characters that marks an OCR layer under a scan
MAX_SHAPES, MAX_PICTURES = 250, 30
KEYS = tuple(str(i) for i in range(1, 16))
WAITING = "waiting_for_image_reader"
YOUNG_S = 60                               # a reply file this new may still be being written
CACHED_FILES = 64                          # parsed queue files held in memory
PAGE_KEYS = ("sha256", "page", "prompt_sha")     # a reply of the image reader is taken only when all three match

_HEAD = "The page images are attached to this message, each one after a line with its file name."
_GEO = ("Instead of an image the page is given as its printed text pieces and filled shapes, each with its box on the page, size and "
        "colour. The pieces run line by line from the top and from left to right. Panels and columns stand side by side: a heading "
        "belongs to the pieces under it with the same left and right position, never to the next line of the list. Work out tables from shared columns and rows, and charts from which label stands above or inside which bar, which "
        "period label stands under it and which legend text stands beside a shape of the same colour. If a figure cannot be tied to "
        "its period or series with certainty, leave that cell empty.")
_ROWS = ("Write each row as one JSON object on its own line. Use the cell number as the key and leave out every empty cell, for example "
         '{"1":"6","2":"table Income statement","3":"Revenue from operations","4":"56,165","5":"mn","6":"Rs","7":"FY25","12":"printed"}. '
         "Keys run from 1 to 15 with the meanings given above. ")


def note(lane: str) -> str:
    t = s.TRANSPORT_NOTE
    a, b = t.index("To keep the 15 cells"), t.index("Cover every page")
    t = t[:a] + _ROWS + t[b:]
    if lane == TEXT:
        assert _HEAD in t
        t = t.replace(_HEAD, _GEO)
    return t


class Waiting(Exception):
    """The image reader has not answered yet; ``job`` is the name of its job file."""

    def __init__(self, job: str | None = None):
        super().__init__(WAITING)
        self.job = job


def _finite(x: str) -> float:
    v = float(x)
    if not math.isfinite(v):
        raise ValueError("number is not finite")
    return v


def _loads(raw: bytes) -> dict | None:
    """One line of a queue file; None when it is cut, not JSON, not an object or holds NaN or Infinity."""
    try:
        v = json.loads(raw, parse_constant=_finite, parse_float=_finite)
    except (ValueError, RecursionError):
        return None
    return v if isinstance(v, dict) else None


def _whole(raw: bytes) -> bool:
    """A line that is complete JSON but not allowed (NaN, Infinity): nothing more is coming for it."""
    try:
        return isinstance(json.loads(raw), dict)
    except (ValueError, RecursionError):
        return False


def _key(v: dict) -> tuple | None:
    k = tuple(v.get(n) for n in PAGE_KEYS)
    return k if [type(x) for x in k] == [str, int, str] else None


def _faults(v: dict, models) -> list[str]:
    out = []
    if not (isinstance(v.get("model"), str) and v["model"] in models):
        out.append("model not listed in the config")
    sec = v.get("seconds")
    if (not all(isinstance(v.get(k), str) for k in ("text", "requested_at", "completed_at")) or type(sec) not in (int, float)
            or sec < 0 or not isinstance(v.get("usage"), (dict, type(None))) or not isinstance(v.get("finish"), (str, type(None)))):
        out.append("field types")
    return out


_LOCK_AT = 1 << 30                          # a byte far past any queue file; only the writers lock it


@contextlib.contextmanager
def _exclusive(f):
    if os.name == "nt":
        import msvcrt

        def at(mode):
            f.seek(_LOCK_AT)
            msvcrt.locking(f.fileno(), mode, 1)

        while True:
            try:
                at(msvcrt.LK_LOCK)             # waits about 10 s, then raises
                break
            except OSError:
                pass
        try:
            yield
        finally:
            f.flush()
            at(msvcrt.LK_UNLCK)
    else:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)
        try:
            yield
        finally:
            f.flush()
            fcntl.flock(f, fcntl.LOCK_UN)


def append_line(path: Path, value: dict, sync: bool = True) -> None:
    """Add one JSON line. A cut last line (power loss) is closed first, so it never takes the next one with it."""
    line = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "backslashreplace") + b"\n"
    with open(path, "a+b") as f, _exclusive(f):       # Windows appends of two processes overwrite each other
        end = f.seek(0, os.SEEK_END)
        if end:
            f.seek(end - 1)
            if f.read(1) != b"\n":
                line = b"\n" + line
        f.write(line)
        f.flush()
        if sync:
            os.fsync(f.fileno())


def _from_drive(job: dict) -> bytes:
    try:
        from reality_engine.scripts.deck_full_run import drive_get
    except ImportError:
        from deck_full_run import drive_get
    return drive_get(job)


def job_picture(job: dict, pdf: bytes | None = None, fetch=_from_drive) -> bytes:
    """The page picture of a job, rendered in memory. ``pdf`` is for a machine that holds the document elsewhere.
    A PDF that was removed from the laptop to make room is fetched again from ``job["drive"]``, in memory.
    Raises ValueError when the document or the picture is not the one the job names."""
    import pymupdf
    data = pdf
    if data is None:
        try:
            data = Path(job["path"]).read_bytes()
        except (FileNotFoundError, TypeError):
            if not job.get("drive"):
                raise
            data = fetch(job)
    if s.sha(data) != job["doc_sha256"]:
        raise ValueError("the document differs from the job")
    with s.FITZ, pymupdf.open(stream=data, filetype="pdf") as d:
        if not 1 <= job["page"] <= len(d):
            raise ValueError(f"page {job['page']} is not in a document of {len(d)} pages")
        p = d[job["page"] - 1]
        z = job["render"]["width"] / p.rect.width
        png = p.get_pixmap(matrix=pymupdf.Matrix(z, z)).tobytes("png")
    if s.sha(png) != job["sha256"]:
        raise ValueError(f"the picture differs from the job (PyMuPDF here {pymupdf.__version__}, job {job['render']['pymupdf']})")
    return png


IMAGE_FAILURE_LIMIT = 2


def image_job_id(key: tuple) -> str:
    return s.sha(":".join(map(str, key)).encode())[:24]


class FileQueue:
    """``read_image(page)`` through a folder, for a model on another machine. No picture is stored: see ``job_picture``.

    ``jobs/<document sha256>.jsonl``   one line a page, appended
    ``replies/<the same name>``        the reader appends one line a page (``append_line``); kept
    ``prompts/<prompt id>.json``       system note and prompt template, once
    ``rejected/<the same name>``       a note of every reply line that was not taken; the page stays waiting"""

    def __init__(self, folder: Path, models):
        self.jobs, self.replies, self.rejected, self.prompts = (folder / n for n in ("jobs", "replies", "rejected", "prompts"))
        for p in (self.jobs, self.replies, self.rejected, self.prompts):
            p.mkdir(parents=True, exist_ok=True)
            for t in p.glob("*.tmp"):                  # left by a cut run; a fresh one may be in use
                with contextlib.suppress(OSError):
                    if time.time() - t.stat().st_mtime > YOUNG_S:
                        t.unlink()
        self.models = frozenset(models)
        self.pdfs: Path | None = None                  # where the reading laptop keeps the PDFs
        self.lock = threading.RLock()
        self.cache: OrderedDict[Path, tuple] = OrderedDict()
        self.noted: dict[str, set[str]] = {}
        self.index: dict[tuple, str] = {}              # page -> job file: the same picture in two filings is one job
        for f in sorted(self.jobs.glob("*.jsonl")):
            for k in self._jobs(f.name):
                self.index[k] = f.name

    def _lines(self, path: Path) -> tuple[float, list]:
        try:
            st = path.stat()
            stamp = (st.st_size, st.st_mtime_ns)
            old = self.cache.get(path)
            if old is None or old[0] != stamp:
                old = (stamp, [(x, _loads(x)) for x in path.read_bytes().split(b"\n") if x.strip()])
        except OSError:                                # not there yet, or held for a moment
            return 0.0, []
        self.cache[path] = old
        self.cache.move_to_end(path)
        if len(self.cache) > CACHED_FILES:
            self.cache.popitem(last=False)
        return st.st_mtime, old[1]

    def _jobs(self, name: str) -> dict:
        return {k: v for _, v in self._lines(self.jobs / name)[1] if v and (k := _key(v))}

    def _set_aside(self, name: str, raw: bytes, why: str) -> None:
        path = self.rejected / name
        if name not in self.noted:
            self.noted[name] = {v.get("line_sha") for _, v in self._lines(path)[1] if v}
        h = s.sha(raw)
        if h not in self.noted[name]:
            append_line(path, {"at": s.now(), "line_sha": h, "why": why, "line": raw[:2000].decode("utf-8", "replace")})
            self.noted[name].add(h)
            print(s.now(), f"image reply set aside ({why}): {name}", flush=True)

    def _answer(self, name: str, key: tuple) -> dict | None:
        """The last reply line that fits this page. Unreadable lines are set aside once the file is YOUNG_S old."""
        changed, lines = self._lines(self.replies / name)
        if not lines:
            return None
        jobs, got = self._jobs(name), None
        for raw, v in lines:
            if v is None:
                if _whole(raw):
                    self._set_aside(name, raw, "number is not finite")
                elif time.time() - changed > YOUNG_S:
                    self._set_aside(name, raw, "not readable")
                continue
            k = _key(v)
            wrong = ["no such job"] if k not in jobs else _faults(v, self.models)
            if wrong:
                self._set_aside(name, raw, ", ".join(wrong))
            elif k == key:
                got = {x: v.get(x) for x in ("reply", "text", "finish", "usage", "model", "requested_at", "completed_at", "seconds")}
        return got

    def _loss(self, key: tuple) -> str | None:
        """Read the feeder's existing failure journal under the queue lock. A matching reply takes priority."""
        _, lines = self._lines(self.jobs.parent / "feeder" / "failures.jsonl")
        if not lines:
            return None
        identity = image_job_id(key)
        failures = [v for _, v in lines if v and v.get("id") == identity]
        if len(failures) >= IMAGE_FAILURE_LIMIT:
            return f"image_reader_failed {identity}: {failures[-1].get('reason', 'unknown')}"[:300]
        return None

    def ready(self, job: str) -> bool:
        """A matching reply, terminal failure or missing job requires collection."""
        try:
            name, sha, page, prompt_sha = job.split(":")
            key = (sha, int(page), prompt_sha)
        except ValueError:
            return True
        with self.lock:
            if key not in self._jobs(name):
                self.index.pop(key, None)
                return True
            return self._answer(name, key) is not None or self._loss(key) is not None

    def pending(self):
        """For the image reader: every job without a reply that fits, with ``queue_file``, the reply file to append to."""
        for f in sorted(self.jobs.glob("*.jsonl")):
            with self.lock:
                todo = [{**v, "queue_file": f.name} for k, v in self._jobs(f.name).items() if self._answer(f.name, k) is None]
            yield from todo

    def prompt(self, job: dict) -> tuple[str, str]:
        """(system, user) of a job, as they were hashed."""
        v = json.loads((self.prompts / f"{job['prompt_id']}.json").read_text(encoding="utf-8"))
        n = job["page"]
        user = f"{s.fill(v['template'], n, n)}\n\npages/{n:02}.png"
        if s.sha(f"{v['system']}\n{user}".encode()) != job["prompt_sha"]:
            raise ValueError("the prompt differs from the job")
        return v["system"], user

    def __call__(self, page: dict) -> dict:
        key = tuple(page[k] for k in PAGE_KEYS)
        with self.lock:
            name = self.index.get(key)
            if name and key in self._jobs(name):
                got = self._answer(name, key)
                if got:
                    return got
                if loss := self._loss(key):
                    raise s.Held("quarantined", loss, ":".join(map(str, (name, *key))))
            else:
                name = self.put(key, page)
        raise Waiting(":".join(map(str, (name, *key))))

    def put(self, key: tuple, page: dict) -> str:
        import pymupdf
        to = self.prompts / f"{page['prompt_id']}.json"
        if not to.exists():
            t = to.with_name(f"{to.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            t.write_text(json.dumps({"system": page["system"], "template": page["template"]}), encoding="utf-8")
            s.replace_file(t, to)
        name = f"{page['doc_sha256']}.jsonl"
        path = page.get("path") or (str(self.pdfs / f"{page['doc_sha256']}.pdf") if self.pdfs else None)
        append_line(self.jobs / name, {
            "schema": "deck_image_job/2", **dict(zip(PAGE_KEYS, key)), "prompt_id": page["prompt_id"], "doc_sha256": page["doc_sha256"],
            "path": path, "drive": page.get("drive"), "created_at": s.now(),
            "render": {"format": "png", "width": page["width"], "height": page["height"], "pymupdf": pymupdf.__version__}}, sync=False)
        self.index[key] = name
        return name


def image_reader(root: Path) -> FileQueue | None:
    """The configured ``read_image``; None (the default): every page that needs a picture waits."""
    c = s.image_config(root)
    return FileQueue(c["queue"], c["models"]) if c else None


def reading_order(pieces: list[dict], z: float) -> list[dict]:
    """Line by line from the top, each line from the left. A PDF keeps its pieces in the order they were drawn: a right panel
    drawn before the left one made the reader swap the half-year with the quarter."""
    lines: list[list[dict]] = []
    for q in sorted(pieces, key=lambda q: (q["bbox"][1] + q["bbox"][3]) / 2):
        mid = (q["bbox"][1] + q["bbox"][3]) / 2
        if lines and mid - (lines[-1][0]["bbox"][1] + lines[-1][0]["bbox"][3]) / 2 <= max(4 / z, .35 * q["size"]):
            lines[-1].append(q)
        else:
            lines.append([q])
    return [q for line in lines for q in sorted(line, key=lambda q: q["bbox"][0])]


def geometry(page: Any) -> str:
    """Text pieces and filled shapes on a page 1000 wide: enough to match bars, legends, columns and labels."""
    z = 1000 / page.rect.width
    box = lambda r: ",".join(str(round(v * z)) for v in r)
    pieces = [q for b in page.get_text("dict")["blocks"] for line in b.get("lines", []) for q in line["spans"] if q["text"].strip()]
    out = ["TEXT x0,y0,x1,y1 size colour | text"]
    out += [f"{box(q['bbox'])} {q['size'] * z:.0f} {q['color']:06x} | {q['text'].strip()}" for q in reading_order(pieces, z)]
    out.append("SHAPES x0,y0,x1,y1 fill")
    seen: dict[str, None] = {}
    for d in page.get_drawings():
        r, c = d["rect"], d.get("fill")
        if not c or len(c) != 3 or min(c) > .97 or (r.width * z < 3 and r.height * z < 3) or r.width > page.rect.width * .9:
            continue
        seen[box(r) + " %02x%02x%02x" % tuple(int(v * 255) for v in c)] = None
        if len(seen) >= MAX_SHAPES:
            break
    pictures = [box(i["bbox"]) for i in page.get_image_info()][:MAX_PICTURES]
    return "\n".join([*out, *seen, "PICTURES (content not given)", *pictures])


def hidden_share(page: Any) -> float:
    n = hid = 0
    for t in page.get_texttrace():
        k = len(t["chars"])
        n, hid = n + k, hid + (k if t["type"] == 3 or t["opacity"] == 0 else 0)
    return hid / n if n else 0.0


def lane_for(page: Any, attempt: int) -> str:
    """The text lane only sees the text layer, so scans, picture pages and second attempts go to the image lane."""
    words = page.get_text("text")
    if attempt > 1 or "�" in words or hidden_share(page) > HIDDEN:
        return IMAGE
    if len(words.split()) < MIN_WORDS and (page.get_image_info() or page.get_drawings()):
        return IMAGE
    return TEXT


def expand(text: str) -> list | None:
    """The reply as V6 rows (15 cells in order); None when it is not the agreed list. Nothing is repaired."""
    t = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip())
    try:
        v = json.loads(t)
    except ValueError:
        return None
    if not isinstance(v, list):
        return None
    return [[r.get(k) for k in KEYS] if isinstance(r, dict) and set(r) <= set(KEYS) else r for r in v]


_BARE = re.compile(r"(metric|measure|value|amount|figure|number|item|label|header|data|text|printed text|metric label)s?", re.I)
_FLOW = re.compile(r"revenue|sales|income from operations|total income|ebitda|volume", re.I)
_NOT_FLOW = re.compile(r"growth|margin|%|yoy|qoq|cagr|per |/|share|change|average|ratio|mix|contribution", re.I)
_SPAN = re.compile(r"\b(Q[1-4]|H1|9 ?M|FY)[ '’]*(?:FY)?[ '’]*(?:20)?(\d\d)\b", re.I)


def label_problems(rows: list) -> list[str]:
    """Two faults of the text lane that a script can prove: figures without a name, and a longer period of a year holding less
    than a quarter inside it. Such a page is asked for again by the image lane."""
    figs = [r for r in rows if r[3] and re.search(r"\d", r[3]) and len(r[3]) < 25]
    out = []
    if figs and sum(bool(_BARE.fullmatch((r[2] or "").strip()) or not (r[2] or "").strip()) for r in figs) > max(2, .1 * len(figs)):
        out.append("figures_without_name")
    held: dict[tuple, dict[str, set[float]]] = {}
    for r in figs:
        name, m = re.sub(r"\W+", " ", (r[2] or "").lower()).strip(), _SPAN.fullmatch((r[6] or "").strip())
        v = re.fullmatch(r"[^\d(\-–]*(\d[\d,]*(?:\.\d+)?)", r[3].strip())
        if m and v and _FLOW.search(name) and not _NOT_FLOW.search((r[2] or "") + " " + (r[4] or "")):
            key = (name, m[2], *(str(r[i] or "").lower() for i in (4, 7, 8, 9)))
            held.setdefault(key, {}).setdefault(m[1].upper().replace(" ", ""), set()).add(float(v[1].replace(",", "")))
    inside = {"H1": ("Q1", "Q2"), "9M": ("Q1", "Q2", "Q3", "H1"), "FY": ("Q1", "Q2", "Q3", "Q4", "H1", "9M")}
    for per in held.values():
        if any(len(per.get(a, ())) == 1 == len(per.get(b, ())) and max(per[a]) < max(per[b]) for a, bs in inside.items() for b in bs):
            out.append("longer_period_smaller_than_quarter")
            break
    return out


class Lanes:
    """The free text model on one Go key, with proof of price before and after each request, and the image reader if any."""

    def __init__(self, key: str, image: Any = None, http: Any = None):
        import requests
        if not key:
            raise s.Stop("no OpenCode Go key is set")
        self.http, self.image, self.lock = http or requests, image, threading.Lock()
        name = f"{os.environ.get('COMPUTERNAME', '')}:deck_two_lane:{TEXT}"
        self.head = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "User-Agent": "RealityEngine-DeckArchive/7.0",
                     "x-opencode-session": uuid.uuid5(uuid.NAMESPACE_URL, name).hex}
        self.seen: tuple[float, dict] = (0.0, {})

    def models(self) -> dict:
        with self.lock:
            at, m = self.seen
            if m and time.time() - at < PRICE_AGE_S:
                return m
            import requests
            try:
                r = self.http.get(PRICE_LIST, headers=self.head, timeout=30)
            except requests.RequestException as e:
                raise s.Backoff(f"price list not reachable: {type(e).__name__}") from e
            s.Route._status(r, r.text)
            try:
                m = {x["id"]: x for x in r.json()["data"]}
            except (ValueError, KeyError, TypeError) as e:
                raise s.Backoff("price list is not readable") from e
            if not m:
                raise s.Backoff("price list is empty")
            self.seen = (time.time(), m)
            return m

    def price_check(self) -> dict:
        e = self.models().get(TEXT)
        if e is None:
            raise s.Stop(f"{TEXT} is no longer in the Go model list")
        p = s.prices(e.get("cost")) if e.get("cost") else []
        if not p or any(x != 0 for x in p):
            raise s.Stop(f"price of {TEXT} is unknown or not zero: {json.dumps(e.get('cost'))[:300]}")
        return {"checked_at": s.now(), "url": PRICE_LIST, "cost": e.get("cost"), "canonical_id": e.get("canonical_id")}

    def check_reply(self, j: dict) -> dict:
        u = j.get("usage") or {}
        oc = u.get("opencode") or {}
        if j.get("model") != TEXT:
            raise s.Stop(f"reply came from another model: {j.get('model')!r}")
        money = [u.get("cost"), oc.get("list_cost"), oc.get("allowance")]
        if oc.get("billing_source") != "go" or any(isinstance(v, bool) or not isinstance(v, (int, float)) or v != 0 for v in money):
            raise s.Stop(f"reply of {TEXT} is not proven free of charge: cost={u.get('cost')!r}, {oc.get('billing_source')!r}")
        return u

    def ask(self, prompt: str, page: dict, geo: str) -> dict:
        import requests
        gate, name = self.price_check(), f"pages/{page['page']:02}.png"
        content = [{"type": "text", "text": f"{prompt}\n\n{name}\n{geo}"}]
        body = {"model": TEXT, "reasoning_effort": EFFORT, "max_tokens": MAX_TOKENS,
                "messages": [{"role": "system", "content": note(TEXT)}, {"role": "user", "content": content}]}
        t0, at = time.time(), s.now()
        try:
            r = self.http.post(URL, headers=self.head, json=body, timeout=(30, s.ASK_LIMIT_S))
        except requests.ReadTimeout as e:
            raise s.TooSlow(f"no reply in {s.ASK_LIMIT_S} s") from e
        except requests.exceptions.ChunkedEncodingError as e:
            raise s.TooSlow("broken reply") from e
        except requests.RequestException as e:
            raise s.Backoff(f"connection: {type(e).__name__}") from e
        s.Route._status(r, r.text)
        try:
            j = r.json()
            choice = j["choices"][0]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise s.TooSlow("reply is not readable") from e
        return {"reply": j, "text": choice["message"].get("content") or "", "finish": choice.get("finish_reason"), "price_check": gate,
                "usage": self.check_reply(j), "requested_at": at, "completed_at": s.now(), "seconds": round(time.time() - t0, 1)}


def read_page(route: Lanes, pdf: bytes, doc: dict, span: tuple[int, int], template: str, attempt: int) -> tuple[dict, list | None]:
    """Drop-in for ``subq_deck_archive.read_batch``: one page, one request, the same record shape for every later program.
    Raises ``s.Held`` for a blank, pending or exhausted image job without a new attempt."""
    import pymupdf
    if span[0] != span[1]:
        raise ValueError("the two-lane reader takes one page at a time")
    page = s.render(pdf, *span)[0]
    with s.FITZ, pymupdf.open(stream=pdf, filetype="pdf") as d:
        p = d[span[0] - 1]
        lane = lane_for(p, attempt)
        has_text, why = guard.check_text_input(p.get_text("text"))
        if not has_text:                           # nothing but a page number: only what is drawn can be read
            if not (p.get_image_info() or p.get_drawings()):
                raise s.Held("blank", why)
            lane = IMAGE
        geo = geometry(p) if lane == TEXT else ""
    if lane == IMAGE:
        seen, why = guard.check_image_input(page["png"])
        if not seen:
            raise s.Held("blank", why)
    prompt = s.fill(template, *span)
    if lane == TEXT:
        got = route.ask(prompt, page, geo)
        model = {"route": "opencode-go/" + TEXT, "endpoint": URL, "requested": TEXT, "served": got["reply"].get("model"),
                 "effort": EFFORT, "max_output_tokens": MAX_TOKENS, "response_id": got["reply"].get("id"),
                 "price_check": got["price_check"], "usage": got["usage"]}
    else:
        if route.image is None:
            raise s.Held("waiting", WAITING)
        system, user = note(IMAGE), f"{prompt}\n\npages/{span[0]:02}.png"
        try:
            got = route.image({**page, "system": system, "prompt": user, "prompt_sha": s.sha(f"{system}\n{user}".encode()),
                               "template": template, "prompt_id": s.sha(f"{system}\n{template}".encode())[:16],
                               "doc_sha256": doc["sha256"], "drive": doc.get("drive")})
        except Waiting as e:
            raise s.Held("waiting", WAITING, e.job) from e
        model = {"route": "image-queue", "endpoint": None, "requested": got["model"], "served": got["model"], "effort": None,
                 "max_output_tokens": None, "response_id": None, "price_check": None, "usage": got["usage"]}
    rows = expand(got["text"])
    val = s.validate(rows, [page])
    if lane == TEXT and rows and "row_shape" not in val["problems"]:
        val["problems"] += label_problems(rows)
    if got["finish"] != "stop":
        val["problems"].insert(0, "incomplete_reply")
    # the rows in the form of the earlier reader, so every store program reads both; the provider's own reply is kept beside it
    v6 = json.dumps([dict(zip(s.FIELDS, r)) if isinstance(r, list) else r for r in rows], ensure_ascii=False) if rows is not None else got["text"]
    event = {"type": "response.completed", "response": {
        "id": model["response_id"], "model": model["served"], "usage": got["usage"], "status": "completed" if got["finish"] == "stop" else "incomplete",
        "output": [{"type": "message", "content": [{"type": "output_text", "text": v6}]}]}}
    rec = {"schema": "subq_deck_raw/1", "record_id": uuid.uuid4().hex, "kind": "valid" if not val["problems"] else "quarantine",
           "doc": doc, "pages": {"first": span[0], "last": span[1], "of": doc["pages"]},
           "images": [{k: page[k] for k in ("page", "sha256", "width", "height")}],
           "render": {"rule": f"PyMuPDF {s.WIDTH}px wide PNG" if lane == IMAGE else "text pieces and shapes, page 1000 wide", "pymupdf": pymupdf.__version__},
           "prompt": {"template_sha256": s.sha(template.encode()), "filled_sha256": s.sha(prompt.encode()),
                      "transport_note_sha256": s.sha(note(lane).encode()), "geometry_sha256": s.sha(geo.encode()) if geo else None},
           "model": model, "lane": "text" if lane == TEXT else "image", "attempt": attempt, "requested_at": got["requested_at"],
           "completed_at": got["completed_at"], "seconds": got["seconds"], "checks": val,
           "raw_final_event": json.dumps(event, ensure_ascii=False), "raw_partial_text": None,
           "raw_reply": got["reply"], "reply_sha256": s.sha(v6.encode()), "verification": "unverified raw reading"}
    if lane == IMAGE:
        rec["final"] = True          # the same job would get the same reply: quarantine and go on
    return rec, rows


def install() -> None:
    """Put the lanes behind the queue: one page per request, a failed page is asked for again by the image lane."""
    s.read_batch, s.BATCH, s.ROUTE = read_page, 1, f"opencode-go/{TEXT}+image-queue"
