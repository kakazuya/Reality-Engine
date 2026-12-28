"""T-257. Every past investor presentation, read with prompt V6 on two laptops (two lanes: ``deck_two_lane.py``), each on its own OpenCode Go account.

Method, commands and limits: ``docs/DECK_READER.md`` ("Reading all past presentations"). Raw capture only.

    build  --listing L --filings live/state.db [--exclude-db DB]... [--exclude-json J]... --out DIR   (no network)
    sample --list list_msi.json --list list_hp.json -n 200     page estimate from random decks (fetches, never reads)
    fetch  -n 3 | --check | run [--workers 48] | start | stop | status                  in the laptop's folder
    give   --count N --out move.json   /   take --in move.json                          move unread decks between laptops

The laptop's folder holds this file, subq_deck_archive.py, deck_two_lane.py, reader_input_guard.py, deck_raw_v6.txt and
list_<msi|hp>.json; image_reader.json there names the image reader's queue folder and models (none: picture pages wait).
A page is skipped only when it is plain text with no figure, image or drawing. Quality failures never stop the reading;
any charge in money stops it at once.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import os
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
from pathlib import Path

try:
    from reality_engine.scripts import subq_deck_archive as s
except ImportError:              # the flat copy in a laptop's folder
    import subq_deck_archive as s
try:
    from reality_engine.scripts import deck_two_lane as lanes
except ImportError:
    import deck_two_lane as lanes

HERE = Path(__file__).resolve().parent
ROLES = {"MSI": "msi", "USER2_HP": "hp"}
DRIVE = "gdrive:InfoDiffusion_archive/decks"
PRICE_LIST = "https://opencode.ai/inference/go/v1/models"   # the list the working trial checks
MAX_WRITTEN = 190e9               # bytes this job may write on one laptop (the limit given is 200 GB)
MIN_FREE_GB = 30
AHEAD = 40                        # PDFs held on disk ahead of the reader
KEEP_WAITING = 20e9               # bytes of PDFs; below this, a deck waiting for a queued image reader keeps its PDF
FETCHERS = 6
IDS = "key exchange source_id symbol scrip isin isin_source company known_at title url".split()


# ---------------------------------------------------------------- the deck list
def file_name(url: str) -> str:
    return (url[4:] if url.startswith("bse:") else url.rsplit("/", 1)[-1]).lower()


def drive_name(x: dict) -> str:
    n = x["Name"]
    return (re.sub(r"^\d{8}_", "", n) if x["Path"].startswith("bse/") else n).lower()


def orphan(x: dict, sha: str) -> dict:
    """A held file that no filing of the queue names: identity comes from its Drive path (exchange/company/file)."""
    parts = x["Path"].split("/")
    ex, who = parts[0].upper(), parts[1] if len(parts) > 2 else None
    m = re.match(r"(\d{4})(\d\d)(\d\d)_", x["Name"]) or re.search(r"_(\d\d)(\d\d)(\d{4})\d{6}_", x["Name"])
    day = None
    if m:
        a, b, c = m.groups()
        day = f"{a}-{b}-{c}" if len(a) == 4 else f"{c}-{b}-{a}"
    return {"key": f"DRIVE:{sha[:20]}", "exchange": ex, "source_id": None, "symbol": who if ex == "NSE" else None,
            "scrip": who if ex == "BSE" else None, "isin": None, "isin_source": None, "company": who,
            "known_at": day and day + "T00:00:00", "title": x["Name"], "url": None}


def build(listing: list[dict], filings: list[dict], done_sha: set[str], done_text: set[str]) -> tuple[dict, dict]:
    """({'msi': decks, 'hp': decks}, counts). One deck per sha256; all of a company's decks go to one laptop."""
    by_name: dict[str, dict] = {}
    held: dict[str, dict] = {}
    for x in sorted(listing, key=lambda x: x["Path"]):
        sha = (x.get("Hashes") or {}).get("sha256")
        if sha:
            by_name.setdefault(drive_name(x), x)
            held.setdefault(sha, x)
    carried: dict[str, list[dict]] = collections.defaultdict(list)
    unmatched = 0
    for f in filings:
        x = by_name.get(file_name(f["url"] or ""))
        if x:
            carried[x["Hashes"]["sha256"]].append(f)
        else:
            unmatched += 1
    # a sha the queue already saw under another file name counts as read too
    decks, read = [], 0
    for sha, x in held.items():
        fs = sorted(carried.get(sha, []), key=lambda f: (f.get("known_at") or "9999", f["key"]))
        if sha in done_sha or any(f.get("sha256") in done_sha for f in fs):
            read += 1
            continue
        first = fs[0] if fs else orphan(x, sha)
        isin = next((f["isin"] for f in fs if f.get("isin")), None)
        symbol = next((f["symbol"] for f in fs if f.get("symbol")), first.get("symbol"))
        decks.append({**{k: first.get(k) for k in IDS}, "isin": isin, "symbol": symbol, "sha256": sha, "drive": x["Path"],
                      "size": x.get("Size"), "filings": [{k: f.get(k) for k in ("key", "exchange", "url", "known_at")} for f in fs]})
    # one company, one laptop: its NSE and BSE copies with different bytes meet the same duplicate-text rule
    alias: dict[str, str] = {}
    for d in decks:
        if d["isin"]:
            for k in (d["symbol"], d["scrip"]):
                if k:
                    alias[k] = d["isin"]

    def company(d: dict) -> str:
        return d["isin"] or alias.get(d["symbol"]) or alias.get(d["scrip"]) or d["symbol"] or d["scrip"] or d["sha256"]

    decks.sort(key=lambda d: (d["known_at"] or "", d["sha256"]), reverse=True)
    out: dict[str, list] = {"msi": [], "hp": []}
    side: dict[str, str] = {}
    size = collections.Counter(company(d) for d in decks)
    fixed = {company(d) for d in decks if not d["url"]}       # only Drive has these, and only the MSI reaches Drive
    load = {"msi": sum(size[c] for c in fixed), "hp": 0}
    for c in fixed:
        side[c] = "msi"
    for d in decks:
        c = company(d)
        if c not in side:
            side[c] = min(load, key=lambda h: (load[h], h))
            load[side[c]] += size[c]
        out[side[c]].append(d)
    counts = {"held_files": len(listing), "held_decks": len(held), "already_read": read, "left": len(decks),
              "msi": len(out["msi"]), "hp": len(out["hp"]), "drive_only": sum(not d["url"] for d in decks),
              "filings": len(filings), "filings_without_a_held_file": unmatched, "done_text_hashes": len(done_text)}
    return out, counts


def seen_in(db: Path) -> tuple[set[str], set[str]]:
    c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=60)
    try:
        rows = c.execute("SELECT sha256,text_sha256 FROM filing WHERE status IN ('done','partial')").fetchall()
    finally:
        c.close()
    return {r[0] for r in rows if r[0]}, {r[1] for r in rows if r[1]}


# ---------------------------------------------------------------- which pages
def choose(pdf: bytes) -> dict:
    """Page count, text hash and the page batches: every page except plain text without a figure, image or drawing."""
    import pymupdf as f
    out = s.probe(pdf)
    with s.FITZ, f.open(stream=pdf, filetype="pdf") as doc:
        want = [n for n, p in enumerate(doc, 1) if s.numbers(p.get_text("text")) or p.get_images() or p.get_drawings()]
    spans: list[list[int]] = []
    for n in want:
        if spans and n == spans[-1][1] + 1 and n - spans[-1][0] < s.BATCH:
            spans[-1][1] = n
        else:
            spans.append([n, n])
    return {**out, "read": len(want), "spans": [tuple(x) for x in spans]}


def crashes(path: Path) -> bool:
    """Does this PDF kill the program that draws it? Asked in a process of its own: such a crash cannot be caught."""
    try:
        r = subprocess.run([sys.executable, "-X", "utf8", "-B", str(Path(__file__).resolve()), "try", "--in", str(path)],
                           capture_output=True, timeout=300, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        return False
    return r.returncode not in (0, 1, 2)                 # 1: an ordinary error, which the reader itself records


# ---------------------------------------------------------------- fetching
def exchange_urls(d: dict) -> list[str]:
    urls = [f["url"] for f in d.get("filings", [])] or [d.get("url")]
    return list(dict.fromkeys(u for u in urls if u))


def drive_get(d: dict) -> bytes:
    exe = shutil.which("rclone") or os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Links\rclone.exe")
    # `cat` keeps the bytes in memory: the only write is the store's own, and the only one counted
    r = subprocess.run([exe, "cat", f"{DRIVE}/{d['drive']}"], capture_output=True, timeout=600,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if r.returncode or not r.stdout:
        raise OSError(f"rclone exit {r.returncode}")
    return r.stdout


class Store:
    """The laptop's PDFs: fetched ahead of the reader, hash-checked, removed once the deck is finished (Drive keeps it)."""

    def __init__(self, root: Path, sources: list):
        self.root, self.sources = root / "pdf", sources
        self.root.mkdir(parents=True, exist_ok=True)
        self.meter = root / "written.json"
        self.lock = threading.Lock()
        self.locks: dict[str, threading.Lock] = collections.defaultdict(threading.Lock)
        self.written, self.damaged = 0, False
        self.parked = root / "parked.txt"              # waiting decks removed for room: later read in memory only
        self.away = set(self.parked.read_text().split()) if self.parked.exists() else set()
        if self.meter.exists():
            try:
                self.written = int(json.loads(self.meter.read_text())["bytes"])
            except (ValueError, KeyError, TypeError, OSError):
                self.damaged = True                        # `Full` rebuilds an upper estimate from the queue
                self.written = self.on_disk()

    def on_disk(self) -> int:
        return sum(p.stat().st_size for p in self.root.glob("*.pdf"))

    def path(self, d: dict) -> Path:
        return self.root / f"{d['sha256']}.pdf"

    def over_limit(self) -> bool:
        return self.written >= MAX_WRITTEN

    def low_space(self) -> bool:
        return shutil.disk_usage(self.root).free < MIN_FREE_GB * 1e9

    def may_write(self) -> bool:
        return not self.over_limit() and not self.low_space()

    def save_meter(self) -> None:
        tmp = self.meter.with_suffix(".tmp")
        tmp.write_text(json.dumps({"bytes": self.written}))
        for _ in range(5):
            try:
                os.replace(tmp, self.meter)
                return
            except PermissionError:
                time.sleep(0.2)

    def count(self, n: int) -> None:
        with self.lock:
            self.written += n
            if not self.damaged:
                self.save_meter()

    def get(self, d: dict) -> bytes:
        with self.lock:
            one = self.locks[d["sha256"]]
        with one:                                          # the reader and the fetcher never write the same deck twice
            return self._get(d)

    def _get(self, d: dict) -> bytes:
        p = self.path(d)
        if p.exists():
            b = p.read_bytes()
            if s.sha(b) == d["sha256"]:
                return b
        if not self.may_write():
            raise s.Backoff(f"disk limit: under {MIN_FREE_GB} GB free or {MAX_WRITTEN / 1e9:.0f} GB written", 60)
        why, rest = [], None
        for source in self.sources:
            try:
                b = source(d)
            except s.Backoff as e:                  # a site resting after a refusal is not this deck's fault
                rest = e
                continue
            except Exception as e:
                why.append(f"{type(e).__name__}: {e}"[:120])
                continue
            if s.sha(b) != d["sha256"]:
                why.append("bytes differ from the Drive hash")
                continue
            if d["sha256"] in self.away:               # written and counted once already
                return b
            tmp = p.with_suffix(f".{threading.get_ident()}.part")
            tmp.write_bytes(b)
            os.replace(tmp, p)
            self.count(len(b))
            return b
        if rest:
            raise rest
        raise ValueError("; ".join(why)[:300])

    def drop(self, sha: str, waiting: bool = False) -> None:
        if waiting and sha not in self.away:
            with self.lock:
                self.away.add(sha)
                with open(self.parked, "a") as f:
                    f.write(sha + "\n")
        try:
            (self.root / f"{sha}.pdf").unlink(missing_ok=True)
        except PermissionError:                            # being read right now; it goes with the next clean-up
            pass


def sources_for(role: str, web: s.Web | None = None) -> list:
    web = web or s.Web()

    def exchange(d: dict) -> bytes:
        err: Exception = ValueError("no exchange address")
        for u in exchange_urls(d):
            try:
                b = web.pdf(u)
            except s.Backoff:
                raise
            except Exception as e:
                err = e
                continue
            if s.sha(b) == d["sha256"]:
                return b
            err = ValueError("exchange copy differs from the Drive hash")
        raise err

    return [drive_get, exchange] if role == "msi" else [exchange]


# ---------------------------------------------------------------- the reading
class Full(s.Job):
    """``Job`` over a fixed list: PDFs from the store, chosen pages only, no feed refresh."""

    def __init__(self, root: Path, route, template: str, workers: int, decks: list[dict], store: Store, done_text: set[str]):
        super().__init__(root, route, None, template, workers, max_docs=10**9)
        self.store, self.done_text = store, done_text
        self.q.add([{k: d.get(k) for k in IDS} | {"url": d.get("url") or ""} for d in decks if not self.moved(d["key"])])
        self.decks = {d["key"]: d for d in decks}
        if isinstance(getattr(route, "image", None), lanes.FileQueue):
            route.image.pdfs = store.root                  # the path a job names
        self.chosen: dict[str, list] = {}
        self.unlisted()
        self.q.take = self.take_ready
        for part in store.root.glob("*.part"):             # left by a cut run; this process holds the lock
            part.unlink(missing_ok=True)
        if store.damaged:
            gone = sum(self.decks[r["key"]].get("size") or 0 for r in self.q.all("SELECT key FROM filing WHERE status NOT IN ('new','moved')")
                       if r["key"] in self.decks)
            store.written, store.damaged = int(1.1 * (gone + store.on_disk())) + 2_000_000_000, False
            store.save_meter()
            print(s.now(), f"written.json was unreadable: upper estimate {store.written / 1e9:.1f} GB", flush=True)

    def moved(self, key: str) -> bool:
        return bool(self.q.all("SELECT 1 FROM filing WHERE key=? AND status='moved'", key))

    def unread(self, sha: str, spans: list) -> list:
        """Single pages of the chosen spans that no valid batch of the earlier three-page reader covers and that are not blank."""
        if s.BATCH > 1:
            return spans
        have = {n for b in self.q.all("SELECT first,last FROM batch WHERE sha256=? AND prompt_sha=? AND status IN ('valid','blank')", sha, self.psha)
                for n in range(b["first"], b["last"] + 1)}
        return [(n, n) for a, z in spans for n in range(a, z + 1) if n not in have]

    def reopen_waiting(self) -> int:
        """Reopen on the first actionable page. Outstanding siblings keep their waiting checkpoints."""
        image = getattr(self.route, "image", None)
        if image is None:
            return 0
        n = 0
        for f in self.q.all("SELECT key,sha256 FROM filing WHERE status='waiting'"):
            jobs = self.q.all("SELECT file FROM batch WHERE sha256=? AND prompt_sha=? AND status='waiting'", f["sha256"], self.psha)
            if f["key"] in self.decks and (not jobs or any(
                    not j["file"] or getattr(image, "ready", bool)(j["file"]) for j in jobs)):
                self.q.do("UPDATE filing SET status='new', retry_at=0 WHERE key=? AND status='waiting'", f["key"])
                n += 1
        return n

    def waiting_pages(self) -> tuple[int, int]:
        """(pages, decks) of this list that wait for the image reader."""
        return tuple(self.q.all("""SELECT COUNT(*),COUNT(DISTINCT sha256) FROM batch WHERE status='waiting' AND prompt_sha=?
            AND sha256 IN (SELECT sha256 FROM filing WHERE status='waiting')""", self.psha)[0])

    def unlisted(self) -> None:
        """Filings of the queue that this laptop's list does not hold (decks kept back for a test) are not read; they come
        back by themselves when the list holds them again."""
        rows = self.q.all("SELECT key,status FROM filing WHERE status IN ('new','reading','waiting','not_listed')")
        for r in rows:
            if (r["key"] in self.decks) == (r["status"] == "not_listed"):    # a filing that returns is read again as new
                self.q.do("UPDATE filing SET status=? WHERE key=?", "new" if r["status"] == "not_listed" else "not_listed", r["key"])

    def spans(self, doc: dict) -> list:
        return self.chosen[doc["sha256"]]

    def finished(self, key: str, doc: dict) -> None:
        waits = getattr(self.route, "image", None) is not None and self.q.all(
            "SELECT 1 FROM batch WHERE sha256=? AND prompt_sha=? AND status='waiting' LIMIT 1", doc["sha256"], self.psha)
        if not waits or self.store.on_disk() > KEEP_WAITING:
            self.store.drop(doc["sha256"], waiting=bool(waits))

    def status(self, state: str) -> dict:
        v = super().status(state)
        v |= {"decks_in_list": len(self.decks), "written_gb": round(self.store.written / 1e9, 2),
              "free_gb": round(shutil.disk_usage(self.root).free / 1e9, 1)}
        t = self.root / "summary.json.tmp"
        keep = "state at last filings batches last_10_min last_hour workers_now decks_in_list written_gb free_gb".split()
        t.write_text(json.dumps({k: v[k] for k in keep}, indent=1), encoding="utf-8")
        try:
            os.replace(t, self.root / "summary.json")
        except PermissionError:
            pass
        return v

    def settle(self, key: str, status: str, note: str) -> None:
        self.q.do("UPDATE filing SET status=?, note=?, done_at=? WHERE key=?", status, note[:300], s.now(), key)

    def weed(self) -> list[str]:
        """Before reading: set aside every waiting PDF that crashes the drawing program, else each start dies on it again."""
        from concurrent.futures import ThreadPoolExecutor
        rows = [r["key"] for r in self.q.all("SELECT key FROM filing WHERE status IN ('new','reading') ORDER BY known_at DESC, key")
                if r["key"] in self.decks and self.store.path(self.decks[r["key"]]).exists()]
        with ThreadPoolExecutor(4) as ex:
            bad = [k for k, b in zip(rows, ex.map(lambda k: crashes(self.store.path(self.decks[k])), rows)) if b]
        for key in bad:
            self.settle(key, "pdf_crash", "drawing a page kills PyMuPDF; read it with another program")
            self.store.drop(self.decks[key]["sha256"])
            print(s.now(), f"set aside {self.decks[key].get('symbol')} {key}: its PDF crashes the drawing program", flush=True)
        return bad

    def open_doc(self, f):
        """Fetch and prepare one deck. No trouble of one deck ends the run."""
        d, key = self.decks[f["key"]], f["key"]
        if self.store.over_limit() and not self.store.path(d).exists():
            raise s.Stop(f"written limit reached: {self.store.written / 1e9:.0f} GB of {MAX_WRITTEN / 1e9:.0f} GB on this laptop")
        try:
            return self.prepare(d, key)
        except s.Stop:
            raise
        except s.Backoff as e:
            self.q.do("UPDATE filing SET status='new', retry_at=?, note=? WHERE key=?", time.time() + (e.wait_s or 600), str(e), key)
            self.last = f"paused: {e}"
            time.sleep(5)
        except Exception as e:
            t = f["tries"] + 1
            why = f"{type(e).__name__}: {e}"[:300]
            self.q.do("UPDATE filing SET tries=?, retry_at=?, status=?, note=? WHERE key=?", t, time.time() + 600 * t,
                      "fetch_failed" if t >= 4 else "new", why, key)
            if t >= 4:
                self.store.drop(d["sha256"])
                print(s.now(), f"gave up on {d.get('symbol')} {key}: {why}", flush=True)
        return None

    def prepare(self, d: dict, key: str):
        pdf = self.store.get(d)
        p = choose(pdf)
        sha, spans = d["sha256"], p.pop("spans")
        read = p.pop("read")
        self.q.do("UPDATE filing SET sha256=?, pages=?, text_sha256=? WHERE key=?", sha, p["pages"], p["text_sha256"], key)
        ids = {k: d.get(k) for k in IDS if k != "url"}
        url = d.get("url") or ""
        ids["source_url"] = url if not url.startswith("bse:") else "https://www.bseindia.com/xml-data/corpfiling/AttachHis/" + url[4:]
        twin = self.q.all("""SELECT key FROM filing WHERE key<>? AND status IN ('done','partial','waiting','reading') AND text_sha256=? AND pages=?
            AND (isin=? OR symbol=?) LIMIT 1""", key, p["text_sha256"], p["pages"], d.get("isin"), d.get("symbol"))
        kind = ("not_deck" if p["pages"] < s.MIN_PAGES else "duplicate" if twin or p["text_sha256"] in self.done_text
                else "no_page_needed" if not spans else "read")
        doc = {"sha256": sha, "size_bytes": len(pdf), **p, **ids, "drive": d["drive"], "filings": d["filings"]}
        self.arc.add("documents", {"schema": "subq_deck_document/1", "at": s.now(), "decision": kind, "pages_chosen": read, "spans": spans, **doc})
        if kind != "read":
            self.settle(key, kind, f"same text as {twin[0]['key']}" if twin else f"{p['pages']} pages")
            self.store.drop(sha)
            return None
        spans = self.unread(sha, spans)
        if not spans:
            self.settle(key, "done", "every page was read before")
            self.store.drop(sha)
            return None
        self.chosen[sha] = spans
        self.q.do("UPDATE filing SET status='reading' WHERE key=?", key)
        return pdf, doc

    def take_ready(self):
        """The newest deck whose PDF is already here, so the reader never waits on a download another deck does not need."""
        rows = self.q.all("SELECT * FROM filing WHERE status='new' AND retry_at<=? ORDER BY known_at DESC, key LIMIT ?", time.time(), AHEAD)
        return next((r for r in rows if self.store.path(self.decks[r["key"]]).exists()), rows[0] if rows else None)

    # decks still to do, in reading order
    def ahead(self, n: int) -> list[dict]:
        return [self.decks[r["key"]] for r in self.q.all(
            "SELECT key FROM filing WHERE status='new' AND retry_at<=? ORDER BY known_at DESC, key LIMIT ?", time.time(), n)]

    def prefetch(self, stop: threading.Event) -> None:
        from concurrent.futures import ThreadPoolExecutor

        failed: dict[str, float] = {}
        looked = time.time()

        def one(d: dict) -> None:
            try:
                if not stop.is_set():
                    self.store.get(d)
            except Exception:
                failed[d["key"]] = time.time() + 600   # open_doc meets the same error and records it

        with ThreadPoolExecutor(FETCHERS) as ex:
            while not stop.is_set() and not self.halted():
                if time.time() - looked > 600:          # a run lasts for days: image replies must not wait for its end
                    self.reopen_waiting()
                    looked = time.time()
                if not self.store.may_write():
                    stop.wait(60)
                    continue
                want = [d for d in self.ahead(AHEAD) if not self.store.path(d).exists() and failed.get(d["key"], 0) < time.time()]
                list(ex.map(one, want))
                stop.wait(5 if not want else 0.5)

    def rest(self, seconds: int = 60) -> None:
        """A minute's wait that still sees STOP within 5 seconds."""
        for _ in range(seconds // 5):
            if self.halted():
                return
            time.sleep(5)

    def read_all(self) -> None:
        stop = threading.Event()
        t = threading.Thread(target=self.prefetch, args=(stop,), daemon=True)
        t.start()
        try:
            while True:
                while self.store.low_space() and not self.halted():
                    self.last = f"waiting: under {MIN_FREE_GB} GB free on the drive"
                    self.status("waiting")
                    self.rest()
                if self.halted():
                    break
                self.reopen_waiting()
                self.run()
                if self.halted():
                    break
                if not self.q.all("SELECT 1 FROM filing WHERE status IN ('new','reading') LIMIT 1"):
                    pages, decks = self.waiting_pages()
                    if pages:
                        self.last = f"{'waiting' if getattr(self.route, 'image', None) else 'ended'}: {pages} pages of {decks} decks wait for an image reader"
                    if not pages or not getattr(self.route, "image", None):
                        self.status("finished")
                        break
                self.status("waiting")                  # every remaining deck waits for a retry, a reply or disk
                self.rest()
        finally:
            stop.set()


# ---------------------------------------------------------------- moving decks between laptops
def give(job: s.Job, decks: list[dict], count: int) -> dict:
    """Take `count` unfinished decks (oldest first) out of this laptop's queue, with the batches already read."""
    by = {d["key"]: d for d in decks}
    job.q.do("UPDATE filing SET status='new' WHERE status='reading'")
    rows = job.q.all("SELECT key,sha256 FROM filing WHERE status IN ('new','fetch_failed') ORDER BY (status='fetch_failed') DESC, known_at, key LIMIT ?", count)
    out = {"decks": [], "batches": []}
    for r in rows:
        out["decks"].append(by[r["key"]])
        out["batches"] += [dict(b) for b in job.q.all("SELECT * FROM batch WHERE sha256=?", by[r["key"]]["sha256"])]
        job.q.do("UPDATE filing SET status='moved' WHERE key=?", r["key"])
    return out


def take(job: s.Job, moved: dict, decks: list[dict]) -> list[dict]:
    """Add given decks to this laptop's list; their read batches are never read again."""
    have = {d["key"] for d in decks}
    for b in moved["batches"]:
        job.q.do(f"INSERT OR IGNORE INTO batch({','.join(b)}) VALUES({','.join('?' * len(b))})", *b.values())
    for d in moved["decks"]:
        job.q.do("UPDATE filing SET status='new', tries=0, retry_at=0 WHERE key=?", d["key"])
    return decks + [d for d in moved["decks"] if d["key"] not in have]


# ---------------------------------------------------------------- commands
def key_for(role: str) -> str:
    """This laptop's own OpenCode Go key. Never printed, logged or written."""
    if role == "msi":
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, "Environment") as env:
            return winreg.QueryValueEx(env, "OPENCODE_GO_API_KEY_2")[0]
    cli = Path(os.environ["LOCALAPPDATA"]) / "OpenCodeCLI/bin/opencode.exe"
    r = subprocess.run([str(cli), "auth", "export", "opencode-go", "--standalone", "--log-level", "none"], capture_output=True,
                       timeout=35, creationflags=0x08000000)
    a = [v for v in json.loads(r.stdout) if v["active"] and v["integrationID"] == "opencode-go" and v["value"]["type"] == "key"]
    if len(a) != 1:
        raise s.Stop("no single active OpenCode Go key")
    return a[0]["value"]["key"]


def free_route(role: str, root: Path):
    """Both lanes of ``deck_two_lane``: this laptop's own key and the configured image reader; one page per request from here on."""
    key = key_for(role)
    lanes.install()
    rt = lanes.Lanes(key, lanes.image_reader(root))
    return rt, hashlib.sha256(key.encode()).hexdigest()[:8]


def load(root: Path, role: str) -> tuple[list[dict], set[str]]:
    v = json.loads((root / f"list_{role}.json").read_text(encoding="utf-8"))
    return v["decks"], set(v["done_text"])


def save(path: Path, value) -> None:
    t = path.with_suffix(".tmp")
    t.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(t, path)


def estimate(root: Path, decks: list[dict], n: int, role: str) -> dict:
    """Pages, pages to read and requests of `n` random unread decks; the PDFs are removed again."""
    from concurrent.futures import ThreadPoolExecutor
    store = Store(root / "sample", sources_for(role))
    pick = random.Random(257).sample(decks, min(n, len(decks)))

    def one(d):
        try:
            p = choose(store.get(d))
            return p["pages"], p["read"], len(p["spans"]), d["size"]
        except Exception as e:
            return type(e).__name__
        finally:
            store.drop(d["sha256"])

    with ThreadPoolExecutor(FETCHERS) as ex:
        got = list(ex.map(one, pick))
    ok = [g for g in got if isinstance(g, tuple)]
    pages, read, req = (sum(g[i] for g in ok) / len(ok) for i in (0, 1, 2))
    sd = (sum((g[1] - read) ** 2 for g in ok) / max(1, len(ok) - 1)) ** 0.5
    return {"sampled": len(ok), "failed": dict(collections.Counter(g for g in got if isinstance(g, str))), "pages_per_deck": round(pages, 2),
            "read_per_deck": round(read, 2), "read_per_deck_95pct": round(1.96 * sd / len(ok) ** 0.5, 2), "requests_per_deck": round(req, 2),
            "mb_per_deck": round(sum(g[3] for g in ok) / len(ok) / 1e6, 2)}


def start(root: Path, workers: int) -> None:
    """A detached process with no window that outlives the SSH session (no scheduled task)."""
    (root / "STOP").unlink(missing_ok=True)
    cmd = f'cmd /c ""{sys.executable}" -u -X utf8 -B "{root / "deck_full_run.py"}" run --workers {workers} >> "{root / "run.log"}" 2>&1"'
    ps = ("$si=New-CimInstance -ClassName Win32_ProcessStartup -ClientOnly -Property @{ShowWindow=[uint16]0};"
          "$r=Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{CommandLine=$env:DECK_CMD;CurrentDirectory=$env:DECK_DIR;"
          "ProcessStartupInformation=$si};\"started pid $($r.ProcessId) code $($r.ReturnValue)\"")
    subprocess.run(["powershell", "-NoProfile", "-Command", ps], env={**os.environ, "DECK_CMD": cmd, "DECK_DIR": str(root)}, check=True)


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices="build sample fetch check run start stop status give take try".split())
    ap.add_argument("--root", type=Path, default=HERE)
    ap.add_argument("--role", choices=("msi", "hp"), default=ROLES.get(os.environ.get("COMPUTERNAME", "").upper()))
    ap.add_argument("--workers", type=int, default=48)
    ap.add_argument("-n", type=int, default=3)
    ap.add_argument("--list", type=Path, action="append", default=[])
    ap.add_argument("--listing", type=Path)
    ap.add_argument("--filings", type=Path)
    ap.add_argument("--exclude-db", type=Path, action="append", default=[])
    ap.add_argument("--exclude-json", type=Path, action="append", default=[])
    ap.add_argument("--count", type=int, default=0)
    ap.add_argument("--in", dest="in_", type=Path)
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    root = a.root.resolve()

    if a.cmd == "try":
        pdf = a.in_.read_bytes()
        for span in choose(pdf)["spans"]:
            s.render(pdf, *span)
        return
    if a.cmd == "build":
        done, text = set(), set()
        for db in [a.filings, *a.exclude_db]:
            x, y = seen_in(db)
            done |= x
            text |= y
        for j in a.exclude_json:
            for d in json.loads(j.read_text(encoding="utf-8")):
                done.add(d["sha256"])
                if d.get("text_sha256"):
                    text.add(d["text_sha256"])
        c = sqlite3.connect(f"file:{a.filings.as_posix()}?mode=ro", uri=True, timeout=60)
        c.row_factory = sqlite3.Row
        filings = [dict(r) for r in c.execute("SELECT * FROM filing")]
        c.close()
        lists, counts = build(json.loads(a.listing.read_text(encoding="utf-8-sig")), filings, done, text)
        a.out.mkdir(parents=True, exist_ok=True)
        for role, decks in lists.items():
            save(a.out / f"list_{role}.json", {"built": s.now(), "done_text": sorted(text), "decks": decks})
        save(a.out / "counts.json", counts)
        print(json.dumps(counts))
        return
    if a.cmd == "sample":
        decks = [d for p in a.list for d in json.loads(p.read_text(encoding="utf-8"))["decks"]]
        print(json.dumps(estimate(root, decks, a.n, a.role)))
        return
    if a.cmd == "status":
        p = root / "capture" / "summary.json"
        print(p.read_text(encoding="utf-8") if p.exists() else '{"state": "not started"}')
        stopped = root / "capture" / "STOPPED.json"
        if stopped.exists():
            print(stopped.read_text(encoding="utf-8"))
        return
    if a.cmd == "stop":
        (root / "STOP").write_text(s.now())
        print("stop requested; requests in flight finish first")
        return
    if a.cmd == "start":
        start(root, a.workers)
        return

    if not a.role:
        ap.error("unknown machine: give --role")
    decks, done_text = load(root, a.role)
    store = Store(root, sources_for(a.role))
    if a.cmd == "fetch":
        for d in decks[: a.n]:
            b = store.get(d)
            print(d["symbol"], d["known_at"], len(b), "bytes, hash ok", json.dumps({k: v for k, v in choose(b).items() if k in ("pages", "read")}))
            store.drop(d["sha256"])
        return
    template = (root / "deck_raw_v6.txt" if (root / "deck_raw_v6.txt").exists() else s.PROMPT).read_text(encoding="utf-8")
    if s.sha(template.encode()) not in s.TESTED_PROMPTS:
        raise SystemExit("prompt differs from the tested one")
    if a.cmd == "check":
        rt, mark = free_route(a.role, root / "capture")
        print(a.role, "list", len(decks), "decks; key fingerprint", mark, "; free price", json.dumps(rt.price_check()["cost"]),
              "; image reader", sorted(rt.image.models) if rt.image else "none, picture pages wait")
        return
    cap = root / "capture"
    hold = s.one_instance(cap)
    if hold is None:
        print("already running")
        return
    with hold:
        if a.cmd in ("give", "take"):
            job = Full(cap, None, template, a.workers, decks, store, done_text)
            if a.cmd == "give":
                v = give(job, decks, a.count)
                save(a.out, v)
                print("gave", len(v["decks"]), "decks,", len(v["batches"]), "read batches")
            else:
                all_ = take(job, json.loads(a.in_.read_text(encoding="utf-8")), decks)
                save(root / f"list_{a.role}.json", {"built": s.now(), "done_text": sorted(done_text), "decks": all_})
                print("list now", len(all_), "decks")
            return
        if (cap / "STOPPED.json").exists():
            print(s.now(), "held by capture/STOPPED.json; read its reason before removing it")
            return
        if os.name == "nt":
            import ctypes
            ctypes.windll.kernel32.SetThreadExecutionState(0x80000001)   # no idle sleep while reading
        rt, mark = free_route(a.role, cap)
        job = Full(cap, rt, template, a.workers, decks, store, done_text)

        (cap / "STOP").unlink(missing_ok=True)
        (root / "STOP").unlink(missing_ok=True)

        def watch() -> None:                             # `stop` writes beside the script, the job watches its own folder
            while not (root / "STOP").exists():
                time.sleep(2)
            (cap / "STOP").write_text(s.now())

        threading.Thread(target=watch, daemon=True).start()
        print(s.now(), a.role, "start", len(decks), "decks, key fingerprint", mark, flush=True)
        job.weed()
        job.read_all()
        print(s.now(), "ended:", job.last, flush=True)


if __name__ == "__main__":
    main()
