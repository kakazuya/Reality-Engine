"""Unit tests for T-260 v3-a ``bse_reg30_vetoes`` (synthetic, offline, zero live DB, zero paid tokens).

Run with ``REALITY_DATA_ROOT`` pointing at an empty temp dir (T-255); the autouse fixture below enforces it.
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pandas as pd
import pytest

from reality_engine.research import bse_reg30_vetoes as bv

IST = bv.IST
GEN = "General"


@pytest.fixture(autouse=True)
def _empty_data_root(tmp_path, monkeypatch):
    root = tmp_path / "empty_data_root"
    root.mkdir()
    monkeypatch.setenv("REALITY_DATA_ROOT", str(root))
    return root


def ist(y, mo, d, h=12, mi=0, s=0) -> datetime:
    """IST wall-clock -> aware UTC datetime."""
    return datetime(y, mo, d, h, mi, s, tzinfo=IST).astimezone(timezone.utc)


def fired(sub, ns, hl="", cat=None) -> dict[str, tuple[str, int]]:
    return bv.classify_event(sub, ns, hl, cat)


# --------------------------------------------------------------------------- #
# 15:30 IST boundary + 180d expiry
# --------------------------------------------------------------------------- #
def test_session_cutoff_is_1530_ist():
    cut = bv.session_cutoff_utc("2024-06-28")
    assert cut == datetime(2024, 6, 28, 10, 0, 0, tzinfo=timezone.utc)  # 15:30 IST == 10:00 UTC


def test_1530_boundary_inclusive_then_next_session():
    d = "2024-06-28"  # Friday
    at_close = ist(2024, 6, 28, 15, 30, 0)
    one_second_after = ist(2024, 6, 28, 15, 30, 1)
    assert bv.is_active(at_close, d) is True
    assert bv.is_active(one_second_after, d) is False
    # after-close filing only becomes active at the next session
    assert bv.effective_session_date(at_close) == date(2024, 6, 28)
    assert bv.effective_session_date(one_second_after) == date(2024, 7, 1)  # Friday post-close -> Monday
    assert bv.is_active(one_second_after, "2024-07-01") is True
    assert bv.effective_session_date(ist(2024, 6, 26, 9, 15)) == date(2024, 6, 26)


def test_180d_expiry_boundary():
    d = "2024-06-28"
    cut = bv.session_cutoff_utc(d)
    edge = cut - timedelta(days=180)
    assert bv.is_active(edge, d) is True                           # exactly 180d old: still active
    assert bv.is_active(edge - timedelta(seconds=1), d) is False   # one second older: expired
    assert bv.is_active(cut + timedelta(seconds=1), d) is False    # future filing never leaks


def test_window_flags_applies_cutoff_and_expiry():
    d1, d2 = "2024-06-28", "2024-07-31"
    ev = pd.DataFrame({
        "sc": ["1", "1", "1"],
        "sub": [GEN] * 3,
        "text": ["a", "b", "c"],
        "known_at_utc": [
            pd.Timestamp(ist(2024, 6, 28, 15, 31)).tz_convert("UTC").tz_localize(None),   # post-close on d1
            pd.Timestamp(ist(2024, 1, 1, 10, 0)).tz_convert("UTC").tz_localize(None),     # old for d2
            pd.Timestamp(ist(2024, 7, 30, 11, 0)).tz_convert("UTC").tz_localize(None),
        ],
        "default_distress_tag": ["cirp_admitted", "cirp_admitted", "loan_default_disclosure"],
        "default_distress_sev": [95, 95, 92],
        "demerger_break_tag": [""] * 3, "demerger_break_sev": [0] * 3,
        "regulatory_tax_tag": [""] * 3, "regulatory_tax_sev": [0] * 3,
    })
    ee = bv.explode_events_to_entities(ev, {"1": {"INE000A"}})
    fl = bv.window_flags(ee, [d1, d2])
    on_d1 = fl[pd.to_datetime(fl["date"]) == pd.Timestamp(d1)]
    # post-close event not active on d1; 2024-01-01 event (179d old) active on d1
    assert list(on_d1["tag"]) == ["cirp_admitted"]
    assert str(on_d1["known_at_utc"].iloc[0])[:10] == "2024-01-01"
    on_d2 = fl[pd.to_datetime(fl["date"]) == pd.Timestamp(d2)]
    # d2 window: 2024-01-01 is >180d old -> expired; 06-28 15:31 IST and 07-30 events active, strongest sev wins
    # the post-close 06-28 event (sev 95) is active from the next session and outranks the 07-30 one (sev 92)
    assert list(on_d2["tag"]) == ["cirp_admitted"]
    assert on_d2["sev"].iloc[0] == 95
    assert str(on_d2["known_at_utc"].iloc[0])[:10] == "2024-06-28"


# --------------------------------------------------------------------------- #
# default / distress
# --------------------------------------------------------------------------- #
def test_nil_default_disclosures_are_excluded():
    sub = "Disclosures by listed entities of defaults on payment of interest/ repayment of principal amount for loans"
    assert "default_distress" in fired(sub, "Disclosure of defaults on loans", "Quarterly disclosure")
    assert "default_distress" not in fired(sub, "There is no default on payment of interest", "")
    assert "default_distress" not in fired(sub, "Defaults: Nil", "")
    assert "default_distress" not in fired(GEN, "Confirmation that the Company has not defaulted on any loan or NCD", "")
    assert "default_distress" not in fired(GEN, "Disclosure of details on payment of interest / repayment of principal on loans from banks", "")
    assert "default_distress" not in fired(GEN, "Clearance of defaults on loans from banks", "")


def test_default_triggers():
    r = fired("Admission of application by Tribunal", "CIRP-Admission of application by Tribunal", "")
    assert r["default_distress"] == ("cirp_admitted", 95)
    r = fired(GEN, "Company has defaulted in repayment of principal and interest on NCDs", "")
    assert r["default_distress"][0] == "debt_default_text"
    r = fired(GEN, "Petition filed under Section 9 of the Insolvency and Bankruptcy Code admitted by NCLT against the Company", "")
    assert r["default_distress"][0] in {"insolvency_petition", "cirp_admitted"}
    r = fired(GEN, "One Time Settlement (OTS) with Indian Bank", "")
    assert r["default_distress"] == ("ots_settlement", 75)
    r = fired(GEN, "Notice under Section 13(2) of SARFAESI Act received from the bank", "")
    assert r["default_distress"][0] == "lender_recovery_action"
    r = fired("Updates - Corporate Insolvency Resolution Process (CIRP)", "Update", "Committee of creditors meeting")
    assert r["default_distress"][0] == "cirp_ongoing"
    r = fired(GEN, "Delay in payment of interest on 11% secured redeemable NCDs", "")
    assert r["default_distress"][0] == "delayed_debt_payment"


def test_default_false_positives_filtered():
    assert "default_distress" not in fired(GEN, "Delay in payment of SOP fines and disclosure thereof", "")
    assert "default_distress" not in fired(GEN, "Handover of physical possession of freehold land", "")
    assert "default_distress" not in fired(GEN, "Sale of NPA and written off loans to ARC", "")
    assert "default_distress" not in fired(GEN, "Default loss guarantee (DLG) portfolio update", "")
    # acquirer in a CIRP is not itself distressed
    assert "default_distress" not in fired(GEN, "Approval of Resolution Plan submitted by us to acquire Calchem Industries under CIRP", "")
    assert "default_distress" not in fired(GEN, "Eligibility of the Company to participate in the CIRP of the Corporate Debtor", "")
    # Fitch "Issuer Default Rating" is a rating *name*, not a default
    assert "default_distress" not in fired("Credit Rating", "Fitch revised Long-Term Issuer Default Rating (IDR) to Positive", "")
    assert fired("Credit Rating", "CARE has moved the rating to CARE D; Issuer not cooperating", "")["default_distress"][0] == "rating_default"
    # ROC strike-off of a subsidiary is routine housekeeping
    assert "default_distress" not in fired(GEN, "Application to ROC for strike off of the name of wholly owned subsidiary", "")


# --------------------------------------------------------------------------- #
# demerger / scheme
# --------------------------------------------------------------------------- #
def test_scheme_demerger_triggers():
    r = fired("Scheme of Arrangement", "Approval of demerger of Hotel Business", "")
    assert r["demerger_break"] == ("demerger", 80)
    r = fired(GEN, "Board approved composite scheme of arrangement between A Ltd and B Ltd", "")
    assert r["demerger_break"] == ("composite_scheme", 75)
    r = fired("Scheme of Arrangement", "Sanction of the Scheme of Amalgamation by NCLT Kolkata Bench", "")
    assert r["demerger_break"] == ("scheme_amalgamation", 65)
    r = fired(GEN, "Slump sale of Engineered Stone Division approved by the board", "")
    assert r["demerger_break"][0] == "demerger"


def test_scheme_noise_filtered():
    assert "demerger_break" not in fired("Scheme of Arrangement", "Withdrawal of Scheme of Amalgamation amongst TRF and Tata Steel", "")
    assert "demerger_break" not in fired(GEN, "Merger of TSR Consultants, Registrar and Transfer Agent, with Link Intime approved", "")
    assert "demerger_break" not in fired("Scheme of Arrangement", "NCLT approved scheme of amalgamation of Xyz Private Limited wholly owned subsidiary", "")
    assert "demerger_break" not in fired(GEN, "Clarification on rumour regarding proposed merger", "")
    assert "demerger_break" not in fired("Scheme of Arrangement", "Scheme of Arrangement.", "")  # no definitive stage
    assert "demerger_break" not in fired(GEN, "Notice of NCLT hearing on scheme of arrangement for reduction of share capital", "")


# --------------------------------------------------------------------------- #
# regulatory / tax
# --------------------------------------------------------------------------- #
def test_tax_and_regulatory_triggers():
    r = fired(GEN, "The Company has received GST demand and penalty order from the office of Principal Commissioner, CGST, North Delhi.", "")
    assert r["regulatory_tax"][0] == "gst_order"
    r = fired(GEN, "Received Assessment Order and Demand Notice from Income Tax Authorities", "")
    assert r["regulatory_tax"][0] == "income_tax_order"
    r = fired(GEN, "CCI has passed an order under Section 27 of the Competition Act imposing a penalty", "")
    assert r["regulatory_tax"][0] == "cci_penalty"
    r = fired(GEN, "Government of India levied SAED and Road and Infrastructure Cess on export of HSD", "")
    assert r["regulatory_tax"][0] == "govt_duty_shock"
    r = fired(GEN, "US FDA issues Warning Letter for the Company's Somerset, New Jersey facility", "")
    assert r["regulatory_tax"][0] == "usfda_action"
    r = fired(GEN, "RBI cancelled the certificate of registration of the Company", "")
    assert r["regulatory_tax"][0] == "regulator_suspension"
    r = fired(GEN, "Imposition of provisional anti-dumping duty of 11.4% on optical fibre cable", "")
    assert r["regulatory_tax"][0] == "antidumping"


def test_tax_false_positives_filtered():
    assert "regulatory_tax" not in fired("Award of Order / Receipt of Order", "LOI worth Rs. 52 crore (incl GST) from NTPC", "")
    assert "regulatory_tax" not in fired(GEN, "Order from GST authority set aside, appeal allowed in favour of the Company", "")
    assert "regulatory_tax" not in fired(GEN, "Income tax refund received", "")
    assert "regulatory_tax" not in fired(GEN, "Deduction of income tax at source on dividend", "")
    assert "regulatory_tax" not in fired(GEN, "Receipt of approval from Competition Commission of India for acquisition", "")
    assert "regulatory_tax" not in fired(GEN, "Warning letter issued by the National Stock Exchange of India Limited", "")
    assert "regulatory_tax" not in fired(GEN, "Revocation of suspension of trading in equity shares", "")
    assert "regulatory_tax" not in fired(GEN, "Certificate of Appreciation for prompt filing of GST returns", "")
    assert "regulatory_tax" not in fired(GEN, "Book closure notice for AGM", "")


def test_small_tax_amounts_are_immaterial_but_unstated_amounts_kept():
    assert bv.max_amount_crore("penalty of Rs. 20,000/- imposed") == pytest.approx(0.002)
    assert bv.max_amount_crore("demand of Rs 5.2 crore and Rs 40 lakhs") == pytest.approx(5.2)
    assert bv.max_amount_crore("no amount stated") is None
    assert "regulatory_tax" not in fired(GEN, "Order received from GST authority involving penalty of Rs. 20,000/-", "")
    assert fired(GEN, "Order received from GST authority involving demand of Rs. 12 crore", "")["regulatory_tax"][0] == "gst_order"
    assert fired(GEN, "Order received from GST authority", "")["regulatory_tax"][0] == "gst_order"


def test_noise_subcategories_and_categories_dropped():
    assert "default_distress" not in fired("Closure of Trading Window", "Default on NCD interest payment", "")
    assert "default_distress" not in fired("Newspaper Publication", "Notice about defaulted loan", "")
    assert "default_distress" not in fired("Analyst / Investor Meet", "Call on resolving defaults on loans", "")
    assert "default_distress" not in fired("Disclosures under Reg. 29(2) of SEBI (SAST) Regulations, 2011", "default on loan; pledge invoked", "")
    assert "regulatory_tax" not in fired("Mutual Fund Scheme", "GST order from officer", "", cat="Mutual Fund")
    assert bv.is_noise_subcat("closure of trading window")
    assert bv.is_noise_subcat("reg. 39 (3) - details of loss of certificate / duplicate certificate")
    assert not bv.is_noise_subcat("disclosures by listed entities of defaults on payment of interest/ repayment of principal amount for loans")
    assert not bv.is_noise_subcat("general")


def test_clean_text_removes_escapes():
    t = bv.clean_text("Hon\\x27ble NCLT\\x0D\\x0A order", "Scrutinizer<BR>report")
    assert "\\x" not in t and "<BR>" not in t
    assert t == "Hon ble NCLT order | Scrutinizer report"


# --------------------------------------------------------------------------- #
# assemble schema contract + gating helper
# --------------------------------------------------------------------------- #
def _flags_frame():
    return pd.DataFrame({
        "entity_id": ["INE001A", "INE001A", "INE002B"],
        "date": [pd.Timestamp("2024-06-28")] * 3,
        "category": ["demerger_break", "default_distress", "regulatory_tax"],
        "tag": ["demerger", "cirp_admitted", "gst_order"],
        "sev": [80, 95, 45],
        "known_at_utc": [pd.Timestamp("2024-06-01")] * 3,
        "text": ["x", "y", "z"],
    })


def _panel():
    return pd.DataFrame({
        "entity_id": ["INE001A", "INE002B", "INE003C", "INE001A"],
        "isin": ["INE001A01010", "INE002B01010", "INE003C01010", "INE001A01010"],
        "date": ["2024-06-28", "2024-06-28", "2024-06-28", "2024-07-31"],
    })


def test_assemble_schema_contract_and_reason():
    t = bv.assemble_veto_table(_panel(), _flags_frame())
    assert list(t.columns) == list(bv.OUTPUT_COLUMNS)
    assert list(bv.OUTPUT_COLUMNS) == [
        "entity_id", "isin", "date", "veto_default_distress", "veto_demerger_break",
        "veto_regulatory_tax", "veto_any_reg30", "reg30_reason",
    ]
    for c in ("veto_default_distress", "veto_demerger_break", "veto_regulatory_tax", "veto_any_reg30"):
        assert t[c].dtype == bool
    for c in ("entity_id", "isin", "date", "reg30_reason"):
        assert pd.api.types.is_string_dtype(t[c]) or t[c].dtype == object
    assert t["date"].str.fullmatch(r"\d{4}-\d{2}-\d{2}").all()
    a = t[(t["isin"] == "INE001A01010") & (t["date"] == "2024-06-28")].iloc[0]
    assert bool(a["veto_default_distress"]) and bool(a["veto_demerger_break"]) and not bool(a["veto_regulatory_tax"])
    assert bool(a["veto_any_reg30"])
    assert a["reg30_reason"] == "default_distress:cirp_admitted"  # highest severity across categories
    b = t[t["isin"] == "INE002B01010"].iloc[0]
    assert b["reg30_reason"] == "regulatory_tax:gst_order" and bool(b["veto_any_reg30"])
    c = t[t["isin"] == "INE003C01010"].iloc[0]
    assert not bool(c["veto_any_reg30"]) and c["reg30_reason"] == ""
    # any == OR of the three
    assert (t["veto_any_reg30"] == (t["veto_default_distress"] | t["veto_demerger_break"] | t["veto_regulatory_tax"])).all()
    # row count preserved, empty flags -> all False
    t0 = bv.assemble_veto_table(_panel(), pd.DataFrame(columns=_flags_frame().columns))
    assert len(t0) == 4 and not t0["veto_any_reg30"].any()


def test_filter_finalists_with_vetoes():
    vt = bv.assemble_veto_table(_panel(), _flags_frame())
    finalists = pd.DataFrame({
        "isin": ["INE001A01010", "INE002B01010", "INE003C01010", "INE009Z01010"],
        "date": ["2024-06-28"] * 4,
        "symbol": ["A", "B", "C", "Z"],
        "score": [0.9, 0.8, 0.7, 0.6],
    })
    kept, dropped = bv.filter_finalists_with_vetoes(finalists, vt)
    assert list(kept["symbol"]) == ["C", "Z"]          # unknown ISIN kept (no evidence)
    assert kept.attrs["n_missing_veto_rows"] == 1
    assert set(dropped["symbol"]) == {"A", "B"}
    assert {"veto_any_reg30", "reg30_reason"} <= set(dropped.columns)
    assert "veto_any_reg30" not in kept.columns
    with pytest.raises(KeyError):
        bv.filter_finalists_with_vetoes(finalists.drop(columns=["date"]), vt)


# --------------------------------------------------------------------------- #
# free-Kilo second look (mocked; never paid)
# --------------------------------------------------------------------------- #
def _entrants():
    return pd.DataFrame({"isin": ["INE001A01010", "INE002B01010", "INE003C01010"],
                         "date": ["2024-06-28"] * 3, "symbol": ["A", "B", "C"]})


_SNIPS = {("INE001A01010", "2024-06-28"): ["order received"], ("INE002B01010", "2024-06-28"): ["loan default"]}


def test_kilo_free_contract_enforced():
    with pytest.raises(ValueError):
        bv.check_top_entrants_free_kilo(_entrants(), _SNIPS, model="anthropic/claude-sonnet-4")
    with pytest.raises(ValueError):
        bv.check_top_entrants_free_kilo(_entrants(), _SNIPS, model="nvidia/nemotron-3-ultra-550b-a55b:free", base="https://api.openai.com/v1")


def test_kilo_mocked_replies_and_no_snippets():
    calls = []

    def chat(base, model, key, prompt):
        calls.append((base, model, key))
        assert model.endswith(":free") and base == bv.KILO_BASE
        if "loan default" in prompt:
            return 200, '```json\n{"verdict":"red_flag","category":"default_distress","evidence_quote":"loan default","confidence":"high"}\n```', 0.0
        return 200, '{"verdict":"clear","category":"demerger_break","evidence_quote":"","confidence":"low"}', 0.0

    out = bv.check_top_entrants_free_kilo(_entrants(), _SNIPS, keys_override=[("K", "secret")], chat_fn=chat)
    assert list(out["kilo_status"]) == ["ok", "ok", "no_snippets"]
    assert list(out["kilo_verdict"]) == ["clear", "red_flag", "unknown"]
    assert list(out["kilo_category"]) == ["none", "default_distress", ""]   # clear forces category none
    assert len(calls) == 2


def test_kilo_stops_on_quota_and_never_goes_paid():
    seq = []

    def chat(base, model, key, prompt):
        seq.append(key)
        return 429, "rate limited", 1.0

    snips = {("INE001A01010", "2024-06-28"): ["a"], ("INE002B01010", "2024-06-28"): ["b"], ("INE003C01010", "2024-06-28"): ["c"]}
    out = bv.check_top_entrants_free_kilo(_entrants(), snips, keys_override=[("K1", "k1")], chat_fn=chat)
    assert list(out["kilo_status"]) == ["http_429", "skipped_after_429", "skipped_after_429"]
    assert len(seq) == 1
    out2 = bv.check_top_entrants_free_kilo(_entrants(), snips, keys_override=[], chat_fn=chat)
    assert set(out2["kilo_status"]) == {"skipped_no_key"}
    out3 = bv.check_top_entrants_free_kilo(_entrants(), snips, allow_live=False, chat_fn=chat)
    assert set(out3["kilo_status"]) == {"skipped_no_live"}


def test_parse_kilo_veto_reply_rejects_garbage():
    assert bv.parse_kilo_veto_reply("") is None
    assert bv.parse_kilo_veto_reply("not json") is None
    assert bv.parse_kilo_veto_reply('{"verdict":"maybe"}') is None
    ok = bv.parse_kilo_veto_reply('{"verdict":"red_flag","category":"bogus","confidence":"zzz"}')
    assert ok == {"verdict": "red_flag", "category": "none", "evidence_quote": "", "confidence": "medium"}


# --------------------------------------------------------------------------- #
# End-to-end on a synthetic snapshot
# --------------------------------------------------------------------------- #
def _synthetic_snapshot(path: Path) -> None:
    con = duckdb.connect(str(path))
    con.execute(
        "CREATE TABLE bse_ann (NEWSID VARCHAR, SCRIP_CD VARCHAR, NEWSSUB VARCHAR, HEADLINE VARCHAR, CATEGORYNAME VARCHAR, "
        "SUBCATNAME VARCHAR, symbol VARCHAR, known_at_utc TIMESTAMP)"
    )
    rows = [
        # CIRP admission, well before the 2024-06-28 rebalance -> default flag
        ("1", "500001", "CIRP-Admission of application by Tribunal", "Admission", "Company Update", "Admission of application by Tribunal", "AAA", datetime(2024, 3, 1, 5, 0)),
        # demerger board approval filed after the close of the 2024-06-28 session -> not active that date
        ("2", "500002", "Approval of demerger of hotel business", "Board approves demerger", "Company Update", "Scheme of Arrangement", "BBB", datetime(2024, 6, 28, 10, 5)),
        # GST demand order 200 days earlier -> expired for 06-28, nothing else for BBB
        ("3", "500003", "Received GST demand order from Deputy Commissioner", "GST demand", "Company Update", GEN, "CCC", datetime(2023, 12, 1, 5, 0)),
        # noise
        ("4", "500001", "Default on NCD", "Closure", "Company Update", "Closure of Trading Window", "AAA", datetime(2024, 6, 1, 5, 0)),
    ]
    con.executemany("INSERT INTO bse_ann VALUES (?,?,?,?,?,?,?,?)", rows)
    con.execute("CREATE TABLE bse_code_isin (sc_code VARCHAR, isin VARCHAR, first_date DATE, last_date DATE, src VARCHAR)")
    con.executemany("INSERT INTO bse_code_isin VALUES (?,?,NULL,NULL,'t')", [("500001", "INE001A01010"), ("500002", "INE002B01010")])
    con.execute("CREATE TABLE security_master (isin VARCHAR, bse_code VARCHAR, nse_symbol VARCHAR, bse_symbol VARCHAR)")
    con.executemany("INSERT INTO security_master VALUES (?,?,?,?)", [
        ("INE001A01010", "500001", "AAA", "AAA"), ("INE002B01010", "500002", "BBB", "BBB"), ("INE003C01010", None, "CCC", "CCC"),
    ])
    con.close()


def test_run_build_end_to_end_schema_and_summary(tmp_path):
    snap = tmp_path / "truth_test.duckdb"
    _synthetic_snapshot(snap)
    panel = pd.DataFrame({
        "entity_id": ["INE001A", "INE002B", "INE003C", "INE001A", "INE002B", "INE003C"],
        "isin": ["INE001A01010", "INE002B01010", "INE003C01010"] * 2,
        "date": pd.to_datetime(["2024-06-28"] * 3 + ["2024-07-31"] * 3),
    })
    panel_path = tmp_path / "panel.parquet"
    panel.to_parquet(panel_path)
    cases = pd.DataFrame({"case_id": ["C01"], "symbol": ["AAA"], "isin": ["INE001A01010"], "as_of_date": ["2024-06-28"], "bucket": ["pat_miss"]})
    cases_csv = tmp_path / "cases.csv"
    cases.to_csv(cases_csv, index=False)
    out = tmp_path / "out"
    summary = bv.run_build(out, snapshot=snap, panel_path=panel_path, cases_csvs=[cases_csv], verbose=False)
    t = pd.read_parquet(out / bv.PARQUET_NAME)
    assert list(t.columns) == list(bv.OUTPUT_COLUMNS)
    assert len(t) == 6
    row = lambda isin, d: t[(t["isin"] == isin) & (t["date"] == d)].iloc[0]  # noqa: E731
    assert bool(row("INE001A01010", "2024-06-28")["veto_default_distress"])
    assert row("INE001A01010", "2024-06-28")["reg30_reason"] == "default_distress:cirp_admitted"
    # demerger filed 10:05 UTC (15:35 IST) on 06-28 -> after the close: not active on 06-28, active on 07-31
    assert not bool(row("INE002B01010", "2024-06-28")["veto_demerger_break"])
    assert bool(row("INE002B01010", "2024-07-31")["veto_demerger_break"])
    # unmapped scrip / expired GST event -> no flag
    assert not t[t["isin"] == "INE003C01010"]["veto_any_reg30"].any()
    # noise 'default on NCD' in trading-window subcat never counted
    assert summary["pit_violations"] == 0
    assert summary["trap_recall"]["audits"][str(cases_csv)]["n_caught_any"] == 1
    saved = json.loads((out / bv.SUMMARY_NAME).read_text(encoding="utf-8"))
    assert saved["schema"] == list(bv.OUTPUT_COLUMNS)
    assert {m["date"] for m in saved["monthly"]} == {"2024-06-28", "2024-07-31"}
    assert set(saved["samples"]) == set(bv.CATEGORIES)


def test_cli_entrypoint_runs(tmp_path, capsys):
    snap = tmp_path / "truth_test.duckdb"
    _synthetic_snapshot(snap)
    panel = pd.DataFrame({"entity_id": ["INE001A"], "isin": ["INE001A01010"], "date": pd.to_datetime(["2024-06-28"])})
    panel_path = tmp_path / "panel.parquet"
    panel.to_parquet(panel_path)
    out = tmp_path / "cli_out"
    rc = bv.main(["--out", str(out), "--panel", str(panel_path), "--snapshot", str(snap), "--cases"])
    assert rc == 0
    assert (out / bv.PARQUET_NAME).exists() and (out / bv.SUMMARY_NAME).exists()


def test_filter_finalists_ignore_reasons_releases_only_that_reason():
    vt = bv.assemble_veto_table(_panel(), _flags_frame())
    finalists = pd.DataFrame({"isin": ["INE001A01010", "INE002B01010"], "date": ["2024-06-28"] * 2, "symbol": ["A", "B"]})
    kept, dropped = bv.filter_finalists_with_vetoes(finalists, vt, ignore_reasons=["regulatory_tax:gst_order"])
    assert list(kept["symbol"]) == ["B"] and list(dropped["symbol"]) == ["A"]


def test_forward_return_diagnostics_shapes():
    t = bv.assemble_veto_table(_panel(), _flags_frame())
    fwd = pd.DataFrame({"isin": t["isin"], "date": t["date"], "ret_ex_12m": [-0.5, -0.2, 0.3, 0.1]})
    d = bv.forward_return_diagnostics(t, fwd)
    assert d["n_rows_with_fwd_return"] == 4
    assert d["veto_any_reg30"]["n"] == 2 and d["unflagged"]["n"] == 2
    assert d["veto_any_reg30"]["mean_ret_ex_12m"] < d["unflagged"]["mean_ret_ex_12m"]


def test_settled_loan_closure_is_not_a_default():
    assert "default_distress" not in fired(GEN, "Discharge and Closure of Bank Loan. The Company settled and paid the loan, in respect of which it had been disclosing defaults", "")


def test_unit_closure_and_restart_directions_are_not_vetoes():
    assert "default_distress" not in fired("Winding-up", "Extension of time line for closure of operations of Chemical Manufacturing unit of the Company", "")
    assert fired("Winding-up", "Winding-up petition admitted against the Company", "")["default_distress"][0] == "liquidation_winding_up"
    assert "regulatory_tax" not in fired("Strikes /Lockouts / Disturbances", "MPCB - Restart Directions", "")
