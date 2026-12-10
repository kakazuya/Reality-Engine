"""AR extraction (T-313) as a Drive-queue job on an L4, PROFILE=l4.

Runs the T4 second-reader machinery end to end on Colab: same selected
pages and prompt as the Ember main read, chunked requests funded by
``l4_memory_plan`` (a ~7 GiB OCR reserve stays free), loader-format
shards + manifests, ``heartbeat.json`` / ``run_log.txt`` progress, a
``STOP`` file honoured between 40-doc chunks, and resume that skips
terminal docs. Submitted pinned by Claude main, never run from here:

    python -m reality_engine.scripts.colab_jobs \\
        --base InfoDiffusion_archive/colab submit \\
        --script reality_engine/colab/jobs/ar_extract_l4.py@<sha> \\
        --job-id ar-l4-smoke --gpu heavy --pip "vllm>=0.8.5" \\
        --arg --mode --arg trial --arg --docs --arg 5

(``--arg`` is repeatable; there is no trailing ``--`` passthrough in the
queue CLI.) Input text is the Drive shards the notebook uses, found via
the content-aware ``resolve_colab_dir`` below. Provenance: gateway
``colab-l4``, reader ``ar-extract-vllm-l4``, prompt fingerprint
``fingerprint_for_profile("l4")``. Ember stays the main reader; L4 is a
second reader and carries no read_gate entry. Bulk requires the grade
marker ``outputs/ar_extract_l4/GRADE_PASS_L4.json`` at the L4
fingerprint (set ``AR_EXTRACT_L4_SKIP_GRADE_GATE=1`` only deliberately).
"""
import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path


def _bootstrap_repo_root():
    here = Path(__file__).resolve()
    for cand in (here.parents[3], Path.cwd()):
        if (cand / "reality_engine" / "ingestion" / "ar_extract_vllm.py").is_file():
            if str(cand) not in sys.path:
                sys.path.insert(0, str(cand))
            return cand
    return None


REPO_ROOT = _bootstrap_repo_root()

from reality_engine.ingestion import ar_extract_vllm as ext  # noqa: E402

PROFILE = "l4"
DOCS_PER_CHUNK = 40
TRIAL_DEFAULT_DOCS = 5
_COLAB_MARKERS = ("outputs/ar_text", "outputs/ar_ocr", "inputs/ar_text_seed")


def _colab_dir_qualifies(path):
    return any((path / marker).is_dir() for marker in _COLAB_MARKERS)


def _default_colab_candidates():
    candidates = [Path("/content/drive/MyDrive/InfoDiffusion_archive/colab")]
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
    """Mounted ``colab`` folder holding the AR text inputs (same rules as
    the notebook resolver): REALITY_COLAB_DIR, then
    REALITY_COLAB_DRIVE_ROOT, then MyDrive / shortcut-mount candidates.
    A folder qualifies only when it holds an expected input folder, so
    an empty MyDrive decoy never wins. Raises listing every path tried."""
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


def output_dir_for(colab_dir, mode: str) -> Path:
    name = "ar_extract_l4_trial" if mode == "trial" else "ar_extract_l4"
    return Path(colab_dir) / "outputs" / name


def grade_marker_for(colab_dir) -> Path:
    return Path(colab_dir) / "outputs" / "ar_extract_l4" / "GRADE_PASS_L4.json"


def read_doc_ids(path) -> list[str]:
    """One doc_id per line; blank lines and ``#`` comments are skipped."""
    ids = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        text = line.strip()
        if text and not text.startswith("#"):
            ids.append(text)
    return ids


def select_todo(docs, done_ids, *, mode="trial", limit=None, reverse=False,
                only_ids=None, has_candidates=None):
    """Priority order with done docs dropped, then mode slicing.

    Default order is ``order_documents`` (P0 first). ``only_ids`` keeps
    just those docs (order preserved); ``reverse`` flips the list so a
    slice disjoint from a front-reading partner is possible. Trial mode
    keeps only docs with candidate pages (``has_candidates``; default:
    the module selector) and caps at ``limit`` (default
    ``TRIAL_DEFAULT_DOCS``); bulk caps only when ``limit`` is given."""
    ordered = ext.order_documents(list(docs))
    if only_ids is not None:
        keep = {str(i) for i in only_ids}
        ordered = [d for d in ordered if str(d.get("doc_id")) in keep]
    if reverse:
        ordered = list(reversed(ordered))
    done = {str(i) for i in (done_ids or set())}
    todo = [d for d in ordered if str(d.get("doc_id")) not in done]
    if mode == "trial":
        if has_candidates is None:
            def has_candidates(doc):
                pages = {int(k): str(v) for k, v in (doc.get("pages") or {}).items()}
                return bool(ext.select_pages(pages))
        todo = [d for d in todo if has_candidates(d)]
        todo = todo[:limit if limit else TRIAL_DEFAULT_DOCS]
    elif limit:
        todo = todo[:limit]
    return todo


def build_parser():
    parser = argparse.ArgumentParser(
        prog="ar_extract_l4",
        description="T-313 AR extraction queue job on Colab L4 (second reader).")
    parser.add_argument("--mode", choices=("trial", "bulk"), default="trial")
    parser.add_argument("--docs", type=int, default=None,
                        help="cap on todo docs (trial default 5; bulk default all)")
    parser.add_argument("--order", choices=("priority", "reverse"),
                        default="priority",
                        help="priority = P0 first (default); reverse = back of queue first")
    parser.add_argument("--reverse", action="store_true",
                        help="alias for --order reverse (disjoint slice from a front reader)")
    parser.add_argument("--doc-ids", default=None,
                        help="file with one doc_id per line; only those docs run")
    parser.add_argument("--colab-dir", default=None,
                        help="shared colab folder (default: resolve_colab_dir())")
    return parser


def parse_args(argv=None):
    args = build_parser().parse_args(argv)
    if args.reverse:
        args.order = "reverse"
    return args


def _next_shard_index(out_dir: Path) -> int:
    idx = [int(p.stem.split("_")[1]) for p in out_dir.glob("shard_*.parquet")
           if p.stem.split("_")[1].isdigit()]
    return (max(idx) + 1) if idx else 1


def main(argv=None) -> int:
    args = parse_args(argv)
    colab_dir = Path(args.colab_dir) if args.colab_dir else resolve_colab_dir()
    out_dir = output_dir_for(colab_dir, args.mode)
    out_dir.mkdir(parents=True, exist_ok=True)
    heartbeat_path = out_dir / "heartbeat.json"
    stop_path = out_dir / "STOP"
    log_path = out_dir / "run_log.txt"
    cfg = ext.profile_config(PROFILE)

    def log(message):
        print(message, flush=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{message}\n")

    def heartbeat(**kw):
        return ext.write_heartbeat(heartbeat_path, **kw)

    log(f"ar_extract_l4 mode={args.mode} docs={args.docs} order={args.order} "
        f"colab_dir={colab_dir} out={out_dir}")
    heartbeat(state="starting", mode=args.mode, profile=PROFILE,
              model=cfg["model_id"], fingerprint=cfg["fingerprint"])

    import pyarrow.parquet as pq

    text_dirs = [colab_dir / "outputs" / "ar_text",
                 colab_dir / "outputs" / "ar_ocr",
                 colab_dir / "inputs" / "ar_text_seed"]
    shard_paths = []
    for directory in text_dirs:
        if directory.is_dir():
            found = sorted(directory.rglob("shard_*.parquet"))
            log(f"{directory}: {len(found)} text shards")
            shard_paths.extend(found)
    if not shard_paths:
        heartbeat(state="refused", reason="no AR text shards on Drive")
        log("refused: no AR text shards on Drive")
        return 2

    worklist_priority = {}
    worklist_path = colab_dir / "inputs" / "ar_2010_2020_worklist.parquet"
    if worklist_path.is_file():
        for row in pq.read_table(worklist_path, columns=["doc_id", "priority"]).to_pylist():
            worklist_priority[str(row["doc_id"])] = int(row["priority"])

    if args.mode == "bulk" and not os.environ.get("AR_EXTRACT_L4_SKIP_GRADE_GATE"):
        allowed, reason = ext.check_grade_marker(
            grade_marker_for(colab_dir), fingerprint=cfg["fingerprint"])
        if not allowed:
            heartbeat(state="refused", reason=f"grade gate: {reason}")
            log(f"refused (grade gate): {reason}")
            return 3
        log(f"grade gate: {reason}")

    docs = ext.docs_from_shards(shard_paths, worklist_priority)
    existing = sorted(out_dir.glob("manifest_*.parquet"))
    done_ids = ext.done_doc_ids(existing) if existing else set()
    only_ids = read_doc_ids(args.doc_ids) if args.doc_ids else None
    todo = select_todo(docs, done_ids, mode=args.mode, limit=args.docs,
                       reverse=(args.order == "reverse"), only_ids=only_ids)
    log(f"documents with text: {len(docs)}; already done: {len(done_ids)}; todo: {len(todo)}")
    if not todo:
        heartbeat(state="done", docs_processed=0, docs_todo=0, rows=0)
        log("nothing to do (all selected documents already extracted here)")
        return 0

    import torch

    gpu_name = torch.cuda.get_device_name(0) if torch.cuda.is_available() else "NONE"
    capability = torch.cuda.get_device_capability(0) if torch.cuda.is_available() else (0, 0)
    free_bytes, total_bytes = (torch.cuda.mem_get_info(0)
                               if torch.cuda.is_available() else (0, 0))
    log(f"GPU: {gpu_name} capability sm{capability[0]}{capability[1]} "
        f"free={free_bytes / 1e9:.2f} GB total={total_bytes / 1e9:.2f} GB")
    gpu_ok, gpu_why = ext.check_l4_gpu(gpu_name, capability[0], capability[1])
    plan = ext.l4_memory_plan(total_bytes, free_bytes)
    heartbeat(state="preflight", gpu=gpu_name,
              capability=f"sm{capability[0]}{capability[1]}",
              free_bytes=free_bytes, total_bytes=total_bytes, plan_ok=plan["ok"],
              gpu_memory_utilization=plan["gpu_memory_utilization"],
              model=cfg["model_id"], max_model_len=plan["max_model_len"],
              max_request_chars=plan["max_request_chars"],
              kv_pool_tokens=plan["kv_pool_tokens"], fingerprint=cfg["fingerprint"])
    if not gpu_ok or not plan["ok"]:
        heartbeat(state="refused", reason=f"{gpu_why}; {plan['reason']}")
        log(f"refused (preflight): {gpu_why}; {plan['reason']}")
        return 2
    log(f"memory plan ok: util={plan['gpu_memory_utilization']} "
        f"max_model_len={plan['max_model_len']} chunk={plan['max_request_chars']} "
        f"kv_pool_tokens={plan['kv_pool_tokens']}")

    try:
        from huggingface_hub import model_info
        model_version = model_info(cfg["model_id"]).sha or "main"
    except Exception as exc:  # noqa: BLE001 - provenance falls back honestly
        model_version = f"unresolved ({exc.__class__.__name__})"
    log(f"model: {cfg['model_id']} @ {model_version}")

    from vllm import LLM, SamplingParams

    heartbeat(state="loading_model", model=cfg["model_id"], model_version=model_version)
    llm = LLM(model=cfg["model_id"], gpu_memory_utilization=plan["gpu_memory_utilization"],
              max_model_len=plan["max_model_len"], max_num_seqs=ext.L4_MAX_NUM_SEQS,
              enable_prefix_caching=True, dtype=ext.L4_DTYPE,
              kv_cache_dtype=ext.L4_KV_CACHE_DTYPE)
    sampling = SamplingParams(temperature=ext.TEMPERATURE,
                              max_tokens=ext.L4_MAX_TOKENS, seed=17)

    def chat_batch(prompts):
        try:
            outs = llm.chat(prompts, sampling, use_tqdm=False,
                            chat_template_kwargs={
                                "enable_thinking": ext.ENABLE_THINKING,
                                "reasoning_effort": ext.REASONING_EFFORT})
        except TypeError:
            outs = llm.chat(prompts, sampling, use_tqdm=False)
        return [o.outputs[0].text for o in outs]

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    run_id = f"vllm-l4-{cfg['model_id'].split('/')[-1].lower()}-{stamp}-{args.mode}"
    started = time.monotonic()
    total_rows = 0
    processed = 0
    shard_index = _next_shard_index(out_dir)
    final_state = "done"
    heartbeat(state="running", docs_processed=0, docs_todo=len(todo), rows=0,
              run_id=run_id)
    for start in range(0, len(todo), DOCS_PER_CHUNK):
        if ext.stop_requested(stop_path):
            final_state = "stopped"
            break
        chunk = todo[start:start + DOCS_PER_CHUNK]
        rows, manifest = ext.extract_documents(
            chunk, chat_batch, extract_run_id=run_id, model_version=model_version,
            batch_size=4, max_request_chars=plan["max_request_chars"],
            reader=cfg["reader"], read_gateway=cfg["read_gateway"],
            read_harness=cfg["read_harness"], model_name=cfg["model_name"],
            fp_override=cfg["prompt_fp"])
        shard_path, _manifest_path = ext.write_shard_pair(
            rows, manifest, out_dir, shard_index)
        shard_index += 1
        total_rows += len(rows)
        processed += len(chunk)
        heartbeat(state="running", docs_processed=processed, docs_todo=len(todo),
                  rows=total_rows, shard=shard_path.name, run_id=run_id,
                  elapsed_s=round(time.monotonic() - started, 1))
        log(f"chunk done: processed={processed}/{len(todo)} rows={total_rows} "
            f"shard={shard_path.name}")
    heartbeat(state=final_state, docs_processed=processed, docs_todo=len(todo),
              rows=total_rows, run_id=run_id,
              elapsed_s=round(time.monotonic() - started, 1))
    log(f"DONE l4 state={final_state} run_id={run_id} rows={total_rows} out={out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
