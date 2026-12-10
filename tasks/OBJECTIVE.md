# Objective for the 24/7 run, 9-15 Dec 2026 (Shivam's interview, 9 Dec, rounds 1 and 2)

The source is Shivam's answers on 9 Dec 2026, from about 11:30 to 12:30 IST. His exact words are in `docs/rulings/RULINGS_VERBATIM.md` under 2026-12-09, "Week objective". Every orchestrator (Hydrogen high or Sonnet 5.5 high) and every worker reads this file before acting on strategy or rebuild work. Where `tasks/FRAMEWORK.md` disagrees, the "9 Dec amendments" section of FRAMEWORK applies, and it matches this file.

## 1. Why we are doing this (his intent, in his terms)

- The edge comes from knowing which companies will do well on their **financial performance 6 months to 2 years ahead**: will revenue grow, will profit grow. Everything boils down to this question; that is why the five-factor models work. The engine predicts future company performance from any available information, finds which information carries the most weight, puts capital in the likely winners, and then minimises risk while keeping the winners.
- The rules are a rule book, not physics. Holding cash in bear turns is a sensible default (do not lose money needlessly when the market is likely to fall further), not a hard rule. The 8% drawdown came from Buffett's "never lose money"; it is a principle, not a mathematical boundary. Exceptions exist at every level when evidence supports them.
- Process: **recursive improvement**. A promising strategy is varied (add data points, remove data points, permutations and combinations) so that it gets better across time scales. Every trial is analysed for why it worked or failed.
- If no strategy can beat the benchmark, the approach is flawed, not the number of trials. Find the flaw.
- Act as his assistant: understand the intent and act on it. Keep questions queued for when he is at the desk; ask with the Wayfinder skill.

## 2. The minimum result by 15 Dec (the project fails without it)

**At least one promotable strategy, v1**, which:
1. beats **each** of the five FRAMEWORK §3 indices separately (Nifty Smallcap 250, BSE 250 SmallCap, Nifty Midcap 150, BSE Sensex, BSE IPO) over **2021-01-01 to 2025-12-31**, after 0.30% round-trip cost and after tax, on raw return **and** on return per unit of risk;
2. has a worst drawdown no deeper than the worst drawdown of the indices that resemble the book, Nifty Midcap 150 and Nifty Smallcap 250 (the shallower of the two), over the same period. This replaced the Sensex limit on 10 Dec 2026 (Shivam). It was decided after the v2 trials had been seen, so the blind 2026 run stays the deciding test, and every trial is still reported against the Sensex too. 8% is a reported target, not a kill switch;
3. works on **both** halves of the Prove period: learn on 2021-2023, check on 2024-2025;
4. survives the multiple-testing control with **every** trial ever run counted (ledger, BH, deflated Sharpe, placebo/shuffled-date);
5. then runs **once, blind**, day by day through all of 2026 after its rules are locked, and beats the indices there too.

Universe and holdings (R5, R6): capital ₹1 crore; buy only stocks with average daily traded value at least ₹50 lakh; a position at most 2% of a day's traded volume; cash equities, long only, no shorting, F&O or leverage; 15 to 30 stocks; monthly review; holding period mainly 6 months to 2 years. Cash is a choice the model may make, not a forced rule.

After v1 passes it is **locked**. Improvement continues as v2, v3 and so on, and a new version replaces the locked one only after beating it on the same tests (R11). Tell Shivam whenever a new version takes over.

## 3. Workstreams, order and acceptance tests

```
W1 rebuild (silos) ──► rebuilt snapshot ──► W5 books on rebuilt data ──► lock v1 ──► one 2026 look
W2 growth forecaster ─┐                        ▲
W3 factor loop ───────┼── learn on 12-08 now ──┘ (re-run on the rebuilt snapshot before any acceptance)
W4 new dated sources ─┘
W6 operations (control room, summaries, SSD limits, heartbeat) runs throughout
```

Research may start now on `truth_2026-12-08` / `t260_v5`. **No acceptance result counts until it is re-run on the rebuilt snapshot.** `truth_2026-12-05` is replaced: after the rebuilt snapshot passes, delete it, keeping a compressed copy on Google Drive first (R10).

### W1. One rebuild that fixes every audit finding (Q2)
- Scope: **all 34 findings** in `D:/RealityEngine/t3_wf08/db_audit/findings.csv` (6 critical, 14 high, 10 medium, 4 low), plus any defect the rebuild finds. Nothing may be left that has missing labels, gaps, corrupt values, unknowable values, or a value not traceable to a raw source.
- Audit trail on every value (R9): one `build_run` record per batch (run_id, method, script path and git commit, model, gateway, harness, started/finished time, reason, input files); each row carries `run_id` plus its source document and page (or source row). A value without a run_id and a source is a defect.
- SSD wear (Q2, Q12): plan with read-only tests first; build in **1 to 3 silo databases in parallel** (for example prices and corporate actions; fundamentals and reporting basis; holdings, insider and labels), each into a new dated folder, following `docs/SSD_WRITE_PROTOCOL.md` section A (new file, journal off, sorted, index after load). Re-run the audit scripts read-only against each silo; fix and rebuild only the failing silo. Assemble the final snapshot once. Never overwrite `truth_2026-12-08`. Builds run on the laptop SSD, never on the PC SSD.
- Acceptance: each finding has a test that fails on the old data and passes on the new; every `audit_*.py` in the audit folder re-runs clean against the new snapshot; row counts and spot values are reconciled against the old snapshot with the differences explained; a checker on a different model recomputes ten sampled values from raw source.

### W2. Future growth forecaster (R7, the core engine)
- For every stock at every month-end (point in time), predict revenue growth and profit (PAT) growth over the next 2, 4 and 8 quarters.
- Score against what companies later reported: rank correlation per month, hit rate on the top and bottom fifth; it must beat a naive baseline (last year's growth carried forward) on 2021-2023 and again on 2024-2025.
- Each information source (insider buying, promoter selling, filings, order wins, guidance, call statements, news, policy, flows) keeps a score for how much it improves the forecast: remove it, re-score, record the difference.

### W3. Factor and information loop (Q5, no trial cap)
- Test each factor or information source **in isolation first**, then in combinations, then in permutations. Insider buying is the known strong signal; test the others the same way.
- No cap on trials, but **every trial gets a post-mortem** in `tasks/backtests/postmortems/<trial_id>.md` and a ledger row. The post-mortem says: the hypothesis; what we expected versus what happened in the market; which data points supported it and which went against it; results by period, regime, sector and size; why it worked or failed; what the next trial changes and why.
- Every 20 trials, the orchestrator writes a synthesis: recurring strengths, recurring mistakes, and the flaw in the approach if nothing is working.

### W4. New dated public sources (Q6, R8)
- Any public source that can carry an edge: exchange filings and announcements, news RSS feeds, posts on X (each post carries its own timestamp), PIB, RBI, SEBI, NSDL FPI flows, government policy pages and similar. Free sources only.
- Each item is stored with the source's own published timestamp, our fetch time, URL, source name and content hash. An item enters a 2021-2025 backtest only when its published timestamp comes from the source itself (RSS pubDate, the X post time, a dated archive page); otherwise it is used from its fetch date onward.
- Acceptance: a fetcher is done when it has a test, a dated sample of at least 100 items with timestamps checked by hand against the source for 10 of them, and a row in `tasks/DATA_INVENTORY.md`.

### W5. Strategy books and the lock (R1-R4, R11)
- Books are built from what W2 and W3 find; sizing and protection follow the ticket 07 answers in `.scratch/promotable-trading-strategy/SHIVAM_ANSWERS.md` unless the evidence says otherwise.
- Acceptance is section 2 above, computed by `research/strategy_runner.py` / `research/forward_backtest.py` on the rebuilt snapshot and recomputed independently by the checker.
- 2026 is looked at **once per locked version**, and each look is logged. A failure there may teach us, but the next version must be justified with 2021-2025 data only.

### W6. Operations
- Control room page: `python reality_engine/scripts/control_room.py build --sync` at least every hour; the Google Drive copy `gdrive:InfoDiffusion_archive/control_room/control_room.html` is the copy Shivam reads (not the Claude artifact). Every database edit, swap, merge, push and decision is logged with `control_room.py log`.
- Daily summary at 21:00 IST in a new T3 thread named "Summary for the project of <D Month YYYY>": what moved, what broke, numbers that changed, decisions and questions waiting.
- PC SSD: read its health data, compute a daily write limit that lets it last 5 more years, and show it on the page. If it is under about 20 GB a day, the PC computes only and writes results to the laptop.

## 4. Models and checking (Q11, 9 Dec)

- Workers, readers and graders run on free Muse Ember 1.1 at max effort until 15 Dec (Shivam, 10 Dec: no other free or paid model without asking, vision/deck re-reads included). Running tasks use Meta (Muse Code) first, then OpenCode Go, then OpenCode Zen (`harness_quota.py` `task_chain`, 10 Dec order).
- Checking chain:
  1. another Muse Ember session checks the work;
  2. if that check fails, or is too lenient (passes without recomputing the numbers from source), it goes to Sonnet 5.5 high;
  3. if Sonnet's usage is low, Antigravity SV Gemini 4 Hydrogen high, then Antigravity Neo Hydrogen high;
  4. then Opus 5.5 medium;
  5. then Gemini 4 Neon high.
- Orchestrators: Hydrogen high or Sonnet 5.5 high; no Opus or Neon orchestrating until 15 Dec.

## 5. What waits for Shivam, and nothing else (Q8)

1. Any paid model beyond those allowed above.
2. Deleting a store that is larger than 50 GB, holds critical data, is not backed up on Google Drive, and would take more than 5 hours to rebuild.

Everything else (merges, pushes, tickets, rebuilds within W1, deleting backed-up or small data, FRAMEWORK changes that are proven rather than marginal) the system decides and logs. Questions for understanding his intent are queued on the control room page under "Waiting for you" and asked with the Wayfinder skill when he is at the desk; work continues meanwhile.

## 6. Machines (Q9, Q12)

- **Laptop (main):** use it fully (CPU, RAM, NPU, SSD). It holds the stores and does the builds. Do not rewrite data without a reason.
- **PC (helper):** offload to it when the laptop is near 100%. Full CPU, GPU and VRAM; **at most 5 GB of RAM**; no large database builds on its SSD (91% worn); daily writes within the limit computed in W6. On any Bitdefender block, stop and report.

## 7. Shivam's answers to the orchestrators' questions (9 Dec, afternoon)

1. **Index tax:** compare against the index before tax (stricter); show the after-tax index beside it.
2. **2% of a day's volume is a default, not a hard stop.** When the information is decisive enough (a policy change, a company pivot, a large new order: the kind of trigger that made API makers like Divi's Labs and Laurus Labs run for 6 months to 2 years during COVID), the engine may buy the whole position at once. The engine sets the criterion itself, statistically (for example, the size of the forecast change against its historical error, and how such triggers paid off before), and logs every time it breaks the default and why.
3. **Drawdown limit:** the worst Sensex fall over the same period (−16.4% in 2021-2025); 8% is a reported target.
4. **X:** a read-only login from Shivam (in progress).
5. **Overfitting test:** apply BH per information family (about 11), with variants nested inside each; confirm with blind 2026 plus a 2019-2020 stress window; keep reporting the strict all-trials test beside it.
   - **More history is allowed and wanted** if 5 years is not enough: prices are held from 2010. Fetch older quarterly financials, annual reports, insider trades, NSDL data, price-volume-delivery data, and old RSS/news archives to extend the tests back.
   - **Size limit:** the final combined store that will be queried stays **at most 300 GB**. Training and backtest working files may be larger.

## 8. W7. Economy ontology (Shivam, 9 Dec: "where the real edge will come")

Model how sectors, companies, supply, demand and logistics interact, so that demand and supply can be computed rather than guessed. His framing: the Soviet planners failed because they could not account for what was needed, why and how much; we aim for exact demand and supply computation.

The work:
- a graph of companies, sectors, products, inputs, customers and logistics links, each link with its source document and date;
- quantities where filings or official data state them (capacity, volumes, prices, order books, imports and exports);
- tests showing that a shock travelling along these links (for example a policy change, an input price change or a demand surge) predicts the growth forecaster's errors or price moves on 2021-2025.

Purpose (Shivam, 10 Dec, after T-298): fast event spotting. When a policy change, world event or black swan arrives, the graph names the stocks that should gain or lose, sizes the effect and the 6-month to 2-year gain. It is not a monthly add-on to the W2 forecaster: T-298 (`docs/research/ONTOLOGY_PROPAGATION.md`) found no monthly edge over W2 in two rounds.

**Acceptance:** the graph covers the companies in the strategy universe. Every link is traceable to its source. An event study on dated 2021-2025 events (T-315, `event_spotter.py`) shows the graph's predicted winners beating its predicted losers in 6m-24m excess returns by more than a sector-only baseline and the shuffled-link and shifted-date placebos, on both 2021-2023 and 2024-2025 events. (Until 10 Dec: one propagation test beating the forecaster without the graph on both halves.)

## 9. W8. Colab compute units (Shivam, 10 Dec: "go for both")

There are 200 Colab compute units on the Antigravity Neo Google account, expiring 13 Dec 2026; they are already paid for. Use all of them before then:
1. **About 100 units, A100.** Run the growth forecaster on GPU boosted trees over the longest point-in-time history held, the leave-one-source-out attribution (including the W4 and W7 sources), and thousands of shuffled-date placebo backtests for the overfitting test.
2. **About 60 units, CPU then L4.** Download and extract text from the 2010-2020 BSE annual reports not yet read (39,105 pointers, 2,740 done), with GPU OCR for scanned pages. Only compressed text goes to Drive, and PDFs are never kept.
3. **About 40 units in reserve,** to rerun item 1 on the rebuilt snapshot.

Notebooks live in `gdrive:InfoDiffusion_archive/colab/`, save progress as they go, and contain no secrets (the repo is public). Shivam presses Run all under the Neo account. How-to: `docs/COLAB.md`.
