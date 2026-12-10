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
    assert cfg["fingerprint"] == ext.prompt_fingerprint()
    assert cfg["prompt_fp"] == ext.prompt_fp()
    assert ext.fingerprint_for_profile("a100") == ext.prompt_fingerprint()


def test_profile_config_t4_second_reader(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    cfg = ext.profile_config("t4")
    assert cfg["model_id"] == "Qwen/Qwen3-14B-AWQ"
    assert cfg["dtype"] == "half" and cfg["kv_cache_dtype"] == "fp16"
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
        ext.profile_config("l4")
    with pytest.raises(ValueError):
        ext.fingerprint_for_profile("l4")


# --- memory plan and GPU precondition -----------------------------------------

def test_t4_memory_plan_ok_and_capped(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_T4_MODEL_ID", raising=False)
    plan = ext.t4_memory_plan(T4_TOTAL, 14_800_000_000)
    assert plan["ok"] and plan["reason"] == ""
    assert plan["budget_bytes"] <= ext.T4_MAX_VLLM_BYTES
    assert plan["budget_bytes"] <= T4_TOTAL - ext.T4_OCR_RESERVE_BYTES
    assert 0 < plan["gpu_memory_utilization"] <= 0.95
    assert plan["kv_est_bytes"] == plan["budget_bytes"] - plan["weights_est_bytes"] > 0


def test_t4_memory_plan_refuses_low_free_8b_fits():
    low = ext.t4_memory_plan(T4_TOTAL, 6 * GB)
    assert not low["ok"] and low["gpu_memory_utilization"] == 0.0
    assert "Qwen/Qwen3-8B-AWQ" in low["reason"]
    assert not ext.t4_memory_plan(T4_TOTAL, 9 * GB)["ok"]  # 14B needs ~12 GB free
    small = ext.t4_memory_plan(T4_TOTAL, 9 * GB, model_id="Qwen/Qwen3-8B-AWQ")
    assert small["ok"] and small["kv_est_bytes"] > 0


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
    assert 'dtype=T4_DTYPE' in script and "max_request_chars=T4_MAX_REQUEST_CHARS" in script

