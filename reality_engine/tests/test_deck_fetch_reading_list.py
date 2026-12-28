"""Tests for the fetched reading-list builder and Drive prefetch helper."""
import csv
import hashlib
import json
import os
import sqlite3

import pytest

from reality_engine.scripts import deck_catalogue as dc
from reality_engine.scripts import deck_fetch_missing as F
from reality_engine.scripts import deck_fetch_prefetch as P
from reality_engine.scripts import deck_fetch_reading_list as RL


def _sha(tag):
    return hashlib.sha256(tag.encode()).hexdigest()


def _company(isin, sym, code, name):
    return {"isin": isin, "nse_symbol": sym, "bse_code": code, "company_name": name,
            "sector": "Tech", "industry": ""}


def _raw(key, exchange, sym, scrip, isin, company, known_at, title, url):
    return {"key": key, "exchange": exchange, "source_id": key.split(":", 1)[1],
            "symbol": sym, "scrip": scrip, "isin": isin, "company": company,
            "known_at": known_at, "title": title, "url": url}


def _miss(key, exchange, sym, isin, cisin, cname, known_at, title, url, fills_gap="no", quarter="Q1FY26"):
    return {"key": key, "exchange": exchange, "symbol": sym, "isin": isin,
            "company_id": cisin, "company_isin": cisin, "company_name": cname,
            "sector": "Tech", "link_basis": "master_isin", "open_reason": "",
            "known_at": known_at, "title": title, "status": "missing", "twin_ref": "",
            "twin_group": "", "keep": "", "fetch": "yes", "fetch_order": "1",
            "fills_gap": fills_gap, "quarter": quarter, "quarter_source": "title",
            "quarter_certain": "yes", "url": url}


def _setup_env(tmp_path):
    companies = [_company("INE1", "AAA", "500001", "Alpha Ltd"),
                 _company("INE2", "BBB", "500002", "Beta Ltd")]
    with open(tmp_path / "companies.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"])
        w.writeheader(); w.writerows(companies)
    raws, miss = [], []
    # k1 eligible base, raw old ISIN -> canonical master ISIN
    r1 = _raw("BSE:k1", "BSE", "AAA", "500001", "INE1OLD", "Announcement | IP",
              "2026-05-10T10:00:00", "Announcement | Investor Presentation Q1FY26",
              "bse:11111111-1111-1111-1111-111111111111.pdf")
    raws.append(r1)
    miss.append(_miss("BSE:k1", "BSE", "AAA", "INE1OLD", "INE1", "Alpha Ltd",
                      "2026-05-10T10:00:00", r1["title"], r1["url"]))
    # k2 same_as
    r2 = _raw("BSE:k2", "BSE", "AAA", "500001", "INE1", "Announcement | IP",
              "2026-05-11T10:00:00", "Announcement | Investor Presentation Q1FY26",
              "bse:22222222-2222-2222-2222-222222222222.pdf")
    raws.append(r2)
    miss.append(_miss("BSE:k2", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                      "2026-05-11T10:00:00", r2["title"], r2["url"]))
    # k3 non-slide
    r3 = _raw("BSE:k3", "BSE", "AAA", "500001", "INE1", "Announcement | IP",
              "2026-05-12T10:00:00", "Announcement | Investor Presentation Q1FY26",
              "bse:33333333-3333-3333-3333-333333333333.pdf")
    raws.append(r3)
    miss.append(_miss("BSE:k3", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                      "2026-05-12T10:00:00", r3["title"], r3["url"]))
    # k4 excluded by laptop list sha
    r4 = _raw("BSE:k4", "BSE", "AAA", "500001", "INE1", "Announcement | IP",
              "2026-05-13T10:00:00", "Announcement | Investor Presentation Q1FY26",
              "bse:44444444-4444-4444-4444-444444444444.pdf")
    raws.append(r4)
    miss.append(_miss("BSE:k4", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                      "2026-05-13T10:00:00", r4["title"], r4["url"]))
    # k5 duplicate group with held catalogue Beta row (same company/date/title, different sha)
    r5 = _raw("BSE:k5", "BSE", "BBB", "500002", "INE2", "Announcement | IP",
              "2026-06-10T10:00:00", "Announcement | Investor Presentation Q2FY26",
              "bse:55555555-5555-5555-5555-555555555555.pdf")
    raws.append(r5)
    miss.append(_miss("BSE:k5", "BSE", "BBB", "INE2", "INE2", "Beta Ltd",
                      "2026-06-10T10:00:00", r5["title"], r5["url"]))
    # k6/k7 duplicated among fetched-only (same company/date/title); k7 fills_gap yes preferred
    for n, date in ((6, "2026-07-10T09:00:00"), (7, "2026-07-10T09:05:00")):
        r = _raw("BSE:k%d" % n, "BSE", "AAA", "500001", "INE1", "Announcement | IP",
                 date, "Announcement | Investor Presentation Q3FY26",
                 "bse:%s.pdf" % ("6" * 8 if n == 6 else "7" * 8))
        raws.append(r)
        miss.append(_miss("BSE:k%d" % n, "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                          date, r["title"], r["url"], fills_gap=("yes" if n == 7 else "no")))
    # k8 new file for rerun
    r8 = _raw("BSE:k8", "BSE", "AAA", "500001", "INE1", "Announcement | IP",
              "2026-08-10T10:00:00", "Announcement | Investor Presentation Q4FY26",
              "bse:88888888-8888-8888-8888-888888888888.pdf")
    raws.append(r8)
    miss.append(_miss("BSE:k8", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                      "2026-08-10T10:00:00", r8["title"], r8["url"]))
    with open(tmp_path / "filings.json", "w", encoding="utf-8") as f:
        json.dump(raws, f)
    with open(tmp_path / "missing.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(miss[0].keys())); w.writeheader(); w.writerows(miss)
    # v2 catalogue with held Beta row h1 sha + empty trial catalogue
    hsha = _sha("held-beta")
    with open(tmp_path / "v2.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["sha256", "group", "exchange", "symbol", "isin",
                                          "known_at", "title", "company_name"])
        w.writeheader()
        w.writerow({"sha256": hsha, "group": "G000001", "exchange": "BSE", "symbol": "BBB",
                    "isin": "INE2", "known_at": "2026-06-10T10:00:00",
                    "title": "Announcement | Investor Presentation Q2FY26",
                    "company_name": "Beta Ltd"})
    with open(tmp_path / "trial.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["sha256", "group", "exchange", "symbol", "isin",
                                          "known_at", "title", "company_name"])
        w.writeheader()
        w.writerow({"sha256": _sha("trial-cat-dummy"), "group": "G999999", "exchange": "BSE",
                    "symbol": "ZZZ", "isin": "", "known_at": "2026-01-01T10:00:00",
                    "title": "Investor Presentation", "company_name": ""})
    # lists / shas / trial json (all files must hold rows)
    with open(tmp_path / "list_msi.json", "w", encoding="utf-8") as f:
        json.dump({"decks": [{"sha256": _sha("k4-excluded")}]}, f)
    with open(tmp_path / "list_hp.json", "w", encoding="utf-8") as f:
        json.dump({"decks": [{"sha256": _sha("list-hp-dummy")}], "done_text": ["t1", "t2"]}, f)
    with open(tmp_path / "shas.json", "w", encoding="utf-8") as f:
        json.dump([_sha("exam-excluded")], f)
    with open(tmp_path / "trial.json", "w", encoding="utf-8") as f:
        json.dump([{"sha256": _sha("trial-excluded")}], f)
    return {"raws": raws, "miss": miss, "hsha": hsha, "companies": companies}


def _add_ledger(ledger_path, key, exchange, known_at, title, sha, result="uploaded",
                slide_like="yes", bytes_n=100, pages=10, drive_path=None):
    led = F.Ledger(str(ledger_path))
    row = {"key": key, "url": "", "exchange": exchange, "fetch_order": 1,
           "known_at": known_at, "title": title, "company_name": "Alpha Ltd"}
    led.ensure_item(row)
    led.update(key, result=result, sha256=sha, slide_like=slide_like, bytes=bytes_n,
               pages=pages, drive_path=drive_path or ("gdrive_neo:InfoDiffusion_archive/deck_fetch_20261222/bse/500001/%s.pdf" % sha[:8]),
               time="2026-12-22T21:00:00", known_at=known_at)


def test_build_reading_list_filters_and_reruns_incrementally(tmp_path):
    env = _setup_env(tmp_path)
    lp = tmp_path / "ledger.db"
    _add_ledger(lp, "BSE:k1", "BSE", "2026-05-10T10:00:00", env["raws"][0]["title"], _sha("k1"))
    _add_ledger(lp, "BSE:k2", "BSE", "2026-05-11T10:00:00", env["raws"][1]["title"], _sha("k2"), result="same_as")
    _add_ledger(lp, "BSE:k3", "BSE", "2026-05-12T10:00:00", env["raws"][2]["title"], _sha("k3"), slide_like="no")
    _add_ledger(lp, "BSE:k4", "BSE", "2026-05-13T10:00:00", env["raws"][3]["title"], _sha("k4-excluded"))
    _add_ledger(lp, "BSE:k5", "BSE", "2026-06-10T10:00:00", env["raws"][4]["title"], _sha("k5"))
    _add_ledger(lp, "BSE:k6", "BSE", "2026-07-10T09:00:00", env["raws"][5]["title"], _sha("k6"))
    _add_ledger(lp, "BSE:k7", "BSE", "2026-07-10T09:05:00", env["raws"][6]["title"], _sha("k7"))

    out = tmp_path / "reading.json"
    kw = dict(ledger_path=str(lp), missing_path=str(tmp_path / "missing.csv"),
              filings_path=str(tmp_path / "filings.json"),
              companies_path=str(tmp_path / "companies.csv"),
              catalogue_paths=[str(tmp_path / "v2.csv"), str(tmp_path / "trial.csv")],
              list_paths=[str(tmp_path / "list_msi.json"), str(tmp_path / "list_hp.json")],
              sha_json_paths=[str(tmp_path / "shas.json")],
              sha_object_json_paths=[str(tmp_path / "trial.json")],
              out_path=str(out), base_list_path=str(tmp_path / "list_hp.json"),
              expected_minimums={})
    s = RL.build_reading_list(**kw)
    assert s["new_rows"] == 2 and s["total_rows"] == 2  # k1 and k7 (k6 duplicate loses to gap-filler k7)
    assert s["skipped"]["same_as"] == 1 and s["skipped"]["non_slide"] == 1
    assert s["skipped"]["excluded_sha"] == 1 and s["skipped"]["duplicate_group_existing"] == 1
    assert s["skipped"]["duplicate_fetched"] == 1
    obj = json.loads(out.read_text(encoding="utf-8"))
    assert [d["key"] for d in obj["decks"]] == ["BSE:k7", "BSE:k1"]  # newest first
    assert obj["done_text"] == ["t1", "t2"]
    d1 = next(d for d in obj["decks"] if d["key"] == "BSE:k1")
    assert list(d1.keys()) == RL.RUNNER_KEYS
    assert d1["known_at"] == "2026-05-10T10:00:00" and d1["title"] == env["raws"][0]["title"]
    assert d1["isin"] == "INE1" and d1["isin_source"] == "master_companies"
    assert d1["company"] == "Announcement | IP" and d1["url"] == env["raws"][0]["url"]
    assert d1["sha256"] == _sha("k1") and d1["size"] == 100
    assert d1["drive"] == "deck_fetch_20261222/bse/500001/%s.pdf" % _sha("k1")[:8]
    assert d1["filings"][0]["url"] == env["raws"][0]["url"]

    # rerun with no new rows: nothing added, existing rows preserved
    s2 = RL.build_reading_list(**kw)
    assert s2["new_rows"] == 0 and s2["total_rows"] == 2
    obj2 = json.loads(out.read_text(encoding="utf-8"))
    assert obj2["decks"] == obj["decks"]

    # add a new row and rerun: only that row is appended
    _add_ledger(lp, "BSE:k8", "BSE", "2026-08-10T10:00:00", env["raws"][7]["title"], _sha("k8"))
    s3 = RL.build_reading_list(**kw)
    assert s3["new_rows"] == 1 and s3["total_rows"] == 3
    obj3 = json.loads(out.read_text(encoding="utf-8"))
    assert obj3["decks"][:2] == obj["decks"]
    assert obj3["decks"][2]["key"] == "BSE:k8"


def _write_min_env(tmp_path, companies, raws, miss, v2_rows, trial_rows=None):
    """Write a complete minimal reading-list environment (all exclusion files non-empty)."""
    base = tmp_path
    with open(base / "companies.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["isin", "nse_symbol", "bse_code", "company_name", "sector", "industry"])
        w.writeheader(); w.writerows(companies)
    with open(base / "filings.json", "w", encoding="utf-8") as f:
        json.dump(raws, f)
    with open(base / "missing.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(miss[0].keys())); w.writeheader(); w.writerows(miss)
    cat_fields = ["sha256", "group", "exchange", "symbol", "isin", "known_at", "title", "company_name"]
    with open(base / "v2.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cat_fields); w.writeheader(); w.writerows(v2_rows)
    with open(base / "trial.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cat_fields); w.writeheader()
        for r in (trial_rows or [{"sha256": _sha("trial-cat-dummy"), "group": "G999999",
                                  "exchange": "BSE", "symbol": "ZZZ", "isin": "",
                                  "known_at": "2026-01-01T10:00:00",
                                  "title": "Investor Presentation", "company_name": ""}]):
            w.writerow(r)
    with open(base / "list_msi.json", "w", encoding="utf-8") as f:
        json.dump({"decks": [{"sha256": _sha("msi-dummy")}]}, f)
    with open(base / "list_hp.json", "w", encoding="utf-8") as f:
        json.dump({"decks": [{"sha256": _sha("hp-dummy")}], "done_text": ["t1"]}, f)
    with open(base / "shas.json", "w", encoding="utf-8") as f:
        json.dump([_sha("sha-dummy")], f)
    with open(base / "trial.json", "w", encoding="utf-8") as f:
        json.dump([{"sha256": _sha("trial-json-dummy")}], f)
    return dict(
        ledger_path=str(base / "ledger.db"), missing_path=str(base / "missing.csv"),
        filings_path=str(base / "filings.json"), companies_path=str(base / "companies.csv"),
        catalogue_paths=[str(base / "v2.csv"), str(base / "trial.csv")],
        list_paths=[str(base / "list_msi.json"), str(base / "list_hp.json")],
        sha_json_paths=[str(base / "shas.json")],
        sha_object_json_paths=[str(base / "trial.json")],
        out_path=str(base / "reading.json"), base_list_path=str(base / "list_hp.json"))


def test_exclusion_validation_stops_before_writing_and_enforces_minimums(tmp_path):
    env = _setup_env(tmp_path)
    lp = tmp_path / "ledger.db"
    _add_ledger(lp, "BSE:k1", "BSE", "2026-05-10T10:00:00", env["raws"][0]["title"], _sha("k1"))
    out = tmp_path / "reading.json"
    out.write_text("SENTINEL", encoding="utf-8")
    kw = dict(ledger_path=str(lp), missing_path=str(tmp_path / "missing.csv"),
              filings_path=str(tmp_path / "filings.json"), companies_path=str(tmp_path / "companies.csv"),
              catalogue_paths=[str(tmp_path / "v2.csv"), str(tmp_path / "trial.csv")],
              list_paths=[str(tmp_path / "list_msi.json"), str(tmp_path / "list_hp.json")],
              sha_json_paths=[str(tmp_path / "shas.json")],
              sha_object_json_paths=[str(tmp_path / "trial.json")],
              out_path=str(out), base_list_path=str(tmp_path / "list_hp.json"),
              expected_minimums={})
    # missing configured file
    bad = dict(kw, sha_json_paths=[str(tmp_path / "missing-sha.json")])
    with pytest.raises(RL.ExclusionError, match="missing"):
        RL.build_reading_list(**bad)
    assert out.read_text(encoding="utf-8") == "SENTINEL"
    # empty JSON file
    (tmp_path / "empty.json").write_text("", encoding="utf-8")
    with pytest.raises(RL.ExclusionError, match="empty"):
        RL.build_reading_list(**dict(kw, sha_json_paths=[str(tmp_path / "empty.json")]))
    # unreadable JSON
    (tmp_path / "bad.json").write_text("{not json", encoding="utf-8")
    with pytest.raises(RL.ExclusionError, match="unreadable"):
        RL.build_reading_list(**dict(kw, sha_json_paths=[str(tmp_path / "bad.json")]))
    # empty sha list / list without rows / empty catalogue
    (tmp_path / "empty-sha.json").write_text("[]", encoding="utf-8")
    with pytest.raises(RL.ExclusionError, match="no rows"):
        RL.build_reading_list(**dict(kw, sha_json_paths=[str(tmp_path / "empty-sha.json")]))
    (tmp_path / "nrows.json").write_text(json.dumps({"decks": []}), encoding="utf-8")
    with pytest.raises(RL.ExclusionError, match="no rows"):
        RL.build_reading_list(**dict(kw, list_paths=[str(tmp_path / "nrows.json")]))
    (tmp_path / "empty-cat.csv").write_text("sha256,group\n", encoding="utf-8")
    with pytest.raises(RL.ExclusionError, match="no rows"):
        RL.build_reading_list(**dict(kw, catalogue_paths=[str(tmp_path / "empty-cat.csv")]))
    # category minimum: 1 held3 sha is below 32
    d3 = tmp_path / "deck_held3"; d3.mkdir()
    (d3 / "shas.json").write_text(json.dumps([_sha("only-one")]), encoding="utf-8")
    with pytest.raises(RL.ExclusionError, match="held3.*expected at least 32"):
        RL.build_reading_list(**dict(kw, sha_json_paths=[str(d3 / "shas.json")],
                                     expected_minimums={"held3": 32}))
    assert out.read_text(encoding="utf-8") == "SENTINEL"


def test_held3_exclusion_and_exam_held2_held3_minimums_pass(tmp_path):
    env = _setup_env(tmp_path)
    # exact held3 sha is excluded; categories pass with their required minimums
    h3_sha = _sha("held3-excluded")
    for name, n in (("deck_exam", 3), ("deck_held2", 2), ("deck_held3", 2)):
        d = tmp_path / name; d.mkdir(exist_ok=True)
        shas = [_sha("%s-%d" % (name, i)) for i in range(n)]
        if name == "deck_held3":
            shas[0] = h3_sha
        (d / "shas.json").write_text(json.dumps(shas), encoding="utf-8")
    raw9 = _raw("BSE:k9", "BSE", "AAA", "500001", "INE1", "Announcement | IP",
                "2026-09-10T10:00:00", "Announcement | Investor Presentation Q4FY27",
                "bse:99999999-9999-9999-9999-999999999999.pdf")
    miss9 = _miss("BSE:k9", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                  raw9["known_at"], raw9["title"], raw9["url"])
    env["raws"].append(raw9); env["miss"].append(miss9)
    with open(tmp_path / "filings.json", "w", encoding="utf-8") as f:
        json.dump(env["raws"], f)
    with open(tmp_path / "missing.csv", "w", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(env["miss"][0].keys())); w.writeheader(); w.writerows(env["miss"])
    lp = tmp_path / "ledger.db"
    _add_ledger(lp, "BSE:k9", "BSE", raw9["known_at"], raw9["title"], h3_sha)
    env_kw = dict(ledger_path=str(lp), missing_path=str(tmp_path / "missing.csv"),
                  filings_path=str(tmp_path / "filings.json"), companies_path=str(tmp_path / "companies.csv"),
                  catalogue_paths=[str(tmp_path / "v2.csv"), str(tmp_path / "trial.csv")],
                  list_paths=[str(tmp_path / "list_msi.json"), str(tmp_path / "list_hp.json")],
                  sha_json_paths=[str(tmp_path / "deck_exam" / "shas.json"),
                                  str(tmp_path / "deck_held2" / "shas.json"),
                                  str(tmp_path / "deck_held3" / "shas.json")],
                  sha_object_json_paths=[str(tmp_path / "trial.json")],
                  out_path=str(tmp_path / "reading.json"),
                  base_list_path=str(tmp_path / "list_hp.json"),
                  expected_minimums={"exam": 3, "held2": 2, "held3": 2})
    s = RL.build_reading_list(**env_kw)
    assert s["new_rows"] == 0
    assert s["skipped"]["excluded_sha"] == 1


def test_default_config_includes_held3_and_cli_returns_2_on_exclusion_error(monkeypatch, capsys):
    assert RL.EXPECTED_MINIMUMS == {"exam": 227, "held2": 32, "held3": 32}
    captured = {}
    def fake(*args, **kwargs):
        captured["args"] = args
        return {}
    monkeypatch.setattr(RL, "build_reading_list", fake)
    assert RL.main([]) == 0
    list_paths = captured["args"][5]
    sha_paths = captured["args"][6]
    assert any("deck_held3" in p.replace("\\", "/") for p in list_paths)
    assert any("deck_held3" in p.replace("\\", "/") for p in sha_paths)
    def boom(*a, **k):
        raise RL.ExclusionError("boom")
    monkeypatch.setattr(RL, "build_reading_list", boom)
    assert RL.main([]) == 2
    assert "ExclusionError: boom" in capsys.readouterr().err


def _revision_env(tmp_path, with_held_original):
    companies = [_company("INE1", "AAA", "500001", "Alpha Ltd"),
                 _company("INE2", "BBB", "500002", "Beta Ltd")]
    held_sha = _sha("orig-held")
    osha, rsha = _sha("orig-fetch"), _sha("rev-fetch")
    raws, miss = [], []
    ledger_rows = []
    if with_held_original:
        r = _raw("BSE:rev", "BSE", "AAA", "500001", "INE1", "Announcement | IP",
                 "2026-05-12T10:00:00", "Announcement | Revised Investor Presentation Q1FY26",
                 "bse:22222222-2222-2222-2222-222222222222.pdf")
        raws.append(r)
        miss.append(_miss("BSE:rev", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                          r["known_at"], r["title"], r["url"], quarter="Q1FY26"))
        ledger_rows.append(("BSE:rev", r["known_at"], r["title"], rsha))
        v2 = [{"sha256": held_sha, "group": "G000001", "exchange": "BSE", "symbol": "AAA",
               "isin": "INE1", "known_at": "2026-05-10T10:00:00",
               "title": "Announcement | Investor Presentation Q1FY26", "company_name": "Alpha Ltd"},
              {"sha256": _sha("beta-held"), "group": "G000002", "exchange": "BSE", "symbol": "BBB",
               "isin": "INE2", "known_at": "2026-06-10T10:00:00",
               "title": "Announcement | Investor Presentation Q2FY26", "company_name": "Beta Ltd"}]
    else:
        for key, date, title, url in (
                ("BSE:orig", "2026-05-10T10:00:00", "Announcement | Investor Presentation Q2FY26",
                 "bse:11111111-1111-1111-1111-111111111111.pdf"),
                ("BSE:rev", "2026-05-12T10:00:00", "Announcement | Revised Investor Presentation Q2FY26",
                 "bse:22222222-2222-2222-2222-222222222222.pdf")):
            r = _raw(key, "BSE", "AAA", "500001", "INE1", "Announcement | IP", date, title, url)
            raws.append(r)
            miss.append(_miss(key, "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                              date, title, url, quarter="Q2FY26"))
            ledger_rows.append((key, date, title, osha if key == "BSE:orig" else rsha))
        v2 = [{"sha256": _sha("beta-held-2"), "group": "G000001", "exchange": "BSE", "symbol": "BBB",
               "isin": "INE2", "known_at": "2026-06-10T10:00:00",
               "title": "Announcement | Investor Presentation Q2FY26", "company_name": "Beta Ltd"}]
    kw = _write_min_env(tmp_path, companies, raws, miss, v2)
    lp = tmp_path / "ledger.db"
    for key, date, title, sha in ledger_rows:
        _add_ledger(lp, key, "BSE", date, title, sha)
    kw["expected_minimums"] = {}
    return kw, held_sha, osha, rsha


def test_reading_list_keeps_fetched_revision_of_held_original_with_replaces(tmp_path):
    kw, held_sha, _, rsha = _revision_env(tmp_path, with_held_original=True)
    s = RL.build_reading_list(**kw)
    assert s["new_rows"] == 1 and s["total_rows"] == 1
    obj = json.loads(open(kw["out_path"], encoding="utf-8").read())
    d = obj["decks"][0]
    assert d["key"] == "BSE:rev" and d["sha256"] == rsha
    assert d["replaces"] == held_sha
    assert "replaces" in d


def test_reading_list_keeps_both_fetched_original_and_revision_with_replaces(tmp_path):
    kw, _, osha, _ = _revision_env(tmp_path, with_held_original=False)
    s = RL.build_reading_list(**kw)
    assert s["new_rows"] == 2 and s["total_rows"] == 2
    obj = json.loads(open(kw["out_path"], encoding="utf-8").read())
    by = {d["key"]: d for d in obj["decks"]}
    assert set(by) == {"BSE:orig", "BSE:rev"}
    assert by["BSE:rev"]["replaces"] == osha
    assert by["BSE:orig"]["replaces"] == ""


def test_reading_list_keeper_prefers_newer_date_over_page_count(tmp_path):
    companies = [_company("INE1", "AAA", "500001", "Alpha Ltd")]
    raws, miss, ledger_rows = [], [], []
    for key, date, pages, sha_tag in (
            ("BSE:older", "2026-07-10T09:00:00", 50, "older-pages"),
            ("BSE:newer", "2026-07-12T09:00:00", 5, "newer-pages")):
        r = _raw(key, "BSE", "AAA", "500001", "INE1", "Announcement | IP", date,
                 "Announcement | Investor Presentation Q3FY26", "bse:%s.pdf" % sha_tag)
        raws.append(r)
        miss.append(_miss(key, "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                          date, r["title"], r["url"]))
        ledger_rows.append((key, date, r["title"], _sha(sha_tag), pages))
    v2 = [{"sha256": _sha("ctx-beta"), "group": "G000001", "exchange": "BSE", "symbol": "BBB",
           "isin": "INE2", "known_at": "2026-06-10T10:00:00",
           "title": "Investor Presentation", "company_name": "Beta Ltd"}]
    comps = companies + [_company("INE2", "BBB", "500002", "Beta Ltd")]
    kw = _write_min_env(tmp_path, comps, raws, miss, v2)
    kw["expected_minimums"] = {}
    lp = tmp_path / "ledger.db"
    for key, date, title, sha, pages in ledger_rows:
        _add_ledger(lp, key, "BSE", date, title, sha, pages=pages)
    s = RL.build_reading_list(**kw)
    assert s["new_rows"] == 1
    assert s["skipped"].get("duplicate_fetched") == 1
    obj = json.loads(open(kw["out_path"], encoding="utf-8").read())
    assert [d["key"] for d in obj["decks"]] == ["BSE:newer"]


def test_reading_list_keeps_revision_of_protected_held_original_with_replaces(tmp_path):
    kw, held_sha, _, rsha = _revision_env(tmp_path, with_held_original=True)
    d = tmp_path / "deck_exam"; d.mkdir()
    (d / "shas.json").write_text(json.dumps([held_sha.upper()]), encoding="utf-8")
    kw["sha_json_paths"] = [str(d / "shas.json")]
    kw["expected_minimums"] = {"exam": 1}
    s = RL.build_reading_list(**kw)
    assert s["new_rows"] == 1 and s["total_rows"] == 1
    obj = json.loads(open(kw["out_path"], encoding="utf-8").read())
    row = obj["decks"][0]
    assert row["key"] == "BSE:rev" and row["sha256"] == rsha
    assert row["replaces"] == held_sha


def test_reading_list_revision_replaces_points_to_kept_duplicate_copy(tmp_path):
    companies = [_company("INE1", "AAA", "500001", "Alpha Ltd"),
                 _company("INE2", "BBB", "500002", "Beta Ltd")]
    o1, o2, rsha = _sha("orig-keep"), _sha("orig-drop"), _sha("rev-remap")
    raws, miss, ledgers = [], [], []
    # two duplicates same title within 3 days; O1 fills a gap (keeper), O2 newer but dropped
    for key, date, sha, gap in (
            ("BSE:o1", "2026-05-10T10:00:00", o1, "yes"),
            ("BSE:o2", "2026-05-12T10:00:00", o2, "no")):
        raw = _raw(key, "BSE", "AAA", "500001", "INE1", "Announcement | IP", date,
                   "Announcement | Investor Day Presentation Q4FY26", "bse:%s.pdf" % key.split(":")[1])
        raws.append(raw)
        miss.append(_miss(key, "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                          date, raw["title"], raw["url"], fills_gap=gap, quarter="Q4FY26"))
        ledgers.append((key, date, raw["title"], sha))
    # revision links (same quarter) to the latest older matching title O2, but is >3 days away
    # so it is not in the duplicate cluster; O2 is dropped as duplicate, so replaces must be O1.
    rdate = "2026-05-25T10:00:00"
    rawr = _raw("BSE:rev", "BSE", "AAA", "500001", "INE1", "Announcement | IP", rdate,
                "Announcement | Revised Investor Day Presentation Q4FY26", "bse:rev.pdf")
    raws.append(rawr)
    miss.append(_miss("BSE:rev", "BSE", "AAA", "INE1", "INE1", "Alpha Ltd",
                      rdate, rawr["title"], rawr["url"], fills_gap="no", quarter="Q4FY26"))
    ledgers.append(("BSE:rev", rdate, rawr["title"], rsha))
    v2 = [{"sha256": _sha("beta-ctx"), "group": "G000001", "exchange": "BSE", "symbol": "BBB",
           "isin": "INE2", "known_at": "2026-06-10T10:00:00",
           "title": "Investor Presentation", "company_name": "Beta Ltd"}]
    kw = _write_min_env(tmp_path, companies, raws, miss, v2)
    kw["expected_minimums"] = {}
    lp = tmp_path / "ledger.db"
    for key, date, title, sha in ledgers:
        _add_ledger(lp, key, "BSE", date, title, sha)
    s = RL.build_reading_list(**kw)
    obj = json.loads(open(kw["out_path"], encoding="utf-8").read())
    by = {d["key"]: d for d in obj["decks"]}
    assert set(by) == {"BSE:o1", "BSE:rev"}
    assert by["BSE:o1"]["sha256"] == o1
    assert by["BSE:rev"]["replaces"] == o1
    assert s["skipped"].get("duplicate_fetched") == 1


def test_sha_exclusion_lists_accept_upper_case_and_refuse_non_64_hex(tmp_path):
    def write(name, obj):
        p = tmp_path / name
        p.write_text(json.dumps(obj), encoding="utf-8")
        return str(p)
    def files(bad=None, upper=False):
        sh = ("A" * 64) if upper else ("a" * 64)
        if bad is not None:
            sh = bad
        lst = write("l.json", {"decks": [{"sha256": "B" * 64 if upper else "b" * 64}]})
        sj = write("s.json", [sh])
        tj = write("t.json", [{"sha256": "C" * 64 if upper else "c" * 64}])
        cp = tmp_path / "c.csv"
        cp.write_text("sha256,group\n%s,G1\n" % ("D" * 64 if upper else "d" * 64), encoding="utf-8")
        return [lst], [sj], [tj], [str(cp)]
    lp, sp, tp, cp = files(upper=True)
    excluded, *_ = RL.collect_exclusions(lp, sp, tp, cp, expected_minimums={})
    assert {("a" * 64), ("b" * 64), ("c" * 64), ("d" * 64)} <= excluded
    for bad in ("A" * 63, "G" * 64, "abc", "a" * 65, "a" * 64 + " "):
        lp, sp, tp, cp = files(bad=bad)
        with pytest.raises(RL.ExclusionError, match="64 hex"):
            RL.collect_exclusions(lp, sp, tp, cp, expected_minimums={})
    # invalid sha in a list/catalogue row is refused too
    p = tmp_path / "bad_list.json"
    p.write_text(json.dumps({"decks": [{"sha256": "x" * 64}]}), encoding="utf-8")
    lp, sp, tp, cp = files(upper=True)
    with pytest.raises(RL.ExclusionError, match="64 hex"):
        RL.collect_exclusions([str(p)], sp, tp, cp, expected_minimums={})


def test_prefetch_verifies_drive_bytes_and_replaces_only_after_hash(tmp_path):
    data = b"%PDF-1.4 hello"
    sha = hashlib.sha256(data).hexdigest()
    deck = {"key": "BSE:p1", "sha256": sha, "drive": "deck_fetch_20261222/bse/500001/20260623_x.pdf"}
    calls = []

    def cat(remote):
        calls.append(remote)
        return data

    status, local, size = P.prefetch_one(deck, str(tmp_path), run_cat=cat)
    assert status == "prefetched" and size == len(data)
    assert open(local, "rb").read() == data and calls == ["gdrive_neo:InfoDiffusion_archive/deck_fetch_20261222/bse/500001/20260623_x.pdf"]
    # second call does not touch Drive
    status2, local2, size2 = P.prefetch_one(deck, str(tmp_path), run_cat=lambda r: pytest.fail("should not call Drive"))
    assert status2 == "already" and local2 == local and size2 == len(data)
    # bad local bytes are replaced only by a verified download
    with open(local, "wb") as f:
        f.write(b"bad")
    status3, _, _ = P.prefetch_one(deck, str(tmp_path), run_cat=cat)
    assert status3 == "prefetched" and open(local, "rb").read() == data


def test_prefetch_rejects_bad_sha_unsafe_path_and_bad_ledger(tmp_path):
    data = b"%PDF-1.4 hello"
    good_sha = hashlib.sha256(data).hexdigest()
    bad = {"key": "BSE:p1", "sha256": _sha("other"), "drive": "deck_fetch_20261222/bse/x.pdf"}
    with pytest.raises(ValueError):
        P.prefetch_one(bad, str(tmp_path), run_cat=lambda r: data)
    assert not os.path.exists(tmp_path / "pdf" / (bad["sha256"] + ".pdf"))
    unsafe = {"key": "BSE:p2", "sha256": good_sha, "drive": "../escape.pdf"}
    with pytest.raises(ValueError):
        P.prefetch_one(unsafe, str(tmp_path), run_cat=lambda r: data)
    # ledger cross-check
    lp = tmp_path / "l.db"
    _add_ledger(lp, "BSE:p1", "BSE", "2026-01-01T00:00:00", "title", good_sha, result="uploaded")
    ok = {"key": "BSE:p1", "sha256": good_sha, "drive": "deck_fetch_20261222/bse/x.pdf"}
    status, local, size = P.prefetch_one(ok, str(tmp_path / "r2"), run_cat=lambda r: data,
                                         ledger_path=str(lp))
    assert status == "prefetched" and open(local, "rb").read() == data
    # wrong ledger sha
    with pytest.raises(ValueError):
        P.prefetch_one({"key": "BSE:p1", "sha256": good_sha, "drive": ok["drive"]},
                       str(tmp_path / "r3"), run_cat=lambda r: _sha("x").encode(), ledger_path=str(lp))
    # non-uploaded ledger row
    lp2 = tmp_path / "l2.db"
    _add_ledger(lp2, "BSE:p1", "BSE", "2026-01-01T00:00:00", "title", good_sha, result="same_as")
    with pytest.raises(ValueError):
        P.prefetch_one(ok, str(tmp_path / "r4"), run_cat=lambda r: data, ledger_path=str(lp2))


def test_prefetch_main_limit_and_rclone_failure(tmp_path, monkeypatch):
    data = b"%PDF-1.4 hello"
    sha = hashlib.sha256(data).hexdigest()
    decks = [{"key": "BSE:p1", "sha256": sha, "drive": "deck_fetch_20261222/bse/x.pdf"},
             {"key": "BSE:p2", "sha256": _sha("main2"), "drive": "deck_fetch_20261222/bse/y.pdf"}]
    lp = tmp_path / "list.json"
    lp.write_text(json.dumps({"decks": decks}), encoding="utf-8")

    class R:
        returncode = 0
        stdout = data
        stderr = b""

    monkeypatch.setattr(P.subprocess, "run", lambda *a, **k: R())
    assert P.main(["--list", str(lp), "--root", str(tmp_path / "root"), "--limit", "1"]) == 0
    assert os.path.exists(tmp_path / "root" / "pdf" / (sha + ".pdf"))
    assert not os.path.exists(tmp_path / "root" / "pdf" / (_sha("main2") + ".pdf"))

    class RBad:
        returncode = 1
        stdout = b""
        stderr = b"not found"

    monkeypatch.setattr(P.subprocess, "run", lambda *a, **k: RBad())
    assert P.main(["--list", str(lp), "--root", str(tmp_path / "root2"), "--limit", "1"]) == 1
