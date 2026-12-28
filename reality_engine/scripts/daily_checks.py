"""Strict, single-session decoders. No network or store access."""

import csv
import datetime as dt
import hashlib
import io
import json
import math
import zipfile
from collections.abc import Callable
from dataclasses import dataclass

from reality_engine.corporate_actions import normalize
from reality_engine.scripts.board_meeting_isin import valid_isin

Day = dt.date
Row = tuple
Files = dict[str, bytes]
BSE = {"SENSEX": ("SENSEX", "BSE Sensex"), "IPO": ("BSEIPO", "BSE IPO"), "SPB25SIP": ("SML250", "BSE 250 SmallCap")}
NSE_TRI = ("NIFTY SMALLCAP 250", "NIFTY MIDCAP 150", "NIFTY 50", "NIFTY 500")
# NSE publishes ind_close_all in stages (about 19:50 IST a shorter file, about 23:20 the whole one), so
# the gate is the indices our code and the cash check read, not the whole roster. Any other name that
# earlier sessions held is reported as missing_names and the day is fetched again.
CORE_INDICES = frozenset((
    "Nifty 50", "Nifty Next 50", "Nifty 100", "Nifty 200", "Nifty 500", "Nifty Total Market", "Nifty Midcap 50",
    "NIFTY Midcap 100", "Nifty Midcap 150", "Nifty Smallcap 50", "NIFTY Smallcap 100", "Nifty Smallcap 250",
    "Nifty Microcap 250", "NIFTY LargeMidcap 250", "Nifty MidSmallcap 400", "Nifty Bank", "Nifty Private Bank",
    "Nifty PSU Bank", "Nifty Financial Services", "Nifty Financial Services Ex-Bank", "Nifty IT", "Nifty Auto",
    "Nifty FMCG", "Nifty Pharma", "Nifty Healthcare Index", "Nifty Metal", "Nifty Energy", "Nifty Realty",
    "Nifty Media", "Nifty Oil & Gas", "Nifty Consumer Durables", "Nifty India Defence", "Nifty Infrastructure",
    "Nifty PSE", "Nifty CPSE", "Nifty MNC", "Nifty Commodities", "Nifty India Consumption",
    "Nifty Services Sector", "India VIX",
))
SOURCES = {
    "nse_full": ("full", "cm", "mto"),
    "bse_equity": ("bhav", "delivery"),
    "nse_index": ("indices",),
    "nse_tri": ("nse_tri",),
    "bse_benchmarks": tuple(BSE),
    "cash": ("cash",),
    "participant_volume": ("volume",),
    "nse_deals": ("nse_bulk", "nse_block"),
    "bse_deals": ("bse_bulk", "bse_block"),
    "nse_pit": ("nse_pit_eq", "nse_pit_sme"),
    "bse_announcements": ("bse_ann",),
    "corporate_actions": ("corp_eq", "corp_sme"),
    "results_calendar": ("bm_eq", "bm_sme"),
    "price_bands": ("bands",),
    "participant_oi": ("oi",),
}
CORP_COLUMNS = (
    "ex_date",
    "action_type",
    "isin",
    "subject",
    "symbol",
    "company_name",
    "rec_date",
    "bc_start_date",
    "bc_end_date",
    "nd_start_date",
    "nd_end_date",
    "broadcast_date",
    "face_value",
    "series",
    "industry",
    "source",
)
CALENDAR_COLUMNS = (
    "intimated_at",
    "idx",
    "symbol",
    "meeting_date",
    "purpose",
    "description",
    "isin",
    "industry",
    "attachment",
)
# Feeds whose rows live in a separate store beside equity_intelligence.db.
DATABASES = {"bse_announcements": "bse_announcements.db"}


def database_for(db_path, feed: str):
    name = DATABASES.get(feed)
    return db_path.parent / name if name else db_path


UNCOVERED = [
    "debt series outside NSE equity coverage",
    "BSE insider trades (BSE RTAPITDataDownload CSV is header-only since 2023)",
    "NSE PIT XBRL transaction facts (filings list links only)",
    "SAST Reg 29 disclosures",
    "NSE company announcements list (no market-wide live table)",
    "filed results lists (NSE integrated results index not parsed)",
    "call links and documents",
    "circuit hits (derived from price bands and prices)",
    "short sales",
    "NSDL FPI",
    "FII derivatives",
]
# Feeds that are written each session but do not return every row the live table held before 23 December.
PARTLY = {
    "bse_benchmarks": {
        "mkt_bse_index_daily": "149 of 152 index codes per session missing; only SENSEX, IPO and SPB25SIP are fed (live days before 23 held 152/day)",
    },
}


@dataclass(frozen=True)
class Table:
    name: str
    key_size: int = 0
    where: str = ""
    date_column: int = 0
    key_at: tuple[int, ...] | None = None
    columns: tuple[str, ...] | None = None
    date_sql: str = "date"
    date_filter: str = ""
    empty_ok: bool = False
    # Column indexes we derive ourselves (not filed by the exchange): on a refresh
    # re-fetch, a difference in only these columns is counted as derived_differs,
    # never a conflict, and the stored row is never rewritten.
    derived_at: tuple[int, ...] = ()
    # Optional per-row derived columns (e.g. a column derived only for one segment):
    # replaces derived_at for that row.
    derived_for: Callable[[Row], tuple[int, ...]] | None = None
    # The first column is an exchange id compared and stored in its canonical form.
    canonical: bool = False

    def derived_columns(self, row: Row) -> tuple[int, ...]:
        return self.derived_for(row) if self.derived_for is not None else self.derived_at

    def key(self, row: Row) -> tuple:
        if self.canonical:
            return (canonical_id(row[0]),)
        if self.key_at is not None:
            return tuple(row[i] for i in self.key_at)
        return row[: self.key_size]

    def select(self) -> str:
        return ", ".join(self.columns) if self.columns else "*"


def calendar_derived(row: Row) -> tuple[int, ...]:
    """Derived columns of a board-meeting row: industry, and isin when not a valid filed ISIN."""
    return (7,) if valid_isin(row[6]) else (6, 7)


TABLES = {
    "nse_full": (Table("mkt_nse_full_daily", 3),),
    "bse_equity": (Table("mkt_bse_eq_daily", 2), Table("mkt_bse_delivery_daily", 2)),
    "nse_index": (Table("mkt_nse_index_daily", 2),),
    "nse_tri": (
        Table(
            "index_tri",
            2,
            " AND index_name IN ('NIFTY SMALLCAP 250','NIFTY MIDCAP 150','NIFTY 50','NIFTY 500') AND method='official'",
            1,
        ),
    ),
    "bse_benchmarks": (
        Table("mkt_bse_index_daily", 2, " AND index_code IN ('SENSEX','IPO','SPB25SIP')"),
        Table("index_tri", 2, " AND index_name IN ('BSE Sensex','BSE IPO','BSE 250 SmallCap')", 1),
    ),
    "cash": (Table("mkt_fii_dii_cash", 1),),
    "participant_volume": (Table("mkt_nse_participant", 3, " AND kind='vol'"),),
    "nse_deals": (
        Table("mkt_nse_deals", where=" AND deal_type='BULK'", key_at=(0, 1, 2, 4, 5, 9), empty_ok=True),
        Table("mkt_nse_deals", where=" AND deal_type='BLOCK'", key_at=(0, 1, 2, 4, 5, 9), empty_ok=True),
    ),
    "bse_deals": (
        Table("mkt_bse_deals", where=" AND deal_type='BULK'", key_at=(0, 1, 2, 4, 5, 8), empty_ok=True),
        Table("mkt_bse_deals", where=" AND deal_type='BLOCK'", key_at=(0, 1, 2, 4, 5, 8), empty_ok=True),
    ),
    "nse_pit": (
        Table(
            "mkt_nse_pit_filings",
            key_size=2,
            where=" AND segment='equities'",
            date_column=7,
            date_sql="substr(disseminated_at,1,10)",
            empty_ok=True,
            derived_at=(6, 7),  # broadcast/dissemination stamps truncated to the minute by us
        ),
        Table(
            "mkt_nse_pit_filings",
            key_size=2,
            where=" AND segment='sme'",
            date_column=7,
            date_sql="substr(disseminated_at,1,10)",
            empty_ok=True,
            derived_at=(6, 7),
        ),
    ),
    "bse_announcements": (
        Table(
            "ann",
            key_size=1,
            date_column=8,
            date_filter="DT_TM >= ? AND DT_TM < ?",
            empty_ok=True,
            derived_at=(14,),  # symbol: resolved by us from the scrip code, not filed by BSE
            canonical=True,
        ),
    ),
    "corporate_actions": (
        Table(
            "corporate_actions",
            where="",
            key_at=(2, 3, 0, 1),
            columns=CORP_COLUMNS,
            date_sql="ex_date",
            empty_ok=True,
        ),
    ),
    "results_calendar": (
        Table(
            "board_meetings",
            where="",
            key_at=(2, 3, 4, 0),
            columns=CALENDAR_COLUMNS,
            date_column=0,
            date_filter="intimated_at >= ? AND intimated_at < ?",
            empty_ok=False,
            derived_at=(7,),  # industry: '-' normalised to NULL by us
            derived_for=calendar_derived,  # isin: derived where the exchange filed no valid ISIN
        ),
    ),
    "price_bands": (Table("price_bands", 3),),
    "participant_oi": (Table("mkt_nse_participant", 3, " AND kind='oi'"),),
}


def require(condition: bool, reason: str) -> None:
    if not condition:
        raise ValueError(reason)


def canonical_id(value: object) -> str:
    """An exchange id as every key, stored row and check uses it."""
    return str(value or "").strip()


def number(v: str | float) -> float:
    require(type(v) in (str, int, float), "missing number")
    f = float(v)
    require(math.isfinite(f), "non-finite value")
    return f


def positive(v: str | float) -> float:
    f = number(v)
    require(f > 0, "non-positive price")
    return f


def quantity(v: str) -> int:
    require(v.isdigit(), "invalid quantity")
    return int(v)


def ohlc(values: list) -> tuple:
    o, h, l, c = map(positive, values)
    require(l <= o <= h and l <= c <= h, "OHLC range")
    return o, h, l, c


def unzip(body: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(body)) as z:
        (item,) = z.infolist()
        require(item.file_size <= 12_000_000, "oversize zip")
        return z.read(item)


def csv_rows(body: bytes, header: str, sep: str = ",") -> list[list[str]]:
    reader = csv.reader(io.StringIO(body.decode("utf-8-sig")), delimiter=sep, strict=True)
    want = header.split(sep)
    require([v.strip() for v in next(reader, [])] == want, "unexpected header")
    rows = [[v.strip() for v in r] for r in reader]
    require(bool(rows) and all(len(r) == len(want) for r in rows), "empty or cut row")
    return rows


def udiff(body: bytes, day: Day, exchange: str) -> list[list[str]]:
    rows = csv_rows(
        body,
        "TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,FinInstrmNm,OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,UndrlygPric,SttlmPric,OpnIntrst,ChngInOpnIntrst,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd,SsnId,NewBrdLotQty,Rmks,Rsvd1,Rsvd2,Rsvd3,Rsvd4",
    )
    for r in rows:
        require(r[:4] == [str(day), str(day), "CM", exchange] and r[27] == "F1", "wrong exchange, date or segment")
        require(all(r[4:9]) and len(r[6]) == 12 and bool(r[13]), "missing instrument")
    require(len({r[5] for r in rows}) == len(rows), "duplicate instrument")
    return rows


def delivery(vol: int, qty: str, pct: str) -> tuple:
    q, p = quantity(qty), number(pct)
    require(0 <= q <= vol and vol > 0 and 0 <= p <= 100 and abs(100 * q / vol - p) < 0.0052, "delivery mismatch")
    return q, p


def mto(body: bytes, day: Day) -> dict:
    lines = body.decode("ascii").splitlines()
    tag, code, date, _, count = lines[1].split(",")
    require((tag, code, date) == ("10", "MTO", f"{day:%d%m%Y}"), "MTO date")
    require(
        lines[0] == "Security Wise Delivery Position - Compulsory Rolling Settlement"
        and lines[2].upper() == f"TRADE DATE <{day:%d-%b-%Y}>,SETTLEMENT TYPE <N>".upper()
        and lines[3]
        == "Record Type,Sr No,Name of Security,Quantity Traded,Deliverable Quantity(gross across client level),% of Deliverable Quantity to Traded Quantity",
        "MTO header",
    )
    result = {}
    for i, line in enumerate(lines[4:], 1):
        tag, seq, symbol, series, v, q, p = line.split(",")
        require(tag == "20" and int(seq) == i and symbol and series, "MTO record")
        result[symbol, series] = (quantity(v), *delivery(quantity(v), q, p))
    require(len(result) == int(count) == len(lines) - 4 > 0, "MTO total or duplicate")
    return result


def nse(files: Files, day: Day) -> list[Row]:
    rows = csv_rows(
        files["full"],
        "SYMBOL,SERIES,DATE1,PREV_CLOSE,OPEN_PRICE,HIGH_PRICE,LOW_PRICE,LAST_PRICE,CLOSE_PRICE,AVG_PRICE,TTL_TRD_QNTY,TURNOVER_LACS,NO_OF_TRADES,DELIV_QTY,DELIV_PER",
    )
    cm = udiff(unzip(files["cm"]), day, "NSE")
    prices = {(r[7], r[8]): r for r in cm}
    deliveries = mto(files["mto"], day)
    require(
        len(prices) == len(cm) and deliveries.keys() == {k for k in prices if k[1] not in {"BE", "BZ", "BL"}},
        "CM/MTO keys",
    )
    for key, (vol, _, _) in deliveries.items():
        require(vol == quantity(prices[key][24]), "CM/MTO volume")
    # The full report excludes block and some debt trades. Require every equity, SME and fund key.
    required = {k for k in prices if k[1] in {"EQ", "BE", "BZ", "SM", "ST", "SZ", "GS", "GB", "IV", "RR", "E1"}}
    require(
        {"EQ", "SM"} <= {k[1] for k in required} and required <= {(r[0], r[1]) for r in rows}, "incomplete full report"
    )
    out = []
    for r in rows:
        key = (r[0], r[1])
        u = prices[key]
        require(r[2] == f"{day:%d-%b-%Y}" and all(r), "full date or field")
        values = tuple(map(number, r[3:9]))
        require(values == tuple(number(u[i]) for i in (19, 14, 15, 16, 18, 17)), "CM price disagreement")
        ohlc(r[4:7] + [r[8]])
        v, t = quantity(r[10]), quantity(r[12])
        require((v, t) == (quantity(u[24]), quantity(u[26])) and t > 0, "CM trades")
        turnover = positive(u[25])
        require(
            v > 0 and abs(turnover / v - number(r[9])) <= 0.0051 and abs(turnover / 100000 - number(r[11])) <= 0.0051,
            "CM turnover or average",
        )
        if r[1] in {"BE", "BZ"}:
            require(r[13:] == ["-", "-"], "unexpected settlement")
            q, p = None, None
        else:
            q, p = delivery(v, *r[13:])
            require((v, q, p) == deliveries[key], "MTO disagreement")
        out.append((str(day), *key, *values, positive(r[9]), v, number(r[11]), t, q, p))
    require(len({r[1:3] for r in out}) == len(out), "duplicate NSE key")
    return out


#: Share series first: when one symbol also trades as a bond or a partly paid share, the share names it.
SERIES_ORDER = ("EQ", "BE", "BZ", "SM", "ST", "SZ", "RR", "IV")


def nse_cm_pairs(body: bytes, day: Day, keys: set[tuple[str, str]]) -> list[tuple[str, str]]:
    """(symbol, ISIN) pairs from the day's NSE CM (UDiFF) file for the given (symbol, series) keys.

    Keyed by series as well as symbol: the CM file carries debt and other series under
    symbols that also appear in the equity panel, sometimes with a different ISIN, so a
    symbol-only map is wrong (and a uniqueness demand on it rejects valid days).  The
    pairs come share series first (SERIES_ORDER), which `extend_history` relies on.
    """
    wanted = {}
    for r in udiff(unzip(body), day, "NSE"):
        if (r[7], r[8]) in keys:
            wanted[(r[7], r[8])] = r[6]
    rank = {s: i for i, s in enumerate(SERIES_ORDER)}
    ordered = sorted(wanted.items(), key=lambda x: (x[0][0], rank.get(x[0][1], len(rank)), x[0][1]))
    return list(dict.fromkeys((symbol, isin) for (symbol, _series), isin in ordered))


MAX_ODD_TRADES = 5  # rows a day whose average price lies outside the day's range


def bse(files: Files, day: Day, odd: list | None = None) -> tuple[list[Row], list[Row]]:
    """Prices and delivery of one session, as BSE printed them.

    A row whose turnover divided by volume lies up to 10% outside the day's low and high is stored as printed and
    named in `odd` (a block deal may count in the turnover and not in the range); the delivery report must still
    print the same volume and turnover. More than MAX_ODD_TRADES such rows, or a wider gap, refuse the day.
    """
    odd = [] if odd is None else odd
    prices, delivered = [], []
    volumes = {}
    for r in udiff(files["bhav"], day, "BSE"):
        v, value = quantity(r[24]), number(r[25])
        # Both BSE reports truncate turnover to whole rupees, even on sub-rupee trades.
        prices_today = ohlc(r[14:18])
        low, high = prices_today[2], prices_today[1]
        require(value >= 0 and quantity(r[26]) > 0, "invalid BSE trades")
        if not low * v - 1 < value <= high * v + 1:
            require(low * v * 0.9 - 1 < value <= high * v * 1.1 + 1, "invalid BSE trades")
            odd.append([r[5], r[7], low, high, round(value / v, 2) if v else None])
            require(len(odd) <= MAX_ODD_TRADES, "invalid BSE trades")
        volumes[r[5]] = (v, value)
        prices.append(
            (
                str(day),
                r[5],
                r[6],
                r[7],
                r[13],
                r[8],
                r[4],
                *prices_today,
                positive(r[18]),
                number(r[19]),
                quantity(r[26]),
                v,
                value,
                "udiff",
            )
        )
    rows = csv_rows(
        unzip(files["delivery"]),
        "DATE|SCRIP CODE|DELIVERY QTY|DELIVERY VAL|DAY'S VOLUME|DAY'S TURNOVER|DELV. PER.",
        "|",
    )
    for date, code, qty, val, vol, turn, pct in rows:
        require(date == f"{day:%d%m%Y}" and volumes[code] == (quantity(vol), number(turn)), "BSE date or totals")
        q, p = delivery(quantity(vol), qty, pct)
        delivered.append((str(day), code, q, number(val), quantity(vol), number(turn), p))
    require(len(prices) == len({r[1] for r in delivered}) == len(delivered), "BSE key sets differ")
    return prices, delivered


def indices(body: bytes, day: Day) -> list[Row]:
    rows = csv_rows(
        body,
        "Index Name,Index Date,Open Index Value,High Index Value,Low Index Value,Closing Index Value,Points Change,Change(%),Volume,Turnover (Rs. Cr.),P/E,P/B,Div Yield",
    )
    absent = sorted(CORE_INDICES - {r[0] for r in rows})
    require(not absent, "core index missing: " + ", ".join(absent))
    out = []
    for name, date, *values in rows:
        require(date in (f"{day:%d-%m-%Y}", f"{day:%d/%m/%Y}") and all(values), "index date or field")
        positive(values[3])
        if values[:3] != ["-"] * 3:
            ohlc(values[:4])
        number(values[4])
        if name == "Nifty 50":
            require("-" not in values, "incomplete Nifty close")
        if values[6] != "-":
            quantity(values[6])
        out.append((str(day), name, *(None if v == "-" else number(v) for v in values)))
    return out


def nse_tri_map(body: bytes) -> dict[tuple[str, str], float]:
    """Decode {index_name: rows} from niftyindices.com into {(index_name, iso_date): tri}."""
    data = json.loads(body.decode("utf-8"))
    require(isinstance(data, dict) and set(data) == set(NSE_TRI), "unexpected NSE TRI index keys")
    out: dict[tuple[str, str], float] = {}
    for name in NSE_TRI:
        items = data[name]
        require(isinstance(items, list), f"bad NSE TRI list for {name}")
        for x in items:
            require(isinstance(x, dict), f"bad NSE TRI row for {name}")
            iso = dt.datetime.strptime(str(x["Date"]).strip(), "%d %b %Y").date().isoformat()
            raw_val = x.get("TotalReturnsIndex")
            if raw_val in (None, "", "-"):
                continue
            val = positive(str(raw_val).replace(",", ""))
            key = (name, iso)
            require(key not in out, f"duplicate NSE TRI row {name} {iso}")
            out[key] = val
    return out


def nse_tri(
    body: bytes, day: Day, at: str, held_stamps: dict[tuple[str, str], str] | None = None
) -> list[Row]:
    """Single-session official NSE TRI rows; preserves fetched_at for already-held keys."""
    values = nse_tri_map(body)
    day_text = str(day)
    stamps = held_stamps or {}
    missing = sorted(name for name in NSE_TRI if (name, day_text) not in values)
    require(not missing, f"NSE TRI missing on {day_text}: {', '.join(missing)}")
    return [
        (
            name,
            day_text,
            values[(name, day_text)],
            None,
            "niftyindices.com",
            "official",
            stamps.get((name, day_text), at),
        )
        for name in sorted(NSE_TRI)
    ]


def benchmarks(files: Files, day: Day) -> list[Row]:
    out = []
    for code, (label, _) in BSE.items():
        (x,) = json.loads(files[code])["Table"]
        require(x["I_name"].strip() == label and x["tdate"] == f"{day}T00:00:00", "BSE index identity")
        values = ohlc([x["I_" + key] for key in ("open", "high", "low", "close")])
        require(number(x["I_yl"]) >= 0, "yield missing")
        for k in ["Turnover_1", "TOTAL_SHARES_TRADED"]:
            number(x[k])
        out.append(
            (
                str(day),
                code,
                x["I_name"],
                *values,
                positive(x["Previousclose"]),
                number(x["I_pe"]),
                number(x["I_pb"]),
                number(x["I_yl"]),
                x["Turnover_1"],
                x["TOTAL_SHARES_TRADED"],
            )
        )
    return out


def cash(files: Files, day: Day, nifty: Row) -> list[Row]:
    require(nifty[:2] == (str(day), "Nifty 50"), "missing Nifty close")
    close, points, pct = nifty[5:8]
    prices = (close, round(close - points, 2), pct)
    if "moneycontrol" in files:
        from reality_engine.scripts.fetch_fiidii_moneycontrol import decode_cash

        (item,) = decode_cash(files["moneycontrol"])
        require(item["date"] == str(day), "secondary cash date")
        names = (
            "fii_purchase",
            "fii_sales",
            "fii_net",
            "dii_purchase",
            "dii_sale",
            "dii_net",
            "nifty_close",
            "nifty_prev_close",
            "nifty_change_pct",
        )
        vals = [number(item[k].replace(",", "")) for k in names]
        require(tuple(vals[6:]) == prices, "secondary index disagreement")
        flows = vals[:6]
        source = "moneycontrol"
    else:
        items = json.loads(files["cash"])
        require(len(items) == 2 and {x["category"] for x in items} == {"FII/FPI", "DII"}, "cash categories")
        flows = []
        for item in sorted(items, key=lambda x: x["category"], reverse=True):
            require(item["date"] == f"{day:%d-%b-%Y}", "cash date")
            flows.extend(number(item[k]) for k in ("buyValue", "sellValue", "netValue"))
        source = "nse"
    for buy, sell, net in (flows[:3], flows[3:]):
        require(min(buy, sell) > 0 and abs(buy - sell - net) < 0.011, "cash totals")
    return [(str(day), *flows, *prices, source)]


NSE_DEAL_HEADER = [
    "Date",
    "Symbol",
    "Security Name",
    "Client Name",
    "Buy / Sell",
    "Quantity Traded",
    "Trade Price / Wght. Avg. Price",
    "Remarks",
]


def nse_deals(body: bytes, day: Day, deal_type: str) -> list[Row]:
    """NSE bulk/block CSV: exact header, every row dated to the session, unique sequential keys."""
    reader = csv.reader(io.StringIO(body.decode("utf-8-sig")), strict=True)
    require([c.strip() for c in next(reader, [])] == NSE_DEAL_HEADER, "unexpected deal header")
    out, seen = [], {}
    for row in reader:
        require(len(row) == 8, "cut deal row")
        date = dt.datetime.strptime(row[0].strip(), "%d-%b-%Y").date()
        require(date == day, "wrong deal date")
        symbol, security, client, side = (row[i].strip() for i in (1, 2, 3, 4))
        require(symbol and security and client and side in ("BUY", "SELL"), "missing deal field")
        qty = quantity(row[5].replace(",", ""))
        require(qty > 0, "non-positive deal quantity")
        price = positive(row[6].replace(",", ""))
        remarks = row[7].strip()
        key = (symbol, client, side)
        seen[key] = seen.get(key, 0) + 1
        out.append((str(day), deal_type, symbol, security, client, side, qty, price, remarks, seen[key]))
    require(len({(r[2], r[4], r[5], r[9]) for r in out}) == len(out), "duplicate NSE deal")
    return out


def bse_deals(body: bytes, day: Day, deal_type: str) -> list[Row]:
    """BSE bulk/block JSON `{Table: [...]}`: wrapper required, every row dated to the session."""
    data = json.loads(body.decode("utf-8"))
    require(isinstance(data, dict) and isinstance(data.get("Table"), list), "missing BSE table")
    out, seen = [], {}
    for x in data["Table"]:
        require(isinstance(x, dict), "bad BSE deal row")
        require(str(x.get("DEAL_DATE", ""))[:10] == str(day), "wrong BSE deal date")
        side = {"P": "BUY", "S": "SELL"}.get(str(x.get("TRANSACTION_TYPE", "")).strip())
        require(side is not None, "bad BSE deal side")
        code = str(x.get("SCRIP_CODE", "")).strip()
        client = str(x.get("CLIENT_NAME", "")).strip()
        require(bool(code) and bool(client) and x.get("scripname") is not None, "missing BSE deal field")
        qty, price = number(x.get("QUANTITY")), positive(x.get("PRICE"))
        require(qty > 0, "non-positive BSE deal quantity")
        key = (code, client, side)
        seen[key] = seen.get(key, 0) + 1
        out.append((str(day), deal_type, code, x.get("scripname"), client, side, qty, price, seen[key]))
    require(len({(r[2], r[4], r[5], r[8]) for r in out}) == len(out), "duplicate BSE deal")
    return out


def minute_ts(value: object, day: Day) -> str:
    text = str(value or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M"):
        try:
            stamp = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        require(stamp.date() == day, "wrong PIT date")
        return stamp.strftime("%Y-%m-%d %H:%M")
    raise ValueError("bad PIT timestamp")


def pit_filings(body: bytes, day: Day, segment: str) -> list[Row]:
    """NSE PIT listing (`corporates-pit-gg`): wrapper `data`, session-stamped filings, unique app id."""
    data = json.loads(body.decode("utf-8"))
    require(isinstance(data, dict) and isinstance(data.get("data"), list), "missing PIT list")
    out = []
    for x in data["data"]:
        require(isinstance(x, dict), "bad PIT row")
        app_id = str(x.get("appId") or "").strip()
        require(app_id and app_id.isdigit(), "bad PIT app id")
        xml = str(x.get("xmlFileName") or "").strip()
        require(xml.startswith("http"), "missing PIT XBRL link")
        out.append(
            (
                app_id,
                segment,
                x.get("symbol"),
                x.get("companyName"),
                x.get("regulation"),
                x.get("typeOfSubmission"),
                minute_ts(x.get("broadcastDateTime"), day),
                minute_ts(x.get("exchdisstime"), day),
                x.get("revisionRemark"),
                None if x.get("prevAppId") is None else str(x.get("prevAppId")),
                xml,
                x.get("ixbrl"),
            )
        )
    require(len({(r[0], r[1]) for r in out}) == len(out), "duplicate PIT filing")
    return out


BSE_ANN_COLS = (
    "NEWSID",
    "SCRIP_CD",
    "ATTACHMENTNAME",
    "NEWSSUB",
    "HEADLINE",
    "CATEGORYNAME",
    "SUBCATNAME",
    "NEWS_DT",
    "DT_TM",
    "News_submission_dt",
    "DissemDT",
    "QUARTER_ID",
    "Fld_Attachsize",
    "ANNOUNCEMENT_TYPE",
)


def announcement_page(payload: object, page: int) -> tuple[int, list]:
    """(BSE's total, rows) of one valid full page: page N of a total holds exactly the rows at its offset."""
    require(isinstance(payload, dict) and isinstance(payload.get("Table"), list), "missing announcement page")
    counts = payload.get("Table1")
    require(isinstance(counts, list) and len(counts) == 1 and isinstance(counts[0], dict), "missing page total")
    total = counts[0].get("ROWCNT")
    require(type(total) is int and total >= 0, "bad page total")
    require(type(page) is int and page >= 1, "bad page number")
    require(len(payload["Table"]) == max(0, min(50, total - 50 * (page - 1))), "announcement page not full")
    return total, payload["Table"]


ANN_PROOF_GAP = 300  # seconds between the two page 1 reads for a closed-day count proof


def _announcement_at(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return dt.datetime.fromisoformat(value)
    except ValueError:
        return None


def _announcement_apart(at1: dt.datetime | None, run1: str | None, at2: dt.datetime | None, run2: str | None) -> bool:
    if run1 is not None and run2 is not None and run1 != run2:
        return True  # two runs
    if at1 is not None and at2 is not None:
        return abs((at2 - at1).total_seconds()) >= ANN_PROOF_GAP
    return False


@dataclass(frozen=True)
class AnnouncementRead:
    """Parsed announcement pages plus the evidence needed to decide completeness after the write."""

    rows: list[Row]
    divergent: list[dict]
    seen: int
    published: int
    round_total: int | None
    round_ids: frozenset[str]
    page1_reads: tuple[tuple[int, tuple[str, ...], dt.datetime | None, str | None], ...]
    totals: tuple[int, ...]
    divergent_ids: frozenset[str]
    inferred_today: Day | None
    at_date: Day | None


def announcement_read(body: bytes, day: Day, symbols: dict[str, str]) -> AnnouncementRead:
    """Parse the pages as read, one JSON object per line; completeness is decided only after the write.

    A `{"round": true}` line precedes the one round offered as proof: page 1, pages 2..N, page 1. A
    structurally valid round is retained as evidence (identical page 1 reads in total, ids and every stored
    field, every page of the round stating the same total with full disjoint offsets, the round's distinct
    ids numbering the total). An id filed with two different values is left out of the rows and returned
    in `divergent`.
    """
    lines = [json.loads(line.decode("utf-8")) for line in body.split(b"\n") if line.strip()]
    require(bool(lines), "empty announcement body")
    variants: dict[str, list[Row]] = {}
    proof, published = None, 0
    totals: list[int] = []
    page1_reads: list[tuple[int, tuple[str, ...], dt.datetime | None, str | None]] = []
    inferred_today: Day | None = None
    at_date: Day | None = None
    run_default = hashlib.sha256(body).hexdigest()
    for page in lines:
        require(isinstance(page, dict), "missing announcement page")
        if "round" in page:
            proof = []
            continue
        number_ = page.get("pageno")
        total, batch = announcement_page(page, number_)
        if inferred_today is None:
            stamp = page.get("today")
            if isinstance(stamp, str):
                try:
                    inferred_today = Day.fromisoformat(stamp)
                except ValueError:
                    pass
        filed, ids = [], []
        for item in batch:
            require(isinstance(item, dict), "bad announcement row")
            key = canonical_id(item.get("NEWSID"))
            tmp = item.get("DT_TM")
            require(
                bool(key) and bool(item.get("SCRIP_CD")) and isinstance(tmp, str) and tmp[:10] == str(day),
                "invalid announcement row",
            )
            row = (key, *(item.get(k) for k in BSE_ANN_COLS[1:]), symbols.get(str(item.get("SCRIP_CD"))))
            known = variants.setdefault(key, [])
            if row not in known:
                known.append(row)
            filed.append(row)
            ids.append(key)
        totals.append(total)
        if number_ == 1:
            published = total
            at = _announcement_at(page.get("at"))
            if at is not None:
                at_date = at.date() if at_date is None else max(at_date, at.date())
            run = page.get("run") if isinstance(page.get("run"), str) else run_default
            page1_reads.append((total, tuple(ids), at, run))
        if proof is not None:
            proof.append((number_, total, filed))
    round_total: int | None = None
    round_ids: frozenset[str] = frozenset()
    if proof and len(proof) > 1:
        first, last = proof[0], proof[-1]
        total = first[1]
        stated = {value for _, value, _ in proof}
        ids = {row[0] for _, _, filed in proof for row in filed}
        if (
            first == last
            and stated == {total}
            and [n for n, _, _ in proof] == [1, *range(2, -(-total // 50) + 1), 1]
            and len(ids) == total
        ):
            round_total, round_ids = total, frozenset(ids)
    rows_ = [v[0] for v in variants.values() if len(v) == 1]
    divergent = [
        {"table": "ann", "held": list(v[0]), "incoming": list(other)}
        for v in variants.values()
        for other in v[1:]
    ]
    divergent_ids = frozenset(v[0][0] for v in variants.values() if len(v) > 1)
    return AnnouncementRead(
        rows_, divergent, len(variants), published, round_total, round_ids, tuple(page1_reads),
        tuple(totals), divergent_ids, inferred_today, at_date,
    )


def announcement_verdict(
    day: Day,
    read: AnnouncementRead,
    stored_ids: set[str] | None,
    prior_page1: dict | None = None,
    today: Day | None = None,
) -> tuple[bool, str | None, str | None]:
    """(complete, proof used, why not) decided once from the ids really stored for the day.

    Complete by "round" when the round is structurally valid, no earlier page stated a larger total,
    the round's ids are a subset of the stored ids and the stored count equals the round total. A
    closed day also completes by "count" when its last two page-1 readings (or the prior receipt's
    page 1 and this read) have the same total and ids and are five minutes or two runs apart, no page
    states a total above the latest page 1 total, the stored count equals that latest total and the
    latest page 1 ids are stored. An id with two different texts that is not stored is missing and
    keeps the day incomplete.
    """
    stored = {row[0] for row in read.rows} if stored_ids is None else {str(key) for key in stored_ids}
    missing_conflicts = read.divergent_ids - stored
    higher = False
    prior = prior_page1 if isinstance(prior_page1, dict) else None
    prior_top = 0  # the highest total an earlier run saw published binds every proof
    if prior is not None and type(prior.get("max_total")) is int:
        prior_top = prior["max_total"]
    if read.round_total is not None:
        total = read.round_total
        if max([*read.totals, prior_top]) > total:
            higher = True
        elif read.round_ids <= stored and len(stored) == total:
            if missing_conflicts:
                return False, None, "missing conflicting ids"
            return True, "round", None
    closed_on = today if today is not None else read.inferred_today if read.inferred_today is not None else read.at_date
    if closed_on is not None and day < closed_on and read.page1_reads:
        latest = read.page1_reads[-1]
        candidate = None
        before = read.page1_reads[-2] if len(read.page1_reads) >= 2 else None
        same = before is None or before[:2] == latest[:2]  # a changed page 1 proves nothing
        if before is not None and same and _announcement_apart(before[2], before[3], latest[2], latest[3]):
            candidate = latest[0]
        elif same and prior is not None:
            ptotal, pids = prior.get("total"), prior.get("ids")
            if type(ptotal) is int and isinstance(pids, list):
                want = tuple(str(x) for x in pids)
                pat = _announcement_at(prior.get("at"))
                prun = prior.get("run") if isinstance(prior.get("run"), str) else None
                if ptotal == latest[0] and want == latest[1] and _announcement_apart(pat, prun, latest[2], latest[3]):
                    candidate = latest[0]
        highest = max([*read.totals, prior_top])
        if candidate is not None and highest > latest[0]:
            higher = True
        if (
            candidate is not None
            and set(latest[1]) <= stored
            and highest <= latest[0]
            and len(stored) == latest[0]
        ):
            if missing_conflicts:
                return False, None, "missing conflicting ids"
            return True, "count", None
    if missing_conflicts:
        return False, None, "missing conflicting ids"
    if higher:
        return False, None, "higher total seen earlier"
    if len(stored) > read.published:
        return False, None, "more ids held than published"
    return False, None, "list not read whole"


def bse_announcements(
    body: bytes,
    day: Day,
    symbols: dict[str, str],
    held_ids: set[str] | None = None,
    prior_page1: dict | None = None,
    today: Day | None = None,
) -> tuple[list[Row], bool, list[dict], int, int, str | None]:
    """Compatibility wrapper: parse and decide against `held_ids` (the stored ids) when given.

    The daily store does not use its completeness result during the write: it reads the stored ids
    back from the database after the write and calls `announcement_verdict` once.
    """
    read = announcement_read(body, day, symbols)
    complete, used, _ = announcement_verdict(day, read, held_ids, prior_page1, today)
    return read.rows, complete, read.divergent, read.seen, read.published, used


def announcement_summary(body: bytes) -> dict | None:
    """Latest page-1 statement and highest stated page total, kept in the receipt for the next run's count proof."""
    latest, top = None, None
    run_default = hashlib.sha256(body).hexdigest()
    for raw in body.split(b"\n"):
        if not raw.strip():
            continue
        page = json.loads(raw.decode("utf-8"))
        if not isinstance(page, dict) or "round" in page:
            continue
        number_ = page.get("pageno")
        total, batch = announcement_page(page, number_)
        top = total if top is None else max(top, total)
        if number_ == 1:
            ids = [canonical_id(item.get("NEWSID")) for item in batch if isinstance(item, dict)]
            run = page.get("run") if isinstance(page.get("run"), str) else run_default
            at = page.get("at") if isinstance(page.get("at"), str) else None
            latest = {"total": total, "ids": ids, "at": at, "run": run}
    if latest is None:
        return None
    latest["max_total"] = top
    return latest


def corporate_actions(body: bytes, day: Day, sme: bool) -> list[Row]:
    """NSE corporate-actions list for one index: JSON list, every record an action with ex date on the session."""
    data = json.loads(body.decode("utf-8"))
    require(isinstance(data, list), "missing corporate action list")
    out = []
    for rec in data:
        require(isinstance(rec, dict), "bad corporate action row")
        row = normalize(rec)
        require(bool(row["isin"]) and bool(row["symbol"]), "missing corporate action identity")
        require(row["ex_date"] == str(day), "wrong corporate action date")
        out.append(tuple(row[c] for c in CORP_COLUMNS))
    return out


CALENDAR_BEFORE, CALENDAR_AHEAD = 10, 90


def month_windows(day: Day) -> list[tuple[Day, Day]]:
    """Calendar months covering [day - 10, day + 90], the board-meeting intimation window."""
    a, b = day - dt.timedelta(days=CALENDAR_BEFORE), day + dt.timedelta(days=CALENDAR_AHEAD)
    out = []
    while a <= b:
        end = min(b, (a.replace(day=28) + dt.timedelta(days=4)).replace(day=1) - dt.timedelta(days=1))
        out.append((a, end))
        a = end + dt.timedelta(days=1)
    return out


def calendar_iso(value: object) -> str | None:
    text = str(value or "").strip()
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            stamp = dt.datetime.strptime(text, fmt)
        except ValueError:
            continue
        return stamp.strftime("%Y-%m-%dT%H:%M:%S") if "%H" in fmt else stamp.strftime("%Y-%m-%d")
    return None


def results_calendar(body: bytes, day: Day, segment: str, resolver=None) -> list[Row]:
    """NSE board-meeting calendar replies (one JSON list per month window) filtered to session intimations.

    When ``resolver`` (BoardMeetingIsinResolver) is given, each row's isin goes through
    the shared ISIN rule; without it only valid filed ISINs are kept.
    """
    windows = month_windows(day)
    lines = [line for line in body.split(b"\n") if line.strip()]
    require(len(lines) == len(windows), "incomplete board meeting windows")
    out, seen = [], set()
    for line, (start, end) in zip(lines, windows, strict=True):
        data = json.loads(line.decode("utf-8"))
        require(isinstance(data, list), "missing board meeting list")
        for rec in data:
            require(isinstance(rec, dict), "bad board meeting row")
            symbol = str(rec.get("bm_symbol") or "").strip()
            meeting = calendar_iso(rec.get("bm_date"))
            intimated = calendar_iso(rec.get("bm_timestamp"))
            require(bool(symbol) and meeting is not None and intimated is not None, "missing board meeting field")
            require(str(start) <= meeting <= str(end), "board meeting date outside window")
            if intimated[:10] != str(day):
                continue
            key = (symbol, meeting, rec.get("bm_purpose"), intimated)
            require(key not in seen, "duplicate board meeting")
            seen.add(key)
            industry = rec.get("sm_indusrty")
            raw_isin = rec.get("sm_isin")
            if resolver is not None:
                isin = resolver.resolve(raw_isin, symbol, intimated[:10], segment)
            else:
                isin = raw_isin.strip() if isinstance(raw_isin, str) and valid_isin(raw_isin.strip()) else None
            out.append(
                (
                    intimated,
                    segment,
                    symbol,
                    meeting,
                    rec.get("bm_purpose"),
                    rec.get("bm_desc"),
                    isin,
                    None if industry in (None, "-") else industry,
                    rec.get("attachment"),
                )
            )
    # A segment may validly intimate nothing on a session (zero SME board meetings
    # is a normal day).  Emptiness of one segment is not a failure; the caller
    # checks the joined list across segments.
    return out


def price_bands(body: bytes, day: Day) -> list[Row]:
    """NSE sec_list daily price band file: exact header, every security unique, valid band, never empty."""
    reader = csv.reader(io.StringIO(body.decode("utf-8-sig")), strict=True)
    require(
        [c.strip() for c in next(reader, [])] == ["Symbol", "Series", "Security Name", "Band", "Remarks"],
        "unexpected band header",
    )
    out, seen = [], set()
    for row in reader:
        require(len(row) == 5, "cut band row")
        symbol, series, band, remarks = (row[i].strip() for i in (0, 1, 3, 4))
        require(bool(symbol) and bool(series), "missing band key")
        require(band in ("2", "5", "10", "20", "40") or band.lower() == "no band", "invalid band")
        require((symbol, series) not in seen, "duplicate band key")
        seen.add((symbol, series))
        out.append((str(day), symbol, series, band, remarks))
    require(bool(out), "empty price band list")
    return out


PARTICIPANT_HEADER = [
    "Client Type",
    "Future Index Long",
    "Future Index Short",
    "Future Stock Long",
    "Future Stock Short",
    "Option Index Call Long",
    "Option Index Put Long",
    "Option Index Call Short",
    "Option Index Put Short",
    "Option Stock Call Long",
    "Option Stock Put Long",
    "Option Stock Call Short",
    "Option Stock Put Short",
    "Total Long Contracts",
    "Total Short Contracts",
]
OI_LONG = (0, 2, 4, 5, 8, 9)
OI_SHORT = (1, 3, 6, 7, 10, 11)


def participant_oi(body: bytes, day: Day) -> list[Row]:
    """NSE participant open interest: exact title/header/labels, exact row sums, TOTAL within 1 contract."""
    title, rest = body.split(b"\n", 1)
    require(
        title.decode().strip().strip(',"')
        == f"Participant wise Open Interest (no. of contracts) in Equity Derivatives as on {day:%b %d, %Y}",
        "open interest date",
    )
    lines = rest.decode("utf-8-sig").splitlines()
    require(bool(lines), "empty open interest file")
    require([c.strip() for c in lines[0].split(",")] == PARTICIPANT_HEADER, "open interest header")
    rows = []
    for line in lines[1:]:
        cells = [c.strip() for c in line.split(",")]
        require(len(cells) == 15, "cut open interest row")
        rows.append((cells[0], [quantity(v) for v in cells[1:]]))
    require([r[0] for r in rows] == ["Client", "DII", "FII", "Pro", "TOTAL"], "open interest categories")
    out = []
    # NSE's own rows and TOTAL can be one contract off their component sums (38 rows across 29 raw files).
    for who, vals in rows:
        require(abs(sum(vals[i] for i in OI_LONG) - vals[12]) <= 1, "open interest long total")
        require(abs(sum(vals[i] for i in OI_SHORT) - vals[13]) <= 1, "open interest short total")
        out.append((str(day), "oi", who, *vals))
    require(out[-1][-1] == out[-1][-2] > 0, "open interest total")
    for i in range(14):
        require(abs(sum(r[3 + i] for r in out[:-1]) - out[-1][3 + i]) <= 1, "open interest client totals")
    return out


def volume(body: bytes, day: Day) -> list[Row]:
    title, rest = body.split(b"\n", 1)
    require(
        title.decode().strip().strip(',"')
        == f"Participant wise Trading Volume (no. of contracts) in Equity Derivatives as on {day:%b %d, %Y}",
        "volume date",
    )
    rows = csv_rows(
        rest,
        "Client Type,Future Index Long,Future Index Short,Future Stock Long,Future Stock Short,Option Index Call Long,Option Index Put Long,Option Index Call Short,Option Index Put Short,Option Stock Call Long,Option Stock Put Long,Option Stock Call Short,Option Stock Put Short,Total Long Contracts,Total Short Contracts",
    )
    require([r[0] for r in rows] == ["Client", "DII", "FII", "Pro", "TOTAL"], "volume categories")
    out = [(str(day), "vol", r[0], *map(quantity, r[1:])) for r in rows]
    require(
        all(
            sum(r[i] for i in (3, 5, 7, 8, 11, 12)) == r[15] and sum(r[i] for i in (4, 6, 9, 10, 13, 14)) == r[16]
            for r in out
        ),
        "client totals",
    )
    require(
        all(sum(r[i] for r in out[:-1]) == out[-1][i] for i in range(3, 17)) and out[-1][-1] == out[-1][-2] > 0,
        "volume totals",
    )
    return out
