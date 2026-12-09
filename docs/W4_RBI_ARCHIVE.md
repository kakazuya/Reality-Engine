# W4 RBI dated archive (T-284)

RBI Notifications/Circulars and Press Releases, 2021–2026, in one dated
Protocol-A store: `D:/RealityEngine/w4_sources/rbi_dated.db`
(builder: `reality_engine/ingestion/rbi_archive_fetcher.py`).

## Endpoints (verified live 2026-12-09)

| Kind | Listing | Detail | RSS (daily check) |
|---|---|---|---|
| Notifications | `POST https://www.rbi.org.in/Scripts/NotificationUser.aspx` | `NotificationUser.aspx?Id=<id>&Mode=0` | `https://www.rbi.org.in/notifications_rss.xml` |
| Press releases | `POST https://www.rbi.org.in/Scripts/BS_PressReleaseDisplay.aspx` | `BS_PressReleaseDisplay.aspx?prid=<id>` | `https://www.rbi.org.in/pressreleases_rss.xml` |

Listing POSTs are ASP.NET: first GET the page, copy hidden
`__VIEWSTATE` / `__VIEWSTATEGENERATOR` / `__EVENTVALIDATION` (plus empty
`__EVENTTARGET` / `__EVENTARGUMENT`), then POST with `hdnYear="2021"` and
`hdnMonth="1"`..`"12"`. Listing tables (`table.tablebg`) alternate date-header
rows (`Dec 08, 2026`) with link rows. Detail pages carry the body in
`div#doublescroll` / `table.tablebg` (notifications) or the page body with
`Date : Dec 09, 2026` (press releases), plus an optional PDF under
`https://rbidocs.rbi.org.in/rdocs/...pdf`.

HTTP uses `curl_cffi` (Chrome impersonation) when available, else `requests`.
Detail fetches are paced (`--delay 0.35` s) with retry/backoff on transient
errors. `--no-detail` / `--skip-detail` skips detail pages (listing + dates
only, fast); the default fetches detail body + `pdf_url`.

## CLI

```powershell
python -m reality_engine.ingestion.rbi_archive_fetcher --start 2021-01-01 --end 2026-12-09 --out D:/RealityEngine/w4_sources/rbi_dated.db
python -m reality_engine.ingestion.rbi_archive_fetcher --rss-only --out D:/RealityEngine/w4_sources/rbi_dated.db   # daily incremental check
python -m reality_engine.ingestion.rbi_archive_fetcher --start 2026-01-01 --kinds notifications --no-detail --max-months 2
```

Options: `--kinds notifications,press_releases`, `--rss-only`,
`--max-months N`, `--no-detail`/`--skip-detail`, `--delay SECONDS`.

## Schema (`dated_items`)

`item_id INTEGER PRIMARY KEY AUTOINCREMENT, source_name TEXT NOT NULL,
doc_kind TEXT NOT NULL, published_at TEXT NOT NULL, published_date TEXT NOT NULL,
timestamp_origin TEXT NOT NULL, fetched_at TEXT NOT NULL, url TEXT NOT NULL,
pdf_url TEXT, title TEXT NOT NULL, body TEXT, content_hash TEXT NOT NULL,
symbols_json TEXT NOT NULL, isins_json TEXT NOT NULL, sectors_json TEXT NOT NULL,
extra_json TEXT` — plus `w4_build_meta(key, value)`.

- `published_date` / `published_at` come from the source itself
  (`timestamp_origin="source"`): listing date-header rows, press-detail
  `Date : ...`, or RSS `pubDate`.
- `body` is cleaned detail text, capped cleanly at 15,000 chars.
- `content_hash` is a stable SHA-256 of
  `source_name|doc_kind|url|title|published_date` (excludes body, so enriching
  a listing row with detail never duplicates it); unique index on
  `(source_name, content_hash)`.
- `symbols_json` / `isins_json` come from a lightweight anchor-indexed tagger over
  `master_companies` (read-only via `connect_ro` when present, else empty —
  never fails); `sectors_json` from RBI sectoral keywords (`banking`, `nbfc`,
  `fema`, `payments`, `housing_finance`, `gold_loan`, `forex`,
  `monetary_policy`, `slr_crr`).

## Writes (Protocol A)

Per `docs/SSD_WRITE_PROTOCOL.md` §A: if the output exists it is read read-only
and merged/deduped, then rebuilt into `<out>.tmp` with
`PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF`, rows sorted by
`(published_date, source_name, content_hash)`, `executemany` in 50k batches,
indexes created AFTER the load, `ANALYZE`, `PRAGMA journal_mode=DELETE`, and
an atomic `os.replace(tmp, out)`. No in-place writes to the live store.

## Tests

```powershell
python -m pytest -q reality_engine/tests/test_w4_rbi.py
python -m reality_engine.scripts.ssd_write_lint reality_engine/ingestion/rbi_archive_fetcher.py
```

Zero network: HTML/RSS fixtures + injected `http_get`/`http_post`, stores only
under pytest `tmp_path`.
