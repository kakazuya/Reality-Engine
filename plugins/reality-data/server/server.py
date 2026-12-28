"""reality-data MCP server (stdio).

One call should be enough to learn where the data lives; a few calls should be
enough to answer a company question.  Every tool is read-only and returns
provenance.  ``search_docs`` is imported from the co-located ``search_docs.py``
module when that module is present.
"""
from __future__ import annotations

import os
import re
import sys
import threading
from pathlib import Path
from typing import Any

SERVER_DIR = Path(__file__).resolve().parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
# search_docs.py imports reality_engine.search.*; a script launch does not put
# the checkout root on sys.path, so add the explicit env root (or derive it).
_REPO_ROOT = Path(os.environ.get("REALITY_DATA_REPO_ROOT") or SERVER_DIR.parents[2]).resolve()
if str(_REPO_ROOT) not in sys.path:
    sys.path.append(str(_REPO_ROOT))

from mcp.server import MCPServer
from mcp.types import ToolAnnotations

import catalog as catalog_mod
import core

_NO_PILOT3_SQL = os.environ.get("REALITY_DATA_NO_PILOT3_SQL") == "1"

INSTRUCTIONS = """Local reality-engine data search. The data is read-only and every answer carries provenance.

PILOT3 FIRST: the pilot3_* tools hold every company in their database's company table -- the whole NSE+BSE universe the build covers (thousands of companies), never a sample of three: check coverage with pilot3_sql ('SELECT COUNT(*) FROM company') instead of assuming a company is absent. For any company in that table (symbol, BSE code, ISIN or name) every question goes to the pilot3_* tools before any other tool. They read one script-built database per call: the registered store that holds the company (REALITY_PILOT3_STORES; one store per test company), with dated page text of every held document, KPI series, reported and derived financial lines, ratios, shareholding, management statements, forward guidance, verified page reads (obs_fact)) and every row carries provenance (table, source document + page or store row, known_at). Route: any single number the answer needs (one financial line, ratio, margin, KPI, holding category or share count) -> pilot3_fact FIRST: one call returns the preferred figure with unit, period, basis, source document + page, known_at and, when the store derives it, the formula with its input rows; any forward-looking target (revenue growth, EBITDA margin, order-intake target, NIM, credit cost, AUM growth, capex, cost of production/tonne, interest-cost cut; "what guidance/outlook/target/corridor did they give", "did the guidance change between calls") -> pilot3_guidance FIRST (one row per target with period, low/high, unit, direction and the row it revised); a THEME spread over several calls or documents (Pen-G, a China plant, launches, USFDA inspections, price erosion, the specialty pipeline) -> pilot3_topic FIRST: one call returns the statements verbatim from every call plus the related guidance, KPI, page-cell and event rows, grouped by document date, with the count of what the limit cut; company-stated KPI (order book, AUM, EBITDA/tonne, NIM, shipments) -> pilot3_kpi; reported or derived financial line (revenue, PAT, net debt, borrowings, capex, EPS; FY26, H1FY26, Q2FY26; standalone/consolidated) -> pilot3_fin; margin, ROE, ROCE, growth, days, PE, PB, EV/EBITDA, market cap -> pilot3_ratio; promoter/FPI/MF/insurance/government (GoI) holding or a four-quarter shareholding path -> pilot3_holding(symbol, as_of, category=..., quarters=5: the baseline plus four quarters; an intra-quarter filing takes a slot) -- FPI sums use fpi_total, never its components added -- every filed shp_category row comes back with pct and pct_basis; share count on a date -> pilot3_holding(symbol, as_of).share_capital; what management said in a call (margins, capex, outlook, other commentary) -> pilot3_statements (falls back to the call page text when no statement carries the topic); all extracted page/call observations (numbers, statements, guidance in obs_fact) -> pilot3_obs; price reaction to a filing, gaps, RSI, moving averages, volume spikes, range position -> pilot3_tech; list documents -> pilot3_docs; anything else in the text -> pilot3_search; arbitrary table query -> pilot3_sql (tables: company, kpi_series, fin_annual_line, fin_quarter_xbrl, fin_quarter_printed, ratio_panel, valuation_daily, shp_category, shp_holder, shp_pledge, share_capital, dividend_event, price_delivery, bulk_block_deal, insider_trade, index_price, transcript_statement, guidance, obs_fact, doc, doc_page; view fin_quarter_current: the one preferred financial line per symbol, fiscal_period, basis and line_item now, and the quarter tables' preferred_from / preferred_to columns elect the same figure at any past day -- read them or pilot3_fin, never a hand sum over both tables). The structured tools (pilot3_fact, pilot3_kpi, pilot3_fin, pilot3_statements, pilot3_guidance) now include verified page reads (obs_fact) ahead of unverified rows. Pass as_of (YYYY-MM-DD) for any question dated in the past: rows known after it are dropped. A company the database does not hold returns {"found": false} (or error code not_pilot3): only then use the raw tools below or say NOT IN DATA. A {"found": false} answer for a company it does hold lists what is available; read that list and retry. pilot3_fin defaults to the consolidated statement and labels the basis on every row; standalone is an explicit argument. pilot3_sql cuts text cells at max_chars (default 400): pass max_chars=8000 for long page text or a full quote. Do not open raw PDFs or the large databases when a pilot3 tool answers.
for a single number, call pilot3_fact first: one call returns the preferred figure with its unit, period, basis, source document + page, known_at and, when the store derives it, the formula with its input rows.

WHEN A LOOKUP FINDS NO ROW it returns `nearest` (T-239): up to three page hits (kind "page", doc_key, page, doc_type, snippet, note "not a stored row: read the page") and up to three stored statements for the same words, as_of-cut. Read those pages before answering "not disclosed": the words differ, the fact often does not. pilot3_search / topic / statements / obs also expand the question's words through a small committed thesaurus (capital outlay~project cost, MDO~contract mining, licence~lease, land monetisation~sale of land, capex~capital expenditure ...); an expansion is OR-ed, never required, and `expansions_matched` names the ones that hit. Every pilot3_ratio row names its definition, numerator, denominator and input rows (value, period, filing); P/B and book value per share are computed on the latest balance sheet known at as_of and `inputs.book_value_from` names it; ROE, ROCE and ROEV are separate series and never share a label.

ROUTE BY QUESTION SHAPE FIRST (other companies, or after pilot3 says not found) — one call each, before any sql():
- delivery / delivered quantity on a date (NSE+BSE) -> delivery(symbol, dates)
- high / low / YTD extreme -> price_extreme(symbol, start, end, kind)
- promoter holding, share count -> holding(symbol, as_of)
- "what documents / latest deck / latest transcript" -> docs(symbol, doc_type, date_from, date_to)
- "page N of the <date> presentation" -> doc_page(symbol, date, page)
- "what did they say about X in the <date> transcript/deck/AR" -> doc_find(symbol, terms, doc_type, date)
- "what has the company said or done about X across calls" (a theme, a product, inspections) -> pilot3_topic(symbol, topic, as_of)
- financial numbers, segments, guidance -> facts(symbol, kind, period); OHLCV range -> price(...)
Symbols, BSE codes, ISINs and names all resolve inside each tool. A {"found": false} answer lists what was checked and the nearest documents: follow its hint, then say NOT IN DATA; do not hand-write SQL over the same tables. Filing dates can be the evening of, or a day after, the date a user names. Exact share counts come from filings; XBRL paid-up capital / face value is rounded.

READ A TEXT REPLY AS A PAGE, NEVER AS THE WHOLE STORE (T-197). pilot3_topic, pilot3_statements, pilot3_search, pilot3_semantic, pilot3_cells and pilot3_docs return a `coverage` block: searched, not_searched, matched_total, shown, cut, offset, documents (up to max(limit*3,10) by default; documents=all lists every matching document, documents_not_listed counts the rest), hidden_after_as_of, outside_date_filter. (a) A list question is answered only after paging through every item the reply counted: while coverage.cut is not 0, call the same tool again with offset = coverage.offset + coverage.shown and read the documents it lists. (b) "not disclosed" needs coverage.not_searched empty or each source it names actually read. (c) A headline figure is checked against its table page: read_next names the quoted page and its neighbours. (d) Never narrow by date before the period asked: coverage.outside_date_filter lists the matches a date_from/date_to excluded, with their dates. (e) Prefer the company's printed figure and say when the store's preferred figure is derived. pilot3_topic and pilot3_statements also serve page-text matches (match: tag | text) from decks, annual reports, results and filings, so a theme the tagger missed is still there.

Use catalog() when you need the map: one line per database by default, with db= for that database's tables and query= for a word search across them (db='pilot3' lists the pilot3 store). schema(table, db) gives one table's columns, types, row count, indexes and sample keys — use it instead of PRAGMA/sqlite_master probes. For a specific company go straight to the data tools; resolve is optional because price/facts resolve the symbol themselves. resolve(query, as_of=None) turns a symbol, company name or ISIN into the canonical identity (ISIN history included). price(symbol, start, end=None, adjusted=False) returns OHLCV, delivery quantity/percent and traded value; close is raw unless adjusted=True. facts(symbol, kind=None, period=None, include_model_read=False) returns filed XBRL results first; the annual-report, deck and call extractions are model-read by AI and unverified, withheld unless include_model_read=true or kind is ar/deck/concall, and every row says extraction=filed_xbrl|model_read; kind accepts segments, financials, kpis, guidance, results, deck, concall, ar, or free text; period accepts FY25, Q4FY26 or a date. search_docs(query, symbol=None, doc_types=None, date_from=None, date_to=None, top_k=10, as_of=None, include_model_read=False) returns text passages (as_of drops documents published after that date, and undated ones); its annual-report model-read quotes are withheld unless include_model_read=true; sql(query, db) is a bounded read-only escape hatch.

Examples: price("PPL", "2026-03-30"); facts("PPL", kind="segments", period="FY25"); facts("PPL") for a broad fundamentals answer. Provenance names the database, table and snapshot; quarantine keys are applied to annual-report facts and demo tables are never presented as data."""

if _NO_PILOT3_SQL:
    INSTRUCTIONS = INSTRUCTIONS.replace("check coverage with pilot3_sql ('SELECT COUNT(*) FROM company') ", "")
    INSTRUCTIONS = re.sub(r"arbitrary table query -> pilot3_sql \(tables: [^)]*\)", "there is no raw SQL tool in this run: use the typed tools above", INSTRUCTIONS)
    INSTRUCTIONS = INSTRUCTIONS.replace("pilot3_sql cuts text cells", "text cells are cut").replace("pilot3_sql", "the typed tools")

server = MCPServer(name="reality-data", version="0.1.0", instructions=INSTRUCTIONS)

_SEARCH_MODULE = None
_SEARCH_ERROR: str | None = None
_SEARCH_LOADED = False


def _safe(call) -> dict[str, Any]:
    try:
        return call()
    except core.DataError as exc:
        return {"ok": False, "error": exc.as_dict()}
    except NotImplementedError as exc:
        return {"ok": False, "error": {"code": "not_implemented", "message": str(exc)}}
    except Exception as exc:  # never turn a data error into an MCP protocol failure
        return {"ok": False, "error": {"code": "internal_error", "message": f"{type(exc).__name__}: {exc}"}}


# 2026-12-24: the client may send several calls at once and each runs on its own thread, but a store has one shared
# SQLite connection. Together they failed (9 of 11 first calls) or hung for 60 s, so calls that use it queue here.
_ONE_CALL = threading.RLock()


def _safe_one(call) -> dict[str, Any]:
    with _ONE_CALL:
        return _safe(call)


def _load_search() -> Any:
    global _SEARCH_MODULE, _SEARCH_ERROR, _SEARCH_LOADED
    if _SEARCH_LOADED:
        return _SEARCH_MODULE
    _SEARCH_LOADED = True
    try:
        import search_docs as mod  # type: ignore
        _SEARCH_MODULE = mod
    except Exception as exc:  # module not merged yet, or import failure
        _SEARCH_MODULE = None
        _SEARCH_ERROR = f"{type(exc).__name__}: {exc}"
    return _SEARCH_MODULE


def _warm_search() -> None:
    # 2026-10-28: every dsh worker starts its own server, and warming the vector index costs ~1 GB each, which
    # capped parallel workers at 3-4 on 16 GB. Inside a worker (or with REALITY_DATA_NO_WARM=1) the index loads
    # lazily on the first search instead.
    # 2026-10-29: the worker check did not hold (every server sat at 1.2 GB private), so preloading is now
    # opt-in everywhere: set REALITY_DATA_WARM_SEARCH=1 to warm at start.
    if os.environ.get("REALITY_DATA_WARM_SEARCH") != "1":
        return

    def run() -> None:
        mod = _load_search()
        if mod is None:
            return
        try:
            warm = getattr(mod, "warm", None)
            if callable(warm):
                warm()
        except Exception:
            pass
    threading.Thread(target=run, name="reality-data-search-warm", daemon=True).start()


@server.tool(
    name="catalog",
    description=(
        "The data map, compact by default: one line per database (key, kind, table "
        "count, description) plus the vector indexes. Narrow it with db='<key>' "
        "(that database's tables: description, key columns, row count, coverage) or "
        "query='<word>' (tables matching the word anywhere). schema(table, db) is the "
        "per-table tool. store=<name|path> reads one registered pilot3 store; without it, "
        "db='pilot3' lists the registered stores. refresh=true re-introspects the live files (slower)."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def catalog(refresh: bool = False, db: str | None = None,
            query: str | None = None, store: str | None = None) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        import lookups_pilot3 as p3
        key = db
        if store:
            p3.select_store(store)
            key = db or "pilot3"
        elif str(db or "").strip().lower() in ("pilot3", "pilot", "p3") and p3.routing_enabled():
            return p3.store_listing("catalog(db='pilot3') spans several registered stores; pass store= for one "
                                    "store's path and live row counts")
        else:
            p3.reset_store()
        return catalog_mod.catalog_view(db=key, query=query, refresh=refresh)
    return _safe(run)


@server.tool(
    name="schema",
    description=(
        "One table's shape in one call: columns with types, row count, indexes, date "
        "coverage and up to three sample rows of its key columns. Resolved from the "
        "catalog cache, so it is fast and needs no warm search index; a miss returns "
        "the nearest table names. store=<name|path> reads one registered pilot3 store "
        "(db defaults to pilot3). Use it instead of PRAGMA/sqlite_master probes."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def schema(table: str, db: str | None = None, store: str | None = None) -> dict[str, Any]:
    def run() -> dict[str, Any]:
        import lookups_pilot3 as p3
        key = db
        if store:
            p3.select_store(store)
            key = db or "pilot3"
        else:
            p3.reset_store()
        out = catalog_mod.get_schema(table, db=key)
        if not store and str(key or "").strip().lower() in ("pilot3", "pilot", "p3") and p3.routing_enabled():
            out["stores"] = [{"name": row["name"], "path": str(row["path"])} for row in p3.stores()]
            out["hint"] = ("the schema is the same across a build family; pass store= to read the row counts and "
                           "samples of a specific registered store")
        return out
    return _safe(run)


@server.tool(
    name="resolve",
    description=(
        "Resolve a symbol, company name or ISIN to the canonical company identity. "
        "Pass as_of (YYYY-MM-DD) for a ticker, company name, BSE code or ISIN with one dated owner. "
        "Without a date this lists discovery candidates and history."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def resolve(query: str, as_of: str | None = None) -> dict[str, Any]:
    return _safe(lambda: core.resolve(query, as_of))


@server.tool(
    name="price",
    description=(
        "Daily OHLCV, delivery quantity/percent, traded value (INR and crore) and "
        "split/dividend adjustment factors for one date range. end defaults to start "
        "(single day). Raw and adjusted closes are both returned; adjusted=True selects "
        "adj_close for the summary. NSE first, BSE fallback."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def price(symbol: str, start: str, end: str | None = None, adjusted: bool = False) -> dict[str, Any]:
    return _safe(lambda: core.price(symbol, start, end=end, adjusted=adjusted))


@server.tool(
    name="facts",
    description=(
        "Structured fundamentals, segments and KPIs for a company: filed XBRL "
        "results first; annual-report, deck and call extractions are model-read by "
        "AI and unverified, so they are withheld unless include_model_read=true or "
        "kind is ar/deck/concall, and every row is labelled extraction=filed_xbrl "
        "or model_read. model_read_withheld counts the rows a default call left out. "
        "kind: segments | financials | "
        "kpis | guidance | results | deck | concall | ar | free text. period: FY25, "
        "Q4FY26, 2025-03-31, or omitted. as_of (YYYY-MM-DD) keeps only facts whose own "
        "filing timestamp is on or before that day. Each fact carries source, doc id, page, "
        "period, basis, quote and URL/local path where available."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def facts(symbol: str, kind: str | None = None, period: str | None = None,
          limit: int = 80, as_of: str | None = None,
          include_model_read: bool = False) -> dict[str, Any]:
    return _safe(lambda: core.facts(symbol, kind=kind, period=period, limit=limit, as_of=as_of,
                                    include_model_read=include_model_read))


# --- lookups: market ---
import lookups_market  # noqa: E402  (kept inside this block so the diff stays one hunk)


@server.tool(
    name="delivery",
    description=(
        "Deliverable quantity and delivery % per exchange for one or more dates, in "
        "one call. NSE + BSE rows, the sum, traded volume and delivery % per exchange, "
        "plus a total. Always the raw (unadjusted) px_nse/px_bse tables. A date with no "
        "row returns status 'no_trading' when the market was shut (no px_nse rows at "
        "all) or 'missing_for_symbol' naming the exchanges missing. dates is a list "
        '(["2026-04-13","2026-04-14"]) or one date; with end it becomes a span.'
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def delivery(symbol: str, dates: list[str] | str, end: str | None = None) -> dict[str, Any]:
    return _safe(lambda: lookups_market.delivery(symbol, dates, end=end))


@server.tool(
    name="price_extreme",
    description=(
        "Highest high and/or lowest low (with date and exchange) across NSE and BSE "
        "for one window, and which exchange holds the overall extreme. Default window "
        "is calendar YTD of the snapshot's last date; the answer states that snapshot "
        "end date (data freshness). kind: high | low | both. adjusted=True reads the "
        "split/dividend-adjusted tables."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def price_extreme(symbol: str, start: str | None = None, end: str | None = None,
                  kind: str = "high", adjusted: bool = False) -> dict[str, Any]:
    return _safe(lambda: lookups_market.price_extreme(symbol, start=start, end=end,
                                                      kind=kind, adjusted=adjusted))


@server.tool(
    name="holding",
    description=(
        "Promoter and public percentages for the latest quarter broadcast by as_of (default today). "
        "Share counts come separately from annual reports or rounded results paid-up capital divided by "
        "face value. Check best_share_count_source.known_at and notes for the filing date. "
        "A later share issue may not be reflected. A blocked count has no replacement."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def holding(symbol: str, as_of: str | None = None) -> dict[str, Any]:
    return _safe(lambda: lookups_market.holding(symbol, as_of=as_of))
# --- end lookups: market ---


@server.tool(
    name="search_docs",
    description=(
        "Hybrid vector + FTS search over concalls, presentations, annual reports, "
        "announcements, RBI, government/budget/PIB documents. Filters: symbol, doc_types, "
        "date_from, date_to, as_of (point-in-time; rows dated later are dropped and "
        "counted in hidden_after_as_of). Each hit carries text, doc_id, doc_type, symbol, "
        "isin, date, page, url, score and source (fts, local_dense, seed_dense or "
        "paid_dense; '+' when fused). Degrades to FTS when no dense path is available "
        "(reported by the search module's warm/status). Annual-report model-read quotes "
        "are withheld unless include_model_read=true, then labelled extraction=model_read. "
        "Results are quarantine-filtered."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def search_docs(query: str, symbol: str | None = None, doc_types: list[str] | None = None,
                date_from: str | None = None, date_to: str | None = None,
                top_k: int = 10, as_of: str | None = None,
                include_model_read: bool = False) -> dict[str, Any]:
    def call() -> dict[str, Any]:
        mod = _load_search()
        if mod is None:
            raise NotImplementedError(
                "search_docs.py is not present in this checkout yet "
                f"({_SEARCH_ERROR or 'module missing'}); resolve/price/facts/catalog/sql still work"
            )
        fn = getattr(mod, "search_docs", None)
        if not callable(fn):
            raise NotImplementedError("search_docs.py does not expose search_docs(...)")
        try:
            top = max(1, min(int(top_k), 50))
        except (TypeError, ValueError):
            raise core.DataError("bad_limit", "top_k must be an integer between 1 and 50")
        # "PPL segment revenue" should resolve to Prakash Pipes, not PPLPHARMA:
        # an explicit uppercase ticker token in the query is a strong scope hint.
        inferred = None
        if not symbol:
            try:
                identity_day = (mod._date_bound(as_of or date_to, end=True)
                                or mod._date_bound(date_from, end=False))
            except ValueError as exc:
                raise core.DataError("bad_request", str(exc))
            for token in re.findall(r"\b[A-Z][A-Z0-9&.-]{1,14}\b", query)[:4]:
                try:
                    hit = core.resolve_one(token, identity_day)
                except (core.DataError, IndexError):
                    continue
                if hit.get("match_type") in ("symbol", "isin") and hit.get("score", 0) >= 95:
                    inferred = hit.get("nse_symbol") or hit.get("bse_symbol") or hit.get("isin")
                    break
        hidden = 0
        results_as_of = as_of
        try:
            results: Any = fn(query, symbol=symbol or inferred, doc_types=doc_types, date_from=date_from,
                         date_to=date_to, top_k=top, as_of=as_of,
                         include_model_read=include_model_read)
        except ValueError as exc:
            raise core.DataError("bad_request", str(exc))
        if isinstance(results, dict):
            hidden = int(results.get("hidden_after_as_of") or 0)
            results_as_of = results.get("as_of", as_of)
            results = results.get("results", [])
        results = list(results or [])
        qids = core.quarantined_doc_ids()
        if qids:
            filtered = []
            for hit in results:
                try:
                    doc_id = int((hit or {}).get("doc_id") or 0)
                except (TypeError, ValueError):
                    filtered.append(hit)
                    continue
                if doc_id not in qids:
                    filtered.append(hit)
            results = filtered
        payload = {
            "query": query,
            "symbol_scope": symbol or inferred,
            "count": len(results),
            "results": results,
            "provenance": {
                "module": "search_docs.py",
                "vector_index": "search_docs.py-managed; see its warm()/status() for the active index",
                "read_only": True,
                "quarantine_doc_ids_excluded": len(qids),
            },
        }
        if as_of is not None:
            payload["as_of"] = results_as_of
            payload["hidden_after_as_of"] = hidden
        return payload
    return _safe(call)


@server.tool(
    name="sql",
    description=(
        "Read-only escape hatch for arbitrary SELECT/WITH queries. db: truth (DuckDB "
        "snapshot), equity_intelligence, ar_facts, deck_figures, concall_facts, "
        "results_xbrl, bse_announcements, pilot3. Single statement only, row-limited (default "
        "200, max 1000), 5 s timeout. Write/DDL keywords are rejected."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def sql(query: str, db: str = "truth", limit: int = 200,
        timeout_seconds: float = 5.0) -> dict[str, Any]:
    return _safe(lambda: core.sql(query, db=db, limit=limit, timeout_seconds=timeout_seconds))


# --- lookups: universe ---
import universe as _universe  # noqa: E402  (co-located module, same import style)


@server.tool(
    name="universe",
    description=(
        "Point-in-time theme members: companies in a theme (gold_jewellery_finance, "
        "omc_refining, housing_finance, dairy, data_centres, defence, "
        "specialty_chemicals, textiles_exporters, ...) on a date, sorted by weight, "
        "each with method, since, evidence_id and pivot. stale_days is the age of the "
        "last build; an unknown theme returns the closest themes."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def universe(theme: str, as_of: str | None = None, min_weight: float = 0.01) -> dict[str, Any]:
    return _safe_one(lambda: _universe.universe(theme, as_of=as_of, min_weight=min_weight))
# --- end lookups: universe ---


# --- lookups: docs ---
import lookups_docs as _lookups_docs  # noqa: E402  (co-located module, same import style)


@server.tool(
    name="docs",
    description=(
        "List one company's documents across every store, newest first: decks, concall "
        "transcripts, annual reports and announcements. Each entry carries the filing date, "
        "title, page count, the store keys (sha256 / doc_id / NEWSID) and has_text / "
        "has_facts per store. Filters: doc_type (deck|transcript|ar|announcement), "
        "date_from, date_to, as_of (never list a document first known after that day). "
        "Answers 'what is the latest X'."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def docs(symbol: str, doc_type: str | None = None, date_from: str | None = None,
         date_to: str | None = None, limit: int = 20,
         as_of: str | None = None) -> dict[str, Any]:
    return _safe(lambda: _lookups_docs.docs(symbol, doc_type=doc_type, date_from=date_from,
                                            date_to=date_to, limit=limit, as_of=as_of))


@server.tool(
    name="doc_page",
    description=(
        "Pick the document of the requested type nearest a date (±3 days, says which and why) "
        "and return one page's full text plus the facts extracted on that page and the page "
        "count ('page 21 of 79'). Text comes from the stored chunks, the local PDF (PyMuPDF) "
        "or a Drive fetch by sha256 (fetched=true when downloaded); for decks whose PDF is "
        "gone it falls back to the stored page extraction. as_of (YYYY-MM-DD) refuses a "
        "document first known after that day."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def doc_page(symbol: str, date: str, page: int, doc_type: str | None = None,
             as_of: str | None = None) -> dict[str, Any]:
    return _safe(lambda: _lookups_docs.doc_page(symbol, date, page, doc_type=doc_type,
                                                as_of=as_of))


@server.tool(
    name="doc_find",
    description=(
        "Lexical search (LIKE over bounded per-document rows, plus deck PDF text) inside one "
        "company's documents, optionally restricted to one doc_type and one filing date "
        "(±3 days). Returns passages with doc type, date, page (when the page is in the text) "
        "and the exact quote. This is the 'what did they say about X in the Y transcript' tool. "
        "as_of (YYYY-MM-DD) is pushed into every store's SQL; later passages never come back."
    ),
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False),
)
def doc_find(symbol: str, terms: str, doc_type: str | None = None, date: str | None = None,
             top_k: int = 8, as_of: str | None = None) -> dict[str, Any]:
    return _safe(lambda: _lookups_docs.doc_find(symbol, terms, doc_type=doc_type, date=date,
                                                top_k=top_k, as_of=as_of))
# --- end lookups: docs ---


# --- lookups: pilot3 (every company the pilot database's company table holds) ---
import lookups_pilot3 as _p3  # noqa: E402
import lookups_ratings as _ratings  # noqa: E402
import lookups_tech as _tech  # noqa: E402

_RO = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)


@server.tool(
    name="pilot3_fact",
    description=(
        "ONE answer-ready number for a company, metric, period and basis -- call this FIRST for any single number "
        "instead of reading tables: the preferred figure with value, unit and its scale word (and value_inr + "
        "value_cr in crores for INR money figures), period, basis, as_of_used, source {table, doc_key, page, quote}, "
        "known_at, and computed {formula, inputs} when the store derives the figure (inputs carry their own value, "
        "unit, value_inr/value_cr when money, period and source). It routes by metric: a "
        "financial line (revenue, PAT, net debt, borrowings, capex, EPS) -> the preferred-figure election; a ratio / "
        "margin / growth / valuation (EBITDA margin, ROE, ROCE, PE, PB, EV/EBITDA, market cap) -> the ratio path, "
        "the company's own stated figure first and our derived formula beside it; a company-stated KPI (order book, "
        "AUM, EBITDA per tonne, NIM, shipments) -> the KPI series; a holding category (promoter, FPI, MF, "
        "government/GoI) -> the shareholding filing in force on as_of; a share count -> share_capital. Returns up to "
        "three alternatives from another table or filing and why_this_one. A metric word resolves through one alias "
        "map ('profit after tax' -> pat, 'installed capacity' -> capacity.total, 'capital expenditure' -> capex, "
        "'return on equity' -> roe, 'earnings per share' -> eps, 'assets under management' -> aum) "
        "and a printed point-in-time period "
        "('As on 30th Sept, 2026') matches the row that prints that date. A transcript number a filed results / "
        "press-release figure contradicts by more than 20% is served filed-first, with the call remark as an "
        "alternative carrying `conflict: true`. The company's own figure is served before another scope's: an "
        "industry / country / peer / customer row is never the answer -- it comes back in `alternatives` labelled "
        "`scope: '<scope> figure'` -- and among the company's rows one of the asked period kind, the measure's own "
        "unit family (an AUM amount, not its growth %) and no segment/division scope is preferred. A row whose own "
        "quote prints a different figure than its stored value (a scale / extraction defect such as 75.97 crore "
        "against 'INR 7,597') is never the answer: it comes back in `alternatives` carrying `scale_mismatch: true`. "
        "as_of drops every "
        "row known after that "
        "day. Nothing matching returns found=false with the tables and names searched, up to three nearest rows and "
        "the `nearest` pages/statements to read (T-239), so a miss is not read as not held."
    ),
    annotations=_RO,
)
def pilot3_fact(symbol: str, metric: str, period: str | None = None, basis: str | None = None,
                as_of: str | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _p3.fact(symbol, metric, period=period, basis=basis, as_of=as_of))


@server.tool(
    name="pilot3_kpi",
    description=(
        "Company-stated KPI series for every company the pilot database holds, from decks, results, press "
        "releases, transcripts and annual reports: order book, order intake, AUM, GNPA, EBITDA per tonne, shipments, "
        "net debt/EBITDA ... kpi = metric name (a word is enough; a miss lists the metrics held). The words "
        "investors use resolve too: NIM / net interest margin -> nim_pct, credit cost / losses and provisions to "
        "assets -> credit_cost_bps, cost of funds / cost of borrowings -> cost_of_funds_pct. period: Q2FY26, "
        "FY26, H1FY26 or a date. dimension (segment/product; total first), basis, as_of. Each row: value, "
        "unit (plus value_inr and value_cr in crores for INR money figures), period, quote, provenance (document, "
        "page, known_at). A row whose own quote prints a different money figure than its stored value (a scale / "
        "extraction defect) is served later and labelled `scale_mismatch: true`, never elected first. A row whose "
        "independent check failed is NEVER served (include_quarantined=true is the "
        "only way to return it); when no clean row matches, `held_quarantined` says the quarantined rows are held, "
        "with the include_quarantined=true hint. Every row carries check_status = verified or unverified (unverified "
        "rows add check_note, the soft checks that did not pin them): prefer verified rows and say 'unverified' when "
        "quoting an unverified one."
    ),
    annotations=_RO,
)
def pilot3_kpi(symbol: str, kpi: str, period: str | None = None, as_of: str | None = None,
               dimension: str | None = None, basis: str | None = None, limit: int = 10,
               include_quarantined: bool = False) -> dict[str, Any]:
    return _safe_one(lambda: _p3.kpi(symbol, kpi, period=period, as_of=as_of, dimension=dimension, basis=basis,
                                 limit=limit, include_quarantined=include_quarantined))


@server.tool(
    name="pilot3_cells",
    description=(
        "Figures read from table and chart pages (decks, results, annual reports) by the page reader; use when "
        "pilot3_fact / fin / kpi do not hold the line. terms match all words against the row label, column header "
        "and table title; period narrows to that fiscal period; as_of drops cells whose document was not known by "
        "then. Each cell: value_text, unit_text, row_label, col_header, table_title, status, document title, "
        "doc_type, page, known_at, provenance. status unverified means the position check could not confirm it - "
        "say so in the answer; status quarantined is never served. coverage says how much matched, how much is "
        "shown and the next offset; documents=all lists every matching document there (default max(limit*3,10)); "
        "read_next names the quoted page and its neighbours."
    ),
    annotations=_RO,
)
def pilot3_cells(symbol: str, terms: str, period: str | None = None, as_of: str | None = None,
                 include_unverified: bool = True, limit: int = 20, offset: int = 0,
                 documents: str | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _p3.cells(symbol, terms, period=period, as_of=as_of,
                                   include_unverified=include_unverified, limit=limit, offset=offset,
                                   documents=documents))


@server.tool(
    name="pilot3_fin",
    description=(
        "Reported / derived / company-stated financial lines for every company the pilot database holds: annual "
        "(FY26, H1FY26) from XBRL results and annual reports, quarterly (Q2FY26) from XBRL. One preferred figure per "
        "measure, period and basis (the newest filing's restatement wins; the alternatives are listed), the same "
        "election held by the fin_quarter_current view and the preferred_from / preferred_to columns. measure e.g. "
        "revenue_from_operations, pat, ebitda, net_debt, total_borrowings, eps_basic, capex_payments, "
        "cash_flow_from_operations (a miss lists the lines held). basis = standalone | consolidated; when omitted it "
        "defaults to consolidated (the group statement) and every row states its basis; definition = xbrl_reported | "
        "xbrl_derived | company_stated | reported (annual only). Rows carry value, unit, scale (value_inr and "
        "value_cr in crores for rupee lines), definition and provenance."
    ),
    annotations=_RO,
)
def pilot3_fin(symbol: str, measure: str, period: str | None = None, basis: str | None = None,
               definition: str | None = None, as_of: str | None = None, limit: int = 12) -> dict[str, Any]:
    return _safe_one(lambda: _p3.fin(symbol, measure, period=period, basis=basis, definition=definition,
                                 as_of=as_of, limit=limit))


@server.tool(
    name="pilot3_ratio",
    description=(
        "Derived ratios with their formula: ebitda_margin_pct, pat_margin_pct, roe, roa, roce, debt_to_equity, "
        "interest_coverage, revenue_growth_yoy_pct, book_value_per_share, dividend_payout_pct, receivable/"
        "inventory/payable days, opex_to_net_total_income_pct (a lender's operating cost over net total income, "
        "annual and with the input rows) ... per quarter or fiscal year (ratio_panel); and PE, PB, EV/EBITDA, "
        "market cap, dividend yield on a date (valuation_daily: give period or as_of as YYYY-MM-DD). Every row "
        "names its definition_text, numerator, denominator and inputs (each input's value, period and filing "
        "document); P/B and book value per share are recomputed on the latest net-worth balance sheet known at "
        "as_of (book_value_from names it, stored_value keeps an earlier-book P/B), so ROE, ROCE and ROEV never "
        "share a series label. Provenance names the formula and its input rows."
    ),
    annotations=_RO,
)
def pilot3_ratio(symbol: str, ratio: str, period: str | None = None, as_of: str | None = None,
                 basis: str | None = None, limit: int = 8) -> dict[str, Any]:
    return _safe_one(lambda: _p3.ratio(symbol, ratio, period=period, as_of=as_of, basis=basis, limit=limit))


@server.tool(
    name="pilot3_holding",
    description=(
        "Shareholding pattern in force on as_of (the latest quarter whose XBRL filing was out by then): EVERY "
        "filed category row -- promoter, public, mutual_funds, fpi_total, insurance, banks, foreign, "
        "central_government_or_president_of_india (GoI) ... -- category total rows first (promoter, public, etc.), "
        "with pct and the pct_basis its percentage is "
        "printed on, one row per category and quarter (the XBRL parse before the shp_index copy); plus shares "
        "outstanding / paid-up capital / face value from the filing dated share_capital.known_at. "
        "A later share issue may not be reflected. category filters by the words investors use: "
        "government / GoI / DIPAM -> central_government_or_president_of_india, FPI / FII -> fpi_total and its "
        "lines, MF / mutual fund, promoter, public, retail, DII (a no-match reply lists categories_held). "
        "quarters=N (default 1, max 12) returns the last N quarters so a 'last four quarters' trend is one call; "
        "quarter_end pins one. all_categories is kept for older briefs (every filed category is returned anyway). "
        "holders = the quarter's named shareholders (top 12 by shares, each labelled with part_of pointing to its "
        "shp_category total and parent category -- never sum holders as a category figure; the persons-in-concert "
        "disclosures are skipped, all_holders=true lists every named holder including them with pac_name). promoter_pledge = the "
        "filing's own pledge / non-disposal / other-encumbrance flags with the pledged shares and its printed "
        "percentage of the promoter holding ('what share of promoter holding is pledged'); nil=true means the filing states NO pledge (0 shares, 0%): answer 'nil, per the filing', never 'not found'; previous_quarter and changed answer 'has it changed'. pct_basis = the share "
        "count the printed percentages are on (a depository-receipt issuer's excludes the shares under DR "
        "custody). quarters_held and categories_held say what the table covers for the company."
    ),
    annotations=_RO,
)
def pilot3_holding(symbol: str, as_of: str, quarter_end: str | None = None,
                   all_categories: bool = False, all_holders: bool = False,
                   category: str | None = None, quarters: int = 1) -> dict[str, Any]:
    return _safe_one(lambda: _p3.holding(symbol, as_of, quarter_end=quarter_end, all_categories=all_categories,
                                     all_holders=all_holders, category=category, quarters=quarters))


@server.tool(
    name="pilot3_statements",
    description=(
        "Management statements from concall transcripts as exact quotes with speaker, role and call date. "
        "topic = tag (margin, guidance, capex, order, demand, debt ...) that ranks the tagged statements first, "
        "terms = words that must all appear, date_from/date_to on the call date, role = ceo | cfo | md | mgmt, "
        "as_of. For a question about one call ('In the 2026-05-27 call, what did management say about X?'), pass "
        "that call's date as date_from and date_to (both YYYY-MM-DD): only that call's statements are then served "
        "(matched by the call date printed in the transcript or the document's filing date within 3 days, and the "
        "call's obs_fact statements and page hits are fetched for those same documents), best "
        "match first, up to three sentences of one answer turn when they answer different ask words (an answer turn "
        "is usually a paragraph: the served row is the sentence that answers the ask, and the named-call window is "
        "25 rows), and the window is 25 statements instead of 10. Inside that call "
        "the sentence carrying EVERY ask word (topic, terms or rank_terms, light-stemmed and read per sentence, not "
        "per answer turn) ranks first, and a paraphrased ask is still reached: the ask's measure words (invest / "
        "spend / capital expenditure for capex, volume / offtake for demand, EBITDA for margin, deal / contract, "
        "convert / conclude, customer / clientele) and a figure with a "
        "period stand in for words the sentence never prints, the rarest ask word weighs most (2.5 when the reply "
        "prints it once -- 'Bokaro' -- 1.5 when at most a fifth of the rows do, else 1.0, so one rare word outranks "
        "several common ones), and the fix-6 proximity order breaks a tie. A prepared-remarks turn is a paragraph, "
        "so the row served for it is the sentence that answers the ask, not the turn's first sentence, and a "
        "prepared turn is admitted past the turn window. Each row "
        "carries `call_date` (the printed call date on a transcript row, the filing date on an obs/page row) and, "
        "where they differ, `filed` and `call_date_printed`, so a model quotes the right date. period "
        "(Q4FY26 / FY26) and rank_terms (the question's own words) put the statements of that period, carrying "
        "those words, first; the newest call breaks a tie. latest=true keeps only the newest call. "
        "topic_matched=false says no statement carries that tag; the call page text is then searched "
        "(bm25, newest call first) and fallback='doc_page_bm25' marks those rows. The tagged statements are joined by "
        "the same page-text matcher pilot3_search uses, over EVERY held document type (match: tag | text); coverage "
        "says what was searched, what is shown and the next offset, outside_date_filter lists matches a date window "
        "excluded, documents=all lists every matching document in coverage (default max(limit*3,10)), read_next "
        "names the page beside each quote."
    ),
    annotations=_RO,
)
def pilot3_statements(symbol: str, topic: str | None = None, terms: str | None = None,
                      date_from: str | None = None, date_to: str | None = None, as_of: str | None = None,
                      limit: int | None = None, role: str | None = None, period: str | None = None,
                      rank_terms: str | None = None, latest: bool = False, offset: int = 0,
                      documents: str | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _p3.statements(symbol, topic=topic, terms=terms, date_from=date_from, date_to=date_to,
                                        as_of=as_of, limit=limit, role=role, period=period,
                                        rank_terms=rank_terms, latest=latest, offset=offset,
                                        documents=documents))


@server.tool(
    name="pilot3_guidance",
    description=(
        "Forward guidance for every company the pilot database holds: the current target of each metric and target "
        "period management gave, from transcripts, decks, results and press releases (rule-extracted, exact "
        "quote). metric: revenue_growth, ebitda_margin, order_intake, nim, credit_cost, aum_growth, capex, "
        "cost_of_production, interest_cost, ebitda_per_tonne, new_loans, new_customers, opex_to_nti, other (a word "
        "is enough; a miss lists the metrics held). period: FY27, Q2FY27, H1FY26, or a horizon (medium_term, "
        "long_term). By default an older row of the same metric+period that a later document replaced is dropped "
        "(the kept row carries superseded_rows = how many) and history=true returns every row as stored, ordered "
        "latest first. Each row carries is_latest (bool) and superseded_by (row_id/said_on/known_at of the newest "
        "later row for the same metric, target period and entity, or null when latest): "
        "target period, low/high, unit (pct, bps, mn, inr_cr, usd_per_tonne ... plus low_inr/low_cr/high_inr/high_cr "
        "for INR money targets), direction (up/down/flat), "
        "said_on, speaker, quote, and revision_of + previous (the earlier row of the same metric+period and its "
        "values), so 'did the guidance change between the two calls' answers from one call. Newest first; as_of "
        "drops rows known after that day (a row the day could not see never supersedes one it could). A row whose "
        "independent check failed is quarantined and hidden (include_quarantined=true returns it); a target the check "
        "quarantined is still held and is reported under `held_quarantined` (with its value and page) when no served "
        "row matches, never as the answer, and guidance held only in obs_fact is served with source='obs_fact' "
        "(its period is the target asked when the call printed the range without a year, marked period_source="
        "'unstated') and a target filed under a placeholder measure (NEW:<...>) is reached by the ask's own measure "
        "words. The group's own full-year target is elected over a component's or a wholly-owned subsidiary board "
        "approval's, which is still listed in `alternatives` with why_not_preferred naming it; a target its own "
        "quote calls the previously communicated one loses to the filing's upgraded sibling of the same "
        "metric+period+date, and a target its own quote attributes to another named entity ('in line with Syngene's "
        "revised full year guidance') is never the company's -- it is listed as an alternative carrying `entity`; "
        "a row whose quote never prints the measure's own subject word (AUM, revenue, EBITDA) loses to a sibling "
        "that does; a target its own "
        "quote disclaims or calls an aspiration ('should be aspiring for 10% margin' on the page that says 'no "
        "guidance at the moment') is never served first either, and a money ask such as capex skips allocation-share "
        "/ `_pct` measure noise. every row "
        "carries check_status = verified or unverified (unverified rows add check_note): prefer verified rows and "
        "say 'unverified' when quoting an unverified one. Ask this "
        "before pilot3_statements or pilot3_search for any question about guidance, outlook, targets or corridors."
    ),
    annotations=_RO,
)
def pilot3_guidance(symbol: str, metric: str | None = None, period: str | None = None,
                    as_of: str | None = None, limit: int = 12, history: bool = False,
                    include_quarantined: bool = False) -> dict[str, Any]:
    return _safe_one(lambda: _p3.guidance(symbol, metric=metric, period=period, as_of=as_of, limit=limit,
                                      history=history, include_quarantined=include_quarantined))


@server.tool(
    name="pilot3_obs",
    description=(
        "Hy4 observations served from obs_fact: verified and unverified rows from decks, annual reports and "
        "transcripts (number, statement, guidance). measure/terms filter; period, record_type, status, as_of. "
        "Unverified rows are served labelled; quarantined never."
    ),
    annotations=_RO,
)
def pilot3_obs(symbol: str, measure: str | None = None, terms: str | None = None, period: str | None = None,
               record_type: str | None = None, status: str | None = None, as_of: str | None = None,
               limit: int = 20) -> dict[str, Any]:
    return _safe_one(lambda: _p3.obs(symbol, measure=measure, terms=terms, period=period, record_type=record_type,
                                status=status, as_of=as_of, limit=limit))


@server.tool(
    name="pilot3_events",
    description=(
        "T-231 filing events (order wins, capex, fund raises) from filing_event. kind filter, as_of."
    ),
    annotations=_RO,
)
def pilot3_events(symbol: str, kind: str | None = None, as_of: str | None = None,
                  limit: int = 50) -> dict[str, Any]:
    return _safe_one(lambda: _p3.events(symbol, kind=kind, as_of=as_of, limit=limit))


@server.tool(
    name="pilot3_docs",
    description=(
        "Documents held for a company the pilot database covers (every deck, transcript, annual report, results "
        "file, press release, announcement the build holds for it), newest first with filing date, page count and "
        "known_at; counts_by_type tells what exists. doc_type: deck | transcript | annual_report | results | "
        "press_release | announcement. coverage says how many documents match, how many are shown and the next "
        "offset; documents=all lists every matching document there (default max(limit*3,10))."
    ),
    annotations=_RO,
)
def pilot3_docs(symbol: str, doc_type: str | None = None, date_from: str | None = None,
                date_to: str | None = None, as_of: str | None = None, limit: int = 20,
                offset: int = 0, documents: str | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _p3.docs(symbol, doc_type=doc_type, date_from=date_from, date_to=date_to,
                                  as_of=as_of, limit=limit, offset=offset, documents=documents))


@server.tool(
    name="pilot3_topic",
    description=(
        "Everything the store holds on ONE theme up to as_of, across every call and document in one call: "
        "management's statements verbatim, the related guidance rows, company-stated KPI rows, page cells and event "
        "rows (regulatory inspections, dividends, buybacks, acquisitions, mergers), grouped by document date. The "
        "ask's own words expand to the lexicon's sector vocabulary: 'USFDA inspection' also finds OAI, VAI, warning "
        "letters and Form 483; 'launches' also finds gRevlimid; a money amount matches its short and long form. "
        "counts says how many items matched, how many are shown and how many the limit cut. Use it FIRST for any "
        "'what has the company said/done about X' question that spans several calls (Pen-G, a China plant, launches, "
        "inspections), then pilot3_statements only for one call's wording. date_from/date_to narrow the document "
        "date; as_of never uses a document first known after that day. The reply also serves word-level page-text matches "
        "from every held document type (match: tag | text); coverage says what was searched, what matched, what is "
        "shown and the next offset, and read_next names the quoted page and its neighbours. documents=all makes "
        "coverage list every matching document (default max(limit*3,10))."
    ),
    annotations=_RO,
)
def pilot3_topic(symbol: str, topic: str, as_of: str | None = None, limit: int = 25,
                 date_from: str | None = None, date_to: str | None = None, offset: int = 0,
                 documents: str | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _p3.topic(symbol, topic, as_of=as_of, limit=limit, date_from=date_from, date_to=date_to,
                                   offset=offset, documents=documents))


@server.tool(
    name="pilot3_search",
    description=(
        "Full-text search (FTS5 bm25, ranked) over the dated text of every held document page of a company the "
        "pilot database covers. The EXACT PHRASE is tried first, then the words, and a money amount is normalised "
        "('US$2 bn' = '$2 billion' = '2 billion'); the reply always says how many pages match, how many are shown "
        "and lists the hits grouped by document. Returns the exact snippet around the match with document, page, "
        "filing date and known_at. Use after the structured pilot3 tools, or when the question is about wording. period "
        "(Q1FY27 / FY26), date_from+date_to (filing window) and doc_type boost the pages that print the period, "
        "were filed in the window, or are of that type (a date window ranks, it never excludes: coverage says so). as_of "
        "never returns a document first known after that day and says how many matches it hid. coverage lists the "
        "matching documents (every one with documents=all; default max(limit*3,10), the rest counted in "
        "documents_not_listed) and the offset that reads the next page."
    ),
    annotations=_RO,
)
def pilot3_search(symbol: str, query: str, as_of: str | None = None, limit: int = 10,
                  doc_type: str | None = None, period: str | None = None,
                  date_from: str | None = None, date_to: str | None = None,
                  offset: int = 0, documents: str | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _p3.search(symbol, query, as_of=as_of, limit=limit, doc_type=doc_type, period=period,
                                    date_from=date_from, date_to=date_to, offset=offset, documents=documents))


@server.tool(
    name="pilot3_semantic",
    description=(
        "Meaning-based (embedding) page search over one company's held documents: transcripts, decks, results, "
        "press releases and annual reports known from 2025-04-01 (text only). Use when pilot3_search's keywords "
        "miss because the page words it differently (\"why did margins fall\", \"what changed in the "
        "strategy\"). Returns the closest pages with up to `chars` of page text, score, filing date and "
        "known_at; as_of drops later pages, doc_type and date_from+date_to narrow the pool. coverage says how "
        "many of the company's pages carry a vector. Each new query text costs a paid embedding (gated)."
    ),
    annotations=_RO,
)
def pilot3_semantic(symbol: str, query: str, as_of: str | None = None, limit: int = 8,
                    doc_type: str | None = None, date_from: str | None = None, date_to: str | None = None,
                    chars: int = 1500, offset: int = 0,
                    documents: str | None = None) -> dict[str, Any]:
    import lookups_semantic as _sem
    return _safe_one(lambda: _sem.semantic(symbol, query, as_of=as_of, limit=limit, doc_type=doc_type,
                                       date_from=date_from, date_to=date_to, chars=chars, offset=offset,
                                       documents=documents))


@server.tool(
    name="pilot3_tech",
    description=(
        "Price reaction and technicals computed in code, never hand-computed. kind='reaction': the market reaction "
        "to the last `limit` filings of `doc_type` (default results) before as_of (or in an explicit start/end "
        "range); day 0 is the filing date only when known_at is at or before the 15:30 IST close and that date is "
        "a trading session, else the NEXT session. Per filing: known_at, day0, day0_rule, and rows for day 0 "
        "through day `sessions` with close-to-close % vs the previous session close, cumulative % vs the close "
        "before day 0, volume, volume multiple vs the mean of the 20 sessions BEFORE day 0, delivery %, the index's "
        "same-day %, plus cum_1d_pct, cum_5s_pct (the 5th session counted from day 0) and cum_window_pct. "
        "kind='gaps': sessions in [start,end] (default the last 365 days) with |open/prev_close-1| >= threshold "
        "(default 0.03): gap %, close vs previous close %, held = (close-prev_close)/(open-prev_close) with its "
        "fill date (first later session whose low/high touches prev_close), delivery % vs its trailing 250-session "
        "mean. kind='rsi': Wilder 14 on adjusted close, today's value, the last `window` (default 30) sessions and "
        "the two lowest/two highest closes in it with the RSI at each and bullish/bearish divergence. kind='ma': "
        "SMA 50 and 200 on adjusted close at as_of, value, % above/below and the last close-vs-SMA cross date and "
        "direction (insufficient_history when the SMA lacks its window). kind='volume_spikes': sessions in the "
        "last 365 days with volume >= threshold (default 3) x the mean volume of the PRIOR 20 sessions, with the "
        "multiple, close-to-close % and delivery %. kind='range': 52-week high/low of close with dates, position "
        "= (close-low)/(high-low), % above low, % below high. Sessions are price_delivery NSE rows, falling back to "
        "BSE closes (store price_delivery or market tables, labelled source='bse') when NSE has no sessions before "
        "the asked date; as_of drops later sessions; rows carry provenance (table, 'NSE/BSE <date>', known_at)."
    ),
    annotations=_RO,
)
def pilot3_tech(symbol: str, kind: str, as_of: str | None = None, start: str | None = None,
                end: str | None = None, sessions: int = 5, threshold: float | None = None,
                window: int | None = None, doc_type: str = "results", limit: int = 10) -> dict[str, Any]:
    return _safe_one(lambda: _tech.tech(symbol, kind, as_of=as_of, start=start, end=end, sessions=sessions,
                                    threshold=threshold, window=window, doc_type=doc_type, limit=limit))


@server.tool(
    name="pilot3_ratings",
    description=(
        "Credit-rating actions and the agency's own rationale text for one company, from the fetched CARE / ICRA / "
        "CRISIL rationale notes (outside-doc store, REALITY_RATINGS_DB). Returns every instrument action printed, "
        "known by `as_of`: agency, rating date, instrument, rating, outlook, action (reaffirmed / assigned / "
        "upgraded / downgraded / withdrawn / revised) and amount_crore when printed, plus each rationale's key "
        "sections verbatim (rationale, strengths, weaknesses, sensitivities/triggers, liquidity, outlook) with "
        "provenance (agency, url, rating date, known_at). Point in time on known_at (the press-release date the "
        "rationale was public, never earlier than its index date): a later action never appears in an earlier "
        "answer. Use it for 'what is the rating and what would change it', rating triggers and what the agency "
        "said about strengths/weaknesses. `agency` filters CARE/ICRA/CRISIL, `section` one of rationale, drivers, "
        "strengths, weaknesses, sensitivities, liquidity, outlook. A company without a fetched rationale returns "
        "found=false with the coverage it does hold; the rating announcement in pilot3_docs is separate."
    ),
    annotations=_RO,
)
def pilot3_ratings(symbol: str, as_of: str | None = None, agency: str | None = None,
                   section: str | None = None, limit: int = 20) -> dict[str, Any]:
    return _safe_one(lambda: _ratings.ratings(symbol, as_of=as_of, agency=agency, section=section, limit=limit))


if not _NO_PILOT3_SQL:
    @server.tool(
        name="pilot3_sql",
        description=(
            "Bounded read-only SELECT/WITH over ONE pilot3 store: pass symbol=<company> (the registered store that "
        "holds it answers) or store=<a registered store's name or path>; with neither, the registered stores are "
        "listed instead of guessing; REALITY_PILOT3_DB pins one store. Limit enforced, default 100, max 500. Tables: company (every company the build covers -- count it, never assume "
        "a sample), doc, doc_page, doc_alias, kpi_series, fin_annual_line, fin_quarter_xbrl, fin_quarter_printed, "
        "ratio_panel, formula, valuation_daily, shp_category, shp_holder, shp_pledge, share_capital, dividend_event, "
        "event (one row per announcement event: inspection/buyback/dividend/acquisition/merger), "
        "price_delivery, bulk_block_deal, insider_trade, index_price, transcript_statement, guidance, rating_event, concentration, related_party_txn. Views: "
        "fin_quarter_current (the one preferred financial line per symbol, fiscal_period, basis and line_item now). "
        "Financial figures: read fin_quarter_current, or add preferred_from / preferred_to on fin_quarter_xbrl and "
        "fin_quarter_printed (preferred when preferred_from <= '<day>' and (preferred_to IS NULL or preferred_to > "
        "'<day>')), or call pilot3_fin -- the same election, so plain SQL gets the same number. The raw quarter "
        "tables hold every filing's printing of a line, so summing them counts a restatement and its original twice. "
        "Every fact table has symbol and known_at: pass as_of='<day>' for any dated question -- every table with "
        "known_at, and doc_page through its document, then shows only rows known by that day. "
        "Use pilot3_search for dated full-text searches. "
        "Text cells are cut at max_chars (default 400, hard cap 8000): pass max_chars=8000 when the answer needs "
        "long page text, a whole paragraph or a full quote."
    ),
    annotations=_RO,
    )
    def pilot3_sql(query: str, limit: int = 100, max_chars: int = 400, as_of: str | None = None,
                   store: str | None = None, symbol: str | None = None) -> dict[str, Any]:
        return _safe_one(lambda: _p3.sql(query, limit=limit, max_chars=max_chars, as_of=as_of,
                                     store=store, symbol=symbol))
# --- end lookups: pilot3 ---


# --- calculator (T-072: a worker's head sum and its ten-times unit slip were 31 of the 120 misses) ---
import calc as _calc  # noqa: E402  (co-located module, same import style)


@server.tool(
    name="pilot3_calc",
    description=(
        "Arithmetic you can trust: USE THIS FOR EVERY NUMBER YOU DID NOT COPY STRAIGHT FROM A TOOL ROW. A head "
        "sum, a ratio, a margin, a growth, a crore/million conversion and a market cap are all this tool's job -- "
        "31 of the 120 answer misses in the 600-answer run were a wrong sum or a ten-times unit slip in a number "
        "the data had right. expression: + - * / ** and parentheses over named inputs, plus sum(a, b, ...), "
        "avg(...), min(...), max(...), round(x, 2). inputs: {name: value with an optional unit}, e.g. "
        "{\"pat\": \"493 crore\", \"shares\": \"622.39 crore shares\", \"rate\": \"9 percent\"}; units are rupees "
        "(bare number = plain; a currency prefix with no scale word is rupees, so \"Rs 349.45\" is 349.45 rupees and "
        "\"Rs 5 crore\" is still 5 crore), crore, lakh, lakh crore, million, billion, shares/count, percent. "
        "Answers come "
        "back exact (value, exact fraction) with unit: money also in rupees, crore, lakh crore and Indian digit "
        "grouping; percent also in bps; one percentage minus another comes back in percentage points (pp) with the relative change beside it -- write 'pp', never '%', for such a move. A unit mistake is an error with a message, never a number: subtracting "
        "shares from rupees or multiplying two rupee amounts fails. Check the crore/lakh_crore field before you "
        "write a number into an answer."
    ),
    annotations=_RO,
)
def pilot3_calc(expression: str, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    return _safe(lambda: _calc.evaluate(expression, inputs))


# --- named calc catalog (T-135): the standard investor formulas, run by code, refusing mismatched periods ---
import calc_catalog as _catalog  # noqa: E402


@server.tool(
    name="pilot3_calc_catalog",
    description=(
        "Named investor formulas, run by code: call this instead of building the formula yourself. name=list "
        "prints every id with its inputs. Ids: GROWTH, TTM_SUM, TTM_GROWTH (refuses a TTM against a fiscal year it "
        "overlaps), Q_FROM_CUMULATIVE (FY-9M=Q4, 9M-H1=Q3, H1-Q1=Q2), SHARE, CONTRIBUTION_TO_INCREASE, "
        "CASH_CONVERSION (OCF/PAT and OCF/EBITDA), INCREMENTAL_ROCE, RANGE_POSITION, FAIR_PB, IMPLIED_ROE, "
        "IMPLIED_GROWTH_PE, ANNUALISE (always labelled annualised), SAME_SPAN_GROWTH (refuses a six-month balance "
        "change against year-on-year revenue), PROFIT_BRIDGE_MARGIN (EBITDA margin needed for a PAT target, after "
        "tax, depreciation and finance cost). inputs: {name: value with unit}, e.g. {\"now\": \"22,067 crore\", "
        "\"before\": \"19,332 crore\"}. Price maths (RSI, gaps, volume spikes, range, moving averages) is "
        "pilot3_tech."
    ),
    annotations=_RO,
)
def pilot3_calc_catalog(name: str, inputs: dict[str, Any] | None = None) -> dict[str, Any]:
    return _safe_one(lambda: _catalog.run({"name": name, "inputs": inputs or {}}))


# --- project context (T-125: rulings and live state are served on demand, not pasted into prompts) ---
def _project() -> Any:
    from reality_engine.scripts import project_context

    return project_context


@server.tool(
    name="project_rules",
    description=(
        "Owner's binding rulings for this project; call before deciding scope, briefing a worker "
        "or reporting. No topic returns the section index (name and the first 120 characters of "
        "every bullet); a topic returns, whole, every bullet that contains all of its words (3+ "
        "characters, case-insensitive) with its section; a miss returns that index and found=false."
    ),
    annotations=_RO,
)
def project_rules(topic: str | None = None) -> dict[str, Any]:
    return _safe(lambda: _project().rules(topic, root=_REPO_ROOT))


@server.tool(
    name="project_state",
    description=(
        "The live project state and next action: tasks/STATE.md sections, '## Now' and "
        "'## Next action' always whole, the other sections up to 6000 characters, plus the ticket "
        "card. Use it for the current step, blockers and running jobs before acting on them."
    ),
    annotations=_RO,
)
def project_state() -> dict[str, Any]:
    return _safe(lambda: _project().state(_REPO_ROOT))


def _warm_data() -> None:
    # 2026-10-24: warming before server.run delayed the initialize reply past the client's version probe (6.5 s
    # cold start); warm in the background so the handshake is answered at once. Tools still lazy-open on first use.
    # 2026-12-24: opening every database at start cost ~500 MB private in each agent session, and 18 of 20 worker
    # sessions never asked the data tools anything. Opt-in now: REALITY_DATA_WARM=1. Tools open on first use.
    if os.environ.get("REALITY_DATA_WARM") != "1":
        return
    def run() -> None:
        try:
            core.warm()
            catalog_mod.get_catalog()  # load the cache before the first model call
        except Exception:
            pass
    threading.Thread(target=run, name="reality-data-warm", daemon=True).start()


def _lifecycle(event: str) -> None:
    # one line per start/exit, so a dropped session shows whether the client closed stdin or the server died
    try:
        import datetime
        log = SERVER_DIR / ".cache" / "lifecycle.log"
        log.parent.mkdir(exist_ok=True)
        with log.open("a", encoding="utf-8") as fh:
            fh.write(f"{datetime.datetime.now().isoformat(timespec='seconds')} pid={os.getpid()} {event}\n")
    except Exception:
        pass


def main() -> int:
    _lifecycle("start")
    _warm_data()
    _warm_search()
    reason = "stdin closed by client"
    try:
        server.run("stdio")
    except KeyboardInterrupt:
        reason = "KeyboardInterrupt"
        return 0
    except BrokenPipeError:
        reason = "BrokenPipeError"
        return 0
    except BaseException as exc:
        reason = f"crash {type(exc).__name__}: {exc}"
        raise
    finally:
        _lifecycle(f"exit ({reason})")
        core.close_all()
        _p3.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
