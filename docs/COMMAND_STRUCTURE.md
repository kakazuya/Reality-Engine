# Command structure (Owner, 22 Dec 2026)

Who takes which work, who may delegate, and how reports travel. It applies to every harness, device and model, and it
puts the first rule (nobody sits idle) into practice. His exact words: `docs/rulings/RULINGS_VERBATIM.md`. The military
terms were his analogy; the table is what they mean here.

| Level | Who | Takes | Delegates |
|---|---|---|---|
| Defence minister | Owner | Scope and high-level decisions, any cost | Through the daily meeting |
| Chief of Staff (since 26 Dec) | Claude Opus 5.6 | A situation report every 4 hours in a fresh session, and advice when the second in command asks. No jobs, no long reads | Never |
| Command | Claude Sonnet 5.6 medium = second in command (War Room, since 26 Dec); Gemini 4 Neon (xhigh) | Planning, splitting work, orchestration, final judgement. Not narrow single tasks | To captains and to Astra |
| Specialist, beside the captains | GPT 6.3 Astra (medium, high) | One narrow, very complex job that captains cannot solve; all checks and reviews while Opus is in orchestrator mode; Windows UI automation | Never. Works solo; may pair with another Astra on the same job |
| Captain | Claude Sonnet 5.6 (short checks only while the Claude week must last), Gemini Helium high (default Gemini captain since 25 Dec, Owner; Gemini 4 Hydrogen only when named), DeepSeek V4.1 Flash (`xhigh`/`max`) | One defined mission of ordinary difficulty | Alone, or with 1-2 workers |
| Worker | Muse Ember 1.1, or a captain's own peer | One bounded piece of a mission, and patrol | No |

## Change of command (Owner, 26 Dec 2026)

- **Second in command:** Sonnet 5.6 medium, in the same War Room thread, so notices, schedules and the wake script stay as
  they are. Where this file or another says "Opus" as commander, read the second in command.
- **Chief of Staff:** Opus 5.6, thread "Chief of Staff: Opus", woken every 4 hours in a fresh session. It reads HANDOVER.md, STATE and
  the board, writes at most 15 lines (what moved, what is stuck, the one correction) and ends. The second in command may ask it
  for advice with `t3_thread_send` when two honest attempts failed or a choice cannot be undone.
- **Claude's week must last** (no resets left until 1 Jan 23:30): about 12% of the week a day. No heavy work by Claude sub-agents;
  heavy and hard work goes to Astra, DeepSeek and Gemini.
- **Astra:** only work that cheaper models tried and failed, one specific job per thread, solo, medium effort. While its limit is
  about to be reset, as many jobs in parallel as the machines carry (`D:/RealityEngine/controller/command/briefs/astra_day/README.md`).
- **Velo (Spy Command)** may now carry project work, only inside `C:\Windows_T3`; it is a colleague's laptop: nothing else is opened.
- **Common folder:** project storage of every machine goes under `C:\Windows_T3` (`machines/WINDOWS_T3.md` once built).

## Two commanders and their captains (Owner, 22 Dec, 19:18)

**Mission of everyone until it is done (Owner, 22 Dec, 19:30), around the clock:** read all past investor presentations
and answer any investor question they can answer: first order (printed in one presentation) and second order (worked out
by putting two or more presentations together).

Owner talks only to the Opus 5.6 command thread ("Integrated Battle Command War Room", the hotline to the other two), his second in command. A Gemini 4 Neon thread is its peer and adviser.

```
Owner -> Opus 5.6 (about 70% of the areas)        <-> Neon xhigh (about 30%, and advice; keep its use low)
             |- Sonnet 5.6: trial follow-up, labels         |- DeepSeek captain 1 -> Muse Ember
             |- Helium: names of measures                   |- DeepSeek captain 2 -> Muse Ember
             |- DeepSeek captain 1 -> Muse Ember            `- GPT 6.3 Astra: only what the captains could not solve
             `- DeepSeek captain 2 -> Muse Ember
free models: on call for everyone, for bulk reading and collecting
```

Opus holds the first order: list of presentations, reading, checks, labels, facts, answers. Neon holds the second
order: questions that need two or more presentations, lining up the same measure across them, and the calculations.

**Three commands, by machine.** Thread titles start with the command's name.

| Command | Machine | Good for |
|---|---|---|
| Northern | Perfect_Machine (this PC, wall power, GPU free to use) | War Room, Neon, Astra, merges, tests on the main repository |
| Western | User2_HP | First choice for captains and bulk work. Nothing may come onto its screen or take focus |
| Eastern | MSI | Bulk reading; it has the least free memory |
| Spy | Velo (32 GB, 14 threads, fastest line) | Heavy processor work since 26 Dec, only in `C:\Windows_T3` |

Before starting a thread compare the machines (`t3_environment_read`: processor use and free memory). If this PC uses
more than one standard deviation above a laptop, the thread starts on that laptop, the one with more free memory first.
A program or sign-in missing on a laptop is set up by command itself (SSH first, then Windows UI automation; on the HP
only without touching the screen). `role_router.py` knows only this PC's subscriptions, so a thread on a laptop
cannot be reserved there: start at most 2 per subscription and note it on the board.

**One board, one owner per area.** `python -I -B reality_engine/scripts/command_board.py show` (file
`D:/RealityEngine/controller/command/board.json`). Claim an area before starting; a second claim is refused, so no
work is done twice. Write `note`, `stuck` or `done` in one line with where the evidence is.
It prints UTF-8, so a note with a rupee sign shows on any Windows console.

**Who decides what, so that nobody is flooded:**

| Decision | By |
|---|---|
| How to do the mission, which worker, fixes inside the claimed area | The captain |
| Merging after an independent review, a new mission, two captains wanting the same area | Their commander |
| An area moving between commanders, changing a gate or a rule, starting a full run | Opus, after Neon's advice |
| Cost over $2, deleting what is not backed up | Owner |

- A question goes on the board (`ask`) and the asker works on something else in its area meanwhile.
- Two honest attempts failed: `stuck`, with what was tried. The commander gives it to Astra with the evidence.
- A captain reports to its commander at the end of its mission, not at every step. Neon reports one summary to Opus.
- The command thread looks at the board and at waiting threads whenever it wakes, and by a timed check.
- **A job on a laptop goes out with `delegate_task`** (`target.environmentId`, `projectId`), not as a new top-level thread. Its end wakes
  the sender within about 10 seconds, also for later jobs sent to the same child (measured on User2_HP, 23 Dec). A top-level thread wakes its
  launcher once, for its first run only (`notifyOnCompletion`). A laptop thread cannot send to the PC: it is not linked back, on
  purpose. The patrol runs every 5 minutes as a local script without a model (`D:/RealityEngine/controller/command/jobs/patrol_gate/gate.sh`) and wakes the War Room only for `decision`, `failed`, `stalled`, `review` or an unreachable machine; a 3-hourly prompt is the fallback (23 Dec, usage audit: a model patrol re-read about 2 million tokens).
- **An author's own result is a rehearsal.** Before a result is said to hold, the version and the scoring rule are frozen, a
  checker of another model draws untouched cases, and both first scores are reported side by side: same measure, same kind of case,
  number of failures. Without that it is called provisional (23 Dec: question tool 150 of 150, then 21 of 34 on fresh questions).

**Free models first.** Bulk reading, collecting and first drafts go to a model whose listed price is 0 at that moment and
that passed a graded sample for this kind of work. Never a paid model of OpenRouter, Kilo, Zen or Go beyond the
subscription's own. Their output is evidence to check, never a grade.

**Usage.** No thread runs up its subscription: at most 2 workers at a time, no agent waiting in a loop, and stop taking new
missions below 30% weekly remaining, except Go at 10% weekly and monthly. PC and MSI share Go. HP uses another account whose reading is unavailable to the router.
The shadow planner refuses HP cards with `HP meter unknown`. Its weekly reserve is 10% for every pool.

**Tier shadow (23 Dec).** Freeze difficulty (1 lookup, 2 bounded check, 3 tested module or sample,
4 cross-module or hidden faults, 5 open design) and damage (low, medium, high) before routing.
Use the same parent goal for all tries and reviews. The first grade survives refusals and cancellations.
Ungraded reservations count as `no_tier`. Unknown repair and review links remain unknown. Try a script first. Command may consider
an eligible free model on tier 1–2 public or project work. Never relax the subscription allowlist.
Astra, Opus and Neon take tiers 1–2 in shadow only in the last weekly hour with forecast unused room.
After one repair with evidence, the third attempt must move up from worker to captain or captain
to specialist. A fourth attempt or no stronger eligible model goes to command. For tier 4–5 or high
damage require fresh cases checked by another family. The author never judges. See the shadow
comparison in docs/CONTROLLER.md. Only the existing live decision authorizes a reservation.

**Dispatch remains advisory.** Job finish and the PC tick share one planner under the board lock.
Command owns the cards and the actual decision. Honour `not_before`, retry refusals and keep recommendations fixed.
Reviews require an owner, deadline and author. Check overdue reviews by tier on every pass.
Before review, use `receipt_check.py` with the repository root and full commit or file and SHA-256. Compare the proposed alias with the reservation
and observed state. An uncertain start requires reconciliation. No automatic claims, launches,
or acceptance. See docs/CONTROLLER.md for the snapshot and the separate live fault gate.

## Choosing

1. Needs planning, several people or a judgement between results: command.
2. Narrow, and a captain failed at it or clearly would (deep bug, hard algorithm, subtle data fault): Astra. Give the
   goal, evidence, limits and accept check once, then leave it alone. No check-ins. Judge the result, not the method.
3. Everything else that is a defined mission: a captain. The captain decides whether to take workers.
4. Bounded lookups, sampling, patrol: a worker.

Role names for `role_router.py`: `planning` (command), `complex_solo` (Astra), `implementation` (captains plus Muse
Ember as a worker, 23 Dec), `review`, `routine_research` and `test` (captains and workers; Ember in `implementation`
and `test`, not yet in `review`). Review and test also admit solo Astra medium or high. The reviewer is never the author. Reserve and start as described
in `docs/CONTROLLER.md`. A quota reading may now be up to 1 hour old (was 10 minutes): T3 refreshes a provider's
reading only when that provider is used, so idle subscriptions were blocked. The starter rule (T-258) lets one job
through on a stale reading once its short window has reset and its long window is above the floor; all routes stay subscription-only.

Limits still in force: DeepSeek only off-peak (Mon-Fri outside 06:30-09:30 and 11:30-15:30 IST; the router checks
the IST clock and requested runway). A guard refuses all tools to Helium when it runs as a sub-agent in this checkout. As a
top-level captain thread it has tools; it writes only in its own worktree and mission folder, and another agent
reviews before anything is merged. Calling T3's `orchestrator_capabilities` with `refresh` renews the readings of
OpenCode, Codex, Claude and Antigravity; Muse's reading stayed old (22 Dec), which the T-258 starter rule now bridges
with one job at a time (see `docs/CONTROLLER.md`).
Independent review, tests, docs before merge, the $2 limit and the Never list all stay.

## Machine-first (Owner, 22 Dec 2026, part of the first rule)

The watchdog (`resource_watchdog.py`) skips the annual-report reader check when `ar_facts.db` had no write for 24 h: after a restart that query scanned 22 GB from a cold disk and held back every report (24 Dec). On the PC, `RealityEngineResourceWatchdog` checks for a missing resource watchdog every five minutes in the signed-in session. Create once from the canonical root with `pwsh -NoProfile -File reality_engine/scripts/install_watchdog_task.ps1`. The hidden task waits on `run_hidden.vbs` and `run_resource_watchdog.cmd`, ignores overlapping triggers, and has no execution time limit. The watchdog checks the existing process before starting. It does not replace a hung instance. Disable the task to suspend future launches without killing the current process. `patrol.py` reports one PC failure for a missing report or one older than 600 seconds. The normal digest deduplicates it and state-only keeps it present until recovery. Offline coverage lives in `test_watchdog_recovery.py`.

Run `python -I -B reality_engine/scripts/patrol.py --reader opus` on the PC. Each reader sees changes once.
Exit 0 means routine, 10 new action, 20 unreachable. Overflow waits for the next run. `--full HP/deck_full`
reads one record without advancing the cursor. Quota numbers label windows, not accounts. CPU under 20%,
RAM under 80% and at least 10 GB free signal spare capacity. A partial deck counts as done with exceptions.
Readers stall after 20 minutes without progress, fetch after 30. T3 run and unresolved request projections
are read only for supplied thread IDs. An idle warning requires an open board area.

Pipe one UTF-8 JSON object to `python -I -B reality_engine/scripts/patrol.py put --machine PC` (or MSI, HP).
Example: `{"job":"labels","area":"deck-labels","owner":"captain","state":"working","numbers":{"done":7,"expected_s":1800}}`.
States: working, blocked, failed, done. Optional text: thread, commit, branch, next, blocker, not_checked, report.
Use public labels only, no credentials or account IDs. UTC updated defaults to now. Limit 1,500 bytes after defaults. A file written by hand up to 16,000 bytes is trimmed (12 plain numbers, 160 characters a text, time turned to UTC) by `reality_engine/scripts/patrol.py`; one with a secret stays refused. The file name names the job: another name inside the record is not a fault.
Status lives under D:/RealityEngine/controller, D:/Eastern or C:/RE/Western in `status/JOB.json`. PC cursors
live in `status/seen`. Test with `python -B -m unittest reality_engine.tests.test_patrol`.

Only the final output is made for a human. Everything behind it is made for the model that reads it next.

- State is data: one small JSON record per job (id, owner, state, numbers, commit, next, blocker), read by a script that
  prints only what changed. No thread is read to learn a state that a record can hold.
- Work goes through files, commands, APIs and databases. A screen is the last resort, not a way to check.
- Reports between agents: result, numbers, commit, not checked. No prose, tables for show, HTML or Excel.
- A check is a command with an exit code. A model is asked only where judgement is needed, with the smallest evidence.
- Events wake agents. Nobody polls or waits where a finish signal can be sent.
- Independent steps run in parallel; long context is not reread; a result is computed once and referred to by hash.
- For Owner: the answer to an investor's question, the short progress message, decisions only he can make.

## R&D Center (Owner, 22 Dec 2026)

A standing thread, "R&D Center: Integrated High Command" (Astra medium, children DeepSeek or Muse), works on how the agents
operate, not on the project's data. Any commander or captain adds a requirement as one line to
`D:/RealityEngine/controller/rnd/requirements.jsonl` (problem, measure, goal). It runs every 3 hours in a fresh session and
keeps its memory in `lab.jsonl`, not in a long conversation. Each idea needs today's number, a pass mark set before the
run, and a result. What passes goes through an independent review; the War Room merges. It never asks Owner.

## Limits decide who works (Owner, 22 Dec 2026)

- **Orchestrator mode.** When Opus has less than 20% of its 5-hour limit left, it only commands until the reset: short
  messages, no own checks, tests, builds or long reads. Every check or review goes to Astra (medium or high) as one narrow
  prompt with its accept check, and Astra's result decides. Reasons: the GPT plan is about 5 times Claude's, the work
  does not stop, and a warm cache avoids paying for the whole context again after the reset.
- **Next job to the freest subscription.** Among those allowed for the job's role, take the one with most limit left for
  the time to its reset, over the 5-hour and the weekly window together. `role_router.py` decides.
- **Every machine carries work.** Patrols compare processor, memory and threads on the PC, MSI and HP; a laptop with free
  capacity gets the next scoped job. Harnesses stay up to date on all three.
- **Windows UI automation** is for jobs elevated PowerShell cannot do. Astra does it first; never on the HP's screen.

This replaces the 21 Dec routing (Opus only for planning, Sonnet only for execution, until 24 Dec) and the order of the
26 Nov ladder.

## When Owner asks a question

He may ask any agent in any thread. A worker or captain answers what it can answer from evidence. If the question needs
a wider view, a decision or another thread's work, it passes the question and its evidence up, in the end to the
command thread named in `tasks/STATE.md`, and tells him so. He does not have to carry messages between threads.

## Reports go one level up

Everyone looks around their own area once their task is done, within the permissions they have.

```
worker sees a fault -> can fix it in scope?  yes -> fix, report it done
                                             no  -> captain
captain             -> in scope?             yes -> does it, or sends a peer or worker
                                             no, or severe -> command
command             -> decides and sends the work down
                       only cost, un-backed-up deletion or a severe danger -> Owner
```

- Nobody waits for the assigned task to finish before reporting something severe.
- A report says what was seen, the evidence (file, row, number), how bad it is, and what the reporter suggests.
- Orders for a found fault go back down the same way. A worker never asks Owner.

## Owner is asked only in the daily meeting

- **Only two things need his approval: spending (over $2 for a task) and deleting data that is not backed up.** Everything
  else, including when to start a free run whose gate has passed, is decided inside the structure.
- Questions for him go to `tasks/DAILY_MEETING.md`: the question, why it is his, the recommendation, and what goes on
  meanwhile. Command takes them up when he opens the meeting. Work around an open question; do not wait for it.
- Interrupt him at once only for something very severe that needs his action: money being spent, data being lost, keys
  exposed, or a machine in danger.

## Command wake, round 3 (self-waking command)

Files: `reality_engine/scripts/command_wake.py` (`run`, `run --dry`, `status`, `install`, `remove`),
`reality_engine/scripts/patrol.py` (`present()` and `--state-only`; a lead thread whose worker is running counts as running, not stalled; a status file needs only job, machine, state and time, missing fields are filled), `reality_engine/scripts/wake_tick.cmd`
(the task action; it starts `wake_tick.ps1` through `run_hidden.vbs`, because `powershell -WindowStyle Hidden`
still flashes a window: every Windows task on this PC starts that way or with `pythonw`; the launcher hands the file to `cmd.exe`, because opening it directly brings up Windows' "Open File - Security Warning": the files here carry the Codex sandbox's low integrity label). The Windows task `RealityEngineCommandWake` runs every 5 minutes, hidden, on battery too,
single instance, and is created **Disabled** by `install`, run
from the main checkout; command enables it. One tick: take the file lock (held, end there); read what is wrong now from `patrol.py --state-only`
(decision, failed, stalled, unreachable at the 3rd miss in a row, new review; `review PC/...` War Room records
excluded); keep one small JSON state file (`D:/RealityEngine/controller/command/wake_shadow/state.json`:
conditions with first_seen/last_sent/times_sent/neon_sent, per-machine misses, War Room sends of the last 24 h,
the limit latch); a condition no longer present is deleted, so its return is new, but while a machine does not answer its open conditions stay as told. Send one fixed-word message
(machine, job, kind, how long) to the War Room when a condition was never sent, or is still there 60 minutes
after the last send (at most 4 times, then 6-hourly); caps 6 an hour and 40 a day. While the War Room runs a
turn, hold non-severe sends; failed/stalled/unreachable still go (T3 queues them). Latch a five-hour limit
under 20% with its reset: send "limit back" 5 minutes after the reset; if the War Room has been idle 45
minutes while work is active, send "still running, look at it" at most once in 2 hours. While the limit is
under 5%, or a War Room send failed twice, the same message goes to Neon's thread once per condition with
"Opus is out until HH:MM; act on these only". `last_sent` is written only after a send succeeds; a broken
state file is kept aside as `state.json.broken-*`, restarted empty, and told in one line. The reader-dead
stall in `patrol.py` (a deck job's own `at` older than 10 minutes stalls at the first look) is kept from
round 2. Every look also remembers since when a job shows the same progress (`status/seen/wake.json`), so a job that
answers but does nothing is `stalled` after its `expected_s`. A limit reading that
failed (`quota-*`) never wakes the command. A review is told once and never repeated; after "limit back"
the old low reading no longer counts. A reading older than 30 minutes counts only when it was low and its reset is
still ahead (`reality_engine/scripts/command_wake.py`, tests in `reality_engine/tests/test_command_wake.py`). Replay of one night (3.17 h): 7 wakes, every severe line at once. Tests:
`reality_engine/tests/test_command_wake.py`, `reality_engine/tests/test_patrol.py`. A finished record is moved to
`status/old/` by the command once it has been dealt with. Not proven: a send while the limit is used up, and Neon's deputy
message in real use. A deputy dry run is `test_deputy_dry_run_exact_message_once` in
`reality_engine/tests/test_command_wake.py`: War Room at 3% limit, exact Neon message shown, repeated ticks send it once.

**MSI silent alert (25 Dec 2026).** In addition to the unchanged 3-miss `unreachable` escalation for all hosts, `command_wake.py` raises `"MSI silent"` (`MSI/heartbeat/silent/`, formatted `MSI silent <dur>`, kind `silent` in `KINDS` and `SEVERE`) after **2 consecutive missed MSI heartbeats** so the War Room wakes even while busy. It is sent **once per outage** (never repeated every 5 minutes or hourly during the same outage) and auto-clears when MSI answers again, so a later outage raises it once more. HP and PC keep the 3-miss `unreachable` threshold.

**MSI pre-login Wi-Fi watchdog (25 Dec 2026, not installed yet).** After Windows Update KB5143899 rebooted MSI without logging a WLAN attempt for 9 h 12 m pre-login (`D:/RealityEngine/controller/rnd/msi_wifi_20261225.md`), `reality_engine/scripts/msi_wifi_watchdog.py` and `reality_engine/scripts/install_msi_wifi_watchdog_task.ps1` prepare hidden task `RealityEngineMsiWifiWatch` as `NT AUTHORITY\SYSTEM` (`LogonType = 5`, `RunLevel = 1`, `BootTrigger` type 8 + `PT2M`, `Hidden`, `MultipleInstances = 2`). It probes read-only first, never touches a healthy Ethernet or Wi-Fi link, fails closed without `D:/Eastern/wifi_watch/config.json` allowlist, retries only approved saved profiles with `120 -> 240 -> 480 -> 900 s` backoff, and writes `D:/Eastern/status/msi-wifi-watch.json` (`<= 1,500` bytes, `patrol.py`-compatible) only on state change or every 30 min while healthy. See `machines/MSI_LAPTOP.md` for Ethernet/alternate-profile checks and the attended reboot test runbook.

**Fallback repaired, 23 Dec 22:30.** Two failed sends used to lock the War Room out for good: every later wake went to Neon with an old
reset time. Now the War Room is tried first on every tick; the deputy gets a message only after that try failed (from the second failure on)
or below 5% of the 5-hour limit, and the first line says which. Until 27 Dec 23:44 IST the deputy is the R&D Center (Astra), afterwards Neon.
A send may take 25 s instead of 12: a send that timed out may still have arrived, so a message can come twice.
No send starts later than 88 s after the tick began, so the state is saved inside the task's 2 minutes. A low limit ends at its own reset
even without a new reading. Messages to the deputy count against the same caps (6 an hour, 40 a day).

## HP sees PC loss (23 December 2026)

File: `reality_engine/scripts/pc_loss_watch.py`; installed on User2_HP as task `RealityEnginePcLossWatch` by
`reality_engine/scripts/install_pc_loss_watch_task.ps1` (`-Remove` deletes it; deployment script is
`C:\RE\Western\out\watch\pc_loss_watch.py`). Hidden `pythonw` task, every minute: TCP probe PC Tailscale/LAN 3773 and 3389
(PC `192.0.2.1`, LAN `192.0.2.1`). The interactive task needs a signed-in user after a restart. Misses older than
3 minutes do not count; three misses plus one 10-second confirmation probe write `C:/RE/Western/status/pc-lost.json`
(`state=lost`, `lost_at`, `first_miss`, a stable `event_id`, HP `slices` each labelled `last reported` with its age at
detection; over 30 minutes is `not proved running`). This proves only **not reachable from the HP**, nothing about power
or controller health; any accepting port can mask a failed controller. Running reads continue and nobody on HP makes new
claims, merges or reassignments. State is `C:/RE/Western/pc_watch/state.json`, checked whole and restored from a valid
public loss if broken; healthy and still-lost minutes write nothing and overlapping ticks serialize. PC back writes
`state=back`, `back_at`, `gap_seconds`, `slices`; recoveries remain in the public file's `gaps` list under stable event ids.
`patrol.py` prints pending gaps first inside the 2500-char/25-line budget, under one lock around read, decide, print and
acknowledge (acknowledge only after printing; `--state-only` never consumes), and reports a broken record once as `gap
record broken` without hiding other HP jobs; output without gaps is unchanged. Tests: `reality_engine/tests/test_pc_loss_watch.py`,
`reality_engine/tests/test_patrol.py`, `reality_engine/tests/test_command_wake.py`; disable with
`schtasks /Change /TN RealityEnginePcLossWatch /DISABLE` on HP.

## One register for rules, temporary rules, priorities and preferences (23 Dec 2026)

Models and plans are compared by the estimated share of the monthly subscription used for each accepted result
(`plan-usage-metric` in `reality_engine/scripts/policy.json`, 24 Dec 2026; it replaces `no-dollar-metric`): not by tokens, not by dollars.

Files: `reality_engine/scripts/policy.json` (register), `reality_engine/scripts/policy.py` (CLI), `reality_engine/tests/test_policy.py`
(tests); `reality_engine/scripts/policy.lock` is gitignored. `policy.json` holds one record per rule: `id`, `kind`
(`ruling`, `temporary`, `priority`, `preference`), `subject`, one-line `text`, `scope` (`all`, or one key of `role`,
`machine`, `provider`, `area`), `from`, `until` (date, timestamp or `event: ...`; required for `temporary`), `source`,
`set_by`, `enforced_by` (`agents read it` or `{script, check[, value]}`), `replaces`, `ended`; `words: "to be recorded"`
marks HANDOVER entries whose wording is not yet verbatim. `add` and `end ID --reason` write under a sidecar lock with
atomic replacement; `history` is append-only and rules are never deleted.

`policy.py show [--role R --machine M --provider P --area A]` prints active matching rules in fixed order: the five
Never rules from `tasks/RULINGS.md ## Never` first, never cut, then temporary rules, then the rest by role
(`planning`, `worker`) and priority. Output is at most 1,500 characters; when lower-priority rules are cut the last
line names their ids (`+N more: id,...`). Never rules still print even if a test limit is smaller. Text fields use
"the owner" and "the private Manual Dumps folder", never the name or the real path; `check` rejects a personal name in
`text`, `set_by` or `subject`. `check` also checks sources against `RULINGS_VERBATIM.md` headings, `tasks/RULINGS.md`
headings, `HANDOVER 23 Dec` only with `words: "to be recorded"`, and `public_api.py` for the machine-checked cap. It
flags expired rules still quoted in live docs, two active rules on one subject, and machine-checked values that differ
from `role_router.json`, `role_router.py` or `public_api.py`. Missing or invalid fields fail in `load()`, so a broken
register prints one `POLICY REGISTER BROKEN: ...` line in the CLI, session start, worker briefs and the wake tick, and
stops nothing.

Dates: a date-only `until` ends at 00:00 IST at the START of that date; a timestamp ends exactly at its instant; an
`event:` never expires and event-based temporary rules are closed with `end`. Expired and ended rules stay in the
file. A read never writes the register or its history. The real five-minute `command_wake.py` tick on the main
checkout (not a dry run, reviewer or worktree) tells the War Room once per newly expired rule; the told ids live in
`policy_told.json` beside the wake state, outside git, so branches never record "told". The wake tick also sends one
`POLICY REGISTER BROKEN` line when the register is unreadable.

Session start (`load_context.py` build and handoff) carries the active policy for its role, with the Never list first
in the 2 KB SessionStart preview. Worker briefs carry it too: `context_pack.py` for dsh workers (machine from the
host, provider from the `WORKER_MODELS` entry) and `hp_worker.py` for HP (`--role worker --machine HP --provider
opencode`). Every manual brief opens with `python -I -B reality_engine/scripts/policy.py show --role <role> --machine
<machine> [--provider <provider>]`. Only dsh and HP briefs attach it automatically; agy, gemini and T3 `delegate_task`
briefs rely on this manual step and nothing checks it. Owner's words in `docs/rulings/RULINGS_VERBATIM.md` are never
edited or shortened.

The router still keeps its validated `role_router.json` copy; `policy.py check` compares the register against the
DeepSeek peak hours, Claude 20% floor and OpenAI daily cap. The router's 20% `mode()` floor is unchanged and still
enforced while the `claude-full-till-reset` temporary rule is open. Details, source gaps and the proposed retirement
of the old supervised intake are in `docs/CONTROLLER.md`.
