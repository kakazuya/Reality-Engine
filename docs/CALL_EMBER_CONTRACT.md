# Call Ember contract (T-326, 2026-12-11)

The one home for the earnings-call transcript reader's contract. Design
and measured source numbers: blueprint
`D:/RealityEngine/blueprints/concall_ember/blueprint.md` (sections cited
below); worker steps and tripwires: `worker_brief.md` in the same folder.
Code: `reality_engine/ingestion/call_extract_ember.py`, running on the
generalised AR runner (`docs/AR_ATOM_CONTRACT.md`, Ember bulk path).
Locked tests: `reality_engine/tests/test_call_extract_ember.py`
(SHA-256 in the blueprint folder; never edit after locking).

## Source

One row per BSE `CONCALL_TRANSCRIPT` filing in
`equity_intelligence.db` (`corporate_documents`), read read-only. The
original PDF is the reading source — BSE `source_url` first, then the
Drive mirror `gdrive:InfoDiffusion_archive/pdfs/<SYMBOL>/
CONCALL_TRANSCRIPT/<basename of local_file_path>` via `rclone copyto` —
sha-verified against `sha256_hash` where known, deleted after its shard.
The lower-cased `document_chunks` text is never read (blueprint sec. 1).
Filings with no `bse_dissem_ts` are excluded (no provable `known_at`;
`call_date` is never a time label), as are duplicates (same sha256 or
same ISIN on the same filing day; earliest kept); every exclusion is
listed with its reason in `excluded.csv`. Bulk order is bands A-F by
ISIN priority from the AR assignment (blueprint sec. 8).

## Prompt

`call_extract_v1.2026-12-11` (`PROMPT_V1` in the module, copied verbatim
from blueprint sec. 3; any edit bumps the version and voids the grade
marker). One call per transcript part: pages marked `=== PAGE n ===`,
parts capped at 110,000 characters at page boundaries, later parts
prefixed with pages 1-2 plus one overlap page; exact duplicate rows
from the overlap are dropped by the script. Fingerprint inputs: model
id, prompt text + version, part cap, gates version (`call_gates_v1`).

## Row contract

One shard row per accepted object; `record_type` is `statement`,
`number` or `guidance`. Scripts stamp identity (`doc_id` =
`cc:<corporate_documents.id>`, ISIN, symbol, `source_url`, `pdf_sha256`,
`part`), time (`known_at` from `bse_dissem_ts` by the 15:30 IST rule in
`ar_extract_vllm.known_at_for`, `filed_at` raw, `call_date` regexed from
pages 1-2, never a time label), place (`page`, `char_start`/`char_end`
in that page's text, `text_source=pdf_text`), provenance (`reader=
call-extract-ember`, `read_model`/`read_gateway`/`read_harness`,
`model_name`, `prompt_version`, `prompt_fp`, `read_at`, `extracted_at`,
`extract_run_id`) and status. Model fields fill only the kind fields
(statement text/topic/direction/period, number label/value/unit/scale/
period/basis/segment/snippet, guidance metric/period/low/high/unit/
direction/firmness/quote); script-computed fields are `value_inr`
(value x scale for INR), `revision_key` (`isin|metric|normalised
period`), `speaker_role` (participant list) and guidance `revision_of`
(loader-linked, never model output). Model-emitted
`status`/`known_at`/`confidence` are ignored.

## Gates (model-free; drops counted by reason in the manifest)

Verbatim copy on the cited page after whitespace normalisation only
(case-sensitive; wrong page and changed word drop). Speaker must match
the last turn label before the copy (cited page, then up to two previous
pages); `Management`/moderator/operator and participant-list analysts
drop `not_management`; a document with no turn labels keeps rows
`unverified`/`speaker_unchecked` (counted in the manifest
`drop_reasons` as `speaker_unchecked_rows`). Junk (under 6 words,
greeting/thanks/hand-over/safe-harbour/logistics) and off-list
`kind`/`topic`/`section`/`direction`/`firmness`/`metric` drop (valid
`NEW:` metrics pass). Numbers: `value_text` inside `snippet`, `value`
agrees with the printed digits within rounding, unit present.
Guidance: period present, `low <= high`, unit present with a number.
Statements are `verified` only when verbatim + speaker pass; numbers
and guidance always `unverified` with status_reason naming R-0015
(call figures match a held filing later, in the loader step — see
`docs/grading/number_rubric.md`). PDF outcomes `skip_cover_letter`
(one text page under 4,000 chars), `no_text_layer` and
`pdf_unavailable` are terminal manifests listed in `needs_text.jsonl`.

## Sharing Ember with the AR run (watcher)

The AR bulk run has priority; the call run slows down. A watcher thread
in the call runner (no model calls) reads the AR `ember_run_log.jsonl`
every 15 minutes and appends every decision to `lane_share.jsonl`:
AR trailing-2h docs < 240 halve slots (min 1; a second consecutive
breach at 1 writes the stop file, reason `ar_starved`); >= 275 with
call lane-error rate < 5% over the last 50 grows one slot (max
`--max-workers`, at most one add per 2 h); a silent AR log for 2 h
holds slots (`ar_log_stale`). Quality trips over the trailing 100
call docs (checked from 30 docs) write the stop file with the reason:
`parse_error` > 5%, `model_error` > 10%, gate drops > 40% of emitted
objects, `pdf_unavailable`+`no_text_layer` > 25%, `speaker_unchecked`
docs > 15%. `--lane-share-report` prints AR docs/h for the 6 h before
the call run and per 2 h window since, beside call docs/h and slots.

## Grade gate (before any bulk)

Trial: 20 calls, seed 326, bands A/B, at most one per company, at
least 3 from 2016-2020, redrawn on unreadable PDFs (recorded in the
trial summary). Precision: non-author grader, 60 rows (30 statements
per `docs/grading/statement_rubric.md` incl. its `qc` column, 20
numbers per `docs/grading/number_rubric.md`, 10 guidance), at most 2
per doc per kind, cited page text attached by `--grade-pack`. Recall:
grader lists gold on 3 random content pages in 10 trial calls; bars are
numbers+guidance >= 90% and business statements >= 75%. Operational
bars: `parse_error` <= 1 of 20, gate drops <= 40%, `speaker_unchecked`
docs <= 3 of 20. `--record-grade` writes the marker;
`--bulk`/`run_call_extraction(marker=...)` refuse before any model
call unless the marker passes at the current fingerprint (R >= 70% of
60, W+J <= 3, both recalls). The grader must not be the prompt/code
author (blueprint sec. 7).

## Outputs and commands

Worklist `.../call_ember/worklist.csv` + `excluded.csv`; shards
`shard_NNNNN`/`manifest_NNNNN` under `trial_v1/` then `shards_v1/`
(25 docs/shard, resumable; `ember_run_log.jsonl`, `needs_text.jsonl`,
`lane_share.jsonl` beside); PDF cache `D:/RealityEngine/
pdf_cache_calls` capped at 1 GB, separate from the AR cache. Live
stores are never written (the runner guard refuses the data dir and
`stores.json` paths). `--load` writes a NEW
`call_reads_ember_<YYYY-MM-DD>.db` (`call_statement`, `call_number`,
`call_guidance` with `revision_of` linked, `call_doc`, `build_run`);
it refuses an existing target. Moving rows into served stores is a
separate ticket (`hy4-store-load` skill), not this reader.

```powershell
python -m reality_engine.ingestion.call_extract_ember --make-worklist --db reality_engine/data/equity_intelligence.db --assignment D:/RealityEngine/rebuild_2026-12/checks/t313_atom_r3/assignment_ember_all.csv --out-dir D:/RealityEngine/rebuild_2026-12/call_ember
python -m reality_engine.ingestion.call_extract_ember --probe-go
python -m reality_engine.scripts.run_detached start --job-id call-ember-trial-v1 -- python -m reality_engine.ingestion.call_extract_ember --trial 20 --seed 326 --worklist D:/RealityEngine/rebuild_2026-12/call_ember/worklist.csv --shards-dir D:/RealityEngine/rebuild_2026-12/call_ember/trial_v1 --pdf-cache-dir D:/RealityEngine/pdf_cache_calls --lanes muse-code --workers 3 --per-lane-ceiling 3 --ar-log D:/RealityEngine/rebuild_2026-12/ar_atom_shards_r5/ember_run_log.jsonl --stop-file D:/RealityEngine/rebuild_2026-12/call_ember/STOP_TRIAL --extract-run-id call-ember-trial-v1
python -m reality_engine.ingestion.call_extract_ember --grade-pack --shards-dir D:/RealityEngine/rebuild_2026-12/call_ember/trial_v1 --seed 326 --out D:/RealityEngine/rebuild_2026-12/call_ember/trial_v1_grade
python -m reality_engine.ingestion.call_extract_ember --record-grade --marker D:/RealityEngine/rebuild_2026-12/call_ember/grade_marker_v1.json --counts R/P/W/J --recall-num FOUND/TOTAL --recall-stmt FOUND/TOTAL --grader <name> --verdict pass
python -m reality_engine.scripts.run_detached start --job-id call-ember-bulk-v1 -- python -m reality_engine.ingestion.call_extract_ember --bulk --worklist D:/RealityEngine/rebuild_2026-12/call_ember/worklist.csv --marker D:/RealityEngine/rebuild_2026-12/call_ember/grade_marker_v1.json --shards-dir D:/RealityEngine/rebuild_2026-12/call_ember/shards_v1 --pdf-cache-dir D:/RealityEngine/pdf_cache_calls --pdf-cache-max-gb 1 --lanes muse-code --workers 3 --max-workers 6 --per-lane-ceiling 6 --ar-log D:/RealityEngine/rebuild_2026-12/ar_atom_shards_r5/ember_run_log.jsonl --stop-file D:/RealityEngine/rebuild_2026-12/call_ember/STOP --extract-run-id call-ember-bulk-v1
python -m reality_engine.ingestion.call_extract_ember --status --shards-dir D:/RealityEngine/rebuild_2026-12/call_ember/trial_v1
python -m reality_engine.ingestion.call_extract_ember --lane-share-report --ar-log D:/RealityEngine/rebuild_2026-12/ar_atom_shards_r5/ember_run_log.jsonl --shards-dir D:/RealityEngine/rebuild_2026-12/call_ember/shards_v1
python -m reality_engine.ingestion.call_extract_ember --load --shards-dir D:/RealityEngine/rebuild_2026-12/call_ember/shards_v1 --out D:/RealityEngine/rebuild_2026-12/call_ember/call_reads_ember_<YYYY-MM-DD>.db
```

Long runs go through `run_detached` (`docs/ops/run_detached.md`);
creating the stop file stops a run cleanly (in-flight docs finish and
flush) — never kill the process. Lanes come only from `ae.LANES`
(Go, Muse Code); Zen names are refused everywhere.
