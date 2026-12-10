---
name: model-ladder
description: Which model gets a job (9-15 Dec 2026: Muse Ember 1.1 free for most work, no DeepSeek; otherwise Shivam's 26 Nov reasoning ladder, routed through T3 Code since 5 Dec) - free OpenCode Go models for errands, DeepSeek through OpenCode off-peak / Hydrogen through Antigravity in peak, Hydrogen on repeated fails, Opus medium for hard review; Neon medium when Hydrogen high does not finish the job. Use before starting any worker, grader or model call.
---

# Reasoning ladder (Shivam 26 Nov 2026; his words in `docs/rulings/RULINGS_VERBATIM.md`)

Route (Shivam 5 Dec 2026): every agent worker starts through T3 Code's `delegate_task`, never dsh, the agy CLI
worker, gemini-worker or a raw CLI call. The dsh-worker, agy-worker and gemini-worker MCP servers are retired;
Gemma is being retired. Call `orchestrator_capabilities` once per thread first: it lists the providers and models the
current sign-ins really have. Settings (model, effort) go in `target.options`.

## Free week: 9-15 Dec 2026 (Shivam 9 Dec) - overrides rungs 1-3 below until 15 Dec ends

**Orchestrators (Shivam 10 Dec 03:30 IST):** paid lanes only, chosen by budget: `harness_quota` key `orchestrator` (Claude Sonnet high, Antigravity SV or Neo Hydrogen high, Antigravity Neo `claude-sonnet-5-5` thought_level high), each lane spending its weekly remainder evenly to its reset; hand over below 15% of a 5-hour window (`lanes[].handover`). No Ember orchestrators until Shivam decides. Workers stay on the Ember task chain (9 Dec evening's Claude-for-new-threads rule is superseded).
- Most work (errands, code to a brief, extraction, grading, reading) goes to **Muse Ember 1.1, free**:
  `opencode` / `opencode-go/muse-ember-1.1-free` (Go) first, then `opencode/muse-ember-1.1-free` (Zen), whose
  free tier caps out (10 Dec). Both answered at cost 0 on 9 Dec and pass `free_model_check`. Kilo is not used (Shivam 9 Dec: direct providers only);
  never the openrouter / tokenharbor / non-free ids. `variant` up to `max`. Also the Muse Code CLI: T3 provider `muse`, model `muse-ember-1.1`
  (a custom model in T3, since Muse's own catalog comes back empty). Both machines passed a smoke test on 9 Dec: laptop
  `%LOCALAPPDATA%\Programs\muse\muse.cmd`; PC the same path under `C:\Users\warri`, with a Bitdefender exception for
  that folder and T3 variable `T3CODE_MUSE_PROBE_TIMEOUT_MS=15000` (Muse starts slowly there). Use it as a second
  parallel lane beside OpenCode.
- **Effort is always max for Muse Ember** (Shivam 9 Dec), on every device, harness and gateway. Pass it explicitly
  on every start, never rely on a default (Muse Code defaults to high):
  - OpenCode Zen / Go ids: `target.options = {"variant": "max"}`
  - Muse Code (Meta) `muse` / `muse-ember-1.1`: `target.options = {"reasoningEffort": "max"}`
  - direct CLI runs: `opencode run -m opencode/muse-ember-1.1-free#max ...`; `muse exec --model muse-ember-1.1
    --reasoning-effort max ...` (Muse also has `ultra`; Shivam said max)
  The picker (`harness_quota.py`) returns `maker` (OpenCode) and `maker_alt` (Muse Code), both at max.
- **Ember fallback order** (Shivam 9 Dec), from `harness_quota.py`; move to the next lane only when one is unavailable:
  - running tasks (workers): `task_chain` = Meta (Muse Code) -> OpenCode Go -> OpenCode Zen (Go before Zen since 10 Dec: Zen's free tier capped out twice, Go never)
  - everything else on Ember (heartbeat thread, short calls): `ember_chain` = OpenCode Go -> OpenCode Zen -> Meta
- **No DeepSeek** until after 15 Dec. No peak/off-peak split this week.
- **Orchestrator / reviewer** (Shivam 9 Dec correction): `gemini-4-hydrogen` at high through `antigravity_neo` or
  `antigravity` (SV), or `claudeAgent` `claude-sonnet-5-5` at high. No Opus and no Neon as orchestrator until 15 Dec.
- RAM is free and usage unlimited this week: run independent workers in parallel instead of in sequence.
- From 16 Dec the table below applies again.

| Rung | Job | `delegate_task` provider / model |
|---|---|---|
| 1 | Simple errands (formatting, lookups, short classification) | `opencode`, a free `opencode-go/...` model (free per `free_model_check`, skill `free-model-bakeoff`) |
| 2 | Slightly harder (code to a prescriptive brief, extraction fixes, grading) | `opencode` DeepSeek (`opencode-go/deepseek-v4-pro`, or `deepseek-v4.1-flash` for lighter work) OFF-PEAK; `antigravity` `gemini-4-hydrogen` in PEAK |
| 3 | DeepSeek weak or failing repeated rounds (even off-peak) | `antigravity_neo` `gemini-4-hydrogen` (high); if that does not do the job, `antigravity_neo` `gemini-4-neon` (medium). Shivam 5 Dec: this account has generous limits |
| 4 | Higher reasoning / review | Claude itself (Opus medium), or `claudeAgent` for a separate checkout |
| 5 | Hardest reasoning / review, only when Opus cannot work it out | `antigravity_neo` `gemini-4-neon` (or `gemini-4-carbon`); `antigravity` (first account) offers Hydrogen only |
| - | Company investor-question search | `antigravity` Flash 3.8 where the sign-in has it. Never Argon. |

Peak: Mon-Fri 06:30-09:30 and 11:30-15:30 IST - read the clock (`date` in Git Bash is IST).

## Free models
- A model counts as free only when the OpenCode pricing table shows Free in every price cell
  (`python -m reality_engine.scripts.free_model_check`; add the id to `WATCHED` if absent) AND one gate call reports
  zero cost (skill `free-model-bakeoff`). An id ending `-free` is not proof: some Zen `-free` ids are billed.
- Free OpenCode Go readers (bake-off 26 Nov): only `hy4-flash-free` reads images fast; beam/iceman text-only and slower.
- `deepseek-v4-pro` on OpenCode Go is a subscription model, not a free one.

## Not agent workers (unchanged)
Pipeline readers that call a model API directly are not routed through T3: the hy4 / kilo readers
(`--reader kilo:<model>`), and `reality_engine/answer/agy_call.py` (one headless `agy -p` run for the T-205
answer/grade arms; it owns the agy stream-json parser `parse_events`).

## Every start
- Brief with Goal/Files/Accept/Evidence/Stop if/Budget/Ticket (skill `worker-brief-merge`); read-only work says so.
- Paid models only with Shivam's OK. Set `REALITY_READ_HARNESS` when a harness (agy, Claude Code, opencode) reads
  pages (skill `read-provenance`).
