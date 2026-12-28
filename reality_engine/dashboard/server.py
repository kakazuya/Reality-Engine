"""Local dashboard page: stdlib server bound to 127.0.0.1, three tabs.

Stack choice (see docs/DASHBOARD.md): plain Python http.server with
server-rendered HTML - no new packages, small RAM, and the typed functions
in market.py / holdings.py stay callable by agents without a browser.
All stores are opened read-only; results are cached for 10 minutes.
"""
from __future__ import annotations

import argparse
import html
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from reality_engine.dashboard import holdings as holdings_mod
from reality_engine.dashboard import market as market_mod
from reality_engine.dashboard.format_in import fmt_crore, fmt_num, fmt_pct

_CACHE: dict = {"at": 0.0, "snapshot": None, "drop": None}
_LOCK = threading.Lock()
TTL_S = 600


def _snapshot(db_path):
    now = time.monotonic()
    with _LOCK:
        if _CACHE["snapshot"] is None or now - _CACHE["at"] > TTL_S:
            _CACHE["snapshot"] = market_mod.get_market_snapshot(db_path)
            _CACHE["at"] = now
        return _CACHE["snapshot"]


def _drop_summary(drop_dir):
    with _LOCK:
        if _CACHE["drop"] is None:
            _CACHE["drop"] = holdings_mod.scan_drop_folder(drop_dir)
        return _CACHE["drop"]


def _esc(text) -> str:
    return html.escape("" if text is None else str(text), quote=True)


def _fresh_label(source) -> str:
    if source.as_of is None:
        return "no data fed yet"
    label = f"as of {_esc(source.as_of)}"
    if source.behind_since:
        label += f" — behind since {_esc(source.behind_since)} (feed stopped)"
    if source.note:
        label += f" · {_esc(source.note)}"
    return label


def _pos_cell(pct) -> str:
    if pct is None:
        return '<td class="num">—</td>'
    width = max(0.0, min(100.0, pct))
    return (
        f'<td class="num"><span class="bar"><span class="fill" '
        f'style="width:{width:.0f}%"></span></span>{pct:.0f}%</td>'
    )


def _trend_word(trend: str) -> str:
    return {
        "up": "▲ up", "down": "▼ down", "flat": "■ flat",
        "short history": "short history", "stopped": "stopped",
    }.get(trend, _esc(trend))


def _index_table(rows) -> str:
    head = (
        "<tr><th>Index</th><th class='num'>Last close</th><th class='num'>Day</th>"
        "<th class='num'>3 months</th><th class='num'>In 3m range</th>"
        "<th class='num'>From 3m high</th><th class='num'>1 year</th>"
        "<th class='num'>In 1y range</th><th class='num'>From 1y high</th>"
        "<th>Trend (3m)</th><th>As of</th></tr>"
    )
    body = []
    for r in rows:
        w3, w1 = r.window_3m, r.window_1y
        body.append(
            f"<tr data-exch='{_esc(r.exchange)}' data-name='{_esc(r.name.lower())}'>"
            f"<td>{_esc(r.exchange)} · {_esc(r.name)}</td>"
            f"<td class='num'>{fmt_num(r.close)}</td>"
            f"<td class='num'>{fmt_pct(r.day_change_pct)}</td>"
            f"<td class='num'>{fmt_pct(w3.change_pct)}</td>"
            f"{_pos_cell(w3.range_position_pct)}"
            f"<td class='num'>{fmt_pct(w3.from_high_pct)}</td>"
            f"<td class='num'>{fmt_pct(w1.change_pct)}</td>"
            f"{_pos_cell(w1.range_position_pct)}"
            f"<td class='num'>{fmt_pct(w1.from_high_pct)}</td>"
            f"<td>{_trend_word(r.trend_3m)}</td>"
            f"<td>{_esc(r.as_of)}</td></tr>"
        )
    return f"<table class='dense index-table'><thead>{head}</thead>" \
           f"<tbody>{''.join(body)}</tbody></table>"


def _small_table(title: str, source, head: list[str], rows: list[list[str]]) -> str:
    th = "".join(f"<th class='num'>{_esc(h)}</th>" for h in head)
    trs = "".join(
        "<tr>" + "".join(f"<td class='num'>{_esc(c)}</td>" for c in row) + "</tr>"
        for row in rows
    )
    return (
        f"<section class='block'><h3>{_esc(title)}</h3>"
        f"<p class='fresh'>{_fresh_label(source)}</p>"
        f"<table class='dense'><thead><tr>{th}</tr></thead>"
        f"<tbody>{trs}</tbody></table></section>"
    )


def render_market(snap) -> str:
    src = snap.sources
    fii_rows = [[r.date, fmt_crore(r.fii_net_cr), fmt_crore(r.dii_net_cr)]
                for r in snap.fii_dii]
    breadth_rows = [[r.date, str(r.advances), str(r.declines), str(r.unchanged)]
                    for r in snap.breadth]
    deliv_rows = [[r.date, _share(r.delivery_share_pct), str(r.companies)]
                  for r in snap.delivery_nse]
    bse_deliv_rows = [[r.date, _share(r.delivery_share_pct), str(r.companies)]
                      for r in snap.delivery_bse]
    live = [r for r in snap.indexes if not r.stopped]
    stopped = [r for r in snap.indexes if r.stopped]
    groups = market_mod.group_indexes(snap.indexes)
    group_html = []
    for grp in groups:
        body = _index_table(grp.rows)
        if grp.folded:
            group_html.append(
                f"<details class='fold'><summary>{_esc(grp.title)} "
                f"({len(grp.rows)})</summary>{body}</details>")
        else:
            group_html.append(
                f"<section class='idx-group'><h3>{_esc(grp.title)} "
                f"({len(grp.rows)})</h3>{body}</section>")
    parts = [
        "<h2>Market</h2>",
        f"<p class='live-note'>&#9711; Live place, not connected yet: "
        f"{_esc(snap.live_note)}</p>",
        f"<p class='fresh'>Indexes as of {_esc(src['NSE indexes'].as_of)} (NSE) and "
        f"{_esc(src['BSE indexes'].as_of)} (BSE), each index against its own "
        "last 3 months and 1 year. 'In range' 0% = at the window low, "
        "100% = at the window high.</p>",
        "<div class='cols'>",
        _small_table("Foreign and domestic cash, net per day (₹ crore)",
                     src["FII/DII cash"], ["Date", "Foreign (FII)", "Domestic (DII)"],
                     fii_rows),
        _small_table("Market breadth — shares up / down / flat that day",
                     src["Market breadth"], ["Date", "Advanced", "Declined", "Unchanged"],
                     breadth_rows),
        _small_table("NSE delivery share — delivered quantity as share of traded (all scrips)",
                     src["NSE delivery share"], ["Date", "Delivery share", "Companies"],
                     deliv_rows),
        _small_table("BSE delivery share — delivered quantity as share of traded (all scrips)",
                     src["BSE delivery share"],
                     ["Date", "Delivery share", "Companies"], bse_deliv_rows),
        "</div>",
        "<section class='block'><h3>Indexes we hold</h3>"
        "<p><button data-filter='ALL' class='on'>All</button> "
        "<button data-filter='NSE'>NSE</button> "
        "<button data-filter='BSE'>BSE</button> "
        "<input id='index-search' type='search' placeholder='Find an index…' "
        "aria-label='Find an index'></p>",
        "".join(group_html),
        f"<p class='fresh'>{len(stopped)} older indexes whose feed stopped "
        "long ago are folded at the foot of this page.</p>"
        "</section>",
    ]
    # Stopped indexes: one plain block, last fed close only, clearly dated.
    stop_rows = "".join(
        f"<tr><td>{_esc(r.exchange)} · {_esc(r.name)}</td>"
        f"<td class='num'>{fmt_num(r.close)}</td><td>{_esc(r.as_of)}</td></tr>"
        for r in stopped
    )
    parts.append(
        "<section class='block'><details><summary>Indexes whose feed has stopped "
        f"({len(stopped)})</summary>"
        "<p class='fresh'>Last fed close only — not today's figure.</p>"
        f"<table class='dense'><thead><tr><th>Index</th><th class='num'>Last fed close</th>"
        f"<th>As of</th></tr></thead><tbody>{stop_rows}</tbody></table></details></section>"
    )
    return "".join(parts)


def _share(pct) -> str:
    return "—" if pct is None else f"{pct:.1f}%"


def render_leads() -> str:
    missing = [
        "A tested selection rule — proof that a stated rule beats the benchmark over 1 year.",
        "Company facts read for every listed company (presentations, calls, filings), not a sample.",
        "Strategy tests by regime and holding period, with the winning rules stated plainly.",
        "Sizing, holding-time and exit rules tested on that selection.",
        "A daily check (about 9 p.m.) that turns the tests into buy / hold / trim / sell calls.",
    ]
    items = "".join(f"<li>{_esc(m)}</li>" for m in missing)
    return (
        "<h2>Leads</h2>"
        "<p class='empty-note'>No tested selection exists yet, so there are no "
        "companies to recommend. Nothing is shown here until a rule has "
        "passed its tests — no example or placeholder companies.</p>"
        "<section class='block'><h3>What will appear here, best first</h3>"
        "<table class='dense'><thead><tr><th>Company</th><th>Our call</th>"
        "<th class='num'>Expected margin</th><th class='num'>Probability</th>"
        "<th>Valuation, with every assumption shown</th><th>Facts</th></tr></thead>"
        "<tbody><tr><td colspan='6' class='c'>— nothing yet —</td></tr>"
        "</tbody></table>"
        "<p class='fresh'>One click on a company will open its case: why we "
        "expect it to beat the benchmark, the probability, the valuation "
        "6 months to 1 year ahead with assumptions, and our call — buy, "
        "hold, trim or sell. The facts behind it sit one click further.</p>"
        "</section>"
        "<section class='block'><h3>Still missing before any lead can be shown</h3>"
        f"<ul class='missing'>{items}</ul></section>"
    )


def render_record(drop_files) -> str:
    if drop_files:
        rows = "".join(
            "<tr>"
            f"<td>{_esc(f.path_name)}</td>"
            f"<td>{_esc(f.kind if f.recognised else 'not recognised')}</td>"
            f"<td class='num'>{f.row_count if f.recognised else '—'}</td>"
            f"<td>{_esc(f.message or 'readable')}</td></tr>"
            for f in drop_files
        )
        drop_block = (
            "<table class='dense'><thead><tr><th>File</th><th>Kind</th>"
            "<th class='num'>Rows</th><th>Status</th></tr></thead>"
            f"<tbody>{rows}</tbody></table>"
            "<p class='fresh'>Amounts from these files are never shown in "
            "summaries, logs or reports — only file kind and row count.</p>"
        )
    else:
        drop_block = (
            "<p class='empty-note'>No files in the private drop folder yet. "
            "Drop the Zerodha and Angel One exports — holdings, profit and "
            "loss, orders — there, daily or weekly. They stay on this PC.</p>"
        )
    return (
        "<h2>Our record</h2>"
        "<p class='empty-note'>No tested selection exists yet, so there is no "
        "record to grade: no stocks we said would win, nothing to mark "
        "right or wrong, and no factor weights to correct. This tab fills "
        "only from real, dated calls and real outcomes.</p>"
        "<section class='block'><h3>What will appear here</h3>"
        "<ul class='missing'>"
        "<li>Each past call: the stock, what we expected, what happened.</li>"
        "<li>Whether we held it, and how far off the call was.</li>"
        "<li>Which factors counted too much or too little, and what we change.</li>"
        "</ul></section>"
        "<section class='block'><h3>Broker files dropped on this PC</h3>"
        f"{drop_block}</section>"
    )


CSS = """
body{font:14px/1.45 'Segoe UI',system-ui,sans-serif;margin:0;color:#1c2430;background:#f4f6f8}
header{background:#16324f;color:#fff;padding:10px 18px;display:flex;gap:18px;align-items:baseline;flex-wrap:wrap}
header h1{font-size:17px;margin:0;font-weight:600}
header .gen{color:#bcd0e4;font-size:12px}
nav a{color:#d7e5f5;text-decoration:none;padding:6px 12px;border-radius:4px}
nav a.on{background:#fff;color:#16324f;font-weight:600}
main{padding:14px 18px 40px;max-width:1920px;margin:0 auto}
h2{font-size:19px;margin:2px 0 8px}
h3{font-size:14px;margin:0 0 4px}
.block{background:#fff;border:1px solid #d9e1e8;border-radius:6px;padding:10px 12px;margin:12px 0}
.cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:12px}
.cols .block{margin:0}
table.dense{border-collapse:collapse;width:100%;font-size:12.5px}
table.dense th{text-align:left;border-bottom:1px solid #ccd6df;padding:4px 6px;color:#41546a;font-weight:600}
table.dense td{border-bottom:1px solid #e7edf2;padding:3px 6px}
table.dense td.num,table.dense th.num{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
td.c{text-align:center;color:#6b7c8d}
.fresh{color:#5a6b7c;font-size:12px;margin:2px 0 8px}
.live-note{background:#fff3d6;border:1px solid #e3cf8a;border-radius:6px;padding:8px 12px}
.empty-note{background:#fff;border:1px solid #d9e1e8;border-radius:6px;padding:10px 12px}
.bar{display:inline-block;width:44px;height:8px;background:#e3eaf0;border-radius:3px;vertical-align:middle;margin-right:6px;position:relative}
.bar .fill{position:absolute;left:0;top:0;bottom:0;background:#5b83a6;border-radius:3px}
button{font:inherit;font-size:12.5px;padding:3px 10px;border:1px solid #b8c7d6;background:#fff;border-radius:4px;cursor:pointer}
button.on{background:#16324f;color:#fff;border-color:#16324f}
input[type=search]{font:inherit;font-size:12.5px;padding:3px 8px;border:1px solid #b8c7d6;border-radius:4px;margin-left:8px}
ul.missing{margin:4px 0 4px 18px;padding:0}
details.fold{margin:8px 0;border:1px solid #d9e1e8;border-radius:6px;padding:6px 10px;background:#fafcfe}
details.fold summary{cursor:pointer;font-weight:600;font-size:13px;color:#16324f;padding:2px 0}
.idx-group{margin:10px 0 4px}
.idx-group h3{font-size:13px;color:#16324f}
@media (max-width:1400px){table.dense{font-size:12px}}
"""


def render_page(tab: str, snap, drop_files) -> str:
    body = {
        "leads": render_leads,
        "record": lambda: render_record(drop_files),
    }
    content = render_market(snap) if tab == "market" else body[tab]()
    nav = "".join(
        f"<a href='/?tab={name}' class='{'on' if tab == name else ''}'>{label}</a>"
        for name, label in [("leads", "Leads"), ("market", "Market"),
                            ("record", "Our record")]
    )
    return (
        f"<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        f"<meta name='viewport' content='width=device-width,initial-scale=1'>"
        f"<title>Dashboard — {_esc(tab)}</title><style>{CSS}</style></head><body>"
        f"<header><h1>Dashboard</h1><nav>{nav}</nav>"
        f"<span class='gen'>Numbers from this PC's feeds · made "
        f"{_esc(snap.generated_on)}</span></header>"
        f"<main>{content}</main>"
        "<script>"
        "const rows=[...document.querySelectorAll('.index-table tbody tr[data-exch]')];"
        "if(rows.length){let ex='ALL';"
        "const apply=()=>{const q=document.getElementById('index-search').value.toLowerCase();"
        "const active=ex!=='ALL'||q.length>0;"
        "rows.forEach(r=>{r.style.display=(ex==='ALL'||r.dataset.exch===ex)&&r.dataset.name.includes(q)?'':'none';});"
        "document.querySelectorAll('details.fold').forEach(d=>{"
        "const has=[...d.querySelectorAll('tbody tr[data-exch]')].some(r=>r.style.display!=='none');"
        "d.style.display=(has||!active)?'':'none';if(active&&has)d.open=true;});"
        "document.querySelectorAll('section.idx-group').forEach(s=>{"
        "const has=[...s.querySelectorAll('tbody tr[data-exch]')].some(r=>r.style.display!=='none');"
        "s.style.display=has?'':'none';});};"
        "document.querySelectorAll('[data-filter]').forEach(b=>b.onclick=()=>{"
        "document.querySelectorAll('[data-filter]').forEach(x=>x.classList.remove('on'));"
        "b.classList.add('on');ex=b.dataset.filter;apply();});"
        "document.getElementById('index-search').oninput=apply;}"
        "</script></body></html>"
    )


def make_handler(db_path=None, drop_dir=None):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):  # keep the console quiet; no amounts logged
            pass

        def _send(self, body: bytes, content_type: str, status: int = 200):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802 (stdlib name)
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)
            try:
                snap = _snapshot(db_path)
            except Exception as exc:
                self._send(f"<h1>Dashboard data unavailable</h1><p>{_esc(exc)}</p>"
                           .encode(), "text/html; charset=utf-8", 500)
                return
            if parsed.path == "/api/health":
                self._send(b'{"ok": true}', "application/json")
            elif parsed.path == "/api/market.json":
                drop = _drop_summary(drop_dir)
                payload = snap.to_dict()
                payload["broker_files"] = [
                    {"name": f.path_name, "kind": f.kind,
                     "recognised": f.recognised, "rows": f.row_count,
                     "message": f.message}
                    for f in drop
                ]
                self._send(json.dumps(payload).encode(), "application/json")
            elif parsed.path in ("/", "/index.html"):
                tab = (query.get("tab") or ["market"])[0]
                if tab not in ("leads", "market", "record"):
                    tab = "market"
                page = render_page(tab, snap, _drop_summary(drop_dir))
                self._send(page.encode("utf-8"), "text/html; charset=utf-8")
            else:
                self._send(b"not found", "text/plain", 404)

    return Handler


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Local dashboard (127.0.0.1 only)")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=None, help="path to equity_intelligence.db")
    parser.add_argument("--drop-dir", default=None,
                        help="broker drop folder (default D:/RealityEngine/private_dashboard/drop)")
    args = parser.parse_args(argv)
    if args.host not in ("127.0.0.1", "localhost", "::1"):
        raise SystemExit("refusing to bind beyond localhost: this page is PC-only")
    db_path = str(market_mod.resolve_db_path(args.db))
    drop_dir = Path(args.drop_dir) if args.drop_dir else holdings_mod.DEFAULT_DROP_DIR
    server = ThreadingHTTPServer((args.host, args.port),
                                 make_handler(db_path, drop_dir))
    print(f"Dashboard: http://127.0.0.1:{args.port}/  (db: {db_path})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
