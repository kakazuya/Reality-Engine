# Heartbeat manager (Shivam, 8 Dec 2026)

The 55-minute scheduled task `heartbeat-55m` (T3, laptop `agavaibh`) keeps caches warm and acts as a maker-checker and task distributor. Its prompt in T3 is the exact instruction; this page states the rules.

1. Check links (laptop, `Perfect_Machine`), running work, and anything waiting for Shivam's reply. Never answer for Shivam.
2. A finished, unsettled work thread with no `VERIFY` thread gets one verifier (one per run). The verifier is a new thread; it reports `VERDICT: PASS` or `VERDICT: FAIL` and changes nothing.
3. PASS: settle maker and verifier. FAIL: send the findings to the maker once; a second FAIL waits for Shivam.
4. New work comes from the Wayfinder tickets in `.scratch/promotable-trading-strategy/issues/` (Shivam 8 Dec): only `AFK` tickets with every blocker closed. `HITL` tickets wait for Shivam. One thread per ticket, titled `WF-NN: <name>`. Tickets that write the backtest ledger run one at a time. The worker marks its ticket `resolved-unverified`; the heartbeat closes it and adds the `MAP.md` gist only after PASS. After the map is done: `READY` rows of `tasks/QUEUE.md`.
5. Verifier and worker model: `python -m reality_engine.scripts.harness_quota` (`reality_engine/scripts/harness_quota.py`, test `reality_engine/tests/test_harness_quota.py`) picks the most quota left among Claude (Sonnet 5.5 high) and Antigravity (Gemini 4 Hydrogen high). Under 15% left everywhere: launch nothing.
   - **Until 9 Dec 2026 03:45 IST (Shivam): drain Claude, so the free reset can be used.** Claude while its 5-hour and weekly windows have quota; Antigravity only when the 5-hour window is gone and weekly is left; weekly gone: tell Shivam to redeem the reset. In this window every finished thread gets a verifier and every eligible ticket is launched, up to the limit of 4.
6. It never merges or pushes. Limits: 4 running work threads; outside the drain window 1 new verifier and 1 new maker per run; no new maker while 3 verified branches wait for merge.

Not for it: scheduled-task threads, and interview or chat threads that changed no code and no data. A planning thread that changed either is a work thread.
