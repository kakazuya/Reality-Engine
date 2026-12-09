"""T-290: w1_gap_fetch parsers/pacing/manifest -- recorded samples, no network."""

import csv
import hashlib
import io
import json
import zipfile

import pytest

from reality_engine.ingestion.w1_gap_fetch import (
    BSE_MASTER_FIELDS,
    HostBlocked,
    HostPacer,
    ManifestWriter,
    announcement_broadcast_time,
    announcement_items,
    fetch_bse_industry,
    parse_bhavcopy_zip,
    parse_bse_header,
    parse_nse_secinfo,
    regenerate_master_names,
    save_bytes,
    verify_bhavcopy,
)

# Recorded live 2026-12-09: BSE ComHeadernew/w?scripcode=500325 (RELIANCE).
BSE_RELIANCE = {
    "SecurityId": "RELIANCE", "SecurityCode": "500325", "ISIN": "INE002A01018",
    "Industry": "Refineries & Marketing", "Group": "A", "Sector": "Energy",
    "IndustryNew": "Oil, Gas & Consumable Fuels",
    "IGroup": "Petroleum Products", "ISubGroup": "Refineries & Marketing",
}
# Recorded live 2026-12-09: NSE GetQuoteApi getSymbolData RELIANCE secInfo.
NSE_RELIANCE_QUOTE = {"equityResponse": [{"secInfo": {
    "macro": "Energy", "sector": "Oil Gas & Consumable Fuels",
    "industryInfo": "Petroleum Products", "basicIndustry": "Refineries & Marketing",
    "listingDate": "29-Nov-1995 00:00:00"}}]}
# Recorded live 2026-12-09: NSE corporate-announcements RELIANCE row 0.
ANNO_ROW = {
    "an_dt": "01-Dec-2026 16:23:50", "desc": "Action(s) taken or orders passed",
    "dt": "01122026162350", "exchdisstime": "01-Dec-2026 16:23:51",
    "seq_id": "106875584", "sm_isin": "INE002A01018",
    "sort_date": "2026-12-01 16:23:50", "symbol": "RELIANCE",
}
# Recorded head of cm27OCT2019bhav.csv (2026-12-09 download).
BHAV_HEAD = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,"
    "TIMESTAMP,TOTALTRADES,ISIN,\n"
    "20MICRONS,EQ,36.2,37.4,36.2,37,37,36.15,8092,298617.2,27-OCT-2019,129,"
    "INE144J01027,\n"
    "RELIANCE,EQ,1285.0,1290.0,1270.0,1288.55,1288.55,1279.40,1000,1288550.0,"
    "27-OCT-2019,50,INE002A01018,\n"
)


def make_zip(text: str, name: str = "cm27OCT2019bhav.csv") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(name, text)
    return buf.getvalue()


def pad_bhavcopy(n_extra: int = 1500) -> bytes:
    lines = [BHAV_HEAD]
    for i in range(n_extra):
        lines.append(
            f"SYM{i},EQ,1,1,1,1,1,1,1,1,27-OCT-2019,1,INE000000000,\n")
    return make_zip("".join(lines))


# ---------------------------------------------------------------- parsers
def test_parse_bse_header_sector_prefers_industrynew():
    p = parse_bse_header(BSE_RELIANCE)
    assert p["isin"] == "INE002A01018"
    assert p["industry"] == "Refineries & Marketing"
    assert p["sector"] == "Oil, Gas & Consumable Fuels"  # IndustryNew
    assert p["sector_raw"] == "Energy"
    assert p["group"] == "A"


def test_parse_bse_header_double_encoded_and_empty():
    p = parse_bse_header(json.dumps(BSE_RELIANCE))
    assert p["scrip_code"] == "500325"
    assert parse_bse_header({}) is None
    assert parse_bse_header(None) is None
    assert parse_bse_header({"Status": False}) is None


def test_parse_bse_header_sector_fallback_when_no_industrynew():
    raw = dict(BSE_RELIANCE)
    del raw["IndustryNew"]
    assert parse_bse_header(raw)["sector"] == "Energy"


def test_parse_nse_secinfo_getquote_shape():
    p = parse_nse_secinfo(NSE_RELIANCE_QUOTE)
    assert p["sector"] == "Oil Gas & Consumable Fuels"
    assert p["industry"] == "Petroleum Products"
    assert p["basic_industry"] == "Refineries & Marketing"
    assert p["macro"] == "Energy"


def test_parse_nse_secinfo_quote_equity_shape():
    payload = {"industryInfo": {"macro": "Energy", "sector": "Oil Gas & Consumable Fuels",
                                "industry": "Petroleum Products",
                                "basicIndustry": "Refineries & Marketing"}}
    p = parse_nse_secinfo(payload)
    assert p["sector"] == "Oil Gas & Consumable Fuels"
    assert parse_nse_secinfo({}) is None


def test_announcement_broadcast_time_prefers_exchdisstime():
    field, value = announcement_broadcast_time(ANNO_ROW)
    assert field == "exchdisstime"
    assert value == "01-Dec-2026 16:23:51"
    assert announcement_broadcast_time({"sort_date": "2026-12-01 16:23:50"})[0] == "sort_date"
    assert announcement_broadcast_time({}) == ("", "")


def test_announcement_items_shapes():
    assert announcement_items([ANNO_ROW]) == [ANNO_ROW]
    assert announcement_items({"data": [ANNO_ROW]}) == [ANNO_ROW]
    assert announcement_items("junk") == []


def test_parse_bhavcopy_zip_cm_shape():
    info = parse_bhavcopy_zip(make_zip(BHAV_HEAD))
    assert info["ok"]
    assert info["rows"] == 2
    assert info["dates"] == {"27-OCT-2019"}
    assert info["closes"]["RELIANCE"] == 1288.55
    assert info["prev_closes"]["20MICRONS"] == 36.15


def test_verify_bhavcopy_ok_and_wrong_date_and_neighbour_md5():
    data = pad_bhavcopy()
    ok = verify_bhavcopy(data, "2019-10-27")
    assert ok["ok"], ok
    assert ok["rows"] == 1502
    bad = verify_bhavcopy(data, "2019-10-28")
    assert not bad["ok"]
    dup = verify_bhavcopy(data, "2019-10-27",
                          neighbour_md5s=[hashlib.md5(data).hexdigest()])
    assert not dup["ok"]  # stale duplicate of a neighbour session


# ---------------------------------------------------------------- pacing
def test_pacer_stops_host_after_5_consecutive_failures():
    pacer = HostPacer(min_interval_sec=0)
    url = "https://api.bseindia.com/x"
    for _ in range(4):
        pacer.record_status(url, 403)
    pacer.record_status(url, 200)  # reset
    for _ in range(4):
        pacer.record_status(url, 500)
    with pytest.raises(HostBlocked):
        pacer.record_status(url, 429)


def test_pacer_per_host_isolation():
    pacer = HostPacer(min_interval_sec=0)
    for _ in range(4):
        pacer.record_status("https://api.bseindia.com/x", 403)
    pacer.record_status("https://www.nseindia.com/x", 403)  # other host unaffected


# ---------------------------------------------------------------- manifest
def test_manifest_row_sha_matches_saved_bytes(tmp_path):
    folder = tmp_path / "out"
    manifest = ManifestWriter(folder)
    data = b"hello"
    path = save_bytes(folder, "a.json", data, manifest,
                      "https://example.com/a", 200)
    rows = list(csv.DictReader(open(manifest.path, encoding="utf-8")))
    assert rows[0]["sha256"] == hashlib.sha256(data).hexdigest()
    assert rows[0]["bytes"] == "5"
    assert rows[0]["local_file"] == str(path)
    assert rows[0]["http_status"] == "200"


# ---------------------------------------------------------------- fetch glue
class FakeResp:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status_code = status
        self.content = json.dumps(payload).encode("utf-8")

    def json(self):
        return self._payload


class FakeNseSession:
    def __init__(self, payload):
        self.payload = payload
        self.urls = []

    def get(self, url, headers=None, timeout=None):
        self.urls.append(url)
        if "GetQuoteApi" in url:
            return FakeResp(self.payload)
        return FakeResp({}, status=200)  # warm-up


def test_fetch_bse_industry_bse_then_nse_fallback(tmp_path):
    def fake_bse(url, params):
        return BSE_RELIANCE if params["scripcode"] == "500325" else None

    scrip_map = {
        "INE002A01018": {"scrip_code": "500325", "name": "Reliance", "status": "Active"},
        "INE000000000": {"scrip_code": "999999", "name": "Gone Co", "status": "Delisted"},
    }
    symbol_map = {"INE999999999": {"symbol": "RELIANCE", "series": "EQ"}}
    out = tmp_path / "bse_industry"
    res = fetch_bse_industry(
        ["INE002A01018", "INE999999999", "INE000000000", "INE111111111"],
        scrip_map, symbol_map, out, pacer=HostPacer(min_interval_sec=0),
        bse_fetcher=fake_bse, nse_session=FakeNseSession(NSE_RELIANCE_QUOTE),
        as_of="2026-12-09")
    assert res["labelled"] == 2
    assert res["unlabellable"] == 2
    assert res["stats"]["bse_ok"] == 1
    assert res["stats"]["nse_ok"] == 1
    rows = list(csv.DictReader(open(res["master_csv"], encoding="utf-8")))
    assert [r["ISIN"] for r in rows] == ["INE002A01018", "INE999999999"]
    assert rows[0]["industry"] == "Refineries & Marketing"
    assert rows[0]["source"] == "BSE ComHeadernew"
    assert rows[1]["source"] == "NSE GetQuoteApi secInfo"
    unlab = list(csv.DictReader(open(res["unlabellable_csv"], encoding="utf-8")))
    assert {r["ISIN"] for r in unlab} == {"INE000000000", "INE111111111"}
    # raw BSE JSON saved (500325) and manifest hashes match the saved bytes
    assert (out / "raw" / "500325.json").is_file()
    mrows = list(csv.DictReader(open(out / "_manifest.csv", encoding="utf-8")))
    assert mrows and all(
        hashlib.sha256(open(r["local_file"], "rb").read()).hexdigest() == r["sha256"]
        for r in mrows)


def test_parse_bse_header_name_never_from_coname():
    # G_C3 A1: COName is the compliance officer (a person). Recorded shape
    # of 505336 (HARSHILAGR): COdetails="Details of Compliance Officer ".
    payload = dict(BSE_RELIANCE)
    payload.update({"COName": "Shilpa Bansal", "COdetails": "Details of Compliance Officer "})
    assert parse_bse_header(payload)["name"] == ""
    payload["CompanyName"] = "Harshil Agrotech Ltd"
    assert parse_bse_header(payload)["name"] == "Harshil Agrotech Ltd"


def test_parse_nse_secinfo_company_name_from_metadata():
    payload = {"equityResponse": [{"metaData": {
        "companyName": "Vertoz Limited", "isinCode": "INE188Y01031"},
        "secInfo": NSE_RELIANCE_QUOTE["equityResponse"][0]["secInfo"]}]}
    p = parse_nse_secinfo(payload)
    assert p["company_name"] == "Vertoz Limited"


def test_announcement_broadcast_time_falls_back_when_exchdisstime_unusable():
    # G_C3 A3: 14/38,420 held items have exchdisstime '-' or null; the
    # loader must fall back to sort_date (all 14 carry it).
    item = {"exchdisstime": "-", "sort_date": "2026-01-05 10:00:00", "an_dt": "05-Jan-2026 10:00:00"}
    assert announcement_broadcast_time(item) == ("sort_date", "2026-01-05 10:00:00")
    item2 = {"exchdisstime": None, "sort_date": "2026-01-05 10:00:00"}
    assert announcement_broadcast_time(item2)[0] == "sort_date"


def test_regenerate_master_names_replaces_person_with_issuer(tmp_path):
    masters = tmp_path / "masters"
    masters.mkdir()
    (masters / "bse_scrips_Equity_Active.json").write_text(json.dumps([{
        "SCRIP_CD": "505336", "ISIN_NUMBER": "INE098E01026", "Status": "Active",
        "Issuer_Name": "HARSHIL AGROTECH LIMITED", "Scrip_Name": "Harshil Agro"}]))
    raw = tmp_path / "raw"
    raw.mkdir()
    hdr = dict(BSE_RELIANCE)
    hdr.update({"SecurityCode": "505336", "ISIN": "INE098E01026",
                "COName": "Shilpa Bansal"})
    (raw / "505336.json").write_text(json.dumps(hdr))
    (raw / "nse_VERTOZ.json").write_text(json.dumps({"equityResponse": [{
        "metaData": {"companyName": "Vertoz Limited", "isinCode": "INE188Y01031"},
        "secInfo": NSE_RELIANCE_QUOTE["equityResponse"][0]["secInfo"]}]}))
    (raw / "999999.json").write_text(json.dumps(
        {**hdr, "SecurityCode": "999999", "COName": "Jane Doe"}))
    master = tmp_path / "bse_industry_master_2026-12-09.csv"
    rows = [
        {"ISIN": "INE098E01026", "scrip_code": "505336", "name": "Shilpa Bansal",
         "industry": "Other Agricultural Products", "sector": "Fast Moving Consumer Goods",
         "group": "Z", "status": "Active", "as_of_date": "2026-12-09",
         "source": "BSE ComHeadernew"},
        {"ISIN": "INE188Y01031", "scrip_code": "", "name": "VERTOZ",
         "industry": "Petroleum Products", "sector": "Oil Gas & Consumable Fuels",
         "group": "", "status": "", "as_of_date": "2026-12-09",
         "source": "NSE GetQuoteApi secInfo"},
        {"ISIN": "INE000000000", "scrip_code": "999999", "name": "Jane Doe",
         "industry": "X", "sector": "Y", "group": "", "status": "",
         "as_of_date": "2026-12-09", "source": "BSE ComHeadernew"},
    ]
    with open(master, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=BSE_MASTER_FIELDS)
        w.writeheader()
        w.writerows(rows)
    stats = regenerate_master_names(master, raw, masters)
    out = list(csv.DictReader(open(master, encoding="utf-8")))
    assert out[0]["name"] == "HARSHIL AGROTECH LIMITED"  # Issuer_Name, not COName
    assert out[1]["name"] == "Vertoz Limited"             # NSE metaData.companyName
    assert out[2]["name"] == ""                           # person cleared, none invented
    assert stats["changed"] == 2
    assert stats["cleared_person_name"] == 1
    assert out[0]["industry"] == rows[0]["industry"]      # only name column touched


def test_fetch_bse_industry_resume_skips_network(tmp_path):
    calls = []

    def fake_bse(url, params):
        calls.append(params)
        return BSE_RELIANCE

    scrip_map = {"INE002A01018": {"scrip_code": "500325", "name": "", "status": "Active"}}
    out = tmp_path / "bse_industry"
    kwargs = dict(pacer=HostPacer(min_interval_sec=0), bse_fetcher=fake_bse,
                  nse_session=FakeNseSession({}), as_of="2026-12-09")
    fetch_bse_industry(["INE002A01018"], scrip_map, {}, out, **kwargs)
    fetch_bse_industry(["INE002A01018"], scrip_map, {}, out, **kwargs)
    assert len(calls) == 1  # second run resumed from raw/<scrip>.json
