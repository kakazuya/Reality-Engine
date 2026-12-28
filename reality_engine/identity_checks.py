"""Frozen-sample and invariant checks for the identity side database (T-258 round 4).

Reads the frozen CSV samples in ``reality_engine/tests/fixtures/identity``.
``run_sample_checks`` returns rows (check_name, passed, total, detail) and is used
both by the builder (stored in ``check_results``) and by the tests.
"""
from __future__ import annotations

import csv
import datetime as dt
import re
from collections import defaultdict
from pathlib import Path

METRICS = ("RevenueFromOperations", "ProfitLossForPeriod")


def _rows(path: Path) -> list[dict]:
    with open(path, encoding="utf-8", newline="") as fh:
        return list(csv.DictReader(fh))


def _close(a: float | None, b: float | None, tol: float = 1e-6) -> bool:
    if a is None or b is None:
        return False
    return abs(float(a) - float(b)) <= tol * max(1.0, abs(float(a)), abs(float(b)))


def _norm_name(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (s or "").lower()).replace("limited", "").replace("ltd", "")


def run_sample_checks(con, fixtures: Path) -> list[tuple]:
    out: list[tuple] = []
    fixtures = Path(fixtures)

    renamed = _rows(fixtures / "sample_renamed.csv")
    isin_split = _rows(fixtures / "sample_isin_split.csv")
    not_trading = _rows(fixtures / "sample_not_trading.csv")
    restated = _rows(fixtures / "sample_restated_results_seed20270303.csv")
    isin_new = _rows(fixtures / "sample_seed20270304_isin.csv")
    reused = _rows(fixtures / "sample_seed20270304_reused.csv")

    expected_by_sid: dict[str, str] = {}
    wrong_joins: list[str] = []

    def record(sid: str, expected_entity: str, tag: str):
        if sid in expected_by_sid and expected_by_sid[sid] != expected_entity:
            wrong_joins.append(f"{tag}: {sid} joins {expected_by_sid[sid]} and {expected_entity}")
        expected_by_sid[sid] = expected_entity
        pref = con.execute("SELECT issuer_prefix FROM security WHERE security_id = ?", [sid]).fetchone()
        if not pref or pref[0] != expected_entity:
            wrong_joins.append(f"{tag}: {sid} prefix {pref[0] if pref else None} != {expected_entity}")

    # ---------------------------------------------------------------- old 60 company sample
    rn_right, rn_detail = 0, []
    for r in renamed:
        sids_old = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='name' AND value=? AND source='NSE namechange.csv'",
            [r["old_name"]]).fetchall()}
        sids_new = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='name' AND value=? AND source='NSE namechange.csv'",
            [r["new_name"]]).fetchall()}
        sids_sym = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [r["symbol"]]).fetchall()}
        sids = sids_old | sids_new
        ok = len(sids) == 1 and len(sids_old) == 1 and len(sids_new) == 1
        if ok:
            sid = next(iter(sids))
            if sids_sym and sid not in sids_sym:
                ok = False
            if ok:
                record(sid, r["entity_id"], f"renamed:{r['symbol']}")
                rn_right += 1
                rn_detail.append(f"{r['symbol']}->{sid}")
        else:
            rn_detail.append(f"MISS {r['symbol']}: old={sids_old} new={sids_new}")
    out.append(("renamed_companies", rn_right, len(renamed),
                "frozen sample 20 renamed; " + "; ".join(rn_detail[:6])))

    # old ISIN-change sample: linkage + observed NSE provenance (effective dates live in the new sample)
    is_right, is_detail = 0, []
    for r in isin_split:
        old_rows = con.execute(
            "SELECT DISTINCT security_id, CAST(observed_from AS VARCHAR), CAST(observed_to AS VARCHAR) "
            "FROM security_isin_observed WHERE isin=? AND exchange='NSE'", [r["old_isin"]]).fetchall()
        new_rows = con.execute(
            "SELECT DISTINCT security_id, CAST(observed_from AS VARCHAR), CAST(observed_to AS VARCHAR) "
            "FROM security_isin_observed WHERE isin=? AND exchange='NSE'", [r["new_isin"]]).fetchall()
        s_old = {x[0] for x in old_rows}
        s_new = {x[0] for x in new_rows}
        ok = len(s_old) == 1 and s_new == s_old and len(new_rows) == 1 and len(old_rows) == 1
        if ok:
            sid = next(iter(s_old))
            if old_rows[0][2] != r["old_last_date"] or new_rows[0][1] != r["new_first_date"]:
                ok = False
                is_detail.append(f"DATE {r['symbol']} old={old_rows[0][2]} new={new_rows[0][1]}")
            if ok:
                record(sid, r["entity_id"], f"isin:{r['symbol']}")
                is_right += 1
                is_detail.append(f"{r['symbol']}->{sid}")
        else:
            is_detail.append(f"MISS {r['symbol']}: old={s_old} new={s_new}")
    out.append(("isin_changed_after_split_old_sample", is_right, len(isin_split),
                "old frozen 20 split sample: same security + observed NSE dates; " + "; ".join(is_detail[:5])))

    nt_right, nt_detail = 0, []
    for r in not_trading:
        sids = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='isin' AND value=?",
            [r["last_isin"]]).fetchall()}
        if len(sids) != 1:
            nt_detail.append(f"MISS {r['entity_id']} sids={sids}")
            continue
        sid = next(iter(sids))
        sec = con.execute(
            "SELECT issuer_prefix, status_today, last_trade_any, last_price FROM security WHERE security_id=?",
            [sid]).fetchone()
        end = con.execute(
            "SELECT CAST(day AS VARCHAR), last_price FROM ended WHERE security_id=? AND exchange='ALL'",
            [sid]).fetchone()
        ok = (sec is not None and sec[1] != "active" and end is not None
              and end[0] == r["last_trade_date"] and _close(end[1], float(r["last_close"])))
        if ok:
            record(sid, r["entity_id"], f"not_trading:{r['entity_id']}")
            nt_right += 1
            nt_detail.append(f"{r['entity_id']}->{sid}")
        else:
            nt_detail.append(f"MISS {r['entity_id']}: status={sec[1] if sec else None} end={end}")
    out.append(("no_longer_trading_companies", nt_right, len(not_trading),
                "frozen sample 20 dead companies; " + "; ".join(nt_detail[:5])))

    total_right = rn_right + is_right + nt_right
    total_n = len(renamed) + len(isin_split) + len(not_trading)
    out.append(("sample60_right", total_right, total_n,
                f"renamed={rn_right}, isin={is_right}, dead={nt_right}"))
    out.append(("sample60_wrongly_joined", len(wrong_joins), total_n,
                "must be 0; " + ("; ".join(wrong_joins[:5]) if wrong_joins else "no cross-company joins")))
    distinct_entities = len({r["entity_id"] for r in renamed} | {r["entity_id"] for r in isin_split} |
                            {r["entity_id"] for r in not_trading})
    out.append(("sample60_distinct_expected_entities", distinct_entities, 60, "frozen sample entities are disjoint"))

    # ---------------------------------------------------------------- new restated sample (seed 20270303, period_start key)
    pub_right = pubf_right = use_after = use_before = 0
    r_detail = []
    for r in restated:
        metric = r["metric"]
        if metric not in METRICS:
            r_detail.append(f"bad metric {metric}")
            continue
        sid_row = con.execute("SELECT security_id FROM results_key_source WHERE file=? LIMIT 1", [r["before_file"]]).fetchone()
        if not sid_row:
            r_detail.append(f"no security for {r['entity_id']}")
            continue
        sid = sid_row[0]
        b_rows = con.execute("SELECT usable_from, usable_to, filing_date FROM results_key_usable WHERE file=?", [r["before_file"]]).fetchall()
        a_rows = con.execute("SELECT usable_from, usable_to, filing_date FROM results_key_usable WHERE file=?", [r["after_file"]]).fetchall()
        # public view: before on its own filing date, after on its own filing date
        qb = con.execute(f"""
            SELECT file, CAST(filing_date AS VARCHAR), "{metric}" FROM results_key_public_on(DATE '{r['before_date']}')
            WHERE security_id=? AND period_start=? AND period_end=? AND basis=?
        """, [sid, r["period_start"], r["period_end"], r["basis"]]).fetchall()
        qa = con.execute(f"""
            SELECT file, CAST(filing_date AS VARCHAR), "{metric}" FROM results_key_public_on(DATE '{r['after_date']}')
            WHERE security_id=? AND period_start=? AND period_end=? AND basis=?
        """, [sid, r["period_start"], r["period_end"], r["basis"]]).fetchall()
        ok_pub = (len(qb) == 1 and len(qa) == 1 and qb[0][0] == r["before_file"] and qa[0][0] == r["after_file"]
                  and qb[0][1] == r["before_date"] and qa[0][1] == r["after_date"]
                  and _close(qb[0][2], float(r["before_value"])) and _close(qa[0][2], float(r["after_value"]))
                  and not _close(r["before_value"], r["after_value"]))
        if ok_pub:
            pub_right += 1
        else:
            r_detail.append(f"PUB MISS {r['entity_id']} {r['period_end']}: b={len(qb)} a={len(qa)}")
        fb = con.execute(f"""
            SELECT count(*) FROM results_facts_public_on(DATE '{r['before_date']}')
            WHERE security_id=? AND key_period_start=? AND key_period_end=? AND basis=? AND concept=? AND value=?
        """, [sid, r["period_start"], r["period_end"], r["basis"], metric, float(r["before_value"])]).fetchone()[0]
        fa = con.execute(f"""
            SELECT count(*) FROM results_facts_public_on(DATE '{r['after_date']}')
            WHERE security_id=? AND key_period_start=? AND key_period_end=? AND basis=? AND concept=? AND value=?
        """, [sid, r["period_start"], r["period_end"], r["basis"], metric, float(r["after_value"])]).fetchone()[0]
        if fb > 0 and fa > 0:
            pubf_right += 1
        else:
            r_detail.append(f"PUBFACT MISS {r['entity_id']} {r['period_end']}: {fb},{fa}")
        # usable view: after is on usable_from; before on last valid day before after_usable if it has a usable interval
        if a_rows:
            a_uf = a_rows[0][0]
            qa_u = con.execute(f"""
                SELECT file, "{metric}" FROM results_key_on(DATE '{a_uf.isoformat()}')
                WHERE security_id=? AND period_start=? AND period_end=? AND basis=?
            """, [sid, r["period_start"], r["period_end"], r["basis"]]).fetchall()
            if len(qa_u) == 1 and qa_u[0][0] == r["after_file"] and _close(qa_u[0][1], float(r["after_value"])):
                use_after += 1
        if b_rows and a_rows and b_rows[0][0] < a_rows[0][0]:
            day_before = a_rows[0][0] - dt.timedelta(days=1)
            if day_before < b_rows[0][0]:
                day_before = b_rows[0][0]
            qb_u = con.execute(f"""
                SELECT file, "{metric}" FROM results_key_on(DATE '{day_before.isoformat()}')
                WHERE security_id=? AND period_start=? AND period_end=? AND basis=?
            """, [sid, r["period_start"], r["period_end"], r["basis"]]).fetchall()
            if len(qb_u) == 1 and qb_u[0][0] == r["before_file"] and _close(qb_u[0][1], float(r["before_value"])):
                use_before += 1
            else:
                r_detail.append(f"USEB MISS {r['entity_id']} {r['period_end']}: {len(qb_u)}")
    out.append(("restated_seed20270303_public_key", pub_right, len(restated),
                "30 like-for-like pairs, public_on(before_date) and public_on(after_date); " + "; ".join(r_detail[:5])))
    out.append(("restated_seed20270303_public_facts", pubf_right, len(restated),
                "same 30 pairs in results_facts_public_on; " + "; ".join(r_detail[:5])))
    out.append(("restated_seed20270303_usable_after", use_after, len(restated),
                "after figure returns on its usable_from day; " + "; ".join(r_detail[:5])))
    out.append(("restated_seed20270303_usable_before", use_before, len(restated),
                "before figure returns on last usable day before the after version (same-usable-day pairs are superseded and counted); " + "; ".join(r_detail[:5])))

    # ---------------------------------------------------------------- period_start is in the key (OIL duration case)
    oil = con.execute("""
        SELECT count(DISTINCT period_start), list(DISTINCT period_start), list(DISTINCT RevenueFromOperations)
        FROM results_key_on(DATE '2025-12-15')
        WHERE symbol='OIL' AND period_end='2025-09-30' AND basis='standalone'
    """).fetchone()
    oil_ok = oil[0] >= 2
    out.append(("period_start_in_key", 1 if oil_ok else 0, 1,
                f"OIL 2025-09-30 standalone on 2025-12-15 returns {oil[0]} periods {oil[1]} values {oil[2]} (both durations stay, not a restatement)"))

    # ---------------------------------------------------------------- visibility over all rows
    rk_u_bad, rk_u_n = con.execute("""
        SELECT count(*) FILTER (WHERE usable_from < filing_date OR filing_date IS NULL), count(*) FROM results_key_usable
    """).fetchone()
    rk_p_bad, rk_p_n = con.execute("""
        SELECT count(*) FILTER (WHERE public_from < filing_date OR filing_date IS NULL), count(*) FROM results_key_public
    """).fetchone()
    ft_u_bad, ft_u_n = con.execute("""
        SELECT count(*) FILTER (WHERE usable_from < filing_date OR filing_date IS NULL), count(*) FROM results_facts_known
    """).fetchone()
    ft_p_bad, ft_p_n = con.execute("""
        SELECT count(*) FILTER (WHERE public_from < filing_date OR filing_date IS NULL), count(*) FROM results_facts_public
    """).fetchone()
    out.append(("results_key_usable_visible_before_filing_date", int(rk_u_bad), int(rk_u_n), "must be 0 over all rows"))
    out.append(("results_key_public_visible_before_filing_date", int(rk_p_bad), int(rk_p_n), "must be 0 over all rows"))
    out.append(("results_facts_usable_visible_before_filing_date", int(ft_u_bad), int(ft_u_n), "must be 0 over all rows"))
    out.append(("results_facts_public_visible_before_filing_date", int(ft_p_bad), int(ft_p_n), "must be 0 over all rows"))

    # ---------------------------------------------------------------- usable_from rule over all rows
    bad_after, n_rows = con.execute("""
        SELECT count(*) FILTER (WHERE CAST(filed_at_local AS TIME) > TIME '15:30:00' AND NOT (usable_from > filing_date)), count(*)
        FROM results_key_usable
    """).fetchone()
    bad_before = con.execute("""
        SELECT count(*) FROM results_key_usable r JOIN trading_days d ON d.day = r.filing_date
        WHERE CAST(r.filed_at_local AS TIME) <= TIME '15:30:00' AND r.usable_from <> r.filing_date
    """).fetchone()[0]
    bad_nontrading = con.execute("""
        SELECT count(*) FROM results_key_usable r
        LEFT JOIN trading_days d ON d.day = r.filing_date
        WHERE d.day IS NULL AND (r.usable_from <= r.filing_date OR r.usable_from IS NULL)
    """).fetchone()[0]
    bad_next_traded = con.execute("""
        WITH td AS (SELECT day, lead(day) OVER (ORDER BY day) AS nxt FROM trading_days)
        SELECT count(*) FROM results_key_usable r JOIN td ON td.day = r.filing_date
        WHERE CAST(r.filed_at_local AS TIME) > TIME '15:30:00' AND r.usable_from <> td.nxt
    """).fetchone()[0]
    bad_next_nontraded = con.execute("""
        WITH nt AS (
            SELECT DISTINCT r.filing_date AS fd FROM results_key_usable r
            LEFT JOIN trading_days d ON d.day = r.filing_date WHERE d.day IS NULL
        ), nxt AS (
            SELECT nt.fd, min(t.day) AS nd FROM nt JOIN trading_days t ON t.day > nt.fd GROUP BY 1
        )
        SELECT count(*) FROM results_key_usable r JOIN nxt ON nxt.fd = r.filing_date
        WHERE r.usable_from <> nxt.nd
    """).fetchone()[0]
    bad_next = int(bad_next_traded) + int(bad_next_nontraded)
    bad_total = int(bad_after) + int(bad_before) + int(bad_nontrading) + int(bad_next)
    out.append(("usable_from_rule_all_rows", bad_total, int(n_rows),
                f"violations after15:30={bad_after}, at_or_before15:30={bad_before}, non_trading_day={bad_nontrading}, next_session={bad_next}"))

    # public vs usable macro example: find an after-15:30 restatement where public sees it on filing date
    ex = None
    for r in restated:
        t = dt.datetime.fromisoformat(r["after_known_at_src"])
        if t.time() > dt.time(15, 30):
            arow = con.execute("SELECT usable_from FROM results_key_usable WHERE file=?", [r["after_file"]]).fetchone()
            if arow and arow[0] > dt.date.fromisoformat(r["after_date"]):
                pub_hit = con.execute("""
                    SELECT count(*) FROM results_key_public_on(CAST(? AS DATE)) WHERE file=?
                """, [r["after_date"], r["after_file"]]).fetchone()[0]
                use_hit = con.execute("""
                    SELECT count(*) FROM results_key_on(CAST(? AS DATE)) WHERE file=?
                """, [r["after_date"], r["after_file"]]).fetchone()[0]
                use_next = con.execute("""
                    SELECT count(*) FROM results_key_on(CAST(? AS DATE)) WHERE file=?
                """, [arow[0], r["after_file"]]).fetchone()[0]
                if pub_hit == 1 and use_hit == 0 and use_next == 1:
                    ex = f"{r['after_file']} filed {r['after_known_at_src']} (>15:30), usable_from {arow[0]}"
                break
    out.append(("usable_and_public_macros_distinct", 1 if ex else 0, 1,
                ex or "no after-15:30 example settled"))

    # ---------------------------------------------------------------- new ISIN sample (seed 20270304)
    ni_right, ni_detail = 0, []
    for r in isin_new:
        sids_old = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='isin' AND value=?", [r["old_isin"]]).fetchall()}
        sids_new = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='isin' AND value=?", [r["new_isin"]]).fetchall()}
        ok = len(sids_old) == 1 and sids_new == sids_old
        if not ok:
            ni_detail.append(f"MISS {r['entity_id']} old={sids_old} new={sids_new}")
            continue
        sid = next(iter(sids_old))
        ch = con.execute(
            "SELECT CAST(change_date AS VARCHAR), evidence FROM isin_change WHERE security_id=? AND old_isin=? AND new_isin=?",
            [sid, r["old_isin"], r["new_isin"]]).fetchone()
        old_v = con.execute("SELECT CAST(valid_to AS VARCHAR) FROM security_name WHERE security_id=? AND attr='isin' AND value=?",
                            [sid, r["old_isin"]]).fetchone()
        new_v = con.execute("SELECT CAST(valid_from AS VARCHAR) FROM security_name WHERE security_id=? AND attr='isin' AND value=?",
                            [sid, r["new_isin"]]).fetchone()
        exp_d = dt.date.fromisoformat(r["expected_change_date"])
        exp_old_to = (exp_d - dt.timedelta(days=1)).isoformat()
        ok2 = (ch is not None and ch[0] == r["expected_change_date"] and ch[1] in ("corporate_action", "price_step")
               and old_v and old_v[0] == exp_old_to and new_v and new_v[0] == r["expected_change_date"])
        if ok2:
            record(sid, r["entity_id"], f"new_isin:{r['symbol']}")
            ni_right += 1
            ni_detail.append(f"{r['symbol']}->{sid}@{ch[0]}")
        else:
            ni_detail.append(f"DATE {r['entity_id']}: ch={ch} old_v={old_v} new_v={new_v}")
    out.append(("seed20270304_changed_isin", ni_right, len(isin_new),
                "20 fresh changed-ISIN companies: effective date from action/price step; " + "; ".join(ni_detail[:5])))

    # ---------------------------------------------------------------- new reused symbol/name sample (seed 20270304)
    ru_right, ru_detail = 0, []
    for r in reused:
        cat = r["category"]
        ent = r["entity_id"]
        sec_rows = con.execute("SELECT security_id FROM security WHERE issuer_prefix=? AND kind IN ('ordinary','equity_separate')", [ent]).fetchall()
        if len(sec_rows) != 1:
            ru_detail.append(f"MISS {cat} {ent}: {len(sec_rows)} securities")
            continue
        sid = sec_rows[0][0]
        ok = False
        if cat == "symbol_used_by_two_companies":
            sym = r["symbol"]
            ids = {x[0] for x in con.execute("SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [sym]).fetchall()}
            if r["role"] == "wrong_isin_company":
                right_sid = con.execute("SELECT security_id FROM security WHERE issuer_prefix=?", [r["right_prefix"]]).fetchone()
                f_sid = con.execute("""
                    SELECT right_security_id FROM source_fault WHERE symbol=? AND right_prefix=? LIMIT 1
                """, [sym, r["right_prefix"]]).fetchone()
                ok = (sid not in ids and right_sid is not None and right_sid[0] in ids
                      and f_sid is not None and f_sid[0] == right_sid[0])
            elif r["role"] == "owner":
                ok = ids == {sid}
            else:  # current_symbol_owner (symbol reused earlier too)
                ok = sid in ids and r["other_entity"] != ent
        elif cat == "shared_name_two_companies":
            other = con.execute("SELECT security_id FROM security WHERE issuer_prefix=? AND kind IN ('ordinary','equity_separate')", [r["other_entity"]]).fetchone()
            if other and other[0] != sid:
                names_me = {_norm_name(x[0]) for x in con.execute(
                    "SELECT DISTINCT value FROM security_name WHERE security_id=? AND attr='name'", [sid]).fetchall()}
                names_other = {_norm_name(x[0]) for x in con.execute(
                    "SELECT DISTINCT value FROM security_name WHERE security_id=? AND attr='name'", [other[0]]).fetchall()}
                target = _norm_name(r["shared_name"])
                ok = target in names_me and target in names_other
        else:
            ok = False
        if ok:
            record(sid, ent, f"reused:{cat}:{ent}")
            ru_right += 1
            ru_detail.append(f"{ent}->{sid}")
        else:
            ru_detail.append(f"MISS {cat} {ent} {r['symbol']} {r['role']}")
    out.append(("seed20270304_reused_symbols_names", ru_right, len(reused),
                "20 fresh reused-symbol/name companies; " + "; ".join(ru_detail[:5])))

    # ---------------------------------------------------------------- reviewer regression cases
    fault_blocks = con.execute("""
        SELECT symbol, wrong_isin, right_security_id, right_prefix, COUNT(*) FROM source_fault
        WHERE table_name='px_nse' GROUP BY 1,2,3,4 ORDER BY 1
    """).fetchall()
    expected_blocks = {
        "CREATIVE": ("INE146E01015", "INE985W"), "FOCUS": ("INE0DXR01010", "INE593W"),
        "HSIL": ("INE0GYI01028", "INE415A"), "WORTH": ("INE114O01020", "INE196Y"),
    }
    wb_ok = len(fault_blocks) == 4
    for sym, wrong, _sid, right, _n in fault_blocks:
        if expected_blocks.get(sym) != (wrong, right):
            wb_ok = False
    wb_ok = wb_ok and con.execute("SELECT count(*) FROM source_fault WHERE table_name='px_daily'").fetchone()[0] == 4
    wb_ok = wb_ok and con.execute("SELECT count(*) FROM doubtful WHERE issue='wrong_isin_in_nse_price_rows'").fetchone()[0] == 4
    out.append(("wrong_isin_blocks_swept", 1 if wb_ok else 0, 1,
                f"source_fault px_nse blocks {fault_blocks}; doubtful rows stay with symbol's company"))

    ex_checks = [
        ("INE081A", "INE081A01012", "INE081A01020", "2022-07-28"),
        ("INE797F", "INE797F01012", "INE797F01020", "2022-04-19"),
        ("INE040A", "INE040A01018", "INE040A01026", "2011-07-14"),
        ("INE040A", "INE040A01026", "INE040A01034", "2019-09-19"),
    ]
    ex_right = 0
    for p, old, new, exp in ex_checks:
        r = con.execute("""
            SELECT CAST(change_date AS VARCHAR) FROM isin_change i JOIN security s USING(security_id)
            WHERE s.issuer_prefix=? AND old_isin=? AND new_isin=?
        """, [p, old, new]).fetchone()
        if r and r[0] == exp:
            ex_right += 1
    out.append(("reviewer_isin_date_examples", ex_right, len(ex_checks),
                "TATASTEEL 2022-07-28, JUBLFOOD 2022-04-19, HDFCBANK 2011-07-14 and 2019-09-19"))

    unsettled = con.execute("SELECT count(*) FROM isin_change WHERE evidence NOT IN ('corporate_action','price_step','observed_switch')").fetchone()[0]
    null_dates = con.execute("SELECT count(*) FROM isin_change WHERE evidence NOT IN ('corporate_action','price_step','observed_switch') AND change_date IS NOT NULL").fetchone()[0]
    out.append(("isin_unsettled_counted", 1 if unsettled > 0 and null_dates == 0 else 0, int(unsettled),
                f"{unsettled} ISIN change dates unsettled -> NULL and counted; non-null among them={null_dates}"))

    # old symbols attached (fix 7)
    old_attached = con.execute("""
        SELECT count(*) FROM gap_report WHERE metric='security_name_old_symbols_attached'
    """).fetchone()
    old_metric = con.execute("SELECT value FROM gap_report WHERE metric='security_name_old_symbols_attached'").fetchone()[0]
    spec_ok = 0
    for old_sym, new_sym in [("DHARAMSI", "DMCC"), ("JACPL", "JUBLCPL")]:
        sids_old = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [old_sym]).fetchall()}
        sids_new = {x[0] for x in con.execute(
            "SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value=?", [new_sym]).fetchall()}
        if sids_old and sids_new and sids_old <= sids_new:
            spec_ok += 1
    out.append(("old_symbols_attached", 1 if old_metric >= 268 and spec_ok == 2 else 0, int(old_metric),
                f"old symbols attached to new symbol's security = {old_metric}; DHARAMSI->DMCC={spec_ok >= 1}, JACPL->JUBLCPL={spec_ok == 2}"))

    ph_rows = con.execute("SELECT isin, symbol, security_id FROM placeholder_document_map").fetchall()
    ph_ok = len(ph_rows) == 4 and all(r[2] for r in ph_rows)
    out.append(("placeholder_docs_mapped", 1 if ph_ok else 0, len(ph_rows),
                f"placeholder document ISINs mapped by symbol: {[(r[0], r[2]) for r in ph_rows]}"))

    # ---------------------------------------------------------------- round-3 ISIN repairs and audit
    named = [
        ("INE927D", ["2014-10-08", "2022-02-21", "2025-01-31"], None),
        ("INE914G", [None], None),
        ("INE802C", ["2021-11-18"], "corporate_action"),
        ("INE920A", ["2023-08-21"], "price_step"),
        ("INE235C", ["2025-06-19", "2025-10-03"], None),
        ("INE0138", ["2022-10-27"], "price_step"),
    ]
    named_ok = 0
    for pref, exp_dates, exp_ev in named:
        rows = con.execute("""
            SELECT CAST(change_date AS VARCHAR), evidence FROM isin_change i JOIN security s USING(security_id)
            WHERE s.issuer_prefix=? ORDER BY i.old_isin
        """, [pref]).fetchall()
        got_dates = [r[0] for r in rows]
        ok = got_dates == exp_dates
        if exp_ev and rows:
            ok = ok and rows[0][1] == exp_ev
        if ok:
            named_ok += 1
    out.append(("r3_isin_named_cases", named_ok, len(named),
                "JBMA 3 dates; POLYSPIN NULL; SSWL 2021-11-18; DOLPHIN 2023-08-21; SUMEETINDS 2025-06-19/2025-10-03; KSHITIJPOL 2022-10-27"))
    audit_n, flagged_n, dated_n, mismatch_n = con.execute("""
        SELECT (SELECT count(*) FROM isin_change_audit),
               (SELECT count(*) FROM isin_change_audit WHERE audit_flagged),
               (SELECT count(*) FROM isin_change_audit WHERE change_date IS NOT NULL),
               (SELECT count(*) FROM (SELECT security_id, old_isin, new_isin, change_date, evidence FROM isin_change
                                      EXCEPT SELECT security_id, old_isin, new_isin, change_date, evidence FROM isin_change_audit))
    """).fetchone()
    out.append(("r3_isin_audit_whole_table", 1 if flagged_n == 0 and mismatch_n == 0 and audit_n > 0 else 0, int(dated_n),
                f"dated={dated_n}, NULL={audit_n-dated_n}, flagged(>5d from new first and from every price step)={flagged_n}, audit mismatch={mismatch_n}"))
    in9_dvr = con.execute("""
        SELECT security_id, issuer_prefix, linked_security_id FROM security
        WHERE security_id LIKE 'SEC_IN9%' AND kind='equity_separate' ORDER BY security_id
    """).fetchall()
    in9_other = con.execute("SELECT count(*) FROM other_instrument WHERE isin LIKE 'IN9%'").fetchone()[0]
    in9_total = con.execute("""
        SELECT count(DISTINCT x) FROM (
            SELECT value AS x FROM security_name WHERE attr='isin' AND value LIKE 'IN9%'
            UNION SELECT isin FROM other_instrument WHERE isin LIKE 'IN9%')
    """).fetchone()[0]
    in9_ok = (len(in9_dvr) == 4 and all(r[2] for r in in9_dvr) and in9_other == 174 and in9_total == 179)
    out.append(("r3_in9_lines", 1 if in9_ok else 0, int(in9_total),
                f"DVR securities={len(in9_dvr)} linked={all(r[2] for r in in9_dvr)}; other_instrument IN9={in9_other}; all IN9 ISINs covered={in9_total}"))
    ended_ln = con.execute("""
        SELECT count(*) FROM ended e JOIN security s USING(security_id)
        WHERE e.exchange='ALL' AND s.status_today='listed_not_trading'
    """).fetchone()[0]
    out.append(("r3_ended_excludes_listed_not_trading", 1 if ended_ln == 0 else 0, 1,
                f"listed_not_trading rows in ended ALL={ended_ln}"))
    chain_ok = 0
    chain_metric = int(con.execute("SELECT value FROM gap_report WHERE metric='symbolchange_chain_resolved'").fetchone()[0])
    attached_metric = int(con.execute("SELECT value FROM gap_report WHERE metric='security_name_old_symbols_attached'").fetchone()[0])
    ab = {x[0] for x in con.execute("SELECT DISTINCT security_id FROM security_name WHERE attr='nse_symbol' AND value='ABANLLOYD'").fetchall()}
    closed = {
        "DPTL": con.execute("SELECT CAST(min(valid_to) AS VARCHAR) FROM security_name WHERE attr='nse_symbol' AND value='DPTL' AND source='NSE symbolchange.csv'").fetchone()[0],
        "DPL": con.execute("SELECT CAST(min(valid_to) AS VARCHAR) FROM security_name WHERE attr='nse_symbol' AND value='DPL' AND source='NSE symbolchange.csv'").fetchone()[0],
        "DVL": con.execute("SELECT CAST(max(valid_to) AS VARCHAR) FROM security_name WHERE attr='nse_symbol' AND value='DVL' AND source='NSE symbolchange.csv'").fetchone()[0],
    }
    if chain_metric >= 17 and attached_metric >= 286 and ab and closed == {"DPTL": "2014-11-11", "DPL": "2019-01-01", "DVL": None}:
        chain_ok = 1
    out.append(("r3_symbolchange_chains_closed", chain_ok, 1,
                f"chain_resolved={chain_metric}, old_attached={attached_metric}, ABANLOYD={sorted(ab)}, new valid_to={closed}"))

    # ---------------------------------------------------------------- round-4 open-switch / direction / date meaning
    from reality_engine.scripts.identity_build import (
        DATE_MEANING, is_open_adjustment, plausible_open_ratio)

    dm_bad = con.execute(
        "SELECT count(*) FROM isin_change WHERE date_meaning IS DISTINCT FROM ?", [DATE_MEANING]).fetchone()[0]
    dm_bad_aud = con.execute(
        "SELECT count(*) FROM isin_change_audit WHERE date_meaning IS DISTINCT FROM ?", [DATE_MEANING]).fetchone()[0]
    n_dm = con.execute("SELECT count(*) FROM isin_change").fetchone()[0]
    out.append(("r4_date_meaning", 1 if dm_bad == 0 and dm_bad_aud == 0 and n_dm > 0 else 0, int(n_dm),
                f"isin_change rows={n_dm}, bad date_meaning={dm_bad}, audit bad={dm_bad_aud}; meaning='{DATE_MEANING}'"))

    directed = [
        ("INE528G", "INE528G01019", "INE528G01027", "2017-09-21", "corporate_action"),
        ("INE528G", "INE528G01027", "INE528G01035", "2020-03-16", "observed_switch"),
        ("INE572A", "INE572A01028", "INE572A01036", "2023-09-18", "corporate_action"),
        ("INE655I", "INE655I01024", "INE655I01032", None, None),
        ("INE149A", "INE149A01025", "INE149A01033", "2017-09-25", "price_step"),
        ("INE220J", "INE220J01017", "INE220J01025", "2013-07-04", "price_step"),
        ("INE237A", "INE237A01028", "INE237A01036", "2026-01-14", "price_step"),
        ("INE268L", "INE268L01020", "INE268L01046", "2024-09-10", "price_step"),
        ("INE309M", "INE309M01012", "INE309M01020", "2024-11-05", "price_step"),
        ("INE483S", "INE483S01020", "INE483S01038", "2026-10-19", "price_step"),
        ("INE081A", "INE081A01012", "INE081A01020", "2022-07-28", "corporate_action"),
        ("INE797F", "INE797F01012", "INE797F01020", "2022-04-19", "corporate_action"),
        ("INE040A", "INE040A01018", "INE040A01026", "2011-07-14", "corporate_action"),
        ("INE040A", "INE040A01026", "INE040A01034", "2019-09-19", "corporate_action"),
        ("INE927D", "INE927D01010", "INE927D01028", "2014-10-08", "corporate_action"),
        ("INE927D", "INE927D01028", "INE927D01044", "2022-02-21", "corporate_action"),
        ("INE927D", "INE927D01044", "INE927D01051", "2025-01-31", "corporate_action"),
        ("INE802C", "INE802C01017", "INE802C01033", "2021-11-18", "corporate_action"),
        ("INE920A", "INE920A01011", "INE920A01037", "2023-08-21", "price_step"),
        ("INE235C", "INE235C01010", "INE235C01028", "2025-06-19", "price_step"),
        ("INE235C", "INE235C01028", "INE235C01036", "2025-10-03", "corporate_action"),
        ("INE0138", "INE013801019", "INE013801027", "2022-10-27", "price_step"),
    ]
    dir_ok = 0
    dir_detail = []
    for pref, old, new, exp_d, exp_ev in directed:
        r = con.execute("""
            SELECT CAST(i.change_date AS VARCHAR), i.evidence FROM isin_change i JOIN security s USING(security_id)
            WHERE s.issuer_prefix=? AND i.old_isin=? AND i.new_isin=?
        """, [pref, old, new]).fetchone()
        ok = (r is not None and r[0] == exp_d and (exp_ev is None or r[1] == exp_ev))
        if ok:
            dir_ok += 1
        else:
            dir_detail.append(f"{pref} {old}->{new}: got {r}, want {exp_d}/{exp_ev}")
    reverse = con.execute("""
        SELECT count(*) FROM isin_change WHERE old_isin='INE572A01036' AND new_isin='INE572A01028'
    """).fetchone()[0]
    birlacot_reason = con.execute("""
        SELECT reason FROM isin_change i JOIN security s USING(security_id)
        WHERE s.issuer_prefix='INE655I' AND old_isin='INE655I01024' AND new_isin='INE655I01032'
          AND change_date IS NULL
    """).fetchone()
    ok_dir = dir_ok == len(directed) and reverse == 0 and birlacot_reason is not None
    out.append(("r4_directed_intervals", dir_ok if (reverse == 0 and birlacot_reason is not None) else 0, len(directed),
                f"directed (old,new,day)={dir_ok}/{len(directed)}, JBCHEPHARM reverse rows={reverse}, "
                f"BIRLACOT NULL reason={birlacot_reason[0] if birlacot_reason else None}; " + "; ".join(dir_detail[:4])))

    sec_cur = con.execute("SELECT security_id, isin_current FROM security").fetchall()
    isets = defaultdict(set)
    for sid, val in con.execute("SELECT security_id, value FROM security_name WHERE attr='isin'").fetchall():
        isets[sid].add(val)
    edges_by_sec = defaultdict(list)
    for sid, old, new in con.execute("SELECT security_id, old_isin, new_isin FROM isin_change").fetchall():
        edges_by_sec[sid].append((old, new))
    masters = defaultdict(set)
    has_snap = True
    try:
        atom = {v: sid for sid, vs in isets.items() for v in vs}
        mrows = con.execute("""
            SELECT isin FROM snap.security_master WHERE isin LIKE 'INE%' OR isin LIKE 'IN9%'
            UNION SELECT isin FROM snap.nse_master WHERE isin LIKE 'INE%' OR isin LIKE 'IN9%'
            UNION SELECT isin FROM snap.bse_master WHERE isin LIKE 'INE%' OR isin LIKE 'IN9%'
        """).fetchall()
        for (isin,) in mrows:
            if isin in atom:
                masters[atom[isin]].add(isin)
    except Exception:
        has_snap = False
    term_bad, master_bad, master_checked = [], [], 0
    for sid, cur in sec_cur:
        ed = edges_by_sec.get(sid, [])
        if ed:
            succ, pred, nodes = defaultdict(list), defaultdict(list), set()
            for o, n in ed:
                succ[o].append(n)
                pred[n].append(o)
                nodes.update([o, n])
            terms = [x for x in nodes if not succ[x]]
            branch = any(len(v) > 1 for v in succ.values()) or any(len(v) > 1 for v in pred.values())
            if branch or len(terms) != 1 or terms[0] != cur or len(nodes) != len(ed) + 1:
                term_bad.append((sid, terms, cur))
            terminal = terms[0] if len(terms) == 1 else None
        else:
            terminal = cur
            if cur not in isets.get(sid, set()):
                term_bad.append((sid, "no-isin-row", cur))
        if has_snap and ed and masters.get(sid):
            master_checked += 1
            if terminal not in masters[sid]:
                master_bad.append((sid, terminal, sorted(masters[sid])))
    chain_ok = len(sec_cur) - len(term_bad) - len(master_bad)
    out.append(("r4_chain_terminal_every_security", chain_ok, len(sec_cur),
                f"security rows={len(sec_cur)}, bad chain terminal={len(term_bad)} {term_bad[:3]}, "
                f"master-list mismatch={len(master_bad)} {master_bad[:3]}, transition chains master-checked={master_checked}, "
                f"snapshot_attached={has_snap}"))

    # every dated price_step row: raw unadjusted open vs previous close on that exchange
    con.execute("""
        CREATE OR REPLACE TEMP TABLE _r4_ps AS
        SELECT security_id, change_date FROM isin_change
        WHERE evidence='price_step' AND change_date IS NOT NULL
    """)
    n_ps = con.execute("SELECT count(*) FROM _r4_ps").fetchone()[0]
    existing_tables = {r[0] for r in con.execute(
        "SELECT table_name FROM duckdb_tables() WHERE NOT internal").fetchall()}
    if "sec_open_calc" in existing_tables:
        # during the build the same security/exchange open-vs-prior-close series is already materialised
        px_rows = con.execute("""
            SELECT p.security_id, p.change_date, c.exch, c.open, c.prev_close, c.ratio
            FROM _r4_ps p JOIN sec_open_calc c
              ON c.security_id = p.security_id AND c.date = p.change_date
        """).fetchall()
        by_ps = defaultdict(list)
        for sid, d, ex, o, pc, ratio in px_rows:
            by_ps[(sid, d)].append((ex, o, pc, ratio))
        ps_bad, ps_ok = [], 0
        for sid, d in con.execute("SELECT security_id, change_date FROM _r4_ps").fetchall():
            vals = by_ps.get((sid, d), [])
            good = any(is_open_adjustment(o, pc) and pc and plausible_open_ratio(o / pc) for ex, o, pc, _r in vals)
            if good:
                ps_ok += 1
            else:
                ps_bad.append((sid, str(d), [(ex, o, pc) for ex, o, pc, _r in vals]))
        con.execute("DROP TABLE IF EXISTS _r4_ps")
    else:
        con.execute("""
            CREATE OR REPLACE TEMP TABLE _r4_isins AS
            SELECT DISTINCT security_id, value AS isin FROM security_name
            WHERE attr='isin' AND security_id IN (SELECT security_id FROM _r4_ps)
        """)
        con.execute("""
            CREATE OR REPLACE TEMP TABLE _r4_px AS
            WITH raw AS (
                SELECT a.security_id, 'NSE' AS exch, p.date, p.isin, p.open, p.close
                FROM snap.px_nse p JOIN _r4_isins a ON a.isin = p.isin
                UNION ALL
                SELECT a.security_id, 'BSE', p.date, p.isin, p.open, p.close
                FROM snap.px_bse p JOIN _r4_isins a ON a.isin = p.isin
            ),
            dedup AS (
                SELECT * FROM raw
                QUALIFY row_number() OVER (PARTITION BY security_id, exch, date ORDER BY open) = 1
            )
            SELECT security_id, exch, date, open,
                   lag(close) OVER (PARTITION BY security_id, exch ORDER BY date) AS prev_close
            FROM dedup
        """)
        px_rows = con.execute("""
            SELECT p.security_id, p.change_date, x.exch, x.open, x.prev_close
            FROM _r4_ps p JOIN _r4_px x ON x.security_id = p.security_id AND x.date = p.change_date
        """).fetchall()
        by_ps = defaultdict(list)
        for sid, d, ex, o, pc in px_rows:
            by_ps[(sid, d)].append((ex, o, pc))
        ps_bad, ps_ok = [], 0
        for sid, d in con.execute("SELECT security_id, change_date FROM _r4_ps").fetchall():
            vals = by_ps.get((sid, d), [])
            good = any(is_open_adjustment(o, pc) and pc and plausible_open_ratio(o / pc) for ex, o, pc in vals)
            if good:
                ps_ok += 1
            else:
                ps_bad.append((sid, str(d), vals))
        for _t in ("_r4_ps", "_r4_isins", "_r4_px"):
            con.execute(f"DROP TABLE IF EXISTS {_t}")
    out.append(("r4_price_step_open_evidence", ps_ok, int(n_ps),
                f"dated price_step rows with raw open vs previous-close plausible ratio on an exchange={ps_ok}/{n_ps}; "
                f"bad={ps_bad[:5]}"))

    # ---------------------------------------------------------------- alive Jan 2019 plausible
    alive = con.execute("""
        SELECT count(DISTINCT issuer_prefix) FROM security WHERE kind IN ('ordinary','equity_separate') AND alive_jan_2019
    """).fetchone()[0]
    traded_jan = int(con.execute("SELECT value FROM gap_report WHERE metric='traded_in_jan_2019'").fetchone()[0])
    active_today = int(con.execute("SELECT value FROM gap_report WHERE metric='companies_active_today'").fetchone()[0])
    plausible = (3500 <= alive <= 5500) and alive >= traded_jan
    out.append(("alive_jan_2019_plausible", 1 if plausible else 0, int(alive),
                f"alive_span={alive}, traded_in_jan2019={traded_jan}, active_today={active_today}; plausible vs BSE+NSE Jan-2019 listed universe (~4,400-5,500)"))
    return out
