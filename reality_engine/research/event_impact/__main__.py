"""Read-only integrity checks for the frozen candidate store."""

import argparse
import hashlib
import re
import sqlite3
from contextlib import closing

from .events import (
    DATA,
    ROOT,
    build,
    cabinet,
    connect_ro,
    derive,
    link_post,
    profile,
    repo,
)


def audit_coverage(live, db):
    """Check raw coverage without the decision classifier or approval verbs."""
    retained = {r[0] for r in db.execute("select source from census")}
    mandatory = set()
    for (
        i,
        issuer,
        title,
        lead,
    ) in live.execute("""select prid,ministry,title,substr(body,1,1500)
              from pib_releases where release_date between '2019-01-01' and '2025-12-31'"""):
        text = " ".join((issuer or "", title or "", lead or "")).casefold()
        if "cabinet" in text or re.search(r"\b(?:ccs|ccea)\b", text):
            mandatory.add(f"pib/{i}")
    if mandatory != retained:
        raise ValueError(f"PIB census mismatch {sorted(mandatory ^ retained)[:10]}")
    if db.execute("""select c.source from census c left join release r using(source)
         where (c.method='decision') != (r.source is not null)
         or c.known_at is not r.known_at or c.issuer is not r.issuer and r.source is not null
         or (r.source is not null and (c.title != r.quote or instr(c.body,r.decision)=0))
         limit 1""").fetchone():
        raise ValueError("census classification mismatch")
    # Check decision coverage independently of the headline and classifier.
    for key, issuer, body, instrument, stage in db.execute("""
        select c.source,c.issuer,c.body,r.instrument,r.stage from census c
        left join release r using(source) where c.body is not null"""):
        lead = body.split("by PIB", 1)[-1].split("\n", 1)[-1].strip().splitlines()
        if not lead:
            continue
        opening = lead[0].lower()
        if (
            issuer == "Ministry of Finance"
            and "alternative mechanism" in opening
            and "empowered" in opening
            and "approved the highest" in opening
            and instrument != "strategic disinvestment"
        ):
            raise ValueError(f"missing panel approval {key}")
        if (
            issuer in ("Cabinet", "Cabinet Committee on Economic Affairs (CCEA)")
            and re.search(r"ex[- ]post[- ]facto approv", opening.split(". ex", 1)[0])
            and stage != "ex_post_facto"
        ):
            raise ValueError(f"missing ratification {key}")
    required = set()
    for (
        i,
    ) in live.execute("""select doc_id from raw_documents where source_type='RBI_Monetary_Policy'
               and published_date between '2019-01-01' and '2025-12-31'"""):
        lead = " ".join(
            x[0]
            for x in live.execute(
                "select content from document_chunks where doc_id=? order by chunk_index limit 2",
                (i,),
            )
        )
        if "resolution of the monetary policy committee" in lead[:1200].lower():
            required.add(f"doc/{i}")
    seen = {
        r[0] for r in db.execute("select source from release where instrument='repo'")
    }
    if required != seen:
        raise ValueError(f"resolution coverage mismatch {sorted(required ^ seen)}")
    print(len(retained), "PIB records retained")


def check(path):
    with closing(connect_ro(path)) as db:
        db.row_factory = sqlite3.Row
        previous = None
        releases = 0
        prior = None
        official = {}
        for r in db.execute("select * from release order by known_at,source"):
            day = r["known_at"][:10]
            if r["source"].startswith("doc/"):
                match = repo(day, r["text"])
                if match:
                    derive(match, prior)
                    if match.get("method", "release-v5") != r["method"]:
                        raise ValueError("missing change provenance")
                    prior = r
            else:
                title, body = r["text"].split("\n", 1)
                match = cabinet(day, r["known_at"][:16], title, body, r["issuer"])
            if match and r["issuer"]:
                match["source"] = r["source"]
                link_post(match, official)
                if match.get("method", "release-v5") != r["method"]:
                    raise ValueError("missing repeat provenance")
            if (
                not match
                or any(
                    r[k] != match.get(k)
                    for k in (
                        "decision",
                        "issuer",
                        "actor",
                        "instrument",
                        "stage",
                        "product",
                        "sector",
                        "direction",
                        "quote",
                        "aim",
                        "known_at",
                        "change_bp",
                        "level_bp",
                        "package",
                    )
                )
                or not "2019" <= day < "2026"
                or r["status"] != "unverified"
                or r["surprise_bp"] is not None
                or hashlib.sha256(r["text"].encode()).hexdigest() != r["snapshot"]
            ):
                raise ValueError(r["source"])
            releases += 1
        for r in db.execute(
            "select * from event where instrument='repo' order by known_at"
        ):
            if previous is not None:
                delta = r["level_bp"] - previous
                if r["change_bp"] != delta or r["direction"] != (
                    "up" if delta > 0 else "down" if delta < 0 else "hold"
                ):
                    raise ValueError(r["source"])
            previous = r["level_bp"]
        if (
            db.execute("""select package from release group by package
                except select package from event""").fetchone()
            or db.execute("""
                select package,min(known_at) from release group by package
                except select package,known_at from event""").fetchone()
        ):
            raise ValueError("missing first posting")
        counts = tuple(
            db.execute(
                "select count(*),count(distinct substr(known_at,1,10)) from event"
            ).fetchone()
        )
        if not releases or previous is None:
            raise ValueError("empty release audit")
        if path.parent.parent == ROOT:
            with closing(
                connect_ro(DATA / "equity_intelligence.db", timeout_s=120)
            ) as live:
                audit_coverage(live, db)
        print(releases, "releases,", *counts, "events / dates")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--profile", action="store_true")
    group.add_argument("--build", metavar="NEW_DIRECTORY")
    args = parser.parse_args()
    if args.profile:
        for row in profile():
            print(*row)
    elif args.build:
        if not args.build.isidentifier():
            parser.error("provide a new directory name")
        build(ROOT / args.build)
        check(ROOT / args.build / "events.db")
    else:
        check(ROOT / "stage1_reactions/events.db")
