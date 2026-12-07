# Freehand vs OpenCode on DeepSeek V4.1 Flash (8 Dec 2026)

**Result: no advantage for Freehand on this model.** The sample is small and the tasks too easy to separate scores.

**Freehand uninstalled 8 Dec 2026 (Shivam's decision).** The `/opt/fh` install and both source clones are gone. The WSL `Ubuntu-24.04` distro was also removed. Bench scripts and logs are kept; re-running needs a fresh distro and install.

| 16 runs each (8 tasks x 2) | Freehand 0.1.3 | OpenCode 2.4.5 |
|---|---|---|
| Passed hidden check | 15 | 16 |
| List cost (Go) | $0.188 | $0.168 |
| Summed wall time | 2273 s | 1777 s |
| Runs cut at the 360 s limit | 3 | 0 |
| Output tokens | 190k | 162k |
| Pairs where it was cheaper | 5 of 16 | 11 of 16 |

- Repeat 1: 8/8 both; cost $0.091 vs $0.100; time equal. Repeat 2: 7/8 vs 8/8; cost $0.097 vs $0.068. The cost lead flips, so the 12% total gap is not reliable.
- The one failure (`logs`, repeat 2) is a time-limit failure: no answer file written.
- Two Freehand runs searched outside their folder (one searched the disk for the task text; one read a sibling OpenCode run's scripts left in shared `/tmp`, same task, and still failed). No OpenCode run did. No pass came from it. A future bench needs a private `/tmp` per run.

## Against Microsoft's claim
- Headline (+5.1 points, 49% cheaper) is for top-tier models. Not tested here.
- Their README says the order reverses for lower-tier models: Terminal-Bench 4, DeepSeek V4.1 Flash, DeepSeek Harness 28.9% vs Freehand 23.8%. Our result does not contradict that. It is not a replication: different tasks, and the rival here is OpenCode.

## Method
- WSL `Ubuntu-24.04`, no Windows drives, one Linux user per run, 4 runs in parallel, 360 s limit.
- Key held by a root-only local proxy that logged usage per call. All 354 DeepSeek calls sent `reasoning_effort: max`.
- Defaults otherwise: OpenCode sends `max_tokens` 256000, Freehand none. OpenCode's 16 side calls to `gpt-6-luna` are in its cost.
- Model id `deepseek-v4.1-flash` on Go; the `1017` snapshot was not verified. 2 Freehand calls killed at the limit have no usage, so its cost is slightly understated.
- Tasks: TTL cache bugs, log analysis, CSV join with FX, expression evaluator, git culprit, file filing by rules, constrained shortest path, SQL streaks.
- Scripts and logs: `C:/Users/agarw/freehand-test/bench/`.
