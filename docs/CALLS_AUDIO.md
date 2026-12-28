# Call recordings to text on Colab (T-263, pilot 23 Dec 2026)

**State: pilot, runner repaired after two reviews on 23 Dec; awaiting re-review. The full run has not been started. The accuracy bars are not met, so the text is for search only.**
Numbers, per-call tables and the unit forecast: `D:/RealityEngine/experiments/audio_colab_20261223/REPORT.md`.

## Parts

| file | where it runs | does |
|---|---|---|
| `reality_engine/scripts/audio_colab.py` | PC | controller: lease files, saving, stopping |
| `reality_engine/scripts/audio_colab_guard.py` | Colab | ends the machine by itself |
| `reality_engine/scripts/audio_colab_check.py` | both | result checks, address and token removal |
| `reality_engine/scripts/audio_colab_sweeper.py` | PC, task | independent cutoff: ends every session no live lease names |
| `reality_engine/scripts/audio_colab_queue.py` | PC | probes addresses, builds the queue |
| `reality_engine/scripts/audio_colab_store.py` | PC | the search-only text store |
| `reality_engine/scripts/audio_colab_relay.py` | PC | recordings refused to Colab |
| `reality_engine/scripts/audio_colab_worker.py` | Colab GPU | audio to timed words and voice segments |
| `reality_engine/scripts/audio_colab_text.py` | PC, no model | marked speaker turns; scoring |
| `reality_engine/scripts/audio_colab_freeze.py` | PC | picks unseen scoring calls before any engine hears them |
| `reality_engine/scripts/gpu_route.py` | PC | says whether this PC's own card may take a job |

## Method

- No voice filter. Each file is cut into consecutive pieces of at most 30 s at quiet points; `sent_s / duration_s` proves coverage.
- Text: Cohere Transcribe 2.0 (Apache-2.0). Second engines: Whisper large-v3 (Apache-2.0 weights, MIT runtime) and NVIDIA Parakeet TDT 0.6b v2 (CC-BY-4.0).
- Voices: NVIDIA Nemotron-3-Diarization (OpenMDW-1.1, at most 8 voices, so one label can stand for several analysts). NeMo's clustering diarizer (`msdd`) is available and did worse on kinds. pyannote community-1 was not used: it is gated behind a key.
- No figure heard from audio is sure. Each is `unsure`, carries `[?]` in `text_marked`, and records `agreed` when both second engines have it inside a run of 3 equal words.
- Speaker kind comes from the moderator's introductions; names from "line of X" and "hand over to X"; otherwise `speaker N`. Doubtful turns have `kind_unsure` with reasons.

## Run

```
python reality_engine/scripts/audio_colab_sweeper.py sweep | install | remove | status
python -m reality_engine.scripts.audio_colab_queue recording_only_since_2024.csv OUT [--catalogue calls_catalogue.csv.gz]
python -m reality_engine.scripts.audio_colab allow UNITS --reason "what for"
python -m reality_engine.scripts.audio_colab run --queue OUT/queue.jsonl --out DIR [--engines whisper,parakeet,cohere,nemotron,turbo,ultra]
python -m reality_engine.scripts.audio_colab_text merge --raw DIR --out DIR/turns
python -m reality_engine.scripts.audio_colab_store DIR/turns
python -m reality_engine.scripts.audio_colab_text score --turns DIR/turns --refs REFS
python -m reality_engine.scripts.audio_colab next --queues Q... --root DIR --done-in DIRS --batch 12
python -m reality_engine.scripts.audio_colab stop
```

Queue line: `{"id", "isin", "url"}` (https) or `file`; optional `call_date` (stored as "unknown" with the reason when not given, never guessed), `filed_at`, `company`, `sha256`, `duration_s`. A second line with the same company and address is refused, as are ids `failed`, `duplicates`, `rejected`, `unfinished` and two ids differing only in case.

### One command, one request

- `run` asks for at most one machine, once. It takes up to `--batch` (20) calls, and ends when that machine ends. No retry and no second lease. What is left is in `DIR/_run/remaining.jsonl`, for a later `run` that a person starts.
- Before the request: the account must read as empty, the sweeper must have a fresh heartbeat, the worst case (2.625 units) is booked against the allowance, and a lease in state `requested` is written and flushed.
- Only a clear success (the CLI succeeds and the session list shows exactly our T4) is used. Anything else (error, HTTP 503, timeout, crash, unreadable reply) may be a live machine: the lease stays open with its full booking. No error text is treated as harmless.
- **Any blocking lease blocks every start.** A lease blocks until `stopped_proof` passes (abandoned, stop accepted, two good empty account lists >= 60 s apart) or the sweeper closes it at hard end + 30 min. A new `run` with a blocking lease only asks the old machine to stop.

### Resume and the starter

- The "code commit" stored with each output is now `files-<SHA-256>` of the two files that decide the content, `audio_colab_worker.py` and `audio_colab_check.py` (line endings ignored), so an unrelated commit keeps saved work usable.
- `run --parts-from DIR...` (a run folder or its `_parts`) copies, never moves, the sound parts saved for the same recording. An older output that stored a git commit is taken only if both files were byte-identical in it (`git show`). The copies are sent to the machine, which runs only the missing engines; if the recording fetched there has another hash it drops them. A call with every engine saved is assembled on the PC without a machine.
- `next` takes the first rows of the shared view (below), at most 12, writes `DIR/cN_queue.jsonl` and runs `DIR/cN` (log `DIR/cN.log`), with engines `whisper,cohere,nemotron,ultra`, the parts of every earlier `DIR/cN` and of `--parts-from`. It starts only if every guard passes, inside the existing allowance, and never runs `allow`. With a blocking lease open (not proven stopped and not closed) it exits silently; the controller lock allows one copy. The hidden Windows task `RealityAudioColabNext` runs it every 10 minutes since 24 Dec 2026 (`D:/RealityEngine/experiments/audio_colab_20261224/start_next.pyw`, batch 11; a file `STOP` beside it pauses it). A manual `run` with its own queue ignores the split below.

### How the two cards share the list

There are no claim files. Both cards call `unfinished()`: the queue rows, in order, with no sound result in any folder of `results.json` (each card records its folders there) and no failure of **that card** still waiting. Both must be given the same queue files in the same order. Colab's rows are the first 36 of Colab's view.

- The first 36 rows (3 × 12) are Colab's. `next` takes only the first 12 of them, holding the controller lock.
- The local card takes the LAST row of its own view that is also in Colab's view behind the first 36 and not in the batch being heard (`batch.json`, written under the controller lock before the lease; left out while a controller runs or a lease is open), without any lock. When no such row is left (the front rows, and rows waiting only on Colab), it takes the controller lock without waiting, checks that no lease is open and that `gpu_route` allows local work (or Colab did not start), looks again, hears that one call while holding the lock and releases it. Otherwise it waits 60 s and asks again. The system frees the lock of a killed process.
- Why no row is in both hands. A front row is heard locally only under the lock `next` needs, with results read under that lock. A free row had at least 36 rows ahead of it when the local card looked; `next` takes it only when it is among the first 12, so at least 25 of the rows ahead must have got a result or a wait while that one call was being heard. With early release on proven stop, a failed or short lease can be followed by another start after 60 s instead of 2 hours (a normal batch takes ~60-90 min). The bound does not cover a manual run, repeated machine-free runs that only assemble saved parts, or rapid back-to-back failed leases.
- A call finished between the two views leaves the list for whoever looks later, so it is not heard again. Rows returning after a wait only move a free row further from the front.
- Time: the 24 Dec run heard 9 calls (7.76 audio hours) in 59 minutes. At that speed 12 calls that are all heard need about 77 minutes of the 90, 13 to spare; 11 leave about 19.

### Allowance and units

- `allow UNITS --reason TEXT` writes `~/.reality_audio_colab/allowance.json`: a new grant id, units, reason, time, booked, first balance. Every lease names its grant. Before each start the requests under the grant are counted again from the leases; a `booked` or first balance that differs, or a missing field, is a damaged allowance and nothing starts. No file or a time ahead of the clock means no start. A new `allow` is refused while a lease is open; it replaces the budget, so it is never a routine start-up step.
- Every request adds 2.625 units to `booked`, across runs, queues and restarts, and it is never reduced. This is a booking at 1.5 units/h: it limits the number of requests, not what Colab charges if both stops fail.
- The floor stays: the lower of (balance now) and (first balance under this allowance less booked), less 2.625, must be above 20. `--floor` cannot be set below 20. A floor, lease length, batch, unit figure or reading that is not finite and in range is refused before any booking.
- T4 only; a lease stops if the card differs, the charge is above 1.5/h or a second machine shows.

### Shutdown

- **Lease** `leases/<name>.json`: name, state, start, hard end (start + 100 minutes), worst case. Beside it: `.endpoint`, `.abandoned` (no controller is using it), `.stopped` (JSON proof: `stop_at`, `first_empty`, `second_empty` — stop accepted by Colab and two good empty account lists at least 60 s apart since then), `.closed`.
- **Early release of the next start (`blocking_leases` / `stopped_proof`).** An open lease may stop blocking the next start only when it is `.abandoned`, its stop was accepted (`stop_at >= start`), and two good account lists at least 60 s apart since then showed no machine at all (`rows == []`, not only not this one), all recorded in `.stopped` at or before `now + 2 s`. Any missing, damaged, unreadable, legacy empty, short-gap, or future-dated proof, or a list that cannot be read, proves nothing and leaves the lease blocking. If any machine appears on a live check while an open lease relies on `.stopped` proof (`stop_owned`, `cannot_start` with live `read_account`, or `allocate`), `.stopped` is removed and the sweeper is woken (`sweeper.wake()`). Both callers (`audio_colab.py` `run`/`next`/`allocate`, and `slide_feeder.py` `await_lease`/`one_lease`) share `blocking_leases()`.
- **A stop never closes or unbooks a lease.** Only `settle` closes a lease: after the hard end plus 30 minutes, when two good lists at least 2.5 minutes apart both lack the machine, always at the full worst case. The allowance still counts every lease under its grant, open or closed; `allow` still refuses while any lease is open.
- **Sweeper** (`audio_colab_sweeper.py`, hidden task `RealityAudioColabSweeper`, every 5 minutes and at logon) is the independent cutoff. Live = a sound record, not closed, not abandoned, not past its hard end. It imports nothing from the controller.
- **WHILE IT IS INSTALLED, THE COLAB ACCOUNT BELONGS TO THE RUNNER.** It stops every session this PC did not lease, CPU or GPU, including one opened by hand in a browser or from another PC, at any time, until removed. `install` refuses unless the session list is empty twice, 150 s apart; that does not stop someone starting one later. Run `remove` before using the account for anything else. `status` shows the task, heartbeat age from its content, whether the sweeper would allow a start, sessions, open leases and damaged files.
- **Damaged or old records.** A lease or `.closed` file whose fields do not fit together (duration 100 minutes, booked = worst case, closed after the grace with the one settle reason) protects no session and blocks new machines until removed by hand. Records of earlier versions are such files.
- **Clock.** The sweeper compares its clock with lease start and closing times and its own `clock` mark only: if one is more than 2 s ahead, it treats no lease as live, closes nothing and writes no heartbeat. It does not read the allowance or an earlier heartbeat. The runner checks the same lease and `clock` marks, and separately refuses a heartbeat or an allowance dated more than 2 s ahead. If the clock was wrong ahead and is now right, delete `clock` and future-dated records by hand.
- **Heartbeat.** The sweeper writes `sweeper.beat` only after a good list with no failed stop. A start needs the Windows task installed and a beat whose time, read from inside the file, is at most 10 minutes old; missing, ahead of the clock or from an older sweeper is refused (`remove` then `install` after any change to it). `remove` (or `uninstall`) deletes the beat at once. Any other word on the sweeper's command line is an error (exit 2) and does nothing.
- The machine also carries `audio_colab_guard.py`: at the lease end (90 minutes), or 10 minutes after the worker finishes, it releases the runtime with no PC.
- **Not proved on a real machine:** that `colab stop` ends it, that the list shows it, and that the machine timer's release works. If both releases fail or the machine never shows, nothing here bounds what Colab charges.
- Still open: the sweeper runs only while the user is logged on.

### Supervised first use

Not yet done. One person watches throughout; the whole Colab account is reserved until `remove`. Do (1), then (2) only if (1) passed.

1. Cutoff test, CPU only.
   a. Stay logged on. Check Colab "Manage sessions" by eye and run `python reality_engine/scripts/audio_colab_sweeper.py status`: no sessions, no damaged or open leases, clock correct. Stop if anything is uncertain.
   b. If an old task is installed, `remove` it with this revision and see that it is gone. `install` (two empty lists 150 s apart), then `status`: installed, fresh heartbeat, no sessions. Grant no units.
   c. In a blank notebook choose CPU, connect once without a lease, note its endpoint, start a 5-minute timer. See it in `status`. Watch the scheduled sweep in `sweeper.log` and "Manage sessions"; do not run `sweep` yourself.
   d. Terminate by hand at once on an error, a session that does not show or unexpected hardware, or at 5 minutes if it is still active or uncertain. Pass only if the log shows the scheduled stop and the endpoint disappears in "Manage sessions". Check balance and sessions again. If pausing, `remove` before sharing the account.
2. Seven calls, one start only. Keep the account reserved and the sweeper installed. Account empty, no open or damaged leases, balance above 22.625. Run `python -m reality_engine.scripts.audio_colab allow 2.625 --reason "seven supervised calls"` once and see `booked` 0 and `first` null. Run the seven-row queue once with defaults and a fresh `--out`. See `booked` 2.625; watch the machine's timer and the real shutdown. Terminate by hand on any doubt about the request, a timer failure or a session left at exit. No automatic restart and no new grant.

The full queue waits for both.

### Results and recovery

- **Every run writes into a fresh `--out` folder**; a non-empty one is refused, so nothing from an earlier run is reused. The next queue is `DIR/_run/remaining.jsonl`.
- Within a run, each engine's output is saved as it appears (`DIR/_parts/`). One test judges every saved part, fresh or old, before it is used, uploaded or skipped: bound to id, ISIN, call date, recording SHA-256, code hash and model revision, and passing the shape, timing and coverage checks of a finished result. A bad one is quarantined and only that engine is heard again. A `file` job is hashed on the PC and pinned; a `url` job is hashed on the machine each lease unless the queue gives `sha256`.
- **Same recording** (`same_recording`, used by both cards): id, ISIN and date match, and the SHA-256 the queue pins, or, with none pinned, the source address (`source`, a hash of it). Results saved before `source` existed have none and count. Saved parts without it are taken only if the queue that run was started with (`_run/remaining.jsonl` in the folder, or `<folder>_queue.jsonl` beside it) names the same address; otherwise the call is heard again.
- `DIR/<id>.json` carries a `seal` (SHA-256 of its content) and is written only after `audio_colab_check.py` passes: pinned model entries; pieces covering the whole length; for every speech engine at least 40 non-empty words a minute overall and 20 in every stretch of 5 to 10 minutes; voice labels over at least a fifth of every such stretch.
- The run's own records are in `DIR/_run/`: every unfinished row in `unfinished.json` with its reason, every refused queue line in `rejected.json`. The command exits 2 while either has anything.
- **Nothing is ever retired.** A failed call, whatever the cause, is only left for a while: 1 h, 4 h, 1 day, then 7 days each time (`failed.json`); after 4 failures it is also listed in `~/.reality_audio_colab/needs_a_look.json` and the log says LOOK AT. **A wait belongs to the card that failed**: Colab's are in `~/.reality_audio_colab/failed.json`, the local card's in its own `_run/failed.json`, and neither keeps a call from the other card. A Colab **machine fault** (no failure about a recording, and either the machine ended without one new sound engine output (the recording's details alone do not count), or no call finished and it was lost, stalled or all calls failed alike) sets no wait on calls, only on the next start: 1 h, then 4 h, then 1 day, until a sound engine output is saved (`pause.json`). If the next run meets the same calls with another machine fault, those calls do wait, so that they cannot stop the others.
- `audio_colab_text merge` refuses a folder that already holds results. The merge itself and `audio_colab_store` take a result only with a well-formed recording SHA-256 and a `seal` that recomputes; for a `file` job the recording is hashed again. For a `url` job the PC holds no bytes, so the recording hash is the one computed on the machine. The seal detects damage and edits, not a deliberate reseal. Results made before this change have no seal and are refused.
- A recording Colab cannot fetch is read into PC memory (certificates checked), uploaded to `gdrive_neo:InfoDiffusion_archive/call_audio/<isin>/`, verified, then sent to the machine. No SSD copy.
- Only progress lines come back from the machine; addresses and tokens are removed at both ends.

### Search only

Audio text is never sure. Every reply from a call store that holds it (`call_ask`: all five tools, called directly or through `dispatch`; `call_turns`: `lookup`, `get_statements`, `store_stats`) carries `search_only`, the warning, and `sure: false` on every record, nested ones too; the mark is added at those functions, and the store is known by folder, name and table (asked of SQLite), not by a flag. A file that is missing or whose schema cannot be read counts as audio. With no store named, the default `out/calls.db` is checked the same way. Merged files carry the warning on every turn and figure; merged figures say `unsure: true`, `sure: false`, with `agreed` recording only that the engines matched. The fact loader `query/v4/load_fact.py` refuses the store. Not covered: raw SQL on the store, and the internal `_parts` files. The store is built only by `audio_colab_store`; an unknown call date is NULL with `unknown: <reason>` as the printed date.

### Models

Main text: Cohere Transcribe 2.0. Default witnesses Whisper large-v3 and Parakeet v2; voices Nemotron-3-Diarization. Switches: `turbo` (TheStageAI/thewhisper-large-v3-turbo, CC-BY-4.0, plain Transformers, no token) and `ultra` (moondream/parakeet-ultra, CC-BY-4.0, plain Transformers 5.27.1 with the parakeet-tdt-0.6b-v3 processor and generation settings, which the ultra repository does not ship; the Photon engine is not used). Revisions are pinned in `audio_colab_check.py`. The controller reads Colab CLI replies for errors with quoted paths removed: a path containing `failed` once ended a live lease (23 Dec).

### Queue

One row per company and recording, direct audio first choice, newest first; market value order is dropped. Each address is probed once (2 kB, one request a second per site, certificates checked). Classes: direct, page, dead, refused, not_probed, duplicate; only direct enters `queue.jsonl`, the rest is `unresolved.csv`.

### Listening check (not done)

50 clips, seed 263: Gemini Hydrogen first, after its limit resets on 27 Dec; Owner is asked only if no model can.

## Faults met and handled

- Colab's own numba and torch break NeMo, so NeMo gets its own Python 3.12 environment with torch 2.8.
- faster-whisper needs the `nvidia-cublas-cu12` and `nvidia-cudnn-cu12` wheels.
- The `colab` command prints proxy tokens inside error text: every output passes through `scrub`.
- Git Bash rewrites `/content/...` arguments; call `colab` from Python.
- A recording link may answer with a web page: the worker lists it as failed, the freeze script checks duration.

## Measured on 23 Dec (T4, 5 tuning calls, 4.66 audio hours)

Two leases, 1.91 units (balance 280.57 to 278.66), no session left. Both extra starts came from faults: the first lease ended early on the quoted-path fault; one retry never created a machine (network reset).

| Witnesses beside Cohere | Figures both witnesses agreed | Wrong among agreed |
|---|---|---|
| Whisper + Parakeet v2, both (old) | 70.1% | 36 of 1183 (3.04 per 100) |
| Whisper + ultra, both | 75.2% | 34 of 1269 (2.68) |
| Whisper + Parakeet + ultra, all 3 | 68.3% | 30 of 1153 (2.60) |
| Whisper + Parakeet + ultra, any 2 | 92.8% | 71 of 1566 (4.53) |
| Parakeet + ultra, both | 84.1% | 61 of 1420 (4.30) |

Word error per 100 against the edited filed transcripts: Cohere 13.99 (main text, so unchanged by witnesses), Parakeet v2 15.32, Whisper 15.58, ultra 16.52. These are tuning calls; the frozen 7 were not touched, and the default witnesses are unchanged.

Turbo produced no output: CUDA out of memory on all 5 calls at batch 16 on a 16 GB T4. The batch is now 4; that has not been run. Leave the switch off until it has, because a failing witness fails the call, and twice retires it.

Scripts and numbers: `D:/RealityEngine/experiments/audio_colab_20261223/lease2/` (`compare.py`, `compare.json`).

## Queue from the 23 Dec list

2,873 rows: 2 direct audio, 2,844 page, 13 dead, 12 duplicate, 2 not probed (no answer), 0 refused. The pages are almost all BSE announcement PDFs that carry the recording link inside, so the media link must be read out of each PDF before this queue can run.

## Tests

`python -m pytest -q reality_engine/tests/test_audio_colab.py reality_engine/tests/test_audio_colab_runner.py reality_engine/tests/test_call_ask.py` (fake Colab, no units, about 15 s). The route check, starter and resume: `reality_engine/tests/test_gpu_route.py` (with `reality_engine/tests/fake_colab.py`). Covers the five reviews' injected faults, power loss, two starts, the guard against a local server, the sweeper against a fake account and the store through `call_ask`.

## Which card first (Owner, 24 Dec 2026)

Colab units come before this PC's own GPU for every model run (policy `colab-before-local-gpu`), existing units only. `reality_engine/scripts/gpu_route.py` enforces it: `may_run_local(workload, unsuitable="")`, or `python -m reality_engine.scripts.gpu_route WORKLOAD [--unsuitable TEXT]` (exit 0 allowed, 3 refused).

- Allowed only if a Colab lease is open or closing; or Colab cannot start now (the reason is named: heartbeat, clock or damaged lease, no usable allowance, allowance used up, balance at the floor, account unreadable or not empty); or `unsuitable` gives a written reason of 10+ characters. An error in the check itself also allows local work and says so.
- Otherwise: "Colab is free: start it first". `audio_local.py` asks before each call, never in the middle of one, every 60 s for at most 10 minutes by the monotonic clock, check time included, then goes on with "Colab did not start". If the starter task is off, that is a 10-minute wait before each local call while Colab is free.
- It books, starts and stops nothing. One account reading serves 5 minutes. Every answer is a line in `~/.reality_audio_colab/route.jsonl`.
- No Colab runner exists for these, so they pass a written reason and only leave a log line: `ar_ocr_reread.py`, `ar_queue.py`, `extract_deck_figures.py` (OCR check and gate), `tg_company_mentions.py`, `weekly_sebi_ingest.py`.
- Not wired (benchmarks, finished tests or superseded): `bench_method_c.py`, `embed_model_test.py`, `embed_prototype_compare.py`, `embed_video_chunks.py` and `eval_retrieval.py` (old bge-small), `reembed_gemma.py`, `ocr_device_bench.py`, `ocr_number_bench.py`, `run_embed_server.cmd`. Code outside `reality_engine/scripts` (processing, ingestion) was not wired.

Colab takes the queue from the front, 12 calls a start: 20 did not finish in 90 minutes on 24 Dec. The own GPU works from the end and skips finished Colab results.

## On this PC's own card (24 Dec)

`reality_engine/scripts/audio_local.py` does what the Colab worker does, on the RX 6700 XT through [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp) with Vulkan. No Colab, key or NVIDIA part.

- Engines (all F16 GGUF, pinned by SHA-256 in the script): Cohere Transcribe 2.0, Whisper large-v3, Parakeet Ultra, Nemotron-3-Diarization. Parakeet v2 is not run, so merge with `--second whisper,ultra`.
- The published speaker file streams with other settings than NeMo's `diarize()` (Colab). The runner makes `…-checkpoint-stream.gguf` from it with the checkpoint's five values; with the published ones wrong speaker names more than doubled.
- Same input (`queue.jsonl` lines), same pieces (`cut_points`), same sealed `<id>.json`; `audio_colab_text merge` and `audio_colab_store` take them unchanged. The `models` entries name the GGUF files, so `audio_colab_check.problems` model pins do not apply.
- Differences: Whisper gives segment times only (each word carries its segment's bounds; second-engine times are not used by the merge); Whisper decodes greedily where faster-whisper used beam 5.
- One result per finished call, renamed into place. A rerun hears only what has no sound result. A download cut off is deleted and fetched again. One runner per `--out` (file lock).
- A website that refuses a download (HTTP 401, 403, 406, 429) is asked once per run: its other queued calls are left unasked, and the refusal does not count towards the three faults that stop `audio_local.py` (27 Dec; `test_audio_local.py`). Nothing is done to get past the refusal.
- Failures wait as above; nothing is retired. A recording fault, a failed download or bad engine output waits its own call. Card, memory or program errors are held back until a call succeeds: two or more in a row with nothing heard between are the machine's (1 h pause, `_run/pause.json`; no wait on the calls, unless an earlier machine fault already hit the same calls). Three failures in a row stop the run and pause it 1 h. Windows task `RealityAudioLocal` starts it again every 10 minutes. Under 3 GB free RAM it waits up to 30 minutes.
- Nothing restarts it after a power cut: run the same command again.

```
python -m reality_engine.scripts.audio_local run --queue Q.jsonl --out DIR --models X/models --lib X/build/bin/Release/transcribe.dll [--limit N] [--done-in OTHER_RESULTS]
python -m reality_engine.scripts.audio_local --status --out DIR
python -m reality_engine.scripts.audio_colab_text merge --raw DIR --out DIR/turns --second whisper,ultra
```

`X` is `D:/RealityEngine/experiments/gpu_speech_20261224` (library built there with `cmake -DTRANSCRIBE_VULKAN=ON -DTRANSCRIBE_BUILD_SHARED=ON`, MSVC and the Vulkan SDK; numpy, psutil and gguf in its `venv`). Speed, memory and quality beside Colab: `X/REPORT.md`.

Tests: `python -m pytest -q reality_engine/tests/test_audio_local.py` (fake engine).
