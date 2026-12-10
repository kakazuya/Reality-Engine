"""T-313 L4 queue job: profile selection, funded memory plan on a 23 GB
card, arg parsing, todo ordering/resume/STOP, and the __main__ guard.
No GPU, no Colab, no network: the job script's pure helpers plus the
shared profile machinery in ar_extract_vllm."""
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
    assert job.output_dir_for(colab, "trial").name == "ar_extract_l4_trial"
    assert job.output_dir_for(colab, "bulk").name == "ar_extract_l4"
    assert job.grade_marker_for(colab) == (
        colab / "outputs" / "ar_extract_l4" / "GRADE_PASS_L4.json")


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
