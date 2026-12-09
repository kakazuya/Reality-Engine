# W4 News, Exchange & Regulator RSS + BS/MC dated sitemaps (T-288)

`reality_engine/ingestion/news_dated_fetcher.py` builds
`D:/RealityEngine/w4_sources/news_dated.db` through
`reality_engine.ingestion.w4_store` (SSD Protocol A — see
`docs/W4_DATED_SOURCES.md`). There is no 30-day prune: the store keeps the
full 2021-2026 fetch so news/exchange items stay queryable point-in-time.

```bash
python -m reality_engine.ingestion.news_dated_fetcher \
    --start 2021-01-01 --end 2026-12-09 \
    --out D:/RealityEngine/w4_sources/news_dated.db \
    [--mode all|rss|sitemaps] [--sitemap-sources bs,mc] \
    [--rss-feeds livemint,bs] [--max-months-per-year N] [--delay 0.25]
```

An existing store is merged by clean Protocol-A rebuild
(`merge_into_store`); a missing one is written fresh. If nothing is fetched
the store is left unchanged.

## RSS feeds (`FEEDS`)

All verified HTTP 200 on 2026-12-09. `bse_ann`/`nse_ann` store
`doc_kind="announcement"`, `nse_circ` stores `doc_kind="circular"`, the rest
`doc_kind="article"`. The feed key is also the `source_name`.

| Key | URL | Notes |
|---|---|---|
| `livemint` | `https://www.livemint.com/rss/markets` | RFC-822 `pubDate` |
| `livemint_co` | `https://www.livemint.com/rss/companies` | |
| `bs` | `https://www.business-standard.com/rss/markets-106.rss` | |
| `businessline` | `https://www.thehindubusinessline.com/markets/feeder/default.rss` | |
| `et` | `https://economictimes.indiatimes.com/markets/rssfeeds/1977021501.cms` | |
| `et_industry` | `https://economictimes.indiatimes.com/industry/rssfeeds/13352306.cms` | |
| `ndtvprofit` | `https://www.ndtvprofit.com/rss` | |
| `cnbc_mkt` | `https://www.cnbctv18.com/commonfeeds/v1/cne/rss/market.xml` | ~200 items, `+0530` |
| `bse_ann` | `https://www.bseindia.com/data/xml/announcements.xml` | ~12k items, `09-Dec-2026 18:08:43` |
| `nse_circ` | `https://nsearchives.nseindia.com/content/RSS/Circulars.xml` | |
| `nse_ann` | `https://nsearchives.nseindia.com/content/RSS/Online_announcements.xml` | `09-Dec-2026 18:09:33` |
| `gnews_biz` | `https://news.google.com/rss/search?q=India+stock+OR+SEBI+OR+RBI+OR+PLI&hl=en-IN&gl=IN&ceid=IN:en` | |

Moneycontrol `/rss/*.xml` feeds froze in Apr 2024 and are **not** included;
Moneycontrol history comes from the dated sitemaps below.

Date parsing (`parse_rss_date`) accepts RFC-822 (`+0530`, `GMT`), ISO-8601,
and the exchange format `%d-%b-%Y %H:%M:%S` used by BSE/NSE. The publication
date is the source-local date written in the value.

## Dated sitemaps 2021-2026 (Business Standard, Moneycontrol)

Yearly sitemap indexes (verified HTTP 200 for every year 2021-2026) list
monthly urlsets; each `<url>` carries `<loc>` and `<lastmod>`:

- BS: `https://www.business-standard.com/sitemap/year-{year}.xml` →
  monthly files such as `2024-january-1.xml`.
- MC: `https://www.moneycontrol.com/news/index-sitemap-{year}.xml` →
  monthly files such as `sitemap-post-2024-12.xml`.

Rows are kept only when the URL path matches the business filters:

- BS (`BS_PATH_FILTERS`): `/companies/`, `/markets/`, `/economy/`,
  `/industry/`, `/finance/`, `/article/companies/`, `/article/markets/`,
  `/article/economy-policy/`, `/article/finance/`.
- MC (`MC_PATH_FILTERS`): `/news/business/`, `/news/companies/`,
  `/news/economy/`, `/news/markets/`. `/religion/`, `/lifestyle/`,
  `/sports/` and `/entertainment/` are explicitly excluded.

`<lastmod>` (e.g. `2024-12-31T23:55:40+05:30`) becomes `published_at`;
`--start`/`--end` filter inclusively on that date. Rows without a parseable
`<lastmod>` are skipped, never guessed.

### Slug-to-title rule (`slug_to_title`)

Sitemap rows have no headline, so one is derived from the URL slug so every
row is searchable without fetching ~300k article pages:

1. Take the last path segment; drop a trailing `.html`/`.htm`/`.cms` etc.
2. Strip trailing numeric article IDs: underscore tails always
   (`_1`, `_12345`), hyphen tails when the number has 6+ digits
   (`-124013100978`). A short trailing number (a year) is kept.
3. Replace `-`/`_` runs with single spaces; capitalise the first letter.

Example: `.../wipro-on-job-cuts-124013100978_1.html` → `Wipro on job cuts`.

## `timestamp_origin`

- `source`: `published_at` is publisher-stated (RSS `pubDate`/`published`,
  sitemap `<lastmod>`). The only origin usable at face value in
  2021-2025 backtests.
- `fetch`: the feed stated no date, so `published_at` is the fetch time.
  Such rows are knowable only from `fetched_at`; they must never enter a
  backtest as if published then.

`--start`/`--end` filter source-dated RSS items; `fetch` rows are kept
regardless of the range because their origin already states fetch time.

## Tags, hashing, HTTP

- Symbols/ISINs/sectors: `CompanySectorTagger.from_db()` over title + body
  (fail-closed empty when the master DB is unavailable).
- `content_hash = sha256_text("<source>|<doc_kind>|<url>|<title>|<published_date>")`
  — body-independent, so later enrichment never duplicates a row. Store
  dedupe is `(source_name, url, content_hash)` in `w4_store`.
- Bodies are HTML-stripped and capped at 15,000 chars at a word boundary.
- HTTP: `curl_cffi` with `impersonate="chrome120"`, `requests` fallback,
  retry with backoff, `--delay` between requests. `http_get=` is injectable
  for zero-network tests.

## Tests

`reality_engine/tests/test_w4_news_rss.py` (pytest, zero network, stores
only under `tmp_path`): RFC-822/GMT and BSE/NSE date parsing, BS/MC sitemap
index + urlset parsing with path filtering and date-range filtering,
slug-to-title conversion, company/ISIN tagging, an injected-HTTP fetch
round-trip, a `w4_store` write/merge dedupe round-trip, and an
`ssd_write_lint` regression asserting 0 findings on
`news_dated_fetcher.py`.

Inventory: `reality_engine/scripts/data_inventory.py` includes `docs/W4_NEWS_DATED.md` in `DOCS` so `news_dated.db::dated_items` is marked documented in `tasks/DATA_INVENTORY.md`.
