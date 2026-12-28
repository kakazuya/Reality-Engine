"""Content-addressed originals, polite single-session requests and optional Drive confirmation."""

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

from curl_cffi import requests

from .daily_checks import (
    BSE,
    BSE_ANN_COLS,
    NSE_TRI,
    announcement_page,
    canonical_id,
    require,
)
from .daily_guard import NO_WINDOW, atomic, step

MAX_FILE = 8_000_000
DEFAULT_REMOTE = "gdrive:InfoDiffusion_archive/daily-ingest/sha256"
DELIVERY = "https://beta.bseindia.com/markets/equity/EQReports/GrossDeliverables.aspx"
#: Hosts a followed redirect may land on: BSE's own hosts for the delivery ZIP/form.
BSE_HOSTS = {"beta.bseindia.com", "www.bseindia.com"}
REDIRECT_STATUSES = (301, 302, 303, 307, 308)
MAX_REDIRECTS = 2
ANN_ROUNDS = 5  # passes over a moving announcement list before the day is left incomplete
ANN_TRIES = 6  # asks for one page: a failed or invalid answer, or a total below the round's page 1
ANN_SECONDS = 1200  # announcement time per run window (see Exchange.announcements), kept on disk
ANN_REQUESTS = 600  # announcement requests per calendar date, one cap for all windows
EVENING = (dt.time(19, 30), dt.time(6))  # runs started in this window have their own seconds
ANN_RESERVE = 55  # booked before each request, so a killed worker is still charged


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _published(home: Path, day: dt.date) -> Path:
    return home / "published" / "bse_ann" / f"{day}.json"


def published_top(home: Path, day: dt.date) -> int:
    """The highest announcement count BSE has stated for the day in any read, finished or not; 0 when none.

    A damaged file or another day's file raises: the day stays open and the file is not overwritten."""
    try:
        kept = json.loads(_published(home, day).read_bytes())
    except FileNotFoundError:
        return 0
    require(isinstance(kept, dict) and kept.get("session") == str(day), "published count of another day")
    top = kept.get("max_total")
    if type(top) is not int or not 0 <= top <= 5000:
        raise ValueError("damaged published count")
    return top


def note_published(home: Path, day: dt.date, total: int) -> None:
    """Keep the count of one page before the next is asked for, so a read that fails cannot lose it. Never lowered."""
    if total > published_top(home, day):
        atomic(_published(home, day), {"session": str(day), "max_total": total})


def preserve(home: Path, data: bytes) -> str:
    require(len(data) <= MAX_FILE, "oversized response")
    sha = digest(data)
    target = home / "objects" / sha
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.exists() and digest(target.read_bytes()) != sha:
        # Keep the damaged bytes under another name, never delete them, then store the fresh verified copy.
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        quarantine = home / "objects" / "damaged" / f"{sha}-{stamp}"
        quarantine.parent.mkdir(parents=True, exist_ok=True)
        target.replace(quarantine)
        atomic(home / "repairs" / f"{stamp}-{sha}.json", {"sha256": sha, "damaged": str(quarantine), "at": stamp})
    if not target.exists():
        tmp = target.with_suffix(".part")
        with tmp.open("wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())
        tmp.replace(target)
    require(digest(target.read_bytes()) == sha, "local original damaged")
    return sha


def original(home: Path, sha: str) -> bytes:
    require(bool(re.fullmatch("[0-9a-f]{64}", sha)), "invalid original name")
    body = (home / "objects" / sha).read_bytes()
    require(digest(body) == sha, "local original damaged")
    return body


def queue(home: Path, remote: str) -> list[Path]:
    pending = []
    try:
        found = list((home / "objects").iterdir())  # glob would hide a folder that cannot be read
    except FileNotFoundError:
        found = []
    for path in found:
        if not re.fullmatch("[0-9a-f]{64}", path.name):
            continue
        ack = home / "confirmed" / path.name
        try:
            data = json.loads(ack.read_bytes())
            if (
                data["path"] == remote + "/" + path.name
                and data["md5"] == hashlib.md5(original(home, path.name)).hexdigest()
            ):
                continue
        except (KeyError, ValueError, TypeError, OSError):
            pass
        pending.append(path)
    return sorted(pending)


def rclone(*args: str) -> bytes:
    result = subprocess.run(
        ["rclone", *args, "--retries", "1", "--low-level-retries", "1", "--timeout", "15s", "--contimeout", "8s"],
        creationflags=NO_WINDOW,
        capture_output=True,
        check=False,
        timeout=30,
    )
    if result.returncode:
        if re.search(rb"\b(403|429)\b", result.stderr):
            raise PermissionError("Drive refused")
        raise OSError(f"rclone exit {result.returncode}")
    return result.stdout


def upload(home: Path, path: Path, remote: str) -> None:
    dest = remote + "/" + path.name
    md5 = hashlib.md5(original(home, path.name)).hexdigest()
    rclone("copyto", str(path), dest, "--immutable", "--checksum")
    info = json.loads(rclone("lsjson", dest, "--stat", "--hash", "--hash-type", "MD5"))
    require(info["Hashes"]["md5"] == md5 and info["Name"] == path.name, "Drive digest mismatch")
    atomic(home / "confirmed" / path.name, {"path": dest, "md5": md5})


def pending_summary(home: Path, remote: str) -> dict:
    pending = queue(home, remote)
    size = sum(p.stat().st_size for p in pending)
    return {"pending": len(pending), "pending_bytes": size, "warning": size >= 5_000_000_000}


def repairs(home: Path) -> list[str]:
    return sorted(p.name for p in (home / "repairs").glob("*.json")) if (home / "repairs").exists() else []


def sync(home: Path, remote: str, today: dt.date) -> dict:
    step("Drive queue", 40)
    pending = queue(home, remote)
    size = sum(p.stat().st_size for p in pending)
    status = {"pending": len(pending), "pending_bytes": size, "warning": size >= 5_000_000_000, "confirmed": 0}
    refused = home / "refusals" / f"{today}-drive"
    if not remote or refused.exists():
        return status
    end = time.monotonic() + 150
    for path in pending:
        if time.monotonic() >= end:
            break
        step("Drive verification", 65)
        try:
            upload(home, path, remote)
        except (OSError, ValueError, TypeError, KeyError, subprocess.TimeoutExpired) as exc:
            if isinstance(exc, PermissionError):
                atomic(refused, True)
            status["drive_error"] = type(exc).__name__
            break
        status["pending"] -= 1
        status["confirmed"] += 1
        status["pending_bytes"] -= path.stat().st_size
    return status


class Exchange:
    def __init__(self, home: Path, today: dt.date, at: dt.datetime | None = None, newest: dt.date | None = None):
        self.home = home
        self.today = today
        self.at = at  # the run's start time
        self.newest = newest  # the newest due trading day
        self.session = requests.Session(impersonate="chrome")
        self.latest = None
        self.warm = False
        self.nifty_warm = False

    def request(
        self,
        url: str,
        referer: str,
        form: dict | None = None,
        follow: bool = False,
        _depth: int = 0,
        data: str | None = None,
        extra_headers: dict[str, str] | None = None,
        timeout: int = 35,
    ) -> bytes:
        host = urlparse(url).hostname
        marker = self.home / "refusals" / f"{self.today}-{host}"
        if marker.exists():
            raise PermissionError(f"{host} stopped")
        if host == "www.nseindia.in" and not self.warm:
            self.warm = True
            time.sleep(1.5)
            home = self.session.get("https://www.nseindia.in/", timeout=20, allow_redirects=True)
            if home.status_code in (403, 429):
                atomic(marker, home.status_code)
                raise PermissionError(f"{host} refused {home.status_code}")
            require(home.status_code == 200, f"{host} HTTP {home.status_code}")
        time.sleep(1.5)
        headers = {"Referer": referer, "Accept": "application/json, text/plain, */*"}
        if host == "api.bseindia.com":
            headers["Origin"] = "https://www.bseindia.com"
        if extra_headers:
            headers.update(extra_headers)
        method = "POST" if (form or data is not None) else "GET"
        response = self.session.request(
            method,
            url,
            headers=headers,
            data=data if data is not None else form,
            timeout=timeout,  # BSE built its delivery file in 20.1 s on 24 Dec, then served it in 0.1 s
            # Never auto-follow: redirects are handled hop by hop below, only where
            # follow=True (the BSE delivery form post, whose 302 to BSE's own
            # gross-deliverables ZIP is the answer itself).
            allow_redirects=False,
            max_recv_speed=2_000_000,
        )
        if response.status_code in (403, 429):
            atomic(marker, response.status_code)
            raise PermissionError(f"{host} refused {response.status_code}")
        if follow and response.status_code in REDIRECT_STATUSES:
            require(_depth < MAX_REDIRECTS, "too many redirects")
            location = response.headers.get("location")
            require(bool(location), "redirect without location")
            target = urlparse(location)
            require(
                target.scheme == "https" and target.hostname in BSE_HOSTS,
                "redirect outside BSE hosts",
            )
            # Through request() again: the target host gets its own refusal
            # marker check and polite sleep, and its own 403/429 marker.
            return self.request(location, url, follow=True, _depth=_depth + 1)
        require(response.status_code == 200, f"{host} HTTP {response.status_code}")
        return response.content

    def announcements(self, day: dt.date, bse: str) -> bytes:
        """Every distinct row as received, one page per line, then the round that proves the list whole.

        The list grows while it is read (newest first). A round is page 1, pages 2..N and page 1 again; it
        proves the list only when both page 1 reads are identical in total, ids and stored fields and the
        round holds every id seen. A lower-total page is asked at most twice across the whole fetch; once a
        page gives a first stale (below-floor) reply, every later request to it, whatever that reply says,
        consumes one of two extra requests and then the page is finished and the day incomplete. Each page line carries its read
        time, run and session date so a closed day can also be proved by count (two identical page 1 reads
        at least five minutes apart or in two runs where no page states a higher total). Without either proof,
        what was read is returned, a note of every read is kept under reads/, and the check files the day as
        not complete."""
        stamp = f"{day:%Y%m%d}"
        # Requests are counted in the date's file. Seconds are counted per run window: runs before 19:30
        # use that same file, an evening run (to 06:00 next day) its own, so earlier runs cannot use it up.
        budget = self.home / "budget" / f"bse_ann-{self.today}.json"
        clock = budget
        evening = self.at is not None and not EVENING[1] <= self.at.time() < EVENING[0]
        if evening:
            clock = budget.with_name(f"bse_ann-{(self.at - dt.timedelta(hours=6)).date()}-evening.json")
        # In the evening the newest day's first round is not held to the half that protects the other days.
        first_round = evening and day == self.newest
        lines, kept, seen, log = [], set(), set(), []
        proven = False
        top = -1
        stale: dict[int, int] = {}  # stale (below-floor) answers per page across the whole fetch
        extra: dict[int, int] = {}  # requests made to a page after its first stale reply, across rounds
        capped = False
        # Rewritten after every page, so a killed worker leaves it; removed once a round proves the list.
        note = self.home / "reads" / "bse_ann" / f"{day}-{dt.datetime.now():%Y%m%d-%H%M%S-%f}.json"
        run = note.stem

        def line(page: int, payload: dict, at: str) -> bytes:
            extra = {"pageno": page, "at": at, "run": run, "today": str(self.today)}
            return json.dumps(payload | extra, separators=(",", ":")).encode()

        def spent(path: Path) -> tuple[dict, dict]:
            """A budget file and its entry for this session day."""
            used = json.loads(path.read_bytes()) if path.exists() else {"requests": 0, "seconds": 0}
            raw_days = used.get("days") if isinstance(used.get("days"), dict) else {}
            used["days"] = {
                key: value if isinstance(value, dict) else {"requests": 0, "seconds": 0}
                for key, value in raw_days.items()
            }
            return used, used["days"].setdefault(str(day), {"requests": 0, "seconds": 0})

        def read(page: int, floor: int = 0) -> tuple | None:
            """(total, filed rows, line) of one page, or None when the day's budget is spent."""
            nonlocal top, capped
            if stale.get(page, 0) >= 2 or extra.get(page, 0) >= 2:
                return None  # asked twice stale, or its two extra requests after a stale reply are used
            url = (
                "https://api.bseindia.com/BseIndiaAPI/api/AnnSubCategoryGetData/w"
                f"?pageno={page}&strCat=-1&strPrevDate={stamp}&strScrip=&strSearch=P&strToDate={stamp}"
                "&strType=C&subcategory=-1"
            )
            last, failure, low = None, None, 0
            for _ in range(ANN_TRIES):
                if stale.get(page, 0) >= 2 or extra.get(page, 0) >= 2:
                    return None
                used, mine = spent(budget)
                timed, timer = (used, mine) if clock == budget else spent(clock)
                if (
                    used["requests"] >= ANN_REQUESTS
                    or timed["seconds"] >= ANN_SECONDS
                    or not first_round
                    and (mine["requests"] >= max(1, ANN_REQUESTS // 2) or timer["seconds"] >= max(1, ANN_SECONDS // 2))
                ):
                    return None
                base_seconds, day_seconds = timed["seconds"], timer["seconds"]
                used["requests"] += 1
                mine["requests"] += 1
                timed["seconds"] = base_seconds + ANN_RESERVE
                timer["seconds"] = day_seconds + ANN_RESERVE
                atomic(budget, used)
                if clock != budget:
                    atomic(clock, timed)
                if stale.get(page, 0) > 0:
                    extra[page] = extra.get(page, 0) + 1
                    if extra[page] >= 2:
                        capped = True
                began = time.monotonic()
                try:
                    # The watchdog is per request, not for the whole day.
                    step("fetch bse_ann", 80)
                    body = self.request(url, bse)
                    # Preserve each answer as it lands, valid or not.
                    preserve(self.home, body)
                    payload = json.loads(body.decode("utf-8"))
                    total, batch = announcement_page(payload, page)
                    ids = [canonical_id(row["NEWSID"]) for row in batch]
                    filed = [(i, *(row.get(k) for k in BSE_ANN_COLS[1:])) for i, row in zip(ids, batch, strict=True)]
                    read_at = dt.datetime.now().isoformat(timespec="seconds")
                    if total < floor:
                        stale[page] = stale.get(page, 0) + 1
                        low += 1
                        # Page 1 is asked again at once; a later page after the other pages (below).
                        if page == 1 and low < 2 and stale[page] < 2:
                            time.sleep(3)  # a lagging BSE server: ask again, and charge the wait
                except PermissionError:
                    raise
                except Exception as exc:  # noqa: BLE001 - a timeout, an empty or HTML 200, or a short page
                    failure = exc
                    time.sleep(3)
                    continue
                finally:
                    elapsed = time.monotonic() - began
                    timed["seconds"] = base_seconds + elapsed
                    timer["seconds"] = day_seconds + elapsed
                    atomic(clock, timed)
                require(total <= 5000, "oversized announcement count")
                note_published(self.home, day, total)
                log.append({"at": read_at, "page": page, "total": total, "ids": ids})
                seen.update(ids)
                atomic(note, {"session": str(day), "seen": len(seen), "reads": log})
                text = line(page, payload, read_at)
                rows_ = {json.dumps(row) for row in filed}
                # A repeat adds nothing (each answer is preserved above) and would pass the file limit;
                # a new highest total still keeps its line so a count proof can see it.
                if page == 1 or not rows_ <= kept or total > top:
                    kept.update(rows_)
                    lines.append(text)
                    top = max(top, total)
                last = (total, filed, text)
                if extra.get(page, 0) >= 2:
                    return None  # page finished as it is; day is incomplete
                if total >= floor or page > 1 or low >= 2 or stale.get(page, 0) >= 2:
                    break  # a lower total is asked at most twice across the whole fetch
            if last is None:
                raise ValueError(f"announcement page {page} failed: {str(failure)[:60]}")
            return last

        first = read(1)
        for _ in range(ANN_ROUNDS):
            if first is None:
                break
            total, around = first[0], [first]
            for page in range(2, -(-total // 50) + 1):
                answer = read(page, total)
                if answer is None:
                    break
                around.append(answer)
            else:
                # A stale copy answers the same when asked seconds later: ask each such page once more now.
                for index in [i for i, answer in enumerate(around) if i and answer[0] < total]:
                    around[index] = read(index + 1, total) or around[index]
                again = read(1, total)
                if again is None:
                    break
                around.append(again)
                first_round = False
                held = {row[0] for answer in around for row in answer[1]}
                if (
                    not capped
                    and again[:2] == first[:2]
                    and all(answer[0] == total for answer in around)
                    and len(held) == total
                    and held == seen
                ):
                    lines.extend([b'{"round":true}', *(answer[2] for answer in around)])
                    proven = True
                    break
                first = again
                continue
            break
        require(bool(lines), "announcement limit reached before a page was read")
        if proven:
            note.unlink(missing_ok=True)
        return b"\n".join(lines)

    def nifty_tri(self, day: dt.date, calendar_days: int = 25) -> bytes:
        """Fetch official NSE TRI rows covering the last ~10 sessions through `day` from niftyindices.com."""
        host = "niftyindices.com"
        marker = self.home / "refusals" / f"{self.today}-{host}"
        if marker.exists():
            raise PermissionError(f"{host} stopped")
        referer = "https://niftyindices.com/reports/historical-data"
        if not self.nifty_warm:
            self.nifty_warm = True
            step("fetch nse_tri warm-up", 60)  # one deadline per request, above that request's own timeout
            time.sleep(1.5)
            home = self.session.get(referer, timeout=30)
            if home.status_code in (403, 429):
                atomic(marker, home.status_code)
                raise PermissionError(f"{host} refused {home.status_code}")
            require(home.status_code == 200, f"{host} HTTP {home.status_code}")
        start = day - dt.timedelta(days=calendar_days)
        headers = {"Content-Type": "application/json; charset=utf-8", "Origin": "https://niftyindices.com"}
        out = {}
        for name in NSE_TRI:
            cinfo = "{{'name':'{}','startDate':'{}','endDate':'{}','indexName':'{}'}}".format(
                name, start.strftime("%d-%b-%Y"), day.strftime("%d-%b-%Y"), name
            )
            step(f"fetch nse_tri {name}", 80)
            body = self.request(
                "https://niftyindices.com/BackPage/getTotalReturnIndexString",
                referer,
                data=json.dumps({"cinfo": cinfo}),
                extra_headers=headers,
                timeout=60,
            )
            parsed = json.loads(body.decode("utf-8"))
            require(isinstance(parsed, list), f"unexpected niftyindices reply for {name}")
            out[name] = parsed
        return json.dumps(out, separators=(",", ":")).encode("utf-8")

    def attachment(self, name: str) -> bytes | None:
        """A BSE filing PDF from AttachLive or AttachHis; a 403/429 stops via the refusal marker."""
        require(bool(name) and re.fullmatch(r"[^/\\?#\s]+", name) is not None, "invalid attachment name")
        for folder in ("AttachLive", "AttachHis"):
            step("fetch latest filings", 80)
            try:
                body = self.request(
                    f"https://www.bseindia.com/xml-data/corpfiling/{folder}/{name}",
                    "https://www.bseindia.com/",
                )
            except PermissionError:
                raise
            except Exception:  # noqa: BLE001 - absent in one folder; try the other
                continue
            if body[:4] == b"%PDF":
                return body
        return None

    def fetch(self, key: str, day: dt.date) -> bytes:
        nse = "https://nsearchives.nseindia.com/"
        bse = "https://www.bseindia.com/"
        paths = {
            "full": f"products/content/sec_bhavdata_full_{day:%d%m%Y}.csv",
            "cm": f"content/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip",
            "mto": f"archives/equities/mto/MTO_{day:%d%m%Y}.DAT",
            "indices": f"content/indices/ind_close_all_{day:%d%m%Y}.csv",
            "volume": f"content/nsccl/fao_participant_vol_{day:%d%m%Y}.csv",
            "oi": f"content/nsccl/fao_participant_oi_{day:%d%m%Y}.csv",
        }
        if key in paths:
            return self.request(nse + paths[key], "https://www.nseindia.in/")
        if key == "nse_bulk" or key == "nse_block":
            kind = "bulk_deals" if key == "nse_bulk" else "block_deals"
            date = f"{day:%d-%m-%Y}"
            return self.request(
                f"https://www.nseindia.in/api/historicalOR/bulk-block-short-deals?optionType={kind}"
                f"&from={date}&to={date}&csv=true",
                "https://www.nseindia.in/",
            )
        if key == "bse_bulk" or key == "bse_block":
            deal_type = 1 if key == "bse_bulk" else 2
            date = f"{day:%d/%m/%Y}"
            return self.request(
                f"https://api.bseindia.com/BseIndiaAPI/api/BulkDealData_ng/w?DealType={deal_type}"
                f"&sc_code=&FDate={date}&TDate={date}",
                bse,
            )
        if key == "nse_pit_eq" or key == "nse_pit_sme":
            index = "equities" if key == "nse_pit_eq" else "sme"
            date = f"{day:%d-%m-%Y}"
            return self.request(
                f"https://www.nseindia.in/api/corporates-pit-gg?index={index}&from_date={date}&to_date={date}",
                "https://www.nseindia.in/",
            )
        if key == "corp_eq" or key == "corp_sme":
            index = "equities" if key == "corp_eq" else "sme"
            date = f"{day:%d-%m-%Y}"
            return self.request(
                f"https://www.nseindia.in/api/corporates-corporateActions?index={index}"
                f"&from_date={date}&to_date={date}",
                "https://www.nseindia.in/",
            )
        if key == "bands":
            return self.request(
                f"https://nsearchives.nseindia.com/content/equities/sec_list_{day:%d%m%Y}.csv",
                "https://www.nseindia.in/",
            )
        if key == "bm_eq" or key == "bm_sme":
            from .daily_checks import month_windows

            index = "equities" if key == "bm_eq" else "sme"
            lines = []
            for start, end in month_windows(day):
                step(f"fetch {key} {start:%m-%Y}", 80)  # one deadline per month request, named if killed
                lines.append(
                    self.request(
                        f"https://www.nseindia.in/api/corporate-board-meetings?index={index}"
                        f"&from_date={start:%d-%m-%Y}&to_date={end:%d-%m-%Y}",
                        "https://www.nseindia.in/",
                    )
                )
            return b"\n".join(lines)
        if key == "bse_ann":
            return self.announcements(day, bse)
        if key == "bhav":
            return self.request(bse + f"download/BhavCopy/Equity/BhavCopy_BSE_CM_0_0_0_{day:%Y%m%d}_F_0000.CSV", bse)
        if key == "delivery":
            page = self.request(DELIVERY, DELIVERY).decode()
            form = dict(re.findall(r'<input type="hidden" name="([^"]+)" id="[^"]*" value="([^"]*)"', page))
            require("__VIEWSTATE" in form, "missing BSE form")
            prefix = "ctl00$ContentPlaceHolder1$"
            form.update(
                {
                    prefix + "rblDT": "rbRefNo",
                    prefix + "txtDate": f"{day:%d/%m/%Y}",
                    prefix + "ddlstlement": "0",
                    prefix + "btnSubmit": "Submit",
                }
            )
            return self.request(DELIVERY, DELIVERY, form, follow=True)
        if key == "nse_tri":
            return self.nifty_tri(day)
        if key in BSE:
            date = f"{day:%d/%m/%Y}"
            return self.request(
                f"https://api.bseindia.com/BseIndiaAPI/api/IndexArchDailyPAR/w?fmdt={date}&index={key}&period=D&todt={date}",
                bse,
            )
        if key == "cash":
            if self.latest is None:
                self.latest = self.request(
                    "https://www.nseindia.in/api/fiidiiTradeReact", "https://www.nseindia.in/reports/fii-dii"
                )
            return self.latest
        if key == "moneycontrol":
            return self.request(
                f"https://api.moneycontrol.com/swiftapi/v1/fii_dii/cash?section=daily&startDate={day}&endDate={day}",
                "https://www.moneycontrol.com/",
            )
        raise ValueError(key)
