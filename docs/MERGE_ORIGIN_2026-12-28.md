# PC and GitHub integration, 28 December 2026

The integration branch starts at `aa46ff9b2` and merges `64aeef5b9`. The common ancestor is `198ea968b`. The PolyForm Noncommercial licence is the GitHub blob. No deployment or store refresh is part of this merge.

## Behaviour at the overlap

- `adapter.py`, `benchmark.py` and `book.py` support both evidence windows and explicit live windows. `run_h01.py` and `run_h02.py` accept subclass date limits. The default still ends in 2025.
- `compare.py`, `facts.py` and `event.py` keep publication checks when looking up previous securities. For financial comparisons, the period labels the result and the actual public timestamp governs availability.
- `build_security_master.py` can seed held runs and back up the two tables. It validates zips and checks history before swapping tables. `resolve_results_isin.py` and `daily_results.py` retain current and dated keys. `parse_nse_results_xbrl.py` records suspect values without dropping the filed amount.
- `build_truth_snapshot.py` keeps the daily series and the matching price tail on the PC calculation path. `--silo prices --out <new-file>` selects the audited price build. Changing `--copy-sources` alone leaves the daily calculation unchanged. `snapshot_research_tables.py` supports alternate sources, including an adjacent announcement database.
- `load_context.py` retains the strict PC handoff. The old laptop role is historical. T3 handles workers. The retired `agy_core.py` and `agy_worker_mcp.py` launcher is absent. `agy_call.py` owns the parser and the active controller carries the Helium setting.

The other two-sided changes cover `substrate_hygiene.py`, `driver_claims.py`, `filing_events.py`, `observations.py`, `ar_queue.py`, `concall_deepseek.py`, `concall_pilot.py`, `extract_deck_figures.py`, `extract_news_prices.py`, `load_deck_chunks.py` and `test_deck_chunk_load.py`. The merge retains the PC input guards, GitHub extraction fixes and reader routing, and fixture quarantine. In test_transcript_window.py, readable synthetic pages reach the mocked reader error. Separate input-guard tests still require blank pages to skip the call.

## Ticket cross-reference

PC numbers stay unchanged. GitHub tickets 270–326 keep their numbers. In historical text, commit messages and filenames from GitHub, interpret the following IDs using this table. The right-hand titles are historical. The current tracker and review metadata use the merged IDs.

| Original GitHub ID | Merged ID | GitHub work |
|---|---|---|
| T-253 | T-327 | Move main operation to laptop user5 for a month; PC becomes helper; T3 Code only |
| T-254 | T-328 | T-227 option 2 re-aimed: verified script_cell quarters fill fin quarters that neither XBRL nor a printed row holds (183 line-period pairs on the measured 10); arm B behind REALITY_SCRIPT_PRECEDENCE stays off until a frozen-set answer test |
| T-255 | T-329 | Test suite writes test rows into the live stores; make tests unable to touch reality_engine/data |
| T-256 | T-330 | search_docs fails on some queries: chunk id like tg:... is passed to int() |
| T-257 | T-331 | Flow vetoes V1 (bad quarter, 5 sessions) and V2 (20 sessions after volume spike up) applied to the H01/H02 long books, 2021-25 evidence + 2026 live, per H03 pre-registration |
| T-258 | T-332 | FRAMEWORK strategy runner on trading_limits: daily Signal->gate_order book, per-strategy 10% allocation with >8% kill, 5/8% portfolio breach vs monthly best-of-5 benchmark, 2021-2025 prove then 2026 day by day, post-tax, every test logged for BH + deflated Sharpe; desk/sip backtests retire once it runs |
| T-259 | T-333 | Information-to-price speed and magnitude per event type (results surprise, BSE announcement kinds, promoter trades, bulk/block deals, SAST): day 0 by IST time, excess path to +60 sessions, gap vs intraday, absorption and half-life, run-up, drift and continuation beta vs placebo, by size/time-of-day/period/regime |
| T-260 | T-334 | PIT 1y Forward Fundamentals Store & Two-Stage Backtest (Revenue, PAT, OCF + 1y Fwd PE + Technicals + FRAMEWORK Book) |
| T-261 | T-335 | T-260 v4 PIT store: fix negative fwd_pe_1y IC (-0.0833) and PAT/one-off miss errors plus Price ratios |
| T-262 | T-336 | Clear T-258 Prove <=8% DD and B5 hurdle using T-257 flow vetoes, T-259 PEAD, and Price momentum |
| T-263 | T-337 | Realign AGENTS.md, STATE.md, and active docs using .ua knowledge graph and Archify HEAD findings |
| T-264 | T-338 | Read BSE dividend amounts in the truth snapshot: parse_action misses 'Rs. - 3.5000', so 0 of 26,977 raw BSE dividend rows have an amount |
| T-265 | T-339 | Gate for ruling: Until 15 Dec (9 Dec): most work on Muse Ember 1.1 free (OpenCode `kilo/meta/muse-ember-1.1:free`; Muse Code CLI); no Dee |
| T-266 | T-340 | Gate for ruling: Full authority (9 Dec): Claude merges and pushes main on its own judgement after tests, docs and push_scan pass. |
| T-267 | T-341 | Control room page: one HTML with stage map, decisions, tickets, store edits, audit and stores; synced to Drive and a claude.ai artifact every heartbeat |
| T-268 | T-342 | W1-test: audit-finding test harness plus one failing test per finding on truth_2026-12-08 / t260_v5 |
| T-269 | T-343 | W1-A silo prices and corporate actions (F02 F11 F14 F15 F23) |

## Verification

Use `D:/RealityEngine/reports/2026-12-28_merge_origin_main.md` for the resolution of all 36 conflicts and the test-by-test comparison with both parents. Check the two branch tips again before a fast-forward. The tests cover the common code areas with isolated fixtures. A full historical rebuild, live reader calls and production data checks are outside this integration.
