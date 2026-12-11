"""Free Muse Ember bulk-reading path for AR atom extraction (T-313 r2).

Shivam 10 Dec 2026: the Colab unit budget no longer caps page delivery -
Colab (Qwen) reads what its units cover, free Muse Ember 1.1 reads the
rest. This module is the Ember half (docs/AR_ATOM_CONTRACT.md):

- deterministic Colab/Ember assignment of the worklist (``build_assignment``:
  worklist order, P0 first; the first ``colab_docs`` go to Colab, the rest
  to Ember);
- a resumable runner (``run_ember_extraction``) that reads the selected
  pages of Ember-assigned docs through two lanes in rotation order
  Go -> Muse Code, rotating to the next lane only on a free-limit
  error, with ``--workers N`` threads and a per-lane concurrency ceiling.
  OpenCode Zen (``opencode/...``) lanes are never used (Shivam ruling
  10 Dec 2026, main 9a7c5508: NEVER OpenCode Zen, not even as fallback);
- the same shard format the loader takes (``write_shard_pair`` from
  ``ar_extract_vllm``), so Ember shards load with ``--shards-dir`` (or as
  the ``--second-reader-dir`` two-reader merge). Every row carries Ember
  provenance: reader, read_model/read_gateway/read_harness, model_name,
  prompt_fp and the read time (``read_at``/``extracted_at``), stamped by
  ``validate_rows`` through its provenance parameters;
- transports are injectable callables ``(lane, messages, doc) -> reply``:
  ``OpencodeCliTransport`` shells out to ``opencode run`` (the deck/AR-queue
  pattern: prompt file attached, no tools, stdout is the reply),
  ``MuseCliTransport`` shells out to the verified headless form
  ``muse exec --json --model muse-ember-1.1 --reasoning-effort max
  --prompt-file <f>`` (T-313 r4, measured; lean preset, no tools, no
  session logs), ``ReplyFileTransport`` reads a pre-written reply file
  per doc (the agent-in-loop trial mode), and tests inject fakes.
  A free-limit reply or a call timeout rotates to the next lane at
  once; after ``lane_bench_after`` consecutive such failures a lane is
  benched for the rest of the run.

Resume: docs with a terminal outcome (``ok``/``no_rows``/
``no_candidate_pages``) already present in the shards dir manifests are
skipped; ``model_error``/``parse_error`` docs are retried next run. Lane
rotations and per-doc timings are appended to ``ember_run_log.jsonl`` in
the shards dir (the manifest parquet schema is shared with Colab and
stays unchanged).

Streaming PDF fetch (T-313 r5): the layout rebuild needs each doc's PDF,
but fetching all 36,365 up front does not fit the disk. With a
``StreamingPdfCache`` (CLI ``--pdf-cache-dir``, default
``D:/RealityEngine/pdf_cache_ar``) one prefetch thread keeps the next
K docs' PDFs (K = ``--pdf-prefetch-ahead``, default 2x workers) in the
cache dir, verifies sha256 where the text store knows it
(``documents.pdf_sha256``), and each PDF is deleted once its doc's
shard is written. Retained cache bytes are capped
(``--pdf-cache-max-gb``, default 3 GB; committed PDFs never exceed the
cap). A doc whose PDF cannot be fetched is still read from stored
text, but its rows carry ``text_source='stored_text'`` (layout pages
carry ``'pdf_layout'``) and the doc is listed in
``needs_layout_redo.jsonl`` in the shards dir for a later redo pass —
the fallback is never silent. Docs with no stored pages at all (worklist-only
docs) are rebuilt from every PDF page when their PDF arrives.

Trial mode (rule: test labels on random ARs first): ``pick_trial_docs``
draws the seeded random sample (seed 23, gold docs excluded) and
``prepare_prompts`` writes each doc's full prompt chunk plus a
numeric-line digest for a human/agent reader; the reader's JSON replies
then go through the same runner via ``ReplyFileTransport``.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import random
import re
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, cast

from reality_engine.ingestion import ar_extract_vllm as ext

__all__ = [
    "Lane", "LANES", "EMBER_READER", "FreeLimitError", "is_free_limit_error",
    "OpencodeCliTransport", "ReplyFileTransport", "MuseCliTransport",
    "docs_from_text_db", "build_assignment", "write_assignment",
    "load_assignment", "pick_trial_docs", "prepare_prompts",
    "run_ember_extraction", "safe_stem", "main",
    "StreamingPdfCache", "PdfFetchError", "sha256_file",
    "default_pdf_fetcher", "layout_rebuilt_doc", "resolve_lanes",
]

EMBER_READER = "ar-extract-ember"


@dataclass(frozen=True)
class Lane:
    """One free-Ember lane. ``cli_model`` is the ``opencode run -m`` value
    (provider/model#variant); ``model_short`` is stamped as model_name so
    read_model reads ``<gateway>/<model_short>``."""
    name: str
    cli_model: str
    gateway: str
    harness: str
    model_short: str


# Rotation order Go -> Muse Code only. NEVER an OpenCode Zen
# (opencode/...) lane, not even as a fallback (Shivam ruling 10 Dec
# 2026, main 9a7c5508; the Zen lane here in r2 was removed in r3).
LANES = (
    Lane("go", "opencode-go/muse-ember-1.1-free#max", "opencode-go",
         "opencode", "muse-ember-1.1-free"),
    # cli_model is the model id for that lane's own CLI: opencode takes
    # provider/model#variant; `muse exec --model` takes the bare id (r4).
    Lane("muse-code", "muse-ember-1.1", "muse-code",
         "muse", "muse-ember-1.1"),
)


def resolve_lanes(lanes: Iterable[str] | str | None = None) -> tuple[Lane, ...]:
    """Active lanes in ``LANES`` order (concall_ember blueprint section 2).

    ``None`` (or empty) means every lane. Names are ``lane.name`` values;
    a comma-separated string is also accepted. Unknown names and any
    OpenCode Zen name (``zen``, ``opencode``, ``opencode/...``) are refused
    with ``ValueError``: a run that knows a lane is down should not pay
    timeouts on it first, and Zen is never used (Shivam 10 Dec 2026)."""
    if lanes is None:
        return LANES
    if isinstance(lanes, str):
        names = [x.strip() for x in lanes.split(",") if x.strip()]
    else:
        names = [str(x).strip() for x in lanes if str(x).strip()]
    if not names:
        return LANES
    by_name = {lane.name: lane for lane in LANES}
    for name in names:
        low = name.lower()
        if low == "zen" or low == "opencode" or low.startswith("opencode/"):
            raise ValueError(
                f"refusing OpenCode Zen lane {name!r}: Zen lanes are never "
                "used, not even as a fallback (Shivam 10 Dec 2026)")
        if name not in by_name:
            raise ValueError(f"unknown lane {name!r}; choices: {sorted(by_name)}")
    wanted = set(names)
    return tuple(lane for lane in LANES if lane.name in wanted)


class FreeLimitError(RuntimeError):
    """A lane refused the read because its free allowance is spent. The
    runner rotates to the next lane; if every lane refuses, the doc is a
    retryable model_error, never a terminal outcome."""


FREE_LIMIT_MARKERS = (
    "free usage limit", "freeusagelimit", "free limit", "usage limit reached",
    "usage limit", "rate limit", "rate_limit", "quota exceeded",
    "quota used", "limit reached", "too many requests", "429",
)


def is_free_limit_error(text: Any) -> bool:
    """True when an error/reply text signals a spent free allowance."""
    s = str(text or "").lower()
    return any(m in s for m in FREE_LIMIT_MARKERS)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def safe_stem(doc_id: str) -> str:
    """Filesystem-safe stem for a doc_id (``500247|2010|5002470310``)."""
    return re.sub(r"[^A-Za-z0-9_.-]+", "_", str(doc_id or ""))


# --------------------------------------------------------------------------- #
# Transports: (lane, messages, doc) -> reply text
# --------------------------------------------------------------------------- #

ASK = ("The attached file contains instructions followed by annual-report "
       "text. Follow the instructions exactly. Do not use any tools. "
       "Reply with the requested JSON array only (or [] when unsure).")
_ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _clean_cli_output(stdout: str) -> str:
    out = "\n".join(l for l in _ANSI.sub("", str(stdout or "")).splitlines()
                    if not l.startswith("> ")).strip()
    return out


def _reply_from_cli(stdout: str, stderr: str, returncode: int) -> str:
    """Pure mapping from ``opencode run`` output to a reply (or raise).
    Kept separate so tests never spawn a real CLI."""
    out = _clean_cli_output(stdout)
    err = _ANSI.sub("", str(stderr or ""))
    combined = f"{out}\n{err}"
    if is_free_limit_error(combined) and not _looks_like_json_reply(out):
        raise FreeLimitError(f"free limit: {combined.strip()[-300:]}")
    if returncode == 0 and out and "Error:" not in out:
        return out
    raise RuntimeError(f"opencode run failed (rc={returncode}): {combined.strip()[-300:]}")


def _looks_like_json_reply(text: str) -> bool:
    s = str(text or "").strip()
    return s.startswith("[") or s.startswith("{") or "```" in s[:20]


class OpencodeCliTransport:
    """One ``opencode run`` per doc (deck/AR-queue pattern): the combined
    system+user prompt goes in a temp text file attached with ``-f``; the
    reply is read from stdout. ``runner`` is injectable for tests."""

    def __init__(self, *, timeout_s: int = 1200, work_dir: str | Path | None = None,
                 runner: Callable | None = None, exe: str | None = None):
        self.timeout_s = int(timeout_s)
        self.work_dir = Path(work_dir) if work_dir else None
        self.runner = runner
        self.exe = exe

    def _exe(self) -> str:
        if self.exe:
            return self.exe
        from reality_engine.scripts.ar_queue import opencode_exe
        found = opencode_exe()
        if not found:
            raise RuntimeError("opencode CLI not found on PATH")
        return found

    def __call__(self, lane: Lane, messages: list[dict], doc: dict) -> str:
        prompt_text = "\n\n".join(str(m.get("content") or "") for m in messages)
        base = self.work_dir or Path.cwd()
        base.mkdir(parents=True, exist_ok=True)
        prompt_path = base / f"ember_{safe_stem(str(doc.get('doc_id') or 'doc'))}.txt"
        prompt_path.write_text(prompt_text, encoding="utf-8")
        cmd = [self._exe(), "run", "-m", lane.cli_model,
               "--title", f"ar-ember {lane.name} {doc.get('doc_id') or ''}",
               ASK, "-f", str(prompt_path)]
        try:
            if self.runner is not None:
                proc = self.runner(cmd, timeout=self.timeout_s)
                return _reply_from_cli(proc.stdout, proc.stderr, proc.returncode)
            proc = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self.timeout_s,
                creationflags=0x08000000)  # CREATE_NO_WINDOW
            return _reply_from_cli(proc.stdout, proc.stderr, proc.returncode)
        finally:
            prompt_path.unlink(missing_ok=True)


MUSE_ASK = ("Reply with the requested JSON array only (or [] when "
            "unsure). Do not use any tools.")


def _muse_final_text(stdout: str) -> str:
    """Final answer text from ``muse exec --json`` JSONL events: the
    ``run.terminal.completed`` payload text, else the concatenated
    ``run.output.delta`` texts. Non-JSON lines are ignored."""
    terminal = ""
    deltas: list[str] = []
    for line in str(stdout or "").splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            obj = json.loads(line)
        except ValueError:
            continue
        payload = obj.get("payload") or {}
        text = payload.get("text")
        if not isinstance(text, str):
            continue
        if obj.get("payload_type") == "run.terminal.completed":
            terminal = text
        elif obj.get("payload_type") == "run.output.delta":
            deltas.append(text)
    return terminal or "".join(deltas)


def _reply_from_muse_jsonl(stdout: str, stderr: str, returncode: int) -> str:
    """Pure mapping from ``muse exec --json`` output to a reply (or raise).
    Kept separate so tests never spawn a real CLI."""
    text = _muse_final_text(stdout)
    if text and (returncode == 0 or "run.terminal.completed" in str(stdout or "")):
        return text
    combined = f"{stdout}\n{stderr}"
    if is_free_limit_error(combined) and not _looks_like_json_reply(text):
        raise FreeLimitError(f"free limit: {combined.strip()[-300:]}")
    raise RuntimeError(f"muse exec failed (rc={returncode}): {combined.strip()[-300:]}")


def _muse_exe() -> str:
    import shutil
    found = (Path.home() / "AppData/Local/Programs/muse/muse.cmd")
    if found.is_file():
        return str(found)
    exe = shutil.which("muse")
    if not exe:
        raise RuntimeError(
            "muse CLI not found; supply Muse Code reads via "
            "ReplyFileTransport (--reply-dir)")
    return exe


class MuseCliTransport:
    """Muse Code lane through the verified headless form (T-313 r4,
    measured 11 Dec 2026): ``muse exec --json --model muse-ember-1.1
    --reasoning-effort max --prompt-file <f>`` with the lean preset
    (``--preset empty --no-session-log --disable-reminders
    --disable-write --disable-shell``: no tool side effects, no session
    logs written per doc). The reply is the terminal event's text.
    ``runner`` is injectable for tests. The old ``muse run -m`` form
    was wrong (rc 2) and is gone."""

    def __init__(self, *, timeout_s: int = 1200, work_dir: str | Path | None = None,
                 runner: Callable | None = None, exe: str | None = None):
        self.timeout_s = int(timeout_s)
        self.work_dir = Path(work_dir) if work_dir else None
        self.runner = runner
        self.exe = exe

    def __call__(self, lane: Lane, messages: list[dict], doc: dict) -> str:
        prompt_text = "\n\n".join(
            [str(m.get("content") or "") for m in messages] + [MUSE_ASK])
        base = self.work_dir or Path.cwd()
        base.mkdir(parents=True, exist_ok=True)
        prompt_path = base / f"ember_{safe_stem(str(doc.get('doc_id') or 'doc'))}_{lane.name}.txt"
        prompt_path.write_text(prompt_text, encoding="utf-8")
        exe = self.exe or _muse_exe()
        cmd = [exe, "exec", "--json", "--preset", "empty", "--no-session-log",
               "--disable-reminders", "--disable-write", "--disable-shell",
               "--model", lane.cli_model, "--reasoning-effort", "max",
               "--prompt-file", str(prompt_path)]
        if str(exe).lower().endswith((".cmd", ".bat")):
            import os
            cmd = [os.environ.get("COMSPEC", "cmd.exe"), "/c"] + cmd
        try:
            if self.runner is not None:
                proc = self.runner(cmd, timeout=self.timeout_s)
                return _reply_from_muse_jsonl(proc.stdout, proc.stderr, proc.returncode)
            proc = subprocess.run(
                cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                encoding="utf-8", errors="replace", timeout=self.timeout_s,
                creationflags=0x08000000)  # CREATE_NO_WINDOW
            return _reply_from_muse_jsonl(proc.stdout, proc.stderr, proc.returncode)
        finally:
            prompt_path.unlink(missing_ok=True)


class ReplyFileTransport:
    """Agent-in-loop transport: reads ``<safe_stem(doc_id)>.json`` (raw
    model reply text) from a reply dir. A missing file is a retryable
    model_error (the reader has not supplied that doc yet)."""

    def __init__(self, reply_dir: str | Path):
        self.reply_dir = Path(reply_dir)

    def path_for(self, doc_id: str) -> Path:
        return self.reply_dir / f"{safe_stem(doc_id)}.json"

    def __call__(self, lane: Lane, messages: list[dict], doc: dict) -> str:
        path = self.path_for(str(doc.get("doc_id") or ""))
        if not path.is_file():
            raise FileNotFoundError(f"no reply file for {doc.get('doc_id')}: {path}")
        return path.read_text(encoding="utf-8")


def default_transports(*, reply_dir: str | Path | None = None,
                       timeout_s: int = 1200,
                       go_timeout_s: int | None = None,
                       muse_timeout_s: int | None = None,
                       work_dir: str | Path | None = None,
                       lanes: Iterable[str] | None = None) -> dict[str, Callable]:
    """Lane transports for a CLI run: reply files when ``reply_dir`` is
    given (agent trial mode, all lanes read the same files), else the
    ``opencode run`` CLI for Go and ``muse exec`` for Muse Code. Per-lane
    timeouts (r4): a hung Go lane must fall through in minutes, not at
    the 1200 s doc timeout; ``timeout_s`` remains the shared fallback."""
    wanted = [lane for lane in LANES if lanes is None or lane.name in set(lanes)]
    if reply_dir:
        return {lane.name: ReplyFileTransport(reply_dir) for lane in wanted}
    built: dict[str, Callable] = {
        "go": OpencodeCliTransport(
            timeout_s=int(go_timeout_s or timeout_s), work_dir=work_dir),
        "muse-code": MuseCliTransport(
            timeout_s=int(muse_timeout_s or timeout_s), work_dir=work_dir),
    }
    return {lane.name: built[lane.name] for lane in wanted}


# --------------------------------------------------------------------------- #
# Streaming PDF cache (T-313 r5): bounded-disk prefetch for layout text
# --------------------------------------------------------------------------- #
#
# Sources (measured 11 Dec 2026, see checks/T313_pdf_stream.md): every
# one of the 36,365 worklist rows carries a BSE ``pdf_url``
# (www.bseindia.com/bseplus/AnnualReport/<scrip>/<file_key>.pdf) and
# ``downloadable=1``; the text store holds ``pdf_sha256`` for all
# 33,758 docs it covers (the other 2,607 worklist docs have no stored
# pages and no known sha). ``corporate_documents`` local paths point at
# another host's disk (0 of its AR overlaps exist here); its per-symbol
# mirror lives on Drive (gdrive:InfoDiffusion_archive/pdfs/<SYMBOL>/).
# The cache therefore fetches the BSE URL per doc, verifies the sha
# where known, and deletes the file after the doc's shard is written.


class PdfFetchError(RuntimeError):
    """One PDF fetch attempt failed. ``status`` is the HTTP status when
    known; ``transient`` false means the cache must not retry (404,
    non-PDF body, single file larger than the whole cache cap)."""

    def __init__(self, message: str, *, status: int | None = None,
                 transient: bool = True):
        super().__init__(message)
        self.status = status
        self.transient = bool(transient)


def sha256_file(path: str | Path) -> str:
    """Hex sha256 of a file, read in 1 MiB chunks (bounded memory)."""
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


# Generic browser UA (no personal/project-identifying details), matching
# the project's BSE_HEADERS convention in reality_engine/config.py: BSE
# returns 403 for non-browser agents (measured 11 Dec 2026 r5 probe:
# BSE_HEADERS-style headers 200, plain research agent 403).
PDF_USER_AGENT = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                  "Chrome/120.0.0.0 Safari/537.36")


def default_pdf_fetcher(url: str, dest: str | Path, *,
                        timeout_s: int = 120,
                        limit_bytes: int | None = None) -> int:
    """Stream one PDF from ``url`` to ``dest`` (bounded memory); returns
    bytes written. Raises PdfFetchError on HTTP errors, a non-PDF body,
    or a body larger than ``limit_bytes`` (the cache cap). The cache
    supplies a ``.part`` dest, so a failed attempt leaves no committed
    file behind. User-Agent is generic (no personal details)."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    from urllib.parse import urlparse
    parsed = urlparse(str(url))
    origin = f"{parsed.scheme}://{parsed.netloc}/" if parsed.netloc else ""
    req = urllib.request.Request(str(url), headers={
        "User-Agent": PDF_USER_AGENT,
        "Accept": "application/pdf, */*",
        "Accept-Language": "en-US,en;q=0.9",
        **({"Referer": origin} if origin else {}),
    })
    try:
        resp = urllib.request.urlopen(req, timeout=int(timeout_s))
    except urllib.error.HTTPError as exc:
        raise PdfFetchError(f"HTTP {exc.code} fetching {url}",
                            status=int(exc.code),
                            transient=(int(exc.code) >= 500 or int(exc.code) == 429)) from exc
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise PdfFetchError(f"fetch failed for {url}: {exc}") from exc
    written = 0
    with resp:
        status = int(getattr(resp, "status", 200) or 200)
        if status >= 400:
            raise PdfFetchError(f"HTTP {status} fetching {url}", status=status,
                                transient=(status >= 500 or status == 429))
        with dest.open("wb") as fh:
            while True:
                chunk = resp.read(256 * 1024)
                if not chunk:
                    break
                if written == 0 and not chunk.startswith(b"%PDF-"):
                    raise PdfFetchError(f"not a PDF from {url} (bad magic)",
                                        transient=False)
                written += len(chunk)
                if limit_bytes is not None and written > int(limit_bytes):
                    raise PdfFetchError(
                        f"PDF from {url} exceeds cache cap ({written} > "
                        f"{int(limit_bytes)} bytes)", transient=False)
                fh.write(chunk)
    return written


@dataclass
class _PdfEntry:
    path: Path
    size: int
    seq: int
    pinned: bool = False


class StreamingPdfCache:
    """Bounded streaming cache of annual-report PDFs for layout text.

    One prefetch thread (``start_prefetch``) fetches docs in runner
    order but only ``prefetch_ahead`` (K) docs past the highest doc a
    worker has taken, so the resident set stays near K files. Workers
    call ``get(doc)`` (pinning the entry); the runner calls
    ``release(doc_id)`` after the doc's shard is written, which deletes
    the file. Committed PDFs never exceed ``max_bytes`` retained bytes:
    committing a file evicts the oldest unpinned entries first, and a
    file that cannot fit even then is rejected. When the doc carries a
    known sha (``pdf_sha256``/``sha256_hash``) the fetched bytes must
    match it or the file is rejected as ``sha_mismatch``. The fetcher
    is injectable: ``fetcher(url, dest, timeout_s=, limit_bytes=)``.
    """

    def __init__(self, cache_dir: str | Path, *,
                 max_bytes: int = 3_000_000_000,
                 fetcher: Callable | None = None,
                 retries: int = 3, backoff_s: float = 2.0,
                 rate_limit_s: float = 0.5, timeout_s: int = 120,
                 prefetch_ahead: int | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep):
        self.cache_dir = Path(cache_dir)
        data_dir = (Path(__file__).resolve().parents[1] / "data").resolve()
        resolved = self.cache_dir.resolve()
        if resolved == data_dir or data_dir in resolved.parents:
            raise ValueError(
                f"refusing to use the live data dir as PDF cache: {cache_dir}")
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.max_bytes = int(max_bytes)
        self.fetcher = fetcher or default_pdf_fetcher
        self.retries = max(1, int(retries))
        self.backoff_s = float(backoff_s)
        self.rate_limit_s = float(rate_limit_s)
        self.timeout_s = int(timeout_s)
        self.prefetch_ahead = (None if prefetch_ahead is None
                               else max(1, int(prefetch_ahead)))
        self._clock = clock
        self._sleeper = sleeper
        self._cond = threading.Condition()
        self._entries: dict[str, _PdfEntry] = {}
        self._results: dict[str, dict] = {}
        self._inflight: set[str] = set()
        self._seq = 0
        self._order: dict[str, int] = {}
        self._consumed_upto = 0
        self._ahead = self.prefetch_ahead
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._rate_lock = threading.Lock()
        self._last_fetch_start: float | None = None
        self._fetched = 0
        self._fetch_failures = 0
        self._sha_mismatch = 0
        self._evicted = 0
        self._deleted_after_shard = 0
        self._fetch_seconds_total = 0.0
        self._peak_bytes = 0

    # -- identity / accounting ------------------------------------------- #

    def path_for(self, doc: dict) -> Path:
        """Cache path for a doc: ``<file_key>.pdf`` (the layout dir
        convention), falling back to a safe stem of the doc_id."""
        key = str(doc.get("file_key") or "").strip()
        stem = safe_stem(key) if key else safe_stem(str(doc.get("doc_id") or "doc"))
        return self.cache_dir / f"{stem}.pdf"

    @staticmethod
    def _expected_sha(doc: dict) -> str:
        return str(doc.get("pdf_sha256") or doc.get("sha256_hash") or "").strip().lower()

    def bytes_used(self) -> int:
        with self._cond:
            return sum(e.size for e in self._entries.values())

    def present_doc_ids(self) -> set[str]:
        with self._cond:
            return set(self._entries)

    def stats(self) -> dict:
        with self._cond:
            used = sum(e.size for e in self._entries.values())
        return {
            "cache_dir": str(self.cache_dir),
            "max_bytes": self.max_bytes,
            "bytes_used": used,
            "peak_bytes": self._peak_bytes,
            "fetched": self._fetched,
            "fetch_failed": self._fetch_failures,
            "sha_mismatch": self._sha_mismatch,
            "evicted": self._evicted,
            "deleted_after_shard": self._deleted_after_shard,
            "fetch_seconds_total": round(self._fetch_seconds_total, 3),
            "seconds_per_fetch": (round(self._fetch_seconds_total / self._fetched, 3)
                                  if self._fetched else 0),
            "prefetch_ahead": self._ahead,
        }

    # -- internals -------------------------------------------------------- #

    def _throttle(self) -> None:
        if self.rate_limit_s <= 0:
            return
        with self._rate_lock:
            now = self._clock()
            if self._last_fetch_start is not None:
                wait = self.rate_limit_s - (now - self._last_fetch_start)
                if wait > 0:
                    self._sleeper(wait)
            self._last_fetch_start = self._clock()

    def _evict_oldest_unpinned_locked(self) -> bool:
        victim_id = None
        victim_seq = None
        for doc_id, entry in self._entries.items():
            if entry.pinned:
                continue
            if victim_seq is None or entry.seq < victim_seq:
                victim_id, victim_seq = doc_id, entry.seq
        if victim_id is None:
            return False
        entry = self._entries.pop(victim_id)
        entry.path.unlink(missing_ok=True)
        self._evicted += 1
        return True

    def _result(self, doc: dict, status: str, *, path: Path | None = None,
                nbytes: int = 0, seconds: float = 0.0, actual_sha: str = "",
                error: str = "") -> dict:
        return {
            "doc_id": str(doc.get("doc_id") or ""),
            "status": status,
            "path": str(path) if path else "",
            "bytes": int(nbytes),
            "seconds": round(float(seconds), 3),
            "url": str(doc.get("pdf_url") or ""),
            "expected_sha256": self._expected_sha(doc),
            "actual_sha256": actual_sha,
            "error": error,
        }

    def _ensure_inner(self, doc: dict) -> dict:
        doc_id = str(doc.get("doc_id") or "")
        final = self.path_for(doc)
        expected = self._expected_sha(doc)
        # Already resident (possibly from a previous run in this dir):
        # verify the sha when known, else drop and refetch once below.
        if final.is_file() and final.stat().st_size > 0:
            actual = sha256_file(final) if expected else ""
            if not expected or actual == expected:
                with self._cond:
                    if doc_id not in self._entries:
                        self._seq += 1
                        self._entries[doc_id] = _PdfEntry(
                            final, final.stat().st_size, self._seq)
                    entry = self._entries[doc_id]
                    self._peak_bytes = max(
                        self._peak_bytes,
                        sum(e.size for e in self._entries.values()))
                return self._result(doc, "cached", path=entry.path,
                                    nbytes=entry.size, actual_sha=actual)
            final.unlink(missing_ok=True)
            with self._cond:
                self._entries.pop(doc_id, None)
        url = str(doc.get("pdf_url") or "").strip()
        if not url:
            self._fetch_failures += 1
            return self._result(doc, "failed", error="no pdf_url for doc")
        last_error = ""
        for attempt in range(1, self.retries + 1):
            part = self.cache_dir / f".{final.stem}.part-{uuid.uuid4().hex[:8]}"
            t0 = self._clock()
            try:
                self._throttle()
                self.fetcher(url, part, timeout_s=self.timeout_s,
                             limit_bytes=self.max_bytes)
            except PdfFetchError as exc:
                part.unlink(missing_ok=True)
                last_error = str(exc)
                if not exc.transient or attempt >= self.retries:
                    break
                self._sleeper(self.backoff_s * (2 ** (attempt - 1)))
                continue
            except Exception as exc:  # noqa: BLE001 - injected fetchers
                part.unlink(missing_ok=True)
                last_error = str(exc)
                if attempt >= self.retries:
                    break
                self._sleeper(self.backoff_s * (2 ** (attempt - 1)))
                continue
            seconds = self._clock() - t0
            if not part.is_file() or part.stat().st_size <= 0:
                part.unlink(missing_ok=True)
                last_error = f"empty fetch from {url}"
                break
            actual = sha256_file(part) if expected else ""
            if expected and actual != expected:
                part.unlink(missing_ok=True)
                self._sha_mismatch += 1
                self._fetch_failures += 1
                return self._result(
                    doc, "sha_mismatch", seconds=seconds, actual_sha=actual,
                    error=f"sha256 mismatch for {doc_id}: got {actual}, "
                          f"expected {expected}")
            size = part.stat().st_size
            if size > self.max_bytes:
                part.unlink(missing_ok=True)
                self._fetch_failures += 1
                return self._result(
                    doc, "failed", seconds=seconds, actual_sha=actual,
                    error=f"cache cap {self.max_bytes} bytes cannot fit "
                          f"a {size}-byte PDF for {doc_id}")
            with self._cond:
                while (sum(e.size for e in self._entries.values()) + size
                       > self.max_bytes):
                    if not self._evict_oldest_unpinned_locked():
                        break
                used = sum(e.size for e in self._entries.values())
                if used + size > self.max_bytes:
                    part.unlink(missing_ok=True)
                    self._fetch_failures += 1
                    return self._result(
                        doc, "failed", seconds=seconds, actual_sha=actual,
                        error=f"cache cap {self.max_bytes} bytes cannot fit "
                              f"a {size}-byte PDF for {doc_id}")
                # A same-path file from another doc_id (duplicate
                # file_key) is replaced atomically below.
                part.replace(final)
                self._seq += 1
                self._entries[doc_id] = _PdfEntry(final, size, self._seq)
                used_after = sum(e.size for e in self._entries.values())
                self._peak_bytes = max(self._peak_bytes, used_after)
            self._fetched += 1
            self._fetch_seconds_total += seconds
            return self._result(doc, "downloaded", path=final, nbytes=size,
                                seconds=seconds, actual_sha=actual)
        self._fetch_failures += 1
        return self._result(doc, "failed", error=last_error)

    # -- public API ------------------------------------------------------- #

    def ensure(self, doc: dict) -> dict:
        """Fetch (or reuse) the doc's PDF; concurrent calls for one doc
        share a single fetch. Returns a result dict (see ``_result``)."""
        doc_id = str(doc.get("doc_id") or "")
        with self._cond:
            while doc_id in self._inflight:
                self._cond.wait(timeout=5.0)
            entry = self._entries.get(doc_id)
            if entry is not None and entry.path.is_file():
                return self._result(doc, "cached", path=entry.path,
                                    nbytes=entry.size)
            prior = self._results.get(doc_id)
            if prior is not None and prior.get("status") in (
                    "failed", "sha_mismatch"):
                # One fetch outcome per doc per run (prefetch thread and
                # worker must not fetch twice); a fresh run = a new cache.
                return dict(prior)
            self._inflight.add(doc_id)
        try:
            result = self._ensure_inner(doc)
        except Exception as exc:  # noqa: BLE001 - never strand waiters
            result = self._result(doc, "failed", error=str(exc))
        with self._cond:
            self._inflight.discard(doc_id)
            self._results[doc_id] = result
            self._cond.notify_all()
        return result

    def get(self, doc: dict) -> dict:
        """Worker side: wait for the prefetched result (or fetch now),
        pin the entry, and advance the prefetch window past this doc."""
        doc_id = str(doc.get("doc_id") or "")
        for _ in range(3):
            with self._cond:
                idx = self._order.get(doc_id)
                if idx is not None and idx + 1 > self._consumed_upto:
                    self._consumed_upto = idx + 1
                    self._cond.notify_all()
                if self._thread is not None and idx is not None:
                    while (doc_id not in self._results
                           and doc_id not in self._entries
                           and not self._stop.is_set()):
                        self._cond.wait(timeout=5.0)
                result = self._results.get(doc_id)
                entry = self._entries.get(doc_id)
                if entry is not None and entry.path.is_file():
                    entry.pinned = True
                    return self._result(doc, "cached", path=entry.path,
                                        nbytes=entry.size)
                if result is not None and result.get("status") in (
                        "downloaded", "cached"):
                    # Prefetched file was evicted before use: refetch.
                    result = None
            if result is not None:
                return result
            result = self.ensure(doc)
            with self._cond:
                entry = self._entries.get(doc_id)
                if entry is not None:
                    entry.pinned = True
            if result.get("status") in ("downloaded", "cached"):
                return result
            return result
        return self._result(doc, "failed", error="prefetch window exhausted")

    def start_prefetch(self, docs: Iterable[dict], *,
                       ahead: int | None = None) -> None:
        """Spawn the single prefetch thread over ``docs`` in order. It
        fetches doc i only once i is within ``ahead`` of the highest
        doc a worker has taken via ``get`` (default: the constructor's
        ``prefetch_ahead``, else 2x workers is the caller's job; with
        neither, the whole list is in window)."""
        docs_list = [dict(d) for d in docs]
        resolved = ahead if ahead is not None else self.prefetch_ahead
        self._ahead = len(docs_list) if resolved is None else max(1, int(resolved))
        with self._cond:
            self._order = {str(d.get("doc_id") or ""): i
                           for i, d in enumerate(docs_list)}
            self._consumed_upto = 0
            self._stop.clear()
        if self._thread is not None and self._thread.is_alive():
            return

        def run() -> None:
            for i, doc in enumerate(docs_list):
                doc_id = str(doc.get("doc_id") or "")
                with self._cond:
                    while (i >= self._consumed_upto + self._ahead
                           and not self._stop.is_set()):
                        self._cond.wait(timeout=5.0)
                    if self._stop.is_set():
                        return
                self.ensure(doc)

        self._thread = threading.Thread(
            target=run, name="ar-pdf-prefetch", daemon=True)
        self._thread.start()

    def release(self, doc_id: str) -> bool:
        """Delete a doc's cached PDF (called once its shard is written,
        and for leftovers at run end). True when a file was removed."""
        with self._cond:
            entry = self._entries.pop(str(doc_id), None)
            self._cond.notify_all()
        if entry is None:
            return False
        entry.path.unlink(missing_ok=True)
        self._deleted_after_shard += 1
        return True

    def release_all(self) -> int:
        """Delete every resident PDF (run end: all shards are written,
        so nothing resident is still needed). Returns the count."""
        with self._cond:
            doc_ids = list(self._entries)
        n = 0
        for doc_id in doc_ids:
            n += int(self.release(doc_id))
        return n

    def close(self) -> None:
        """Stop the prefetch thread and join it."""
        self._stop.set()
        with self._cond:
            self._cond.notify_all()
        if self._thread is not None:
            self._thread.join(timeout=max(30.0, float(self.timeout_s + 30)))
            self._thread = None


# --------------------------------------------------------------------------- #
# Input docs (real pages) and prepare-for-reading helpers
# --------------------------------------------------------------------------- #

def docs_from_text_db(text_db: str | Path, doc_ids: Iterable[str]) -> list[dict]:
    """Per-doc page dicts from the real-page store (``page_texts`` in
    ``ar_2010_2020_text.db``), read-only. Docs with no pages are returned
    with empty pages so the caller sees the gap as no_candidate_pages."""
    from reality_engine.db.readonly import connect_ro

    wanted = [str(d) for d in doc_ids]
    out: dict[str, dict] = {}
    con = connect_ro(Path(text_db))
    try:
        doc_cols = {str(r[1]) for r in con.execute("PRAGMA table_info(documents)")}
        con.row_factory = lambda cur, row: dict(zip([d[0] for d in cur.description], row))
        sha_expr = "pdf_sha256" if "pdf_sha256" in doc_cols else "''"
        for doc_id in wanted:
            meta = con.execute(
                "SELECT doc_id, scripcode, year, file_key, isin, symbol, "
                f"pdf_url, published_date, published_at, {sha_expr} AS pdf_sha256 "
                "FROM documents WHERE doc_id=?",
                (doc_id,)).fetchone()
            doc = meta or {"doc_id": doc_id, "scripcode": "", "year": "", "file_key": "",
                           "isin": "", "symbol": "", "pdf_url": "",
                           "published_date": "", "published_at": "",
                           "pdf_sha256": ""}
            doc = dict(doc)
            doc["year"] = str(doc.get("year") or "")
            doc["pages"] = {}
            doc["page_methods"] = {}
            if doc.get("doc_id") in wanted and meta is not None:
                for r in con.execute(
                        "SELECT page, method, text_zlib FROM page_texts "
                        "WHERE doc_id=? ORDER BY page", (doc_id,)):
                    if r.get("text_zlib") is None:
                        continue
                    text = zlib.decompress(bytes(r["text_zlib"])).decode("utf-8", "replace")
                    page = int(r["page"])
                    doc["pages"][page] = text
                    doc["page_methods"][page] = str(r.get("method") or "text_layer")
            out[doc_id] = doc
    finally:
        con.close()
    return [out[d] for d in wanted]


_DIGEST_HEADER_RE = re.compile(
    r"(standalone|consolidated|balance sheet|profit|loss statement|"
    r"cash flow|year ended|as at|in lakhs|in crore|rs\.? in|"
    r"directors' report|management discussion|auditor)", re.I)


def _digest_page(text: str) -> str:
    """Numeric lines plus heading lines of one page: the reading aid used
    for agent-in-loop trial reads (every kept line is copied verbatim, so
    snippets built from a digest line still pass the verbatim gate)."""
    kept = []
    for line in str(text or "").splitlines():
        if re.search(r"\d", line) or _DIGEST_HEADER_RE.search(line):
            kept.append(line.rstrip())
    return "\n".join(kept)


def prepare_prompts(docs: Iterable[dict], out_dir: str | Path, *,
                    selector: str | None = None) -> list[dict]:
    """Write per-doc reading files for an agent/CLI reader: the full
    prompt (``<stem>.chunk.txt``), a numeric-line digest of the selected
    pages (``<stem>.digest.txt``), and an index describing each doc
    (selected pages, prompt chars, digest chars). Returns the index."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    index: list[dict] = []
    for doc in docs:
        doc_id = str(doc.get("doc_id") or "")
        pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
        selected = ext.select_pages(pages, selector=selector)
        chunk = ext.build_chunk(pages, selected) if selected else ""
        prompt_text = (ext.SYSTEM_PROMPT + "\n\n" + ext.USER_TEMPLATE_HEAD + chunk)
        stem = safe_stem(doc_id)
        (out_dir / f"{stem}.chunk.txt").write_text(prompt_text, encoding="utf-8")
        digest_parts = []
        for p in selected:
            digest_parts.append(f"<<<PAGE {p}>>>\n{_digest_page(pages[p])}\n<<<END PAGE {p}>>>")
        digest = "\n".join(digest_parts)
        (out_dir / f"{stem}.digest.txt").write_text(digest, encoding="utf-8")
        index.append({
            "doc_id": doc_id, "scripcode": doc.get("scripcode") or "",
            "year": str(doc.get("year") or ""), "symbol": doc.get("symbol") or "",
            "pages_total": len(pages), "pages_selected": selected,
            "prompt_chars": len(prompt_text), "digest_chars": len(digest),
            "chunk_file": f"{stem}.chunk.txt", "digest_file": f"{stem}.digest.txt",
        })
    (out_dir / "index.json").write_text(json.dumps(index, indent=1), encoding="utf-8")
    return index


# --------------------------------------------------------------------------- #
# Assignment (deterministic Colab/Ember split) and trial sample
# --------------------------------------------------------------------------- #

ASSIGNMENT_COLUMNS = ("doc_id", "scripcode", "year", "file_key", "isin",
                      "symbol", "priority", "assigned_to", "order_index")


def build_assignment(rows: Iterable[dict], *, colab_docs: int = 790) -> list[dict]:
    """Deterministic split in worklist order (P0 first): stable-sort by
    priority, the first ``colab_docs`` go to Colab, the rest to Ember.
    Input rows are worklist rows (build_worklist order); stability keeps
    the worklist order inside each priority."""
    ordered = sorted((dict(r) for r in rows),
                       key=lambda r: int(r.get("priority") if r.get("priority") is not None else 2))
    out = []
    for i, r in enumerate(ordered):
        out.append({
            "doc_id": str(r.get("doc_id") or ""),
            "scripcode": str(r.get("scripcode") or ""),
            "year": str(r.get("year") or ""),
            "file_key": str(r.get("file_key") or ""),
            "isin": str(r.get("isin") or ""),
            "symbol": str(r.get("symbol") or ""),
            "priority": int(r.get("priority") if r.get("priority") is not None else 2),
            "assigned_to": "colab" if i < int(colab_docs) else "ember",
            "order_index": i,
        })
    return out


def write_assignment(rows: Iterable[dict], path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=list(ASSIGNMENT_COLUMNS))
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c, "") for c in ASSIGNMENT_COLUMNS})
    return path


def load_assignment(path: str | Path) -> list[dict]:
    with Path(path).open(newline="", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    for r in rows:
        r["priority"] = int(r["priority"]) if str(r.get("priority") or "").lstrip("-").isdigit() else 2
        r["order_index"] = int(r["order_index"]) if str(r.get("order_index") or "").lstrip("-").isdigit() else 0
    return rows


def pick_trial_docs(rows: Iterable[dict], available_doc_ids: Iterable[str], *,
                    seed: int = 23, n: int = 20,
                    exclude_doc_ids: Iterable[str] = ()) -> list[dict]:
    """Seeded random trial sample from worklist rows: only docs in
    ``available_doc_ids`` (real pages held) and not excluded (the 12 gold
    docs), shuffled with ``random.Random(seed)``; returned in worklist
    order so reading proceeds in worklist order."""
    available = {str(d) for d in available_doc_ids}
    excluded = {str(d) for d in exclude_doc_ids}
    pool = [dict(r) for r in rows
            if str(r.get("doc_id") or "") in available
            and str(r.get("doc_id") or "") not in excluded]
    rng = random.Random(int(seed))
    rng.shuffle(pool)
    picked = {str(r.get("doc_id") or "") for r in pool[:int(n)]}
    return [r for r in rows if str(r.get("doc_id") or "") in picked]


def load_worklist_parquet(path: str | Path) -> list[dict]:
    import pyarrow.parquet as pq
    return pq.read_table(path).to_pylist()


def available_doc_ids(text_db: str | Path) -> set[str]:
    """Doc ids with at least one page in the real-page store."""
    from reality_engine.db.readonly import connect_ro

    con = connect_ro(Path(text_db))
    try:
        return {str(r[0]) for r in con.execute(
            "SELECT DISTINCT doc_id FROM page_texts")}
    finally:
        con.close()


# --------------------------------------------------------------------------- #
# Runner
# --------------------------------------------------------------------------- #

def _manifest_row(doc: dict, outcome: str, *, extract_run_id: str,
                  model_version: str, clock: Callable[[], str],
                  reader_kind=None, **kw) -> dict:
    prompt_version = getattr(reader_kind, "PROMPT_VERSION", ext.PROMPT_VERSION)
    _fp = getattr(reader_kind, "prompt_fp", None)
    prompt_fp_value = _fp() if callable(_fp) else ext.prompt_fp()
    notebook_version = getattr(reader_kind, "NOTEBOOK_VERSION",
                               ext.NOTEBOOK_VERSION)
    base = {
        "doc_id": str(doc.get("doc_id") or ""),
        "scripcode": doc.get("scripcode") or "",
        "year": str(doc.get("year") or ""),
        "isin": doc.get("isin") or "",
        "symbol": doc.get("symbol") or "",
        "priority": int(doc.get("priority") or (1 if doc.get("isin") else 2)),
        "outcome": outcome,
        "rows_extracted": 0, "rows_dropped": 0, "drop_reasons": "",
        "pages_total": len(doc.get("pages") or {}),
        "pages_selected": 0, "prompt_chars": 0, "completion_chars": 0,
        "extract_run_id": extract_run_id, "extracted_at": clock(),
        "model_name": "", "model_version": model_version,
        "prompt_version": prompt_version, "prompt_fp": prompt_fp_value,
        "notebook_version": notebook_version, "error": "",
    }
    extra = getattr(reader_kind, "MANIFEST_EXTRA", None) or {}
    if isinstance(extra, dict):
        base.update(extra)
    base.update(kw)
    return base


def _stored_text_only_doc_ids(shards_dir: str | Path) -> set[str]:
    """Doc ids whose shard rows are ALL ``text_source='stored_text'``
    (read from stored text because no PDF was available, T-313 r5).
    Reads only the doc_id/text_source columns of the row shards.
    Docs with no rows (no_rows/no_candidate_pages) are not included:
    their rows cannot prove stored-text provenance."""
    import pyarrow.parquet as pq

    from reality_engine.ingestion import ar_layout_text as layout

    row_shards, _mans = ext.discover_shards(shards_dir)
    sources: dict[str, set[str]] = {}
    for path in row_shards:
        names = pq.ParquetFile(path).schema_arrow.names
        if "doc_id" not in names:
            continue
        cols = ["doc_id"] + (["text_source"] if "text_source" in names else [])
        table = pq.read_table(path, columns=cols)
        src_values = (table.column("text_source").to_pylist()
                      if "text_source" in names
                      else [""] * table.num_rows)
        for doc_id, src in zip(table.column("doc_id").to_pylist(), src_values):
            sources.setdefault(str(doc_id or ""), set()).add(str(src or ""))
    return {doc_id for doc_id, srcs in sources.items()
            if srcs and srcs <= {layout.STORED_TEXT_METHOD}}


def _guard_shards_dir(shards_dir: Path) -> None:
    data_dir = (Path(__file__).resolve().parents[1] / "data").resolve()
    resolved = shards_dir.resolve()
    if resolved == data_dir or data_dir in resolved.parents:
        raise ValueError(f"refusing to write Ember shards into the live data dir: {shards_dir}")
    # Live stores listed in stores.json are refused too (concall_ember
    # blueprint section 5). The registry path defaults to
    # D:/RealityEngine/stores.json and can be overridden with
    # REALITY_STORES_JSON (tests point it at a fixture).
    stores_path = Path(os.environ.get("REALITY_STORES_JSON")
                       or "D:/RealityEngine/stores.json")
    try:
        payload = json.loads(stores_path.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001 - no registry, data-dir guard stands
        payload = None
    entries = payload.get("stores") if isinstance(payload, dict) else payload
    if isinstance(entries, list):
        for entry in entries:
            raw = entry.get("path") if isinstance(entry, dict) else entry
            if not raw:
                continue
            try:
                listed = Path(str(raw)).resolve()
            except Exception:  # noqa: BLE001 - unusable entry, skip it
                continue
            if resolved == listed or listed in resolved.parents:
                raise ValueError(
                    f"refusing to write Ember shards into a live store "
                    f"path ({raw}): {shards_dir}")


def _fallback_marked_doc(doc: dict, reason: str) -> dict:
    """Stored-text fallback, marked (T-313 r5): every stored page is
    stamped ``stored_text`` in ``page_methods`` (so extracted rows carry
    ``text_source='stored_text'``), the doc carries
    ``text_source='stored_text'``/``needs_layout_redo=True`` and the
    reason, and the runner lists it in ``needs_layout_redo.jsonl``."""
    from reality_engine.ingestion import ar_layout_text as layout

    out = dict(doc)
    pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
    out["pages"] = pages
    out["page_methods"] = {p: layout.STORED_TEXT_METHOD for p in pages}
    out["text_source"] = layout.STORED_TEXT_METHOD
    out["needs_layout_redo"] = True
    out["pdf_layout_error"] = str(reason or "")
    return out


def _layout_from_pdf(doc: dict, pdf_path: str | Path) -> tuple[dict, bool, str]:
    """Swap stored page texts for layout-rebuilt ones from one PDF.

    Rebuilds every page the doc already has by word coordinates
    (``ar_layout_text``) and stamps rebuilt pages ``pdf_layout`` in
    ``page_methods`` (the row-level ``text_source``). A doc with no
    stored pages (worklist-only) is rebuilt from every PDF page.
    Pages whose rebuild is empty keep their stored text, stamped
    ``stored_text``. Returns ``(doc, ok, reason)``: ``ok`` is False
    (with the doc marked as a stored-text fallback) when the PDF is
    unreadable or no page could be rebuilt — never raises."""
    from reality_engine.ingestion import ar_layout_text as layout

    pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
    try:
        if pages:
            rebuilt = layout.rebuild_pdf_pages(pdf_path, sorted(pages))
        else:
            rebuilt = layout.rebuild_all_pages(pdf_path)
    except Exception as exc:  # noqa: BLE001 - fallback is stored text
        reason = f"layout_rebuild_failed: {exc}"
        return _fallback_marked_doc(doc, reason), False, reason
    out = dict(doc)
    merged = dict(pages)
    methods = {int(k): str(v) for k, v in (doc.get("page_methods") or {}).items()}
    n_rebuilt = 0
    for page_no, text in rebuilt.items():
        if text.strip():
            merged[page_no] = text
            methods[page_no] = layout.LAYOUT_METHOD
            n_rebuilt += 1
        elif pages:
            methods[page_no] = layout.STORED_TEXT_METHOD
    if not n_rebuilt:
        reason = "layout_rebuild_empty"
        return _fallback_marked_doc(doc, reason), False, reason
    out["pages"] = merged
    out["page_methods"] = methods
    out["text_source"] = layout.LAYOUT_METHOD
    out["needs_layout_redo"] = False
    out["pdf_layout_error"] = ""
    return out, True, ""


def _layout_rebuilt_doc(doc: dict, pdf_dir: str | Path) -> dict:
    """Swap stored page texts for layout-rebuilt ones (T-313 round 3).

    Finds ``<pdf_dir>/<file_key>.pdf``; when present, rebuilds pages
    by word coordinates and stamps them ``pdf_layout`` in
    ``page_methods``. Since r5 a missing/unreadable PDF no longer
    falls back silently: the doc is returned marked ``stored_text``
    with ``needs_layout_redo=True`` (pages themselves unchanged)."""
    pdf_path = Path(pdf_dir) / f"{doc.get('file_key') or ''}.pdf"
    if not pdf_path.is_file():
        return _fallback_marked_doc(doc, "pdf_missing")
    out, _ok, _reason = _layout_from_pdf(doc, pdf_path)
    return out


# Public alias (the r5 streaming path uses the same rebuild).
layout_rebuilt_doc = _layout_rebuilt_doc


def run_ember_extraction(docs: Iterable[dict], *, shards_dir: str | Path,
                         transports: dict[str, Callable], workers: int = 3,
                         per_lane_ceiling: int = 3, selector: str | None = None,
                         extract_run_id: str, model_version: str = "ember-cli",
                         done_ids: set[str] | None = None,
                         clock: Callable[[], str] = _utc_now_iso,
                         chunk_docs: int = 25,
                         layout_pdf_dir: str | Path | None = None,
                         lane_bench_after: int = 2,
                         pdf_cache: StreamingPdfCache | None = None,
                         pdf_prefetch_ahead: int | None = None,
                         redo_stored_text: bool = False,
                         reader_kind=None, lanes=None, stop_file=None,
                         slots=None) -> dict:
    """Read Ember-assigned docs and write loader shards incrementally.

    Per doc: select pages (named selector), build the standard prompt,
    call lanes in Go -> Muse Code order until one answers or a
    non-limit error occurs. A free-limit error or a call timeout
    rotates to the next lane immediately (r4: a rate-limited or hung
    Go lane must not burn the doc timeout before fall-through); after
    ``lane_bench_after`` consecutive such failures a lane is benched
    for the rest of the run and skipped at once. Exhausting every
    lane is a retryable model_error. Validate through the standard
    gates with Ember provenance. At most ``per_lane_ceiling`` calls
    run on one lane at a time; ``workers`` bounds total threads.
    Terminal docs already in ``done_ids`` (or in existing manifests
    under ``shards_dir`` when ``done_ids`` is None) are skipped, so a
    rerun resumes.

    PDF layout text: with ``pdf_cache`` (T-313 r5) a prefetch thread
    streams each doc's PDF (sha-verified where known) just ahead of
    the workers; the file is deleted in ``flush`` once the doc's shard
    is written. Without a cache, ``layout_pdf_dir`` keeps the r3
    static-dir behaviour. Either way a doc whose PDF cannot be used
    is read from stored text with ``text_source='stored_text'`` rows
    and listed in ``needs_layout_redo.jsonl`` (never a silent
    fallback); with neither configured, stored text is read as before
    (``text_source`` stays the stored page method). With
    ``redo_stored_text`` (CLI ``--redo-stored-text``), docs whose
    existing shard rows are all ``stored_text`` are redo-eligible:
    they are re-read in the same shards dir instead of skipped as
    terminal, and the loader prefers the pdf_layout re-read.

    Reader kinds (concall_ember blueprint section 2, T-326):
    ``reader_kind`` is any object exposing the extractor names this
    runner calls through ``ext`` (``select_pages``, ``build_chunk``,
    ``build_messages``, ``USER_TEMPLATE_HEAD``, ``parse_model_json``,
    ``validate_rows``, ``apply_arithmetic_flags``, ``write_shard_pair``,
    ``discover_shards``, ``order_documents``, prompt version and
    fingerprint) plus ``READER``, ``pdf_to_doc(doc, pdf_path) ->
    (doc, ok, reason)`` and ``MANIFEST_EXTRA`` (dict merged into
    manifest rows); optional ``split_parts(doc)`` (one prompt per part,
    rows merged, ``dedupe_rows`` applied when present),
    ``TERMINAL_OUTCOMES`` and ``REDO_FILENAME``. ``None`` means the AR
    module, byte-for-byte the previous behaviour. ``lanes`` restricts
    the rotation to the named lanes (``resolve_lanes``; unknown/Zen
    refused). ``stop_file``: when the file exists no new doc starts;
    in-flight docs finish, the shard flushes, stats are written and
    the run exits 0. ``slots`` is a semaphore-like object acquired
    around each doc so an outside watcher can bound live concurrency."""
    shards_dir = Path(shards_dir)
    _guard_shards_dir(shards_dir)
    shards_dir.mkdir(parents=True, exist_ok=True)
    kind = reader_kind
    kind_obj = kind if kind is not None else ext
    active_lanes = resolve_lanes(lanes)
    reader_name = (EMBER_READER if (kind is None or kind is ext)
                   else str(getattr(kind, "READER", EMBER_READER)))
    pdf_to_doc = getattr(kind_obj, "pdf_to_doc", _layout_from_pdf)
    redo_filename = str(getattr(kind_obj, "REDO_FILENAME",
                                "needs_layout_redo.jsonl"))
    if done_ids is None:
        _rows, manifests = kind_obj.discover_shards(shards_dir)
        if kind is not None and hasattr(kind, "TERMINAL_OUTCOMES"):
            import pyarrow.parquet as pq

            done_ids = set()
            for man_path in manifests:
                for row in pq.read_table(man_path).to_pylist():
                    if str(row.get("outcome") or "") in kind.TERMINAL_OUTCOMES:
                        done_ids.add(str(row.get("doc_id") or ""))
        else:
            done_ids = ext.done_doc_ids(manifests) if manifests else set()
    redo_eligible: set[str] = set()
    if redo_stored_text:
        # Stored-text reads (all shard rows text_source='stored_text')
        # become redo-eligible: a rerun into the SAME shards dir
        # re-reads them (now with their PDF), instead of skipping
        # them as terminal. The loader prefers the pdf_layout re-read
        # over the stored row for identical keys.
        redo_eligible = _stored_text_only_doc_ids(shards_dir) & set(done_ids)
        done_ids = set(done_ids) - redo_eligible
    docs_list = list(docs)
    todo = [d for d in kind_obj.order_documents(docs_list)
            if str(d.get("doc_id") or "") not in done_ids]
    semaphores = {lane.name: threading.BoundedSemaphore(int(per_lane_ceiling))
                  for lane in LANES}
    log_path = shards_dir / "ember_run_log.jsonl"
    bench_lock = threading.Lock()
    lane_failures: dict[str, int] = {}
    lanes_benched: set[str] = set()

    def register_lane_failure(lane_name: str, rotations: list[dict],
                              reason: str, error: str) -> None:
        rotations.append({"lane": lane_name, "reason": reason,
                          "error": str(error)[:300]})
        with bench_lock:
            lane_failures[lane_name] = lane_failures.get(lane_name, 0) + 1
            if lane_failures[lane_name] >= max(1, int(lane_bench_after)):
                lanes_benched.add(lane_name)

    redo_path = shards_dir / redo_filename

    def process(doc: dict) -> dict:
        if slots is not None:
            slots.acquire()
        try:
            return _process_body(doc)
        finally:
            if slots is not None:
                slots.release()

    def _process_body(doc: dict) -> dict:
        if stop_file is not None and Path(stop_file).exists():
            return {"skipped": True}
        t0 = time.monotonic()
        pdf_info: dict = {"status": "not_configured", "bytes": 0,
                          "seconds": 0, "error": ""}
        needs_redo = False
        redo_reason = ""
        pdf_outcome = ""
        if pdf_cache is not None:
            fetched = pdf_cache.get(doc)
            pdf_info = {
                "status": fetched.get("status") or "",
                "bytes": int(fetched.get("bytes") or 0),
                "seconds": float(fetched.get("seconds") or 0),
                "error": str(fetched.get("error") or ""),
                "actual_sha256": str(fetched.get("actual_sha256") or ""),
                "expected_sha256": str(fetched.get("expected_sha256") or ""),
            }
            if fetched.get("status") in ("downloaded", "cached") and fetched.get("path"):
                if kind is not None:
                    doc, ok_pdf, pdf_reason = pdf_to_doc(doc, fetched["path"])
                    needs_redo = not ok_pdf
                    redo_reason = pdf_reason
                    pdf_outcome = "" if ok_pdf else (pdf_reason or "no_candidate_pages")
                else:
                    doc, ok, redo_reason = _layout_from_pdf(doc, fetched["path"])
                    needs_redo = not ok
            else:
                redo_reason = (f"pdf_fetch_{fetched.get('status') or 'failed'}: "
                               f"{fetched.get('error') or ''}".strip())
                if kind is not None:
                    pdf_outcome = "pdf_unavailable"
                else:
                    doc = _fallback_marked_doc(doc, redo_reason)
                needs_redo = True
        elif layout_pdf_dir:
            pdf_path = Path(layout_pdf_dir) / f"{doc.get('file_key') or ''}.pdf"
            if pdf_path.is_file():
                if kind is not None:
                    doc, ok_pdf, pdf_reason = pdf_to_doc(doc, pdf_path)
                    needs_redo = not ok_pdf
                    redo_reason = pdf_reason
                    pdf_outcome = "" if ok_pdf else (pdf_reason or "no_candidate_pages")
                else:
                    doc, ok, redo_reason = _layout_from_pdf(doc, pdf_path)
                    needs_redo = not ok
                pdf_info = {"status": "static_dir", "bytes": pdf_path.stat().st_size,
                            "seconds": 0, "error": ""}
            else:
                redo_reason = "pdf_missing"
                if kind is not None:
                    pdf_outcome = "pdf_unavailable"
                else:
                    doc = _fallback_marked_doc(doc, redo_reason)
                needs_redo = True
                pdf_info = {"status": "failed", "bytes": 0, "seconds": 0,
                            "error": "pdf_missing"}
        text_source_doc = str(doc.get("text_source") or "")

        def finish(rows: list, man: dict, lane: str, rotations: list,
                   prompt_chars: int = 0) -> dict:
            return {"rows": rows, "manifest": man, "lane": lane,
                    "rotations": rotations,
                    "elapsed_s": time.monotonic() - t0,
                    "prompt_chars": prompt_chars,
                    "text_source": text_source_doc or (
                        "stored_text" if needs_redo else ""),
                    "needs_layout_redo": bool(needs_redo),
                    "redo_reason": redo_reason,
                    "pdf_fetch": pdf_info}
        if kind is not None and pdf_outcome:
            man = _manifest_row(doc, pdf_outcome,
                                extract_run_id=extract_run_id,
                                model_version=model_version, clock=clock,
                                reader_kind=kind)
            return finish([], man, "", [])

        def read_part(part_doc: dict) -> dict:
            """One prompt for one (part-)doc: lane loop, parse, gates."""
            pages = {int(k): str(v)
                     for k, v in (part_doc.get("pages") or {}).items()}
            selected = kind_obj.select_pages(pages, selector=selector)
            base = {"rows": [], "dropped": {}, "lane": "", "rotations": [],
                    "prompt_chars": 0, "completion_chars": 0,
                    "outcome": "no_candidate_pages", "error": "",
                    "model_name": "", "extracted_at": "",
                    "pages_selected": len(selected), "arithmetic_flags": 0}
            if not selected:
                return base
            chunk = kind_obj.build_chunk(pages, selected)
            messages = kind_obj.build_messages(chunk)
            prompt_chars = len(kind_obj.USER_TEMPLATE_HEAD) + len(chunk)
            base["prompt_chars"] = prompt_chars
            rotations: list[dict] = []
            last_error = ""
            for lane in active_lanes:
                transport = transports.get(lane.name)
                if transport is None:
                    continue
                if lane.name in lanes_benched:
                    rotations.append({"lane": lane.name, "reason": "lane_benched",
                                      "error": "lane benched after repeated "
                                               "free-limit/timeout failures"})
                    continue
                sem = semaphores[lane.name]
                sem.acquire()
                try:
                    reply = transport(lane, messages, part_doc)
                except (subprocess.TimeoutExpired, TimeoutError) as exc:
                    register_lane_failure(lane.name, rotations, "timeout", str(exc))
                    last_error = str(exc)
                    continue
                except FreeLimitError as exc:
                    register_lane_failure(lane.name, rotations, "free_limit", str(exc))
                    last_error = str(exc)
                    continue
                except Exception as exc:  # noqa: BLE001 - recorded, retryable
                    if is_free_limit_error(str(exc)):
                        register_lane_failure(lane.name, rotations, "free_limit",
                                              str(exc))
                        last_error = str(exc)
                        continue
                    return {**base, "rotations": rotations, "lane": lane.name,
                            "outcome": "model_error", "error": str(exc)[:300],
                            "model_name": lane.model_short}
                finally:
                    sem.release()
                with bench_lock:
                    lane_failures[lane.name] = 0
                # Lane answered: parse + gate with Ember provenance.
                try:
                    raw = kind_obj.parse_model_json(str(reply or ""))
                except Exception as exc:  # noqa: BLE001
                    return {**base, "rotations": rotations, "lane": lane.name,
                            "outcome": "parse_error", "error": str(exc)[:300],
                            "model_name": lane.model_short,
                            "completion_chars": len(str(reply or ""))}
                extracted_at = clock()
                doc_rows, dropped = kind_obj.validate_rows(
                    raw, part_doc, model_version=model_version,
                    extract_run_id=extract_run_id, extracted_at=extracted_at,
                    reader=reader_name, read_gateway=lane.gateway,
                    read_harness=lane.harness, model_name=lane.model_short)
                n_flags = kind_obj.apply_arithmetic_flags(doc_rows)
                return {**base, "rows": doc_rows, "dropped": dropped,
                        "lane": lane.name, "rotations": rotations,
                        "outcome": None, "error": "",
                        "model_name": lane.model_short,
                        "extracted_at": extracted_at,
                        "completion_chars": len(str(reply or "")),
                        "arithmetic_flags": n_flags}
            return {**base, "rotations": rotations, "outcome": "model_error",
                    "error": "all lanes free-limited, timed out or benched: "
                             f"{last_error[:300]}"}

        def manifest_drops(rows_, dropped_):
            manifest_dropped = dict(dropped_)
            if kind is not None:
                n_unchecked = sum(
                    1 for r in rows_
                    if str(r.get("status_reason") or "") == "speaker_unchecked")
                if n_unchecked:
                    manifest_dropped["speaker_unchecked_rows"] = n_unchecked
            return sum(int(v) for v in dropped_.values()), manifest_dropped

        split_fn = (getattr(kind_obj, "split_parts", None)
                    if kind is not None else None)
        part_docs: list[dict] = (cast(list[dict], split_fn(doc))
                                 if callable(split_fn) else [doc])
        if len(part_docs) <= 1:
            part = read_part(part_docs[0] if part_docs else doc)
            if part["outcome"] == "no_candidate_pages":
                man = _manifest_row(doc, "no_candidate_pages",
                                    extract_run_id=extract_run_id,
                                    model_version=model_version, clock=clock,
                                    reader_kind=kind)
                return finish([], man, "", [])
            if part["outcome"]:
                man = _manifest_row(
                    doc, part["outcome"], extract_run_id=extract_run_id,
                    model_version=model_version, clock=clock,
                    pages_selected=part["pages_selected"],
                    prompt_chars=part["prompt_chars"],
                    completion_chars=part["completion_chars"],
                    model_name=part["model_name"], error=part["error"],
                    reader_kind=kind)
                return finish([], man, part["lane"], part["rotations"],
                              part["prompt_chars"])
            rows_dropped_n, manifest_dropped = manifest_drops(
                part["rows"], part["dropped"])
            man = _manifest_row(
                doc, "ok" if part["rows"] else "no_rows",
                extract_run_id=extract_run_id, model_version=model_version,
                clock=clock, rows_extracted=len(part["rows"]),
                rows_dropped=rows_dropped_n,
                drop_reasons=json.dumps(manifest_dropped, sort_keys=True),
                pages_selected=part["pages_selected"],
                prompt_chars=part["prompt_chars"],
                completion_chars=part["completion_chars"],
                arithmetic_flags=part["arithmetic_flags"],
                model_name=part["model_name"],
                extracted_at=part["extracted_at"], reader_kind=kind)
            return finish(part["rows"], man, part["lane"], part["rotations"],
                          part["prompt_chars"])
        parts = [read_part(p) for p in part_docs]
        rows_all = [r for p in parts for r in p["rows"]]
        dedupe = getattr(kind_obj, "dedupe_rows", None)
        if callable(dedupe):
            deduped = dedupe(rows_all)
            if isinstance(deduped, list):
                rows_all = cast(list[dict], deduped)
        else:
            seen_keys: set[str] = set()
            unique_rows = []
            for r in rows_all:
                key = json.dumps(r, sort_keys=True, default=str)
                if key not in seen_keys:
                    seen_keys.add(key)
                    unique_rows.append(r)
            rows_all = unique_rows
        dropped_all: dict[str, int] = {}
        for p in parts:
            for k2, v2 in p["dropped"].items():
                dropped_all[k2] = dropped_all.get(k2, 0) + int(v2)
        successes = [p for p in parts if p["outcome"] is None]
        if successes and rows_all:
            outcome = "ok"
        elif successes:
            outcome = "no_rows"
        elif any(p["outcome"] == "parse_error" for p in parts):
            outcome = "parse_error"
        elif any(p["outcome"] == "model_error" for p in parts):
            outcome = "model_error"
        else:
            outcome = "no_candidate_pages"
        lane_used = next((p["lane"] for p in reversed(parts) if p["lane"]), "")
        model_used = next((p["model_name"] for p in parts if p["model_name"]), "")
        error_text = next((p["error"] for p in parts if p["error"]), "")
        rows_dropped_n, manifest_dropped = manifest_drops(rows_all, dropped_all)
        total_prompt = sum(int(p["prompt_chars"]) for p in parts)
        man = _manifest_row(
            doc, outcome, extract_run_id=extract_run_id,
            model_version=model_version, clock=clock,
            rows_extracted=len(rows_all) if outcome in ("ok", "no_rows") else 0,
            rows_dropped=rows_dropped_n,
            drop_reasons=json.dumps(manifest_dropped, sort_keys=True),
            pages_selected=sum(int(p["pages_selected"]) for p in parts),
            prompt_chars=total_prompt,
            completion_chars=sum(int(p["completion_chars"]) for p in parts),
            arithmetic_flags=sum(int(p["arithmetic_flags"]) for p in parts),
            model_name=model_used,
            error=error_text if outcome in ("parse_error", "model_error") else "",
            extracted_at=next((p["extracted_at"] for p in reversed(parts)
                               if p["extracted_at"]), clock()),
            reader_kind=kind)
        return finish(rows_all if outcome in ("ok", "no_rows") else [], man,
                      lane_used, [r for p in parts for r in p["rotations"]],
                      total_prompt)

    started = time.monotonic()
    results: list[dict] = []
    all_rows: list[dict] = []
    all_manifests: list[dict] = []
    by_lane: dict[str, int] = {}
    free_limit_errors = 0
    rotations_total = 0
    shard_index = len(kind_obj.discover_shards(shards_dir)[0])
    docs_not_started = 0
    shards_written: list[str] = []

    def flush(results_chunk: list[dict]) -> None:
        nonlocal shard_index
        if not results_chunk:
            return
        shard_index += 1
        rows = [r for res in results_chunk for r in res["rows"]]
        mans = [res["manifest"] for res in results_chunk]
        sp, mp = kind_obj.write_shard_pair(rows, mans, shards_dir, shard_index)
        shards_written.extend([str(sp), str(mp)])
        # Shard is written: a fallback doc joins the redo list for a
        # later layout pass, and its PDF (if any) is deleted now (r5).
        redo_entries = [res for res in results_chunk
                        if res.get("needs_layout_redo")]
        if redo_entries:
            with redo_path.open("a", encoding="utf-8") as fh:
                for res in redo_entries:
                    fh.write(json.dumps({
                        "doc_id": res["manifest"]["doc_id"],
                        "reason": res.get("redo_reason") or "",
                        "text_source": res.get("text_source") or "stored_text",
                        "pdf_fetch": res.get("pdf_fetch") or {},
                        "extract_run_id": extract_run_id,
                        "logged_at": clock(),
                    }, ensure_ascii=False) + "\n")
        if pdf_cache is not None:
            for res in results_chunk:
                pdf_cache.release(str(res["manifest"].get("doc_id") or ""))
        with log_path.open("a", encoding="utf-8") as fh:
            for res in results_chunk:
                fh.write(json.dumps({
                    "doc_id": res["manifest"]["doc_id"],
                    "outcome": res["manifest"]["outcome"],
                    "lane": res["lane"], "rotations": res["rotations"],
                    "elapsed_s": round(res["elapsed_s"], 3),
                    "prompt_chars": res["prompt_chars"],
                    "rows_extracted": res["manifest"].get("rows_extracted", 0),
                    "text_source": res.get("text_source") or "",
                    "needs_layout_redo": bool(res.get("needs_layout_redo")),
                    "pdf_fetch": res.get("pdf_fetch") or {},
                    "extract_run_id": extract_run_id,
                    "logged_at": clock(),
                }, ensure_ascii=False) + "\n")

    pending: list[dict] = []
    if pdf_cache is not None:
        ahead = pdf_prefetch_ahead
        if ahead is None:
            ahead = pdf_cache.prefetch_ahead
        if ahead is None:
            ahead = 2 * max(1, int(workers))
        pdf_cache.start_prefetch(todo, ahead=int(ahead))
    try:
        with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
            futures = {pool.submit(process, d): d for d in todo}
            for fut in as_completed(futures):
                res = fut.result()
                if res.get("skipped"):
                    docs_not_started += 1
                    continue
                results.append(res)
                all_rows.extend(res["rows"])
                all_manifests.append(res["manifest"])
                if res["lane"]:
                    by_lane[res["lane"]] = by_lane.get(res["lane"], 0) + 1
                free_limit_errors += sum(1 for r in res["rotations"]
                                         if r.get("reason") in ("free_limit", "timeout"))
                rotations_total += len(res["rotations"])
                pending.append(res)
                if len(pending) >= int(chunk_docs):
                    flush(pending)
                    pending = []
        flush(pending)
    finally:
        if pdf_cache is not None:
            try:
                pdf_cache.release_all()
            finally:
                pdf_cache.close()
    elapsed = time.monotonic() - started
    total_prompt = sum(int(m.get("prompt_chars") or 0) for m in all_manifests)
    fallback_docs = sum(1 for r in results if r.get("needs_layout_redo"))
    source_docs: dict[str, int] = {}
    for r in results:
        key = r.get("text_source") or "stored_legacy"
        source_docs[key] = source_docs.get(key, 0) + 1
    pdf_stream: dict = {"enabled": pdf_cache is not None}
    if pdf_cache is not None:
        pdf_stream.update(pdf_cache.stats())
    pdf_stream.update({
        "fallback_docs": fallback_docs,
        "fallback_fraction": (round(fallback_docs / len(results), 4)
                              if results else 0),
        "text_source_docs": source_docs,
        "needs_layout_redo_path": str(redo_path) if fallback_docs else "",
    })
    return {
        "docs_in": len(docs_list),
        "docs_processed": len(results),
        "docs_skipped_done": len(done_ids),
        "rows": len(all_rows),
        "outcomes": {o: sum(1 for m in all_manifests if m["outcome"] == o)
                     for o in sorted({m["outcome"] for m in all_manifests})},
        "by_lane": by_lane,
        "free_limit_errors": free_limit_errors,
        "lanes_benched": sorted(lanes_benched),
        "rotations": rotations_total,
        "prompt_chars": total_prompt,
        "elapsed_s": round(elapsed, 3),
        "chars_per_s": round(total_prompt / elapsed, 1) if elapsed > 0 else 0,
        "docs_per_hour": round(len(results) / elapsed * 3600, 2) if elapsed > 0 else 0,
        "shards": shards_written,
        "shards_dir": str(shards_dir),
        "workers": int(workers), "per_lane_ceiling": int(per_lane_ceiling),
        "selector": selector or ext.DEFAULT_SELECTOR_CONFIG,
        "layout_pdf_dir": str(layout_pdf_dir) if layout_pdf_dir else "",
        "redo_stored_text": bool(redo_stored_text),
        "redo_eligible_docs": len(redo_eligible),
        "pdf_stream": pdf_stream,
        "extract_run_id": extract_run_id,
        "reader": reader_name,
        "lanes": [lane.name for lane in active_lanes],
        "stop_file": str(stop_file) if stop_file else "",
        "stopped": bool(stop_file and Path(stop_file).exists()),
        "docs_not_started": docs_not_started,
    }


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        description="AR 2010-2020 free Muse Ember extraction runner (T-313 r2)")
    ap.add_argument("--make-assignment", default="",
                    help="write the Colab/Ember assignment CSV here and exit")
    ap.add_argument("--worklist", default="D:/RealityEngine/w4_sources/ar_2010_2020_worklist.parquet",
                    help="worklist parquet (build_worklist output)")
    ap.add_argument("--colab-docs", type=int, default=790,
                    help="first N docs in worklist order (P0 first) assigned to Colab; rest to Ember")
    ap.add_argument("--trial-sample", default="",
                    help="write the seeded trial sample JSON here and exit")
    ap.add_argument("--text-db", default="D:/RealityEngine/w4_sources/ar_2010_2020_text.db",
                    help="real-page store (page_texts/documents)")
    ap.add_argument("--seed", type=int, default=23)
    ap.add_argument("--n", type=int, default=20)
    ap.add_argument("--exclude-docs", default="",
                    help="comma-separated doc_ids never to sample (the 12 gold docs)")
    ap.add_argument("--prepare-prompts", default="",
                    help="write chunk+digest reading files for --sample-json docs into this dir and exit")
    ap.add_argument("--sample-json", default="",
                    help="trial sample JSON (list of doc rows or {sample:[...]})")
    ap.add_argument("--assignment", default="",
                    help="assignment CSV from --make-assignment (Ember rows are read)")
    ap.add_argument("--doc-ids", default="",
                    help="comma-separated doc_ids to read (overrides --assignment)")
    ap.add_argument("--shards-dir", default="", help="output shard folder (loader --shards-dir format)")
    ap.add_argument("--reply-dir", default="",
                    help="agent-in-loop replies dir; without it, lanes run via opencode CLI")
    ap.add_argument("--workers", type=int, default=3)
    ap.add_argument("--per-lane-ceiling", type=int, default=3)
    ap.add_argument("--selector", default="", help="named selector config (default: wide)")
    ap.add_argument("--limit", type=int, default=0, help="read at most N docs this run")
    ap.add_argument("--extract-run-id", default="ember-t313")
    ap.add_argument("--timeout-s", type=int, default=300,
                    help="Go lane per-call timeout seconds (r4: short, so a "
                         "hung/rate-limited Go lane falls through fast)")
    ap.add_argument("--muse-timeout-s", type=int, default=1200,
                    help="Muse Code lane per-call timeout seconds")
    ap.add_argument("--lane-bench-after", type=int, default=2,
                    help="consecutive free-limit/timeout failures before a "
                         "lane is benched for the rest of the run")
    ap.add_argument("--lanes", default="",
                    help="comma-separated lanes to run (default: go,muse-code)")
    ap.add_argument("--stop-file", default="",
                    help="when this file exists, no new doc starts; in-flight docs finish and the run exits 0")
    ap.add_argument("--layout-pdf-dir", default="",
                    help="dir of <file_key>.pdf annual reports; selected page texts are layout-rebuilt from word coordinates before reading (T-313 r3). Missing PDF keeps stored text, marked stored_text + needs_layout_redo (r5).")
    ap.add_argument("--pdf-cache-dir", default="",
                    help="streaming PDF cache dir (T-313 r5; bulk: D:/RealityEngine/pdf_cache_ar); a prefetch thread keeps the next K PDFs here and each is deleted once its shard is written. Overrides --layout-pdf-dir per doc.")
    ap.add_argument("--pdf-cache-max-gb", type=float, default=3.0,
                    help="retained cache cap in GB (committed PDFs never exceed it; default 3)")
    ap.add_argument("--pdf-prefetch-ahead", type=int, default=0,
                    help="K = PDFs prefetched ahead of the workers (default 0 = 2x workers)")
    ap.add_argument("--pdf-fetch-rate-limit-s", type=float, default=0.5,
                    help="minimum seconds between PDF fetch starts (polite; default 0.5)")
    ap.add_argument("--pdf-fetch-retries", type=int, default=3,
                    help="fetch attempts per doc on transient errors (default 3)")
    ap.add_argument("--pdf-fetch-timeout-s", type=int, default=120,
                    help="per-fetch timeout seconds (default 120)")
    ap.add_argument("--redo-stored-text", action="store_true",
                    help="re-read docs whose existing shard rows are all text_source='stored_text' in the same shards dir (instead of skipping them as terminal); the loader prefers the pdf_layout re-read (T-313 r5)")
    args = ap.parse_args(argv)
    if args.lanes:
        try:
            resolve_lanes(args.lanes)
        except ValueError as exc:
            ap.error(str(exc))

    if args.make_assignment:
        rows = load_worklist_parquet(args.worklist)
        assignment = build_assignment(rows, colab_docs=args.colab_docs)
        write_assignment(assignment, args.make_assignment)
        by = {}
        for r in assignment:
            by[r["assigned_to"]] = by.get(r["assigned_to"], 0) + 1
        print(f"assignment: rows={len(assignment)} by_assigned={by} colab_docs={args.colab_docs} -> {args.make_assignment}")
        return 0

    if args.trial_sample:
        rows = load_worklist_parquet(args.worklist)
        available = available_doc_ids(args.text_db)
        exclude = [d for d in args.exclude_docs.split(",") if d]
        picked = pick_trial_docs(rows, available, seed=args.seed, n=args.n,
                                 exclude_doc_ids=exclude)
        payload = {"seed": args.seed, "n": len(picked),
                   "available_pool": len(available),
                   "sample": [{k: r.get(k, "") for k in
                               ("doc_id", "scripcode", "year", "file_key", "isin",
                                "symbol", "company_name", "published_date",
                                "published_at", "priority")}
                              for r in picked]}
        Path(args.trial_sample).parent.mkdir(parents=True, exist_ok=True)
        Path(args.trial_sample).write_text(json.dumps(payload, indent=1), encoding="utf-8")
        print(f"trial sample: n={len(picked)} seed={args.seed} available={len(available)} -> {args.trial_sample}")
        return 0

    if args.prepare_prompts:
        if not args.sample_json:
            raise ValueError("--prepare-prompts needs --sample-json")
        data = json.loads(Path(args.sample_json).read_text(encoding="utf-8"))
        sample = data.get("sample") if isinstance(data, dict) else data
        doc_ids = [str(r["doc_id"]) for r in sample]
        docs = docs_from_text_db(args.text_db, doc_ids)
        prio = {str(r["doc_id"]): r.get("priority") for r in sample}
        for d in docs:
            if prio.get(d["doc_id"]) is not None:
                d["priority"] = int(prio[d["doc_id"]])
        index = prepare_prompts(docs, args.prepare_prompts,
                                selector=args.selector or None)
        total = sum(i["prompt_chars"] for i in index)
        print(f"prepared: docs={len(index)} prompt_chars={total} -> {args.prepare_prompts}")
        return 0

    if not args.shards_dir:
        raise ValueError("--shards-dir is required for a run")
    if args.doc_ids:
        doc_ids = [d for d in args.doc_ids.split(",") if d]
        docs = docs_from_text_db(args.text_db, doc_ids)
    elif args.assignment:
        assignment = load_assignment(args.assignment)
        ember = [r for r in assignment if r["assigned_to"] == "ember"]
        if args.limit > 0:
            ember = ember[:args.limit]
        docs = docs_from_text_db(args.text_db, [r["doc_id"] for r in ember])
        prio = {r["doc_id"]: r["priority"] for r in ember}
        for d in docs:
            if d["doc_id"] in prio:
                d["priority"] = prio[d["doc_id"]]
    elif args.sample_json:
        data = json.loads(Path(args.sample_json).read_text(encoding="utf-8"))
        sample = data.get("sample") if isinstance(data, dict) else data
        docs = docs_from_text_db(args.text_db, [str(r["doc_id"]) for r in sample])
        prio = {str(r["doc_id"]): r.get("priority") for r in sample}
        for d in docs:
            if prio.get(d["doc_id"]) is not None:
                d["priority"] = int(prio[d["doc_id"]])
    else:
        raise ValueError("pass --doc-ids, --assignment, or --sample-json")
    if args.limit > 0 and args.doc_ids:
        docs = docs[:args.limit]
    pdf_cache = None
    if args.pdf_cache_dir:
        # Worklist-only docs (no text-store row) still need a file_key
        # (cache filename) and pdf_url (fetch source): fill missing
        # identity/url fields from the worklist, never overwriting
        # text-store values (pdf_sha256 stays text-store-only).
        try:
            work_by_id = {str(r.get("doc_id") or ""): r
                          for r in load_worklist_parquet(args.worklist)}
        except Exception:  # noqa: BLE001 - enrichment is best-effort
            work_by_id = {}
        for d in docs:
            w = work_by_id.get(str(d.get("doc_id") or ""))
            if not w:
                continue
            for f in ("scripcode", "year", "file_key", "isin", "symbol",
                      "pdf_url", "published_date", "published_at"):
                if not d.get(f) and w.get(f):
                    d[f] = w[f]
            d["year"] = str(d.get("year") or "")
        pdf_cache = StreamingPdfCache(
            args.pdf_cache_dir,
            max_bytes=int(float(args.pdf_cache_max_gb) * 1_000_000_000),
            retries=args.pdf_fetch_retries,
            rate_limit_s=args.pdf_fetch_rate_limit_s,
            timeout_s=args.pdf_fetch_timeout_s,
            prefetch_ahead=(int(args.pdf_prefetch_ahead) if args.pdf_prefetch_ahead > 0
                            else 2 * max(1, int(args.workers))))
    lanes = [x for x in args.lanes.split(",") if x] or None
    transports = default_transports(
        reply_dir=args.reply_dir or None, go_timeout_s=args.timeout_s,
        muse_timeout_s=args.muse_timeout_s,
        work_dir=str(Path(args.shards_dir) / "cli_prompts"), lanes=lanes)
    stats = run_ember_extraction(
        docs, shards_dir=args.shards_dir, transports=transports,
        workers=args.workers, per_lane_ceiling=args.per_lane_ceiling,
        selector=args.selector or None,
        extract_run_id=args.extract_run_id,
        layout_pdf_dir=args.layout_pdf_dir or None,
        lane_bench_after=args.lane_bench_after,
        pdf_cache=pdf_cache,
        redo_stored_text=args.redo_stored_text,
        lanes=lanes, stop_file=args.stop_file or None)
    print(json.dumps(stats, indent=1, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
