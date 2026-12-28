"""Blind release audit. No trade eligibility is conferred by this module."""

import csv
import hashlib
import random
import re
import shutil
import sqlite3
from collections import Counter
from contextlib import closing
from datetime import datetime
from enum import StrEnum
from pathlib import Path

from reality_engine.db.readonly import connect_ro

DATA = Path("C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/data")
ROOT = Path("D:/RealityEngine/data/t267")
SOURCES = {
    "policy_events": (
        DATA / "equity_intelligence.db",
        "published_at",
        "source_kind,source_id,quote",
    ),
    "pib_releases": (
        DATA / "equity_intelligence.db",
        "posted_at",
        "release_date,title",
    ),
    "ann": (DATA / "bse_announcements.db", "DissemDT", "SCRIP_CD,NEWS_DT,NEWSSUB"),
    "rating_action": (
        Path("D:/RealityEngine/outside_doc/ratings.db"),
        "rating_date",
        "doc_id,agency,instrument,rating,action",
    ),
    "event": (
        Path("C:/RealityEngine/t242/fresh10_r3/events_mf_fresh10_r3.db"),
        "known_at",
        "store,doc_key,kind,seq",
    ),
}


def profile():
    for table, (path, stamp, key) in SOURCES.items():
        with closing(connect_ro(path, timeout_s=180)) as db:
            fields = [r[1] for r in db.execute(f"pragma table_info({table})")]
            stats = db.execute(f"""select count(*), count(nullif({stamp},'')),
                min(nullif({stamp},'')),max({stamp}) from {table}""").fetchone()
            repeats = db.execute(f"""select sum(n-1) from
                (select count(*) n from {table} group by {key} having count(*)>1)""").fetchone()[
                0
            ]
            yield table, stamp, key, *stats, repeats or 0, ", ".join(fields)


class Stage(StrEnum):
    PROPOSED = "proposed"
    APPROVED = "approved"
    RATIFIED = "ex_post_facto"
    NOTIFIED = "notified"
    AMENDED = "amended"
    WITHDRAWN = "withdrawn"


def repo(day, text):
    """Require the release masthead, resolution and contemporaneous decision."""
    date = datetime.strptime(day, "%Y-%m-%d")
    header = text[:1200].lower()
    if (
        "resolution of the monetary policy committee" not in header
        or "minutes of" in header
    ):
        return
    mast = re.search(r"\b([a-z]{3,9}) (\d{1,2}), (20\d\d)\b", header)
    if (
        not mast
        or mast[1] not in (date.strftime("%b").lower(), date.strftime("%B").lower())
        or (int(mast[2]), int(mast[3])) != (date.day, date.year)
    ):
        return
    match = re.search(
        r"(reduce|increase|keep|maintain) the policy repo rate.{0,140}?"
        r"(?:at|to) (\d(?:\.\s*\d{1,2})?) per cent",
        text[:2500],
        re.IGNORECASE | re.DOTALL,
    )
    if not match or not re.search(
        r"decided|voted",
        text[max(0, match.start() - 160) : match.start()],
        re.IGNORECASE,
    ):
        return
    sign = {"reduce": "down", "increase": "up", "keep": "hold", "maintain": "hold"}[
        match[1].lower()
    ]
    bp = re.search(r"by (\d+) (?:basis points|bps)", match[0])
    change = (
        0
        if sign == "hold"
        else int(bp[1]) * (1 if sign == "up" else -1)
        if bp
        else None
    )
    aim = re.search(
        r"objective of achieving [^.]{15,280}\.",
        text[match.end() : match.end() + 1300],
        re.IGNORECASE,
    )
    return {
        "actor": "RBI MPC",
        "instrument": "repo",
        "product": "policy rate",
        "sector": "monetary",
        "stage": Stage.NOTIFIED,
        "direction": sign,
        "known_at": day + "T23:59:59.999999+05:30",
        "quote": match[0],
        "aim": aim[0] if aim else None,
        "change_bp": change,
        "level_bp": round(float(match[2].replace(" ", "")) * 100),
        "package": "repo/" + day,
    }


# Products name the subject of the action, never the beneficiary of a trade.
SUBJECTS = (
    ("geosciences|mines|minerals", None, "mining"),
    ("biotechnology", None, "biotechnology"),
    ("petroleum|crude oil", "petroleum", "fuels"),
    ("launch pad", "launch infrastructure", "aerospace"),
    ("bypass|rail line", "transport infrastructure", "transport"),
    ("foodgrains?|food grains?", "foodgrains", "food"),
    ("tenancy", "rental housing", "real estate"),
    ("sinchayee|irrigation", "irrigation", "utilities"),
    ("textiles?|garments?|apparel", None, "textiles"),
    ("armed forces|defence", None, "defence"),
    ("specialty steel|steel", "steel", "metals"),
    ("food processing", "processed food", "food"),
    ("white goods|air conditioners", "white goods", "appliances"),
    ("battery|batteries|advanced chemistry cell", "batteries", "energy storage"),
    (
        "it hardware|electronics|semiconductor|electronic components?",
        "electronics",
        "technology",
    ),
    ("fertili[sz]ers?|nutrient based subsidy", "fertiliser", "chemicals"),
    ("copra", "copra", "agriculture"),
    ("sugarcane", "sugarcane", "agriculture"),
    ("sugar", "sugar", "food"),
    ("jute", "jute", "agriculture"),
    ("cotton", "cotton", "agriculture"),
    ("rice", "rice", "agriculture"),
    ("oilseeds?|edible oils?", "oilseeds", "agriculture"),
    ("kharif crops?|rabi crops?|wheat|pulses", "crops", "agriculture"),
    ("e-buses|e-bus|ebus|e-drive|electric vehicles?", "electric vehicles", "transport"),
    ("urea", "urea", "chemicals"),
    ("coal|lignite", "coal", "mining"),
    ("ethanol", "ethanol", "fuels"),
    ("solar|renewable energy", "renewables", "power"),
    ("electricity|power sector|transmission|hydro electric", "electricity", "power"),
    (
        "metro|railway lines?|rail projects?|multitracking|multi-tracking|doubling of",
        "rail",
        "transport",
    ),
    ("airport|airports|civil enclave", "airports", "transport"),
    ("aircraft|fighter jets?", "aircraft", "aerospace"),
    ("highways?|roads?|nh|expressway|ropeway", "roads and links", "transport"),
    ("ports?|container terminal", "ports", "transport"),
    (
        "pharmaceuticals?|medicines?|medical devices?|health|hospitals?",
        "healthcare",
        "health",
    ),
    ("schools?|education|universities|university", "education", "education"),
    ("housing|awaas|awas", "housing", "real estate"),
    ("pensions?|dearness allowance|bonus", "compensation", "labour"),
    ("water supply|irrigation", "water", "utilities"),
    ("agriculture|farmers?|livestock|fisheries", None, "agriculture"),
    ("telecom|spectrum|broadband", None, "telecom"),
    ("credit|loans?|lending|insurance", None, "financial services"),
)
TITLE = re.compile(
    r"^(?:[^:\n]{1,85}:\s*)?(?:the\s+)?(?:union\s+)?(?:appointments? committee of )?"
    r"(?:cabinet(?: committee on (?:economic affairs|security))?|ccea|ccs)\s+"
    r"(?:(?:has\s+)?approve[sd]|approval sets|(?:gives|accords)\s+approval)",
    re.IGNORECASE,
)


def stated_aim(title, decision):
    """Only explicit purposes in the headline or the operative paragraph."""
    for text in (title, decision):
        if re.search(
            r"\b(?:component|sub-scheme|set up in \d{4}|established in \d{4})\b",
            text,
            re.IGNORECASE,
        ):
            continue
        match = re.search(
            r"\b(?:with (?:a view|the aim|the objective) (?:to|of)|"
            r"(?:aims|seeks) to|aimed at|in order to|(?:primary |main )?(?:purpose|objective) (?:is|of))\b",
            text,
            re.IGNORECASE,
        )
        if match:
            tail = text[match.start() :]
            stop = re.search(r"\.(?=\s|$)|\n", tail)
            span = tail[: stop.end() if stop else None].strip()
            if 12 <= len(span) <= 650 and not span.endswith(("...", ":")):
                return span
    return None


RATIFICATION = re.compile(
    r"\bex[\s-]+post[\s-]+facto\s+approv(?:al|ed)(?=\b|for\b)", re.IGNORECASE
)


def panel_bid(issuer, paragraph):
    """Require both delegated authority and an actual bid acceptance."""
    if issuer != "Ministry of Finance":
        return False
    action = re.search(
        r"\bapproved\s+the\s+highest\s+(?:price\s+)?bid\b", paragraph, re.IGNORECASE
    )
    if not action:
        return False
    authority = paragraph[: action.start()].casefold()
    return (
        "alternative mechanism" in authority
        and "empowered" in authority
        and (
            "cabinet committee on economic affairs" in authority or "ccea" in authority
        )
    )


ACTION = re.compile(
    r"\b(?:cabinet|ccea|ccs).{0,500}?(?:has (?:accepted|granted enhanced delegation|extended|granted exemption|decided\b)|"
    r"\b(?:has)?approve[ds]|(?:accorded|gave|has\s*given) (?:its )?(?:in-principle )?approval)",
    re.IGNORECASE,
)


def reaction(title, issuer):
    """A ministry may repeat the full approval in the lead while commenting on it."""
    if not title or issuer in (
        "Cabinet",
        "Cabinet Committee on Economic Affairs (CCEA)",
    ):
        return False
    # A possessive or "of the Cabinet" makes the decision the subject of
    # commentary, even if the writer uses no familiar expression of praise.
    return bool(
        re.search(
            r"\b(?:cabinet|ccea|ccs)['\u2019]s\s+(?:approval|decision|nod)\b"
            r"|\b(?:approval|decision|nod)\s+of\s+(?:the\s+)?(?:union\s+)?(?:cabinet|ccea|ccs)\b"
            r"|\b(?:welcomes?|welcomed|hails?|hailed|lauds?|lauded|applauds?|thanks|"
            r"congratulates|expresses (?:gratitude|appreciation)|fulfils? (?:the )?(?:dreams|aspirations)|"
            r"fulfills? (?:the )?(?:dreams|aspirations))\b",
            title,
            re.IGNORECASE,
        )
    )


def cabinet(day, posted, title, body, issuer=None):
    if not title or not body or reaction(title, issuer):
        return
    m = re.match(r"Posted On:\s*(\d+ [A-Z]+ \d{4} \d+:\d\d[AP]M) by PIB[^\n]*\n", body)
    if not m:
        return
    paragraphs = [line.strip() for line in body[m.end() :].splitlines() if line.strip()]
    if not paragraphs:
        return
    # A highlights panel sometimes precedes the actual decision.
    official = issuer in ("Cabinet", "Cabinet Committee on Economic Affairs (CCEA)")
    candidates = (
        paragraphs[:10]
        if official or "highlights" in paragraphs[0].lower()
        else paragraphs[:1]
    )
    panel = panel_bid(issuer, paragraphs[0])
    paragraph = (
        paragraphs[0]
        if panel
        else next(
            (
                line
                for line in candidates
                if ACTION.search(line)
                or (
                    RATIFICATION.search(line)
                    and (
                        official
                        or re.search(r"\b(?:cabinet|ccea)\b", line, re.IGNORECASE)
                    )
                )
            ),
            None,
        )
    )
    if not paragraph and official:
        paragraph = next(
            (
                line
                for line in candidates
                if re.search(
                    r"\bgovernment.{0,220}?\bapproved\b|decided in the cabinet meeting today",
                    line,
                    re.IGNORECASE,
                )
            ),
            None,
        )
    if not paragraph:
        return
    decision = ACTION.search(paragraph)
    # A retrospective clause about past expenditure may follow a new sanction.
    ratification = RATIFICATION.search(paragraph)
    retrospective = bool(
        ratification and (not decision or ratification.start() < decision.end())
    )
    if (
        retrospective
        and not official
        and not re.search(r"chaired by", paragraph, re.IGNORECASE)
    ):
        return
    if not (official or panel or retrospective) and not re.search(
        r"\b(?:cabinet|ccea|ccs)\b", title, re.IGNORECASE
    ):
        # A ministry can quote a previous decision in an unrelated update.
        # Require the same subject in the operative passage, without a dated recap.
        if (
            not decision
            or decision.start() > 100
            or not re.search(r"chaired by|today|led by", decision[0], re.IGNORECASE)
        ):
            return
        if re.search(
            r"\b(?:in |on |held on )\d{1,2}(?:st|nd|rd|th)?[ .-]|^[\u201c\u201d]|\bin [a-z]{3,9} 20\d\d\b",
            paragraph,
            re.IGNORECASE,
        ):
            return

        def words(text):
            return set(re.findall(r"[a-z]{5,}", text.lower())) - {
                "india",
                "government",
                "prime",
                "minister",
                "union",
                "cabinet",
                "approved",
                "scheme",
                "under",
            }

        if len(words(title) & words(paragraph[decision.end() :])) < 3:
            return
    if re.search(r"^FAQs?\b|recent approval", title, re.IGNORECASE):
        return
    if re.search(
        r"\b(?:last year|previously|in a reply|had approved|was apprised|in a press conference|in a written reply|was stated by|read more:|has welcomed)\b",
        paragraph,
        re.IGNORECASE,
    ):
        return
    if re.search(
        r"\b(?:hails|welcomes|thanks|lauds|expresses|congratulates|briefing)\b",
        title,
        re.IGNORECASE,
    ):
        return
    try:
        stamp = datetime.strptime(m[1], "%d %b %Y %I:%M%p").isoformat(
            timespec="minutes"
        )
    except ValueError:
        return
    if (
        stamp != posted
        or stamp[:10] != day
        or re.search(r"review of", title, re.IGNORECASE)
    ):
        return
    lead = paragraph.lower()
    prefix = TITLE.match(title.strip())
    instrument = "approval"
    for word, kind in [
        (
            r"\b(mous?|memorand(?:um|a) (?:of|on) (?:understandings?|cooperation)|agreements?)\b",
            "agreement",
        ),
        (r"\bsubsid(?:y|ies)\b", "subsidy"),
        (r"\b(?:minimum support prices?|msp|remunerative price)\b", "support price"),
        (r"\b(?:schemes?|yojana|pli|production.linked incentive)\b", "scheme"),
        (r"\bprocurement\b", "procurement"),
    ]:
        if re.search(word, title, re.IGNORECASE):
            instrument = kind
            break
    if (
        instrument == "approval"
        and re.search(r"\bscheme\b", lead[:650])
        and not re.search(r"\bpolicy\b", title, re.IGNORECASE)
    ):
        instrument = "scheme"
    subject = title.strip()[prefix.end() if prefix else 0 :].strip()
    product = sector = None
    for pattern, item, industry in SUBJECTS:
        if re.search(r"\b(?:" + pattern + r")\b", subject, re.IGNORECASE):
            product, sector = item, industry
            break
    direction = None
    action = lead[decision.end() :][:160] if decision else ""
    for pattern, label in [
        ("withdrawal of|discontinuation of|abolition of", "withdraw"),
        ("reduction in|decrease in|lowering of", "down"),
        (
            "higher (?:\\w+ )?price|increase in|increase of|increased prices|enhancement of|expansion of|additional instalment",
            "up",
        ),
        ("continuation of|extension of", "extend"),
        (
            "opening of|setting up|establishment of|creation of|launch of|construction of",
            "create",
        ),
    ]:
        if re.search(
            r"\b(?:" + pattern + r")\b", subject + " " + action, re.IGNORECASE
        ):
            direction = label
            break
    if direction == "create" and (
        instrument == "agreement" or re.search("revised cost", subject, re.IGNORECASE)
    ):
        direction = None
    stage = (
        Stage.AMENDED
        if re.search(
            r"\b(?:amendments?|modifications?|revisions?)\b", subject, re.IGNORECASE
        )
        else Stage.APPROVED
    )
    key = re.sub(r"\W+", " ", subject.casefold()).strip()
    key = (
        key.replace("gati shakti", "gatishakti")
        .replace("arunachal pradash", "arunachal pradesh")
        .replace("sector qmcs", "sector omcs")
    )
    key = key.replace("animalhusbandry", "animal husbandry").replace(
        "newspace india", "new space india"
    )
    if (
        re.search(r"production.linked incentive|\\bpli\\b", paragraph, re.IGNORECASE)
        and sector == "telecom"
    ):
        key = "production linked incentive telecom"
    if instrument == "scheme" and "production linked incentive" in key and product:
        key = "production linked incentive " + product
    if retrospective:
        stage = Stage.RATIFIED
    if panel:
        instrument = "strategic disinvestment"
        stage = Stage.APPROVED
        direction = product = sector = None
    actor = (
        "CCEA-empowered Alternative Mechanism"
        if panel
        else "ACC"
        if re.search(r"appointments? committee of cabinet", lead)
        else "CCPA"
        if "cabinet committee on political affairs" in lead
        else "CCS"
        if "cabinet committee on security" in lead
        else "CCEA"
        if issuer == "Cabinet Committee on Economic Affairs (CCEA)"
        or re.search(r"cabinet committee (?:on|of) economic affairs|\bccea\b", lead)
        else "Union Cabinet"
    )
    return {
        "actor": actor,
        "instrument": instrument,
        "stage": stage,
        "product": product,
        "sector": sector,
        "direction": direction,
        "quote": title,
        "aim": stated_aim(title, paragraph),
        "issuer": issuer,
        "decision": paragraph,
        "known_at": stamp + ":59.999999+05:30",
        "package": "cabinet/" + day + "/" + key,
    }


MENTION = re.compile(r"cabinet|\bccea\b|\bccs\b", re.IGNORECASE)


def sources(db, census=None):
    for (
        i,
        day,
        url,
        created,
        digest,
    ) in (
        db.execute("""select doc_id,published_date,source_url,
            created_at,sha256_hash from raw_documents where source_type='RBI_Monetary_Policy'
            and published_date between '2019-01-01' and '2025-12-31' order by doc_id""")
    ):
        text = "\n".join(
            x[0]
            for x in db.execute(
                """select content from document_chunks
            where doc_id=? order by chunk_index limit 3""",
                (i,),
            )
        )
        if url and url.startswith(
            ("https://www.rbi.org.in/", "https://rbidocs.rbi.org.in/")
        ):
            yield f"doc/{i}", created, url, digest, text, repo(day, text)
    for i, day, posted, title, body, fetched, ministry in db.execute("""
        select prid,release_date,posted_at,title,body,fetched_at,ministry from pib_releases
        where release_date between '2019-01-01' and '2025-12-31'"""):
        if not MENTION.search(
            " ".join((ministry or "", title or "", (body or "")[:1500]))
        ):
            continue
        key = f"pib/{i}"
        row = cabinet(day, posted, title, body, ministry)
        if census is not None:
            census.append(
                (
                    key,
                    ministry,
                    day,
                    posted,
                    title,
                    body,
                    fetched,
                    row["known_at"] if row else None,
                    "decision"
                    if row
                    else "reaction"
                    if reaction(title, ministry)
                    else "withheld",
                    "unverified",
                )
            )
        yield (
            key,
            fetched,
            f"https://pib.gov.in/PressReleasePage.aspx?PRID={i}",
            None,
            ((title or "") + "\n" + (body or "")),
            row,
        )


def derive(row, prior):
    if row["change_bp"] is None and prior and prior["known_at"] < row["known_at"]:
        row["change_bp"] = row["level_bp"] - prior["level_bp"]
        row["method"] = (
            f"level difference vs {prior['source']} ({prior['level_bp']} bp)"
        )


def link_post(row, prior):
    """Only compare a ministry post to earlier official decisions. Exact subjects win."""
    if not row.get("issuer"):
        return
    day = datetime.fromisoformat(row["known_at"]).date()
    words = set(re.findall(r"[a-z]{4,}", row["decision"].casefold())) - {
        "union",
        "cabinet",
        "chaired",
        "prime",
        "minister",
        "shri",
        "narendra",
        "modi",
        "government",
        "approved",
        "committee",
        "affairs",
        "economic",
        "india",
    }
    if row["issuer"].startswith("Cabinet"):
        prior.setdefault(row["package"], (day, words, row["source"]))
    elif row["package"] not in prior:
        plausible = [
            (key, src)
            for key, (date, terms, src) in prior.items()
            if 0 <= (day - date).days <= 7
            and len(words & terms) >= max(7, 0.8 * len(terms))
        ]
        if len(plausible) == 1:
            row["package"], source = plausible[0]
            row["method"] = f"possible repeat of {source}"


def build(folder):
    if (
        shutil.disk_usage(folder.parent).free
        < shutil.disk_usage(folder.parent).total * 0.20 + 100_000_000
    ):
        raise OSError("20% reserve")
    folder.mkdir()
    rows = []
    rejected = Counter()
    census = []
    with closing(connect_ro(DATA / "equity_intelligence.db", timeout_s=180)) as db:
        for source, ingested, url, original, text, row in sources(db, census):
            if not row:
                rejected[source.split("/")[0]] += 1
                continue
            rows.append(
                dict(
                    row,
                    source=source,
                    ingested=ingested,
                    url=url,
                    original_hash=original,
                    snapshot=hashlib.sha256(text.encode()).hexdigest(),
                    text=text,
                    method="release-v5",
                    status="unverified",
                    surprise_bp=None,
                )
            )
    rows.sort(key=lambda r: (r["known_at"], r["source"]))
    prior = None
    official = {}
    for row in rows:
        link_post(row, official)
        if row["instrument"] == "repo":
            derive(row, prior)
            prior = row
    with closing(sqlite3.connect(folder / "events.db")) as out:
        out.executescript("""pragma journal_mode=off; pragma synchronous=off; pragma cache_size=-65536;
            create table release(source text, ingested text, url text, original_hash text,
            snapshot text, text text, method text, status text, package text, known_at text,
            actor text, instrument text, product text, sector text, stage text, direction text,
            issuer text, decision text, quote text, aim text, change_bp integer, level_bp integer, surprise_bp integer);""")
        out.execute("""create table census(source text,issuer text,release_date text,posted_at text,
          title text,body text,ingested text,known_at text,method text,status text)""")
        out.executemany("insert into census values (?,?,?,?,?,?,?,?,?,?)", census)
        fields = [x[1] for x in out.execute("pragma table_info(release)")]
        out.executemany(
            "insert into release values (:" + ",:".join(fields) + ")",
            [{k: r.get(k) for k in fields} for r in rows],
        )
        out.executescript("""create unique index provenance on release(source);
            create unique index census_id on census(source);
            create view event as select * from release where rowid in
            (select min(rowid) from release group by package);
            analyze; pragma journal_mode=delete;""")
        assert out.execute("pragma integrity_check").fetchone()[0] == "ok"
        out.row_factory = sqlite3.Row
        events = list(out.execute("select * from event order by known_at,source"))
        previous = set()
        prior_titles = set()
        for prior_folder in (
            "stage1",
            "stage1_regrade",
            "stage1_decisions",
            "stage1_panels",
        ):
            old = ROOT / prior_folder / "sample.csv"
            if old.exists():
                with old.open(encoding="utf-8-sig") as f:
                    for r in csv.DictReader(f):
                        previous.add(r["source"])
                        prior_titles.add((r["known_at"][:10], r["quote"]))
        excluded = {
            r["package"]
            for r in rows
            if r["source"] in previous
            or (r["known_at"][:10], r["quote"]) in prior_titles
        }
        pool = [r for r in events if r["package"] not in excluded]
        for name, sample in [
            ("sample", random.Random(26705).sample(pool, 100)),
            ("repo", [r for r in events if r["instrument"] == "repo"]),
        ]:
            with (folder / f"{name}.csv").open(
                "w", newline="", encoding="utf-8-sig"
            ) as f:
                writer = csv.writer(f)
                writer.writerow(fields + ["grade", "reason"])
                writer.writerows([*r, "", ""] for r in sample)
    print(len(rows), len(events), rejected)
