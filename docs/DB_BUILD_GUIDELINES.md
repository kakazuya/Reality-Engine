# Database build guidelines

How to build the company database for all held companies: most information for the least reading, every row precise
and point-in-time, every question answerable fast through the `reality-data` MCP. Adopted by Owner on 4 Nov 2026.
Facts, tests and results behind these rules are in `docs/PILOT3_BLUEPRINT.md`; this file holds only the rules.
Change a rule only with a measurement that supports the change, and note it in `D:\RealityEngine\plans\DECISION_LOG.md`.

## 1. Read few documents, the right ones, once
- **Core set per company per quarter**: results filing (XBRL + PDF), investor presentation, concall transcript, results
  press release. Plus material announcements (order wins, board outcomes, credit ratings, acquisitions / capacity,
  management changes, AGM/EGM outcomes, dividends / capital) and the annual report's front section once a year.
  About 50-60 documents per company since FY24-25 (pilot companies hold 600-750 in all).
- Everything else is kept on disk, registered with title, category and date, searchable by title, and gets no OCR and
  no extraction until a question needs it.
- **Annual report**: read from the cover to where the financial statements start (front section, directors' report,
  MD&A). Skip statements, notes, auditor report and AGM notice (XBRL covers the statements). Add the notes later only
  for questions that need them (related parties, contingent liabilities, segment assets).

## 2. Structured data first
- Anything an exchange publishes as structured data (XBRL results, shareholding, corporate actions, prices) comes from
  that feed, never from a PDF.
- Check first whether segment results are in the XBRL results filing; if yes, segments come from there with no
  hand-written patterns.

## 3. Calibrate readers against XBRL instead of reading by hand
- Revenue, EBITDA, PAT and similar figures printed in a presentation, press release or transcript must match XBRL for
  the same period and basis. A match confirms that table's period mapping; a mismatch flags the table.
- Keep a per-company reader accuracy score from these matches; a company below the bar is fixed before its rows are used.

## 4. Numbers become rows; commentary stays searchable text
- Extract numbers (financials, KPIs, guidance) into typed rows with period, unit, basis, entity, quote, page, known_at.
- Do not write rules to extract commentary. Store page text and speaker-tagged quotes and answer by search.
- Search blend per document type (pilot measurement): presentations lean on embeddings; annual reports and transcripts
  blend keyword + embeddings; press releases keyword only. Text vectors only, no page images.

## 5. One vocabulary across companies
- Every metric gets a canonical id, unit (crore for money), period label (FY / Qn FY), basis (consolidated /
  standalone) and entity. Company labels map to canonical ids through one lexicon per sector family (10 families
  today: bank, nbfc, insurance_life, auto_oem, consumer_internet, fmcg, it_services, metals_nonferrous,
  epc_capital_goods, pharma), each checked on 3-4 companies. Cross-company comparability comes before any single
  company's completeness.
- A ratio's period is the one its page prints, not the document's by default (T-107, 8 Nov 2026): on a quarterly
  document an unlabelled ratio (ROE, NIM, a margin, credit cost, cost-to-income: `kpi._RATIO_METRICS`) is that
  quarter's annualised rate, and only a year named beside it ("for FY2026", "for the year", `kpi._year_named`) makes
  it the year's; a table's column header decides each column. An annual report, or a filing over 80 pages, still
  reports the year, and an insurer's ROEV and VNB margin stay the year's (a roll-forward over the year).
- The taxonomy -> family map is `reality_engine/pilot3/sector_map.yaml`, read by `make_profile.py` and
  `reality_engine/v2/label_map.py` (not under `lexicon/`, where every yaml is a KPI lexicon). It lists all 191 basic
  industries of `company_industry`: 138 map to one of 27 families and 53 are an honest `unknown` (common lexicons
  only; T-214 returned Software Products, Explosives and Plastic Products - Consumer to a family,
  15 Nov 2026). By ISIN 1,669 of the 2,041 labelled ISINs (81.8%) are in a family and 372 (18.2%) unknown; across the
  5,358 active companies 1,784 (33.3%) are in a family (1,612 by current ISIN, 9 by a historical ISIN, 64 by the
  master-industry tier, 99 by the BSE industry on `board_meetings`), 3,574 (66.7%) unknown and 3,210 (59.9%) have no
  taxonomy row at all, mostly BSE-only. The
  label is looked up by every ISIN and then by the symbol (14 labels rescued); `master_companies.industry` is a
  second tier only where the taxonomy has nothing, and only for names that map cleanly (usable for 495 of 5,358),
  then a single BSE industry value from `board_meetings` (46 clean names).

## 6. Models only where the rules are unsure
- Rule-based readers mark their confidence. Only low-confidence rows go to a model: a sentence with two figures, a
  table that fails the XBRL check, a multi-series chart. Everything else stays deterministic and repeatable.

## 7. Point in time is a hard check
- Every row inherits its document's `known_at`; a transcript is never known before its call date; a period never starts
  after its document's date.
- A nightly invariant check runs over the whole database: no period after its document, no row before its filing, no
  duplicate documents (exact file hash + first-page text fingerprint).

## 8. OCR only what earns it
- Order: exchange category and headline at download, then text-layer check (96% of pilot pages need no OCR), then OCR
  page 1 of a scan to classify, then the rest only if the document is in the core set. OCR runs on the HP.

## 9. Fast checks for every change
- **Document-integrity gate before extraction (T-181).** `python -m reality_engine.pilot3.doc_integrity report --store <pilot3.db> --out <dir>` writes `doc_defects.csv` and `summary.csv`; run `python -m reality_engine.pilot3.doc_integrity gate --prev <old summary.csv> --new <new summary.csv>` (exit 1 on a rise) or `gate --store <db> --max link_notice=0,misdated=0` before every `build --part`, and stop the build on a non-zero exit.
- **Truth snapshot for the stores part.** `gap_loop/prepare._read_duckdb` reads the newest
  `reality_engine/data/snapshots/truth_*.duckdb` that holds the tables a statement names: a `--prices-only` snapshot
  (`truth_2026-11-09`, 19 tables) has no `corporate_actions` or `shp_index`, so a statement over those falls back to
  the newest older full snapshot (`truth_2026-11-04`) instead of failing `build --part stores` (it failed u8 on
  11 Nov). Test: `reality_engine/tests/test_prepare_snapshot_fallback.py`. On 24 Dec both named snapshots are no longer
  on the PC (copies on `gdrive_neo:PC_old_copies_20261224/old_snapshots/`; `truth_2026-12-05` too since 25 Dec; `identity_build.py` names that file and its dates throughout: bring it back from Drive, or make the date a parameter, before the next identity build). The full
  snapshot `truth_2026-12-24` was built and checked on 25 Dec: against 5 Dec no row of `px_daily` is missing, no close
  before 2026 differs, and the changed price factors (15 companies) sampled are real December splits and bonuses. Known faults of that file,
  fixed in `reality_engine/scripts/build_truth_snapshot.py` on 25 Dec and gone with the next build: 90 listed companies have no ISIN in `px_nse`;
  CREATIVE, WORTH and HSIL (Nov 2021 on) sit under a wrong company; rights-entitlement prices sit under the parent company. Replay of the
  fix on the live store: 7,839,088 rows before and after, no close differs. Rebuilt as `truth_2026-12-25` (25 Dec, 25 minutes) and compared: the three faults are gone, no NSE close differs, the split factors of about 70 companies changed and
  are right at the ex-date where the raw price runs on. STILL WRONG in it: value that leaves a share at a demerger, a spin-off or a rights issue without a printed
  ratio looks like a crash (Siemens, Raymond, Vedanta, Tata Motors, about 60 liquid cases since 2019). For snapshots built before T-266 (no `price_break` table), every test multiplies the adjusted prices and `tr_close`
  before `trade_date` by `factor` of `D:/RealityEngine/experiments/price_breaks_20261225/price_breaks.csv` (made by `build.py` beside it), and computes no return across a row of kind `break`.
  **Built-in switch (T-266, `build_truth_snapshot.py`):** newer snapshots run `apply_price_breaks` and `build_adjusted_series` directly inside the builder: restructure / unratioed-rights overnight moves (`open/prev_close`) fold into `adj_factor` (applying to `adj_open/high/low/close`, `tr_open`, `tr_close`, and `adj_volume` before `trade_date`), `px_daily` includes `tr_open`, and unexplained `break` rows go into table **`price_break`** (always created, even when empty; `truth_report.price_breaks_builtin = true`). A rights issue whose ratio is already in `price_factor` is left alone (4 rows of the outside list adjusted it twice: PATINTLOG, SHAREINDIA, ROCKINGDCE, MAHAPEXLTD). Do NOT apply `price_breaks.csv` to any snapshot that holds table `price_break`: `research/baseline_snapshot.py` reads `main.price_break` when `actions=None` and refuses any external CSV or factor list (`ValueError`). `reality_engine/harness/` follows the same rule. The October runners (`run_h01.py`, `run_h01_long.py`, `run_h01_selection.py`, `run_h01_wall.py`, `run_h01xh02.py`, `run_h02.py`) must name their naive IST times and can no longer write to the ledger. `parse_action` also now parses `"Rs. - 100.0000"` and related dividend forms (27,052 of 27,092 previously dropped `corp_action_raw` dividend rows rescued; `INE869A` 2022-12-19 is no longer a manual break).
  **In use: `truth_2026-12-26.duckdb`** (sha256 fd3d527b…e39b12f). A check by another model family listed 13 constructed faults that still exist in the code (order of rights, dividend and split inside one suspension; a dividend above 20% on a split day; a day's `tr_open` uses that evening's close, so never trade on it). They were counted in this file for shares above Rs 5 crore a day since 2019 (`D:/RealityEngine/controller/command/jobs/price_case_counts.py`): none changes a liquid return, except CCAVENUE (consolidation of Oct 2026 without a ratio, held as a `break`). Count again after a rebuild. `circuit_hits` and `price_bands` were copied after the refill of 26 Dec.
  **Dividends of a day (T-266):** `dividend_days` in the same builder keeps one `corp_action` row per share, day and kind, whose `params` hold the summed `amount` and its `parts` (`[kind word, amount]`), plus `nse`/`bse` totals when both exchanges list the day. Within one exchange every different (kind word, amount) counts once; plain "Dividend" and "Final" are one kind; dividends written inside split, bonus and rights texts and `Int Div` rows count too. Exchanges differ: the larger when the smaller is a sum of its parts, else NSE with `factor_status = 'exchanges_disagree'`. The same kind and amount on two dates within 10 days, one exchange each, is one dividend, kept on NSE's date when NSE traded that day, else BSE's; repeats by one exchange are both kept and listed in `truth_report.dividend_same_exchange_within_10_days`. `truth_report.dividend_days_without_amount` counts days with no printed amount. Snapshots built before this counted one dividend per day. Tests: `reality_engine/tests/test_truth_dividend_days.py`, `test_truth_price_breaks.py`.
  **Total return and dividends (T-266 repair 2):** the day's total return is `(ex_close + D) / previous close - 1`, as the exchange's total-return index does: `tr_factor = ex_close / (ex_close + D)` (before it was `(P - D) / P`). `D` is printed per share held **before** a split or bonus of the same day, so it enters as `D x` that day's price factor (`corp_action.div_new_basis`); on the 6 days of the held data where the two readings differ by over 3%, the price move fits the old share. No trade on the ex-date: a dividend or rights issue takes the first trade within 30 days (`trade_date`), against the last close before it. Not applied, with the reason in `factor_status` and every row in `truth_report.dividends_not_applied`: `no_trade_within_30_days`, `no_close_before_or_on_ex_date`, `dividend_above_prev_close`, `dividend_not_in_price` (above a fifth of the price and the price did not fall by half of it). On a demerger or unratioed-rights day the price factor is `(open + D) / previous close`, so the dividend counts once; a rights ratio and a restructure on one day both apply. A fall that the day's dividend explains (`price + D` within 20% of the previous close) is never an inferred split. A share worth Rs 1 crore of trade on the day it resumes after more than 30 days, more than 5 times up or down after recorded actions, gets a `break` row (with any inferred factor left in place). BSE scrip codes are resolved to the ISIN of the ex-date. Dividend texts with "including", "right", a thousands comma or "share of Rs" are counted in `truth_report.dividend_texts_unhandled_forms`. `--source-db PATH` builds from another checkout's `equity_intelligence.db` and the stores beside it, read-only (from a worktree: the live one). Tests: `test_truth_total_return.py`.
  The shared backtest harness enforces the Step 5 rules in code (T-266, third repair 26 Dec; all under `reality_engine/harness/`). After the fourth check: `book.py` caps a sale fee at the cash left (never borrows), `signals.py` accepts only bands 10, 20, 40 and No Band (`H07_BANDS`) and refuses a table without `series`, `run_step5.py` fills by the EQ/SM band; tests `test_harness_step5_check4.py`, `test_harness_step5_repair4.py`. A full file with its own `price_break` table gives its breaks only (its factors are already in the prices, `cut_snapshot.py`, `step5_data.py`), `adjusting_action_days` (`step5.py`) also reads the factor days in `adj_factor`; test `reality_engine/tests/test_harness_step5_builtin_breaks.py`, `test_harness_step5_runner.py`, `test_harness_step5.py`. Data: `python -m reality_engine.harness.cut_snapshot --until 2025-12-31` writes the development file (only needed tables and columns, nothing after 2025; unproven documents as counts). `tasks/backtests/STEP5_INPUTS.json` names it and the full file; `step5_data.open_development` knows only the former, `open_full` opens the latter once, after `ledger.consume_reservation` has spent the permission. Rules: `step5.py` (registered cards `H03`/`H04`/`H05`/`H07`, 56 variants; `H08` parked, `H01_v2`/`H06` wait for `first_release.py`; exits, circuit, IST only), `splits.py` (periods and horizon from the registered variant), `step5_data.u10cr_covered` (company links as known on the signal date). `ledger.py`: one freeze record, unique (freeze, card, split, variant), row figures re-derived from the monthly series. `inference.py`: calendar-time monthly series, Newey-West lag 3, circular block bootstrap. `multiple.py`: one stored correction over 290 (56 plus 234 earlier rows). Runner: `run_step5 --freeze`, then `--card H04`, then `--correction`; `--dry-signals` (`--card all` allowed) writes signals and counts to `D:/RealityEngine/experiments/step5_dry_20261226` with no price after a signal. Fourth repair (26 Dec): a card's three grids are written together by `ledger.append_grids` (identical rerun does nothing); ledger runs use 499/1,999 draws (`no_write` for any other); `step5.holding_value` is the one rule for marks after the last quote, shared by `evaluate.Market.daily` and `bookrun`; `Market.fill_block` uses only what is known at the open; `book.run_book` takes `max_positions`, `rank` and per-event `marks`; `H07` is NSE `EQ`/`SM` with a known band and skips sessions without a circuit or band file (`cut_snapshot` now keeps `series`, so cut the development file again and set its path and SHA in `STEP5_INPUTS.json` only). The October H01/H02 runners can no longer write to the ledger. `price_break` handling: only `break` rows of a snapshot table are read.
  Second Step 5 family (T-266, 26 Dec; `H01_v3` results drift, `H06_v2` wait before results, `H09` no buy after a lower circuit): rules in `tasks/backtests/STEP5_FAMILY2_protocol_preregistration.md`, signals `signals_f2.py` (`H09` is `signals.h07`), runner `run_family2.py` (`--dry-signals`, `--freeze`, `--card`, `--correction`, `--final`). It has its own plan index (`PLAN_HASHES_F2.json`, `"family": 2`, which `ledger.py` and `multiple.py` read), ledger `ledger_step5_f2.duckdb` and inputs `STEP5_INPUTS_F2.json`; the first family's files and ledger are closed. `cut_snapshot.py --inputs tasks/backtests/STEP5_INPUTS_F2.json --out D:/RealityEngine/experiments/step5b_20261226/step5b_development.duckdb` adds results, results meetings and the two-times release table (only rows wholly public by the cut). Luck correction: 26 + 234 + the 56 of 26 December (`STEP5_ROWS_20261226.json`, p read from their ledger) = 316. `book.run_book(stop=...)` and `bookrun.book_stops` report the 8% stop both absolute and against B5 (B5 rebased to the period start); the gate reads the protocol line `BOOK_STOP_BASIS = relative_b5` (Owner, 26 Dec: 8% behind B5 from the ratio's peak since start; portfolio limit unchanged) and the freeze refuses a missing, `OPEN` or unknown value (`gates.py`, `step5.py`). Second-family avoid cohorts carry no cost or tax in per-event figures either (`evaluate.py`). `--final CARD` spends the permission, writes one 2026 row and prints nothing. Test: `reality_engine/tests/test_harness_step5_family2.py` (made-up data). Development run (26 Dec, frozen at 0fe442c49): 1 of 26 passes (`H09|U_10cr_all|20`, in-sample), table in `tasks/backtests/STEP5_FAMILY2_RESULTS_2026-12-26.md`; 2026 not read. Monthly p of this family = the larger of the registered Newey-West p and a null-imposed wild bootstrap over months (`inference.py` `wild_p`, wired through `step5.py`, `evaluate.py`, `ledger.py`, `multiple.py`; 99,999 draws; rows store `p_registered`, `p_wild`, `p`), because the registered t over-rejected on noise; its size and power on made-up noise come from `calibrate.py` (`python -m reality_engine.harness.calibrate <H01_60|H06|H09_20|H09_60>`) (all four within 6.5% at 5% and 1.6% at 1%; 80% power needs about 1.5 to 2.0% excess a month at p 0.05, 2.8 to 3.5% at 0.10/316). `H01_v3`'s placebo takes matched companies of the same entry day and turnover third with no results release in the 10 sessions to the open and none pending that day; fewer than 5 controls gives none, and above 20% such events the variant is insufficient. Independent check, repaired 26 Dec: placebo events and controls pair after admission per draw (exactly as many events, drawn blind to returns from seed 20261225, stream 1; observed = median of the paired means); the controls of an open `H06_v2` block stop at the period end too; an `H06_v2` block belongs to a period by the cap known at its start and is closed at the period end if still open; no block starts after its meeting day; controls read only the latest notice per issuer-quarter; `calibrate.py` takes membership and admission from `Market.rows`; avoid cards need fit AND tune sufficient (registered in the family protocol).
  `build_flow_snapshot` still defaults to
  `truth_2026-11-04` and needs `--truth`.
  The reality-data server does the same (3 Dec): `plugins/reality-data/server/core.py` `_cached_snapshot_path` serves the
  newest snapshot that holds `security_master`, so `resolve` no longer fails on the prices-only file. Test:
  `plugins/reality-data/tests/test_snapshot_choice.py`.
- **Snapshot raw inputs (T-211, 5 Dec).** `build_truth_snapshot.build` stops before writing when
  `missing_raw_inputs()` finds no file for `raw_market/masters/{bse_scrips_*.json, nse_EQUITY_L.csv,
  nse_SME_EQUITY_L.csv}`, `nse_corpact_sme/*.json` or `bse_corpact/*.json`. Raw lives on Drive, so restore these
  first (`gdrive:InfoDiffusion_archive/msi_raw/raw/raw_market/<folder>`); an empty corporate-action folder would
  otherwise build unadjusted SME/BSE-only prices with no error. Test: `reality_engine/tests/test_truth_snapshot_raw_guard.py`.
- Rebuild only what changed: one build part, one company (`python -m reality_engine.pilot3.build --part kpi --symbols KEC`); under a profile (`--profile <json>`, T-056) `--symbols` limits every part, so the same command builds one company of the profile; extraction cached by document hash + extractor version.
- Fixed check pages per extractor run in seconds (`python -m reality_engine.pilot3.checkpages run`: 314 pages, about 6 s); a fix round is `pytest reality_engine/tests -q -k pilot3 -m "not slow"`.
- The full rebuild and integration tests (marked `slow`, `-m slow`) run once, at merge. Heavy test suites run one file per process under a RAM cap.

## 10. Prove by sector sample, not company by company
- About 20 template questions per sector run as SQL against every company in it; empty or failing results are the gap
  list. Hand-read only a random sample per sector. The pilot's hand-read grade stays the reference.

## 11. Workers
- **Current worker pick: `tasks/RULINGS.md` (Models and keys)** (skill `model-ladder`), briefed exactly as below. No worker model outside RULINGS without asking Owner.
- Brief a DeepSeek worker only with its evidence gathered: defect rows and ids, file / function / line, table columns,
  fast check command (project rule, `tasks/RULINGS.md`). One long-lived worker per track; parallel workers only on
  disjoint files.

## 12. Identity before extraction (T-093, 6 Nov 2026)
- Every document gets one `doc_identity` verdict before a page is extracted: `ok`, `set_aside`, `unknown` (text too
  thin), `on_drive` (archive only, not downloaded) or `not_held`; one column and reason each for company, fiscal year,
  type and date (`reality_engine/pilot3/doc_identity.py`). No model call.
- `resolve_file` reads a sha-to-path index built once over the raw store's sha-named folders
  (`docs_collect.SHA_DIRS`) plus the Drive index kept by `reality_engine/toolbelt/drive_fetch.py`; a row only in the
  archive is `on_drive`, and only a bounded sample (at most 50 files) is ever downloaded.
- A raw file may live only on Drive (T-102): a build step asks `reality_engine/raw_store.py` (`exists`/`walk`/`glob`/
  `subdirs` to see it, `local`/`prefetch` to read it), never `Path.is_file()` alone, and treats a file neither local
  nor in the T-102 manifest as missing.
- A failure is set aside by the flag, never deleted: `docs_collect.collect(..., set_aside={sha,...})` skips that file,
  and `registry.build_doc` leaves out every `doc_identity.doc_key` whose verdict is `set_aside` (`doc_key` is the
  sha256, else `corp:<corporate_documents.id>`).
- Checks, each tested on hand-read pages: a first-page name miss re-reads the whole file (auditor's-report pages for a
  late name, ISIN prefix / scrip code for a former name); annual reports and results are checked against the record's
  fiscal year; the type is the first-page text (a newspaper clipping or a meeting notice is not an annual report, a
  transcript under the BSE "Investor Presentation" category still is); the date is `bse_dissem_ts`, then
  `publication_date`, and `doc_date` equal to the crawl date with no BSE/PIT field is flagged `crawl_date`.
- A 1-3 page web-link letter or a 1-page notification that the transcript is on the website is a refetch candidate:
  its `type_reason` starts `cover_letter:`, `linked_url` holds the http(s) link printed on the page, and
  `duplicate_of` holds the lowest `corporate_documents.id` when another row of the same company shares the sha256
  (the build reads that file once; cross-symbol hashes, an equity and its listed debt, are counted but not linked).
- Score and check:
  ```bash
  python -m reality_engine.pilot3.doc_identity_eval tasks/dsh_tasks/doc_identity_gold.jsonl   # 20 of 20, 6 Nov 2026
  python -m pytest reality_engine/tests/test_pilot3_doc_identity.py -q                       # 21 passed
  python -m reality_engine.scripts.doc_identity_scan --symbols KEC,INFY --processes 6        # report + CSV; default D:\RealityEngine\reports, --report-dir .tmp/idreports in a workspace-write sandbox
  ```


## 13. Independent row checks (T-113, 8 Nov 2026; standing rule in `tasks/RULINGS.md`)
- The worker that wrote an extractor never checks it. Every `guidance` and `kpi_series` row is judged by
  `reality_engine/pilot3/row_checks.py`, which shares no code or word list with the extractors: its own number
  reader, its own label vocabulary (`reality_engine/pilot3/row_checks_vocab.yaml`, kept out of `lexicon/`), its own
  period arithmetic. It opens the build read-only (a WAL database in a directory the process cannot write is opened
  `immutable=1` when no `-wal` exists) and writes `row_check` (one verdict per row) and `row_check_fail` (one line
  per failed check, `hard` 1/0) to a separate database.
- Verdicts: `verified` (every applicable check passed; round 10: a kpi row must also be pinned by an independent
  second source — another document or the filed statements — except an `xbrl_segment` row, which IS the filing),
  `unverified` (nothing failed but something is not pinned: served with that label),
  `quarantined` (a hard check failed: never served). When unsure, an extractor writes no row.
- Hard checks: quote on the cited page; value present in the quote; a label of the metric in the quote (or, soft, in
  the 3,000 characters before it); no other metric's label between the row's label and its number, and no other
  metric named in the number's clause when the row's own is absent (`label_foreign`; a word that is also one of the
  row's own weak labels is not foreign, so "domestic sales" is a volume, not revenue); a listed order ("Gross NPA
  and Net NPA stood at a% and b% ... as against c% and d%") puts the number in the row's place (`list_order`, only
  when at least as many values as labels are printed: "revenue and order intake ... 1,550 crore" quoted up to its
  first value is not a list); a change ("reduction of 145 KT") is not stored as a level (`delta_value`); the metric
  fits the company's sector family; plausible bounds; a reported figure's period had ended when it was known; a
  guidance row has a number, a forward word, no system / industry / GDP wording near the number, no realised figure
  ("we grew at 12%" -> `past_figure`), and a target period that had not ended when said; the filed statements agree
  on revenue / PAT (`fin_conflict`; a filed value of 0 or below is never a witness, so a period whose only filed
  figures are 0 is "no filed figure", not a conflict; round 9: a filed line whose `unit` text names a scale
  ("₹ in mn", "rs lakh", "rs billion") is read at that scale even when the store left `scale` at 1 — the printed
  unit is the document's own word — an ambiguous unit text naming two scales is no witness, and a filed value below
  Rs 1 crore never witnesses revenue / PAT for a company whose other filed revenue is above Rs 100 crore; the
  dev-store rows this repairs are reported upstream, not fixed here); `net_cash_sign` (a `net_debt` row whose words say "net cash"
  / "cash surplus" / "net cash positive" while the value is stored positive, or "net debt" while the value is stored
  negative and the quote prints neither a minus, a bracket nor the word "minus": the sign is the opposite of the
  words); `page_unit` (the nearest scale declaration above the number on the same page — "All amounts are in million
  of Indian Rupees", "(Rs. in Mn)", "(₹ Million)", "(in Crores)", "Rs. lakh" — names a scale other than the row's
  unit; the quote's own scale word at the number wins, and a declaration in another currency does not judge a row
  printed in dollars on the same page). T-113 A added `part_not_total` (dimension `total` but the amount is under 15% of
  the filed figure of the same family: revenue against filed revenue, PAT against filed PAT, order against filed
  revenue, USD revenue against the median of the company's other USD revenue rows of the period), `period_word`
  (the number's sentence names 9M / nine months / YTD / H1 / half year / Q1-Q4 and the row's `fiscal_period` holds
  another; a comparative phrase such as "over Q1 FY26" and table/chart quotes do not count; round 8 adds a
  cumulative phrase in the number's own clause before or just after it — "up-to-date", "till date", "to date",
  "so far", "cumulative", "since April", "during the year so far" — as a conflict with a `Q` row, so a YTD capex
  stored as one quarter is caught), and `currency` (the
  label-to-number span prints another currency than the row's unit: the nearest marker before the number decides,
  so "$ 6,724 $ 5,176" is USD and "Rs 2,050 crore ($ 246 million)" is INR at the rupee number; the corpus's
  backtick rupee glyph counts as INR), `target_frame` (guidance: the number's sentence frames it as medium/long term
  or a CAGR while the target is one fiscal year; a frame about the past, "has been our CAGR", is not the target's)
  and `target_year` (guidance: the sentence prints a fiscal year or year range that is not the target's year;
  "22-24%" is a percentage, not a year, and a range counts only with an FY prefix, a four-digit end or consecutive
  years).
- Soft: scaled value, several numbers in a table quote whose column the printed header does not pin (T-198: a
  header naming the row's own period at the value's position pins the column, so the row is not `multi_number`),
  disagreeing independent sources (`cross_doc`, another
  document AND another wording; a deck table copied into the next deck is one source), `variant` (a PAT / EBITDA /
  revenue / net-debt figure, or a margin / ratio, labelled adjusted / before exceptional / excluding / excl. / ex- /
  pre Ind AS / post Ind AS / of which / per ... unless the metric name says so; round 8 extends it beyond
  revenue / PAT / EBITDA, and when a foreign metric's label sits inside such a qualifier phrase — "EBITDA pre Ind AS
  & excl. other income" — that is a variant, not a hard `label_conflict`; round 9 normalises the Ind AS spelling
  before matching, so a qualifier glued to digits or in brackets is still a variant: "pre IndAS116",
  "pre-Ind AS 116", "pre IND-AS", "post IndAS116", "ex-IndAS"), `same_doc_conflict` (two rows of the same
  company / metric / scope / period from the SAME document disagree by more than 1.5% after scale — a filed figure
  that matches one of them arbitrates, and a variant row is exempt), `question_next` (the quote's speaker could not
  be found and the sentence right after the number asks a question: at most unverified, never a quarantine),
  `entity_mismatch` (dimension and entity name two different non-symbol subsidiaries), `dimension_word` (a total row
  whose quote names a segment word from the company's own non-total dimensions or a capitalised noun phrase in the
  60 characters before its label: "Aluminium Business EBITDA", "Renewables ... Revenues"; a window that holds the
  metric's own full name before its abbreviation, "Return on Average Equity (ROE)", is not a segment), missing
  vocabulary or page text, unknown sector, a weak or pre-quote label, `not_pinned` (guidance: one or more of the
  five verified conditions below is missing, with the letters in the why), `scope_word` (kpi: a total row whose
  label-to-number span names a part scope: per store/unit/tonne, facility, plant, project, maintenance, segment,
  division, international, domestic, mix, share, contribution, of revenue/sales, excluding, ex-).  A row carrying
  `label_weak` or `variant` is never `verified`, even when corroborated: corroboration proves the number is printed
  twice, not that the wording names this metric or that a variant is the plain line (round 9).
- **T-198 (12 Nov 2026): a label's own qualifier is not a conflict; cross-document witnesses are like-for-like.**
  (1) `qualifier_of` / `label_span` (module-level in `row_checks.py`): a metric label owns the qualifier it carries —
  the bracket right after it ("EBITDA (before Forex and Other Income)", "Revenue (net of GST)") or the before /
  after / excluding / ex- / net of / including / adjusted phrase that follows it, run to its own clause (a comma, a
  semicolon, a sentence break, a bullet or the first number; at most 8 content words; a finite verb before two
  content words means the words are prose, not a definition — "net debt after investments is at US$ 133"). A
  foreign metric's label inside that span is the definition's own words ("other income", "R&D", "L1") and is never
  a `label_conflict`; a foreign label outside it, between the label and the number, still is ("EBITDA / Other
  income 120 / 1,792" stays quarantined). `check_label` and `check_nearer_label` both mask the extended span.
  (2) `definition_key` normalises the qualifier to a comparable key ("before:forex,income,other", "before:d,r",
  "net_of:gst", empty for the plain line) from the printed label — the quote first, the row's stored `raw_label`
  when the quote cuts it. `cross_doc` groups compare same company, metric, dimension, period, entity, basis AND
  definition key, so a row of another definition ("EBITDA before R&D" 8,148) never witnesses this one, and a
  `derived_cumulative_v1` row is never a cross-document witness at all. Each verdict carries the key in
  `row_check.definition`. (3) `multi_number` no longer fails a table/chart row whose value sits in the column its
  own period heads: `column_pinned` reads the printed header run above the row from the page text, maps the row's
  values to the header cells in order and requires the row's `fiscal_period` to name the header at the value's
  position; a value taken from a YoY/QoQ column or a row whose cells do not line up (a printed n/a) is still not
  pinned. A pinned row may also witness another document. The check reads the page's own header, never the
  extractor's parsed table (the checker still shares nothing with the extractors).
  Measured on copies of two stores (same starting copy, HEAD checker vs this one; `.tmp/T-198_DIFF.md`): aurobindo
  **45 of 707 verdicts moved** (all quarantined -> unverified; every one keeps its soft checks and carries its
  qualifier key), pilot10 **10 of 6,728 (0.15%)** (8 unverified -> verified as a cross-definition disagreement
  disappears, 2 verified -> unverified where a definition's only witness was a plain-line row). **No row moves
  quarantined -> verified on either store.** `pilot3_fact` (same ticket, `plugins/reality-data/server/
  lookups_pilot3.py`): when the served figure is derived and the company's own KPI row exists for the same metric,
  period and basis (any check status, quarantined included), the reply now carries `company_stated` {value, unit,
  scale_word, period, basis, definition, source, known_at, check_status, why_not_preferred} and `why_this_one`
  names it, so a derived figure is never called "the preferred" one without the company's own figure beside it.
- Guidance is `verified` only when ALL of these hold, else soft `not_pinned` with the missing letter(s): (a) a strong
  label of the row's own metric within 45 chars of the number, in the same sentence; (b) no part-scope word between
  that label and the number or right after the number (per showroom/store/unit/tonne unless the metric is per-unit;
  facility, plant, project, maintenance, segment, division, international, domestic, mix, share, contribution, of
  revenue/sales unless the metric is a ratio of that; excluding, ex-); (c) a forward word in the same sentence;
  (d) the target period is stated in the sentence, or the sentence says this/next/full year (or "for the year") and
  the document date gives it; (e) not a reported actual ("was", "stood at", "delivered", "reported", "for the
  quarter/9M ended" governing the number).  KPI keeps its logic with (b) as soft `scope_word` on total rows.
- Run:
  ```bash
  python -m reality_engine.pilot3.row_checks --db D:/RealityEngine/pilot10/pilot10.db --out <verdicts.db> \
      --profile tasks/night_loop/pilot10_profile.json --report .tmp/rc_report --sample 20 --seed 81108 --status verified
  ```
  7.6 s for 6,149 rows on the v2 dev copy (`pilot10/scratch/t113_p10_v2.db`, read-only; round 8: **11.1-11.3 s**,
  still under the 15 s accept). `--report DIR` writes
  `row_checks_summary.csv` (status counts by metric x sector x document type x extractor rule) and the sample TSV
  (id, symbol, metric, dimension, period, value, unit, quote, fails) for the human read; `--tables guidance` runs a
  database without `kpi_series`.
- Measured 8 Nov 2026, round 3 (out-of-pilot generalisation; companies ALKEM, TEJASNET, PIDILITIND, UFLEX,
  KALYANKJIL, ASHOKA; 1,365 guidance rows from an older extractor, four of six sectors unknown, no `kpi_series` and
  no filed tables): **99 verified / 907 unverified / 359 quarantined -> 80 / 882 / 403**. Reading the seeded
  40-row samples before the fixes: of 40 verified, **21 were not a correct forward target** (gross margin stored as
  EBITDA 3, a reported quarter figure 1, capex-% of revenue / order-book share / revenue-mix share / spending-%
  worded as `revenue_growth` 6, per-showroom / project / maintenance amounts stored as company capex 4, a delta
  stored as a level 1, a wrong fiscal year or a CAGR / medium-term frame stored as one FY 5, a preference-share
  coupon as `interest_cost` 1). Of 40 quarantined, 4 were right: two `label_foreign` on the word "mix" (121, 1214),
  one `third_party` because "repo" matched inside "report" (522), one `label_conflict` on a growth row with an
  earlier revenue mention (1069). The fixes changed 61 rows (9 verified->quarantined, 11 verified->unverified, 38
  unverified->quarantined, 2 quarantined->unverified, 1 quarantined->verified 522); of the original verified sample
  10 changed and all 10 were wrong. Rules: `target_frame` and `target_year` above; "gross margin" is its own metric,
  not an `ebitda_margin` label (3 wrong rows unverified); a denominator no longer hides the metric's own name ("17%
  of EBITDA margin" keeps its label, "2-3% of revenue" does not); `delta_value` reads "improve by" and checks every
  occurrence (the BAJFINANCE opex 25-40 bps rows are improvements, not levels); `list_order` ignores delta and glued
  ("Q2") numbers; `third_party` "repo" is word-bounded. Residual wrong rows still verified: a reported quarter (16),
  capex %-of-revenue worded as growth (723, 193), per-facility and maintenance capex (147, 769, 783), a project
  margin (1045), a preference-share coupon (664), "for 2021" (964); 121/1214 (`label_foreign` "mix") and 1069 stay
  wrongly quarantined. On the pilot dev databases the change is small: v2 guidance 47/24/35 -> 43/24/39 and agy
  30/22/14 -> 27/21/18 (six genuine catches: BAJFINANCE opex improvements, HINDALCO cost delta, ETERNAL 60% CAGR,
  SBILIFE long-term), kpi unchanged 4,193/1,493/357; all six v2 and seven Gemini known-wrong rows stay quarantined.
  Round 2 unchanged: `currency` 12, `dimension_word` 7 (soft), `list_order` 53, `part_not_total` 83, `period_word` 3,
  `variant` 81 (soft), `entity_mismatch` 36 (soft).
- Measured 8 Nov 2026, round 4 (verified as a high bar; same unseen6 database): **80 verified / 882 unverified /
  403 quarantined -> 12 / 946 / 407**. Reading the fresh seed-4 samples: unseen6 has only 12 verified left, **7 right
  and 5 wrong** (173 and 193 store a past "increased sales investment by 21%/23%" as revenue growth; 237 and 186 a
  revenue-mix / order-book share; 990 an EBITDA margin); pilot10 kpi **20 of 20 right** (several `multi_number` rows
  corroborated by a second source). 68 previously verified unseen6 rows became unverified; of 15 re-read, 7 were
  wrong rows the gate correctly unpinned and 8 were right-ish but not provable from the quote alone (label 50-75
  chars away, period not stated, "Q4" without a year); 265 (label at 60 chars) and 80 (bare Q4 + doc date) are
  over-strict on one criterion and stay unverified by design. Pilot dev databases: v2 guidance 43/24/39 ->
  **19/48/39**, kpi 4,193/1,493/357 -> **4,168/1,518/357** (25 rows now carry `scope_word`); agy 27/21/18 ->
  **15/33/18**. Two general bugs the reading exposed and fixed: a sentence break at "Rs." truncated the number's
  sentence, so its forward word and period fell outside it; and "Q3 FY2026" was read as FY20 by the period token,
  which quarantined a correct SUNPHARMA PAT row (45728, verified again). All six v2 and seven Gemini known-wrong rows
  stay quarantined.
- Measured 8 Nov 2026, round 5 (KPI wrong classes; pilot10 v2 and the unseen6 guidance set): v2 kpi
  **4,168/1,518/357 -> 3,851/1,773/419**, v2 guidance 19/48/39 -> **19/46/41**, unseen6 guidance 12/946/407 ->
  **7/934/424**, agy 15/33/18 unchanged. New rules: `multi_number` now applies to ANY quote whose label is followed
  by more than 2 values of the row's unit (1,481 rows; verified only when corroborated, which is what makes the
  pilot10 tables serve as unverified); soft `uncorroborated` for a total revenue / PAT / EBITDA / order row with no
  filed statement and no second source (253); hard `not_company_speaker` for a question, "you said", "I wanted to
  understand", "can you", "could you", "what is", or an Analyst / Moderator speaker line as the last speaker before
  the quote; hard `range_value` when the number is one end of a printed range ("5 to 6000"; adjacent-number rule, so
  "FY26 to 7.54%" and negative comparisons are not ranges); hard `unit_kind` for a days row with no days word next
  to the number, and a percent row with no % / per cent / bps unless its label names the ratio ("EBITDA Margins 7.1"
  and "Annualised ROA 4.5" are table cells with the unit in the label; "Annualised loan loss 2.05" is not). The
  guidance read from round 4 is now hard too: another metric's strong label nearer the number than the row's own
  (within 45 chars, denominators excluded) and a past-tense verb governing the number (`increased ... by 21%`)
  quarantine. Reading the fresh seed-5 samples: **pilot10 kpi 20 of 20 right** (XBRL segment rows, margins, CRAR,
  PAT, NWC days, per-share values) and **all 7 verified unseen6 guidance rows right**. False-positive passes the
  reading exposed and fixed: `range_value` first fired 21 times, on "FY26 to 7.54%" and on negative comparisons;
  `unit_kind` first quarantined ~95 correct table cells until the label-naming-the-ratio rule; `not_company_speaker`
  first quarantined a KEC answer because "moderator" appeared 250 chars earlier, so only the last speaker label
  counts. All six v2 and seven Gemini known-wrong rows stay quarantined; the NPA list rows are now unverified (four
  values in one sentence, no second source), never quarantined.
- Measured 8 Nov 2026, round 6 (independent corroboration and structural analyst detection): v2 kpi
  **3,851/1,773/419 -> 3,851/1,746/446**; v2 guidance 19/46/41, unseen6 7/934/424 and agy 15/33/18 unchanged.
  `multi_number` corroboration is now independent of column reading: only a filed figure or a source quote that is
  single-valued for the label (at most one value of the unit after the label) corroborates a multi-column row; two
  multi-column quotes agreeing do not, and `cross_doc` witnesses must be single-valued too (the UFLEX
  "10.3% 10.2% ... +62bps" pair no longer verifies; a table then serves as unverified unless another document prints
  one number). Analyst detection is structural on transcripts: the speaker turn containing the quote (name line
  "Name:" / "Name -") must be in the document's management list (role lines and participant headings on the first
  four pages) or answer the question just before, else hard `not_company_speaker`; "trying to understand",
  "my question" and "just wanted to" join the phrase list. Reading: the TEJASNET "net cash balance ... just trying
  to understand how" row is quarantined, and the 33 remaining speaker quarantines on pilot10 v2 are analyst turns
  (User6 Shah, Amit, Arafat Saiyed, User2 Kishore, Sudeep Bora, Nipun Khemka, Shreya Shivani, Shubhranshu Mishra,
  Kunal Shah, Bharat Shah), including the "leverage was 4.9x" row that round 5 had verified; a first pass
  quarantined 2,353 rows because a "Name:" line on a deck page was read as a speaker turn, so the structural check
  is transcript-only with a readable participant list, and the list scan reads role lines ("MANAGEMENT: MR. VIMAL
  KEJRIWAL – MANAGING DIRECTOR") instead of losing names at a line break. All six v2 and seven Gemini known-wrong
  rows stay quarantined; guidance results are unchanged. (The round-6 open case 45254 is closed: SBILIFE FY25 PAT
  is 24.1 bn, FY24 18.9, so that row was right.)
- Measured 8 Nov 2026, round 7 (disagreement, witness validity, history and scale): v2 kpi
  **3,851/1,746/446 -> 3,709/1,888/446** in about 12 s; v2 guidance 19/46/41, unseen6 7/934/424 and agy 15/33/18
  unchanged. Four rules: (1) any independent witness more than 1.5% away for the same key makes both sides
  unverified (`cross_doc`, 1,157 rows; the KALYANKJIL 33,818 mn / 5,486 mn pair no longer verifies); (2) a witness
  counts only when its own row passes every hard check and is not multi_number (the ASHOKA "Profit After Tax 72.0
  134.7 -47% 34.2" row is not corroborated by the single-valued "Profit After Tax of 34.2 crore in Q3 FY23" row,
  because that witness fails its own `period_word`; the hidden-build witness could not be inspected, so the exact
  sentences are pinned in the test); (3) a quote with more than 5 values of the unit after the label
  (`history_row`, 247) and (4) an amount below 10 in `inr_mn` / `inr_cr` on a total capex / revenue / PAT / EBITDA /
  net-debt / order row (`scale_doubt`, 12) verify only on a filed figure. Reading the fresh seed-7 pilot10 kpi
  sample: **20 of 20 right** after checking each figure against sibling rows — 42113 AUM 353,765 is the standalone
  AUM (the consolidated 484,477 rows carry basis `consolidated`), 45457 SBILIFE APE 99.2 is the H1FY26 column and
  45456 NBP 121.7 the same column on the same slide, 41354 KEC 5.2% is standalone against 7.0% consolidated, and
  44079 HINDALCO gross debt 63,330 is the Q1FY26 column of a four-value history. All six v2 and seven Gemini
  known-wrong rows stay quarantined.
- Measured 8 Nov 2026, round 8 (four defects from the Opus read plus four hidden-hold-out additions), same two dev
  dbs: unseen6 1,152 rows **kpi 124/734/118 -> 93/711/172**, guidance 8/110/58 -> **8/111/57**; pilot10 v2 6,149
  rows **kpi 3,709/1,888/446 -> 3,534/2,072/437**, guidance 19/46/41 unchanged, in **11.1-11.3 s** (accept < 15 s).
  Ticket rows: 24 ALKEM +19 bn net cash -> `net_cash_sign`, 985 ASHOKA "capex for up-to-date" Q2 -> `period_word`,
  245 TEJASNET analyst -> `not_company_speaker`; all three quarantined (24 was verified, 985 and 245 too). The
  speaker line for 245 is on page 9 and the quote starts on page 10, so `speaker_turn` now reads one page back;
  when no speaker is found a question in the sentence after the number is soft `question_next` (0 hits on both dbs,
  always caught as unverified rather than quarantined). The previous-page fallback exposed prose lines that look
  like a speaker ("Coming to the order book status", "Some of the key highlights include"), so a speaker label must
  be a person / role: this removed 4 false quarantines on unseen6 and 9 on v2 (e.g. Paresh Mehta's EBITDA margin
  8.4%, INFY headcount 332,000), none of them an analyst. `net_cash_sign` fires twice on unseen6 (ALKEM net cash
  +19 bn, rows 13 and 24) and zero times on v2: HINDALCO "net debt is minus INR6,000 crores" stored -6,000 is
  right once the word "minus" counts as a printed sign. `page_unit`: 54 unseen6 quarantines (UFLEX / ASHOKA pages
  declaring "(` in lakhs)" / "(rs. in lacs)" while the row says `inr_cr`; 10 read, all a wrong scale, e.g.
  1,466,251 `inr_cr` where the page's lakh figure is 14,662 cr) and 6 v2 rows (BAJFINANCE PAT 19,332 crore stored
  `inr_mn` on a "₹ in crore" page, all already quarantined); a declaration in another currency does not judge a
  dollar row on the same page (INFY USD revenue rows stopped being false positives). `same_doc_conflict` is soft:
  473 rows on unseen6 and 795 on v2; the pairs read are genuine same-document disagreements (ALKEM revenue
  30,409.1 `inr_cr` vs 86,967 `inr_mn`, ALKEM EBITDA margin 14.4% vs 61.9%, KEC press release EBITDA 430 vs 308,
  margins 7.1 / 6.2 / 7.0 / 5.6, HINDALCO EBITDA/t 1,467 vs 2,331); 28 unseen6 and 156 v2 verified rows became
  unverified because of it, and a filed figure that matches one side arbitrates the pair. Variant words extended to
  net debt and every margin / ratio: 7 kpi + 1 guidance rows on unseen6, 111 kpi + 1 guidance on v2; the 35 newly
  failing v2 rows read are all genuine ("before one-time actions", "Adjusted return on average equity", "leverage
  ratio (Adjusted Net Debt / TTM Adjusted EBITDA)"), "as per" is not a per-unit variant, and a foreign label inside
  the qualifier phrase changes a hard `label_conflict` into the soft variant. A filed value of 0 or below is never
  a witness: 627 non-positive `fin_annual_line` values on unseen6 and 463 on v2, but **0** quarantines removed on
  either db (no kpi key's only filed figures were non-positive). Bare "leverage" is now a weak label of
  `net_debt_to_ebitda`, not a strong one: v2 `label_weak` 49 -> 96 (the 48 new BAJFINANCE / HINDALCO "Leverage
  ratio ..." rows serve unverified, and 5 "leverage ratio at 3.5x and liquidity ..." rows moved hard
  `label_foreign` -> soft label_weak). `question_next` 0 hits on both dbs.
- Measured 8 Nov 2026, round 9 (same two dev dbs; round-8 verdicts -> round 9): unseen6 unchanged **93/711/172** kpi
  and 8/111/57 guidance; pilot10 v2 kpi **3,534/2,072/437 -> 3,527/2,079/437**, guidance 19/46/41 unchanged, in
  11.1 s. Four rules. (1) `label_weak` and `variant` never verify even when corroborated: **7 v2 rows moved
  verified -> unverified** (HINDALCO `net_debt_to_ebitda` "leverage ratio at 3.7x" 44121/44139/44149, "Net Leverage
  Ratio 4.1" 44305/44340, MARUTI `export_volumes` 46034/46061), 0 on unseen6; no variant row was verified before, so
  that half moves 0. (2) The Ind AS qualifier is normalised before matching, so "pre IndAS116", "pre-Ind AS 116",
  "pre IND-AS", "post IndAS116" and "ex-IndAS" count (`EBITDA margin (pre IndAS116) at 19.7%` is pinned by a test);
  the dev dbs hold none, so variant stays 1 guidance + 7 kpi on unseen6 and 1 + 111 on v2. (3) A filed line whose
  `unit` names a scale is read at that scale even when `scale` is 1, and a filed value below Rs 1 crore never
  witnesses revenue / PAT for a company whose other filed revenue is above Rs 100 crore: 93 unseen6 + 11 v2
  `fin_annual_line` rows had the disagreement (fixed at the store by T-115, round 10 below);
  30 unseen6 and 4 v2 witness rows get the printed scale (ALKEM FY26 revenue 106,342 "₹ in mn" -> ₹10,634 cr,
  ASHOKA FY24 revenue 979,846 "rs lakh" -> ₹9,798 cr, SBILIFE FY26 PAT 24.7 "rs bn" -> ₹2,470 cr, SUNPHARMA FY26 PAT
  115 "₹ billion" -> ₹11,500 cr), changing 12 unseen6 and 3 v2 witness keys; the sub-crore rule drops 2 KEC Q1FY27
  PAT values (₹52 lakh) on v2 and none on unseen6. **0 fin_conflict quarantines go away** (p10 stays 151, unseen6 0)
  and no other verdict moves: the correct quarter-view rows already witnessed these keys, so the repair protects
  future builds rather than changing these two dbs.
- Measured 8 Nov 2026, round 10 (T-113 checker; same two dev dbs): a hidden read of six unseen companies split the
  wrong verified kpi rows into six general classes and showed the flag that carries the signal - `corroborated`
  rows 15 of 16 right, uncorroborated 12 of 24. So a kpi row is `verified` only when `corroborated` is true
  (another independent document agrees, or a filed statement pins it); the only exemption is `xbrl_segment`, which
  IS the filing. An uncorroborated row that passes every check becomes `unverified` with soft `single_source`. Six
  new checks, hard where the row is wrong for sure and soft where a reader must look: hard `footnote_note` (a
  footnote marker between the metric's label and the number, with a note phrase before it: "Net Debt *Includes
  investments in liquid funds and FDs of INR 3,165 crores" stores the note's number), soft `projection` (a rating
  rationale page plus a projection phrase in the number's sentence, or a fiscal year later than the row's own within
  45 characters after the number), hard `regulated_rate` ("return on equity" with a regulator / tariff / allowed /
  normative word in the number's sentence: a regulated utility's permitted rate, not the company's earned ratio),
  soft `segment_scope` (a total row whose label-to-number clause names a segment: the company's own non-total
  dimension word or a "<qualifier> business / vertical / segment / division / arm / subsidiary / franchise /
  portfolio" phrase, the metric's own name exempt), hard `label_conflict` from the round-3 nearer-label rule, now
  applied to kpi rows (a foreign metric's label nearer the number than the row's own: "gross debt ... a cash of INR
  3,165 crores"), and soft `past_level` (the number's sentence names an earlier fiscal year or frames a past level,
  "had almost neared"; table / chart quotes are exempt because their years are column headers). The nearer-label
  rule compares labels on the row's own side of the number and masks denominator phrases, so "AUM 7,984 crore and
  PAT by 50%" and "EBITDA margin (as a % of NOV)" do not conflict; a printed list keeps its place test, and a list
  cut after its first value ("Gross NPA and Net NPA ... stood at 1.24%") is not a conflict. `cash_balance` gains
  "cash (of|at|stood)" as a strong label (`row_checks_vocab.yaml`) so the nearer cash label is caught. Measured on
  `pilot10/scratch/t113_p10_v2.db` (6,149 rows): kpi **3,527 / 2,079 / 437 -> 2,298 / 3,293 / 452**, guidance
  **19 / 46 / 41 unchanged**; verified kpi = 1,334 `xbrl_segment` + 964 corroborated, **0 uncorroborated**. On
  unseen6 (`scratchpad/ho/u6_eval.db`, 1,152 rows): kpi **93 / 711 / 172 -> 38 / 765 / 173**, guidance 8 / 111 / 57
  unchanged. New-check hits, p10 / unseen6: `single_source` 1,207 / 54, `segment_scope` 114 / 0, `label_conflict`
  kpi 19 / 3 (2 / 1 before), `projection` 8 / 0, `past_level` 2 / 2, `footnote_note` 0 / 0, `regulated_rate` 0 / 0
  (neither dev db holds a footnote-note or a regulated-utility row; the tests pin both). Read hits: `segment_scope`
  catches HINDALCO "Aluminium Business EBITDA" stored as total EBITDA, KEC "order book from this particular
  segment", BAJFINANCE "PAT per cross sell franchise" stored as PAT; it also unverifies a total whose quote merely
  lists its segments ("across T&D, Civil, Renewables ...") - soft, by design. `label_conflict` catches HDFCBANK
  CASA deposits stored in `casa` (a percentage metric) with the amount, the BAJFINANCE deposits comparative stored
  as AUM, and KEC revenue stored as order book; the list-head rows ("Gross NPA and Net NPA ... 1.24%"), "net cash
  balance" and the "13.49 million" persistency fragment no longer fire. `projection` flags 8 BAJFINANCE FY25 rows
  whose quote prints "in FY26". The checker takes **11.8-13.7 s** on p10 warm (median 12.0 s over six runs; HEAD
  before this round: 12.8-13.2 s on the same machine; up to 17.2 s when the page cache is cold) and 3.2 s on
  unseen6; the page-squash cache pays for the new checks. Every verified kpi row on both dev dbs is corroborated or
  `xbrl_segment` (0 violations).
- Measured 8 Nov 2026, round 10 / store fix (T-115: `reality_engine/pilot3/stores.py`, `_unit` and the
  `_fy_label` / `_quote_fy` / `_amount_key` / `_annual_rows` split of `build_annual`; test
  `reality_engine/tests/test_pilot3_stores_annual_units.py`): a unit text now keeps its printed scale - mn / million /
  "₹ in mn" / "` mn" / rs mn -> `inr_million` 1e6, lakh / lacs / "rs. in lacs" -> `inr_lakh` 1e5, crore / cr ->
  `inr_crore`, billion / bn -> `inr_billion` 1e9, thousand / "'000" -> `inr_thousand` 1e3, paise -> `inr` 0.01;
  percentage -> pct, times / x / ratio -> ratio - while a text naming two scales is `unknown` with scale 1 and an
  unrecognised text keeps its raw unit. A quote that prints exactly one fiscal year ("FY 2021-22 ...", "... FY2024",
  "FY 2025-26", "FY'20") beside this row's own printed number is that column's year and replaces `ar_facts.period`
  (the report's year); two or more years, no year, or a quote that does not print this value keeps the stored period.
  Rows identical in (isin, year, basis, line, rupee amount at 0.1 %, document) collapse to one. Measured: unseen6
  ar_facts rows 407 -> 354, defect-unit rows 98 -> 4 (the four `h` EPS rows; "days" on pilot10 is a duration, not a
  scale), 24 rows changed year (ALKEM 14, UFLEX 8, ASHOKA 2), e.g. ALKEM revenue 1,26,676 "₹ in Mn" FY26 -> FY24 and
  its revenue is now 12,667.6 (FY24) / 12,964.5 (FY25) / 14,712.27 (FY26) crore, one value per year and basis (FY25
  is the same figure printed by two documents); pilot10 122 -> 110 rows, 13 -> 2 defect units, 0 years changed (its
  history rows all sit before the window). Row checks after a stores rebuild **plus `--part preferred`** (the stores
  part resets the preferred windows, so `fin_quarter_current` and the checker need it re-run): unseen6 **93 / 711 /
  172**, fin_conflict 0; pilot10 **3,527 / 2,079 / 437**, fin_conflict 151 and part_not_total 83 - all unchanged
  from round 9 (these are round-9 checker totals: the round-10 checker above gives unseen6 38/765/173 and pilot10
  2,298/3,293/452 on the same rows). Tests **68 passed**, the `stores.py` / test typecheck clean.
- Derived quarters (T-129, 8 Nov): a `kpi_series` row with rule `derived_cumulative_v1` (quote `FY26 242.7 - 9MFY26 185.2`) has no page quote, so `Checker.judge_derived` judges it by its two inputs: verified only when both are verified; `derived_unverified_input` (soft) when one is unverified; `derived_input` (hard) when an input is quarantined, missing or does not difference to the value, when a flow quarter is negative, or when the quarter is larger than its year. Test: `test_a_derived_quarter_is_as_good_as_its_two_inputs`.
- Tests: `python -m pytest reality_engine/tests/test_row_checks.py -q` (72 passed, 12 Nov) builds a tiny fixture
  database from the dev column lists, puts every ticket sentence in page text verbatim, and pins each known-wrong
  and known-right verdict (currency signs both ways, a segment word before a total label, the metric-name guard,
  gross margin as its own metric, the denominator keep rule, "improve by" as a delta, medium-term / CAGR /
  fiscal-year mismatches with their comparative and percentage-range controls, "repo" not matching "report", each
  of the five verified conditions a-e, kpi `scope_word` with the per-unit exemption, the "Rs." abbreviation and a
  four-digit FY year, multi-column `multi_number` for any rule, `not_company_speaker`, `range_value`,
  `uncorroborated` and `unit_kind`, the nearer-foreign-label / past-tense guidance rules, two multi-column quotes
  failing to corroborate each other while a single-valued witness does, speaker turns by management list vs
  analyst name vs answering-a-question, the 1.5% disagreement rule, a witness failing its own hard check, a
  history row that only a filed figure pins, `scale_doubt` with its filed exemption, `net_cash_sign` both signs and
  the printed minus / bracket / "minus" controls, a cumulative capex stored as a quarter, a question starting on
  the previous page, the soft `question_next` fallback, a prose line that is not a speaker, same-document evidence
  both agreeing and disagreeing (a variant peer exempt), a zero filed figure as no witness, the page-unit
  declarations and their currency and quote-unit exemptions, the extended variant words, "as per" not matching,
  bare leverage as a weak label, corroboration failing to verify a weak or variant label, the glued / bracketed
  Ind AS qualifiers, a filed unit that names its own scale, a sub-crore filed value that cannot witness, and round
  10's six classes each with an invented wrong sentence and a right control: the footnote note, the rating-agency
  projection plus a future fiscal year after the number, the tariff's allowed return on equity, a segment named in
  a total row's quote, the nearer cash label, a past level in narrative - plus the single-source rule and its
  `xbrl_segment` exemption), and T-198's fixtures: one label-with-qualifier row per sector ("EBITDA (before Forex
  and Other Income)", "Revenue (net of GST)", "PAT (after exceptional items)", "Net interest margin (excluding
  other income)" - the vocabulary has no net-interest-income metric, so the lender fixture uses the label it does
  name, "Order inflow (including L1)"), a real foreign label outside the qualifier still quarantined, the
  definition key with its prose control, like-for-like cross_doc with the same-definition disagreement control,
  and a table row pinned by its printed header with a growth-column control plus the `pilot3_fact` `company_stated`
  test in `test_pilot3_row_check_serve.py`;
  `python plugins/code-tools/ct.py typecheck reality_engine/pilot3/row_checks.py
  reality_engine/tests/test_row_checks.py` is clean.
- Acceptance is measured, not trusted: Opus reads a fixed random sample of `verified` rows per release (about 60 per
  stratum) on companies the extractor's worker never saw; the hold-out stays outside the repo.
- **Serving (T-113 B).** `python -m reality_engine.pilot3.build --part checks` (last in `all`, after `guidance` and
  `notes`) runs the same checker into a temp file beside the build and copies `row_check` and `row_check_fail` into the
  build in one transaction (`reality_engine/pilot3/build.py`; `row_checks.py` itself is unchanged and still writes its
  own output). A build that holds no `guidance`, or no financial tables, skips only the missing table.
  `pilot3_kpi`, `pilot3_guidance` and the stated-ratio part of `pilot3_ratio` (`plugins/reality-data/server/lookups_pilot3.py`,
  tool text in `server.py`) LEFT JOIN the verdicts by `tbl` + `row_id`: a `quarantined` row is dropped unless the call
  passes `include_quarantined=true`, and every served row carries `check_status` (`verified` / `unverified`, NULL when
  the check part has not judged it) plus `check_note` (the soft checks' names) on an unverified row. An `available` /
  `held_options` / `held_period_dimension` hint still names a metric whose every row is quarantined, and the empty
  reply then says those rows are held but quarantined (`held_quarantined`), so a hide is not read as "not in data"
  (T-165). Any part that
  rewrites `guidance` or `kpi_series` (`guidance`, `kpi`, `extract`; all of them in `all`) first deletes that table's
  verdicts, because a rebuilt row has a new id and an old verdict would hide or label the wrong row: **re-run
  `--part checks` after any kpi or guidance rebuild**. A build without
  `row_check` serves exactly as it did. Measured on the dev copy `D:/RealityEngine/pilot10/scratch/t113_p10_serve.db`
  at round 2, 8 Nov: 7.3 s for the part and 6,149 verdicts — guidance 46 verified / 26 unverified / 34 quarantined,
  kpi 4,249 / 1,422 / 372 (the round-8 checker itself takes 11.1-11.3 s on v2; re-measure the part before quoting
  its time again);
  `kpi('BAJFINANCE','nnpa_pct','FY25')` fell from 8 rows (the 1.18 gross-NPA row among them) to 4,
  `guidance('HDFCBANK')` 3 -> 1 and `guidance('SBILIFE')` 4 -> 2. Tests: `reality_engine/tests/test_pilot3_row_check_serve.py`
  (7 passed, 8 Nov; 8 passed with T-198's `company_stated` test on 12 Nov); `python -m unittest
  plugins/reality-data/tests/test_lookups_pilot3.py` (24 passed, no verdict table).

## 14. Every page gets text; a canary proves it on unseen companies (T-121, 8 Nov 2026)
- A fresh 6-company build (`scratchpad/fresh6/fresh6.db`) has 28,528 pages, 1,720 of them (6%) with no text layer
  (`doc_page.method='needs_ocr'`, under 50 characters) and 130 documents with no text page at all: results 12.6% of
  pages textless, decks 12.6%, announcements 7.5%, annual reports 1.6%, transcripts 0%; older filings are scanned
  more often (2019 11.1%, 2020-21 8.7%, 2022-23 3.8%, 2025-26 1.4%).  OCR existed (`reality_engine/pilot3/ocr.py`)
  but a profile build passed no `--ocr-db`, so those pages were dropped.
- `build --part ocr` now runs inside `all`, before `pages`: it reads every `needs_ocr` page of the profile's
  `pages_db` with CPU RapidOCR into `<out dir>/<stem>_ocr.db` (resumable; `--ocr-max-seconds`, default 540, stops it
  cleanly), and `pages` and `extract` then read that database automatically (an explicit `--ocr-db` is still read
  too).  `ocr.pending` no longer needs the sandbox: a profile build has no loop database and OCRs from pages.db
  alone, and a raw file that is only on Drive is read through `raw_store.local`.
- The canary (`reality_engine/pilot3/doc_canary.py`) keeps a fixed stratified sample: pilot60_history manifest
  documents of companies in NO pilot profile, one cell per document type x filing year 2019-2026, `--per-cell`
  documents (default 3) chosen by a hash of `--seed`.  It runs the same text read (`docs_collect._extract`), OCR of
  every textless page, and the KPI page reader (`kpi.run` over a pages.db of the sample), and writes `canary.csv`
  and `summary.csv` (text pages %, OCR pages, mean OCR confidence, numbers read per page, KPI rows per doc).  A
  later run prints every cell whose text coverage or KPI rows per doc fell by at least 20% against the previous
  summary, so a company's changed document format is a visible drop, not silently missing rows.
  First run (8 Nov 2026, `--per-cell 3 --seed 0`, 47 cells / 140 documents read / 6,539 pages): text coverage
  **98.5%**, OCR 186 pages, mean OCR confidence 0.94-1.00; by type text coverage decks **93.4%** (worst: deck 2019
  85.9%, deck 2020 90.8%, deck 2021 91.3%; per document APOLLOHOSP deck 2021 70.4%), announcements 98.5% (2019
  96.0%), annual reports 99.1%, press releases 99.3% (2025 94.4%), results and transcripts 100%.  KPI rows per
  document: announcements 0.1 (a notice is not a KPI page), transcripts 3.6, results 6.7 (worst cell results 2025
  0.3), press releases 8.8, decks 40.6, annual reports 41.6.  One document could not be fetched (OLAELEC annual
  report 2025, `FileNotFoundError` from Drive) and is counted as an error, not as a drop.
  ```bash
  python -m reality_engine.pilot3.doc_canary --out .tmp/canary --per-cell 3 --seed 0
  python -m pytest reality_engine/tests/test_doc_canary.py -q
  ```

## 15. Frozen hand-labelled regression set (T-122, 8 Nov 2026; the merge gate for every extractor and checker change)
- The rule (Owner, 8 Nov): **every change to an extractor (`kpi.py`, `guidance.py`, `stores.py`) or to the checker
  (`row_checks.py`) runs `regression_set.py score --all` and shows zero FAIL before merge.** A row Opus read as right
  must never become quarantined; a row he read as wrong must never become verified. A fix for one company that
  breaks another shows up here, on every company read so far, not on the one that was fixed.
- `tasks/regression/labels.csv` is the frozen set: **130 rows** (Opus's review, 8 Nov: the worker's 219 included 88
  rows reconstructed from re-seeded samples, not rows Opus actually read, e.g. a right KIMS FY24 PAT labelled wrong;
  those were dropped, and the unsure KIMS FY24 revenue 16,572 too). pilot10 30 right; unseen6 6 wrong; hold6 32
  right / 7 partly / 7 wrong; fresh6 34 right / 4 partly / 11 wrong. Never regenerated; a new hand read appends rows
  (each with the id list it came from).
- A label keys on content, never on the row id (ids change on every rebuild): table, symbol, metric, dimension,
  period, basis, value (and high), unit, `doc_key`, page, and the first 80 characters of the squashed quote.
- Run one set against a built database and its verdict database:
  ```bash
  python -m reality_engine.pilot3.regression_set score --label tasks/regression/labels.csv \
      --set hold6 --db <hold6.db> --rc <rc_hold6.db>
  ```
  Run all four sets (each verdict database is rebuilt with the current checker first, into `.tmp/regression/`):
  ```bash
  python -m reality_engine.pilot3.regression_set score --all
  ```
  Exit code 1 on any FAIL. FAIL: a right row now `quarantined`, or a wrong row now `verified`. WARN (does not fail
  the run): a partly row now `verified`, a labelled row no longer found (an extractor change that drops it is still
  a regression to read), a row with no verdict. The output is a table per set plus per-company counts and one line
  per FAIL/WARN with the current ids and statuses.
- The `--all` defaults are the 8 Nov hold-out builds (`SETS` in `reality_engine/pilot3/regression_set.py`). When a
  store moves, point `T122_DB_<SET>` / `T122_PROFILE_<SET>` at the current copy; a missing store is a FAIL
  (`set-unavailable`) so a merge is never waved through on an unrun set.
- Baseline, 8 Nov 2026 (round-10 checker, 130 labels): **1 FAIL, 3 WARN.** FAIL: hold6 KIMS `ebitda` Q3FY23 1,443.8
  mn (quote "EBITDA Pre INDAS & Other Income"): read right, quarantined by `label_conflict` (the wording is a variant).
  WARN: KIMS capex FY23 ("routine capex", partly) and fresh6 412 (standalone PAT, basis not_stated) / 1015 ("just shy
  of 30%") verified. The next checker round must clear the FAIL.
- What the set is not (yet): 24 rows of the unseen6 round-6 sample (ids 754/746/90/428/391/372 are the six wrong
  ones; the 24 right ids were never written to a sample TSV, so they are skipped rather than guessed) and the one
  unsure quarantined-sample row (492) are not labelled; 15 duplicate reads (the same content key read in two
  samples, e.g. a row in both the fresh6 40-row sample and the round-10 addendum) are merged to one row.
- Tests: `python -m pytest reality_engine/tests/test_regression_set.py -q` (5 passed) on tiny fixtures: the key
  survives an id change, a right row quarantined fails (exit 1), a wrong row verified fails, a dropped row is
  reported not found (WARN, exit 0), a partly row verified is a WARN. The file shadows pytest's `tmp_path` with a
  `.tmp` directory, as the other pilot3 test files do.

## 16. Schema changes are numbered migrations (T-202, 12 Nov 2026)
- **One function changes a store's schema.** A new column, table, view or index goes into `MIGRATIONS` in
  `reality_engine/pilot3/schema.py` as the next number, named for its ticket; the migration is additive and
  idempotent (`CREATE ... IF NOT EXISTS`, `ADD COLUMN` only when absent) and never drops or rewrites a row. `migrate`
  runs it in order and records `schema_meta.schema_version`. A build part calls `schema.migrate` and nothing else:
  no `ALTER TABLE` and no per-part `ensure_columns` outside the migration list.
- **Prove it on copies before a live store.** `python -m reality_engine.pilot3.schema --db <copy> --status` lists the
  version and pending steps, `--migrate` applies them; then every table's row count must be identical (the T-202
  rollout on pilot10/aurobindo/u8: 0 -> 9, no row-count change) and a second run must be a no-op. A change a later
  ticket needs (T-197's `event.doc_type` / `title` / `body_excerpt` are v9) is folded into that list, never added by
  the build part that reads it. A read-only lookup
  never migrates: it falls back to the older rule and its provenance reports `schema_version`, with a `schema_note`
  when the store is older than the server.


## 17. SSD writes (T-248, 3 Dec 2026)
Every builder, loader, recheck and computation follows `docs/SSD_WRITE_PROTOCOL.md`: new-file builds with journal off, rows sorted, indexes after the load (measured x1 disk writes against x42 for index-first small-batch WAL), scoped repairs, volatile status in side tables, no routine VACUUM, write estimates before jobs over 20 GB.

## 18. Symbol-ISIN history: never lost by a rebuild (24 Dec 2026)
- **What happened.** `build_security_master.py` dropped and rebuilt `symbol_isin_history` / `security_master` from the
  raw bhavcopy zips on disk while the 2019-2025 zips were not there: NSE runs for those years were lost.
- **What a row means (command, 24 Dec).** A history row says which ISIN a symbol stood for from `first_date` to
  `last_date`; `n_days` counts the days it was really seen trading. Two runs of one (exchange, symbol, ISIN) may be
  joined over days without trading (holiday, suspension, missing file): identity does not lapse. They are never joined
  over a day on which the symbol was seen with another ISIN of the same class (INE with INE, IN9 with IN9).
- **Nightly rebuild merges.** `build_security_master.py` keeps the held history rows and companies, adds observed days
  they do not cover and joins runs as above, so raw zips need not stay on the SSD. A held row bridging a day of another
  same-class ISIN is split there, the inner row kept; its held days go to a part only where no other part could hold
  them, else the run is refused and names the row. An empty or malformed zip member, a row without symbol, date or
  ISIN, and an impossible date are named and stop the run (`read_zip` checks both layouts); a daily file present in both folders is read once. It builds `*_new`
  tables in one transaction and swaps only if the guard passes.
- **Guard.** `reality_engine/scripts/history_guard.py`: per exchange, at most 1% of a year's symbols and 1% of the
  total observed symbol-days may disappear (a run seen in 2018 and 2026 still "covers" the years between, hence the day
  count); at most 1% of `security_master` ISINs. `build_truth_snapshot.py` checks a new snapshot against the previous
  one and the live table before renaming it (refused file stays `.building`).
- **Repair.** `reality_engine/scripts/repair_symbol_isin_history.py --raw <folder with nse_cm, nse_cm_isin>`: dry run
  by default (`--plan`), then `--apply --db` / `--undo`. Evidence is the exchange's daily files (ISIN per day),
  `mkt_nse_eq_daily` filling days no zip has; nothing is inferred. `daily_price_delivery` and `px_nse` ISINs are filled
  in by symbol and are not evidence. A held row is replaced only when the files contradict it, or its `n_days`
  is below the distinct days seen (basis `recount`; pass every `--raw` folder, the live 2010-2018 one too). IN9 partly paid lines
  trade under the share's symbol: planned separately, applied only with `--partly-paid` (two ISINs on one day).
- Plan right before applying, and apply before the next nightly rebuild: the rebuild joins rows and widens dates, so a
  stale plan is refused and `--undo` is only exact until it runs. Test: `reality_engine/tests/test_symbol_isin_repair.py`.
- **Filling ISINs of stored rows.** `reality_engine/scripts/fill_history_isin.py`: plan CSV by default (`--csv`, read-only),
  then `--apply` / `--undo`, one transaction each. Apply refuses a plan the rows, the history or the offer rule have left;
  undo checks only the row (symbol, day, code), not the history. `intelligence_fts` is not updated and keeps its old text
  and ISIN. An offer paper (DRHP, RHP, prospectus, addendum) and its chunks stay empty unless its title or cover names the
  company of the code: the filing symbol does not prove the issuer. An empty ISIN of an
  NSE row dated 2019-2026 gets the one INE code of that symbol's run containing the day, or the code both neighbouring
  runs share; else it stays empty with the reason. A stored ISIN is never overwritten, only listed as `differs` with the
  runs: `board_meetings`, `shp_index` and `raw_documents` mostly hold a company's later ISIN on older rows, so after a
  fill the two conventions sit side by side there; join across splits through the history. Price stores are not planned;
  `document_chunks` is planned for empty rows only. Test: `reality_engine/tests/test_fill_history_isin.py`.

- **`build_security_master.py`** (`reality_engine/tests/test_build_security_master.py`): rebuilds `symbol_isin_history` and `security_master` atomically in a single transaction, preserving prior NSE/BSE runs incrementally across Drive raw-zip archives (plus `mkt_nse_eq_daily`, `mkt_bse_eq_daily`, and `--seed-snapshot` merged without discarding live-only NSE runs), sorting rows by primary key before `executemany`, building indexes + `ANALYZE` after inserts (`0` `ssd_write_lint` findings), and writing `--backup` as a small 2-table Protocol-A SQLite DB instead of copying `equity_intelligence.db` (refusing to overwrite an existing backup path).
- **`--seed-snapshot` day counts** (`union_run`, WF-01): separate windows add their `n_days`; a window inside the other adds nothing; a partial overlap is prorated by calendar days (an estimate). A day observed in a gap between the two runs is still counted.

## 19. One company, many ISINs (WF-01, 8 Dec 2026)
A split or face-value change gives a company a new ISIN; the 7-character issuer code stays. All matching of old and new ISINs goes by that code (`reality_engine/identity.py`), never by symbol, so two companies that used one symbol stay apart. Tests: `reality_engine/tests/test_isin_company_match.py`.
- **Resolver** (`resolve_results_isin.py`): `filings_isin.isin` is the company's current ISIN (latest in `symbol_isin_history` for that issuer); the new column `isin_at_date` holds the ISIN valid on the filing date. `--check` writes nothing and prints how companies would change; `--out <new.db>` writes a new file and opens the results store read-only; `--backup <new.db>` copies the stored table first. Neither overwrites an existing file.
- **Snapshot** (`snapshot_research_tables.py`): `events` rows from symbol or BSE-code sources carry the current ISIN, and the new table `isin_entity` maps every ISIN of a priced company to its `entity_id`, because `px_daily` holds only the ISINs that traded in it.
- **Readers**: research joins use `isin_entity_sql` (`factor_weights.py`, `flow_signals.py`, `forward_backtest.py`, `info_speed.py`). A snapshot without `isin_entity` keeps the old exact-ISIN join, so results on frozen files do not change. The planners `query/planners/facts.py`, `compare.py` and `event.py` (event timeline) match any ISIN of the company, and the pilot event build `pilot/build_t1.py` (`build_events`) takes a company's events, prices and flows under either ISIN. A new reader of `events` must do the same: `WHERE isin >= ? AND isin <= ?` with `isin_bounds`, never `isin = ?`.
- **Check before a rebuild**: `reality_engine/scripts/verify_isin_match.py` compares a frozen snapshot with what the current code gives, filing by filing, event by event and panel by panel, writing only into a scratch folder.

## 20. Snapshot builds without DuckDB's sqlite extension (8 Dec 2026)
Windows Smart App Control on `user5` blocks the DuckDB `sqlite_scanner` and `fts` extensions. It has no per-file exception, and it stays on (Owner chose the code change).
- `reality_engine/db/duck_sqlite.py` (`SqliteSources`) is the one way a builder reads SQLite: it uses the extension when it loads, and otherwise copies the tables a query names through Python's `sqlite3` (read-only) into a scratch DuckDB file attached under the same alias, deleted at the end. Used by `build_truth_snapshot.py`, `snapshot_research_tables.py` and `build_flow_snapshot.py`. Never add a bare `ATTACH ... (TYPE sqlite)`. Test: `reality_engine/tests/test_duck_sqlite.py`.
- Types follow the extension, including untyped columns as `BLOB` (so `bse_ann` text keeps the same `\xNN` escapes as earlier snapshots). A column holding a value its declared type cannot take is copied as text, that column only.
- Without `fts`, `ar_facts` gets `fact_id` but no item index: item searches scan the table (`query_speed_check.py` query on `fts_main_ar_facts` fails on such a snapshot).
- BSE announcements are read from `analysis/bse_announcements.db`, or `reality_engine/data/bse_announcements.db` where the first is absent (`user5`; newest row 16 Nov 2026).
- SSD: the price layer alone wrote 26 GB (4.0 GB file, 509 s). A full build is estimated, not measured, at 60-70 GB: check the day's budget first.

## 21. One company, one price a day, the same on every build (WF-01, 8 Dec 2026)
These rules apply to the audited price silo in `reality_engine/scripts/build_truth_snapshot.py`. The PC daily and tail path retains its own break and dividend treatment (see `docs/MERGE_ORIGIN_2026-12-28.md`). The test `reality_engine/tests/test_truth_snapshot_picks.py` builds twice with the rows in opposite order.
- **Price line** (`NOT_ENTITLEMENT`, `PICK_ORDER`): a rights entitlement (ISIN security type `20`) is never the company's price; a day on which only the entitlement traded has no row. Among the other lines the most turnover wins, with fixed tie-breaks; NSE before BSE. **Do not rank by security type `01`:** NSE rows of a real share can carry another type from the symbol map (HDFC 2021-2023, SRTRANSFIN, RHFL); a first version of this rule moved 2,205 such days to thin BSE trading.
- **Dividends** (`ACTIONS_SQL`): different amounts of one ISIN and source on one ex-date are added; the same amount listed twice counts once; sources rank NSE, NSE SME, BSE. The shared parser recognises itemised dividends and avoids adding the stated total twice.
- **Symbol and code maps**: one ISIN per (symbol or code, first date), chosen by a fixed key.
- **Price steps alone**: `derive_prices(con)` re-runs everything after `px_nse`, `px_bse` and `corp_action_raw` on a built snapshot, for a change in these rules; then `add_isin_entity`.
- Not changed: the wrong ISIN on those NSE rows, and `build_flow_snapshot.py` (2010-2018, NSE only), which keeps its own older picking rules.
