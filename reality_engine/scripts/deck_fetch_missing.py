#!/usr/bin/env python3
"""Fetch missing investor presentations from BSE/NSE, verify in memory, stream to Drive.

State is one SQLite ledger (no PDFs on local disk). Every 500 newly uploaded files,
new rows are appended to fetched_catalogue.csv with the deck catalogue's columns.
"""
import argparse
import collections
import csv
import datetime
import hashlib
import json
import logging
import os
import re
import shutil
import sqlite3
import statistics
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request

try:
    from reality_engine.scripts import deck_catalogue as dc
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import deck_catalogue as dc

BSE_ATTACH = "https://www.bseindia.com/xml-data/corpfiling/AttachHis/"
REMOTE_DEFAULT = "gdrive_neo:InfoDiffusion_archive/deck_fetch_20261222"
LEDGER_COLS = [
    "key", "url", "http_status", "bytes", "sha256", "pages", "slide_like", "drive_path",
    "known_at", "time", "result", "same_as", "reason", "exchange", "fetch_order",
    "title", "company_name", "attempts", "duration_s", "error",
]
FINAL_RESULTS = {"uploaded", "same_as", "skipped_title", "invalid_pdf", "http_404", "http_410",
                 "drive_conflict", "verify_failed"}

# ------------------------------------------------------------------ titles to skip

def has_presentation_file_cue(text):
    t = (text or "").lower()
    return bool(re.search(r"enclos|enclsoed|attach|annex|upload|submit|submissi|herewith|copy\s+of", t) and
                re.search(r"presentation|presentaton|presenation|\bppt\b|\bdeck\b|slides?", t))


OUTCOME_DECK_RX = re.compile(
    r"^(?:analyst\s+presentation|investor/analyst\s+presentation|"
    r"presentation\s+made\s+at\s+the\s+analyst\s+meet)|analyst\s+presentation\s+q[1-4]", re.I)
BODY_PRESENTATION_RX = re.compile(
    r"presentation|presentaton|presenation|\bppt\b|\bdeck\b|slides?", re.I)
OUTCOME_LETTER_RX = re.compile(
    r"^analysts?\s*/\s*institutional\s+investors\s+meet\s*-\s*presentation", re.I)


def split_title(title):
    t = dc.clean(title)
    if "|" in t:
        a, b = t.split("|", 1)
        return a.strip(), b.strip()
    return "", t


def skip_title_reason(title):
    """Return a reason for titles clearly not a presentation deck, else ''.

    Wrongly fetched is cheap, wrongly skipped is not: when in doubt keep. Held
    PDF probes showed the earlier title rules skipped real presentations under
    meeting-intimation / press-release / outcome categories, so those are kept
    whenever the title/category is a results or presentation filing; only clear
    outcome letters and pure notice/transcript titles stay skipped.
    """
    cat, body = split_title(title)
    c, b = cat.lower(), body.lower()
    t = (c + " " + b).strip()
    bpres = bool(BODY_PRESENTATION_RX.search(b))
    if re.search(r"\btranscripts?\b|\bnewspaper\b|\bnews\s+paper\b|"
                 r"\baudio\s+recording\b|\bvideo\s+recording\b", t):
        return "transcript_or_newspaper"
    # Outcome letters: only skip clear letter-only shapes; anything with a
    # presentation deliverable or results-presentation title is kept below.
    if re.search(r"\boutcome\b", c):
        excl = (bool(OUTCOME_LETTER_RX.match(b.strip()))
                or "presentation made to the participants" in b
                or ("presentation made to the analyst/institutional investor" in b
                    and "this is further" in b))
        if excl and not has_presentation_file_cue(b):
            return "outcome_letter"
        ok = (bpres or has_presentation_file_cue(b) or bool(OUTCOME_DECK_RX.search(b.strip()))
              or (c.strip() == "outcome of board meeting"
                  and re.search(r"financial\s+results?", b)
                  and re.search(r"investor\s+presentation", b)))
        if not ok:
            return "outcome_letter"
    # Results-labelled titles are held/queued presentations (12,596 in the
    # catalogue); never skip them on a title keyword alone.
    if dc.classify_kind(title) == "results_presentation":
        return ""
    # NSE tags actual presentation files with the exact category "Investor Presentation".
    if c.strip() == "investor presentation":
        return ""
    # BSE "-Investor Presentation" category with only Schedule III boilerplate and
    # no presentation word in the body was previously skipped via the bare
    # schedule match; keep skipping those cover letters.
    if (c.endswith("-investor presentation")
            and not bpres and re.search(r"\bschedule\b", t)
            and not has_presentation_file_cue(t)):
        return "notice_without_presentation"
    if re.search(r"\bpress\s+release\b|\bmedia\s+release\b|\bpress\s+note\b", t):
        if has_presentation_file_cue(t) or bpres or re.search(
                r"press\s+release\s+(?:and|&|along\s*with|alongwith)\s+"
                r"(?:investor[s']?|earnings?|analyst[s']?|corporate)\s+presentation|"
                r"(?:investor[s']?|earnings?|analyst[s']?|corporate)\s+presentation\s+"
                r"(?:and|&|along\s+with)\s+press\s+release", t):
            pass
        else:
            return "press_release"
    if re.search(
            r"\b(?:scheduled|call\s+notice|notice\s+of|dial[\s-]?in|webcast|"
            r"conference\s+call\s+(?:details|link)|earnings?\s+call\s+(?:details|link)|"
            r"meet\s+(?:is|are|will\s+be)\s+(?:held|scheduled|convened))\b"
            r"|\bschedule\b(?!\s*(?:i{1,3}|iv|v|[1-4])\b)", t):
        if not (has_presentation_file_cue(t) or bpres):
            return "schedule_or_call_notice"
    if re.search(r"\bintimation\b", t) and not has_presentation_file_cue(t):
        if re.search(r"\b(?:analyst|investor|earnings?|call)\b", t) and re.search(
                r"\b(?:meet|call|presentation)\b", t):
            if re.search(
                    r"schedule|scheduled|invite|webcast|link|call\s+details|to\s+be\s+held|"
                    r"will\s+be\s+held|conference\s+call|earnings?\s+call|analyst[s]?\s+meet|"
                    r"investor[s]?\s+meet", t):
                if not bpres:
                    return "meet_or_call_notice"
    if re.search(
            r"\b(?:resolves|resolved|restores?|restored|regularis\w*|regulariz\w*|clarif\w*|"
            r"announces?|announced|approves?|approved|appoints?|appointed|bags?|wins?|"
            r"receives?|awarded?)\b", b) and not bpres and not re.search(
            r"\bq[1-4]\b|quarter|fy|results?|earnings?|revenue|profit|ebitda|analyst|"
            r"investor\s+meet|conference\s+call|unaudited|audited|standalone|consolidated|financial", b):
        return "press_release_style"
    return ""


# ------------------------------------------------------------------ URL / Drive path

def resolve_url(url):
    if str(url).startswith("bse:"):
        return BSE_ATTACH + str(url)[4:]
    if str(url).startswith(("http://", "https://")):
        return str(url)
    return ""


def safe_part(s, default="unknown"):
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", str(s or "").strip()).strip("._")
    return s[:120] or default


def destination_path(row, master_by_isin, remote_root):
    """Relative path under remote_root: <bse|nse>/<code>/<date>_<id>.pdf."""
    ex = (row.get("exchange") or "").upper()
    ex_l = "bse" if ex == "BSE" else "nse"
    isin = row.get("company_isin") or ""
    master = master_by_isin.get(isin) or {}
    symbol = row.get("symbol") or ""
    if ex_l == "bse":
        code = master.get("bse_code") or symbol or isin
        raw = str(row.get("url") or "")
        if raw.startswith("bse:"):
            idpart = raw[4:]
            if idpart.lower().endswith(".pdf"):
                idpart = idpart[:-4]
        else:
            idpart = os.path.basename(raw.split("?")[0]) or row.get("key", "file")
            if idpart.lower().endswith(".pdf"):
                idpart = idpart[:-4]
        idpart = safe_part(idpart, "file")
    else:
        code = symbol or master.get("nse_symbol") or isin
        raw = resolve_url(row.get("url"))
        base = os.path.basename(raw.split("?")[0]) if raw else ""
        if not base:
            base = safe_part(row.get("key", "file"), "file") + ".pdf"
        if not base.lower().endswith(".pdf"):
            base += ".pdf"
        idpart = safe_part(base[:-4], "file")
    date = re.sub(r"[^0-9]", "", str(row.get("known_at") or "")[:10]) or "00000000"
    fname = "%s_%s.pdf" % (date, idpart)
    return "%s/%s/%s/%s" % (remote_root.rstrip("/"), ex_l, safe_part(code, "unknown"), fname)


# ------------------------------------------------------------------ PDF / HTTP helpers

def browser_headers(url):
    host = "bseindia.com" if "bseindia.com" in url else "nseindia.com"
    referer = "https://www.bseindia.com/" if host == "bseindia.com" else "https://www.nseindia.com/"
    return {
        "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"),
        "Accept": ("text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,"
                   "image/webp,application/pdf,*/*;q=0.8"),
        "Accept-Language": "en-IN,en;q=0.9",
        "Accept-Encoding": "identity",
        "Referer": referer,
        "Connection": "close",
    }


def http_get(url, timeout=60):
    """Return (status:int, content_type:str, body:bytes, error:str)."""
    req = urllib.request.Request(url, headers=browser_headers(url))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = int(getattr(resp, "status", resp.getcode()))
            return (status, resp.headers.get("Content-Type", ""), resp.read(), "")
    except urllib.error.HTTPError as e:
        try:
            body = e.read(8192)
        except Exception:
            body = b""
        return (int(e.code), e.headers.get("Content-Type", "") if e.headers else "", body,
                "HTTP %s %s" % (e.code, e.reason))
    except Exception as e:
        return (0, "", b"", "%s: %s" % (type(e).__name__, e))


def is_refusal(status, content_type, body):
    if status in (403, 429):
        return True
    if status == 200 and not body.startswith(b"%PDF"):
        head = body[:16384].decode("utf-8", "ignore").lower()
        if any(k in head for k in ("captcha", "verify you are human", "unusual traffic",
                                   "too many requests", "access denied", "cf-chl",
                                   "challenge-platform", "robot check", "ddos protection",
                                   "just a moment", "please enable javascript")):
            return True
    return False


def slide_like_metrics(pages, ratios):
    if pages < 5 or not ratios:
        return "no"
    return "yes" if statistics.median(ratios) >= 1.1 else "no"


def probe_pdf(data):
    """Validate PDF header/open/pages and compute page count + slide-like flag."""
    if not data[:5] == b"%PDF-":
        raise ValueError("missing PDF header")
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    doc = fitz.open(stream=data, filetype="pdf")
    try:
        pages = len(doc)
        if pages <= 0:
            raise ValueError("zero pages")
        ratios = []
        picks = sorted({0, min(1, pages - 1), pages // 2, pages - 1})
        for i in picks:
            r = doc[i].rect
            if r.height > 0:
                ratios.append(r.width / r.height)
        return {"pages": pages, "slide_like": slide_like_metrics(pages, ratios)}
    finally:
        doc.close()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def next_morning(now, hour=8):
    local = datetime.datetime.fromtimestamp(now)
    cand = local.replace(hour=hour, minute=0, second=0, microsecond=0)
    if cand.timestamp() <= now:
        cand += datetime.timedelta(days=1)
    return cand.timestamp()


# ------------------------------------------------------------------ SQLite ledger

CREATE_SQL = """
CREATE TABLE IF NOT EXISTS ledger(
  key TEXT PRIMARY KEY,
  url TEXT, http_status TEXT, bytes INTEGER, sha256 TEXT, pages INTEGER,
  slide_like TEXT, drive_path TEXT, known_at TEXT, time TEXT, result TEXT,
  same_as TEXT, reason TEXT, exchange TEXT, fetch_order INTEGER, title TEXT,
  company_name TEXT, attempts INTEGER DEFAULT 0, duration_s REAL, error TEXT
);
CREATE TABLE IF NOT EXISTS exchange_state(
  exchange TEXT PRIMARY KEY,
  blocked_until REAL DEFAULT 0,
  stage INTEGER DEFAULT 0,
  night_stopped INTEGER DEFAULT 0,
  last_request_ts REAL DEFAULT 0,
  last_http TEXT,
  last_error TEXT,
  updated_at TEXT,
  failure_streak INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS meta(k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS sha_reservation(
  sha256 TEXT PRIMARY KEY,
  key TEXT,
  reserved_at REAL
);
"""


class Ledger:
    def __init__(self, path):
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        self.lock = threading.RLock()
        self.conn = sqlite3.connect(path, check_same_thread=False, timeout=60)
        self.conn.row_factory = sqlite3.Row
        with self.lock:
            self.conn.executescript(CREATE_SQL)
            cols = {r[1] for r in self.conn.execute("PRAGMA table_info(exchange_state)")}
            if "failure_streak" not in cols:
                self.conn.execute("ALTER TABLE exchange_state ADD COLUMN failure_streak INTEGER DEFAULT 0")
            self.conn.execute("PRAGMA synchronous=NORMAL")
            self.conn.execute("PRAGMA journal_mode=DELETE")
            self.conn.commit()

    def meta_get(self, key, default=None):
        with self.lock:
            r = self.conn.execute("SELECT v FROM meta WHERE k=?", (key,)).fetchone()
        return r["v"] if r else default

    def meta_set(self, key, value):
        with self.lock:
            self.conn.execute("INSERT INTO meta(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                              (key, str(value)))
            self.conn.commit()

    def ensure_item(self, row):
        self.ensure_items([row])

    def ensure_items(self, rows):
        data = [(r["key"], r.get("url", ""), r.get("exchange", ""),
                 int(r.get("fetch_order") or 0), r.get("known_at", ""),
                 r.get("title", ""), r.get("company_name", "")) for r in rows]
        with self.lock:
            self.conn.executemany(
                "INSERT OR IGNORE INTO ledger("
                "key,url,exchange,fetch_order,known_at,title,company_name,result) "
                "VALUES(?,?,?,?,?,?,?,'')", data)
            self.conn.commit()

    def _apply_updates_locked(self, updates):
        for key, fields in updates:
            cols, vals = [], []
            for k, v in fields.items():
                if k not in LEDGER_COLS:
                    raise ValueError("unknown ledger column " + k)
                cols.append(k + "=?")
                vals.append(v)
            vals.append(key)
            self.conn.execute("UPDATE ledger SET " + ", ".join(cols) + " WHERE key=?", vals)

    def apply_updates(self, updates):
        """Apply (key, fields) updates in one transaction."""
        if not updates:
            return
        with self.lock:
            self._apply_updates_locked(updates)
            self.conn.commit()

    def prepare_items(self, rows, updates):
        """Insert all new rows and apply title-skip updates in ONE transaction."""
        data = [(r["key"], r.get("url", ""), r.get("exchange", ""),
                 int(r.get("fetch_order") or 0), r.get("known_at", ""),
                 r.get("title", ""), r.get("company_name", "")) for r in rows]
        with self.lock:
            if data:
                self.conn.executemany(
                    "INSERT OR IGNORE INTO ledger("
                    "key,url,exchange,fetch_order,known_at,title,company_name,result) "
                    "VALUES(?,?,?,?,?,?,?,'')", data)
            if updates:
                self._apply_updates_locked(updates)
            self.conn.commit()

    def update(self, key, **fields):
        if not fields:
            return
        cols, vals = [], []
        for k, v in fields.items():
            if k not in LEDGER_COLS:
                raise ValueError("unknown ledger column " + k)
            cols.append(k + "=?")
            vals.append(v)
        vals.append(key)
        with self.lock:
            self.conn.execute("UPDATE ledger SET " + ", ".join(cols) + " WHERE key=?", vals)
            self.conn.commit()

    def get(self, key):
        with self.lock:
            r = self.conn.execute("SELECT * FROM ledger WHERE key=?", (key,)).fetchone()
        return dict(r) if r else None

    def all_rows(self, where="", params=(), order="fetch_order, key"):
        q = "SELECT * FROM ledger"
        if where:
            q += " WHERE " + where
        q += " ORDER BY " + order
        with self.lock:
            return [dict(r) for r in self.conn.execute(q, params).fetchall()]

    def pending(self):
        return self.all_rows("result NOT IN (%s)" % ",".join("?" * len(FINAL_RESULTS)),
                             tuple(sorted(FINAL_RESULTS)))

    def ensure_exchange(self, exchange):
        with self.lock:
            self.conn.execute("INSERT OR IGNORE INTO exchange_state(exchange) VALUES(?)", (exchange,))
            self.conn.commit()
            r = self.conn.execute("SELECT * FROM exchange_state WHERE exchange=?", (exchange,)).fetchone()
        return dict(r)

    def exchange_update(self, exchange, **fields):
        self.ensure_exchange(exchange)
        cols = []
        vals = []
        for k, v in fields.items():
            cols.append(k + "=?")
            vals.append(v)
        vals.append(exchange)
        with self.lock:
            self.conn.execute("UPDATE exchange_state SET " + ", ".join(cols) + " WHERE exchange=?", vals)
            self.conn.commit()

    def exchange_get(self, exchange):
        return self.ensure_exchange(exchange)

    def exchange_all(self):
        with self.lock:
            return [dict(r) for r in self.conn.execute("SELECT * FROM exchange_state").fetchall()]

    def reserve_sha(self, sha, key, now=None, ttl=1800.0):
        """Cross-process sha reservation under a SQLite write transaction.

        Reservations older than ttl seconds (default 30 min) are released first.
        Returns None when this key owns the reservation, else the other owner's key.
        """
        now = time.time() if now is None else float(now)
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute("DELETE FROM sha_reservation WHERE reserved_at < ?",
                                  (now - float(ttl),))
                row = self.conn.execute(
                    "SELECT key FROM sha_reservation WHERE sha256=?", (sha,)).fetchone()
                if row is not None and row["key"] != key:
                    self.conn.commit()
                    return row["key"]
                self.conn.execute(
                    "INSERT INTO sha_reservation(sha256,key,reserved_at) VALUES(?,?,?) "
                    "ON CONFLICT(sha256) DO UPDATE SET key=excluded.key, reserved_at=excluded.reserved_at",
                    (sha, key, now))
                self.conn.commit()
                return None
            except Exception:
                self.conn.rollback()
                raise

    def release_sha(self, sha, key, resolved=False):
        """Release this key's reservation and resolve any partner rows waiting on it."""
        with self.lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                self.conn.execute(
                    "DELETE FROM sha_reservation WHERE sha256=? AND key=?", (sha, key))
                if resolved:
                    self.conn.execute(
                        "UPDATE ledger SET result='same_as', same_as=?, error='' "
                        "WHERE result='retry' AND same_as=?", (key, key))
                else:
                    self.conn.execute(
                        "UPDATE ledger SET same_as='', error='reservation released; retry' "
                        "WHERE result='retry' AND same_as=?", (key,))
                self.conn.commit()
            except Exception:
                self.conn.rollback()
                raise

    def active_reservations(self):
        with self.lock:
            return [dict(r) for r in self.conn.execute(
                "SELECT sha256, key, reserved_at FROM sha_reservation ORDER BY sha256").fetchall()]


# ------------------------------------------------------------------ storage / catalogue

class RcloneStorage:
    def __init__(self, rclone_bin, log):
        self.exe = rclone_bin or shutil.which("rclone") or "rclone"
        self.log = log

    def _run(self, args, input_bytes=None, timeout=300):
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        return subprocess.run([self.exe] + args, input=input_bytes, capture_output=True,
                              timeout=timeout, creationflags=flags)

    def about_json(self, remote):
        r = self._run(["about", remote, "--json"], timeout=120)
        if r.returncode:
            raise RuntimeError("rclone about failed: " + r.stderr.decode("utf-8", "ignore")[:200])
        return json.loads(r.stdout.decode("utf-8"))

    def upload(self, dest, data):
        # --immutable refuses to modify/overwrite existing Drive files.
        r = self._run(["rcat", "--immutable", "--size", str(len(data)), dest], input_bytes=data, timeout=600)
        if r.returncode:
            raise RuntimeError("rclone rcat failed: " + r.stderr.decode("utf-8", "ignore")[:300])

    def remote_size(self, dest):
        r = self._run(["lsjson", "--stat", dest], timeout=120)
        if r.returncode:
            return None
        try:
            obj = json.loads(r.stdout.decode("utf-8"))
            if isinstance(obj, list):
                obj = obj[0] if obj else {}
            return int(obj.get("Size"))
        except Exception:
            return None

    def download(self, dest):
        r = self._run(["cat", dest], timeout=300)
        if r.returncode:
            return None
        return r.stdout


def load_held_shas(paths):
    shas = set()
    for p in paths or []:
        if not p or not os.path.exists(p):
            continue
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                if r.get("sha256"):
                    shas.add(r["sha256"])
    return shas


def build_catalogue_rows(new_recs, missing_by_key, companies, context_paths):
    """Build catalogue rows for newly uploaded records using deck_catalogue rules.

    Existing group ids (held/trial/fetched catalogue rows) are preserved; new-only
    clusters get fresh ids above the old numeric maximum, so ids stay stable across runs.
    """
    context_decks = []
    orig_group = {}
    for p in context_paths or []:
        if not p or not os.path.exists(p):
            continue
        with open(p, encoding="utf-8-sig", newline="") as f:
            for r in csv.DictReader(f):
                sha = r.get("sha256", "")
                if not sha:
                    continue
                if r.get("group"):
                    orig_group.setdefault(sha, r["group"])
                context_decks.append({
                    "sha256": sha, "exchange": r.get("exchange", ""),
                    "symbol": r.get("symbol", ""), "isin": r.get("isin", ""),
                    "known_at": r.get("known_at", ""), "title": r.get("title", ""),
                    "url": "", "company": r.get("company_name", ""),
                })
    # Deduplicate context rows by sha (same row may exist in held + fetched catalogues).
    seen_ctx = set()
    dedup_ctx = []
    for d in context_decks:
        if d["sha256"] in seen_ctx:
            continue
        seen_ctx.add(d["sha256"])
        dedup_ctx.append(d)
    context_decks = dedup_ctx
    new_decks = []
    for rec in new_recs:
        mr = missing_by_key.get(rec["key"], {})
        new_decks.append({
            "sha256": rec["sha256"], "exchange": mr.get("exchange", rec.get("exchange", "")),
            "symbol": mr.get("symbol", ""), "isin": mr.get("company_isin") or mr.get("isin", ""),
            "known_at": mr.get("known_at", rec.get("known_at", "")),
            "title": mr.get("title", rec.get("title", "")), "url": mr.get("url", ""),
            "company": mr.get("company_name", ""),
        })
    if not new_decks:
        return []
    rows = dc.build_rows(context_decks + new_decks, companies)
    dc.assign_groups(rows)
    dc.assign_replaces(rows)
    dc.assign_order(rows)
    maxnum = 0
    for gid in orig_group.values():
        if gid.startswith("G") and gid[1:].isdigit():
            maxnum = max(maxnum, int(gid[1:]))
    clusters = collections.defaultdict(list)
    for x in rows:
        clusters[x["group"]].append(x)
    # Assign stable ids: preserve existing context group id when a cluster touches context;
    # new-only clusters get fresh ids in deterministic cluster order.
    cluster_order = []
    for gid, members in clusters.items():
        olds = {orig_group[m["sha256"]] for m in members if m["sha256"] in orig_group}
        cluster_order.append((min(m["known_at"] for m in members),
                              min(m["sha256"] for m in members), gid, members, olds))
    cluster_order.sort(key=lambda t: (t[0], t[1]))
    nextnum = maxnum + 1
    for _, _, gid, members, olds in cluster_order:
        if olds:
            target = sorted(olds)[0]
        else:
            target = "G%06d" % nextnum
            nextnum += 1
        for m in members:
            m["group"] = target
    want = {d["sha256"] for d in new_decks}
    out = []
    by_sha = {r["sha256"]: r for r in rows if r["sha256"] in want}
    for rec in new_recs:
        r = by_sha.get(rec["sha256"])
        if not r:
            continue
        mr = missing_by_key.get(rec["key"], {})
        r["isin_filed"] = mr.get("isin", r.get("isin_filed", ""))
        if mr.get("company_name"):
            r["company_name"] = mr["company_name"]
        if mr.get("sector"):
            r["sector"] = mr["sector"]
        if mr.get("known_at"):
            r["known_at"] = mr["known_at"]
        if mr.get("exchange"):
            r["exchange"] = mr["exchange"]
        if mr.get("symbol"):
            r["symbol"] = mr["symbol"]
        out.append(r)
    out.sort(key=lambda x: (x.get("order", 0), x.get("sha256", "")))
    return out


def append_fetched_catalogue(path, rows):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    exists = os.path.exists(path) and os.path.getsize(path) > 0
    with open(path, "a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=dc.FIELDS, extrasaction="ignore")
        if not exists:
            w.writeheader()
        for r in rows:
            w.writerow(r)


def existing_fetched_shas(path):
    shas = set()
    if not path or not os.path.exists(path):
        return shas
    with open(path, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            if r.get("sha256"):
                shas.add(r["sha256"])
    return shas


# ------------------------------------------------------------------ engine

class FetchEngine:
    def __init__(self, ledger, storage, missing_rows, master_by_isin, companies,
                 held_shas, remote_root, log, *, http_get_fn=None, probe_fn=None,
                 min_interval=3.0, refusal_wait=3600, pilot_size=60, max_total_gb=80,
                 min_free_factor=2.0, catalogue_path=None, missing_by_key=None,
                 context_paths=None, catalogue_batch=500):
        self.ledger = ledger
        self.storage = storage
        self.rows = missing_rows
        self.missing_by_key = missing_by_key or {r["key"]: r for r in missing_rows}
        self.master = master_by_isin
        self.companies = companies
        self.held = set(held_shas)
        self.remote_root = remote_root.rstrip("/")
        self.remote_about = remote_root.split(":", 1)[0] + ":"
        self.log = log
        self.http_get_fn = http_get_fn or http_get
        self.probe_fn = probe_fn or probe_pdf
        self.min_interval = float(min_interval)
        self.refusal_wait = float(refusal_wait)
        self.pilot_size = int(pilot_size)
        self.max_total_bytes = float(max_total_gb) * 1e9
        self.min_free_factor = float(min_free_factor)
        self.catalogue_path = catalogue_path
        self.context_paths = context_paths or []
        self.catalogue_batch = int(catalogue_batch)
        self.sha_map = {}
        self.uploaded_cache = set()
        self.log_lock = threading.Lock()
        self.ledger_lock = threading.RLock()
        self.flush_lock = threading.Lock()
        self.flushed_shas = existing_fetched_shas(self.catalogue_path)
        self.pending_catalogue_count = 0
        self._init_shas()
        if self.catalogue_path:
            self.pending_catalogue_count = sum(
                1 for r in self.ledger.all_rows("result='uploaded'")
                if r.get("sha256") and r["sha256"] not in self.flushed_shas)

    def _init_shas(self):
        for r in self.ledger.all_rows("result='uploaded'"):
            if r.get("sha256"):
                self.sha_map.setdefault(r["sha256"], r["key"])
        for r in self.ledger.all_rows("result IN ('uploaded','same_as')"):
            if r.get("sha256"):
                self.uploaded_cache.add(r["sha256"])

    def logmsg(self, msg):
        with self.log_lock:
            self.log(msg)

    def prepare_items(self):
        """Insert fetchable items and mark title-skipped ones in one transaction.

        Previously skipped_title rows whose title now passes the extended rules are
        returned to the queue (result cleared, reason cleared, url resolved).
        """
        skipped = []
        unskipped = []
        state = {r["key"]: (r.get("result"), r.get("reason"))
                 for r in self.ledger.all_rows()}
        updates = []
        for row in self.rows:
            key = row["key"]
            if state.get(key, ("", ""))[0] in ("uploaded", "same_as"):
                continue
            reason = skip_title_reason(row.get("title", ""))
            if reason:
                if state.get(key) != ("skipped_title", reason):
                    updates.append((key, {"result": "skipped_title", "reason": reason,
                                          "url": resolve_url(row.get("url", ""))}))
                skipped.append((row, reason))
            elif state.get(key, ("", ""))[0] == "skipped_title":
                updates.append((key, {"result": "", "reason": "",
                                      "url": resolve_url(row.get("url", ""))}))
                unskipped.append(row)
        self.ledger.prepare_items(self.rows, updates)
        if unskipped:
            self.logmsg("UNSKIPPED_TITLES %d" % len(unskipped))
        return skipped

    def write_skipped_list(self, path):
        rows = self.ledger.all_rows("result='skipped_title'")
        parent = os.path.dirname(os.path.abspath(path))
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(path, "w", encoding="utf-8", newline="") as f:
            f.write("fetch_order\texchange\tcompany\tknown_at\treason\turl\ttitle\n")
            for r in rows:
                f.write("%s\t%s\t%s\t%s\t%s\t%s\t%s\n" % (
                    r.get("fetch_order", ""), r.get("exchange", ""), r.get("company_name", ""),
                    r.get("known_at", ""), r.get("reason", ""), r.get("url", ""),
                    (r.get("title", "") or "").replace("\t", " ").replace("\n", " ")))
        return len(rows)

    def _ensure_state_reset_if_not_refusal(self, ex):
        st = self.ledger.exchange_get(ex)
        if st.get("stage") or st.get("blocked_until") or st.get("night_stopped"):
            self.ledger.exchange_update(ex, stage=0, blocked_until=0, night_stopped=0)

    def lift_expired_night_stop(self, ex, now=None):
        """A night stop ends when blocked_until passes (next day's scheduled run)."""
        now = time.time() if now is None else now
        st = self.ledger.exchange_get(ex)
        if st.get("night_stopped") and float(st.get("blocked_until") or 0) <= now:
            self.ledger.exchange_update(
                ex, stage=0, night_stopped=0, blocked_until=0, failure_streak=0,
                updated_at=datetime.datetime.now().isoformat(timespec="seconds"))
            self.logmsg("NIGHT_STOP_LIFTED exchange=%s" % ex)
            return True
        return False

    def _lift_all_night_stops(self, now=None):
        for st in self.ledger.exchange_all():
            if st.get("night_stopped"):
                self.lift_expired_night_stop(st["exchange"], now)

    def _record_soft_failure(self, ex, status, err):
        """401/406/503 pause the exchange like a refusal after three in a row."""
        st = self.ledger.exchange_get(ex)
        streak = int(st.get("failure_streak") or 0) + 1
        self.ledger.exchange_update(
            ex, failure_streak=0 if streak >= 3 else streak, last_http=str(status),
            last_error=(err or ("HTTP %s" % status))[:200],
            updated_at=datetime.datetime.now().isoformat(timespec="seconds"))
        if streak >= 3:
            return True
        self.logmsg("SOFT_REFUSAL exchange=%s status=%s streak=%d/3" % (ex, status, streak))
        return False

    def _reset_soft_failure(self, ex):
        st = self.ledger.exchange_get(ex)
        if st.get("failure_streak"):
            self.ledger.exchange_update(ex, failure_streak=0)

    def _record_refusal(self, ex, status, body, err):
        now = time.time()
        st = self.ledger.exchange_get(ex)
        http_code = str(status)
        if not st.get("stage"):
            until = now + self.refusal_wait
            self.ledger.exchange_update(
                ex, stage=1, blocked_until=until, last_request_ts=st.get("last_request_ts", 0),
                last_http=http_code, last_error=(err or "captcha/refusal")[:200],
                failure_streak=0,
                updated_at=datetime.datetime.now().isoformat(timespec="seconds"))
            self.logmsg("REFUSAL_FIRST exchange=%s status=%s blocked_until=%s" % (
                ex, http_code, datetime.datetime.fromtimestamp(until).isoformat(timespec="seconds")))
            return "first"
        until = next_morning(now)
        self.ledger.exchange_update(
            ex, stage=2, night_stopped=1, blocked_until=until, last_http=http_code,
            last_error=(err or "captcha/refusal")[:200], failure_streak=0,
            updated_at=datetime.datetime.now().isoformat(timespec="seconds"))
        self.logmsg("REFUSAL_SECOND exchange=%s status=%s STOPPED_FOR_NIGHT until=%s" % (
            ex, http_code, datetime.datetime.fromtimestamp(until).isoformat(timespec="seconds")))
        return "night"

    def process_row(self, row):
        """Fetch, validate, dedupe and upload one ledger row. Returns status label."""
        key, ex, url = row["key"], (row.get("exchange") or "").upper(), resolve_url(row.get("url", ""))
        self.lift_expired_night_stop(ex)
        st = self.ledger.exchange_get(ex)
        if st.get("night_stopped"):
            return "night"
        now = time.time()
        wait = st.get("last_request_ts", 0) + self.min_interval - now
        if wait > 0:
            time.sleep(wait)
        # persist request start time before the HTTP call
        now = time.time()
        self.ledger.exchange_update(ex, last_request_ts=now)
        attempts = int(row.get("attempts") or 0) + 1
        self.ledger.update(key, attempts=attempts)
        t0 = time.time()
        if not url:
            self.ledger.update(key, result="http_404", http_status="", error="no download URL",
                               time=datetime.datetime.now().isoformat(timespec="seconds"),
                               duration_s=round(time.time() - t0, 3))
            return "done"
        status, ctype, body, err = self.http_get_fn(url)
        soft_refusal = status in (401, 406, 503)
        refusal = is_refusal(status, ctype, body)
        if refusal or (soft_refusal and self._record_soft_failure(ex, status, err)):
            if not refusal:
                self.logmsg("SOFT_REFUSAL_THRESHOLD exchange=%s status=%s -> refusal" % (ex, status))
            action = self._record_refusal(ex, status, body, err)
            self.ledger.update(key, http_status=str(status), bytes=len(body), url=url,
                               time=datetime.datetime.now().isoformat(timespec="seconds"),
                               result="paused", error=(err or "refusal/captcha")[:200],
                               duration_s=round(time.time() - t0, 3))
            return action
        if not soft_refusal:
            self._reset_soft_failure(ex)
        self._ensure_state_reset_if_not_refusal(ex)
        if status != 200:
            if status in (404, 410):
                final = "http_%s" % status
            elif status == 0 or status >= 500 or status == 408:
                final = "retry"
            else:
                final = "http_%s" % status
            self.ledger.update(key, http_status=str(status), bytes=len(body), url=url,
                               result=final, error=(err or "")[:200],
                               time=datetime.datetime.now().isoformat(timespec="seconds"),
                               duration_s=round(time.time() - t0, 3))
            if final == "retry":
                self.logmsg("FETCH_RETRY %s exchange=%s status=%s err=%s" % (key, ex, status, err[:120]))
            return "done"
        # HTTP 200: validate PDF in memory
        try:
            info = self.probe_fn(body)
            sha = sha256_bytes(body)
        except Exception as e:
            self.ledger.update(key, http_status="200", bytes=len(body), url=url,
                               result="invalid_pdf", error=("%s: %s" % (type(e).__name__, e))[:200],
                               time=datetime.datetime.now().isoformat(timespec="seconds"),
                               duration_s=round(time.time() - t0, 3))
            self.logmsg("INVALID_PDF %s exchange=%s bytes=%d err=%s" % (key, ex, len(body), e))
            return "done"
        pages = int(info.get("pages") or 0)
        slide = info.get("slide_like", "no")
        # duplicate check against held + already fetched/uploaded; reserve sha under
        # lock before upload so two exchange workers cannot upload the same PDF.
        with self.ledger_lock:
            if sha in self.held:
                same = "held:" + sha
                self.ledger.update(
                    key, http_status="200", bytes=len(body), sha256=sha, pages=pages,
                    slide_like=slide, url=url, result="same_as", same_as=same, time=datetime.datetime.now().isoformat(timespec="seconds"),
                    error="", duration_s=round(time.time() - t0, 3))
                self.uploaded_cache.add(sha)
                self.logmsg("SAME_AS %s exchange=%s held sha=%s" % (key, ex, sha[:12]))
                return "done"
            if sha in self.sha_map and self.sha_map[sha] != key:
                same = self.sha_map[sha]
                self.ledger.update(
                    key, http_status="200", bytes=len(body), sha256=sha, pages=pages,
                    slide_like=slide, url=url, result="same_as", same_as=same,
                    time=datetime.datetime.now().isoformat(timespec="seconds"), error="",
                    duration_s=round(time.time() - t0, 3))
                self.uploaded_cache.add(sha)
                self.logmsg("SAME_AS %s exchange=%s fetched_key=%s sha=%s" % (key, ex, same, sha[:12]))
                return "done"
            other = self.ledger.reserve_sha(sha, key)
            if other is not None and other != key:
                # Partner waits on the reserving key; if that upload succeeds the
                # waiter becomes same_as, if it fails the waiter stays in the queue.
                self.ledger.update(
                    key, http_status="200", bytes=len(body), sha256=sha, pages=pages,
                    slide_like=slide, url=url, result="retry", same_as=other,
                    time=datetime.datetime.now().isoformat(timespec="seconds"),
                    error="sha256 reserved by %s" % other,
                    duration_s=round(time.time() - t0, 3))
                self.logmsg("WAIT_RESERVED %s exchange=%s reserved_key=%s sha=%s" % (
                    key, ex, other, sha[:12]))
                return "done"
        released = [False]

        def release(resolved):
            if not released[0]:
                released[0] = True
                self.ledger.release_sha(sha, key, resolved=resolved)

        try:
            dest = destination_path(self.missing_by_key.get(key, row), self.master, self.remote_root)
            self.ledger.update(
                key, http_status="200", bytes=len(body), sha256=sha, pages=pages, slide_like=slide,
                drive_path=dest, url=url, result="uploading", error="",
                time=datetime.datetime.now().isoformat(timespec="seconds"))
            try:
                self.storage.upload(dest, body)
                got = self.storage.remote_size(dest)
                if got is None:
                    raise RuntimeError("Drive size read-back failed")
                if int(got) != len(body):
                    raise RuntimeError("Drive size %s != %s" % (got, len(body)))
            except Exception as e:
                # never overwrite: if upload started/fails leave uploading for safe resume check
                self.ledger.update(key, result="uploading", error=("%s: %s" % (type(e).__name__, e))[:250],
                                   time=datetime.datetime.now().isoformat(timespec="seconds"))
                self.logmsg("UPLOAD_ERROR %s dest=%s err=%s" % (key, dest, e))
                return "upload_failed"
            with self.ledger_lock:
                self.sha_map[sha] = key
                self.uploaded_cache.add(sha)
                self.pending_catalogue_count += 1
            self.ledger.update(key, result="uploaded", same_as="", error="",
                               time=datetime.datetime.now().isoformat(timespec="seconds"),
                               duration_s=round(time.time() - t0, 3))
            release(True)
            self.logmsg("UPLOADED %s exchange=%s bytes=%d pages=%d slide=%s dest=%s" % (
                key, ex, len(body), pages, slide, dest))
            self.maybe_flush_catalogue()
            return "done"
        finally:
            release(False)

    def resume_uploading(self, row):
        """Handle a row left in uploading state by an interrupted run."""
        key, dest = row["key"], row.get("drive_path")
        if not dest:
            self.ledger.update(key, result="retry")
            return "retry"
        got = self.storage.remote_size(dest)
        if got is None:
            # nothing made it; re-fetch and upload fresh
            self.ledger.update(key, result="retry")
            return "retry"
        if row.get("bytes") is not None and int(got) == int(row["bytes"]):
            # verify content by hash in memory rather than trusting size alone if possible
            data = self.storage.download(dest)
            if data is not None and row.get("sha256") and sha256_bytes(data) == row["sha256"]:
                self.ledger.update(key, result="uploaded", same_as="", error="",
                                   time=datetime.datetime.now().isoformat(timespec="seconds"))
                with self.ledger_lock:
                    self.sha_map[row["sha256"]] = key
                    self.uploaded_cache.add(row["sha256"])
                    self.pending_catalogue_count += 1
                self.logmsg("RESUMED_UPLOAD %s dest=%s bytes=%s" % (key, dest, got))
                self.maybe_flush_catalogue()
                return "done"
            self.ledger.update(key, result="drive_conflict",
                               error="existing Drive file differs or failed hash check",
                               time=datetime.datetime.now().isoformat(timespec="seconds"))
            self.logmsg("DRIVE_CONFLICT %s dest=%s" % (key, dest))
            return "done"
        self.ledger.update(key, result="drive_conflict",
                           error="existing Drive size %s != %s" % (got, row.get("bytes")),
                           time=datetime.datetime.now().isoformat(timespec="seconds"))
        self.logmsg("DRIVE_CONFLICT %s dest=%s size=%s expected=%s" % (key, dest, got, row.get("bytes")))
        return "done"

    def wait_until(self, ts, stop_event=None):
        while True:
            now = time.time()
            if ts <= now:
                return True
            if stop_event is not None and stop_event.is_set():
                return False
            time.sleep(min(5.0, max(0.2, ts - now)))

    def run_pilot(self):
        """Fetch until pilot_size valid PDFs exist; report stats; return proceed bool or None if already done."""
        if self.ledger.meta_get("pilot_done") == "1":
            return None
        self._lift_all_night_stops()
        valid_rows = self.ledger.all_rows("result IN ('uploaded','same_as')", order="time, rowid")
        need = self.pilot_size - len(valid_rows)
        if need > 0:
            if not self.ledger.meta_get("pilot_started_at"):
                self.ledger.meta_set("pilot_started_at", datetime.datetime.now().isoformat(timespec="seconds"))
            pending = self.ledger.pending()
            # group queues by exchange preserving fetch_order
            queues = collections.OrderedDict()
            for r in pending:
                queues.setdefault(r.get("exchange") or "", collections.deque()).append(r)
            ex_order = sorted(queues.keys(), key=lambda e: (e != "BSE", e))
            done_loop = False
            while not done_loop:
                valid_count = len(self.ledger.all_rows("result IN ('uploaded','same_as')"))
                if valid_count >= self.pilot_size:
                    break
                # pick earliest pending row whose exchange is not blocked/night_stopped
                now = time.time()
                self._lift_all_night_stops(now)
                best = None
                all_states = {ex: self.ledger.exchange_get(ex) for ex in ex_order}
                eligible = []
                for ex in ex_order:
                    q = queues.get(ex)
                    if not q:
                        continue
                    st = all_states[ex]
                    if st.get("night_stopped"):
                        continue
                    if st.get("blocked_until", 0) > now:
                        continue
                    eligible.append((q[0].get("fetch_order") or 0, ex))
                if not eligible:
                    # all remaining queues blocked or night stopped?
                    active = [ex for ex in ex_order if queues.get(ex)]
                    if not active:
                        done_loop = True
                        break
                    if all(all_states[ex].get("night_stopped") for ex in active):
                        done_loop = True
                        break
                    wakes = [all_states[ex].get("blocked_until", 0) for ex in active
                             if not all_states[ex].get("night_stopped")
                             and all_states[ex].get("blocked_until", 0) > now]
                    if not wakes:
                        # only unblocked queues with empty? shouldn't happen
                        break
                    self.wait_until(min(wakes))
                    continue
                _, ex = min(eligible)
                row = queues[ex][0]
                if row.get("result") == "uploading":
                    action = self.resume_uploading(row)
                    if action == "done":
                        queues[ex].popleft()
                    else:
                        # retry: keep the row at the front so it is fetched/uploaded this run
                        queues[ex][0] = self.ledger.get(row["key"]) or row
                    continue
                row = self.ledger.get(row["key"]) or row
                action = self.process_row(row)
                if action == "first":
                    # keep same row at front; it will be retried after the 60-minute block
                    continue
                if action == "night":
                    continue
                if action == "upload_failed":
                    # retry later; avoid tight loop here
                    queues[ex].popleft()
                    continue
                queues[ex].popleft()
        return self.pilot_report()

    def pilot_report(self):
        rows = self.ledger.all_rows("result IN ('uploaded','same_as')", order="time, rowid")
        pilot_rows = rows[:self.pilot_size]
        if len(pilot_rows) < self.pilot_size:
            self.logmsg("PILOT_INCOMPLETE valid=%d expected=%d" % (len(pilot_rows), self.pilot_size))
            self.ledger.meta_set("pilot_stop", "incomplete")
            return False
        sizes = [int(r.get("bytes") or 0) for r in pilot_rows if r.get("bytes")]
        avg = sum(sizes) / len(sizes) if sizes else 0.0
        distinct = len({r.get("sha256") for r in pilot_rows if r.get("sha256")})
        slide = sum(1 for r in pilot_rows if r.get("slide_like") == "yes")
        non_skipped = [r for r in self.ledger.all_rows()
                       if r.get("result") != "skipped_title"]
        total_target = len(non_skipped)
        est_total = avg * total_target
        try:
            about = self.storage.about_json(self.remote_about)
            free_bytes = int(about.get("free") or 0)
        except Exception as e:
            self.logmsg("RCLONE_ABOUT_ERROR %s" % e)
            free_bytes = 0
        # time estimate from measured per-exchange durations in pilot
        durs = collections.defaultdict(list)
        cnts = collections.Counter()
        for r in pilot_rows:
            ex = r.get("exchange") or ""
            cnts[ex] += 1
            if r.get("duration_s") is not None:
                durs[ex].append(float(r["duration_s"]))
        pending_counts = collections.Counter(r.get("exchange") or "" for r in self.ledger.pending())
        est_secs = 0.0
        details = []
        for ex in sorted(set(list(pending_counts.keys()) + list(cnts.keys()))):
            if ex not in cnts:
                avg_dur = max(3.0, statistics.mean([x for xs in durs.values() for x in xs] or [3.0]))
            else:
                avg_dur = max(3.0, statistics.mean(durs.get(ex) or [3.0]))
            est_secs = max(est_secs, pending_counts.get(ex, 0) * avg_dur)
            details.append("%s_remaining=%d_avg_s=%.2f" % (ex, pending_counts.get(ex, 0), avg_dur))
        proceed = (est_total < self.max_total_bytes and
                   free_bytes >= self.min_free_factor * est_total and avg > 0)
        started = self.ledger.meta_get("pilot_started_at")
        elapsed = None
        if started:
            try:
                elapsed = max(0.0, (datetime.datetime.now() -
                                    datetime.datetime.fromisoformat(started)).total_seconds())
            except Exception:
                elapsed = None
        stats = {
            "n": len(pilot_rows), "distinct_sha": distinct, "slide_like": slide,
            "avg_bytes": avg, "total_estimate_bytes": est_total,
            "free_bytes": free_bytes, "time_estimate_hours": est_secs / 3600.0,
            "proceed": bool(proceed), "elapsed_pilot_s": elapsed,
            "pending_by_exchange": dict(pending_counts),
            "avg_duration_by_exchange": {ex: (statistics.mean(durs.get(ex) or [3.0]) if ex in durs else None)
                                          for ex in sorted(set(list(cnts.keys()) + list(pending_counts.keys())))},
        }
        self.ledger.meta_set("pilot_stats", json.dumps(stats, sort_keys=True))
        self.logmsg(
            "PILOT_DONE n=%d distinct_sha=%d slide_like=%d avg_bytes=%d avg_mb=%.2f "
            "total_est_gb=%.2f free_gb=%.2f time_est_h=%.2f elapsed_s=%s proceed=%s %s" % (
                stats["n"], distinct, slide, int(avg), avg / 1e6,
                est_total / 1e9, free_bytes / 1e9, est_secs / 3600.0,
                ("%.1f" % elapsed) if elapsed is not None else "?",
                "yes" if proceed else "no", " ".join(details)))
        if proceed:
            self.ledger.meta_set("pilot_done", "1")
            self.ledger.meta_set("pilot_stop", "")
            return True
        self.ledger.meta_set("pilot_stop", "threshold")
        self.logmsg("PILOT_STOP threshold_not_met total_est_gb=%.2f free_gb=%.2f avg_bytes=%d" % (
            est_total / 1e9, free_bytes / 1e9, int(avg)))
        return False

    def worker(self, exchange, stop_event=None):
        rows = [r for r in self.ledger.pending() if (r.get("exchange") or "") == exchange]
        for row in rows:
            if stop_event is not None and stop_event.is_set():
                return
            key = row["key"]
            while True:
                cur = self.ledger.get(key)
                if not cur or cur.get("result") in FINAL_RESULTS:
                    break
                if cur.get("result") == "uploading":
                    action = self.resume_uploading(cur)
                    if action == "retry":
                        row = cur
                        continue
                    break
                self.lift_expired_night_stop(exchange)
                st = self.ledger.exchange_get(exchange)
                if st.get("night_stopped"):
                    return
                now = time.time()
                if st.get("blocked_until", 0) > now:
                    if not self.wait_until(st["blocked_until"], stop_event):
                        return
                    continue
                # spacing check before request
                wait = st.get("last_request_ts", 0) + self.min_interval - now
                if wait > 0:
                    if not self.wait_until(now + wait, stop_event):
                        return
                    continue
                action = self.process_row(cur)
                if action == "first":
                    # wait out the 60-min block, then retry the same row once
                    st = self.ledger.exchange_get(exchange)
                    if not self.wait_until(st.get("blocked_until", 0), stop_event):
                        return
                    continue
                if action == "night":
                    return
                break

    def run_workers(self):
        pending = self.ledger.pending()
        exchanges = sorted({r.get("exchange") or "" for r in pending if r.get("exchange")})
        threads = []
        for ex in exchanges:
            t = threading.Thread(target=self.worker, args=(ex,), name="fetch-" + ex, daemon=True)
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
        self.logmsg("WORKERS_DONE pending=%d" % len(self.ledger.pending()))

    def maybe_flush_catalogue(self):
        if not self.catalogue_path:
            return 0
        if self.pending_catalogue_count < self.catalogue_batch:
            return 0
        return self.flush_catalogue(force=False)

    def _flush_locked(self, force=False):
        if not self.catalogue_path:
            return 0
        new_recs = [r for r in self.ledger.all_rows("result='uploaded'", order="time, rowid")
                    if r.get("sha256") and r["sha256"] not in self.flushed_shas]
        if not new_recs:
            self.pending_catalogue_count = 0
            return 0
        if not force and len(new_recs) < self.catalogue_batch:
            self.pending_catalogue_count = len(new_recs)
            return 0
        ctx = list(self.context_paths)
        if self.catalogue_path and self.catalogue_path not in ctx:
            ctx.append(self.catalogue_path)
        rows = build_catalogue_rows(new_recs, self.missing_by_key, self.companies, ctx)
        if rows:
            append_fetched_catalogue(self.catalogue_path, rows)
            for r in rows:
                if r.get("sha256"):
                    self.flushed_shas.add(r["sha256"])
            self.pending_catalogue_count = 0
            self.logmsg("CATALOGUE_APPENDED rows=%d total_target=%d" % (len(rows), len(new_recs)))
        return len(rows)

    def flush_catalogue(self, force=False):
        with self.flush_lock:
            return self._flush_locked(force=force)

    def run(self):
        self._lift_all_night_stops()
        skipped = self.prepare_items()
        if skipped:
            self.logmsg("SKIPPED_TITLES %d" % len(skipped))
        self.write_skipped_list(getattr(self, "skipped_path", "skipped_titles.txt"))
        st = self.run_pilot()
        if st is False:
            self.flush_catalogue(force=True)
            return 2
        if st is None:
            self.logmsg("PILOT_ALREADY_DONE")
        self.run_workers()
        self.flush_catalogue(force=True)
        summary = self.summary()
        self.logmsg("RUN_END " + json.dumps(summary, sort_keys=True))
        return 0

    def summary(self):
        rows = self.ledger.all_rows()
        res = collections.Counter(r.get("result") or "pending" for r in rows)
        ex_state = {r["exchange"]: dict(r) for r in
                    [self.ledger.conn.execute("SELECT * FROM exchange_state WHERE exchange=?",
                                              (ex,)).fetchone()
                     for ex in ("BSE", "NSE")] if r}
        return {"rows": len(rows), "results": dict(res),
                "uploaded": res.get("uploaded", 0), "same_as": res.get("same_as", 0),
                "skipped_title": res.get("skipped_title", 0),
                "pending": len(self.ledger.pending()), "exchange_state": ex_state}


# ------------------------------------------------------------------ CLI

def setup_logger(path):
    parent = os.path.dirname(os.path.abspath(path))
    if parent:
        os.makedirs(parent, exist_ok=True)
    lock = threading.Lock()

    def log(msg):
        line = "%s %s" % (datetime.datetime.now().isoformat(timespec="seconds"), msg)
        with lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
            try:
                if sys.stdout is not None:
                    print(line, flush=True)
            except Exception:
                pass
    return log


def load_missing(path):
    with open(path, encoding="utf-8", newline="") as f:
        rows = [r for r in csv.DictReader(f) if r.get("fetch") == "yes"]
    rows.sort(key=lambda r: int(r.get("fetch_order") or 0))
    return rows


def load_companies_csv(path):
    with open(path, encoding="utf-8-sig", newline="") as f:
        return list(csv.DictReader(f))


def main(argv=None):
    ap = argparse.ArgumentParser(description="Fetch missing presentations, verify in memory, stream to Drive.")
    ap.add_argument("--missing", required=True)
    ap.add_argument("--companies", required=True)
    ap.add_argument("--held-catalogue", action="append", default=[])
    ap.add_argument("--ledger", required=True)
    ap.add_argument("--fetched-catalogue", required=True)
    ap.add_argument("--skipped-list", required=True)
    ap.add_argument("--log", required=True)
    ap.add_argument("--remote", default=REMOTE_DEFAULT)
    ap.add_argument("--rclone", default=shutil.which("rclone") or "rclone")
    ap.add_argument("--pilot-size", type=int, default=60)
    ap.add_argument("--catalogue-batch", type=int, default=500)
    ap.add_argument("--min-interval", type=float, default=3.0)
    ap.add_argument("--refusal-wait", type=float, default=3600.0)
    ap.add_argument("--max-total-gb", type=float, default=80.0)
    ap.add_argument("--min-free-factor", type=float, default=2.0)
    ap.add_argument("--skip-only", action="store_true",
                    help="only build/update skipped-title list and exit")
    args = ap.parse_args(argv)

    log = setup_logger(args.log)
    try:
        rows = load_missing(args.missing)
        missing_by_key = {r["key"]: r for r in rows}
        companies = load_companies_csv(args.companies)
        master_by_isin = {c["isin"]: c for c in companies if c.get("isin")}
        held = load_held_shas(list(args.held_catalogue) + [args.fetched_catalogue])
        ledger = Ledger(args.ledger)
        storage = RcloneStorage(args.rclone, log)
        engine = FetchEngine(
            ledger, storage, rows, master_by_isin, companies, held, args.remote, log,
            min_interval=args.min_interval, refusal_wait=args.refusal_wait,
            pilot_size=args.pilot_size, max_total_gb=args.max_total_gb,
            min_free_factor=args.min_free_factor, catalogue_path=args.fetched_catalogue,
            missing_by_key=missing_by_key,
            context_paths=list(args.held_catalogue), catalogue_batch=args.catalogue_batch)
        engine.skipped_path = args.skipped_list
        if args.skip_only:
            skipped = engine.prepare_items()
            n = engine.write_skipped_list(args.skipped_list)
            log("SKIP_ONLY skipped=%d written=%d" % (len(skipped), n))
            return 0
        rc = engine.run()
        if rc == 2:
            log("ASK_APPROVAL total_estimate over limit or free space below twice estimate; stopped after pilot")
        return rc
    except Exception as e:
        log("FATAL %s\n%s" % (e, traceback.format_exc()))
        return 1


if __name__ == "__main__":
    sys.exit(main())
