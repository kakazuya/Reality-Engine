"""W1 raw-gap fetcher (T-290): raw inputs the 2026-12 rebuild audit needs.

Fetches, from free official exchange endpoints only, under
``D:/RealityEngine/raw/raw_market/<folder>/`` (each folder carries its own
``_manifest.csv``: url, local_file, fetched_at_utc, bytes, sha256,
http_status, source_published_time):

1. ``bse_industry`` -- BSE/NSE industry labels for panel ISINs with no label.
   BSE: ``ComHeadernew/w?scripcode=<code>`` via the existing paced
   :func:`reality_engine.ingestion.bse_client.bse_json` (live-verified
   2026-12-09 on 500325/500002/500180/532540/500209; the older
   ``ComHeader/w?quotetype=EQ`` endpoint answers the same Industry/Sector
   fields and was verified on 500325). Raw JSON per scrip goes to
   ``raw/<scrip>.json``. Output ``bse_industry_master_2026-12-09.csv`` maps
   BSE ``Industry`` -> ``industry`` and BSE ``IndustryNew`` (fallback
   ``Sector``) -> ``sector``: IndustryNew is BSE's canonical sector taxonomy
   (the one ``silo_holdings.load_bse_industry_master`` maps directly), while
   raw ``Sector`` ("Energy", "Industrials") is kept in the raw JSON.
   NSE fallback (no BSE scrip): ``GetQuoteApi?functionName=getSymbolData``
   ``secInfo`` (macro/sector/industryInfo/basicIndustry) -- the
   ``quote-equity`` endpoint returns Akamai 403 from this environment
   (verified 2026-12-09) and carries the same ``industryInfo`` block.
2. ``bhavcopy`` -- the four NSE sessions missing from px_nse, from
   ``nsearchives.nseindia.com`` cm bhavcopy zips, plus neighbouring sessions
   for prev-close cross-checks. Verified by content TIMESTAMP/DATE1, row
   count, md5 distinctness against neighbours, and close spot-checks.
3. ``nse_announcements`` -- NSE corporate announcements per symbol (NSE-only
   panel entities first). One JSON per symbol (API payload verbatim, or the
   year-slice merge when the full range errors/is capped). Broadcast time
   fields kept verbatim per item: ``exchdisstime`` (exchange dissemination
   time), ``sort_date``, ``an_dt``, ``dt``.

Politeness: at most one request per ``min_interval_sec`` (default 2.0) per
host; a host is stopped after 5 consecutive 403/429/5xx answers
(:class:`HostBlocked`). No keys, no paid services, fail-closed parsers.
Item 4 (corporate-action broadcast dates) is evaluation-only and lives in
``docs/research/REBUILD_2026-12.md`` -- no bulk fetch here.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import logging
import time
import zipfile
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple
from urllib.parse import quote, urlparse

logger = logging.getLogger("reality_engine.w1_gap_fetch")

RAW_ROOT = Path("D:/RealityEngine/raw/raw_market")
MANIFEST_FIELDS = ["url", "local_file", "fetched_at_utc", "bytes", "sha256",
                   "http_status", "source_published_time"]
STOP_AFTER_CONSECUTIVE_FAILURES = 5


class HostBlocked(RuntimeError):
    """Raised when a host returns 5 consecutive 403/429/5xx answers."""


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def md5_hex(data: bytes) -> str:
    return hashlib.md5(data).hexdigest()  # noqa: S324 - identity check vs neighbours, not security


# ---------------------------------------------------------------------------
# Politeness + manifest
# ---------------------------------------------------------------------------
class HostPacer:
    """One request per ``min_interval_sec`` per host; stop a failing host."""

    def __init__(self, min_interval_sec: float = 2.0,
                 stop_after: int = STOP_AFTER_CONSECUTIVE_FAILURES):
        self.min_interval_sec = float(min_interval_sec)
        self.stop_after = int(stop_after)
        self._last: Dict[str, float] = {}
        self._consec_fail: Dict[str, int] = {}

    def wait(self, url: str) -> None:
        host = urlparse(url).netloc
        last = self._last.get(host)
        if last is not None:
            gap = self.min_interval_sec - (time.monotonic() - last)
            if gap > 0:
                time.sleep(gap)
        self._last[host] = time.monotonic()

    def record_status(self, url: str, status: Optional[int]) -> None:
        host = urlparse(url).netloc
        if status is not None and (status in (403, 429) or status >= 500):
            self._consec_fail[host] = self._consec_fail.get(host, 0) + 1
            if self._consec_fail[host] >= self.stop_after:
                raise HostBlocked(
                    f"{host}: {self._consec_fail[host]} consecutive "
                    f"403/429/5xx (last HTTP {status}); stopping this host")
        else:
            self._consec_fail[host] = 0


class ManifestWriter:
    """Append-only ``_manifest.csv`` in the output folder."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "_manifest.csv"
        self._write_header = not self.path.exists() or self.path.stat().st_size == 0

    def add(self, url: str, local_file: Path, data: bytes,
            http_status: Optional[int], source_published_time: str = "") -> None:
        with open(self.path, "a", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=MANIFEST_FIELDS)
            if self._write_header:
                w.writeheader()
                self._write_header = False
            w.writerow({
                "url": url,
                "local_file": str(local_file),
                "fetched_at_utc": utcnow_iso(),
                "bytes": len(data),
                "sha256": sha256_hex(data),
                "http_status": "" if http_status is None else http_status,
                "source_published_time": source_published_time or "",
            })


def save_bytes(folder: Path, name: str, data: bytes, manifest: ManifestWriter,
               url: str, http_status: Optional[int],
               source_published_time: str = "") -> Path:
    path = Path(folder) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    manifest.add(url, path, data, http_status, source_published_time)
    return path


def clean_str(value: Any) -> str:
    if value is None:
        return ""
    s = str(value).strip()
    return "" if s.lower() in ("nan", "none", "-", "--") else s


def _lookup_ci(obj: Dict[str, Any], *names: str) -> Any:
    lower = {str(k).lower(): v for k, v in obj.items()}
    for n in names:
        if n.lower() in lower:
            return lower[n.lower()]
    return None


def _unwrap(payload: Any) -> Any:
    """BSE double-encoded / list-wrapped payloads -> dict or None."""
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except Exception:
            return None
    if isinstance(payload, list):
        payload = payload[0] if payload else None
    return payload if isinstance(payload, dict) else None


# ---------------------------------------------------------------------------
# Parsers (pure -- unit-tested on recorded samples, no network)
# ---------------------------------------------------------------------------
def parse_bse_header(payload: Any) -> Optional[Dict[str, str]]:
    """ComHeadernew/ComHeader payload -> label row fields, or None.

    ``sector`` = IndustryNew when present else Sector (see module docstring);
    ``industry`` = Industry (fallback ISubGroup, then IGroup).
    ``name`` never comes from ``COName``: that field is the compliance
    officer (a person's name, G_C3_check_1 A1 -- 39 master rows carried
    contact persons). Company names come from masters/NSE meta instead.
    """
    obj = _unwrap(payload)
    if not obj:
        return None
    isin = clean_str(_lookup_ci(obj, "isin", "isincode"))
    industry = (clean_str(_lookup_ci(obj, "industry"))
                or clean_str(_lookup_ci(obj, "isubgroup"))
                or clean_str(_lookup_ci(obj, "igroup")))
    sector_new = clean_str(_lookup_ci(obj, "industrynew", "newindustry"))
    sector_raw = clean_str(_lookup_ci(obj, "sector"))
    if not isin or not (industry or sector_new or sector_raw):
        return None
    return {
        "isin": isin.upper(),
        "scrip_code": clean_str(_lookup_ci(obj, "securitycode", "scripcode", "scripcd")),
        "name": clean_str(_lookup_ci(obj, "companyname", "issuername", "securityname", "scripname")),
        "industry": industry,
        "sector": sector_new or sector_raw,
        "sector_raw": sector_raw,
        "industry_new": sector_new,
        "group": clean_str(_lookup_ci(obj, "group")),
        "igroup": clean_str(_lookup_ci(obj, "igroup")),
        "isubgroup": clean_str(_lookup_ci(obj, "isubgroup")),
        "security_id": clean_str(_lookup_ci(obj, "securityid", "scrip_id")),
    }


def parse_nse_secinfo(payload: Any) -> Optional[Dict[str, str]]:
    """NSE quote payload -> label fields, or None.

    Supports both shapes: GetQuoteApi (``equityResponse[0].secInfo``) and
    quote-equity (top-level ``industryInfo`` dict + ``secInfo``).
    """
    obj = _unwrap(payload)
    if not obj:
        return None
    sec: Dict[str, Any] = {}
    meta: Dict[str, Any] = {}
    eq = obj.get("equityResponse")
    if isinstance(eq, list) and eq and isinstance(eq[0], dict):
        sec = eq[0].get("secInfo") or {}
        meta = eq[0].get("metaData") or eq[0].get("metadata") or {}
    if not sec:
        sec = obj.get("secInfo") or {}
    if not meta:
        meta = obj.get("metadata") or obj.get("metaData") or {}
    ii = obj.get("industryInfo") if isinstance(obj.get("industryInfo"), dict) else {}
    macro = clean_str(sec.get("macro") or ii.get("macro"))
    sector = clean_str(sec.get("sector") or ii.get("sector"))
    industry = clean_str(sec.get("industryInfo") or ii.get("industry"))
    basic = clean_str(sec.get("basicIndustry") or ii.get("basicIndustry"))
    if not (macro or sector or industry or basic):
        return None
    return {"macro": macro, "sector": sector, "industry": industry,
            "basic_industry": basic,
            "company_name": clean_str(meta.get("companyName") or meta.get("company_name")),
            "listing_date": clean_str(sec.get("listingDate"))}


#: NSE announcement broadcast-time fields, best first (all kept verbatim).
BROADCAST_TIME_FIELDS = ("exchdisstime", "sort_date", "an_dt", "dt")


def announcement_broadcast_time(item: Dict[str, Any]) -> Tuple[str, str]:
    """(field_name, value) of the item's broadcast timestamp; ('','') if none."""
    for f in BROADCAST_TIME_FIELDS:
        v = clean_str(item.get(f))
        if v:
            return f, v
    return "", ""


def announcement_items(payload: Any) -> List[Dict[str, Any]]:
    if isinstance(payload, list):
        return [r for r in payload if isinstance(r, dict)]
    if isinstance(payload, dict):
        rows = payload.get("data") or []
        return [r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else []
    return []


def parse_bhavcopy_zip(data: bytes) -> Dict[str, Any]:
    """Inspect a cm bhavcopy zip: content dates, rows, closes by symbol.

    Works for both cm files (TIMESTAMP column) and sec_bhavdata_full files
    (DATE1 column). Returns ``{"ok": False, "reason": ...}`` on bad input.
    """
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as exc:
        return {"ok": False, "reason": f"not a zip: {exc}", "rows": 0,
                "dates": set(), "closes": {}, "prev_closes": {}}
    names = [n for n in zf.namelist() if n.lower().endswith(".csv")]
    if not names:
        return {"ok": False, "reason": f"no csv member: {zf.namelist()}", "rows": 0,
                "dates": set(), "closes": {}, "prev_closes": {}}
    text = zf.read(names[0]).decode("utf-8", errors="replace")
    reader = csv.DictReader(io.StringIO(text))
    cols = {c.strip().upper(): c for c in (reader.fieldnames or [])}
    date_col = cols.get("DATE1") or cols.get("TIMESTAMP")
    sym_col = cols.get("SYMBOL")
    close_col = cols.get("CLOSE") or cols.get("CLOSE_PRICE")
    prev_col = cols.get("PREVCLOSE") or cols.get("PREV_CLOSE")
    rows, dates = 0, set()
    closes: Dict[str, float] = {}
    prev_closes: Dict[str, float] = {}
    for row in reader:
        rows += 1
        if date_col:
            dates.add(clean_str(row.get(date_col)))
        sym = clean_str(row.get(sym_col)) if sym_col else ""
        if sym and close_col:
            try:
                closes[sym] = float(str(row.get(close_col)).replace(",", ""))
            except (TypeError, ValueError):
                pass
        if sym and prev_col:
            try:
                prev_closes[sym] = float(str(row.get(prev_col)).replace(",", ""))
            except (TypeError, ValueError):
                pass
    return {"ok": rows > 0 and bool(dates), "reason": "", "rows": rows,
            "dates": dates, "closes": closes, "prev_closes": prev_closes}


def verify_bhavcopy(data: bytes, expected_iso: str,
                    neighbour_md5s: Sequence[str] = ()) -> Dict[str, Any]:
    """Content date == expected, thousands of rows, md5 != any neighbour."""
    info = parse_bhavcopy_zip(data)
    md5 = md5_hex(data)
    expect_dmy = datetime.strptime(expected_iso, "%Y-%m-%d").strftime("%d-%b-%Y").upper()
    content_ok = any(d.upper() == expect_dmy for d in info["dates"])
    return {
        "ok": bool(info["ok"] and content_ok and info["rows"] >= 1000
                   and md5 not in neighbour_md5s),
        "reason": info["reason"] or ("" if content_ok else
                                     f"content dates {sorted(info['dates'])} != {expect_dmy}"),
        "rows": info["rows"], "content_dates": sorted(info["dates"]),
        "md5": md5, "closes": info["closes"], "prev_closes": info["prev_closes"],
    }


# ---------------------------------------------------------------------------
# Target lists + code/symbol maps (local reads only)
# ---------------------------------------------------------------------------
def compute_unlabelled(panel_path: Path, extra_csv: Path,
                       ei_db: Path) -> Tuple[Set[str], Set[str]]:
    """(panel ISINs unlabelled in extra+EI company_industry, panel ISINs whose
    v5 panel ``sector`` is null on every row). The union covers every reading
    of "the unlabelled panel entities" used by the audit/silos."""
    import sqlite3
    import pandas as pd

    panel = pd.read_parquet(panel_path, columns=["isin", "sector"])
    panel_isins = {str(x) for x in panel["isin"].dropna().unique()}
    labelled: Set[str] = set()
    if Path(extra_csv).is_file():
        extra = pd.read_csv(extra_csv, dtype=str)
        if "sector" in extra.columns and "isin" in extra.columns:
            labelled |= set(extra.loc[extra["sector"].notna()
                                       & (extra["sector"].astype(str).str.strip() != ""),
                                       "isin"].astype(str))
    con = sqlite3.connect(f"file:{Path(ei_db)}?mode=ro", uri=True)
    try:
        ei = pd.read_sql("SELECT isin, sector FROM company_industry", con)
        labelled |= set(ei.loc[ei["sector"].notna()
                               & (ei["sector"].astype(str).str.strip() != "")
                               & (ei["sector"].astype(str).str.lower() != "nan"),
                               "isin"].astype(str))
    finally:
        con.close()
    unlabelled = panel_isins - labelled
    null_sector = {str(k) for k, v in panel.groupby("isin")["sector"]
                   .apply(lambda s: s.isna().all()).items() if v}
    return unlabelled, null_sector


def load_bse_masters(masters_dir: Path) -> Dict[str, Dict[str, str]]:
    """ISIN -> {scrip_code, name, status} from held BSE scrip-master JSONs."""
    out: Dict[str, Dict[str, str]] = {}
    for fname in ("bse_scrips_Equity_Active.json", "bse_scrips_Equity_Delisted.json",
                  "bse_scrips_Equity_Suspended.json"):
        p = Path(masters_dir) / fname
        if not p.is_file():
            continue
        rows = json.loads(p.read_text(encoding="utf-8", errors="replace"))
        for r in rows if isinstance(rows, list) else []:
            isin = clean_str(r.get("ISIN_NUMBER")).upper()
            code = clean_str(r.get("SCRIP_CD"))
            if isin and code and isin not in out:
                out[isin] = {"scrip_code": code,
                             "name": clean_str(r.get("Issuer_Name") or r.get("Scrip_Name")),
                             "status": clean_str(r.get("Status"))}
    return out


def load_snapshot_maps(snapshot: Path) -> Tuple[Dict[str, Dict[str, str]], Dict[str, str]]:
    """(isin -> {scrip_code,name,status ''}, isin -> nse_symbol) from snapshot."""
    import duckdb

    scrip: Dict[str, Dict[str, str]] = {}
    symbol: Dict[str, str] = {}
    con = duckdb.connect(str(snapshot), read_only=True)
    try:
        for code, isin in con.execute(
                "SELECT CAST(sc_code AS VARCHAR), isin FROM bse_code_isin "
                "WHERE isin IS NOT NULL AND sc_code IS NOT NULL").fetchall():
            isin = clean_str(isin).upper()
            code = clean_str(code)
            if isin and code and isin not in scrip:
                scrip[isin] = {"scrip_code": code, "name": "", "status": ""}
        for isin, sym, code in con.execute(
                "SELECT isin, nse_symbol, CAST(bse_code AS VARCHAR) FROM security_master "
                "WHERE isin IS NOT NULL").fetchall():
            isin = clean_str(isin).upper()
            if isin and clean_str(sym):
                symbol.setdefault(isin, clean_str(sym))
            if isin and clean_str(code) and isin not in scrip:
                scrip[isin] = {"scrip_code": clean_str(code), "name": "", "status": ""}
    finally:
        con.close()
    return scrip, symbol


def load_nse_equity_symbols(masters_dir: Path) -> Dict[str, Dict[str, str]]:
    """ISIN -> {symbol, series} from held NSE EQUITY_L / SME_EQUITY_L CSVs."""
    out: Dict[str, Dict[str, str]] = {}
    for fname, default_series in (("nse_EQUITY_L.csv", "EQ"), ("nse_SME_EQUITY_L.csv", "ST")):
        p = Path(masters_dir) / fname
        if not p.is_file():
            continue
        with open(p, encoding="utf-8", errors="replace", newline="") as fh:
            for raw in csv.DictReader(fh):
                r = {(k or "").strip(): clean_str(v) for k, v in raw.items() if k}
                isin = r.get("ISIN NUMBER", "").upper()
                sym = r.get("SYMBOL", "")
                if isin and sym and isin not in out:
                    out[isin] = {"symbol": sym,
                                 "series": r.get("SERIES") or default_series}
    return out


# ---------------------------------------------------------------------------
# HTTP helpers (real clients are injectable for tests)
# ---------------------------------------------------------------------------
def _nse_session():
    try:
        from curl_cffi import requests as creq
        return creq.Session(impersonate="chrome120", verify=False)
    except Exception:
        import requests
        return requests.Session()


def _nse_get(session, url: str, pacer: HostPacer, timeout: int = 30):
    from reality_engine.config import NSE_HEADERS
    pacer.wait(url)
    resp = session.get(url, headers=NSE_HEADERS, timeout=timeout)
    pacer.record_status(url, getattr(resp, "status_code", None))
    return resp


# ---------------------------------------------------------------------------
# Item 1: BSE/NSE industry labels
# ---------------------------------------------------------------------------
BSE_HEADER_URL = "https://api.bseindia.com/BseIndiaAPI/api/ComHeadernew/w"
NSE_QUOTE_URL = ("https://www.nseindia.com/api/NextApi/apiClient/GetQuoteApi"
                 "?functionName=getSymbolData&marketType=N&series={series}&symbol={symbol}")
BSE_MASTER_FIELDS = ["ISIN", "scrip_code", "name", "industry", "sector",
                     "group", "status", "as_of_date", "source"]


def fetch_bse_industry(isins: Iterable[str], scrip_map: Dict[str, Dict[str, str]],
                       symbol_map: Dict[str, Dict[str, str]], out_dir: Path,
                       pacer: Optional[HostPacer] = None, limit: Optional[int] = None,
                       resume: bool = True, as_of: Optional[str] = None,
                       bse_fetcher=None, nse_session=None) -> Dict[str, Any]:
    """Fetch labels for ``isins``; write master + unlabellable CSVs + raws.

    ``bse_fetcher(url, params)`` must return the parsed payload (defaults to
    ``bse_client.bse_json``, which paces internally; the pacer still enforces
    >=2s/host here). Returns a coverage dict.
    """
    pacer = pacer or HostPacer()
    out_dir = Path(out_dir)
    raw_dir = out_dir / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    manifest = ManifestWriter(out_dir)
    as_of = as_of or date.today().isoformat()
    if bse_fetcher is None:
        from reality_engine.ingestion.bse_client import bse_json
        bse_fetcher = bse_json
    session = nse_session or _nse_session()
    state = {"warmed": False}

    rows: List[Dict[str, str]] = []
    unlabellable: List[Dict[str, str]] = []
    stats = {"bse_ok": 0, "bse_no_answer": 0, "nse_ok": 0, "nse_no_answer": 0,
             "no_code_no_symbol": 0, "resumed": 0}

    targets = sorted({clean_str(i).upper() for i in isins if clean_str(i)})
    if limit:
        targets = targets[:limit]

    for isin in targets:
        scrip = scrip_map.get(isin, {})
        code = scrip.get("scrip_code", "")
        sym_info = symbol_map.get(isin, {})
        labelled = None
        source = ""
        if code:
            raw_path = raw_dir / f"{code}.json"
            payload = None
            if resume and raw_path.is_file():
                stats["resumed"] += 1
                try:
                    payload = json.loads(raw_path.read_text(encoding="utf-8"))
                except Exception:
                    payload = None
            else:
                url = f"{BSE_HEADER_URL}?scripcode={code}"
                pacer.wait(url)
                payload = bse_fetcher(BSE_HEADER_URL, {"scripcode": code})
                pacer.record_status(url, 200 if payload else 403)
                if payload is not None:
                    data = json.dumps(payload).encode("utf-8")
                    save_bytes(raw_dir, raw_path.name, data, manifest, url, 200)
            parsed = parse_bse_header(payload) if payload is not None else None
            if parsed and parsed["isin"] == isin:
                labelled = parsed
                source = "BSE ComHeadernew"
                stats["bse_ok"] += 1
            else:
                stats["bse_no_answer"] += 1
        if labelled is None and sym_info.get("symbol"):
            if not state["warmed"]:
                from reality_engine.config import NSE_HEADERS
                try:
                    session.get("https://www.nseindia.com", headers=NSE_HEADERS, timeout=15)
                except Exception:
                    pass
                state["warmed"] = True
            sym = sym_info["symbol"]
            serieses = list(dict.fromkeys(
                [sym_info.get("series") or "EQ", "EQ", "BE", "ST", "SM"]))
            for series in serieses:
                url = NSE_QUOTE_URL.format(series=series, symbol=quote(sym))
                resp = _nse_get(session, url, pacer)
                if getattr(resp, "status_code", None) != 200:
                    continue
                try:
                    payload = resp.json()
                except Exception:
                    continue
                parsed_nse = parse_nse_secinfo(payload)
                if parsed_nse:
                    labelled = {"isin": isin, "scrip_code": code,
                                "name": (parsed_nse.get("company_name")
                                         or scrip.get("name") or sym_info.get("name", "")),
                                "industry": parsed_nse["industry"] or parsed_nse["basic_industry"],
                                "sector": parsed_nse["sector"] or parsed_nse["macro"],
                                "group": ""}
                    source = "NSE GetQuoteApi secInfo"
                    stats["nse_ok"] += 1
                    data = json.dumps(payload).encode("utf-8")
                    save_bytes(raw_dir, f"nse_{sym}.json", data, manifest, url, 200)
                    break
            if labelled is None:
                stats["nse_no_answer"] += 1
        if labelled is None:
            if not code and not sym_info.get("symbol"):
                stats["no_code_no_symbol"] += 1
                reason = "no BSE scrip code and no NSE symbol in held masters"
            elif code:
                reason = "BSE header no answer (delisted/suspended or unknown scrip)"
            else:
                reason = "NSE quote no answer"
            unlabellable.append({"ISIN": isin, "scrip_code": code,
                                 "symbol": sym_info.get("symbol", ""),
                                 "reason": reason})
            continue
        rows.append({
            "ISIN": isin,
            "scrip_code": labelled.get("scrip_code") or code,
            "name": labelled.get("name") or scrip.get("name", ""),
            "industry": labelled.get("industry", ""),
            "sector": labelled.get("sector", ""),
            "group": labelled.get("group", ""),
            "status": scrip.get("status", ""),
            "as_of_date": as_of,
            "source": source,
        })

    master_path = out_dir / f"bse_industry_master_{as_of}.csv"
    with open(master_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=BSE_MASTER_FIELDS)
        w.writeheader()
        w.writerows(rows)
    unlab_path = out_dir / f"unlabellable_{as_of}.csv"
    with open(unlab_path, "w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=["ISIN", "scrip_code", "symbol", "reason"])
        w.writeheader()
        w.writerows(unlabellable)
    result = {"targets": len(targets), "labelled": len(rows),
              "unlabellable": len(unlabellable), "stats": stats,
              "master_csv": str(master_path), "unlabellable_csv": str(unlab_path)}
    logger.info("bse_industry: %s", result)
    return result


def regenerate_master_names(master_csv: Path, raw_dir: Path,
                            masters_dir: Path) -> Dict[str, int]:
    """Rewrite ONLY the ``name`` column of a fetched industry master CSV.

    Sources, in order, all already on disk (no fetch): BSE scrip-master
    ``Issuer_Name``/``Scrip_Name`` for the ISIN, NSE raw
    ``metaData.companyName`` for the ISIN, BSE header company-name fields
    (``parse_bse_header``, which excludes ``COName``). A stored name equal
    to the row's ``COName`` (compliance officer, G_C3_check_1 A1) with no
    better source is cleared to blank rather than kept. Returns counts:
    rows, changed, cleared_person_name, blank_after.
    """
    master_csv = Path(master_csv)
    raw_dir = Path(raw_dir)
    with open(master_csv, encoding="utf-8", newline="") as fh:
        rows = list(csv.DictReader(fh))
    masters = load_bse_masters(Path(masters_dir))
    nse_names: Dict[str, str] = {}
    for p in sorted(raw_dir.glob("nse_*.json")):
        try:
            payload = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        parsed = parse_nse_secinfo(payload) or {}
        eq = _unwrap(payload) or {}
        eq0 = (eq.get("equityResponse") or [{}])[0] if isinstance(eq, dict) else {}
        meta = (eq0.get("metaData") or eq0.get("metadata") or {}) if isinstance(eq0, dict) else {}
        isin_m = clean_str(meta.get("isinCode") or meta.get("isin")).upper()
        cname = parsed.get("company_name") or clean_str(meta.get("companyName"))
        if isin_m and cname:
            nse_names[isin_m] = cname
    stats = {"rows": len(rows), "changed": 0, "cleared_person_name": 0,
             "blank_after": 0}
    for row in rows:
        isin = clean_str(row.get("ISIN")).upper()
        code = clean_str(row.get("scrip_code"))
        candidates = [clean_str(masters.get(isin, {}).get("name")),
                      nse_names.get(isin, "")]
        coname = ""
        raw_path = raw_dir / f"{code}.json" if code else None
        if raw_path is not None and raw_path.is_file():
            try:
                payload = json.loads(raw_path.read_text(encoding="utf-8"))
            except Exception:
                payload = None
            parsed_b = parse_bse_header(payload) if payload is not None else None
            if parsed_b:
                candidates.append(parsed_b.get("name", ""))
            obj = _unwrap(payload) if payload is not None else None
            if isinstance(obj, dict):
                coname = clean_str(_lookup_ci(obj, "coname"))
        new_name = next((c for c in candidates if c), "")
        old_name = clean_str(row.get("name"))
        if new_name:
            if new_name != old_name:
                stats["changed"] += 1
            row["name"] = new_name
        elif old_name and coname and old_name == coname:
            row["name"] = ""
            stats["cleared_person_name"] += 1
        if not clean_str(row.get("name")):
            stats["blank_after"] += 1
    tmp = master_csv.with_suffix(".csv.tmp")
    with open(tmp, "w", encoding="utf-8", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=BSE_MASTER_FIELDS)
        w.writeheader()
        w.writerows({k: row.get(k, "") for k in BSE_MASTER_FIELDS} for row in rows)
    tmp.replace(master_csv)
    logger.info("regenerate_master_names: %s", stats)
    return stats


# ---------------------------------------------------------------------------
# Item 2: NSE bhavcopy sessions
# ---------------------------------------------------------------------------
BHAVCOPY_URL = ("https://nsearchives.nseindia.com/content/historical/EQUITIES/"
                "{yyyy}/{mon}/cm{dd}{mon}{yyyy}bhav.csv.zip")
BHAVCOPY_FULL_URL = ("https://www.nseindia.com/archives/equities/bhavdata/"
                     "sec_bhavdata_full_{ddmmyyyy}.csv")


def bhavcopy_urls(day: date) -> List[str]:
    mon = day.strftime("%b").upper()
    return [BHAVCOPY_URL.format(yyyy=str(day.year), mon=mon, dd=f"{day.day:02d}"),
            BHAVCOPY_FULL_URL.format(ddmmyyyy=day.strftime("%d%m%Y"))]


def fetch_bhavcopy_session(day: date, out_dir: Path, pacer: HostPacer,
                           manifest: ManifestWriter, session=None,
                           neighbour_md5s: Sequence[str] = ()) -> Dict[str, Any]:
    session = session or _nse_session()
    name = f"cm{day.strftime('%d%b%Y').upper()}bhav.csv.zip"
    last: Optional[Dict[str, Any]] = None
    for url in bhavcopy_urls(day):
        resp = _nse_get(session, url, pacer, timeout=60)
        status = getattr(resp, "status_code", None)
        if status != 200 or not resp.content:
            continue
        check = verify_bhavcopy(resp.content, day.isoformat(), neighbour_md5s)
        # A full-bhavdata CSV (not zipped) verifies by content date too.
        if resp.content[:2] != b"PK":
            text = resp.content.decode("utf-8", errors="replace")
            if "SYMBOL" in text[:2000] and day.strftime("%d-%b-%Y").upper() in text[:20000].upper():
                check = {"ok": True, "reason": "", "rows": text.count("\n"),
                         "content_dates": [day.strftime("%d-%b-%Y").upper()],
                         "md5": md5_hex(resp.content), "closes": {}, "prev_closes": {}}
        if check["ok"]:
            save_bytes(out_dir, name, resp.content, manifest, url, status)
            check["file"] = str(Path(out_dir) / name)
            check["url"] = url
            return check
        check["url"] = url
        check["status"] = status
        last = check
    return last or {"ok": False, "reason": "no url answered",
                    "rows": 0, "content_dates": [], "md5": ""}


# ---------------------------------------------------------------------------
# Item 3: NSE corporate announcements per symbol
# ---------------------------------------------------------------------------
NSE_ANNOUNCEMENTS_URL = "https://www.nseindia.com/api/corporate-announcements"


def announcements_url(symbol: str, frm: str, to: str, index: str = "equities") -> str:
    return (f"{NSE_ANNOUNCEMENTS_URL}?index={index}&symbol={quote(symbol)}"
            f"&from_date={frm}&to_date={to}")


def _items_date_span(items: Sequence[Dict[str, Any]]) -> Tuple[str, str]:
    dates = sorted(clean_str(i.get("sort_date") or i.get("an_dt")) for i in items)
    dates = [d for d in dates if d]
    return (dates[0], dates[-1]) if dates else ("", "")


def fetch_nse_announcements_for_symbol(symbol: str, isin: str, out_dir: Path,
                                       pacer: HostPacer, manifest: ManifestWriter,
                                       session=None, from_date: str = "01-01-2021",
                                       to_date: str = "09-12-2026",
                                       listing_year: int = 0) -> Dict[str, Any]:
    """One JSON per symbol. Full-range request first (``index=equities``; SME
    names answer only under ``index=sme`` -- verified live 2026-12-09 on
    ALPEXSOLAR/ORIANA -- so an empty equities answer retries as sme). If the
    full range errors, or returns nothing before 2023 for a name listed
    before 2021 (a capped window), refetch in yearly slices and merge
    de-duplicated by ``seq_id``."""
    session = session or _nse_session()
    index = "equities"
    url = announcements_url(symbol, from_date, to_date, index)
    resp = _nse_get(session, url, pacer)
    items: List[Dict[str, Any]] = []
    status = getattr(resp, "status_code", None)
    if status == 200:
        try:
            items = announcement_items(resp.json())
        except Exception:
            items = []
    if status == 200 and not items:
        surl = announcements_url(symbol, from_date, to_date, "sme")
        sresp = _nse_get(session, surl, pacer)
        if getattr(sresp, "status_code", None) == 200:
            try:
                sitems = announcement_items(sresp.json())
            except Exception:
                sitems = []
            if sitems:
                resp, items, index, url = sresp, sitems, "sme", surl
    first, last = _items_date_span(items)
    capped = bool(listing_year and listing_year <= 2020 and first
                  and first[:4] > "2022")
    if status != 200 or capped:
        merged: Dict[str, Dict[str, Any]] = {}
        slice_files = []
        y0, y1 = int(from_date[-4:]), int(to_date[-4:])
        for year in range(y0, y1 + 1):
            frm = f"01-01-{year}"
            to = to_date if year == y1 else f"31-12-{year}"
            surl = announcements_url(symbol, frm, to, index)
            sresp = _nse_get(session, surl, pacer)
            if getattr(sresp, "status_code", None) != 200:
                continue
            try:
                sitems = announcement_items(sresp.json())
            except Exception:
                continue
            sname = f"{symbol}_{year}.json"
            save_bytes(out_dir, sname, sresp.content, manifest, surl, 200)
            slice_files.append(sname)
            for it in sitems:
                merged[str(it.get("seq_id") or it.get("dt") or id(it))] = it
        items = sorted(merged.values(),
                       key=lambda r: clean_str(r.get("sort_date") or r.get("an_dt")))
        first, last = _items_date_span(items)
        data = json.dumps(items).encode("utf-8")
        path = save_bytes(out_dir, f"{symbol}.json", data, manifest,
                          f"merged-yearly:{symbol} {from_date}..{to_date}", 200)
        return {"symbol": symbol, "isin": isin, "items": len(items),
                "first": first, "last": last, "file": str(path),
                "mode": "yearly-slices", "slice_files": slice_files}
    data = resp.content if status == 200 else b"[]"
    path = save_bytes(out_dir, f"{symbol}.json", data, manifest, url, status)
    return {"symbol": symbol, "isin": isin, "items": len(items),
            "first": first, "last": last, "file": str(path), "mode": "full-range"}


def nse_only_panel_entities(panel_path: Path, masters_dir: Path,
                            snapshot: Path) -> List[Dict[str, Any]]:
    """Panel entities (entity_id level, silo ``reg30_entity_map`` definition)
    with no BSE scrip mapping but an NSE symbol, ranked by max panel adv_20d.

    Entity = ISIN prefix (first 7 chars). A panel entity may carry several
    ISINs over time (splits/face-value changes); an old ISIN missing from the
    current scrip master does NOT make its entity NSE-only.
    """
    import pandas as pd

    panel = pd.read_parquet(panel_path, columns=["entity_id", "isin", "adv_20d"])
    scrip_map = load_bse_masters(masters_dir)
    snap_scrip, snap_symbol = load_snapshot_maps(snapshot)
    bse_entities = {i[:7] for i in scrip_map} | {i[:7] for i in snap_scrip}
    nse_sym = load_nse_equity_symbols(masters_dir)
    for isin, sym in snap_symbol.items():
        nse_sym.setdefault(isin, {"symbol": sym, "series": "EQ"})
    sym_by_entity: Dict[str, str] = {}
    for isin, info in nse_sym.items():
        sym_by_entity.setdefault(isin[:7], info["symbol"])
    out: List[Dict[str, Any]] = []
    adv_by_ent = panel.groupby("entity_id")["adv_20d"].max()
    for ent, grp in panel.groupby("entity_id"):
        ent = str(ent)
        if ent in bse_entities:
            continue
        sym = sym_by_entity.get(ent)
        if not sym:
            continue
        isin = grp["isin"].mode().iloc[0]
        out.append({"entity_id": ent, "isin": str(isin), "symbol": sym,
                    "adv_20d": float(adv_by_ent.get(ent) or 0)})
    out.sort(key=lambda r: -r["adv_20d"])
    return out


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(description="W1 raw-gap fetcher (T-290)")
    ap.add_argument("--item", required=True,
                    choices=["bse_industry", "bhavcopy", "nse_announcements"])
    ap.add_argument("--raw-root", type=Path, default=RAW_ROOT)
    ap.add_argument("--panel", type=Path,
                    default=Path("D:/RealityEngine/t260_v5/forward_panel.parquet"))
    ap.add_argument("--extra-csv", type=Path,
                    default=Path("D:/RealityEngine/t260_v7/company_industry_extra.csv"))
    ap.add_argument("--ei-db", type=Path,
                    default=Path("C:/Users/warri/Downloads/Info_Diffusion_Model/"
                                 "reality_engine/data/equity_intelligence.db"))
    ap.add_argument("--snapshot", type=Path,
                    default=Path("C:/Users/warri/Downloads/Info_Diffusion_Model/"
                                 "reality_engine/data/snapshots/truth_2026-12-08.duckdb"))
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--min-interval", type=float, default=2.0)
    args = ap.parse_args(argv)
    pacer = HostPacer(min_interval_sec=args.min_interval)
    masters = args.raw_root / "masters"

    if args.item == "bse_industry":
        unlab, v5null = compute_unlabelled(args.panel, args.extra_csv, args.ei_db)
        targets = unlab | v5null
        print(f"unlabelled(EI+extra)={len(unlab)} v5-sector-null={len(v5null)} "
              f"union={len(targets)}", flush=True)
        scrip_map = load_bse_masters(masters)
        snap_scrip, snap_symbol = load_snapshot_maps(args.snapshot)
        for isin, v in snap_scrip.items():
            scrip_map.setdefault(isin, v)
        symbol_map = load_nse_equity_symbols(masters)
        for isin, sym in snap_symbol.items():
            symbol_map.setdefault(isin, {"symbol": sym, "series": "EQ"})
        print(f"scrip_map={len(scrip_map)} symbol_map={len(symbol_map)}", flush=True)
        out = args.raw_root / "bse_industry"
        result = fetch_bse_industry(
            sorted(targets), scrip_map, symbol_map, out, pacer=pacer,
            limit=args.limit or None)
        print(json.dumps(result, indent=1, default=str), flush=True)
        return 0

    if args.item == "bhavcopy":
        out = args.raw_root / "nse_bhavcopy"
        out.mkdir(parents=True, exist_ok=True)
        manifest = ManifestWriter(out)
        session = _nse_session()
        from reality_engine.config import NSE_HEADERS
        try:
            session.get("https://www.nseindia.com", headers=NSE_HEADERS, timeout=15)
        except Exception:
            pass
        targets = [date(2019, 10, 27), date(2020, 2, 1), date(2020, 11, 14),
                   date(2022, 8, 8)]
        from datetime import timedelta
        neighbours = [targets[0] - timedelta(days=2), targets[0] + timedelta(days=1),
                      targets[1] - timedelta(days=1), targets[1] + timedelta(days=2),
                      targets[2] - timedelta(days=1), targets[2] + timedelta(days=2),
                      targets[3] - timedelta(days=3), targets[3] + timedelta(days=1)]
        fetched: Dict[str, Dict[str, Any]] = {}
        for d in neighbours + targets:
            if d.isoformat() in fetched:
                continue
            res = fetch_bhavcopy_session(d, out, pacer, manifest, session=session)
            fetched[d.isoformat()] = res
            print(d, res.get("ok"), res.get("rows"), res.get("content_dates"),
                  res.get("md5"), res.get("reason"), flush=True)
        symbols = ["RELIANCE", "TCS", "HDFCBANK"]
        for i, d in enumerate(targets):
            nxt = neighbours[2 * i + 1]
            cur = fetched.get(d.isoformat(), {})
            nxt_res = fetched.get(nxt.isoformat(), {})
            for sym in symbols:
                print(f"spot {d} {sym}: close={cur.get('closes', {}).get(sym)} "
                      f"next({nxt}) prevclose={nxt_res.get('prev_closes', {}).get(sym)}",
                      flush=True)
        return 0

    if args.item == "nse_announcements":
        nse_only = nse_only_panel_entities(args.panel, masters, args.snapshot)
        print(f"nse-only panel entities with symbol={len(nse_only)}", flush=True)
        todo = nse_only[:args.limit] if args.limit else nse_only
        out = args.raw_root / "nse_announcements"
        out.mkdir(parents=True, exist_ok=True)
        manifest = ManifestWriter(out)
        session = _nse_session()
        from reality_engine.config import NSE_HEADERS
        try:
            session.get("https://www.nseindia.com", headers=NSE_HEADERS, timeout=15)
        except Exception:
            pass
        summary = []
        for rec in todo:
            sym, isin = rec["symbol"], rec["isin"]
            existing = out / f"{sym}.json"
            if existing.is_file() and existing.stat().st_size > 2:
                items = announcement_items(
                    json.loads(existing.read_text(encoding="utf-8")))
                first, last = _items_date_span(items)
                res = {"symbol": sym, "isin": isin, "items": len(items),
                       "first": first, "last": last, "file": str(existing),
                       "mode": "resumed"}
            else:
                res = fetch_nse_announcements_for_symbol(
                    sym, isin, out, pacer, manifest, session=session,
                    listing_year=0)
            summary.append(res)
            print(res["symbol"], res["items"], res["mode"], res["first"], "->",
                  res["last"], flush=True)
        with open(out / "coverage_2026-12-09.csv", "w", newline="",
                  encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=["symbol", "isin", "items", "mode",
                                               "first", "last", "file"])
            w.writeheader()
            for r in summary:
                w.writerow({k: r.get(k, "") for k in
                            ("symbol", "isin", "items", "mode", "first", "last", "file")})
        print(f"done {len(summary)} symbols, items={sum(r['items'] for r in summary)}",
              flush=True)
        return 0
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
