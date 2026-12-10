"""T-313 L4 queue job: profile selection, funded memory plan on a 23 GB
card, arg parsing, todo ordering/resume/STOP, and the __main__ guard.
No GPU, no Colab, no network: the job script's pure helpers plus the
shared profile machinery in ar_extract_vllm. The bonsai section covers
``--model bonsai`` (llama.cpp slot/KV math, server argv, provenance,
per-model dirs) the same way, still with no GPU or network."""
import importlib.util
import py_compile
import subprocess
import sys
from pathlib import Path

import pytest

from reality_engine.ingestion import ar_extract_vllm as ext

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "reality_engine" / "colab" / "jobs" / "ar_extract_l4.py"
GB = 10 ** 9
L4_TOTAL = 23 * GB


def _load_job_module():
    spec = importlib.util.spec_from_file_location("ar_extract_l4_job", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


job = _load_job_module()


# --- profile selection -------------------------------------------------------

def test_l4_profile_config(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    cfg = ext.profile_config("l4")
    assert cfg["profile"] == "l4"
    assert cfg["model_id"] == "Qwen/Qwen3-14B-AWQ"
    assert cfg["dtype"] == "half"
    assert cfg["kv_cache_dtype"] == "float16"
    assert cfg["reader"] == "ar-extract-vllm-l4"
    assert cfg["read_gateway"] == "colab-l4"
    assert cfg["prompt_fp"] == f"ar_vllm_extract:{cfg['fingerprint']}"
    assert cfg["fingerprint"] == ext.fingerprint_for_profile("l4")
    assert ext.prompt_fp_for("l4") == cfg["prompt_fp"]


def test_l4_fingerprint_distinct_and_env_override(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    fp_l4 = ext.fingerprint_for_profile("l4")
    assert fp_l4 != ext.fingerprint_for_profile("a100")
    assert fp_l4 != ext.fingerprint_for_profile("t4")
    monkeypatch.setenv("AR_EXTRACT_L4_MODEL_ID", "Qwen/Qwen3-8B-AWQ")
    assert ext.effective_l4_model_id() == "Qwen/Qwen3-8B-AWQ"
    assert ext.fingerprint_for_profile("l4") != fp_l4
    assert ext.profile_config("l4")["model_id"] == "Qwen/Qwen3-8B-AWQ"


def test_a100_fingerprint_unchanged_by_l4_block():
    assert ext.fingerprint_for_profile("a100") == "b98e2040f678"
    assert ext.profile_config("a100")["fingerprint"] == "b98e2040f678"


def test_qwen14b_fingerprint_unchanged_by_bonsai_block(monkeypatch):
    # The qwen14b default (profile l4) must stay byte-identical now that
    # --model bonsai exists beside it (pinned at 08204f88's value).
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    assert ext.fingerprint_for_profile("l4") == "249ba29e39c3"
    assert ext.profile_config("l4")["fingerprint"] == "249ba29e39c3"
    assert ext.prompt_fp_for("l4") == "ar_vllm_extract:249ba29e39c3"


# --- funded memory plan: 23 GB card at 16 / 12 / 8 GB free -------------------

def _head_tokens():
    import math
    return math.ceil(len(ext.USER_TEMPLATE_HEAD) / ext.T4_CHARS_PER_TOKEN)


def test_l4_memory_plan_16gb_free_ok_and_funded(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    plan = ext.l4_memory_plan(L4_TOTAL, 16 * GB)
    assert plan["ok"] and plan["reason"] == ""
    # ~7 GiB stays free for OCR above the vLLM budget.
    assert plan["budget_bytes"] <= L4_TOTAL - ext.L4_OCR_RESERVE_BYTES
    assert ext.L4_OCR_RESERVE_BYTES == 7 * 1024 ** 3
    assert 0 < plan["gpu_memory_utilization"] <= 0.95
    # Serving length is what the funded pool holds, never more.
    assert plan["max_model_len"] <= plan["kv_pool_tokens"]
    assert plan["max_model_len"] <= ext.L4_MAX_MODEL_LEN
    # Chunk + head + completion fit the capped length.
    need = (_head_tokens() + ext.L4_MAX_TOKENS
            + plan["max_request_chars"] / ext.T4_CHARS_PER_TOKEN)
    assert need <= plan["max_model_len"] + 1
    assert plan["max_request_chars"] <= ext.L4_MAX_REQUEST_CHARS


def test_l4_memory_plan_12gb_free_refuses_14b_funds_8b(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    plan = ext.l4_memory_plan(L4_TOTAL, 12 * GB)
    assert not plan["ok"] and "cannot fund" in plan["reason"]
    assert "AR_EXTRACT_L4_MODEL_ID" in plan["reason"]
    assert plan["gpu_memory_utilization"] == 0.0
    small = ext.l4_memory_plan(L4_TOTAL, 12 * GB,
                               model_id="Qwen/Qwen3-8B-AWQ")
    assert small["ok"]
    assert small["max_model_len"] <= small["kv_pool_tokens"]


def test_l4_memory_plan_8gb_free_refuses_both(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    assert not ext.l4_memory_plan(L4_TOTAL, 8 * GB)["ok"]
    assert not ext.l4_memory_plan(L4_TOTAL, 8 * GB,
                                  model_id="Qwen/Qwen3-8B-AWQ")["ok"]


def test_l4_gpu_precondition():
    ok, _ = ext.check_l4_gpu("NVIDIA L4", 8, 9)
    assert ok
    for name, major, minor in [("Tesla T4", 7, 5), ("NVIDIA A100", 8, 0),
                               ("NVIDIA L4", 8, 6), ("", 0, 0)]:
        refused, why = ext.check_l4_gpu(name, major, minor)
        assert not refused and "l4" in why.lower()


# --- arg parsing --------------------------------------------------------------

def test_job_arg_parsing_defaults_and_flags():
    args = job.parse_args([])
    assert args.model == "qwen14b"
    assert args.mode == "trial" and args.docs is None
    assert args.order == "priority" and args.doc_ids is None
    args = job.parse_args(["--mode", "bulk", "--docs", "40", "--reverse"])
    assert args.mode == "bulk" and args.docs == 40 and args.order == "reverse"
    args = job.parse_args(["--mode", "trial", "--docs", "5",
                           "--doc-ids", "ids.txt", "--order", "reverse"])
    assert args.doc_ids == "ids.txt" and args.order == "reverse"
    with pytest.raises(SystemExit):
        job.parse_args(["--mode", "smoke"])


def test_job_output_and_marker_paths(tmp_path):
    colab = tmp_path / "colab"
    # Per-model folders: the two smoke runs never mix.
    assert job.output_dir_for(colab, "trial").name == "qwen14b"
    assert job.output_dir_for(colab, "trial").parent.name == "ar_extract_l4_trial"
    assert job.output_dir_for(colab, "bulk", "bonsai") == (
        colab / "outputs" / "ar_extract_l4" / "bonsai")
    assert job.grade_marker_for(colab) == (
        colab / "outputs" / "ar_extract_l4" / "qwen14b" / "GRADE_PASS_L4.json")
    assert job.grade_marker_for(colab, "bonsai").parent.name == "bonsai"


# --- todo selection: priority order, resume, reverse, doc-ids -----------------

def _doc(doc_id, priority):
    return {"doc_id": doc_id, "priority": priority, "pages": {1: "text"}}


def test_select_todo_priority_first_and_done_skipped():
    docs = [_doc("p2", 2), _doc("p0b", 0), _doc("p0a", 0), _doc("p1", 1)]
    todo = job.select_todo(docs, {"p0a"}, mode="bulk",
                           has_candidates=lambda d: True)
    assert [d["doc_id"] for d in todo] == ["p0b", "p1", "p2"]


def test_select_todo_reverse_is_disjoint_tail_first():
    docs = [_doc("a", 0), _doc("b", 0), _doc("c", 1), _doc("d", 2)]
    front = [d["doc_id"] for d in job.select_todo(
        docs, set(), mode="bulk", limit=2, has_candidates=lambda d: True)]
    back = [d["doc_id"] for d in job.select_todo(
        docs, set(), mode="bulk", limit=2, reverse=True,
        has_candidates=lambda d: True)]
    assert front == ["a", "b"] and back == ["d", "c"]
    assert not set(front) & set(back)


def test_select_todo_trial_caps_and_candidate_filter():
    docs = [_doc(f"d{i}", 0) for i in range(6)]
    has = lambda d: d["doc_id"] not in {"d1", "d3"}  # noqa: E731
    todo = job.select_todo(docs, set(), mode="trial", has_candidates=has)
    assert [d["doc_id"] for d in todo] == ["d0", "d2", "d4", "d5"][:5]
    assert len(todo) == 4  # candidates only, under the default cap of 5
    capped = job.select_todo(docs, set(), mode="trial", limit=2,
                             has_candidates=has)
    assert [d["doc_id"] for d in capped] == ["d0", "d2"]


def test_select_todo_doc_ids_filter_and_file_reading(tmp_path):
    docs = [_doc("a", 0), _doc("b", 1), _doc("c", 2)]
    assert [d["doc_id"] for d in job.select_todo(
        docs, set(), mode="bulk", only_ids=["c", "a"],
        has_candidates=lambda d: True)] == ["a", "c"]
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text("a\n\n# comment\nc\n", encoding="utf-8")
    assert job.read_doc_ids(ids_file) == ["a", "c"]


# --- colab dir resolution, STOP file, entry guard ------------------------------

def test_resolve_colab_dir_skips_decoy(tmp_path):
    real = tmp_path / "real" / "colab"
    (real / "outputs" / "ar_text").mkdir(parents=True)
    decoy = tmp_path / "decoy"
    decoy.mkdir()
    env = {"REALITY_COLAB_DIR": str(real)}
    assert job.resolve_colab_dir(env, candidates=[decoy]) == real
    env = {}
    assert job.resolve_colab_dir(env, candidates=[decoy, real]) == real
    with pytest.raises(FileNotFoundError):
        job.resolve_colab_dir(env, candidates=[decoy])


def test_stop_file_honoured_via_output_dir(tmp_path):
    colab = tmp_path / "colab"
    out = job.output_dir_for(colab, "trial")
    out.mkdir(parents=True)
    assert not ext.stop_requested(out / "STOP")
    (out / "STOP").touch()
    assert ext.stop_requested(out / "STOP")


def test_job_script_compiles_and_import_is_side_effect_free(tmp_path):
    py_compile.compile(str(SCRIPT), doraise=True)
    src = SCRIPT.read_text(encoding="utf-8")
    assert 'if __name__ == "__main__":' in src
    proc = subprocess.run(
        [sys.executable, "-c",
         "import importlib.util, sys; "
         f"s = importlib.util.spec_from_file_location('j', r'{SCRIPT}'); "
         "m = importlib.util.module_from_spec(s); s.loader.exec_module(m); "
         "print('IMPORTED')"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == "IMPORTED"
    assert not list(tmp_path.rglob("heartbeat.json"))


# --- bonsai profile (--model bonsai, stock llama.cpp) -------------------------

def test_bonsai_profile_config():
    cfg = ext.profile_config("bonsai")
    assert cfg["profile"] == "bonsai"
    assert cfg["model_id"] == "prism-ml/Ternary-Bonsai-27B-gguf:Q2_0"
    assert cfg["model_name"] == cfg["model_id"]
    assert cfg["quant"] == "Q2_0"
    assert cfg["engine"] == "llama.cpp"
    assert cfg["llama_cpp_tag"] == ext.BONSAI_LLAMA_CPP_TAG
    assert ext.BONSAI_LLAMA_CPP_TAG == "b11556"  # pinned; Q2_0 needs >= b11556
    assert cfg["reader"] == "ar-extract-bonsai-l4"
    assert cfg["read_gateway"] == "llama.cpp"
    assert ext.BONSAI_LLAMA_CPP_TAG in cfg["read_harness"]
    assert cfg["fingerprint"] == ext.fingerprint_for_profile("bonsai")
    assert cfg["prompt_fp"] == f"ar_vllm_extract:{cfg['fingerprint']}"
    assert ext.prompt_fp_for("bonsai") == cfg["prompt_fp"]
    for other in ("a100", "t4", "l4"):
        assert cfg["fingerprint"] != ext.fingerprint_for_profile(other)
    assert job.profile_for_model("bonsai") == "bonsai"
    assert job.profile_for_model("qwen14b") == "l4"
    with pytest.raises(ValueError):
        job.profile_for_model("qwen32b")


def test_bonsai_memory_plan_16gb_free_one_full_slot():
    plan = ext.bonsai_memory_plan(L4_TOTAL, 16 * GB)
    assert plan["ok"] and plan["reason"] == ""
    assert plan["quant"] == "Q2_0"
    assert plan["llama_cpp_tag"] == "b11556"
    # Same funded budget shape as L4: ~7 GiB stays free for OCR.
    assert plan["budget_bytes"] <= L4_TOTAL - ext.L4_OCR_RESERVE_BYTES
    # One desired slot (head + 40,000-char chunk + completion) fits whole.
    assert plan["slots"] == 1
    assert plan["per_slot_ctx"] == plan["desired_slot_ctx"]
    assert plan["total_ctx"] == plan["slots"] * plan["per_slot_ctx"]
    assert plan["max_request_chars"] == ext.BONSAI_MAX_REQUEST_CHARS == 40000


def test_bonsai_memory_plan_12gb_free_shrunk_single_slot():
    plan = ext.bonsai_memory_plan(L4_TOTAL, 12 * GB)
    assert plan["ok"]
    assert plan["slots"] == 1
    assert plan["per_slot_ctx"] < plan["desired_slot_ctx"]
    assert ext.T4_MIN_CHUNK_CHARS <= plan["max_request_chars"] < 40000
    # Head + chunk + completion fit the funded slot.
    import math
    need = (_head_tokens() + ext.BONSAI_MAX_TOKENS
            + math.ceil(plan["max_request_chars"] / ext.T4_CHARS_PER_TOKEN))
    assert need <= plan["per_slot_ctx"]


def test_bonsai_memory_plan_8gb_free_refuses_honestly():
    plan = ext.bonsai_memory_plan(L4_TOTAL, 8 * GB)
    assert not plan["ok"] and "cannot fund" in plan["reason"]
    assert "OCR" in plan["reason"]
    assert plan["slots"] == 0 and plan["total_ctx"] == 0


def test_bonsai_memory_plan_invariants_across_free_levels():
    for free_gb in (20, 16, 14, 12, 10):
        plan = ext.bonsai_memory_plan(L4_TOTAL, free_gb * GB)
        assert plan["ok"], plan["reason"]
        assert 1 <= plan["slots"] <= ext.BONSAI_MAX_SLOTS
        assert plan["per_slot_ctx"] <= ext.BONSAI_MAX_SLOT_CTX
        assert plan["total_ctx"] == plan["slots"] * plan["per_slot_ctx"]
        # Allocated KV never exceeds the funded pool.
        assert plan["total_ctx"] <= plan["kv_pool_tokens"]
        assert plan["max_request_chars"] <= ext.BONSAI_MAX_REQUEST_CHARS


def test_bonsai_server_command_line():
    plan = ext.bonsai_memory_plan(L4_TOTAL, 16 * GB)
    cmd = ext.bonsai_server_command(
        "/opt/llama-server", "/models/bonsai-q2_0.gguf",
        total_ctx=plan["total_ctx"], slots=plan["slots"], port=18081)
    assert cmd[0] == "/opt/llama-server"
    opts = dict(zip(cmd[1::2], cmd[2::2]))
    assert opts["--model"] == "/models/bonsai-q2_0.gguf"
    assert opts["--host"] == "127.0.0.1"  # loopback only
    assert opts["--port"] == "18081"
    assert opts["--ctx-size"] == str(plan["total_ctx"])
    assert opts["--parallel"] == str(plan["slots"])
    assert opts["--gpu-layers"] == "999"
    assert opts["--alias"] == "prism-ml/Ternary-Bonsai-27B-gguf:Q2_0"
    with pytest.raises(ValueError):
        ext.bonsai_server_command("x", "y", total_ctx=0, slots=1)
    with pytest.raises(ValueError):
        ext.bonsai_memory_plan(L4_TOTAL, 16 * GB, max_slots=0)


def test_bonsai_provenance_on_validated_row():
    cfg = ext.profile_config("bonsai")
    doc = {"doc_id": "500238|2019|5002380319", "scripcode": "500238",
           "year": "2019", "file_key": "5002380319", "isin": "INE000A01001",
           "symbol": "WHIRLPOOL", "published_date": "2019-09-03",
           "published_at": "", "pdf_url": "https://example.invalid/x.pdf",
           "priority": 0,
           "pages": {10: "Revenue from operations 1,234.56 987.65"},
           "page_methods": {10: "text_layer"}}
    raw = [{"measure": "revenue_from_operations",
            "printed_label": "Revenue from operations",
            "value_text": "1,234.56", "page": 10,
            "snippet": "Revenue from operations 1,234.56 987.65",
            "unit": "Rs Lakhs", "scale": "in lakhs",
            "period": "Year ended 31-03-2019", "period_kind": "current_year",
            "basis": "standalone", "basis_source": "Standalone P&L",
            "entity_scope": "company", "segment": "",
            "statement": "pnl", "table_or_text": "table",
            "period_end_date": "2019-03-31", "period_end_date_reason": "",
            "fiscal_year_end": "03-31"}]
    rows, dropped = ext.validate_rows(
        raw, doc, model_version="deadbeef" * 8, extract_run_id="llama-bonsai-test",
        extracted_at="2026-12-10T00:00:00Z", reader=cfg["reader"],
        read_gateway=cfg["read_gateway"], read_harness=cfg["read_harness"],
        model_name=cfg["model_name"], fp_override=cfg["prompt_fp"])
    assert dropped == {}
    (row,) = rows
    assert row["reader"] == "ar-extract-bonsai-l4"
    assert row["read_gateway"] == "llama.cpp"
    assert row["read_model"] == (
        "llama.cpp/prism-ml/Ternary-Bonsai-27B-gguf:Q2_0")
    assert row["model_name"] == "prism-ml/Ternary-Bonsai-27B-gguf:Q2_0"
    assert row["prompt_fp"] == cfg["prompt_fp"]
    assert "b11556" in row["read_harness"]


def test_job_parses_bonsai_model_flag():
    args = job.parse_args(["--model", "bonsai", "--mode", "trial"])
    assert args.model == "bonsai" and args.mode == "trial"
    with pytest.raises(SystemExit):
        job.parse_args(["--model", "qwen32b"])


def test_bonsai_job_refuses_cleanly_without_shards(tmp_path):
    # Dry path (no GPU/network reached): empty colab dir -> rc 2 with a
    # refused heartbeat in the per-model trial folder.
    colab = tmp_path / "colab"
    colab.mkdir()
    assert job.main(["--model", "bonsai", "--colab-dir", str(colab)]) == 2
    hb = colab / "outputs" / "ar_extract_l4_trial" / "bonsai" / "heartbeat.json"
    assert hb.is_file()
    import json
    state = json.loads(hb.read_text(encoding="utf-8"))
    assert state["state"] == "refused"
    assert state["model"] == "bonsai" and state["profile"] == "bonsai"


def test_smoke_doc_ids_file_has_five_p0_docs():
    path = REPO / "reality_engine" / "colab" / "jobs" / "ar_l4_smoke_docs.txt"
    ids = job.read_doc_ids(path)
    assert len(ids) == 5
    assert len(set(ids)) == 5
    for doc_id in ids:  # scripcode|year|file_key
        assert doc_id.count("|") == 2
