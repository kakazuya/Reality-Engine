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


def test_l4_memory_plan_16gb_free_14b_and_8b_fund(monkeypatch):
    # KV margin fix 3 (measured weights): at the 23 GB test convention
    # 16 GB free funds 13,312 tokens for the 14B (chunk 22,408 chars);
    # the 8B funds the full ceiling.
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    plan = ext.l4_memory_plan(L4_TOTAL, 16 * GB)
    assert plan["ok"] and plan["reason"] == ""
    assert plan["kv_pool_tokens"] == 13312
    assert plan["max_model_len"] == 13312
    assert plan["max_request_chars"] == 22408
    small = ext.l4_memory_plan(L4_TOTAL, 16 * GB,
                               model_id="Qwen/Qwen3-8B-AWQ")
    assert small["ok"] and small["reason"] == ""
    # ~7 GiB stays free for OCR above the vLLM budget.
    assert small["budget_bytes"] <= L4_TOTAL - ext.L4_OCR_RESERVE_BYTES
    assert ext.L4_OCR_RESERVE_BYTES == 7 * 1024 ** 3
    assert 0 < small["gpu_memory_utilization"] <= 0.95
    # Serving length is what the funded pool holds, never more.
    assert small["max_model_len"] <= small["kv_pool_tokens"]
    assert small["max_model_len"] <= ext.L4_MAX_MODEL_LEN
    # Chunk + head + completion fit the capped length.
    need = (_head_tokens() + ext.L4_MAX_TOKENS
            + small["max_request_chars"] / ext.T4_CHARS_PER_TOKEN)
    assert need <= small["max_model_len"] + 1
    assert small["max_request_chars"] <= ext.L4_MAX_REQUEST_CHARS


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


# --- shard index + scoped startup (T-313 follow-up) ---------------------------
# Temp-folder fixture only: tiny parquet shards standing in for the Drive
# corpus. Proves the index builds once and is reused, that a changed
# shard invalidates it, that scoped loads open only matching shards,
# and that requested docs without shards are reported (log + heartbeat).

def _write_shard(path, doc_pages, *, method="text_layer"):
    """doc_pages: [(doc_id, page, text)] -> minimal text-shard parquet."""
    import zlib

    import pyarrow as pa
    import pyarrow.parquet as pq

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    cols = {
        "doc_id": [], "scripcode": [], "year": [], "file_key": [],
        "isin": [], "symbol": [], "page": [], "text_zlib": [],
        "method": [], "published_date": [], "published_at": [], "pdf_url": [],
    }
    for doc_id, page, text in doc_pages:
        scrip, year, fk = doc_id.split("|")
        cols["doc_id"].append(doc_id)
        cols["scripcode"].append(scrip)
        cols["year"].append(year)
        cols["file_key"].append(fk)
        cols["isin"].append("INE000A01001")
        cols["symbol"].append("AAA")
        cols["page"].append(int(page))
        cols["text_zlib"].append(zlib.compress(text.encode("utf-8")))
        cols["method"].append(method)
        cols["published_date"].append("2019-09-03")
        cols["published_at"].append("")
        cols["pdf_url"].append("https://example.invalid/x.pdf")
    table = pa.table({
        "doc_id": pa.array(cols["doc_id"], type=pa.string()),
        "scripcode": pa.array(cols["scripcode"], type=pa.string()),
        "year": pa.array(cols["year"], type=pa.string()),
        "file_key": pa.array(cols["file_key"], type=pa.string()),
        "isin": pa.array(cols["isin"], type=pa.string()),
        "symbol": pa.array(cols["symbol"], type=pa.string()),
        "page": pa.array(cols["page"], type=pa.int64()),
        "text_zlib": pa.array(cols["text_zlib"], type=pa.binary()),
        "method": pa.array(cols["method"], type=pa.string()),
        "published_date": pa.array(cols["published_date"], type=pa.string()),
        "published_at": pa.array(cols["published_at"], type=pa.string()),
        "pdf_url": pa.array(cols["pdf_url"], type=pa.string()),
    })
    pq.write_table(table, path)
    return path


_FIN_TEXT = ("Statement of Profit and Loss Balance Sheet Cash Flow Statement "
             "Revenue from Operations Total Income Profit Before Tax "
             "Profit After Tax Total Assets Total Equity Borrowings")


def _enum_shards(colab: Path):
    out = []
    for name in ("ar_text", "ar_ocr"):
        directory = colab / "outputs" / name
        if directory.is_dir():
            out.extend(sorted(directory.rglob("shard_*.parquet")))
    return out


def test_shard_index_built_once_then_reused(tmp_path):
    pytest.importorskip("pyarrow")
    colab = tmp_path / "colab"
    doc_a, doc_b, doc_c = "111|2019|1110319", "222|2020|2220320", "333|2020|3330320"
    _write_shard(colab / "outputs/ar_text/shard_00001.parquet",
                 [(doc_a, 1, _FIN_TEXT), (doc_a, 2, "second page"),
                  (doc_c, 1, _FIN_TEXT)])
    _write_shard(colab / "outputs/ar_ocr/shard_00002.parquet",
                 [(doc_b, 1, _FIN_TEXT)], method="ocr_doctr")
    paths = _enum_shards(colab)
    logs = []
    doc_to_shards, index_path = job.ensure_shard_index(paths, colab, logs.append)
    assert index_path == colab / "outputs" / "_doc_shard_index.parquet"
    assert index_path.is_file()
    assert set(doc_to_shards) == {doc_a, doc_b, doc_c}
    assert job.shards_for_doc_ids(doc_to_shards, [doc_a]) == {
        "outputs/ar_text/shard_00001.parquet"}
    assert job.shards_for_doc_ids(doc_to_shards, [doc_a, doc_b]) == {
        "outputs/ar_text/shard_00001.parquet",
        "outputs/ar_ocr/shard_00002.parquet"}
    assert job.missing_doc_ids(doc_to_shards,
                               [doc_a, "999|2020|nope", "999|2020|nope"]) == [
        "999|2020|nope"]
    before = index_path.stat()
    logs.clear()
    again, _ = job.ensure_shard_index(paths, colab, logs.append)
    assert again == doc_to_shards
    assert any("reused" in line for line in logs)
    after = index_path.stat()  # untouched: same file, not rewritten
    assert (after.st_mtime_ns, after.st_size) == (before.st_mtime_ns,
                                                  before.st_size)


def test_shard_index_invalidates_when_shard_changes(tmp_path):
    pytest.importorskip("pyarrow")
    colab = tmp_path / "colab"
    doc_a, doc_d = "111|2019|1110319", "444|2020|4440320"
    shard = _write_shard(colab / "outputs/ar_text/shard_00001.parquet",
                         [(doc_a, 1, _FIN_TEXT)])
    logs = []
    job.ensure_shard_index(_enum_shards(colab), colab, logs.append)
    index_path = job.shard_index_path(colab)
    before = index_path.stat()
    # Rewrite the shard with an extra doc: size (and mtime) change.
    _write_shard(shard, [(doc_a, 1, _FIN_TEXT), (doc_d, 1, _FIN_TEXT + " extra")])
    doc_to_shards, _ = job.ensure_shard_index(_enum_shards(colab), colab,
                                              logs.append)
    assert doc_d in doc_to_shards
    assert any("stale" in line or "built" in line for line in logs)
    assert index_path.stat().st_size != before.st_size or \
        index_path.stat().st_mtime_ns != before.st_mtime_ns


def test_docs_from_shards_doc_ids_filter_scopes_read(tmp_path):
    pytest.importorskip("pyarrow")
    doc_a, doc_c = "111|2019|1110319", "333|2020|3330320"
    shard = _write_shard(tmp_path / "shard_00001.parquet",
                         [(doc_a, 1, _FIN_TEXT), (doc_a, 2, "second page"),
                          (doc_c, 1, _FIN_TEXT)])
    scoped = ext.docs_from_shards([shard], doc_ids={doc_a})
    assert [d["doc_id"] for d in scoped] == [doc_a]
    assert set(scoped[0]["pages"]) == {1, 2}
    full = ext.docs_from_shards([shard])  # default behaviour unchanged
    assert {d["doc_id"] for d in full} == {doc_a, doc_c}


def test_job_scoped_run_reports_missing_docs_in_heartbeat(tmp_path):
    pytest.importorskip("pyarrow")
    pytest.importorskip("torch")  # main() reaches the GPU preflight
    colab = tmp_path / "colab"
    doc_a, doc_missing = "111|2019|1110319", "999|2020|missing9"
    _write_shard(colab / "outputs/ar_text/shard_00001.parquet",
                 [(doc_a, 1, _FIN_TEXT), ("222|2020|2220320", 1, _FIN_TEXT)])
    ids_file = tmp_path / "ids.txt"
    ids_file.write_text(f"{doc_a}\n{doc_missing}\n", encoding="utf-8")
    rc = job.main(["--model", "bonsai", "--colab-dir", str(colab),
                   "--doc-ids", str(ids_file), "--mode", "trial"])
    # No L4 here: the GPU preflight refuses (rc 2) — but only after the
    # scoped load, so the run must already show the missing doc.
    assert rc == 2
    assert job.shard_index_path(colab).is_file()
    hb = colab / "outputs/ar_extract_l4_trial/bonsai/heartbeat.json"
    import json
    state = json.loads(hb.read_text(encoding="utf-8"))
    assert state["state"] == "refused"
    assert state["missing_doc_ids"] == [doc_missing]
    assert state["missing_doc_count"] == 1
    run_log = (colab / "outputs/ar_extract_l4_trial/bonsai/run_log.txt"
               ).read_text(encoding="utf-8")
    assert f"missing text shard for requested doc_id: {doc_missing}" in run_log
    assert "scoped load: 2 requested doc(s) in 1 shard(s) of 1" in run_log


# --- KV margin fix + --max-model-len + llama build (T-313 follow-up 3) ----------

def test_l4_plan_measured_failure_case_funds_under_vllm_ceiling(monkeypatch):
    # The twice-failed smoke inputs: free 16.23 GB, util 0.6634 (total
    # chosen so budget/total reproduces it). Round 1 funded 24,393
    # (needed 3.73 GiB, 3.52 GiB available, ceiling 23,040); round 2
    # funded 18,944 (needed 2.89 GiB, 2.49 GiB available, vLLM estimate
    # 16,320 after keeping 1.6 GiB for activations + CUDA graphs).
    # Fix 3: measured weights 9.44 GiB + 0.69 GiB residual runtime (in
    # the entry; see module comment) + 2.0 GiB activation reserve +
    # 0.9x floor-256 must fund <= 16,320 and >= 14,000 at these inputs.
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    plan = ext.l4_memory_plan(23_650_000_000, 16_230_000_000)
    assert plan["ok"]
    assert plan["gpu_memory_utilization"] == pytest.approx(0.6634, abs=0.001)
    assert plan["activation_bytes"] == 2 * 1024 ** 3
    assert plan["weights_est_bytes"] == (int(9.44 * 1024 ** 3)
                                         + int(0.69 * 1024 ** 3))
    assert plan["kv_pool_raw_tokens"] == 16288
    assert 14000 <= plan["kv_pool_tokens"] == 14592 <= 16320
    assert 14000 <= plan["max_model_len"] == 14592 <= 16320
    assert plan["max_request_chars"] == 27528
    assert plan["kv_est_bytes"] == 14592 * 163840


def test_l4_max_model_len_cap_only_lowers_never_raises(monkeypatch):
    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    total, free = 23_650_000_000, 16_230_000_000
    # Cap above funded: funded length stands (never raised).
    assert ext.l4_memory_plan(total, free,
                              max_model_len_cap=23040)["max_model_len"] == 14592
    assert ext.l4_memory_plan(total, free,
                              max_model_len_cap=16384)["max_model_len"] == 14592
    # Cap below funded: length drops to the cap and chunk follows.
    capped = ext.l4_memory_plan(total, free, max_model_len_cap=9216)
    assert capped["ok"] and capped["max_model_len"] == 9216
    assert capped["max_request_chars"] == 6024
    # Cap below minimum viable: honest refusal.
    below = ext.l4_memory_plan(total, free, max_model_len_cap=8000)
    assert not below["ok"] and below["gpu_memory_utilization"] == 0.0
    with pytest.raises(ValueError):
        ext.l4_memory_plan(total, free, max_model_len_cap=0)


def test_chunk_head_completion_fit_at_funded_and_15000(monkeypatch):
    # Orchestrator check: chunk chars + prompt head + completion
    # budget fit inside max_model_len at the new funded value
    # (14,592 -> chunk 27,528 chars) and at 15,000 (chunk would be
    # 29,160 chars; a 15,000 cap still binds at the funded 14,592).
    import math

    monkeypatch.delenv("AR_EXTRACT_L4_MODEL_ID", raising=False)
    total, free = 23_650_000_000, 16_230_000_000
    head_chars = len(ext.USER_TEMPLATE_HEAD)

    def chunk_for(length):
        return min(int((length - ext.L4_MAX_TOKENS)
                       * ext.T4_CHARS_PER_TOKEN - head_chars),
                   ext.L4_MAX_REQUEST_CHARS)

    def fits(length, chunk):
        return (_head_tokens() + ext.L4_MAX_TOKENS
                + math.ceil(chunk / ext.T4_CHARS_PER_TOKEN) <= length)

    plan = ext.l4_memory_plan(total, free)
    assert plan["ok"] and plan["max_model_len"] == 14592
    assert plan["max_request_chars"] == 27528 == chunk_for(14592)
    assert fits(plan["max_model_len"], plan["max_request_chars"])
    capped = ext.l4_memory_plan(total, free, max_model_len_cap=15000)
    assert capped["max_model_len"] == 14592  # cap never raises above funded
    assert capped["max_request_chars"] == 27528
    assert chunk_for(15000) == 29160
    assert fits(15000, chunk_for(15000))


def test_job_max_model_len_flag_parsing():
    assert job.parse_args([]).max_model_len is None
    assert job.parse_args(["--max-model-len", "16384"]).max_model_len == 16384
    with pytest.raises(SystemExit):
        job.parse_args(["--max-model-len", "0"])
    with pytest.raises(SystemExit):
        job.parse_args(["--max-model-len", "-5"])


def test_bonsai_cmake_commands_server_only_sm89_ui_off():
    configure, build = job.bonsai_cmake_commands("src", "build",
                                                 "LLAMA_BUILD_UI")
    assert "-DGGML_CUDA=ON" in configure
    assert "-DCMAKE_CUDA_ARCHITECTURES=89" in configure
    assert "-DLLAMA_BUILD_UI=OFF" in configure
    assert "--target" in build and "llama-server" in build
    # Bounded parallelism (build fix 2): default -j4, never bare -j.
    assert "-j4" in build and "-j" not in build
    assert "-j2" in job.bonsai_cmake_commands("src", "build", None,
                                              jobs=2)[1]
    with pytest.raises(ValueError):
        job.bonsai_cmake_commands("src", "build", None, jobs=0)
    configure2, _ = job.bonsai_cmake_commands("src", "build", None)
    assert not any(a.startswith("-DLLAMA") and a.endswith("=OFF")
                   for a in configure2)
    # Build fix 3: BOTH b11556 switches pinned OFF (LLAMA_BUILD_UI
    # only skips npm; LLAMA_USE_PREBUILT_UI gates the HF download).
    configure3, _ = job.bonsai_cmake_commands(
        "src", "build", ("LLAMA_BUILD_UI", "LLAMA_USE_PREBUILT_UI"))
    assert "-DLLAMA_BUILD_UI=OFF" in configure3
    assert "-DLLAMA_USE_PREBUILT_UI=OFF" in configure3
    # Duplicates collapse to one flag each.
    configure4, _ = job.bonsai_cmake_commands(
        "src", "build", ["LLAMA_BUILD_UI", "LLAMA_BUILD_UI"])
    assert configure4.count("-DLLAMA_BUILD_UI=OFF") == 1


def test_job_build_jobs_flag_parsing():
    assert job.parse_args([]).build_jobs == 4
    assert job.parse_args(["--build-jobs", "2"]).build_jobs == 2
    with pytest.raises(SystemExit):
        job.parse_args(["--build-jobs", "0"])
    with pytest.raises(SystemExit):
        job.parse_args(["--build-jobs", "-1"])


def test_job_structured_output_flag_parsing():
    assert job.parse_args([]).no_structured_output is False
    assert job.parse_args(["--no-structured-output"]).no_structured_output is True


def test_bonsai_payload_structured_schema_on_and_off():
    msgs = [{"role": "user", "content": "x"}]
    on = job._bonsai_payload(msgs, 6144, structured=True)
    rf = on["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "ar_atoms"
    assert rf["json_schema"]["schema"] == ext.atom_json_schema()
    assert rf["json_schema"]["strict"] is True
    off = job._bonsai_payload(msgs, 6144, structured=False)
    assert "response_format" not in off
    assert off["max_tokens"] == 6144


def test_build_sampling_params_binding_fallbacks(monkeypatch):
    import types

    class FakeSP:
        def __init__(self, **kw):
            self.kw = kw

    class SOP:
        def __init__(self, json=None):
            self.json = json

    def install(with_sop):
        vllm_mod = types.ModuleType("vllm")
        vllm_mod.SamplingParams = FakeSP
        sp_mod = types.ModuleType("vllm.sampling_params")
        if with_sop:
            sp_mod.StructuredOutputsParams = SOP
        monkeypatch.setitem(sys.modules, "vllm", vllm_mod)
        monkeypatch.setitem(sys.modules, "vllm.sampling_params", sp_mod)

    # Modern vLLM (>=0.9): structured_outputs binding wins.
    install(with_sop=True)
    params, binding = job.build_sampling_params(structured=True)
    assert binding == "structured_outputs"
    assert isinstance(params.kw["structured_outputs"], SOP)
    assert params.kw["structured_outputs"].json == ext.atom_json_schema()
    assert params.kw["max_tokens"] == ext.L4_MAX_TOKENS
    # Legacy vLLM (<=0.8.x): no StructuredOutputsParams -> guided_json.
    install(with_sop=False)
    params2, binding2 = job.build_sampling_params(structured=True)
    assert binding2 == "guided_json"
    assert params2.kw["guided_json"] == ext.atom_json_schema()
    # Off: plain params, no schema anywhere.
    params3, binding3 = job.build_sampling_params(structured=False)
    assert binding3 == "off"
    assert params3.kw == {"temperature": ext.TEMPERATURE,
                         "max_tokens": ext.L4_MAX_TOKENS, "seed": 17}


def test_extract_error_lines_first20_in_order():
    lines = ["build started", "ERROR: bad thing", "progress 52%"]
    lines += [f"filler {i}" for i in range(5)]
    lines += [f"Killed worker {i}" for i in range(25)]
    lines += ["FaTaL: done"]
    got = job.extract_error_lines("\n".join(lines))
    assert len(got) == 20
    assert got[0] == "ERROR: bad thing"
    assert got[1] == "Killed worker 0"
    assert "FaTaL: done" not in got  # past the first 20 matches
    assert job.extract_error_lines("no problems here") == []
    assert job.extract_error_lines("one error", limit=1) == ["one error"]


def test_run_logged_to_file_writes_full_output_and_raises_with_errors(tmp_path, monkeypatch):
    import types

    def fake_run_factory(rc, output):
        def fake_run(cmd, stdout=None, stderr=None, text=None, timeout=None):
            return types.SimpleNamespace(returncode=rc, stdout=output)
        return fake_run

    logs = []
    path = tmp_path / "build_log.txt"
    filler = "\n".join(f"filler {i}" for i in range(60))
    output = f"nvcc fatal error: killed\n{filler}\n*** Error 1\n"
    monkeypatch.setattr(job.subprocess, "run", fake_run_factory(2, output))
    with pytest.raises(RuntimeError) as excinfo:
        job._run_logged_to_file(["cmake", "--build", "b"], logs.append, path)
    # Full output (not just the 40-line tail) is in the file.
    written = path.read_text(encoding="utf-8")
    assert "$ cmake --build b" in written
    assert "filler 0" in written and "filler 59" in written
    # Error lines reach both the raised message and the job log.
    assert "nvcc fatal error: killed" in str(excinfo.value)
    assert "*** Error 1" in str(excinfo.value)
    assert any("build error: nvcc fatal error" in line for line in logs)
    # Success path: rc 0 returns elapsed seconds and still writes.
    logs.clear()
    monkeypatch.setattr(job.subprocess, "run",
                        fake_run_factory(0, "all good\n"))
    seconds = job._run_logged_to_file(["cmake", "-S", "s"], logs.append, path)
    assert seconds >= 0
    assert "all good" in path.read_text(encoding="utf-8")


def test_select_prebuilt_asset_prefers_listed_ubuntu_cuda_x64():
    assets = [
        {"name": "llama-b1-bin-windows-x64.zip",
         "browser_download_url": "u-win"},
        {"name": "llama-b1-bin-ubuntu-x64.zip",
         "browser_download_url": "u-plain"},
        {"name": "llama-b1-bin-ubuntu-cuda12-arm64.zip",
         "browser_download_url": "u-arm"},
        {"name": "llama-b1-bin-ubuntu-cuda-x64.zip",
         "browser_download_url": "u-cuda"},
        {"name": "llama-b1-bin-ubuntu-cuda12-x64.zip",
         "browser_download_url": "u-cuda12"},
        {"name": "llama-b1-bin-macos-x64.zip",
         "browser_download_url": "u-mac"},
    ]
    assert job._select_prebuilt_asset(assets, "b1") == (
        "llama-b1-bin-ubuntu-cuda12-x64.zip", "u-cuda12")
    # Missing download URL is built from the tag/name.
    got = job._select_prebuilt_asset(
        [{"name": "llama-b9-bin-ubuntu-x64.zip"}], "b9")
    assert got[0] == "llama-b9-bin-ubuntu-x64.zip"
    assert got[1].endswith("/releases/download/b9/llama-b9-bin-ubuntu-x64.zip")
    # No guessed names: listings without an ubuntu zip yield None.
    assert job._select_prebuilt_asset([], "b1") is None
    assert job._select_prebuilt_asset(
        [{"name": "llama-b1-bin-windows-x64.zip",
          "browser_download_url": "u"}], "b1") is None
    assert job._select_prebuilt_asset(
        [{"name": "llama-b1-bin-ubuntu-x64.tar.gz",
          "browser_download_url": "u"}], "b1") is None


def test_ensure_llama_build_failure_reports_memory_and_build_log(tmp_path, monkeypatch):
    colab = tmp_path / "colab"
    localcache = tmp_path / "localcache"
    src = localcache / "src"
    src.mkdir(parents=True)
    (src / "CMakeLists.txt").write_text(
        'option(LLAMA_BUILD_UI "build the embedded Web UI" OFF)\n'
        'option(LLAMA_USE_PREBUILT_UI "use prebuilt UI" ON)\n',
        encoding="utf-8")
    monkeypatch.setattr(job.shutil, "which", lambda _name: None)
    monkeypatch.setattr(job, "_llama_cache_dir", lambda: localcache)
    downloads = []

    def _download(url, dest, log):
        downloads.append(url)
        raise AssertionError("no prebuilt asset listed - must not download")

    monkeypatch.setattr(job, "_download", _download)
    seen_cmds = []

    def _boom_build(cmd, log, path, timeout_s=0):
        seen_cmds.append(list(cmd))
        if "--build" in cmd:
            raise RuntimeError("build boom\nsome Error 1")
        return 0.0

    monkeypatch.setattr(job, "_run_logged_to_file", _boom_build)
    logs = []
    with pytest.raises(RuntimeError) as excinfo:
        job.ensure_llama_server(
            logs.append, colab, _runner=lambda cmd: (1, "boom"),
            build_jobs=2, _prebuilt_fetcher=lambda tag, log: [])
    msg = str(excinfo.value)
    assert "cmake build failed (-j2)" in msg and "build boom" in msg
    assert "free RAM:" in msg and "free VRAM:" in msg
    assert any("free RAM:" in line for line in logs)
    assert downloads == []  # no guessed prebuilt names are tried
    assert any("-j2" in cmd for cmd in seen_cmds)
    # Build fix 3: configure pins BOTH declared UI switches OFF.
    assert any("-DLLAMA_BUILD_UI=OFF" in cmd for cmd in seen_cmds)
    assert any("-DLLAMA_USE_PREBUILT_UI=OFF" in cmd for cmd in seen_cmds)
    build_log = (colab / "outputs" / "ar_extract_l4_trial" / "bonsai"
                 / "build_log.txt")
    assert build_log.is_file()  # truncated/created before the build
    assert "build_log.txt" in msg


def test_detect_ui_off_option_reads_tag_cmake(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "CMakeLists.txt").write_text(
        'option(LLAMA_BUILD_UI "build the embedded Web UI" OFF)\n',
        encoding="utf-8")
    assert job.detect_ui_off_option(src) == "LLAMA_BUILD_UI"
    (src / "CMakeLists.txt").write_text(
        'option(LLAMA_BUILD_WEBUI "x" ON)\n', encoding="utf-8")
    assert job.detect_ui_off_option(src) == "LLAMA_BUILD_WEBUI"
    (src / "CMakeLists.txt").write_text('option(OTHER "x" ON)\n',
                                        encoding="utf-8")
    assert job.detect_ui_off_option(src) is None


def test_detect_ui_off_options_pins_both_b11556_switches(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    # Exact b11556 top-level declarations (lines 137-138).
    (src / "CMakeLists.txt").write_text(
        'option(LLAMA_BUILD_UI        "llama: build the embedded Web UI for server"                                       OFF)\n'
        'option(LLAMA_USE_PREBUILT_UI "llama: use prebuilt UI from HF Bucket when available" ON)\n',
        encoding="utf-8")
    assert job.detect_ui_off_options(src) == (
        "LLAMA_BUILD_UI", "LLAMA_USE_PREBUILT_UI")
    assert job.detect_ui_off_option(src) == "LLAMA_BUILD_UI"
    (src / "CMakeLists.txt").write_text(
        'option(LLAMA_USE_PREBUILT_UI "x" ON)\n', encoding="utf-8")
    assert job.detect_ui_off_options(src) == ("LLAMA_USE_PREBUILT_UI",)
    (src / "CMakeLists.txt").write_text('option(OTHER "x" ON)\n',
                                        encoding="utf-8")
    assert job.detect_ui_off_options(src) == ()


def test_clean_stale_ui_dist_removes_partial_tree(tmp_path):
    build = tmp_path / "build"
    dist = build / "tools" / "ui" / "dist"
    dist.mkdir(parents=True)
    (dist / "index.html").write_text("<html></html>", encoding="utf-8")
    (dist / "bundle-deadbeef.js").write_text("x", encoding="utf-8")
    logs = []
    removed = job.clean_stale_ui_dist(build, logs.append)
    assert removed == dist
    assert not dist.exists()
    assert any("cleared stale UI dist" in line for line in logs)
    # Absent tree: no-op returning None, nothing raised.
    assert job.clean_stale_ui_dist(build, logs.append) is None


def test_binary_ok_requires_rc0_and_pinned_tag():
    assert job._binary_ok("x", "b11556", lambda cmd: (0, "version: 5917 (b11556)"))
    assert not job._binary_ok("x", "b11556", lambda cmd: (0, "version: 1 (b999)"))
    assert not job._binary_ok("x", "b11556", lambda cmd: (1, "b11556"))


def test_llama_drive_cache_reused_only_when_version_ok(tmp_path, monkeypatch):
    colab = tmp_path / "colab"
    cache_bin = job.llama_tools_cache_dir(colab) / "llama-server"
    cache_bin.parent.mkdir(parents=True)
    cache_bin.write_text("fake", encoding="utf-8")
    monkeypatch.setattr(job.shutil, "which", lambda _name: None)
    monkeypatch.setattr(job, "_llama_cache_dir",
                        lambda: tmp_path / "localcache")
    logs = []
    good = lambda cmd: (0, "version: 5917 (b11556)")  # noqa: E731
    got = job.ensure_llama_server(logs.append, colab, _runner=good)
    assert got == cache_bin
    assert any("Drive cache" in line and "ok" in line for line in logs)
    # A rejecting runner must NOT trust the cache: downloads/builds are
    # blocked in-test, so the run surfaces the build failure instead.
    def _boom_download(*_a, **_k):
        raise OSError("no network in test")

    def _boom_run(*_a, **_k):
        raise RuntimeError("no build in test")

    monkeypatch.setattr(job, "_fetch_release_assets",
                        lambda tag, log: [])
    monkeypatch.setattr(job, "_download", _boom_download)
    monkeypatch.setattr(job, "_run_logged", _boom_run)
    monkeypatch.setattr(job, "_run_logged_to_file", _boom_run)
    with pytest.raises(RuntimeError, match="no build in test"):
        job.ensure_llama_server(logs.append, colab,
                                _runner=lambda cmd: (1, "boom"))
