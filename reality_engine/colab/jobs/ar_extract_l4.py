"""AR extraction (T-313) as a Drive-queue job on an L4: two second
readers behind ``--model`` (default unchanged).

``--model qwen14b`` (profile ``l4``): Qwen3-14B-AWQ under vLLM, chunked
requests funded by ``l4_memory_plan`` (a ~7 GiB OCR reserve stays free).
``--model bonsai`` (profile ``bonsai``): Ternary Bonsai 2.5 27B Q2_0
GGUF under stock llama-server (pinned tag in ``ar_extract_vllm``),
funded by ``bonsai_memory_plan`` slot/KV arithmetic with the same OCR
reserve. Both models default to structured JSON output against the
atom schema (``atom_json_schema``: vLLM ``structured_outputs`` on
newer installs, ``guided_json`` on older; llama.cpp json_schema
response_format; ``--no-structured-output`` turns it off) and replies
are salvage-parsed per chunk/atom in ``ar_extract_vllm`` with
per-chunk token/finish logging into the manifest (parse fix; see
``extract_documents``). The job ensures the llama.cpp binary (one
GitHub-API-listed
prebuilt release asset, else a timed CUDA cmake build at bounded
``-j4``: llama-server target only, UI provisioning off - every
declared UI option pinned OFF (``LLAMA_BUILD_UI`` and
``LLAMA_USE_PREBUILT_UI`` at b11556) and any stale build-dir UI
dist cleared, so no network UI fetch can fail the build - sm89,
full log to ``build_log.txt`` beside the heartbeat; binary + libs
cached on Drive under outputs/tools/ and version-checked before
reuse) and
the GGUF (name/size/sha256 logged),
health-checks the server before sending work, calls its
OpenAI-compatible endpoint, and kills it on exit/STOP/SIGTERM.

Both run the T4 second-reader machinery end to end on Colab: same
selected pages and prompt as the Ember main read, chunked requests,
loader-format shards + manifests under a per-model output folder
(``outputs/ar_extract_l4_trial/<model>/`` trial,
``outputs/ar_extract_l4/<model>/`` bulk, so the two smoke runs never
mix), ``heartbeat.json`` / ``run_log.txt`` progress, a ``STOP`` file
honoured between 40-doc chunks, and resume that skips terminal docs.
Scoped runs (``--doc-ids``) consult a doc_id -> shard index in
``outputs/`` (built once from doc_id columns, reused until a shard's
mtime/size changes) and open only matching shards; requested docs
with no shard are logged and carried in the heartbeat as
``missing_doc_ids``. Submitted pinned by Claude main, never run from here (live queue base
is ``InfoDiffusion_archive/colab/q``; ``--arg`` is repeatable, there is
no trailing ``--`` passthrough):

    python -m reality_engine.scripts.colab_jobs \\
        --base InfoDiffusion_archive/colab/q submit \\
        --script reality_engine/colab/jobs/ar_extract_l4.py@<sha> \\
        --job-id ar-l4-smoke-qwen14b --gpu heavy --pip "vllm>=0.8.5" \\
        --arg --model --arg qwen14b --arg --mode --arg trial \\
        --arg --doc-ids --arg reality_engine/colab/jobs/ar_l4_smoke_docs.txt
    python -m reality_engine.scripts.colab_jobs \\
        --base InfoDiffusion_archive/colab/q submit \\
        --script reality_engine/colab/jobs/ar_extract_l4.py@<sha> \\
        --job-id ar-l4-smoke-bonsai --gpu heavy \\
        --arg --model --arg bonsai --arg --mode --arg trial \\
        --arg --doc-ids --arg reality_engine/colab/jobs/ar_l4_smoke_docs.txt

Input text is the Drive shards the notebook uses, found via the
content-aware ``resolve_colab_dir`` below. Provenance qwen14b: gateway
``colab-l4``, reader ``ar-extract-vllm-l4``, fingerprint
``fingerprint_for_profile("l4")``; bonsai: model
``prism-ml/Ternary-Bonsai-27B-gguf:Q2_0``, gateway ``llama.cpp``,
harness carries the pinned llama.cpp tag, quant ``Q2_0``, own
fingerprint. Ember stays the main reader; L4 models are second readers
and carry no read_gate entry. Bulk requires the per-model grade marker
``outputs/ar_extract_l4/<model>/GRADE_PASS_L4.json`` at that model's
fingerprint (set ``AR_EXTRACT_L4_SKIP_GRADE_GATE=1`` only deliberately).
"""
import argparse
import atexit
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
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

PROFILE = "l4"  # qwen14b's profile; --model bonsai selects profile "bonsai"
MODEL_PROFILES = {"qwen14b": "l4", "bonsai": "bonsai"}
DOCS_PER_CHUNK = 40
TRIAL_DEFAULT_DOCS = 5
DEFAULT_BUILD_JOBS = 4  # bounded cmake parallelism: unbounded -j OOM-killed nvcc beside the OCR workers
_COLAB_MARKERS = ("outputs/ar_text", "outputs/ar_ocr", "inputs/ar_text_seed")


def profile_for_model(model: str) -> str:
    """Profile serving a ``--model`` choice (argparse choices guard the
    CLI; this helper is the tested mapping)."""
    try:
        return MODEL_PROFILES[model]
    except KeyError:
        raise ValueError(
            f"unknown model {model!r}; choices: {sorted(MODEL_PROFILES)}") from None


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


def output_dir_for(colab_dir, mode: str, model: str = "qwen14b") -> Path:
    """Per-model output folder, so the qwen14b and bonsai smoke runs
    never mix shards/manifests/heartbeats."""
    name = "ar_extract_l4_trial" if mode == "trial" else "ar_extract_l4"
    return Path(colab_dir) / "outputs" / name / model


def grade_marker_for(colab_dir, model: str = "qwen14b") -> Path:
    return (Path(colab_dir) / "outputs" / "ar_extract_l4" / model
            / "GRADE_PASS_L4.json")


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
    parser.add_argument("--model", choices=("qwen14b", "bonsai"),
                        default="qwen14b",
                        help="second reader to serve (default qwen14b = vLLM "
                             "Qwen3-14B-AWQ, profile l4; bonsai = Ternary "
                             "Bonsai 2.5 27B Q2_0 via stock llama-server)")
    parser.add_argument("--mode", choices=("trial", "bulk"), default="trial")
    parser.add_argument("--docs", type=int, default=None,
                        help="cap on todo docs (trial default 5; bulk default all)")
    parser.add_argument("--max-model-len", type=int, default=None,
                        help="cap vLLM max_model_len at N tokens (qwen14b "
                             "only; never raises above what the funded "
                             "plan supports, chunk chars follow)")
    parser.add_argument("--order", choices=("priority", "reverse"),
                        default="priority",
                        help="priority = P0 first (default); reverse = back of queue first")
    parser.add_argument("--reverse", action="store_true",
                        help="alias for --order reverse (disjoint slice from a front reader)")
    parser.add_argument("--doc-ids", default=None,
                        help="file with one doc_id per line; only those docs run")
    parser.add_argument("--colab-dir", default=None,
                        help="shared colab folder (default: resolve_colab_dir())")
    parser.add_argument("--build-jobs", type=int, default=DEFAULT_BUILD_JOBS,
                        help="cmake parallel jobs for the llama.cpp source "
                             "build (bonsai only; default 4 - unbounded -j "
                             "OOM-kills nvcc beside the OCR workers)")
    parser.add_argument("--no-structured-output", action="store_true",
                        help="disable structured JSON output against the "
                             "atom schema (default on: qwen14b vLLM "
                             "structured_outputs/guided_json, bonsai "
                             "llama.cpp json_schema response_format); "
                             "salvage parsing still applies")
    return parser


def parse_args(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.reverse:
        args.order = "reverse"
    if args.max_model_len is not None and args.max_model_len < 1:
        parser.error("--max-model-len must be a positive int")
    if args.build_jobs < 1:
        parser.error("--build-jobs must be a positive int")
    return args


# --- bonsai runtime: llama.cpp + GGUF ensure, server lifecycle, HTTP chat ---
# IO only (network/subprocess/processes); the pure slot/context math and
# server argv live in ar_extract_vllm (bonsai_memory_plan /
# bonsai_server_command) so the laptop tests cover them without a GPU.

_LLAMA_REPO_URL = "https://github.com/ggml-org/llama.cpp"
_LLAMA_RELEASE_API_URL = ("https://api.github.com/repos/ggml-org/llama.cpp"
                          "/releases/tags/{tag}")
_BUILD_ERROR_RE = re.compile(r"error|killed|fatal", re.IGNORECASE)


def _run_logged(cmd, log, *, timeout_s=3600):
    started = time.monotonic()
    proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                          stderr=subprocess.STDOUT, text=True,
                          timeout=timeout_s)
    for line in (proc.stdout or "").splitlines()[-40:]:
        log(f"  {line}")
    if proc.returncode != 0:
        raise RuntimeError(
            f"command failed rc={proc.returncode}: {' '.join(str(c) for c in cmd[:3])}...")
    return time.monotonic() - started


def extract_error_lines(text, limit=20) -> list[str]:
    """First ``limit`` lines matching error|killed|fatal
    (case-insensitive), in order - the lines that explain a build
    failure whose tail (kept in the job log) shows none."""
    out: list[str] = []
    for line in str(text or "").splitlines():
        if _BUILD_ERROR_RE.search(line):
            out.append(line.strip())
            if len(out) >= max(int(limit), 0):
                break
    return out


def _append_build_log(log_path, text, log) -> None:
    """Best-effort append to the full build log (Drive write failures
    are logged, never fatal to the build)."""
    try:
        path = Path(log_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(text)
    except OSError as exc:
        log(f"build log write skipped ({log_path}): {exc}")


def _run_logged_to_file(cmd, log, log_path, *, timeout_s=3600):
    """Run a cmake command, appending its FULL output to log_path
    (the job log keeps only the tail, which hid the b11556 build
    failure). On failure the first 20 error/killed/fatal lines go
    to the job log and into the raised message (hence the
    heartbeat reason in main)."""
    started = time.monotonic()
    header = f"$ {' '.join(str(c) for c in cmd)}\n"
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True,
                              timeout=timeout_s)
        output, rc = proc.stdout or "", proc.returncode
    except subprocess.TimeoutExpired as exc:
        raw = exc.output or ""
        output = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        _append_build_log(log_path,
                          header + output + f"\n[timeout after {timeout_s}s]\n",
                          log)
        raise RuntimeError(
            f"command timed out after {timeout_s}s: "
            f"{' '.join(str(c) for c in cmd[:3])}...") from exc
    _append_build_log(log_path,
                      header + output + ("" if output.endswith("\n") else "\n"),
                      log)
    for line in output.splitlines()[-40:]:
        log(f"  {line}")
    if rc != 0:
        errs = extract_error_lines(output)
        for line in errs:
            log(f"  build error: {line}")
        detail = ("\n" + "\n".join(errs)) if errs else ""
        raise RuntimeError(
            f"command failed rc={rc}: {' '.join(str(c) for c in cmd[:3])}...{detail}")
    return time.monotonic() - started


def _free_ram_bytes() -> int | None:
    try:
        for line in Path("/proc/meminfo").read_text(encoding="utf-8").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) * 1024
    except Exception:  # noqa: BLE001 - report is best-effort
        pass
    return None


def _free_vram_bytes() -> int | None:
    try:
        import torch
        if torch.cuda.is_available():
            return int(torch.cuda.mem_get_info(0)[0])
    except Exception:  # noqa: BLE001 - report is best-effort
        pass
    return None


def _format_free_memory(ram_bytes, vram_bytes) -> str:
    ram = (f"{ram_bytes / 1e9:.2f} GB" if ram_bytes is not None
           else "unavailable")
    vram = (f"{vram_bytes / 1e9:.2f} GB" if vram_bytes is not None
            else "unavailable")
    return f"free RAM: {ram}; free VRAM: {vram}"


def _free_memory_report() -> str:
    return _format_free_memory(_free_ram_bytes(), _free_vram_bytes())


def _fetch_release_assets(tag, log) -> list:
    """GitHub API asset listing for one release tag (the only
    prebuilt lookup; guessed zip names 404 at b11556)."""
    url = _LLAMA_RELEASE_API_URL.format(tag=tag)
    req = urllib.request.Request(
        url, headers={"User-Agent": "reality-engine-t313",
                      "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        data = json.loads(resp.read().decode("utf-8", "replace"))
    assets = (data.get("assets") if isinstance(data, dict) else None) or []
    log(f"release {tag} assets listed: {len(assets)}")
    return assets


def _select_prebuilt_asset(assets, tag):
    """The one usable prebuilt asset from a release listing: an
    ubuntu x64 zip, CUDA preferred (cuda12 > cuda > plain). Returns
    (name, url), or None when the listing has no such asset."""
    ranked = []
    for asset in assets or []:
        if not isinstance(asset, dict):
            continue
        name = str(asset.get("name") or "")
        low = name.lower()
        if not low.endswith(".zip") or "ubuntu" not in low:
            continue
        cuda_rank = 0 if "cuda12" in low else (1 if "cuda" in low else 2)
        x64_rank = 0 if "x64" in low else 1
        url = str(asset.get("browser_download_url")
                  or f"{_LLAMA_REPO_URL}/releases/download/{tag}/{name}")
        ranked.append(((cuda_rank, x64_rank, low), name, url))
    if not ranked:
        return None
    ranked.sort(key=lambda item: item[0])
    _rank, name, url = ranked[0]
    return name, url


def _download(url, dest: Path, log) -> float:
    started = time.monotonic()
    log(f"downloading {url} -> {dest}")
    req = urllib.request.Request(url, headers={"User-Agent": "reality-engine-t313"})
    with urllib.request.urlopen(req, timeout=600) as resp, \
            open(dest, "wb") as fh:
        while True:
            chunk = resp.read(1024 * 1024)
            if not chunk:
                break
            fh.write(chunk)
    seconds = time.monotonic() - started
    log(f"downloaded {dest.name} {dest.stat().st_size / 1e6:.1f} MB "
        f"in {seconds:.1f}s")
    return seconds


def _llama_cache_dir() -> Path:
    base = Path("/content") if Path("/content").is_dir() else Path.cwd()
    return base / "llama.cpp" / ext.BONSAI_LLAMA_CPP_TAG


_UI_OPTION_CANDIDATES = ("LLAMA_BUILD_UI", "LLAMA_BUILD_WEBUI",
                         "LLAMA_UI", "BUILD_WEBUI",
                         "LLAMA_USE_PREBUILT_UI",
                         "LLAMA_USE_PREBUILT_WEBUI")


def detect_ui_off_options(src) -> tuple:
    """Every declared UI-provisioning CMake option this llama.cpp
    tag honours, in pin-off order. At b11556 the top-level
    CMakeLists declares both ``LLAMA_BUILD_UI`` (npm build, default
    OFF) and ``LLAMA_USE_PREBUILT_UI`` (HF-bucket download, default
    ON), and llama-server-impl hard-depends on llama-ui-assets
    either way - so BOTH must be pinned OFF or the build still
    tries the network fetch (bonsai-3 died in ui-assets asset
    validation after the b1 fetch failed). Detection keeps the
    build correct if names differ or an option is removed."""
    src = Path(src)
    texts = []
    for rel in ("CMakeLists.txt", "src/CMakeLists.txt",
                "tools/CMakeLists.txt", "tools/server/CMakeLists.txt"):
        cand = src / rel
        if cand.is_file():
            texts.append(cand.read_text(encoding="utf-8", errors="replace"))
    blob = "\n".join(texts)
    found = []
    for name in _UI_OPTION_CANDIDATES:
        if re.search(rf"option\(\s*{name}\b", blob):
            found.append(name)
    return tuple(found)


def detect_ui_off_option(src) -> str | None:
    """First declared UI-off option (single-name getter)."""
    options = detect_ui_off_options(src)
    return options[0] if options else None


def bonsai_cmake_commands(src, build, ui_option, jobs=DEFAULT_BUILD_JOBS):
    """Configure + server-only build commands (pure): CUDA on, sm89
    only, every UI-provisioning option pinned OFF (``ui_option`` is
    a name, an iterable of names, or None), and
    ``--target llama-server`` so unrelated targets never build.
    Parallelism is bounded (``-j<jobs>``, default 4): unbounded -j
    OOM-killed nvcc on the shared box beside 4 OCR workers.
    RPATH-$ORIGIN lets the copied binary+libs run from the Drive
    cache. With UI provisioning off the ui-assets script embeds an
    empty asset table (no index.html) - the supported no-UI server;
    this job only calls the HTTP API, never the browser UI."""
    if int(jobs) < 1:
        raise ValueError("build jobs must be a positive int")
    if ui_option is None:
        ui_options = ()
    elif isinstance(ui_option, str):
        ui_options = (ui_option,)
    else:
        ui_options = tuple(ui_option)
    configure = ["cmake", "-S", str(src), "-B", str(build),
                 "-DCMAKE_BUILD_TYPE=Release", "-DGGML_CUDA=ON",
                 "-DCMAKE_CUDA_ARCHITECTURES=89",
                 "-DCMAKE_BUILD_RPATH_USE_ORIGIN=ON"]
    for name in dict.fromkeys(ui_options):
        configure.append(f"-D{name}=OFF")
    build_cmd = ["cmake", "--build", str(build),
                 "--target", "llama-server", f"-j{int(jobs)}"]
    return [configure, build_cmd]


def clean_stale_ui_dist(build, log):
    """Remove a previous build's UI dist tree
    (``<build>/tools/ui/dist``) before configure. With both UI
    switches OFF the ui-assets script falls back to embedding
    whatever dist exists; a partial tree left by a failed HF fetch
    then fails asset validation (the bonsai-3 FATAL_ERROR) instead
    of building the supported empty-UI server. Best-effort:
    returns the removed path, or None when absent/unremovable."""
    dist = Path(build) / "tools" / "ui" / "dist"
    if not dist.exists():
        return None
    try:
        shutil.rmtree(dist)
    except OSError as exc:
        log(f"stale UI dist {dist} not removable "
            f"({exc.__class__.__name__}: {exc}); configure continues")
        return None
    log(f"cleared stale UI dist {dist} "
        "(empty embedded UI; server API only)")
    return dist


def llama_tools_cache_dir(colab_dir) -> Path:
    """Drive cache for the built llama-server (+ shared libs), shared
    by every later run/model so the ~10 min build happens once."""
    return (Path(colab_dir) / "outputs" / "tools"
            / f"llama-server-{ext.BONSAI_LLAMA_CPP_TAG}-cuda-sm89")


def _run_capture(cmd, timeout_s=30):
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True,
                              timeout=timeout_s)
        return proc.returncode, proc.stdout or ""
    except Exception as exc:  # noqa: BLE001 - untrusted binary
        return -1, f"{exc.__class__.__name__}: {exc}"


def _binary_ok(binary, tag, runner) -> bool:
    """Trust gate: the binary runs ``--version`` rc 0 and reports the
    pinned tag (a stale/wrong-arch copy is rejected, never trusted)."""
    try:
        rc, out = runner([str(binary), "--version"])
    except Exception:  # noqa: BLE001
        return False
    return rc == 0 and tag in (out or "")


def _copy_server_artifacts(src_dir: Path, dest_dir: Path, log) -> Path | None:
    """Copy llama-server + sibling *.so* into dest_dir; returns the
    dest binary path when copied, else None (best-effort caching)."""
    src_bin = Path(src_dir) / "llama-server"
    if not src_bin.is_file():
        return None
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    for art in sorted(Path(src_dir).glob("*.so*")) + [src_bin]:
        try:
            shutil.copy2(art, dest_dir / art.name)
        except OSError as exc:
            log(f"artifacts copy skipped {art.name}: {exc}")
    dest_bin = dest_dir / "llama-server"
    try:
        dest_bin.chmod(0o755)
    except OSError:
        pass
    return dest_bin if dest_bin.is_file() else None


def ensure_llama_server(log, colab_dir=None, *, _runner=None,
                        build_jobs=DEFAULT_BUILD_JOBS, build_log_path=None,
                        _prebuilt_fetcher=None) -> Path:
    """Stock llama-server binary for the pinned tag, version-trusted
    before use: PATH, Drive cache (outputs/tools/...), local cache,
    the one GitHub-API-listed prebuilt asset (ubuntu CUDA zip when
    the listing has one), else a timed server-only cmake CUDA build
    (UI provisioning off - every declared UI option pinned OFF and
    any stale build-dir UI dist cleared - sm89, ``-j<build_jobs>``)
    whose full configure+build
    output lands in build_log_path (default the trial bonsai
    ``build_log.txt`` under the colab dir) and whose binary+libs are
    cached on Drive for later runs. Build/download time is always
    logged; a failed build reports free RAM/VRAM at failure."""
    if int(build_jobs) < 1:
        raise ValueError("build jobs must be a positive int")
    runner = _runner or _run_capture
    tag = ext.BONSAI_LLAMA_CPP_TAG

    def trusted(binary, label):
        ok = _binary_ok(binary, tag, runner)
        log(f"llama-server {label}: {binary} -> "
            f"{'ok' if ok else 'rejected (version check)'}")
        return ok

    found = shutil.which("llama-server")
    if found and trusted(Path(found), "on PATH"):
        return Path(found)
    if colab_dir is not None:
        cached = llama_tools_cache_dir(colab_dir) / "llama-server"
        if cached.is_file() and trusted(cached, "Drive cache"):
            return cached
    cache = _llama_cache_dir()
    local = cache / "llama-server"
    if local.is_file() and trusted(local, "local cache"):
        return local
    cache.mkdir(parents=True, exist_ok=True)
    fetcher = _prebuilt_fetcher or _fetch_release_assets
    try:
        assets = fetcher(tag, log) or []
    except Exception as exc:  # noqa: BLE001 - source build is the fallback
        log(f"release asset listing unavailable "
            f"({exc.__class__.__name__}: {exc}); falling back to source build")
        assets = []
    chosen = _select_prebuilt_asset(assets, tag)
    if chosen is None:
        log(f"no usable ubuntu zip asset in the {tag} release listing; "
            "falling back to source build")
    else:
        asset, url = chosen
        try:
            seconds = _download(url, cache / asset, log)
            with zipfile.ZipFile(cache / asset) as zf:
                zf.extractall(cache / "prebuilt")
            hits = sorted(p for p in (cache / "prebuilt").rglob("llama-server")
                          if p.is_file())
            if not hits:
                raise RuntimeError(f"no llama-server inside {asset}")
            binary = hits[0]
            binary.chmod(0o755)
            if not trusted(binary, f"prebuilt {asset}"):
                log(f"prebuilt {asset} failed version check; "
                    "falling back to source build")
            else:
                log(f"llama-server from prebuilt {asset} in {seconds:.1f}s: {binary}")
                _copy_server_artifacts(binary.parent, cache, log)
                return binary
        except Exception as exc:  # noqa: BLE001 - source build is the fallback
            log(f"prebuilt {asset} unavailable "
                f"({exc.__class__.__name__}: {exc}); falling back to source build")
    src, build = cache / "src", cache / "build"
    if not (src / "CMakeLists.txt").is_file():
        _run_logged(["git", "clone", "--depth", "1", "--branch", tag,
                     "--single-branch", _LLAMA_REPO_URL, str(src)], log)
    ui_options = detect_ui_off_options(src)
    if build_log_path is None:
        build_log_path = (Path(colab_dir) / "outputs" / "ar_extract_l4_trial"
                          / "bonsai" / "build_log.txt"
                          if colab_dir is not None
                          else cache / "build_log.txt")
    build_log_path = Path(build_log_path)
    try:
        build_log_path.parent.mkdir(parents=True, exist_ok=True)
        build_log_path.write_text("", encoding="utf-8")
    except OSError as exc:
        log(f"build log {build_log_path} not writable "
            f"({exc.__class__.__name__}: {exc}); build output still logged")
    clean_stale_ui_dist(build, log)
    log(f"building stock llama.cpp {tag} CUDA sm89, server target only, "
        f"-j{int(build_jobs)}; UI options pinned OFF: "
        f"{', '.join(ui_options) if ui_options else 'none declared'}; "
        f"full cmake log: {build_log_path}...")
    started = time.monotonic()
    try:
        for cmd in bonsai_cmake_commands(src, build, ui_options,
                                         jobs=build_jobs):
            _run_logged_to_file(cmd, log, build_log_path, timeout_s=7200)
    except Exception as exc:  # noqa: BLE001 - report memory, then refuse
        report = _free_memory_report()
        log(f"llama.cpp build failed at -j{int(build_jobs)}: {report} "
            f"(full log: {build_log_path})")
        raise RuntimeError(
            f"llama.cpp cmake build failed (-j{int(build_jobs)}): {exc} "
            f"| at failure: {report} | full log: {build_log_path}") from exc
    seconds = time.monotonic() - started
    binary = build / "bin" / "llama-server"
    if not binary.is_file():
        raise RuntimeError(f"cmake build produced no llama-server at {binary}")
    binary.chmod(0o755)
    log(f"llama.cpp {tag} CUDA sm89 server build time: {seconds:.1f}s -> {binary}")
    _copy_server_artifacts(binary.parent, cache, log)
    if colab_dir is not None:
        dest = _copy_server_artifacts(
            binary.parent, llama_tools_cache_dir(colab_dir), log)
        if dest is not None and trusted(dest, "Drive cache copy"):
            log(f"llama-server cached on Drive for reuse: {dest}")
            return dest
        log("Drive cache copy did not verify; using build binary this run")
    return binary


def _sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def ensure_bonsai_gguf(log):
    """Q2_0 GGUF from prism-ml/Ternary-Bonsai-27B-gguf (HF cache):
    returns (path, sha256, size, file_name); name/size/sha256 logged.
    The Q2_0 file is found by listing the repo (only Q2_0 runs on
    stock llama.cpp; smaller quants need PrismML's fork)."""
    from huggingface_hub import HfApi, hf_hub_download

    files = [f for f in HfApi().list_repo_files(ext.BONSAI_REPO_ID)
             if f.lower().endswith(".gguf")]
    q2 = [f for f in files if ext.BONSAI_QUANT.lower() in f.lower()]
    if not q2:
        raise RuntimeError(
            f"no {ext.BONSAI_QUANT} GGUF in {ext.BONSAI_REPO_ID}; gguf files: {files}")
    name = sorted(q2, key=len)[0]
    log(f"gguf file: {name} (of {len(files)} gguf files in repo)")
    path = Path(hf_hub_download(ext.BONSAI_REPO_ID, name))
    size = path.stat().st_size
    sha = _sha256_of(path)
    log(f"gguf ready: {name} size={size} ({size / 1e9:.2f} GB) sha256={sha}")
    return path, sha, size, name


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def start_llama_server(binary, model_path, plan, out_dir: Path, log):
    """Launch llama-server detached (own session, log file beside the
    shards) and poll /health until ok. Returns (proc, base_url)."""
    port = _free_port()
    base_url = f"http://127.0.0.1:{port}"
    cmd = ext.bonsai_server_command(
        binary, model_path, total_ctx=plan["total_ctx"],
        slots=plan["slots"], port=port)
    log("llama-server: " + " ".join(cmd))
    log_path = Path(out_dir) / "llama_server.log"
    with open(log_path, "a", encoding="utf-8") as logfh:
        proc = subprocess.Popen(cmd, stdout=logfh,
                                stderr=subprocess.STDOUT,
                                start_new_session=True)
    deadline = time.monotonic() + 900
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise RuntimeError(
                f"llama-server exited rc={proc.returncode} before healthy; "
                f"see {log_path}")
        try:
            with urllib.request.urlopen(base_url + "/health",
                                        timeout=5) as resp:
                if resp.status == 200:
                    log(f"llama-server healthy at {base_url}")
                    return proc, base_url
        except Exception:  # noqa: BLE001 - still loading; keep polling
            pass
        time.sleep(2)
    stop_llama_server(proc, log)
    raise TimeoutError(f"llama-server not healthy in 900s at {base_url}")


def stop_llama_server(proc, log=lambda message: None):  # noqa: E731
    """Terminate (then kill) the server; safe to call twice (finally +
    atexit + SIGTERM handler)."""
    if proc is None or proc.poll() is not None:
        return
    try:
        proc.terminate()
    except Exception:  # noqa: BLE001 - already gone
        pass
    try:
        proc.wait(timeout=15)
    except Exception:  # noqa: BLE001 - escalate below
        try:
            proc.kill()
        except Exception:  # noqa: BLE001
            pass
        try:
            proc.wait(timeout=15)
        except Exception:  # noqa: BLE001
            pass
    log("llama-server stopped")


def _bonsai_payload(messages, max_tokens: int, structured: bool = True) -> dict:
    """One llama-server chat payload (pure). Structured output uses
    the OpenAI-compatible json_schema response_format against the
    atom schema (llama.cpp converts it to a grammar server-side)."""
    payload = {"model": ext.BONSAI_MODEL_ID, "messages": messages,
               "temperature": ext.TEMPERATURE, "max_tokens": int(max_tokens),
               "stream": False,
               "chat_template_kwargs": {"enable_thinking": False}}
    if structured:
        payload["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "ar_atoms",
                            "schema": ext.atom_json_schema(),
                            "strict": True}}
    return payload


def _bonsai_chat_one(base_url: str, messages, *, max_tokens: int,
                     timeout_s: int = 1800, structured: bool = True) -> dict:
    """One HTTP chat call -> reply dict for ``extract_documents``
    (text + usage/finish metadata for the per-chunk manifest log)."""
    payload = _bonsai_payload(messages, max_tokens, structured=structured)
    req = urllib.request.Request(
        base_url.rstrip("/") + "/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout_s) as resp:
        body = json.loads(resp.read().decode("utf-8", "replace"))
    choice = (body.get("choices") or [{}])[0]
    text = (choice.get("message") or {}).get("content") or choice.get("text") or ""
    usage = body.get("usage") if isinstance(body.get("usage"), dict) else {}
    return {"text": str(text),
            "completion_tokens": usage.get("completion_tokens"),
            "max_tokens": int(max_tokens),
            "finish_reason": str(choice.get("finish_reason") or "")}


def make_bonsai_chat_batch(base_url: str, *, slots: int, max_tokens: int,
                           structured: bool = True):
    """``extract_documents``-shaped chat_batch over HTTP: replies stay
    position-aligned; up to ``slots`` requests run concurrently (the
    server's parallel slots), like vLLM's batched chat."""
    def chat_batch(prompts):
        prompts = list(prompts)
        if int(slots) <= 1 or len(prompts) <= 1:
            return [_bonsai_chat_one(base_url, m, max_tokens=max_tokens,
                                     structured=structured)
                    for m in prompts]
        with ThreadPoolExecutor(max_workers=int(slots)) as pool:
            return list(pool.map(
                lambda m: _bonsai_chat_one(base_url, m,
                                           max_tokens=max_tokens,
                                           structured=structured),
                prompts))
    return chat_batch


def build_sampling_params(structured: bool = True):
    """vLLM SamplingParams for qwen14b, plus which structured-output
    binding took effect. The job installs ``vllm>=0.8.5`` (open upper
    bound, so the resolved version varies): vLLM >=0.9 takes
    ``structured_outputs=StructuredOutputsParams(json=...)``; <=0.8.x
    takes ``guided_json=...``. Try modern first, then legacy, then
    plain (logged by the caller - never silently assumed)."""
    from vllm import SamplingParams

    base = {"temperature": ext.TEMPERATURE,
            "max_tokens": ext.L4_MAX_TOKENS, "seed": 17}
    if not structured:
        return SamplingParams(**base), "off"
    schema = ext.atom_json_schema()
    try:
        from vllm.sampling_params import StructuredOutputsParams
        return (SamplingParams(
            structured_outputs=StructuredOutputsParams(json=schema),
            **base), "structured_outputs")
    except Exception:  # noqa: BLE001 - older vLLM spelling below
        pass
    try:
        return SamplingParams(guided_json=schema, **base), "guided_json"
    except Exception:  # noqa: BLE001 - caller logs the plain fallback
        return SamplingParams(**base), "unavailable-plain"


# --- shard index: doc_id -> shard(s), built once, reused until a shard changes ---
# Startup fix (T-313 follow-up): a scoped run (--doc-ids) must not scan +
# materialise every Drive shard first (73 text + 2,609 OCR shards took
# ~27 min and ~30 GB RAM before vLLM even started). The index parquet in
# <colab>/outputs/ maps each doc_id to the shard file(s) holding it and
# records every shard's (mtime_ns, size) as sentinel rows (doc_id=""),
# so one atomic file proves validity: any added/removed/changed shard
# (inventory mismatch) rebuilds it. Building reads only the doc_id
# column of each shard (no text decompression); scoped runs then open
# only the matching shards with a doc_id filter. Runs without
# --doc-ids keep the full-corpus load unchanged.

SHARD_INDEX_NAME = "_doc_shard_index.parquet"


def shard_index_path(colab_dir) -> Path:
    return Path(colab_dir) / "outputs" / SHARD_INDEX_NAME


def _shard_relpath(path, colab_dir) -> str:
    return Path(path).relative_to(Path(colab_dir)).as_posix()


def _shard_inventory(shard_paths, colab_dir) -> dict:
    """relpath -> (mtime_ns, size) for every shard (stat only, no reads)."""
    inv = {}
    for path in shard_paths:
        st = Path(path).stat()
        inv[_shard_relpath(path, colab_dir)] = (int(st.st_mtime_ns),
                                                int(st.st_size))
    return inv


def build_shard_index(shard_paths, colab_dir, log) -> Path:
    """(Re)build the doc_id -> shard index parquet (tmp + atomic
    replace, one small new file). Reads only doc_id columns."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    started = time.monotonic()
    inv = _shard_inventory(shard_paths, colab_dir)
    doc_ids_col, shards_col, mtimes_col, sizes_col = [], [], [], []
    n_docs = 0
    for i, rel in enumerate(sorted(inv)):
        mtime_ns, size = inv[rel]
        doc_ids_col.append("")  # sentinel row carrying the inventory
        shards_col.append(rel)
        mtimes_col.append(mtime_ns)
        sizes_col.append(size)
        seen = set()
        pf = pq.ParquetFile(Path(colab_dir) / rel)
        for batch in pf.iter_batches(batch_size=8192, columns=["doc_id"]):
            for value in batch.column(0).to_pylist():
                if value:
                    seen.add(str(value))
        for doc_id in sorted(seen):
            doc_ids_col.append(doc_id)
            shards_col.append(rel)
            mtimes_col.append(mtime_ns)
            sizes_col.append(size)
        n_docs += len(seen)
        if (i + 1) % 500 == 0:
            log(f"shard index: {i + 1}/{len(inv)} shards scanned...")
    table = pa.table({
        "doc_id": pa.array(doc_ids_col, type=pa.string()),
        "shard": pa.array(shards_col, type=pa.string()),
        "mtime_ns": pa.array(mtimes_col, type=pa.int64()),
        "size": pa.array(sizes_col, type=pa.int64()),
    })
    out = shard_index_path(colab_dir)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    pq.write_table(table, tmp)
    os.replace(tmp, out)
    log(f"shard index built: {len(inv)} shards, {n_docs} docs in "
        f"{time.monotonic() - started:.1f}s -> {out}")
    return out


def read_shard_index(index_path):
    """(doc_to_shards, inventory): doc_id -> set[relpath] (sentinels
    excluded), relpath -> (mtime_ns, size) from the sentinel rows."""
    import pyarrow.parquet as pq

    doc_to_shards: dict[str, set[str]] = {}
    inv: dict[str, tuple[int, int]] = {}
    for row in pq.read_table(index_path).to_pylist():
        rel = str(row["shard"])
        if row["doc_id"]:
            doc_to_shards.setdefault(str(row["doc_id"]), set()).add(rel)
        else:
            inv[rel] = (int(row["mtime_ns"]), int(row["size"]))
    return doc_to_shards, inv


def ensure_shard_index(shard_paths, colab_dir, log):
    """Reuse the stored index when the shard inventory matches exactly
    (same files, same mtime_ns/size); otherwise rebuild. Returns
    (doc_to_shards, index_path)."""
    path = shard_index_path(colab_dir)
    inv_now = _shard_inventory(shard_paths, colab_dir)
    if path.is_file():
        try:
            doc_to_shards, inv_then = read_shard_index(path)
            if inv_then == inv_now:
                log(f"shard index reused: {len(doc_to_shards)} docs in "
                    f"{len(inv_now)} shards ({path})")
                return doc_to_shards, path
            log("shard index stale (shard set or mtimes changed); rebuilding")
        except Exception as exc:  # noqa: BLE001 - rebuild below
            log(f"shard index unreadable ({exc.__class__.__name__}); rebuilding")
    build_shard_index(shard_paths, colab_dir, log)
    doc_to_shards, _inv = read_shard_index(path)
    return doc_to_shards, path


def shards_for_doc_ids(doc_to_shards, doc_ids) -> set[str]:
    """Relpaths of every shard holding at least one requested doc."""
    out: set[str] = set()
    for doc_id in doc_ids:
        out |= doc_to_shards.get(str(doc_id), set())
    return out


def missing_doc_ids(doc_to_shards, doc_ids) -> list[str]:
    """Requested ids present in no shard, in request order, deduped."""
    seen: set[str] = set()
    out: list[str] = []
    for doc_id in doc_ids:
        text = str(doc_id)
        if text not in doc_to_shards and text not in seen:
            seen.add(text)
            out.append(text)
    return out


def _next_shard_index(out_dir: Path) -> int:
    idx = [int(p.stem.split("_")[1]) for p in out_dir.glob("shard_*.parquet")
           if p.stem.split("_")[1].isdigit()]
    return (max(idx) + 1) if idx else 1


def main(argv=None) -> int:
    args = parse_args(argv)
    profile = profile_for_model(args.model)
    colab_dir = Path(args.colab_dir) if args.colab_dir else resolve_colab_dir()
    out_dir = output_dir_for(colab_dir, args.mode, args.model)
    out_dir.mkdir(parents=True, exist_ok=True)
    heartbeat_path = out_dir / "heartbeat.json"
    stop_path = out_dir / "STOP"
    log_path = out_dir / "run_log.txt"
    cfg = ext.profile_config(profile)

    def log(message):
        print(message, flush=True)
        with open(log_path, "a", encoding="utf-8") as fh:
            fh.write(f"{message}\n")

    hb_extra: dict = {}  # late-known fields (missing docs) on every heartbeat

    def heartbeat(**kw):
        kw.setdefault("model", args.model)
        kw.setdefault("profile", profile)
        for key, value in hb_extra.items():
            kw.setdefault(key, value)
        return ext.write_heartbeat(heartbeat_path, **kw)

    log(f"ar_extract_l4 model={args.model} profile={profile} mode={args.mode} "
        f"docs={args.docs} order={args.order} colab_dir={colab_dir} out={out_dir}")
    heartbeat(state="starting", mode=args.mode, profile=profile,
              model=args.model, model_id=cfg["model_id"],
              fingerprint=cfg["fingerprint"])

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
            grade_marker_for(colab_dir, args.model),
            fingerprint=cfg["fingerprint"])
        if not allowed:
            heartbeat(state="refused", reason=f"grade gate: {reason}")
            log(f"refused (grade gate): {reason}")
            return 3
        log(f"grade gate: {reason}")

    only_ids = read_doc_ids(args.doc_ids) if args.doc_ids else None
    if only_ids is not None:
        # Scoped startup (T-313 follow-up): consult/build the shard
        # index and open only the shards holding the requested docs
        # (doc_id filter pushdown), never the whole corpus. Requested
        # docs with no shard are printed and carried in every
        # heartbeat from here on, so an empty run is visible.
        doc_to_shards, _index_path = ensure_shard_index(
            shard_paths, colab_dir, log)
        missing = missing_doc_ids(doc_to_shards, only_ids)
        for doc_id in missing:
            log(f"missing text shard for requested doc_id: {doc_id}")
        if missing:
            hb_extra.update(missing_doc_ids=missing,
                            missing_doc_count=len(missing))
        wanted_shards = shards_for_doc_ids(doc_to_shards, only_ids)
        scoped_paths = [p for p in shard_paths
                        if _shard_relpath(p, colab_dir) in wanted_shards]
        log(f"scoped load: {len(only_ids)} requested doc(s) in "
            f"{len(wanted_shards)} shard(s) of {len(shard_paths)}; "
            f"missing {len(missing)}")
        docs = ext.docs_from_shards(scoped_paths, worklist_priority,
                                    doc_ids=set(only_ids))
        if not docs:
            reason = (f"no text shard for requested doc(s): {missing}"
                      if missing else
                      "requested doc(s) have no usable text in their shards")
            heartbeat(state="refused", reason=reason)
            log(f"refused: {reason} (see missing_doc_ids in heartbeat)")
            return 2
    else:
        docs = ext.docs_from_shards(shard_paths, worklist_priority)
    existing = sorted(out_dir.glob("manifest_*.parquet"))
    done_ids = ext.done_doc_ids(existing) if existing else set()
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
    if args.model == "bonsai":
        if args.max_model_len is not None:
            log(f"warning: --max-model-len {args.max_model_len} ignored for "
                "bonsai (llama.cpp slot plan unchanged)")
        plan = ext.bonsai_memory_plan(total_bytes, free_bytes)
        heartbeat(state="preflight", gpu=gpu_name,
                  capability=f"sm{capability[0]}{capability[1]}",
                  free_bytes=free_bytes, total_bytes=total_bytes,
                  plan_ok=plan["ok"], model=args.model,
                  model_id=cfg["model_id"], quant=ext.BONSAI_QUANT,
                  llama_cpp_tag=ext.BONSAI_LLAMA_CPP_TAG,
                  slots=plan["slots"], per_slot_ctx=plan["per_slot_ctx"],
                  total_ctx=plan["total_ctx"],
                  max_request_chars=plan["max_request_chars"],
                  kv_pool_tokens=plan["kv_pool_tokens"],
                  build_jobs=args.build_jobs,
                  fingerprint=cfg["fingerprint"])
        if not gpu_ok or not plan["ok"]:
            heartbeat(state="refused", reason=f"{gpu_why}; {plan['reason']}")
            log(f"refused (preflight): {gpu_why}; {plan['reason']}")
            return 2
        log(f"bonsai plan ok: slots={plan['slots']} "
            f"per_slot_ctx={plan['per_slot_ctx']} total_ctx={plan['total_ctx']} "
            f"chunk={plan['max_request_chars']} kv_pool={plan['kv_pool_tokens']}")
    else:
        plan = ext.l4_memory_plan(total_bytes, free_bytes,
                                  max_model_len_cap=args.max_model_len)
        heartbeat(state="preflight", gpu=gpu_name,
                  capability=f"sm{capability[0]}{capability[1]}",
                  free_bytes=free_bytes, total_bytes=total_bytes, plan_ok=plan["ok"],
                  gpu_memory_utilization=plan["gpu_memory_utilization"],
                  model=cfg["model_id"], max_model_len=plan["max_model_len"],
                  max_request_chars=plan["max_request_chars"],
                  kv_pool_tokens=plan["kv_pool_tokens"], fingerprint=cfg["fingerprint"],
                  **({"max_model_len_cap": args.max_model_len}
                     if args.max_model_len is not None else {}))
        if not gpu_ok or not plan["ok"]:
            heartbeat(state="refused", reason=f"{gpu_why}; {plan['reason']}")
            log(f"refused (preflight): {gpu_why}; {plan['reason']}")
            return 2
        log(f"memory plan ok: util={plan['gpu_memory_utilization']} "
            f"max_model_len={plan['max_model_len']} chunk={plan['max_request_chars']} "
            f"kv_pool_tokens={plan['kv_pool_tokens']}"
            + (f" max_model_len_cap={args.max_model_len}"
               if args.max_model_len is not None else ""))

    server_proc = None
    if args.model == "bonsai":
        try:
            binary = ensure_llama_server(
                log, colab_dir, build_jobs=args.build_jobs,
                build_log_path=out_dir / "build_log.txt")
            log(f"llama-server binary: {binary}")
            gguf_path, model_version, gguf_size, gguf_name = ensure_bonsai_gguf(log)
            heartbeat(state="loading_model", model=args.model,
                      model_id=cfg["model_id"], quant=ext.BONSAI_QUANT,
                      llama_cpp_tag=ext.BONSAI_LLAMA_CPP_TAG,
                      gguf=gguf_name, gguf_sha256=model_version,
                      slots=plan["slots"], total_ctx=plan["total_ctx"])
            server_proc, base_url = start_llama_server(
                binary, gguf_path, plan, out_dir, log)
        except Exception as exc:  # noqa: BLE001 - honest refusal, no work sent
            heartbeat(state="refused",
                      reason=f"bonsai setup: {exc.__class__.__name__}: {exc}")
            log(f"refused (bonsai setup): {exc.__class__.__name__}: {exc}")
            return 2
        # Kill the server on every exit path: finally below on STOP /
        # normal / error exits, atexit as backstop, and SIGTERM (the
        # queue `stop` signal) re-raised as SystemExit so finally runs.
        atexit.register(stop_llama_server, server_proc, log)

        def _sigterm_handler(signum, frame):
            raise SystemExit(128 + int(signum))

        try:
            signal.signal(signal.SIGTERM, _sigterm_handler)
        except (ValueError, OSError):
            pass  # not main thread; finally + atexit still stop it
        chat_batch = make_bonsai_chat_batch(
            base_url, slots=plan["slots"], max_tokens=ext.BONSAI_MAX_TOKENS,
            structured=not args.no_structured_output)
        log(f"structured output (bonsai json_schema): "
            f"{'off (--no-structured-output)' if args.no_structured_output else 'on'}")
        batch_size = int(plan["slots"])
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        run_id = f"llama-bonsai-q2_0-{stamp}-{args.mode}"
        log(f"model: {cfg['model_id']} gguf={gguf_name} sha256={model_version} "
            f"size={gguf_size} server={base_url} batch_size={batch_size}")
    else:
        try:
            from huggingface_hub import model_info
            model_version = model_info(cfg["model_id"]).sha or "main"
        except Exception as exc:  # noqa: BLE001 - provenance falls back honestly
            model_version = f"unresolved ({exc.__class__.__name__})"
        log(f"model: {cfg['model_id']} @ {model_version}")

        from vllm import LLM

        heartbeat(state="loading_model", model=cfg["model_id"], model_version=model_version)
        llm = LLM(model=cfg["model_id"], gpu_memory_utilization=plan["gpu_memory_utilization"],
                  max_model_len=plan["max_model_len"], max_num_seqs=ext.L4_MAX_NUM_SEQS,
                  enable_prefix_caching=True, dtype=ext.L4_DTYPE,
                  kv_cache_dtype=ext.L4_KV_CACHE_DTYPE)
        sampling, binding = build_sampling_params(
            structured=not args.no_structured_output)
        log(f"vLLM structured output binding: {binding}")

        def chat_batch(prompts):
            try:
                outs = llm.chat(prompts, sampling, use_tqdm=False,
                                chat_template_kwargs={
                                    "enable_thinking": ext.ENABLE_THINKING,
                                    "reasoning_effort": ext.REASONING_EFFORT})
            except TypeError:
                outs = llm.chat(prompts, sampling, use_tqdm=False)
            return [{"text": o.outputs[0].text,
                     "completion_tokens": len(o.outputs[0].token_ids),
                     "max_tokens": ext.L4_MAX_TOKENS,
                     "finish_reason": o.outputs[0].finish_reason or ""}
                    for o in outs]

        batch_size = 4
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
        run_id = f"vllm-l4-{cfg['model_id'].split('/')[-1].lower()}-{stamp}-{args.mode}"
    started = time.monotonic()
    total_rows = 0
    processed = 0
    shard_index = _next_shard_index(out_dir)
    final_state = "done"
    try:
        heartbeat(state="running", docs_processed=0, docs_todo=len(todo), rows=0,
                  run_id=run_id)
        for start in range(0, len(todo), DOCS_PER_CHUNK):
            if ext.stop_requested(stop_path):
                final_state = "stopped"
                break
            chunk = todo[start:start + DOCS_PER_CHUNK]
            rows, manifest = ext.extract_documents(
                chunk, chat_batch, extract_run_id=run_id, model_version=model_version,
                batch_size=batch_size, max_request_chars=plan["max_request_chars"],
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
    finally:
        if server_proc is not None:
            stop_llama_server(server_proc, log)
    heartbeat(state=final_state, docs_processed=processed, docs_todo=len(todo),
              rows=total_rows, run_id=run_id,
              elapsed_s=round(time.monotonic() - started, 1))
    log(f"DONE model={args.model} state={final_state} run_id={run_id} "
        f"rows={total_rows} out={out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
