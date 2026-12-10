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

Trial mode (rule: test labels on random ARs first): ``pick_trial_docs``
draws the seeded random sample (seed 23, gold docs excluded) and
``prepare_prompts`` writes each doc's full prompt chunk plus a
numeric-line digest for a human/agent reader; the reader's JSON replies
then go through the same runner via ``ReplyFileTransport``.
"""
from __future__ import annotations

import argparse
import csv
import json
import random
import re
import subprocess
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable

from reality_engine.ingestion import ar_extract_vllm as ext

__all__ = [
    "Lane", "LANES", "EMBER_READER", "FreeLimitError", "is_free_limit_error",
    "OpencodeCliTransport", "ReplyFileTransport", "MuseCliTransport",
    "docs_from_text_db", "build_assignment", "write_assignment",
    "load_assignment", "pick_trial_docs", "prepare_prompts",
    "run_ember_extraction", "safe_stem", "main",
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
        con.row_factory = lambda cur, row: dict(zip([d[0] for d in cur.description], row))
        for doc_id in wanted:
            meta = con.execute(
                "SELECT doc_id, scripcode, year, file_key, isin, symbol, "
                "pdf_url, published_date, published_at FROM documents WHERE doc_id=?",
                (doc_id,)).fetchone()
            doc = meta or {"doc_id": doc_id, "scripcode": "", "year": "", "file_key": "",
                           "isin": "", "symbol": "", "pdf_url": "",
                           "published_date": "", "published_at": ""}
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
                  model_version: str, clock: Callable[[], str], **kw) -> dict:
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
        "prompt_version": ext.PROMPT_VERSION, "prompt_fp": ext.prompt_fp(),
        "notebook_version": ext.NOTEBOOK_VERSION, "error": "",
    }
    base.update(kw)
    return base


def _guard_shards_dir(shards_dir: Path) -> None:
    data_dir = (Path(__file__).resolve().parents[1] / "data").resolve()
    resolved = shards_dir.resolve()
    if resolved == data_dir or data_dir in resolved.parents:
        raise ValueError(f"refusing to write Ember shards into the live data dir: {shards_dir}")


def _layout_rebuilt_doc(doc: dict, pdf_dir: str | Path) -> dict:
    """Swap stored page texts for layout-rebuilt ones (T-313 round 3).

    Finds ``<pdf_dir>/<file_key>.pdf``; when present, rebuilds every
    page the doc already has by word coordinates (``ar_layout_text``)
    and stamps those pages ``text_layer_layout`` in ``page_methods``
    (the row-level ``text_source`` provenance). Pages whose rebuild is
    empty keep their stored text. Missing/unreadable PDF = stored text
    unchanged (pre-fix behaviour), never an error."""
    from reality_engine.ingestion import ar_layout_text as layout

    pdf_path = Path(pdf_dir) / f"{doc.get('file_key') or ''}.pdf"
    if not pdf_path.is_file():
        return doc
    pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
    if not pages:
        return doc
    try:
        rebuilt = layout.rebuild_pdf_pages(pdf_path, sorted(pages))
    except Exception:  # noqa: BLE001 - fallback is the stored text
        return doc
    out = dict(doc)
    merged = dict(pages)
    methods = {int(k): str(v) for k, v in (doc.get("page_methods") or {}).items()}
    for page_no, text in rebuilt.items():
        if text.strip():
            merged[page_no] = text
            methods[page_no] = layout.LAYOUT_METHOD
    out["pages"] = merged
    out["page_methods"] = methods
    return out


def run_ember_extraction(docs: Iterable[dict], *, shards_dir: str | Path,
                         transports: dict[str, Callable], workers: int = 3,
                         per_lane_ceiling: int = 3, selector: str | None = None,
                         extract_run_id: str, model_version: str = "ember-cli",
                         done_ids: set[str] | None = None,
                         clock: Callable[[], str] = _utc_now_iso,
                         chunk_docs: int = 25,
                         layout_pdf_dir: str | Path | None = None,
                         lane_bench_after: int = 2) -> dict:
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
    rerun resumes."""
    shards_dir = Path(shards_dir)
    _guard_shards_dir(shards_dir)
    shards_dir.mkdir(parents=True, exist_ok=True)
    if done_ids is None:
        _rows, manifests = ext.discover_shards(shards_dir)
        done_ids = ext.done_doc_ids(manifests) if manifests else set()
    docs_list = list(docs)
    todo = [d for d in ext.order_documents(docs_list)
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

    def process(doc: dict) -> dict:
        t0 = time.monotonic()
        if layout_pdf_dir:
            doc = _layout_rebuilt_doc(doc, layout_pdf_dir)
        doc_id = str(doc.get("doc_id") or "")
        pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
        selected = ext.select_pages(pages, selector=selector)
        if not selected:
            man = _manifest_row(doc, "no_candidate_pages",
                                extract_run_id=extract_run_id,
                                model_version=model_version, clock=clock)
            return {"rows": [], "manifest": man, "lane": "",
                    "rotations": [], "elapsed_s": time.monotonic() - t0,
                    "prompt_chars": 0}
        chunk = ext.build_chunk(pages, selected)
        messages = ext.build_messages(chunk)
        prompt_chars = len(ext.USER_TEMPLATE_HEAD) + len(chunk)
        rotations: list[dict] = []
        last_error = ""
        for lane in LANES:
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
                reply = transport(lane, messages, doc)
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
                man = _manifest_row(
                    doc, "model_error", extract_run_id=extract_run_id,
                    model_version=model_version, clock=clock,
                    pages_selected=len(selected), prompt_chars=prompt_chars,
                    model_name=lane.model_short,
                    error=str(exc)[:300])
                return {"rows": [], "manifest": man, "lane": lane.name,
                        "rotations": rotations,
                        "elapsed_s": time.monotonic() - t0,
                        "prompt_chars": prompt_chars}
            finally:
                sem.release()
            with bench_lock:
                lane_failures[lane.name] = 0
            # Lane answered: parse + gate with Ember provenance.
            try:
                raw = ext.parse_model_json(str(reply or ""))
            except Exception as exc:  # noqa: BLE001
                man = _manifest_row(
                    doc, "parse_error", extract_run_id=extract_run_id,
                    model_version=model_version, clock=clock,
                    pages_selected=len(selected), prompt_chars=prompt_chars,
                    completion_chars=len(str(reply or "")),
                    model_name=lane.model_short, error=str(exc)[:300])
                return {"rows": [], "manifest": man, "lane": lane.name,
                        "rotations": rotations,
                        "elapsed_s": time.monotonic() - t0,
                        "prompt_chars": prompt_chars}
            extracted_at = clock()
            doc_rows, dropped = ext.validate_rows(
                raw, doc, model_version=model_version,
                extract_run_id=extract_run_id, extracted_at=extracted_at,
                reader=EMBER_READER, read_gateway=lane.gateway,
                read_harness=lane.harness, model_name=lane.model_short)
            n_flags = ext.apply_arithmetic_flags(doc_rows)
            man = _manifest_row(
                doc, "ok" if doc_rows else "no_rows",
                extract_run_id=extract_run_id, model_version=model_version,
                clock=clock, rows_extracted=len(doc_rows),
                rows_dropped=sum(dropped.values()),
                drop_reasons=json.dumps(dropped, sort_keys=True),
                pages_selected=len(selected), prompt_chars=prompt_chars,
                completion_chars=len(str(reply or "")),
                arithmetic_flags=n_flags, model_name=lane.model_short,
                extracted_at=extracted_at)
            return {"rows": doc_rows, "manifest": man, "lane": lane.name,
                    "rotations": rotations,
                    "elapsed_s": time.monotonic() - t0,
                    "prompt_chars": prompt_chars}
        man = _manifest_row(
            doc, "model_error", extract_run_id=extract_run_id,
            model_version=model_version, clock=clock,
            pages_selected=len(selected), prompt_chars=prompt_chars,
            error=f"all lanes free-limited, timed out or benched: {last_error[:300]}")
        return {"rows": [], "manifest": man, "lane": "", "rotations": rotations,
                "elapsed_s": time.monotonic() - t0, "prompt_chars": prompt_chars}

    started = time.monotonic()
    results: list[dict] = []
    all_rows: list[dict] = []
    all_manifests: list[dict] = []
    by_lane: dict[str, int] = {}
    free_limit_errors = 0
    rotations_total = 0
    shard_index = len(ext.discover_shards(shards_dir)[0])
    shards_written: list[str] = []

    def flush(results_chunk: list[dict]) -> None:
        nonlocal shard_index
        if not results_chunk:
            return
        shard_index += 1
        rows = [r for res in results_chunk for r in res["rows"]]
        mans = [res["manifest"] for res in results_chunk]
        sp, mp = ext.write_shard_pair(rows, mans, shards_dir, shard_index)
        shards_written.extend([str(sp), str(mp)])
        with log_path.open("a", encoding="utf-8") as fh:
            for res in results_chunk:
                fh.write(json.dumps({
                    "doc_id": res["manifest"]["doc_id"],
                    "outcome": res["manifest"]["outcome"],
                    "lane": res["lane"], "rotations": res["rotations"],
                    "elapsed_s": round(res["elapsed_s"], 3),
                    "prompt_chars": res["prompt_chars"],
                    "rows_extracted": res["manifest"].get("rows_extracted", 0),
                    "extract_run_id": extract_run_id,
                    "logged_at": clock(),
                }, ensure_ascii=False) + "\n")

    pending: list[dict] = []
    with ThreadPoolExecutor(max_workers=max(1, int(workers))) as pool:
        futures = {pool.submit(process, d): d for d in todo}
        for fut in as_completed(futures):
            res = fut.result()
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
    elapsed = time.monotonic() - started
    total_prompt = sum(int(m.get("prompt_chars") or 0) for m in all_manifests)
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
        "extract_run_id": extract_run_id,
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
    ap.add_argument("--layout-pdf-dir", default="",
                    help="dir of <file_key>.pdf annual reports; selected page texts are layout-rebuilt from word coordinates before reading (T-313 r3). Missing PDF keeps stored text.")
    args = ap.parse_args(argv)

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
        lane_bench_after=args.lane_bench_after)
    print(json.dumps(stats, indent=1, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
