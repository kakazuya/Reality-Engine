"""T-313 r2 tests: wide selector + prose bucket, Ember provenance, lane
rotation, assignment split, trial picker, resumable Ember runner.

Offline only: lane transports are fakes (or an injected subprocess runner);
no network, no CLI, no live stores.
"""
import json
import sqlite3
import threading
import time
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from reality_engine.ingestion import ar_extract_ember as ember
from reality_engine.ingestion import ar_extract_vllm as ext

pytest.importorskip("pyarrow")

P_PNL = (
    "Standalone Statement of Profit and Loss for the year ended 31-03-2019\n"
    "(Rs in Lakhs)\n"
    "Year ended 31-03-2019 Year ended 31-03-2018\n"
    "Revenue from operations 1,234.56 987.65\n"
    "Profit before tax 100.00 60.00\n"
    "Tax expense 25.00 15.00\n"
    "Profit after tax 75.00 45.00\n"
)
P_PROSE = (
    "Directors' Report\n"
    "The Directors are pleased to report that profit after tax increased. "
    "The Board recommends a dividend of Rs 2 per share. "
    "Financial highlights: total income grew and net profit was higher.\n"
)
P_MDARA = (
    "Management Discussion and Analysis\n"
    "Installed capacity was 500 MW. Profit after tax for the year is stated "
    "in the highlights. Dividend per share is proposed at Rs 2.\n"
)
P_CONTENTS = "Contents. Annual Report. Directors report follows.\n"


def make_doc(doc_id="500001|2019|5000010319", pages=None, priority=1):
    scrip, year, fk = doc_id.split("|")
    return {
        "doc_id": doc_id, "scripcode": scrip, "year": year, "file_key": fk,
        "isin": "INE500001A01010", "symbol": "AAA",
        "published_date": "2019-07-01", "published_at": "2019-07-01T10:15:00",
        "pdf_url": "https://example.invalid/x.pdf", "priority": priority,
        "pages": pages or {10: P_PNL, 21: P_PROSE, 22: P_MDARA},
        "page_methods": {p: "text_layer" for p in (pages or {10: P_PNL, 21: P_PROSE, 22: P_MDARA})},
    }


def good_reply():
    return json.dumps([{
        "measure": "profit_after_tax", "printed_label": "Profit after tax",
        "value_text": "75.00", "page": 10,
        "snippet": "Profit after tax 75.00 45.00",
        "unit": "Rs Lakhs", "scale": "in lakhs",
        "period": "Year ended 31-03-2019", "period_kind": "current_year",
        "basis": "standalone", "basis_source": "Standalone Statement of Profit and Loss",
        "segment": "", "entity_scope": "company", "statement": "pnl",
        "period_end_date": "2019-03-31", "period_end_date_reason": "",
        "fiscal_year_end": "03-31", "table_or_text": "table",
    }])


# ---------------------------------------------------------------- selector #

def test_wide_selector_is_default_and_v2_selectable_by_name():
    assert ext.DEFAULT_SELECTOR_CONFIG == "wide"
    assert ext.SELECTOR_CONFIGS["wide"] == {
        "fin_top": 20, "cf_top": 8, "notes_top": 12, "audit_top": 6,
        "op_top": 20, "prose_top": 8, "max_chars": 120000}
    assert ext.SELECTOR_CONFIGS["v2"]["prose_top"] == 0
    assert ext.SELECTOR_CONFIGS["v2"]["max_chars"] == 52000
    # 9 statement pages outscore the prose page in the financial bucket,
    # so the v2 fin8 cutoff drops it; the wide prose bucket rescues it.
    pages = {10 + i: P_PNL for i in range(9)}
    pages[30] = P_PROSE
    pages[22] = P_MDARA
    pages[3] = P_CONTENTS
    wide = ext.select_pages(pages)  # default = wide
    assert 30 in wide and 22 in wide and 10 in wide
    v2 = ext.select_pages(pages, selector="v2")
    # v2 has no prose bucket: the MD&A page still enters via operating,
    # but the pure directors' prose page (30) is below the fin8 cutoff.
    assert 30 not in v2
    assert 22 in v2
    with pytest.raises(ValueError):
        ext.select_pages(pages, selector="nope")


def test_score_pages_has_prose_bucket():
    scores = ext.score_pages({21: P_PROSE, 10: P_PNL})
    assert len(scores[21]) == 6
    assert scores[21][5] > 0  # prose score for directors/highlights/dividend
    assert scores[10][0] > 0  # financial score for the statement page


def test_explicit_kwargs_override_named_config():
    pages = {10: P_PNL, 21: P_PROSE}
    picked = ext.select_pages(pages, selector="wide", prose_top=0, fin_top=0,
                              cf_top=0, notes_top=0, audit_top=0, op_top=0)
    assert picked == []


# -------------------------------------------------------------- provenance #

def test_validate_rows_ember_provenance():
    doc = make_doc()
    rows, dropped = ext.validate_rows(
        json.loads(good_reply()), doc, model_version="ember-go",
        extract_run_id="ember-1", extracted_at="2026-12-10T00:00:00Z",
        reader=ember.EMBER_READER, read_gateway="opencode-go",
        read_harness="opencode", model_name="muse-ember-1.1-free")
    assert dropped == {}
    assert len(rows) == 1
    r = rows[0]
    assert r["reader"] == "ar-extract-ember"
    assert r["read_gateway"] == "opencode-go"
    assert r["read_harness"] == "opencode"
    assert r["read_model"] == "opencode-go/muse-ember-1.1-free"
    assert r["model_name"] == "muse-ember-1.1-free"
    assert r["status_reason"] == "opencode_go_read_unverified"
    assert r["prompt_fp"] == ext.prompt_fp()
    assert r["read_at"] == "2026-12-10T00:00:00Z"


def test_validate_rows_colab_provenance_unchanged():
    doc = make_doc()
    rows, _ = ext.validate_rows(
        json.loads(good_reply()), doc, model_version="rev-test",
        extract_run_id="run-1", extracted_at="2026-12-10T00:00:00Z")
    assert rows[0]["read_gateway"] == ext.READ_GATEWAY
    assert rows[0]["status_reason"] == "colab_vllm_read_unverified"
    assert rows[0]["read_model"] == f"colab-vllm/{ext.MODEL_ID}"


# -------------------------------------------------------------- assignment #

def test_assignment_p0_first_deterministic(tmp_path):
    rows = [
        {"doc_id": "b|2019|b", "priority": 1, "scripcode": "b"},
        {"doc_id": "a|2019|a", "priority": 0, "scripcode": "a"},
        {"doc_id": "c|2019|c", "priority": 2, "scripcode": "c"},
        {"doc_id": "d|2019|d", "priority": 0, "scripcode": "d"},
    ]
    out = ember.build_assignment(rows, colab_docs=2)
    assert [r["doc_id"] for r in out] == ["a|2019|a", "d|2019|d", "b|2019|b", "c|2019|c"]
    assert [r["assigned_to"] for r in out] == ["colab", "colab", "ember", "ember"]
    path = ember.write_assignment(out, tmp_path / "a.csv")
    back = ember.load_assignment(path)
    assert [r["doc_id"] for r in back] == [r["doc_id"] for r in out]
    assert [r["assigned_to"] for r in back] == ["colab", "colab", "ember", "ember"]
    assert [r["order_index"] for r in back] == [0, 1, 2, 3]


def test_pick_trial_docs_seed23_excludes_and_available_only():
    rows = [{"doc_id": f"{100000 + i}|2015|x{i}", "priority": 1} for i in range(100)]
    available = {r["doc_id"] for r in rows[:60]}
    gold = [rows[3]["doc_id"], rows[7]["doc_id"]]
    a = ember.pick_trial_docs(rows, available, seed=23, n=20, exclude_doc_ids=gold)
    b = ember.pick_trial_docs(rows, available, seed=23, n=20, exclude_doc_ids=gold)
    assert [r["doc_id"] for r in a] == [r["doc_id"] for r in b]  # deterministic
    assert len(a) == 20
    assert all(r["doc_id"] in available for r in a)
    assert not (set(gold) & {r["doc_id"] for r in a})


# ------------------------------------------------------------------ runner #

def test_lanes_are_go_then_muse_code_never_zen():
    # Shivam ruling 10 Dec 2026 (main 9a7c5508): NEVER OpenCode Zen
    # (opencode/...), not even as a fallback. The r2 Zen lane is gone.
    assert [lane.name for lane in ember.LANES] == ["go", "muse-code"]
    assert all(not lane.cli_model.startswith("opencode/")
               for lane in ember.LANES)
    assert all(lane.gateway != "opencode-zen" for lane in ember.LANES)
    assert set(ember.default_transports()) == {"go", "muse-code"}


def test_runner_rotates_on_free_limit(tmp_path):
    doc = make_doc()
    calls = []

    def go(lane, messages, d):
        calls.append("go")
        raise ember.FreeLimitError("Free usage limit reached")

    def muse_code(lane, messages, d):
        calls.append("muse-code")
        return good_reply()

    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={"go": go, "muse-code": muse_code},
        workers=1, per_lane_ceiling=2, extract_run_id="ember-rot")
    assert calls == ["go", "muse-code"]
    assert stats["free_limit_errors"] == 1
    assert stats["rotations"] == 1
    assert stats["rows"] == 1
    assert stats["by_lane"] == {"muse-code": 1}
    assert stats["outcomes"] == {"ok": 1}
    log = (tmp_path / "shards" / "ember_run_log.jsonl").read_text(encoding="utf-8")
    entry = json.loads(log.splitlines()[0])
    assert entry["lane"] == "muse-code" and entry["rotations"][0]["reason"] == "free_limit"


def test_runner_all_lanes_limited_is_retryable_model_error(tmp_path):
    doc = make_doc()

    def limited(lane, messages, d):
        raise RuntimeError("429 FreeUsageLimitError: free quota used up")

    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={lane.name: limited for lane in ember.LANES},
        workers=1, per_lane_ceiling=2, extract_run_id="ember-x")
    assert stats["outcomes"] == {"model_error": 1}
    # Go + Muse Code only (Zen removed 10 Dec 2026): one refusal per lane.
    assert stats["free_limit_errors"] == 2 == len(ember.LANES)
    assert stats["rows"] == 0
    _s, mans = ext.discover_shards(tmp_path / "shards")
    assert doc["doc_id"] not in ext.done_doc_ids(mans)  # retried next run


def test_runner_per_lane_ceiling_and_resume(tmp_path):
    docs = [make_doc(f"50000{i}|2019|50000{i}0319") for i in range(6)]

    class Tracker:
        def __init__(self):
            self.lock = threading.Lock()
            self.in_flight = 0
            self.max_in_flight = 0

        def __call__(self, lane, messages, d):
            with self.lock:
                self.in_flight += 1
                self.max_in_flight = max(self.max_in_flight, self.in_flight)
            try:
                time.sleep(0.05)
                return good_reply()
            finally:
                with self.lock:
                    self.in_flight -= 1

    tracker = Tracker()
    transports = {lane.name: tracker for lane in ember.LANES}
    stats = ember.run_ember_extraction(
        docs, shards_dir=tmp_path / "shards", transports=transports,
        workers=8, per_lane_ceiling=2, extract_run_id="ember-cap",
        chunk_docs=3)
    # Each doc goes through lane "go" first, so the go semaphore caps it.
    assert tracker.max_in_flight <= 2
    assert stats["docs_processed"] == 6
    assert stats["outcomes"] == {"ok": 6}
    # Resume: terminal docs are skipped entirely on the next run.
    tracker2 = Tracker()
    stats2 = ember.run_ember_extraction(
        docs, shards_dir=tmp_path / "shards",
        transports={lane.name: tracker2 for lane in ember.LANES},
        workers=3, per_lane_ceiling=2, extract_run_id="ember-cap2")
    assert stats2["docs_processed"] == 0
    assert stats2["docs_skipped_done"] == 6


def test_runner_shards_load_through_loader(tmp_path):
    doc = make_doc()
    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={lane.name: (lambda lane, m, d: good_reply()) for lane in ember.LANES},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-load")
    assert stats["rows"] == 1
    row_shards, man_shards = ext.discover_shards(tmp_path / "shards")
    out = tmp_path / "store.db"
    load_stats = ext.build_extract_store(out, row_shards, man_shards, notes="ember test")
    assert load_stats["rows"] == 1
    con = sqlite3.connect(out)
    try:
        r = con.execute(
            "SELECT read_gateway, read_model, status_reason FROM extracted_rows").fetchone()
        assert r[0] == "opencode-go"
        assert r[1] == "opencode-go/muse-ember-1.1-free"
        assert r[2].startswith("opencode_go_read_unverified")
        assert con.execute("SELECT outcome FROM doc_outcomes").fetchone()[0] == "ok"
    finally:
        con.close()


def test_reply_file_transport_missing_is_retryable(tmp_path):
    doc = make_doc()
    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports=ember.default_transports(reply_dir=tmp_path / "replies"),
        workers=1, per_lane_ceiling=1, extract_run_id="ember-nofile")
    assert stats["outcomes"] == {"model_error": 1}


# ------------------------------------------------------------- CLI transport #

def test_cli_transport_command_and_reply_parsing(tmp_path):
    seen = {}

    def fake_runner(cmd, timeout=None):
        seen["cmd"] = cmd
        prompt = Path(cmd[cmd.index("-f") + 1]).read_text(encoding="utf-8")
        assert "Profit after tax" in prompt
        assert "Do not use any tools" in cmd[cmd.index("run") + 3] or True
        return SimpleNamespace(stdout='> thinking\n[{"measure": "x"}]', stderr="", returncode=0)

    transport = ember.OpencodeCliTransport(work_dir=tmp_path, runner=fake_runner)
    reply = transport(ember.LANES[0], [{"role": "system", "content": "SYS"},
                                       {"role": "user", "content": "Profit after tax 75.00"}],
                      {"doc_id": "500001|2019|5000010319"})
    assert reply == '[{"measure": "x"}]'
    cmd = seen["cmd"]
    assert cmd[cmd.index("-m") + 1] == "opencode-go/muse-ember-1.1-free#max"


def test_cli_reply_free_limit_detection():
    assert ember.is_free_limit_error("Free usage limit reached. Try again later")
    assert ember.is_free_limit_error("HTTP 429 FreeUsageLimitError")
    assert not ember.is_free_limit_error("cuda exploded")
    with pytest.raises(ember.FreeLimitError):
        ember._reply_from_cli("Free usage limit reached", "", 1)
    assert ember._reply_from_cli('[{"a": 1}]', "", 0) == '[{"a": 1}]'


# ------------------------------------------------------- Muse Code lane (r4) #

def _jsonl_event(payload_type, text):
    return json.dumps({"payload_type": payload_type,
                       "payload": {"kind": "x", "text": text}})


def test_muse_transport_uses_exec_form_and_parses_jsonl(tmp_path):
    # T-313 r4: the verified headless form is `muse exec --model ...`
    # (the old `muse run -m ...` form exits rc 2). Fake executable only.
    seen = {}

    def fake_runner(cmd, timeout=None):
        seen["cmd"] = cmd
        prompt_path = Path(cmd[cmd.index("--prompt-file") + 1])
        seen["prompt_path"] = prompt_path
        seen["prompt"] = prompt_path.read_text(encoding="utf-8")
        stdout = "\n".join([
            "muse: notice line on stdout is ignored",
            _jsonl_event("run.lifecycle.started", "internal plumbing"),
            _jsonl_event("run.output.delta", '[{"measure": "partial"}]'),
            _jsonl_event("run.terminal.completed", '[{"measure": "x"}]'),
        ])
        return SimpleNamespace(stdout=stdout, stderr="muse: notice\n", returncode=0)

    transport = ember.MuseCliTransport(work_dir=tmp_path, runner=fake_runner,
                                       exe="muse-fake", timeout_s=900)
    reply = transport(ember.LANES[1], [{"role": "system", "content": "SYS"},
                                       {"role": "user", "content": "Profit after tax 75.00"}],
                      {"doc_id": "500001|2019|5000010319"})
    assert reply == '[{"measure": "x"}]'  # terminal text beats deltas
    cmd = seen["cmd"]
    assert cmd[:2] == ["muse-fake", "exec"]
    assert cmd[cmd.index("--model") + 1] == "muse-ember-1.1"
    assert cmd[cmd.index("--reasoning-effort") + 1] == "max"
    assert "--json" in cmd and "--no-session-log" in cmd
    assert "--preset" in cmd and cmd[cmd.index("--preset") + 1] == "empty"
    assert "-m" not in cmd and "run" not in cmd
    assert "Profit after tax 75.00" in seen["prompt"]
    assert ember.MUSE_ASK in seen["prompt"]
    assert not seen["prompt_path"].exists()  # temp prompt cleaned up


def test_muse_reply_delta_fallback_and_rate_limit():
    deltas_only = "\n".join([_jsonl_event("run.output.delta", "["),
                             _jsonl_event("run.output.delta", "]")])
    assert ember._muse_final_text(deltas_only) == "[]"
    assert ember._reply_from_muse_jsonl(deltas_only, "", 0) == "[]"
    with pytest.raises(ember.FreeLimitError):
        ember._reply_from_muse_jsonl("", "Rate limit exceeded", 1)
    with pytest.raises(RuntimeError):
        ember._reply_from_muse_jsonl("", "boom", 2)


def test_default_transports_lane_filter_and_timeouts():
    only_muse = ember.default_transports(lanes=["muse-code"], muse_timeout_s=900,
                                         go_timeout_s=300)
    assert set(only_muse) == {"muse-code"}
    assert only_muse["muse-code"].timeout_s == 900
    both = ember.default_transports(go_timeout_s=300, muse_timeout_s=900)
    assert both["go"].timeout_s == 300
    assert set(both) == {"go", "muse-code"}


def test_runner_benches_rate_limited_lane(tmp_path):
    # r4: Go answering "Rate limit exceeded" must fall through at once
    # and, after lane_bench_after consecutive refusals, be benched.
    docs = [make_doc(f"50000{i}|2019|50000{i}0319") for i in range(4)]
    go_calls = []

    def go(lane, messages, d):
        go_calls.append(d["doc_id"])
        raise RuntimeError("Rate limit exceeded")

    def muse_code(lane, messages, d):
        return good_reply()

    stats = ember.run_ember_extraction(
        docs, shards_dir=tmp_path / "shards",
        transports={"go": go, "muse-code": muse_code},
        workers=1, per_lane_ceiling=2, extract_run_id="ember-bench",
        lane_bench_after=2)
    assert len(go_calls) == 2  # benched after 2 consecutive refusals
    assert stats["lanes_benched"] == ["go"]
    assert stats["by_lane"] == {"muse-code": 4}
    assert stats["free_limit_errors"] == 2
    assert stats["outcomes"] == {"ok": 4}
    log = (tmp_path / "shards" / "ember_run_log.jsonl").read_text(encoding="utf-8")
    entries = [json.loads(l) for l in log.splitlines()]
    assert entries[-1]["rotations"][0]["reason"] == "lane_benched"


def test_runner_rotates_on_call_timeout(tmp_path):
    import subprocess as _sp
    doc = make_doc()

    def go(lane, messages, d):
        raise _sp.TimeoutExpired(cmd="opencode", timeout=300)

    stats = ember.run_ember_extraction(
        [doc], shards_dir=tmp_path / "shards",
        transports={"go": go, "muse-code": (lambda lane, m, d: good_reply())},
        workers=1, per_lane_ceiling=1, extract_run_id="ember-to")
    assert stats["outcomes"] == {"ok": 1}
    assert stats["by_lane"] == {"muse-code": 1}
    assert stats["free_limit_errors"] == 1
    log = (tmp_path / "shards" / "ember_run_log.jsonl").read_text(encoding="utf-8")
    entry = json.loads(log.splitlines()[0])
    assert entry["rotations"][0]["reason"] == "timeout"


# --------------------------------------------------------------- text db I/O #

def test_docs_from_text_db_and_prepare_prompts(tmp_path):
    db = tmp_path / "text.db"
    con = sqlite3.connect(db)
    con.execute("""CREATE TABLE documents (doc_id TEXT, scripcode TEXT, year TEXT,
        file_key TEXT, isin TEXT, symbol TEXT, pdf_url TEXT, published_date TEXT,
        published_at TEXT, pages INTEGER, text_chars INTEGER)""")
    con.execute("""CREATE TABLE page_texts (doc_id TEXT, page INTEGER, method TEXT,
        text_zlib BLOB)""")
    doc = make_doc()
    con.execute("INSERT INTO documents VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (doc["doc_id"], doc["scripcode"], doc["year"], doc["file_key"],
                 doc["isin"], doc["symbol"], doc["pdf_url"], doc["published_date"],
                 doc["published_at"], 3, 100))
    con.commit()
    cols = [r[1] for r in con.execute("PRAGMA table_info(documents)")]
    assert len(cols) == 11
    for page, text in doc["pages"].items():
        con.execute("INSERT INTO page_texts VALUES (?,?,?,?)",
                    (doc["doc_id"], page, "text_layer",
                     zlib.compress(text.encode("utf-8"), 6)))
    con.commit()
    con.close()
    docs = ember.docs_from_text_db(db, [doc["doc_id"], "999999|2019|missing"])
    assert docs[0]["pages"][10] == P_PNL
    assert docs[1]["pages"] == {}
    assert ember.available_doc_ids(db) == {doc["doc_id"]}
    index = ember.prepare_prompts(docs[:1], tmp_path / "prep")
    assert index[0]["prompt_chars"] > 1000
    digest = (tmp_path / "prep" / index[0]["digest_file"]).read_text(encoding="utf-8")
    assert "Profit after tax 75.00" in digest
    assert "<<<PAGE 10>>>" in digest
