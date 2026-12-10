"""T4 second-reader profile tests (T-313): offline, no GPU, no model.

Covers the pure T4 block in ``ar_extract_vllm`` (profile config and
fingerprints, memory plan from free memory, GPU precondition, selected-page
chunking, chunked extraction merge with colab-t4 provenance, heartbeat /
stop-file helpers, unit estimate) and the generated notebook (regeneration
byte-equality, core slice == module slice, embedded runner core == core
cell, runner template compiles after placeholder substitution).
"""
import json
import re
from importlib import import_module, util
from pathlib import Path

import pytest

ext = import_module("reality_engine.ingestion.ar_extract_vllm")

REPO = Path(__file__).resolve().parents[2]
NB_PATH = REPO / "colab" / "ar_extract_vllm.ipynb"


def _load_generator():
    spec = util.spec_from_file_location(
        "make_ar_extract_notebook", REPO / "colab" / "make_ar_extract_notebook.py")
    mod = util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen = _load_generator()

P10 = (
    "Standalone Statement of Profit and Loss for the year ended 31-03-2019\n"
    "(Rs in Lakhs)\nYear ended 31-03-2019 Year ended 31-03-2018\n"
    "Revenue from operations 1,234.56 987.65\nProfit after tax 75.00 45.00\n"
)
P11 = (
    "Consolidated Balance Sheet as at 31-03-2019 (Rs in Lakhs)\n"
    "Total equity 500.00 400.00\n"
)

GB = 10 ** 9
T4_TOTAL = 15_840_000_000


def make_doc():
    return {
        "doc_id": "500001|2019|5000010319", "scripcode": "500001",
        "year": "2019", "file_key": "5000010319", "isin": "INE500001A01010",
        "symbol": "AAA", "published_date": "2019-07-01",
        "published_at": "2019-07-01T10:15:00",
        "pdf_url": "https://example.invalid/x.pdf", "priority": 0,
        "pages": {10: P10, 11: P11},
        "page_methods": {10: "text_layer", 11: "text_layer"},
    }


def _rev_row():
    return {"measure": "revenue_from_operations",
            "printed_label": "Revenue from operations",
            "value_text": "1,234.56", "page": 10,
            "snippet": "Revenue from operations 1,234.56 987.65",
            "unit": "Rs Lakhs", "scale": "in lakhs",
            "period": "Year ended 31-03-2019", "period_kind": "current_year",
            "period_end_date": "2019-03-31", "period_end_date_reason": "",
            "fiscal_year_end": "03-31", "statement": "pnl",
            "table_or_text": "table", "basis": "standalone",
            "basis_source": "Standalone Statement of Profit and Loss",
            "segment": "", "entity_scope": "company"}


FIXED_TIME = "2026-12-10T00:00:00Z"


# --- profile config and fingerprints -----------------------------------------

def test_profile_config_a100_is_legacy(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_MODEL_ID", raising=False)
    cfg = ext.profile_config("a100")
    assert cfg["model_id"] == ext.PREFERRED_MODEL_ID
    assert cfg["read_gateway"] == "colab-vllm"
    assert cfg["dtype"] is None and cfg["max_request_chars"] is None
    assert cfg["kv_cache_dtype"] == "float16"  # vLLM 0.35 rejects "fp16"
    assert cfg["fingerprint"] == ext.prompt_fingerprint()
    assert cfg["prompt_fp"] == ext.prompt_fp()
    assert ext.fingerprint_for_profile("a100") == ext.prompt_fingerprint()


def test_profile_config_t4_second_reader(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    cfg = ext.profile_config("t4")
    assert cfg["model_id"] == "Qwen/Qwen3-14B-AWQ"
    assert cfg["dtype"] == "half" and cfg["kv_cache_dtype"] == "float16"
    assert cfg["read_gateway"] == "colab-t4"
    assert cfg["reader"] == ext.T4_READER != ext.READER
    assert cfg["max_request_chars"] == ext.T4_MAX_REQUEST_CHARS == 40000
    assert cfg["max_num_seqs"] == 4
    assert len(cfg["fingerprint"]) == 12
    assert cfg["fingerprint"] != ext.fingerprint_for_profile("a100")
    assert cfg["prompt_fp"] == f"ar_vllm_extract:{cfg['fingerprint']}"
    assert ext.prompt_fp_for("t4") == cfg["prompt_fp"]


def test_t4_fingerprint_env_override(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    fp_default = ext.fingerprint_for_profile("t4")
    monkeypatch.setenv("AR_EXTRACT_T4_MODEL_ID", "Qwen/Qwen3-8B-AWQ")
    assert ext.effective_t4_model_id() == "Qwen/Qwen3-8B-AWQ"
    assert ext.fingerprint_for_profile("t4") != fp_default
    assert ext.fingerprint_for_profile("t4") != ext.profile_config("a100")["fingerprint"]
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID")
    assert ext.fingerprint_for_profile("t4") == fp_default


def test_unknown_profile_raises():
    with pytest.raises(ValueError):
        ext.profile_config("l99")
    with pytest.raises(ValueError):
        ext.fingerprint_for_profile("l99")


# --- memory plan and GPU precondition -----------------------------------------

def test_t4_memory_plan_ok_and_capped(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    # 8B serves here: under the KV margin fix the 14B funds at no T4
    # free level (see MEMORY_EXPECTED), so the ok-path uses the 8B.
    plan = ext.t4_memory_plan(T4_TOTAL, 14_800_000_000,
                              model_id="Qwen/Qwen3-8B-AWQ")
    assert plan["ok"] and plan["reason"] == ""
    assert plan["budget_bytes"] <= ext.T4_MAX_VLLM_BYTES
    assert plan["budget_bytes"] <= T4_TOTAL - ext.T4_OCR_RESERVE_BYTES
    assert 0 < plan["gpu_memory_utilization"] <= 0.95
    # Funded KV (KV margin fix): activation reserve subtracted, then
    # 0.9x the raw pool rounded down to 256; kv_est is funded bytes.
    assert plan["activation_bytes"] == ext.T4_ACTIVATION_GRAPH_BYTES == 2 * 1024 ** 3
    assert plan["kv_est_bytes"] == plan["kv_pool_tokens"] * plan["kv_bytes_per_token"] > 0
    assert plan["kv_pool_tokens"] % 256 == 0
    # Capped serving config is always funded by the KV pool (fix round 1).
    assert 0 < plan["max_model_len"] <= min(ext.T4_MAX_MODEL_LEN,
                                            plan["kv_pool_tokens"])
    assert plan["max_model_len"] * plan["kv_bytes_per_token"] <= plan["kv_est_bytes"]


def test_t4_weights_rederived_from_measurement():
    # 8B measured 7.7 GB in the driver smoke trial (entry unchanged).
    # 14B entry (KV margin fix 3): measured kernel weights 9.44 GiB
    # (L4 smoke log) + 0.69 GiB residual runtime derived from the
    # second failure log; the 2.0 GiB activation reserve is separate.
    assert ext.T4_WEIGHTS_EST_BYTES["Qwen/Qwen3-8B-AWQ"] == 7_700_000_000
    assert ext.T4_WEIGHTS_EST_BYTES["Qwen/Qwen3-14B-AWQ"] == (
        int(9.44 * 1024 ** 3) + int(0.69 * 1024 ** 3))
    assert ext.T4_KV_BYTES_PER_TOKEN["Qwen/Qwen3-8B-AWQ"] == 36 * 8 * 128 * 2 * 2
    assert ext.T4_KV_BYTES_PER_TOKEN["Qwen/Qwen3-14B-AWQ"] == 40 * 8 * 128 * 2 * 2


# Both models at three free-memory levels (brief fix round 1, item 3):
# high = 14.8 GB free, mid = 11 GB, low = 9 GB (T4 total 15.84 GB).
MEMORY_LEVELS = [14_800_000_000, 11_000_000_000, 9 * GB]
# (model, per-level ok flags at MEMORY_LEVELS)
# KV margin fix 3: 14B funds at NO T4 free level (funded pool 2,560
# tokens at full free memory, below the 8,710 minimum viable); 8B
# funds at full free memory only. Both honest refusals otherwise.
MEMORY_EXPECTED = [
    ("Qwen/Qwen3-14B-AWQ", [False, False, False]),
    ("Qwen/Qwen3-8B-AWQ", [True, False, False]),
]


@pytest.mark.parametrize("model,expected_ok", MEMORY_EXPECTED)
def test_t4_memory_plan_both_models_three_levels(model, expected_ok):
    import math
    head_tokens = math.ceil(len(ext.USER_TEMPLATE_HEAD) / ext.T4_CHARS_PER_TOKEN)
    for free, want_ok in zip(MEMORY_LEVELS, expected_ok):
        plan = ext.t4_memory_plan(T4_TOTAL, free, model_id=model)
        assert plan["ok"] is want_ok, (model, free, plan)
        if want_ok:
            # Never start a config whose max_model_len the pool cannot hold.
            assert plan["max_model_len"] <= plan["kv_pool_tokens"]
            assert plan["max_model_len"] <= ext.T4_MAX_MODEL_LEN
            assert plan["max_request_chars"] >= ext.T4_MIN_CHUNK_CHARS
            assert plan["max_request_chars"] <= ext.T4_MAX_REQUEST_CHARS
            # Head + chunk + completion budget fits the capped length.
            prompt_tokens = ((len(ext.USER_TEMPLATE_HEAD)
                              + plan["max_request_chars"])
                             / ext.T4_CHARS_PER_TOKEN)
            assert prompt_tokens + ext.T4_MAX_TOKENS <= plan["max_model_len"] + 1
            assert head_tokens + ext.T4_MAX_TOKENS < plan["max_model_len"]
        else:
            assert plan["gpu_memory_utilization"] == 0.0
            assert model.split("/")[-1] in plan["reason"]


def test_t4_memory_plan_caps_shrink_chunk(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    # KV margin fix 3 (measured weights): 14B funded pool is only
    # 2,560 tokens at the 13.5 GB cap even at full free memory - below
    # the minimum viable config, honest refusal.
    p14 = ext.t4_memory_plan(T4_TOTAL, 14_800_000_000,
                             model_id="Qwen/Qwen3-14B-AWQ")
    assert not p14["ok"] and p14["kv_pool_tokens"] == 2560
    assert p14["max_request_chars"] == 0
    # 8B at full free memory: funded 22,272, chunk at ceiling.
    p8 = ext.t4_memory_plan(T4_TOTAL, 14_800_000_000,
                            model_id="Qwen/Qwen3-8B-AWQ")
    assert p8["ok"] and p8["max_model_len"] == 22272
    assert p8["max_request_chars"] == ext.T4_MAX_REQUEST_CHARS
    # 8B at mid free memory: funded pool 3,584 < minimum viable - refused.
    p8m = ext.t4_memory_plan(T4_TOTAL, 11_000_000_000,
                             model_id="Qwen/Qwen3-8B-AWQ")
    assert not p8m["ok"] and p8m["kv_pool_tokens"] == 3584


def test_t4_memory_plan_refuses_low_free():
    low = ext.t4_memory_plan(T4_TOTAL, 6 * GB)
    assert not low["ok"] and low["gpu_memory_utilization"] == 0.0
    assert "Qwen/Qwen3-8B-AWQ" in low["reason"]
    # 9 GB free funds neither model (8B raw KV pool <= 0 < minimum viable).
    assert not ext.t4_memory_plan(T4_TOTAL, 9 * GB)["ok"]
    assert not ext.t4_memory_plan(T4_TOTAL, 9 * GB,
                                  model_id="Qwen/Qwen3-8B-AWQ")["ok"]


def test_check_t4_gpu():
    assert ext.check_t4_gpu("Tesla T4", 7, 5)[0]
    assert not ext.check_t4_gpu("Tesla A100-PCIE-40GB", 8, 0)[0]
    assert not ext.check_t4_gpu("Tesla T4", 8, 0)[0]
    assert not ext.check_t4_gpu("", 0, 0)[0]
    assert not ext.check_t4_gpu("NVIDIA GeForce RTX 4090", 8, 9)[0]


# --- chunking ------------------------------------------------------------------

def test_chunk_selected_pages():
    pages = {1: "x" * 30000, 2: "y" * 30000, 3: "z" * 1000, 4: "w" * 50000}
    assert ext.chunk_selected_pages(pages, [1, 2, 3], 40000) == [[1], [2, 3]]
    assert ext.chunk_selected_pages(pages, [4], 40000) == [[4]]  # oversize page alone
    assert ext.chunk_selected_pages(pages, [], 40000) == []
    flat = ext.chunk_selected_pages(pages, [3, 1, 2], 10 ** 9)
    assert flat == [[3, 1, 2]]  # order preserved verbatim
    with pytest.raises(ValueError):
        ext.chunk_selected_pages(pages, [1], 0)


def _chunked_chat(calls):
    def chat(prompts):
        calls.append(len(prompts))
        out = []
        for msgs in prompts:
            text = msgs[1]["content"]
            if "<<<PAGE 10>>>" in text:
                out.append(json.dumps([_rev_row()]))
            else:
                # Echo the page-10 row again: cross-chunk duplicate must dedupe.
                out.append(json.dumps([_rev_row()]))
        return out
    return chat


def test_chunked_extract_merges_and_stamps_t4(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    cfg = ext.profile_config("t4")
    calls: list[int] = []
    rows, manifest = ext.extract_documents(
        [make_doc()], _chunked_chat(calls), extract_run_id="t4-test",
        model_version="rev-test", clock=lambda: FIXED_TIME,
        max_request_chars=150, reader=cfg["reader"],
        read_gateway=cfg["read_gateway"], read_harness=cfg["read_harness"],
        model_name=cfg["model_name"], fp_override=cfg["prompt_fp"])
    assert calls == [2]  # one batch, two chunk prompts (pages split at 150 chars)
    assert len(manifest) == 1 and manifest[0]["outcome"] == "ok"
    assert manifest[0]["pages_selected"] == 2
    assert manifest[0]["prompt_fp"] == cfg["prompt_fp"]
    assert manifest[0]["model_name"] == "Qwen/Qwen3-14B-AWQ"
    assert len(rows) == 1  # duplicate across chunks dropped by the gates
    r = rows[0]
    assert r["read_gateway"] == "colab-t4"
    assert r["read_model"] == "colab-t4/Qwen/Qwen3-14B-AWQ"
    assert r["reader"] == ext.T4_READER
    assert r["prompt_fp"] == cfg["prompt_fp"]
    assert r["value"] == 1234.56


def test_chunked_parse_error_is_retryable():
    def chat(prompts):
        return ["garbage, not json" for _ in prompts]
    _, manifest = ext.extract_documents(
        [make_doc()], chat, extract_run_id="t4-test", model_version="v",
        clock=lambda: FIXED_TIME, max_request_chars=150)
    assert manifest[0]["outcome"] == "parse_error"
    assert manifest[0]["doc_id"] not in ext.TERMINAL_OUTCOMES


def test_heartbeat_and_stop_file(tmp_path):
    hb = tmp_path / "out" / "heartbeat.json"
    stop = tmp_path / "out" / "STOP"
    assert not ext.stop_requested(stop)
    state = ext.write_heartbeat(hb, state="running", docs_processed=40, rows=900)
    assert state["state"] == "running" and state["updated_at"]
    assert json.loads(hb.read_text(encoding="utf-8"))["docs_processed"] == 40
    assert not Path(str(hb) + ".tmp").exists()
    stop.parent.mkdir(exist_ok=True)
    stop.touch()
    assert ext.stop_requested(stop)


def test_estimate_t4_units_sanity():
    est = ext.estimate_t4_units(790, 120000, 9500)
    assert est["documents"] == 790 and est["profile"] == "t4"
    assert 150 < est["est_docs_per_hour"] < 300
    assert 10 < est["est_units"] < 30  # ~3.6 h at the labelled 5 units/h assumption
    assert est["binding"] == "prefill"


# --- generated notebook ---------------------------------------------------------

def _nb_cells():
    nb = json.loads(NB_PATH.read_text(encoding="utf-8"))
    return ["".join(c.get("source", [])) for c in nb["cells"]]


def test_notebook_regenerates_byte_identical():
    assert gen.serialize(gen.build_notebook()) == NB_PATH.read_bytes()
    assert gen.main(["--check"]) == 0


def test_notebook_core_is_module_slice():
    cells = _nb_cells()
    core_cells = [c for c in cells if c.startswith("# --- Extraction core")]
    assert len(core_cells) == 1
    assert core_cells[0] == gen.core_source()
    assert "colab-t4" in core_cells[0]
    assert "Qwen/Qwen3-14B-AWQ" in core_cells[0]
    assert "import sqlite3" not in core_cells[0]


def test_notebook_t4_sentinels_and_no_secrets():
    text = NB_PATH.read_text(encoding="utf-8")
    decoded = "\n".join(_nb_cells())  # JSON escaping hides quotes in raw text
    gen_text = (REPO / "colab" / "make_ar_extract_notebook.py").read_text(encoding="utf-8")
    for sentinel in ('PROFILE = "t4"', "Qwen/Qwen3-14B-AWQ", "colab-t4",
                     "heartbeat.json", "ar_extract_t4", "nohup", "STOP",
                     "GRADE_PASS_T4.json", 'dtype="half"'):
        assert sentinel in decoded, sentinel
    secret_re = re.compile(r"(sk-[A-Za-z0-9]{20,}|hf_[A-Za-z0-9]{20,})")
    assert not secret_re.search(text)
    assert not secret_re.search(gen_text)


def test_embedded_runner_core_and_compile():
    cells = _nb_cells()
    launch = next(c for c in cells if "Launch the T4 background runner" in c)
    ns: dict = {}
    pre = "CORE_SOURCE = " + launch.split("CORE_SOURCE = ", 1)[1].split("\n    RUNNER_MAIN", 1)[0]
    mid = "RUNNER_MAIN = " + launch.split("RUNNER_MAIN = ", 1)[1].split("\n    _runner_src", 1)[0]
    exec(pre, ns)
    exec(mid, ns)
    core_cell = next(c for c in cells if c.startswith("# --- Extraction core"))
    assert ns["CORE_SOURCE"] == core_cell
    script = ns["CORE_SOURCE"] + ns["RUNNER_MAIN"]
    for token, value in (
        ("__OUT_DIR__", repr("/content/out")), ("__GRADE_MARKER__", repr("/content/G.json")),
        ("__RUN_MODE__", repr("trial")), ("__TRIAL_DOCS__", repr(40)),
        ("__WORKLIST__", repr("/content/w.parquet")),
        ("__TEXT_DIRS__", repr(["/a", "/b"])), ("__T4_MODEL__", repr("")),
    ):
        assert token in script, token
        script = script.replace(token, value)
    compile(script, "ar_t4_runner.py", "exec")  # syntax only; never executed here
    assert 'dtype=T4_DTYPE' in script
    # Serving length and chunk come from the funded memory plan, not the
    # static ceilings (fix round 1, item 3).
    assert 'max_model_len=_plan["max_model_len"]' in script
    assert 'max_request_chars=_plan["max_request_chars"]' in script
    assert 'kv_cache_dtype=T4_KV_CACHE_DTYPE' in script
    # No "fp16" literal is passed to vLLM (comments may name the rejected
    # spelling; assignments/calls must not use it).
    assert 'T4_KV_CACHE_DTYPE = "fp16"' not in script
    assert not re.search(r'kv_cache_dtype\s*=\s*"fp16"', script)


def _substituted_runner(tmp_path, monkeypatch=None):
    """Core + runner with launch-cell placeholder substitution (tmp paths)."""
    cells = _nb_cells()
    launch = next(c for c in cells if "Launch the T4 background runner" in c)
    ns: dict = {}
    exec("CORE_SOURCE = " + launch.split("CORE_SOURCE = ", 1)[1].split("\n    RUNNER_MAIN", 1)[0], ns)
    exec("RUNNER_MAIN = " + launch.split("RUNNER_MAIN = ", 1)[1].split("\n    _runner_src", 1)[0], ns)
    script = ns["CORE_SOURCE"] + ns["RUNNER_MAIN"]
    out_dir = tmp_path / "out"
    for token, value in (
        ("__OUT_DIR__", repr(str(out_dir))),
        ("__GRADE_MARKER__", repr(str(tmp_path / "GRADE_PASS_T4.json"))),
        ("__RUN_MODE__", repr("trial")), ("__TRIAL_DOCS__", repr(5)),
        ("__WORKLIST__", repr(str(tmp_path / "w.parquet"))),
        ("__TEXT_DIRS__", repr([str(tmp_path / "ar_text")])),
        ("__T4_MODEL__", repr("")),
    ):
        assert token in script, token
        script = script.replace(token, value)
    return script, out_dir


def test_runner_source_has_main_guard(tmp_path):
    script, _ = _substituted_runner(tmp_path)
    assert 'if __name__ == "__main__":' in script
    assert "def main():" in script
    # Guard is the entry: main() call sits under it, at the end.
    assert script.rstrip().endswith("main()")
    compile(script, "ar_t4_runner.py", "exec")


def test_runner_import_runs_nothing(tmp_path):
    """Importing the generated runner must not touch torch/vLLM/Drive
    (vLLM spawn re-imports the entry script in workers)."""
    import subprocess
    import sys
    script, out_dir = _substituted_runner(tmp_path)
    runner = tmp_path / "ar_t4_runner.py"
    runner.write_text(script, encoding="utf-8")
    code = ("import importlib.util, sys; "
            "spec = importlib.util.spec_from_file_location('ar_t4_runner', sys.argv[1]); "
            "mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod); "
            "assert callable(mod.main)")
    proc = subprocess.run([sys.executable, "-c", code, str(runner)],
                          capture_output=True, text=True, timeout=120,
                          cwd=str(tmp_path))
    assert proc.returncode == 0, proc.stderr
    assert "preflight" not in proc.stdout
    assert not (out_dir / "heartbeat.json").exists()
    assert not (out_dir / "run_log.txt").exists()


def test_no_fp16_kv_literal_anywhere_in_notebook():
    decoded = "\n".join(_nb_cells())
    assert 'kv_cache_dtype="fp16"' not in decoded
    assert "kv_cache_dtype=_kv_dtype" in decoded  # A100 path uses float16 var
    assert '_kv_dtype = "float16"' in decoded
    assert 'T4_KV_CACHE_DTYPE = "float16"' in decoded
    assert not re.search(r'kv_cache_dtype\s*=\s*"fp16"', decoded)


# --- Drive resolver (fix round 1, item 4) --------------------------------------

RESOLVER_START = "# --- COLAB DRIVE RESOLVER (T-313 T4 fix): start ---"
RESOLVER_END = "# --- COLAB DRIVE RESOLVER (T-313 T4 fix): end ---"


def _load_resolver():
    for src in _nb_cells():
        if RESOLVER_START in src and RESOLVER_END in src:
            block = src[src.index(RESOLVER_START):src.index(RESOLVER_END) + len(RESOLVER_END)]
            ns: dict = {}
            exec(block, ns)
            return ns
    raise AssertionError("marked resolver block not found in notebook")


def _qualifying_colab(base: Path) -> Path:
    (base / "outputs" / "ar_text").mkdir(parents=True)
    return base


def test_resolver_skips_empty_decoy_for_shortcut(tmp_path):
    ns = _load_resolver()
    decoy = tmp_path / "mydrive_colab"
    decoy.mkdir()  # exists but empty: the Neo-account decoy
    shortcut = _qualifying_colab(tmp_path / "shortcut_colab")
    assert ns["resolve_colab_dir"](environ={},
                                   candidates=[decoy, shortcut]) == shortcut


def test_resolver_mydrive_wins_when_it_qualifies(tmp_path):
    ns = _load_resolver()
    mydrive = _qualifying_colab(tmp_path / "mydrive_colab")
    shortcut = _qualifying_colab(tmp_path / "shortcut_colab")
    assert ns["resolve_colab_dir"](environ={},
                                   candidates=[mydrive, shortcut]) == mydrive


def test_resolver_env_override_and_fallthrough(tmp_path):
    ns = _load_resolver()
    direct = _qualifying_colab(tmp_path / "elsewhere" / "colab")
    mydrive = _qualifying_colab(tmp_path / "mydrive_colab")
    assert ns["resolve_colab_dir"](environ={"REALITY_COLAB_DIR": str(direct)},
                                   candidates=[mydrive]) == direct
    # A set-but-empty REALITY_COLAB_DIR does not qualify; fall through.
    empty = tmp_path / "empty_env"
    empty.mkdir()
    assert ns["resolve_colab_dir"](environ={"REALITY_COLAB_DIR": str(empty)},
                                   candidates=[mydrive]) == mydrive
    root = tmp_path / "drive_root"
    want = _qualifying_colab(root / "InfoDiffusion_archive" / "colab")
    assert ns["resolve_colab_dir"](
        environ={"REALITY_COLAB_DRIVE_ROOT": str(root)},
        candidates=[tmp_path / "missing"]) == want


def test_resolver_raises_listing_tried_paths(tmp_path):
    ns = _load_resolver()
    a, b = tmp_path / "a_colab", tmp_path / "b_colab"
    a.mkdir()  # decoy: exists, no markers
    with pytest.raises(FileNotFoundError) as excinfo:
        ns["resolve_colab_dir"](environ={"REALITY_COLAB_DIR": str(b)},
                                candidates=[a])
    msg = str(excinfo.value)
    assert str(a) in msg and str(b) in msg
    assert "outputs/ar_text" in msg


def test_resolver_default_candidates_cover_shortcut_roots():
    ns = _load_resolver()
    defaults = ns["_default_colab_candidates"]()
    assert ns["MYDRIVE_COLAB"] in defaults
    assert defaults[0] == ns["MYDRIVE_COLAB"]
    # The shortcut mount roots are enumerated in the resolver source.
    src = NB_PATH.read_text(encoding="utf-8")
    decoded = "\n".join(_nb_cells())
    for needle in ("/content/drive/Shareddrives",
                   "/content/drive/.shortcut-targets-by-id",
                   "REALITY_COLAB_DIR"):
        assert needle in decoded
    assert src  # notebook JSON valid (read above)


def test_notebook_resolver_called_and_no_hardcoded_drive_path():
    decoded_cells = _nb_cells()
    joined = "\n".join(decoded_cells)
    assert "DRIVE_COLAB = resolve_colab_dir()" in joined
    for src in decoded_cells:
        for line in src.splitlines():
            if "/content/drive/MyDrive/InfoDiffusion_archive/colab" in line:
                assert "MYDRIVE_COLAB = " in line, line

