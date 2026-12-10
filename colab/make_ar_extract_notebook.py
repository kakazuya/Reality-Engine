"""Generate ``colab/ar_extract_vllm.ipynb`` (T-313 T4 profile, 10 Dec 2026).

Never hand-edit the .ipynb: edit this generator (outer cells) or the laptop
module ``reality_engine/ingestion/ar_extract_vllm.py`` (extraction core),
then run ``python colab/make_ar_extract_notebook.py``. The core cell is a
slice of the tested module (imports header through the end of
``estimate_t4_units``, minus loader-only imports and ``__all__``), so the
notebook needs no repo clone on Colab and cannot drift from the module the
tests cover. ``--check`` regenerates in memory and exits 1 when the
committed notebook differs. Stdlib only (no nbformat needed).

Profiles: ``a100`` (default) is the foreground Qwen4/Qwen3-32B run guarded
by GRADE_PASS.json, unchanged. ``t4`` adds a GPU-preflight cell and a
background-runner launch cell (subprocess + nohup, heartbeat/STOP files on
Drive, Qwen3-14B-AWQ dtype=half, gateway colab-t4) as a SECOND reader beside
Ember-main; it never gates the Ember read. T4 code lives in its own cells
and config block so a rebase onto the selector worker's branch stays
trivial (regenerate after rebasing).
"""
from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MODULE = REPO / "reality_engine" / "ingestion" / "ar_extract_vllm.py"
NOTEBOOK = REPO / "colab" / "ar_extract_vllm.ipynb"

CORE_HEADER = (
    "# --- Extraction core (copied from reality_engine/ingestion/ar_extract_vllm.py "
    "by colab/make_ar_extract_notebook.py; contract v2 + T-313 r2 wide selector "
    "+ T-313 T4 profile) ---"
)

_DROP_LINES = {
    "import sqlite3",
    "import subprocess",
    "import sys",
    "import tempfile",
    "from reality_engine.research.build_run import BuildRun",
}


def core_source(module_path: Path = MODULE) -> str:
    """The notebook core cell: module slice from ``import hashlib`` to just
    before the seed-texts banner (end of estimate_t4_units / T4 block),
    loader-only imports and ``__all__`` removed."""
    lines = module_path.read_text(encoding="utf-8").splitlines()
    start = next(i for i, l in enumerate(lines) if l == "import hashlib")
    title = next(i for i, l in enumerate(lines) if l.startswith("# Seed texts"))
    end = title
    while lines[end - 1].strip() in ("",) or set(lines[end - 1].strip()) == {"-"}:
        end -= 1
    kept: list[str] = []
    in_all = False
    for line in lines[start:end]:
        if line.startswith("__all__ = ["):
            in_all = True
            continue
        if in_all:
            if line.strip() == "]":
                in_all = False
            continue
        if line.strip() in _DROP_LINES:
            continue
        kept.append(line)
    text = CORE_HEADER + "\n" + "\n".join(kept).strip("\n") + "\n"
    return text


CELL0_MD = '''# AR 2010-2020 vLLM extraction (W8 item 4, T-312; T4 profile T-313)

**Runtime: A100 (40 GB) for `PROFILE = "a100"`, T4 (15 GB, shared with OCR) for `PROFILE = "t4"`. Press Run all. No secrets** (the repo is public).

What this does: serves an open-weight model with vLLM and extracts, from each annual report's text, (a) the annual financial-statement lines (revenue from operations, other income, total income, EBITDA when stated, finance cost, depreciation, profit before tax, tax expense, profit after tax, total equity, total borrowings; standalone and consolidated separately; current and previous year separately) and (b) operating quantities (installed capacity, production/sales volume, capacity utilisation, order book, segment revenue, major raw materials). Every row carries doc id, page, the verbatim snippet, model name/version, prompt version/fingerprint, run id and extraction time. Rows are **unverified model reads** until checked against filed numbers on the laptop.

**Gate (do not skip).** `RUN_MODE = "trial"` processes 40 strategy-universe documents into the profile's trial folder. A non-author grader then grades 60 extracted rows against the page text (bar: >= 70% R and <= 5% W+J, plus RECALL >= 90% on selected pages) and writes the profile's `GRADE_PASS.json`. `RUN_MODE = "bulk"` refuses to start without that marker at the current prompt fingerprint. Full procedure: `docs/COLAB.md` (T-312 section).

**T4 profile (second reader only).** `PROFILE = "t4"` serves `Qwen/Qwen3-14B-AWQ` with `dtype="half"` on the shared T4 as a SECOND reader beside the free Muse Ember main read: it reads the SAME selected pages (P0 first), in a background subprocess (the launch cell returns immediately), writing the same shard format with gateway `colab-t4` provenance, a `heartbeat.json` progress file and a `STOP` file to halt cleanly. It supplements Ember and never gates it; the loader pairs the two reads (`--second-reader-dir`). See the T4 cells below and `docs/COLAB.md`.

Inputs (already on Drive, read-only here): `outputs/ar_text/` and `outputs/ar_ocr/` page-text shards from the text/OCR notebooks, plus `inputs/ar_text_seed/` when the laptop seed export has been uploaded. Priority order comes from `inputs/ar_2010_2020_worklist.parquet`: strategy universe first. Outputs are resumable shards + manifests; re-running skips documents with a terminal outcome.

Contract v2 (T-313): widened measures + NEW: codes, statement/period_end_date per row, script atom_context, RECALL gate (>=90% of gold facts on selected pages) in addition to R/P/W/J, and two-reader atoms (Ember + Qwen) with confidence. See docs/AR_ATOM_CONTRACT.md. Probe Qwen4 first with colab/qwen4_probe.ipynb.
'''

CELL1_CODE = '''# --- CONFIG (edit RUN_MODE / PROFILE only) -----------------------------------
import os
from pathlib import Path

NOTEBOOK_VERSION = "ar_extract_vllm-2026-12-10.3"
MODEL_ID = "Qwen/Qwen4-35B-A3B-FP8"  # a100 preferred (Addendum 1); fallback "Qwen/Qwen3-32B-AWQ"
PROFILE = "a100"        # "a100" = foreground A100 run; "t4" = SECOND reader on the shared
                        # Colab T4 (background job, Qwen3-14B-AWQ dtype=half, gateway
                        # colab-t4). Ember is the main reader; T4 only supplements it.
T4_MODEL_ID = ""        # t4 only: "" = Qwen/Qwen3-14B-AWQ; "Qwen/Qwen3-8B-AWQ" = fallback
if T4_MODEL_ID:
    os.environ["AR_EXTRACT_T4_MODEL_ID"] = T4_MODEL_ID
RUN_MODE = "trial"        # "trial" = first 40 candidate documents; "bulk" = everything left (needs this profile's grade marker)
TRIAL_DOCS = 40
BATCH_SIZE = 16           # prompts per vLLM batch (continuous batching does the rest); the t4 runner uses 4
DOCS_PER_RUN_CHUNK = 160  # documents per shard+manifest write (resume granularity); the t4 runner uses 40
# --- COLAB DRIVE RESOLVER (T-313 T4 fix): start ---
# Content-aware resolution (fix round 1): the hard-coded MyDrive path is an
# EMPTY decoy in the Neo account, so existence alone is not enough - a
# candidate qualifies only when it holds an expected input folder. The
# shared folder arrives via shortcut mounts under MyDrive, Shareddrives or
# .shortcut-targets-by-id. Marked block: tests exec exactly this text.
import os
from pathlib import Path

MYDRIVE_COLAB = Path("/content/drive/MyDrive/InfoDiffusion_archive/colab")
_COLAB_MARKERS = ("outputs/ar_text", "outputs/ar_ocr", "inputs/ar_text_seed")


def _colab_dir_qualifies(path):
    return any((path / marker).is_dir() for marker in _COLAB_MARKERS)


def _default_colab_candidates():
    candidates = [MYDRIVE_COLAB]
    roots = [Path("/content/drive/MyDrive"), Path("/content/drive/Shareddrives"),
             Path("/content/drive/.shortcut-targets-by-id")]
    for root in roots:
        try:
            entries = sorted(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir():
                candidates.extend([entry / "InfoDiffusion_archive" / "colab",
                                   entry / "colab", entry])
    seen, unique = set(), []
    for cand in candidates:
        if cand not in seen:
            seen.add(cand)
            unique.append(cand)
    return unique


def resolve_colab_dir(environ=None, candidates=None):
    """Return the mounted ``colab`` folder holding the expected inputs.

    Order: REALITY_COLAB_DIR (points straight at the colab folder), then
    REALITY_COLAB_DRIVE_ROOT (``<root>/InfoDiffusion_archive/colab``), then
    the auto-detect candidates (MyDrive, then shortcut mounts under
    MyDrive / Shareddrives / .shortcut-targets-by-id). A folder qualifies
    only when it contains one of outputs/ar_text, outputs/ar_ocr or
    inputs/ar_text_seed - an empty decoy folder is skipped. Raises
    FileNotFoundError listing every path tried.
    """
    env = os.environ if environ is None else environ
    tried = []
    direct = env.get("REALITY_COLAB_DIR")
    ordered = ([Path(direct)] if direct else [])
    drive_root = env.get("REALITY_COLAB_DRIVE_ROOT")
    if drive_root:
        ordered.append(Path(drive_root) / "InfoDiffusion_archive/colab")
    ordered.extend([Path(c) for c in candidates]
                   if candidates is not None else _default_colab_candidates())
    for cand in ordered:
        tried.append(cand)
        if _colab_dir_qualifies(cand):
            return cand
    raise FileNotFoundError(
        "Colab Drive folder not found (no candidate contains outputs/ar_text, "
        "outputs/ar_ocr or inputs/ar_text_seed); tried: "
        + ", ".join(str(p) for p in tried)
        + ". Mount Drive first, add the InfoDiffusion_archive shortcut in "
          "this account, or set REALITY_COLAB_DIR to the colab folder.")


# --- COLAB DRIVE RESOLVER (T-313 T4 fix): end ---
# Drive paths (DRIVE_COLAB, TEXT_DIR, ..., OUT_DIR, GRADE_MARKER) are set in
# the mount cell below, AFTER Drive is mounted and resolve_colab_dir() runs
# (the resolver checks which candidate holds the input folders).
'''

CELL2_MD = '''## Why this model

`Qwen/Qwen3-32B-AWQ` (official Qwen AWQ 4-bit build): Apache-2.0 licence (commercial research use allowed, keep the notice), 32.8B parameters quantised to 4-bit AWQ weights (~18-20 GB), so an A100 40 GB still leaves roughly half the card for KV cache and batched decoding. vLLM serves it directly (the model card requires `vllm>=0.8.5`). It is run with **thinking disabled** (`enable_thinking=False`): this is verbatim table extraction, reasoning tokens would only burn units and break JSON. The 32B size is the accuracy/speed balance for a strict page-text grade: the 14B AWQ sibling is about twice as fast but weaker at basis/period discrimination; the trial's measured tokens/second decides whether to stay at 32B (change `MODEL_ID` in CONFIG and re-grade: the fingerprint includes the model, so an old grade no longer counts). Temperature is 0.
'''

CELL3_CODE = '''# --- Mount Drive, resolve the colab folder, find inputs (fail fast) ----------
try:
    from google.colab import drive
    drive.mount("/content/drive")
except ImportError:
    print("not in Colab: Drive mount skipped (local test only)")

DRIVE_COLAB = resolve_colab_dir()  # T-313 T4 fix: content-aware (skips empty decoys)
TEXT_DIR = DRIVE_COLAB / "outputs" / "ar_text"
OCR_DIR = DRIVE_COLAB / "outputs" / "ar_ocr"
SEED_DIR = DRIVE_COLAB / "inputs" / "ar_text_seed"
WORKLIST_PATH = DRIVE_COLAB / "inputs" / "ar_2010_2020_worklist.parquet"
TRIAL_DIR = DRIVE_COLAB / "outputs" / "ar_extract_trial"
BULK_DIR = DRIVE_COLAB / "outputs" / "ar_extract"
T4_TRIAL_DIR = DRIVE_COLAB / "outputs" / "ar_extract_t4_trial"
T4_BULK_DIR = DRIVE_COLAB / "outputs" / "ar_extract_t4"
if PROFILE == "t4":
    OUT_DIR = T4_TRIAL_DIR if RUN_MODE == "trial" else T4_BULK_DIR
    GRADE_MARKER = T4_BULK_DIR / "GRADE_PASS_T4.json"
elif PROFILE == "a100":
    OUT_DIR = TRIAL_DIR if RUN_MODE == "trial" else BULK_DIR
    GRADE_MARKER = BULK_DIR / "GRADE_PASS.json"
else:
    raise SystemExit(f"STOP: PROFILE must be 'a100' or 't4', got {PROFILE!r}")
print(f"profile={PROFILE} mode={RUN_MODE} drive={DRIVE_COLAB} out={OUT_DIR}")

input_dirs = [d for d in (TEXT_DIR, OCR_DIR, SEED_DIR) if d.is_dir()]
shard_paths = []
for d in input_dirs:
    found = sorted(d.rglob("shard_*.parquet"))
    print(f"{d}: {len(found)} text shards")
    shard_paths.extend(found)
if not shard_paths:
    raise SystemExit(
        "STOP: no AR text shards on Drive yet. Run colab/ar_2010_2020_text.ipynb "
        "(priority-0 batch first) or upload the seed export to inputs/ar_text_seed, "
        "then Run all again. Nothing was loaded and no units were spent on the model.")
'''

CELL4_MD = '''## Extraction core (mirror of the tested module)

The next cell is generated from `reality_engine/ingestion/ar_extract_vllm.py` (the version the laptop tests cover) by `colab/make_ar_extract_notebook.py`: prompt, candidate-page selection, JSON parsing, deterministic splice gates, arithmetic flags, shard writing, grade-gate helpers, and the T-313 T4 profile helpers. Never hand-edit that cell or this notebook; edit the generator or the module and regenerate. Quantised-model serving is the only Colab-specific part, further below.
'''

CELL6_CODE = '''# --- Load documents, order by priority, apply the grade gate ----------------
import pyarrow.parquet as pq

worklist_priority = {}
if WORKLIST_PATH.is_file():
    for row in pq.read_table(WORKLIST_PATH, columns=["doc_id", "priority"]).to_pylist():
        worklist_priority[str(row["doc_id"])] = int(row["priority"])
    print(f"worklist priorities: {len(worklist_priority)} documents")
else:
    print(f"no worklist at {WORKLIST_PATH}; ordering falls back to ISIN presence")

if RUN_MODE == "bulk":
    allowed, reason = check_grade_marker(GRADE_MARKER, fingerprint=fingerprint_for_profile(PROFILE))
    if not allowed:
        raise SystemExit(f"STOP (grade gate): {reason}. Run the 40-document trial, "
                         "grade 60 rows by a non-author, and record the marker first.")
    print(f"grade gate: {reason}")

docs = docs_from_shards(shard_paths, worklist_priority)
docs = order_documents(docs)
print(f"documents with text: {len(docs)}")

OUT_DIR.mkdir(parents=True, exist_ok=True)
existing_manifests = sorted(OUT_DIR.glob("manifest_*.parquet"))
already_done = done_doc_ids(existing_manifests) if existing_manifests else set()
print(f"already done in {OUT_DIR.name}: {len(already_done)}")

todo = [d for d in docs if d["doc_id"] not in already_done]
if RUN_MODE == "trial":
    with_candidates = [d for d in todo if select_pages(d["pages"])]
    todo = with_candidates[:TRIAL_DOCS]
    print(f"trial selection: first {len(todo)} documents with candidate pages (of {len(with_candidates)})")
else:
    print(f"bulk todo: {len(todo)} documents")
if not todo:
    raise SystemExit("STOP: nothing to do (all documents already extracted in this output folder).")
'''

CELL7_MD = '''## Load the model with vLLM (A100 profile)

Weights download once per fresh runtime (~18-20 GB from Hugging Face). `gpu_memory_utilization=0.92` leaves the rest to vLLM's KV cache; prefix caching reuses the shared prompt head across documents. If the load fails on memory, lower `max_num_seqs` in the LLM call, not the batch of prompts.
'''

A100_LOAD_SRC = '''# --- Install vLLM and load the model -----------------------------------------
import subprocess as _sp
import sys as _sys
_sp.run([_sys.executable, "-m", "pip", "install", "-q", "vllm>=0.8.5"], check=True)

import torch
print("cuda:", torch.cuda.is_available(),
      torch.cuda.get_device_name(0) if torch.cuda.is_available() else "NONE - pick an A100 runtime")

try:
    from huggingface_hub import model_info
    MODEL_VERSION = model_info(MODEL_ID).sha or "main"
except Exception as exc:  # recorded honestly if the hub lookup fails
    MODEL_VERSION = f"unresolved ({exc.__class__.__name__})"
print(f"model: {MODEL_ID} @ {MODEL_VERSION}")

from vllm import LLM, SamplingParams

_cap = torch.cuda.get_device_capability(0) if torch.cuda.is_available() else (0, 0)
_kv_dtype = "float16"  # sm80 (A100): no NVFP4 KV; vLLM 0.35 rejects "fp16"
try:
    llm = LLM(model=MODEL_ID, gpu_memory_utilization=0.92,
              max_model_len=MAX_MODEL_LEN, max_num_seqs=32,
              enable_prefix_caching=True, kv_cache_dtype=_kv_dtype)
except TypeError:
    llm = LLM(model=MODEL_ID, gpu_memory_utilization=0.92,
              max_model_len=MAX_MODEL_LEN, max_num_seqs=32,
              enable_prefix_caching=True)
sampling = SamplingParams(temperature=TEMPERATURE, max_tokens=MAX_TOKENS, seed=17)


def chat_batch(prompts):
    try:
        outs = llm.chat(prompts, sampling, use_tqdm=False,
                        chat_template_kwargs={"enable_thinking": ENABLE_THINKING, "reasoning_effort": REASONING_EFFORT})
    except TypeError:  # older vLLM without chat_template_kwargs; parser strips <think>
        outs = llm.chat(prompts, sampling, use_tqdm=False)
    return [o.outputs[0].text for o in outs]


print(f"prompt fingerprint: {prompt_fp()}")
'''

CELL8_MD_T4 = '''## T4 profile: second reader on the shared T4 (background job)

With `PROFILE = "t4"` the kernel-side A100 load below is skipped. The preflight cell prints the GPU name, capability and free memory and aborts on anything other than a T4/sm75 (or when free memory cannot hold the model); the launch cell further down writes a standalone runner script (the same extraction core) and starts it with `nohup` as a background subprocess, so its cell returns at once and the shared runtime stays usable by the OCR job. The runner loads `Qwen/Qwen3-14B-AWQ` (fallback `Qwen/Qwen3-8B-AWQ` via `T4_MODEL_ID`) with `dtype="half"` (sm75 has no bf16/FP8), a float16 KV cache, and `gpu_memory_utilization` computed from free memory at start (`t4_memory_plan`). The plan CAPS `max_model_len` to what the KV pool funds from that free memory (weights measured: 8B 7.7 GB; 14B measured kernel weights 9.44 GiB + 0.69 GiB residual runtime, 2.0 GiB activation reserve separate) and shrinks the per-request chunk to fit the cap with the completion budget; a free-memory level that cannot fund even the minimum serving config refuses to start. Because one wide-selector prompt (~27k tokens + head + completion) cannot fit a useful KV pool on the T4, the runner chunks the SAME selected pages into plan-sized requests per document and merges replies before the gates; pairing with the Ember read is unchanged. Progress lands in `outputs/ar_extract_t4*/heartbeat.json` plus `run_log.txt`; touch `STOP` in the output folder to halt after the current 40-document chunk; re-running the launch cell resumes (terminal docs skipped). First run: keep `RUN_MODE = "trial"` and set `TRIAL_DOCS = 5` as a smoke test, then 40 for the grade, then bulk with `GRADE_PASS_T4.json` recorded.
'''

CELL8C_CODE = '''# --- T4 GPU preflight (no model load; fails fast before any units) ----------
if PROFILE == "t4":
    import torch
    _name = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "NONE"
    _cap = torch.cuda.get_device_capability(0) if torch.cuda.is_available() else (0, 0)
    _free, _total = torch.cuda.mem_get_info(0) if torch.cuda.is_available() else (0, 0)
    print(f"GPU: {_name} capability sm{_cap[0]}{_cap[1]} free={_free/1e9:.2f} GB total={_total/1e9:.2f} GB")
    _ok, _why = check_t4_gpu(_name, _cap[0], _cap[1])
    print(_why)
    _plan = t4_memory_plan(_total, _free)
    print(f"T4 memory plan: ok={_plan['ok']} util={_plan['gpu_memory_utilization']} "
          f"budget={_plan['budget_bytes']/1e9:.2f} GB kv_est={_plan['kv_est_bytes']/1e9:.2f} GB "
          f"kv_pool_tokens={_plan['kv_pool_tokens']} max_model_len={_plan['max_model_len']} "
          f"max_request_chars={_plan['max_request_chars']} "
          f"model={_plan['model_id']}")
    if not _ok or not _plan["ok"]:
        raise SystemExit(f"STOP (t4 preflight): {_why}; {_plan['reason']}. "
                         "Nothing was loaded and no units were spent on the model.")
else:
    print("profile a100: T4 preflight skipped")
'''

CELL9_MD = '''## Run (resumable, shard every 160 documents)

Each chunk writes `shard_NNNNN.parquet` + `manifest_NNNNN.parquet` into the output folder, so a disconnect loses at most the current chunk. `parse_error`/`model_error` documents are retried next run; terminal outcomes (`ok`, `no_rows`, `no_candidate_pages`) are skipped. The T4 profile instead launches the background runner cell below; this foreground loop is the A100 path.
'''

A100_LOOP_SRC = '''# --- Main loop ---------------------------------------------------------------
import time as _time

RUN_ID = f"vllm-{MODEL_ID.split('/')[-1].lower()}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{RUN_MODE}"


def _next_index(directory):
    idx = [int(p.stem.split("_")[1]) for p in directory.glob("shard_*.parquet")
           if p.stem.split("_")[1].isdigit()]
    return (max(idx) + 1) if idx else 1


shard_index = _next_index(OUT_DIR)
started = _time.time()
total_rows = 0
for start in range(0, len(todo), DOCS_PER_RUN_CHUNK):
    chunk = todo[start:start + DOCS_PER_RUN_CHUNK]
    rows, manifest = extract_documents(
        chunk, chat_batch, extract_run_id=RUN_ID, model_version=MODEL_VERSION,
        batch_size=BATCH_SIZE)
    shard_path, manifest_path = write_shard_pair(rows, manifest, OUT_DIR, shard_index)
    shard_index += 1
    total_rows += len(rows)
    prompt_chars = sum(m["prompt_chars"] for m in manifest)
    completion_chars = sum(m["completion_chars"] for m in manifest)
    elapsed_min = (_time.time() - started) / 60.0
    print(f"[{start + len(chunk)}/{len(todo)} docs, {elapsed_min:.1f} min] "
          f"shard={shard_path.name} rows=+{len(rows)} (total {total_rows}) "
          f"prompt_chars={prompt_chars} completion_chars={completion_chars}; "
          f"est. units so far ~{elapsed_min / 60.0 * 12:.1f} (A100 ~12/hour)")
print(f"DONE mode={RUN_MODE} run_id={RUN_ID} rows={total_rows} out={OUT_DIR}")
'''

RUNNER_MAIN_BODY = r"""
# --- T4 background runner main (appended to the extraction core) -----------
import subprocess as _rsp
import sys as _rsys
import time as _rtime

OUT_DIR = Path(__OUT_DIR__)
GRADE_MARKER = Path(__GRADE_MARKER__)
RUN_MODE = __RUN_MODE__
TRIAL_DOCS = __TRIAL_DOCS__
WORKLIST_PATH = Path(__WORKLIST__)
TEXT_DIRS = [Path(_p) for _p in __TEXT_DIRS__]
if __T4_MODEL__:
    os.environ["AR_EXTRACT_T4_MODEL_ID"] = __T4_MODEL__
_CFG = profile_config("t4")
STOP_PATH = OUT_DIR / "STOP"
HEARTBEAT_PATH = OUT_DIR / "heartbeat.json"


def _hb(**kw):
    print(kw, flush=True)
    return write_heartbeat(HEARTBEAT_PATH, **kw)


import torch
_name = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "NONE"
_cap = torch.cuda.get_device_capability(0) if torch.cuda.is_available() else (0, 0)
_free, _total = torch.cuda.mem_get_info(0) if torch.cuda.is_available() else (0, 0)
print(f"GPU: {_name} capability sm{_cap[0]}{_cap[1]} free={_free/1e9:.2f} GB total={_total/1e9:.2f} GB", flush=True)
_ok, _why = check_t4_gpu(_name, _cap[0], _cap[1])
_plan = t4_memory_plan(_total, _free)
_hb(state="preflight", gpu=_name, capability=f"sm{_cap[0]}{_cap[1]}",
    free_bytes=_free, total_bytes=_total, plan_ok=_plan["ok"],
    gpu_memory_utilization=_plan["gpu_memory_utilization"], model=_CFG["model_id"],
    max_model_len=_plan["max_model_len"], max_request_chars=_plan["max_request_chars"],
    kv_pool_tokens=_plan["kv_pool_tokens"],
    fingerprint=_CFG["fingerprint"])
if not _ok or not _plan["ok"]:
    _hb(state="refused", reason=f"{_why}; {_plan['reason']}")
    raise SystemExit(2)

_rsp.run([_rsys.executable, "-m", "pip", "install", "-q", "vllm>=0.8.5"], check=True)
try:
    from huggingface_hub import model_info
    MODEL_VERSION_T4 = model_info(_CFG["model_id"]).sha or "main"
except Exception as exc:
    MODEL_VERSION_T4 = f"unresolved ({exc.__class__.__name__})"
print(f"model: {_CFG['model_id']} @ {MODEL_VERSION_T4}", flush=True)

from vllm import LLM, SamplingParams

_hb(state="loading_model", model=_CFG["model_id"], model_version=MODEL_VERSION_T4)
llm = LLM(model=_CFG["model_id"], gpu_memory_utilization=_plan["gpu_memory_utilization"],
          max_model_len=_plan["max_model_len"], max_num_seqs=T4_MAX_NUM_SEQS,
          enable_prefix_caching=True, dtype=T4_DTYPE, kv_cache_dtype=T4_KV_CACHE_DTYPE)
sampling = SamplingParams(temperature=TEMPERATURE, max_tokens=T4_MAX_TOKENS, seed=17)


def chat_batch_t4(prompts):
    try:
        outs = llm.chat(prompts, sampling, use_tqdm=False,
                        chat_template_kwargs={"enable_thinking": ENABLE_THINKING, "reasoning_effort": REASONING_EFFORT})
    except TypeError:
        outs = llm.chat(prompts, sampling, use_tqdm=False)
    return [o.outputs[0].text for o in outs]


import pyarrow.parquet as pq

shard_paths = []
for _d in TEXT_DIRS:
    if _d.is_dir():
        _found = sorted(_d.rglob("shard_*.parquet"))
        print(f"{_d}: {len(_found)} text shards", flush=True)
        shard_paths.extend(_found)
if not shard_paths:
    _hb(state="refused", reason="no AR text shards on Drive")
    raise SystemExit(2)

worklist_priority = {}
if WORKLIST_PATH.is_file():
    for _row in pq.read_table(WORKLIST_PATH, columns=["doc_id", "priority"]).to_pylist():
        worklist_priority[str(_row["doc_id"])] = int(_row["priority"])

if RUN_MODE == "bulk":
    _allowed, _reason = check_grade_marker(GRADE_MARKER, fingerprint=_CFG["fingerprint"])
    if not _allowed:
        _hb(state="refused", reason=f"grade gate: {_reason}")
        raise SystemExit(3)
    print(f"grade gate: {_reason}", flush=True)

docs = order_documents(docs_from_shards(shard_paths, worklist_priority))
OUT_DIR.mkdir(parents=True, exist_ok=True)
_existing = sorted(OUT_DIR.glob("manifest_*.parquet"))
_done = done_doc_ids(_existing) if _existing else set()
todo = [d for d in docs if d["doc_id"] not in _done]
if RUN_MODE == "trial":
    todo = [d for d in todo if select_pages(d["pages"])][:TRIAL_DOCS]
print(f"documents with text: {len(docs)}; already done: {len(_done)}; todo: {len(todo)}", flush=True)

RUN_ID = f"vllm-t4-{_CFG['model_id'].split('/')[-1].lower()}-{datetime.now(timezone.utc):%Y%m%dT%H%M%S}-{RUN_MODE}"


def _next_index_t4(directory):
    _idx = [int(p.stem.split("_")[1]) for p in directory.glob("shard_*.parquet")
            if p.stem.split("_")[1].isdigit()]
    return (max(_idx) + 1) if _idx else 1


_started = _rtime.time()
_total_rows = 0
_processed = 0
_shard_index = _next_index_t4(OUT_DIR)
_final_state = "done"
_hb(state="running", docs_processed=0, docs_todo=len(todo), rows=0, run_id=RUN_ID)
for _start in range(0, len(todo), 40):
    if stop_requested(STOP_PATH):
        _final_state = "stopped"
        break
    _chunk = todo[_start:_start + 40]
    _rows, _manifest = extract_documents(
        _chunk, chat_batch_t4, extract_run_id=RUN_ID, model_version=MODEL_VERSION_T4,
        batch_size=4, max_request_chars=_plan["max_request_chars"], reader=T4_READER,
        read_gateway=T4_READ_GATEWAY, read_harness=T4_READ_HARNESS,
        model_name=_CFG["model_name"], fp_override=_CFG["prompt_fp"])
    _sp, _mp = write_shard_pair(_rows, _manifest, OUT_DIR, _shard_index)
    _shard_index += 1
    _total_rows += len(_rows)
    _processed += len(_chunk)
    _hb(state="running", docs_processed=_processed, docs_todo=len(todo),
        rows=_total_rows, shard=_sp.name, run_id=RUN_ID,
        elapsed_s=round(_rtime.time() - _started, 1))
_hb(state=_final_state, docs_processed=_processed, docs_todo=len(todo),
    rows=_total_rows, run_id=RUN_ID, elapsed_s=round(_rtime.time() - _started, 1))
print(f"DONE t4 state={_final_state} run_id={RUN_ID} rows={_total_rows} out={OUT_DIR}", flush=True)
"""


def _runner_main_source() -> str:
    """Wrap the runner body in ``def main():`` + ``__main__`` guard.

    vLLM spawns worker processes by re-importing the entry script; without
    the guard the whole body (torch/vLLM loads, Drive reads) re-executes
    in every spawn and the run dies at bootstrap (driver smoke trial,
    10 Dec 2026). Importing the generated runner must run nothing: only
    placeholder path assignments and the ``_hb`` helper stay top-level.
    """
    head, sep, body = RUNNER_MAIN_BODY.partition("\nimport torch\n")
    assert sep, "RUNNER_MAIN_BODY split point (import torch) not found"
    indented = textwrap.indent(body.rstrip("\n"), "    ")
    return (head + "\n\ndef main():\n    import torch\n" + indented
            + '\n\n\nif __name__ == "__main__":\n    main()\n')


RUNNER_MAIN = _runner_main_source()

CELL10B_CODE = '''# --- Launch the T4 background runner (subprocess; this cell returns) -------
import subprocess as _sp2
import sys as _sys2

if PROFILE != "t4":
    print("profile a100: background T4 runner skipped (foreground loop above)")
else:
    CORE_SOURCE = __CORE_REPR__
    RUNNER_MAIN = __RUNNER_REPR__
    _runner_src = CORE_SOURCE + RUNNER_MAIN
    for _token, _value in (
        ("__OUT_DIR__", repr(str(OUT_DIR))),
        ("__GRADE_MARKER__", repr(str(GRADE_MARKER))),
        ("__RUN_MODE__", repr(RUN_MODE)),
        ("__TRIAL_DOCS__", repr(int(TRIAL_DOCS))),
        ("__WORKLIST__", repr(str(WORKLIST_PATH))),
        ("__TEXT_DIRS__", repr([str(TEXT_DIR), str(OCR_DIR), str(SEED_DIR)])),
        ("__T4_MODEL__", repr(T4_MODEL_ID)),
    ):
        assert _token in _runner_src, _token
        _runner_src = _runner_src.replace(_token, _value)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    _stop = OUT_DIR / "STOP"
    if _stop.is_file():
        _stop.unlink()
        print(f"cleared stale stop file {_stop} (delete it again to stop this run)")
    _runner_path = OUT_DIR.parent / "ar_t4_runner.py"
    _runner_path.write_text(_runner_src, encoding="utf-8")
    _log_path = OUT_DIR / "run_log.txt"
    _cmd = f"nohup {_sys2.executable} -u {_runner_path} > {_log_path} 2>&1 & echo $!"
    _proc = _sp2.run(_cmd, shell=True, capture_output=True, text=True)
    print(f"launched t4 background runner pid={_proc.stdout.strip()} "
          f"script={_runner_path} log={_log_path}")
    print(f"monitor: {OUT_DIR}/heartbeat.json (state/docs_processed/rows) and run_log.txt")
    print(f"stop: create {_stop} (takes effect after the current 40-document chunk); "
          f"resume: fix the cause, delete STOP if present, run this cell again")
'''

CELL11_MD = '''## After a trial: record the grade (non-author only)

1. On the laptop, load the trial shards: `python -m reality_engine.ingestion.ar_extract_vllm --remote gdrive:InfoDiffusion_archive/colab/outputs/ar_extract_trial --out D:/RealityEngine/w4_sources/ar_extract_trial.db` (T4 trial: `--remote gdrive:InfoDiffusion_archive/colab/outputs/ar_extract_t4_trial --out D:/RealityEngine/w4_sources/ar_extract_t4_trial.db`)
2. Build the 60-row grade pack (`python -m reality_engine.ingestion.ar_extract_vllm --grade-pack pack.jsonl --extract-db <trial store> --text-db D:/RealityEngine/w4_sources/ar_2010_2020_text.db --seed 312`) and have a **non-author** grade each row R/P/W/J against the page text and the arithmetic (`docs/grading/number_rubric.md`), e.g. via a read-only T3 delegate. If the pack has under 60 rows or no operating rows, extend the trial (`TRIAL_DOCS = 80`) and rebuild it.
3. At >= 70% R and <= 5% W+J, fill in the three values below, set `WRITE_GRADE_MARKER = True` and run that cell. It writes `GRADE_PASS.json` into `outputs/ar_extract/` and prints the matching laptop `read_gate record` command. On a fail, fix the prompt/model here and in the module, bump `PROMPT_VERSION`, re-run the trial. (T4: the marker is `GRADE_PASS_T4.json` at the T4 fingerprint; no laptop read_gate record - a second reader never gates.)
'''

CELL12_CODE = '''# --- Write GRADE_PASS.json (only after a non-author 60-row grade) ------------
WRITE_GRADE_MARKER = False
GRADER_NAME = ""        # who graded (not the prompt author)
COUNTS_RPWJ = (0, 0, 0, 0)
EVIDENCE = ""           # path/note of the graded pack, e.g. Drive grades file
RECALL_FOUND = 0        # gold facts found on selected pages (RECALL gate, v2)
RECALL_TOTAL = 0        # gold facts listed on selected pages

if WRITE_GRADE_MARKER:
    BULK_DIR.mkdir(parents=True, exist_ok=True)
    T4_BULK_DIR.mkdir(parents=True, exist_ok=True)
    marker = write_grade_marker(
        GRADE_MARKER, COUNTS_RPWJ, reviewer=GRADER_NAME,
        author="ar_extract_vllm prompt author (see git history)",
        evidence=EVIDENCE, recall_found=RECALL_FOUND, recall_total=RECALL_TOTAL,
        fingerprint=fingerprint_for_profile(PROFILE),
        model_name=effective_t4_model_id() if PROFILE == "t4" else MODEL_ID)
    print(json.dumps(marker, indent=1))
    print("laptop record command (a100 profile only; t4 is a second reader and is not recorded):")
    print("python -m reality_engine.v2.read_gate record --doc-type ar_vllm_extract "
          f"--verdict {marker['verdict']} --reviewer {GRADER_NAME} "
          "--author ar_extract_vllm "
          f"--evidence {EVIDENCE} --rows {marker['rows_graded']}")
else:
    print("grade marker writing is off (set WRITE_GRADE_MARKER=True after a passing non-author grade)")
'''

CELL13_CODE = '''# --- Units estimate from what this folder has actually processed -------------
import pyarrow.parquet as _pq

done_docs = 0
p_chars = 0
c_chars = 0
for mf in sorted(OUT_DIR.glob("manifest_*.parquet")):
    for row in _pq.read_table(mf).to_pylist():
        if row["outcome"] in ("ok", "no_rows"):
            done_docs += 1
            p_chars += int(row["prompt_chars"] or 0)
            c_chars += int(row["completion_chars"] or 0)
if done_docs:
    avg_p, avg_c = p_chars / done_docs, c_chars / done_docs
    print(f"processed docs with outcomes: {done_docs}; avg prompt chars {avg_p:.0f}, avg completion chars {avg_c:.0f}")
    if PROFILE == "t4":
        print("T4 estimate (labelled planning estimate; replace rates with this run's measured chars/sec):")
        for label, n in (("per 1,000 reports", 1000),
                         ("strategy universe P0 (790)", 790),
                         ("remaining todo this run", max(0, len(todo) - done_docs))):
            print(label, estimate_t4_units(n, avg_p, avg_c))
    else:
        for label, n in (("per 1,000 reports", 1000),
                         ("strategy universe (790)", 790),
                         ("remaining todo this run", max(0, len(todo) - done_docs))):
            print(label, estimate_units(n, avg_p, avg_c))
        print("Replace the default token rates with this run's measured chars/sec x 4 "
              "before quoting units to Shivam; trial tokens/second = (prompt+completion chars)/4 / elapsed.")
else:
    print("no processed documents in this folder yet")
'''

CELL14_MD = '''## Bringing results back

Laptop: `python -m reality_engine.ingestion.ar_extract_vllm` pulls `outputs/ar_extract/` and builds a NEW dated store `D:/RealityEngine/w4_sources/ar_extract_vllm_2010_2020_<date>.db` (SSD Protocol A, `build_run` row). All rows load as `status=unverified`: they are model reads over BSE PDFs, never filed numbers, until independently checked against filed results/XBRL within 1%. See `docs/COLAB.md` (T-312) for the full runbook.

T4 second-reader shards (`outputs/ar_extract_t4/`, gateway `colab-t4`) load as the second reader beside the Ember main read, e.g. `python -m reality_engine.ingestion.ar_extract_vllm --shards-dir <ember shards> --second-reader-dir <t4 shards>`, writing `atoms` + `review_queue`; neither raw read is overwritten. Trial folder: `outputs/ar_extract_t4_trial/` (`--remote gdrive:InfoDiffusion_archive/colab/outputs/ar_extract_t4_trial` for a trial-only load).
'''


def _cell8_source() -> str:
    block = textwrap.indent(A100_LOAD_SRC.rstrip("\n"), "    ")
    return ("# --- Load the model with vLLM (a100 profile; t4 loads in its background runner) ---\n"
            'MODEL_VERSION = "t4-background-runner"\n'
            'if PROFILE == "t4":\n'
            '    print("profile t4: kernel-side model load skipped; the background runner cell below loads the model")\n'
            "else:\n" + block + "\n")


def _cell10_source() -> str:
    block = textwrap.indent(A100_LOOP_SRC.rstrip("\n"), "    ")
    return ("# --- Main loop (a100 foreground; t4 uses the background runner cell) ---\n"
            'if PROFILE == "t4":\n'
            '    print("profile t4: foreground loop skipped; launch cell is next")\n'
            "else:\n" + block + "\n")


def _cell10b_source(core: str) -> str:
    return (CELL10B_CODE
            .replace("__CORE_REPR__", json.dumps(core))
            .replace("__RUNNER_REPR__", json.dumps(RUNNER_MAIN)))


def _md(text: str) -> dict:
    return {"cell_type": "markdown", "metadata": {},
            "source": text.splitlines(True)}


def _code(text: str) -> dict:
    return {"cell_type": "code", "execution_count": None, "metadata": {},
            "outputs": [], "source": text.splitlines(True)}


METADATA = {
    "accelerator": "GPU",
    "colab": {"provenance": []},
    "kernelspec": {"display_name": "Python 3", "name": "python3"},
    "language_info": {"name": "python"},
}


def build_notebook(core: str | None = None) -> dict:
    if core is None:
        core = core_source()
    cells = [
        _md(CELL0_MD), _code(CELL1_CODE), _md(CELL2_MD), _code(CELL3_CODE),
        _md(CELL4_MD), _code(core), _code(CELL6_CODE), _md(CELL7_MD),
        _code(_cell8_source()), _md(CELL8_MD_T4), _code(CELL8C_CODE),
        _md(CELL9_MD), _code(_cell10_source()), _code(_cell10b_source(core)),
        _md(CELL11_MD), _code(CELL12_CODE), _code(CELL13_CODE), _md(CELL14_MD),
    ]
    return {"cells": cells, "metadata": METADATA, "nbformat": 4, "nbformat_minor": 0}


def serialize(nb: dict) -> bytes:
    """Committed format: indent=1 JSON, CRLF, no trailing newline."""
    return json.dumps(nb, indent=1, ensure_ascii=False).replace("\n", "\r\n").encode("utf-8")


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    unknown = [a for a in args if a != "--check"]
    if unknown:
        print(f"usage: python colab/make_ar_extract_notebook.py [--check]; got {unknown}")
        return 2
    data = serialize(build_notebook())
    if "--check" in args:
        current = NOTEBOOK.read_bytes() if NOTEBOOK.is_file() else b""
        if current != data:
            print(f"STALE: {NOTEBOOK} differs from the generator output; "
                  "run: python colab/make_ar_extract_notebook.py")
            return 1
        print(f"ok: {NOTEBOOK} matches the generator output ({len(data)} bytes)")
        return 0
    NOTEBOOK.write_bytes(data)
    print(f"wrote {NOTEBOOK} ({len(data)} bytes, core {len(core_source())} chars)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())





