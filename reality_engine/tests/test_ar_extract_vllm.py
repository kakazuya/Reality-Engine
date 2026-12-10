"""AR vLLM extraction tests (T-312): offline, tiny fixtures, mock model.

No GPU, no network, no REALITY_DATA_ROOT: the model call is a mock
``chat_batch`` returning hand-written JSON over synthetic page texts, which
exercises page selection, the prompt identity, the deterministic gates
(verbatim snippet, value-in-snippet, closed measures, basis/unit), the
arithmetic flags, shard round-trip, the Protocol-A loader build, the grade
gate helpers, and the notebook drift sentinels.
"""
import json
import sqlite3
import zlib
from importlib import import_module
from pathlib import Path

import pytest

ext = import_module("reality_engine.ingestion.ar_extract_vllm")
from reality_engine.scripts.ssd_write_lint import lint_source  # noqa: E402

pytest.importorskip("pyarrow")

P10 = (
    "Standalone Statement of Profit and Loss for the year ended 31-03-2019\n"
    "(Rs in Lakhs)\n"
    "Year ended 31-03-2019 Year ended 31-03-2018\n"
    "Revenue from operations 1,234.56 987.65\n"
    "Other income 10.00 5.00\n"
    "Total income 1,244.56 992.65\n"
    "Finance costs 20.00 15.00\n"
    "Depreciation and amortisation expense 30.00 25.00\n"
    "Profit before tax 100.00 60.00\n"
    "Tax expense 25.00 15.00\n"
    "Profit after tax 75.00 45.00\n"
    "EBITDA 150.00 100.00\n"
)
P11 = (
    "Consolidated Balance Sheet as at 31-03-2019 (Rs in Lakhs)\n"
    "Total equity 500.00 400.00\n"
    "Total borrowings 200.00 150.00\n"
)
P20 = (
    "Management discussion and analysis. Installed capacity was 500 MW at year end. "
    "Capacity utilisation was 72%. The order book stood at Rs 900 Lakhs. "
    "Production was 1,000 MT and sales volume was 950 MT. Segment revenue: "
    "Chemicals Rs 600 Lakhs. Raw material consumed: steel 300 MT.\n"
)
P3 = "Contents. Annual Report. Directors report follows.\n"


def make_doc(doc_id="500001|2019|5000010319", *, priority=0, pages=None,
             published_at="2019-07-01T10:15:00", pat_override=None):
    scrip, year, fk = doc_id.split("|")
    p10 = P10 if pat_override is None else P10.replace(
        "Profit after tax 75.00", f"Profit after tax {pat_override}")
    return {
        "doc_id": doc_id, "scripcode": scrip, "year": year, "file_key": fk,
        "isin": "INE500001A01010", "symbol": "AAA",
        "published_date": "2019-07-01", "published_at": published_at,
        "pdf_url": f"https://example.invalid/{fk}.pdf",
        "priority": priority,
        "pages": pages or {3: P3, 10: p10, 11: P11, 20: P20},
        "page_methods": {3: "text_layer", 10: "text_layer",
                         11: "text_layer", 20: "ocr_rapidocr"},
    }


def _row(measure, label, value, page, snippet, *, basis="standalone",
         period_kind="current_year", unit="Rs Lakhs", scale="in lakhs",
         period="Year ended 31-03-2019", segment="", entity="company",
         basis_source="Standalone Statement of Profit and Loss"):
    return {"measure": measure, "printed_label": label, "value_text": value,
            "page": page, "snippet": snippet, "unit": unit, "scale": scale,
            "period": period, "period_kind": period_kind, "basis": basis,
            "basis_source": basis_source, "segment": segment,
            "entity_scope": entity}


def good_model_rows(pat="75.00"):
    return [
        _row("revenue_from_operations", "Revenue from operations", "1,234.56", 10,
             "Revenue from operations 1,234.56 987.65"),
        _row("revenue_from_operations", "Revenue from operations", "987.65", 10,
             "Revenue from operations 1,234.56 987.65", period_kind="previous_year",
             period="Year ended 31-03-2018"),
        _row("other_income", "Other income", "10.00", 10, "Other income 10.00 5.00"),
        _row("total_income", "Total income", "1,244.56", 10,
             "Total income 1,244.56 992.65"),
        _row("finance_cost", "Finance costs", "20.00", 10, "Finance costs 20.00 15.00"),
        _row("depreciation_amortisation", "Depreciation and amortisation expense",
             "30.00", 10, "Depreciation and amortisation expense 30.00 25.00"),
        _row("profit_before_tax", "Profit before tax", "100.00", 10,
             "Profit before tax 100.00 60.00"),
        _row("tax_expense", "Tax expense", "25.00", 10, "Tax expense 25.00 15.00"),
        _row("profit_after_tax", "Profit after tax", pat, 10,
             f"Profit after tax {pat} 45.00"),
        _row("ebitda", "EBITDA", "150.00", 10, "EBITDA 150.00 100.00"),
        _row("total_equity", "Total equity", "500.00", 11, "Total equity 500.00 400.00",
             basis="consolidated", period_kind="current_date",
             period="as at 31-03-2019", basis_source="Consolidated Balance Sheet"),
        _row("total_borrowings", "Total borrowings", "200.00", 11,
             "Total borrowings 200.00 150.00", basis="consolidated",
             period_kind="current_date", period="as at 31-03-2019",
             basis_source="Consolidated Balance Sheet"),
        _row("installed_capacity", "Installed capacity", "500", 20,
             "Installed capacity was 500 MW at year end.", unit="MW", scale="",
             period_kind="current_date", basis="standalone", basis_source=""),
        _row("capacity_utilisation", "Capacity utilisation", "72%", 20,
             "Capacity utilisation was 72%.", unit="%", scale="",
             period_kind="current_year", basis="standalone", basis_source=""),
        _row("order_book", "order book", "900", 20,
             "The order book stood at Rs 900 Lakhs.", unit="Rs Lakhs",
             scale="in lakhs", period_kind="current_date",
             basis="standalone", basis_source=""),
        _row("segment_revenue", "Segment revenue", "600", 20,
             "Segment revenue: Chemicals Rs 600 Lakhs.",
             segment="Chemicals", basis="standalone", basis_source=""),
        _row("major_raw_material", "steel", "300", 20,
             "Raw material consumed: steel 300 MT.", unit="MT", scale="",
             period_kind="current_year", basis="standalone", basis_source=""),
        # --- rows the gates must drop ---
        _row("revenue_from_operations", "Revenue from operations", "9,999.99", 10,
             "Revenue from operations 9,999.99 invented"),          # snippet not verbatim
        _row("revenue_from_operations", "Revenue from operations", "8,888.88", 10,
             "Revenue from operations 1,234.56 987.65"),            # value not in snippet
        _row("market_size", "Market size", "1,234.56", 10,
             "Revenue from operations 1,234.56 987.65"),            # unknown measure
        _row("total_income", "Total income", "1,244.56", 10,
             "Total income 1,244.56 992.65", basis="group"),        # basis unknown
        _row("total_income", "Total income", "992.65", 10,
             "Total income 1,244.56 992.65", period_kind="previous_year",
             period="Year ended 31-03-2018", unit=""),              # unit missing
    ]


def mock_chat(pat="75.00"):
    def _chat(prompts):
        payload = json.dumps(good_model_rows(pat))
        return [f"<think>should be stripped</think>\n```json\n{payload}\n```"
                for _ in prompts]
    return _chat


FIXED_TIME = "2026-12-10T00:00:00Z"


def test_page_selection_picks_statement_and_operating_pages():
    doc = make_doc()
    picked = ext.select_pages(doc["pages"])
    assert 10 in picked and 11 in picked and 20 in picked
    assert 3 not in picked
    assert picked == sorted(picked)
    chunk = ext.build_chunk(doc["pages"], picked)
    assert "<<<PAGE 10>>>" in chunk and "<<<END PAGE 20>>>" in chunk


def test_prompt_identity_matches_read_gate():
    from reality_engine.v2 import read_gate

    fp = ext.prompt_fingerprint()
    assert len(fp) == 12 and all(c in "0123456789abcdef" for c in fp)
    assert ext.prompt_fp() == f"ar_vllm_extract:{fp}"
    assert read_gate.fingerprint("ar_vllm_extract") == fp
    msgs = ext.build_messages("CHUNK")
    assert msgs[0]["role"] == "system" and "CHUNK" in msgs[1]["content"]
    assert "unsure means no row" in msgs[1]["content"].lower()
    for m in ext.ALL_MEASURES:
        assert m in msgs[1]["content"]


def test_validate_rows_gates():
    doc = make_doc()
    rows, dropped = ext.validate_rows(
        good_model_rows(), doc, model_version="rev-test",
        extract_run_id="run-test", extracted_at=FIXED_TIME)
    assert dropped == {"snippet_not_verbatim": 1, "value_not_in_snippet": 1,
                       "unknown_measure": 1, "basis_unknown": 1, "unit_missing": 1}
    fin = [r for r in rows if r["record_type"] == "financial_statement"]
    rev = [r for r in fin if r["measure"] == "revenue_from_operations"]
    assert [(r["period_kind"], r["value"]) for r in rev] == [
        ("current_year", 1234.56), ("previous_year", 987.65)]
    assert rev[0]["unit"] == "Rs Lakhs" and rev[0]["scale"] == "in lakhs"
    assert rev[0]["status"] == "unverified"
    assert rev[0]["read_model"] == f"colab-vllm/{ext.MODEL_ID}"
    assert rev[0]["prompt_fp"] == ext.prompt_fp()
    assert rev[0]["extracted_at"] == FIXED_TIME and rev[0]["run_id"] == "run-test"
    assert rev[0]["known_at"] == "2019-07-01"  # 10:15 IST, before 15:30
    seg = [r for r in rows if r["measure"] == "segment_revenue"][0]
    assert seg["segment"] == "Chemicals" and seg["is_total"] == 0
    assert seg["text_source"] == "ocr_rapidocr"
    assert ext.apply_arithmetic_flags(rows) == 0  # coherent fixture: no flags


def test_arithmetic_flag_on_broken_pat():
    doc = make_doc(pat_override="80.00")
    rows, dropped = ext.validate_rows(
        good_model_rows(pat="80.00"), doc, model_version="rev-test",
        extract_run_id="run-test", extracted_at=FIXED_TIME)
    assert dropped["value_not_in_snippet"] == 1  # 75.00 snippet changed under it, still fine
    n = ext.apply_arithmetic_flags(rows)
    assert n == 3  # pbt, tax, pat rows flagged
    pat_row = [r for r in rows if r["measure"] == "profit_after_tax"][0]
    assert "pbt_minus_tax_ne_pat" in pat_row["check_flags"]


def test_extract_documents_priority_resume_and_outcomes():
    doc_lo = make_doc("500009|2019|5000090319", priority=2)
    doc_hi = make_doc("500001|2019|5000010319", priority=0)
    rows, manifest = ext.extract_documents(
        [doc_lo, doc_hi], mock_chat(), extract_run_id="run-1",
        model_version="rev-test", clock=lambda: FIXED_TIME)
    assert [m["doc_id"] for m in manifest] == [doc_hi["doc_id"], doc_lo["doc_id"]]
    assert all(m["outcome"] == "ok" for m in manifest)
    assert manifest[0]["rows_extracted"] == 17
    assert manifest[0]["rows_dropped"] == 5
    # resume: done docs are skipped entirely
    rows2, manifest2 = ext.extract_documents(
        [doc_hi], mock_chat(), extract_run_id="run-2", model_version="rev-test",
        done_ids={doc_hi["doc_id"]}, clock=lambda: FIXED_TIME)
    assert rows2 == [] and manifest2 == []
    # no candidate pages
    empty = make_doc("500010|2019|5000100319", pages={1: "Hello world only.\n"})
    _, man3 = ext.extract_documents([empty], mock_chat(), extract_run_id="r",
                                    model_version="v", clock=lambda: FIXED_TIME)
    assert man3[0]["outcome"] == "no_candidate_pages"


def test_parse_and_model_errors_become_retryable_manifest_rows():
    doc = make_doc()
    _, man = ext.extract_documents(
        [doc], lambda prompts: ["not json at all" for _ in prompts],
        extract_run_id="r", model_version="v", clock=lambda: FIXED_TIME)
    assert man[0]["outcome"] == "parse_error"
    assert man[0]["doc_id"] not in ext.TERMINAL_OUTCOMES

    def boom(prompts):
        raise RuntimeError("cuda exploded")

    _, man2 = ext.extract_documents([doc], boom, extract_run_id="r",
                                    model_version="v", clock=lambda: FIXED_TIME)
    assert man2[0]["outcome"] == "model_error" and "cuda exploded" in man2[0]["error"]


def test_parse_value_and_known_at():
    assert ext.parse_value("(1,234.56)") == -1234.56
    assert ext.parse_value("72%") == 72.0
    assert ext.parse_value("—") is None
    assert ext.parse_value("steel") is None
    assert ext.known_at_for("2019-07-01T16:05:00", "2019-07-01") == "2019-07-02"
    assert ext.known_at_for("2019-07-01T15:30:00", "2019-07-01") == "2019-07-01"
    assert ext.known_at_for("", "2019-07-01") == "2019-07-01"
    assert ext.known_at_for("", "") == ""


def test_shard_roundtrip_and_loader_build(tmp_path):
    doc = make_doc()
    rows, manifest = ext.extract_documents(
        [doc], mock_chat(), extract_run_id="run-1", model_version="rev-test",
        clock=lambda: FIXED_TIME)
    shard_dir = tmp_path / "ar_extract"
    s1, m1 = ext.write_shard_pair(rows, manifest, shard_dir, 1)
    # a duplicate shard (same rows) must dedupe at load
    s2, m2 = ext.write_shard_pair(rows, manifest, shard_dir, 2)
    out = tmp_path / "w4_sources" / ext.default_out("2026-12-10").name
    stats = ext.build_extract_store(out, [s1, s2], [m1], notes="test")
    assert stats["duplicates_dropped"] == len(rows)
    assert stats["outcomes"] == 1
    con = sqlite3.connect(out)
    con.row_factory = sqlite3.Row
    try:
        assert con.execute("PRAGMA journal_mode").fetchone()[0] == "delete"
        loaded = con.execute("SELECT * FROM extracted_rows ORDER BY measure, period_kind").fetchall()
        assert len(loaded) == len(rows)
        assert {r["status"] for r in loaded} == {"unverified"}  # loader forces it
        assert {r["extract_run_id"] for r in loaded} == {"run-1"}
        runs = con.execute("SELECT run_id FROM build_run").fetchall()
        assert len(runs) == 1
        assert {r["run_id"] for r in loaded} == {runs[0][0]}
        assert all(r["src_row"] == doc["doc_id"] for r in loaded)
        assert all(r["prompt_fp"] == ext.prompt_fp() for r in loaded)
        assert con.execute("SELECT outcome FROM doc_outcomes").fetchone()[0] == "ok"
    finally:
        con.close()
    # guards: never the live data dir, never a source store name
    live = Path(ext.__file__).resolve().parents[1] / "data" / "x.db"
    with pytest.raises(ValueError):
        ext.build_extract_store(live, [s1])
    with pytest.raises(ValueError):
        ext.build_extract_store(tmp_path / "ar_2010_2020_text.db", [s1])


def test_grade_gate_helpers(tmp_path):
    assert ext.grade_pass((42, 15, 2, 1))       # 70% R, 5% W+J exactly
    assert not ext.grade_pass((41, 16, 2, 1))   # R below bar
    assert not ext.grade_pass((50, 0, 6, 4))    # W+J above bar
    marker_path = tmp_path / "GRADE_PASS.json"
    with pytest.raises(ValueError):
        ext.write_grade_marker(marker_path, (50, 10, 0, 0), reviewer="sam",
                               author="sam", evidence="ev")
    with pytest.raises(ValueError):
        ext.write_grade_marker(marker_path, (30, 10, 0, 0), reviewer="pat",
                               author="sam", evidence="ev")  # < 60 rows
    marker = ext.write_grade_marker(marker_path, (48, 9, 2, 1), reviewer="pat",
                                    author="sam", evidence="grades.csv")
    assert marker["verdict"] == "pass"
    ok, reason = ext.check_grade_marker(marker_path)
    assert ok and "pat" in reason
    marker["fingerprint"] = "deadbeefcafe"
    marker_path.write_text(json.dumps(marker), encoding="utf-8")
    ok2, reason2 = ext.check_grade_marker(marker_path)
    assert not ok2 and "fingerprint" in reason2


def test_estimate_units_sanity():
    est = ext.estimate_units(1000, 20000, 6000)
    assert est["documents"] == 1000
    assert est["prompt_tokens"] == 5_000_000
    assert est["binding"] == "prefill"
    assert 5 < est["est_minutes"] < 20
    assert 0 < est["est_units"] < 5


def test_seed_export_whole_doc_page0(tmp_path):
    db = tmp_path / "ar_2010_2020.db"
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE ar_texts (scripcode TEXT, year TEXT, file_key TEXT,
        isin TEXT, symbol TEXT, published_date TEXT, published_at TEXT, pdf_url TEXT,
        text_zlib BLOB, fetched_at TEXT, src_doc TEXT, status TEXT)""")
    blob = zlib.compress(P10.encode("utf-8"), 6)
    con.execute("INSERT INTO ar_texts VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                ("500001", "2019", "5000010319", "INE500001A01010", "AAA",
                 "2019-07-01", "2019-07-01T10:15:00", "https://x/y.pdf", blob,
                 "2026-12-10T00:00:00Z", "https://x/y.pdf", "ok: pages"))
    con.commit()
    con.close()
    out_dir = tmp_path / "seed"
    result = ext.export_seed_shards(db, out_dir)
    assert result["documents"] == 1
    docs = ext.docs_from_shards(ext.discover_shards(out_dir)[0])
    assert docs[0]["pages"][0].startswith("Standalone Statement")
    assert docs[0]["page_methods"][0] == "seed_whole_doc"


def test_notebook_drift_sentinels():
    nb_path = Path(ext.__file__).resolve().parents[2] / "colab" / "ar_extract_vllm.ipynb"
    text = nb_path.read_text(encoding="utf-8")
    for sentinel in (ext.MODEL_ID, ext.PROMPT_VERSION, ext.NOTEBOOK_VERSION,
                     ext.READ_GATEWAY, "enable_thinking", "GRADE_PASS.json",
                     "ar_extract_trial"):
        assert sentinel in text, sentinel
    for m in ext.ALL_MEASURES:
        assert m in text, m


def test_build_grade_pack(tmp_path):
    doc = make_doc()
    rows, manifest = ext.extract_documents(
        [doc], mock_chat(), extract_run_id="run-1", model_version="rev-test",
        clock=lambda: FIXED_TIME)
    shard_dir = tmp_path / "ar_extract"
    s1, _m1 = ext.write_shard_pair(rows, manifest, shard_dir, 1)
    store = tmp_path / "trial.db"
    ext.build_extract_store(store, [s1])
    text_db = tmp_path / "ar_2010_2020_text.db"
    con = sqlite3.connect(text_db)
    con.execute("CREATE TABLE page_texts (doc_id TEXT, page INTEGER, text_zlib BLOB)")
    for page, text in doc["pages"].items():
        con.execute("INSERT INTO page_texts VALUES (?,?,?)",
                    (doc["doc_id"], page, zlib.compress(text.encode("utf-8"), 6)))
    con.commit()
    con.close()
    out = tmp_path / "pack.jsonl"
    # only 17 rows exist; asking the 2-per-doc cap with n=60 fills to 17
    assert ext.build_grade_pack(store, text_db, out, seed=7, n=60) == 17
    lines = [json.loads(x) for x in out.read_text(encoding="utf-8").splitlines()]
    assert len(lines) == 17
    assert all(x["page_text"] for x in lines)
    assert all(x["grade"] == "" for x in lines)
    pat_line = [x for x in lines if x["row"]["measure"] == "profit_after_tax"][0]
    assert pat_line["bucket_values"]["profit_before_tax"] == "100.00"
    assert pat_line["bucket_values"]["tax_expense"] == "25.00"
    # the CLI wiring reaches the same helper
    assert ext.main(["--grade-pack", str(tmp_path / "pack2.jsonl"),
                     "--extract-db", str(store), "--text-db", str(text_db),
                     "--seed", "7"]) == 0


def test_ssd_lint_clean():
    path = Path(ext.__file__)
    assert lint_source(path.read_text(encoding="utf-8"),
                       "reality_engine/ingestion/ar_extract_vllm.py") == []
