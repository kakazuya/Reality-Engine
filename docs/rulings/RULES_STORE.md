# Standing-rules store (T-321)

One queryable row per standing rule, so a brief can attach only the rules that
bite it — with the reason each rule exists (the incident/failure behind the
fence), instead of trimming reasons away to fit an 8,000-character file.

Files:

- `docs/rulings/rules_draft.jsonl` — the mechanical draft store (128 rows:
  118 live incl. 5 gate-ticket rows, 10 retired). Kept as the build input
  and as the fallback only while `rules.jsonl` is absent.
- `docs/rulings/rules_draft_summary.md` — draft counts and the list of rows
  with an empty `why_incident` (these need Neon/Shivam).
- `docs/rulings/rules.jsonl` — the curated store (T-321 step 5c, live):
  128 rows, 105 live, 7 merged, 13 retired, 3 deferred (after pass 3, 11 Dec). `rules_for.py` uses it by
  default; only `live` rows are emitted.
- `docs/rulings/proposed_retirements.md` — Neon `propose_retire` rows
  (8) with an empty `Shivam: ok / keep` column. Nothing is retired yet.
- `docs/rulings/NEEDS_SHIVAM.md` — 22 numbered questions, one per row whose
  `why_incident` contains `NEEDS_SHIVAM` (20 start with it, 2 embed it after
  the recorded incident: R-0092, R-0106).
- `docs/rulings/RULINGS_GENERATED.md` — the `render_rulings.py` view of
  `rules.jsonl` (at most 8,000 chars) for Shivam to review before it can
  replace `tasks/RULINGS.md`. `tasks/RULINGS.md` is not overwritten.
- `docs/rulings/curation_2026-12-11_notes.md` — copies of Neon's
  `batch1_notes.md` and `batch2_notes.md`, headed by batch.
- `reality_engine/scripts/build_rules_store.py` — mechanically builds the
  five files above from the draft plus the Neon batch outputs.
- `reality_engine/scripts/rules_for.py` — prints the relevant rules for a brief.
- `reality_engine/scripts/render_rulings.py` — renders the short Markdown view.
- `reality_engine/tests/test_rules_store.py` — store/script tests.

## Fields (one JSON object per line in the store)

| Field | Meaning |
|---|---|
| `id` | `R-0001`, `R-0002`, … stable row id |
| `core` | `true` = hard limit, always attached by `rules_for.py` section 1 (Neon-confirmed in the curated store; 12 live rows) |
| `rule` | the rule, short and plain |
| `verbatim` | Shivam's exact words from `docs/rulings/RULINGS_VERBATIM.md`, else `""` |
| `why_incident` | the failure/incident/reason as written in the sources, with date; `""` if none was found (never invented) |
| `date` | date the rule was set (`YYYY-MM-DD`), else `""` |
| `tags` | from: merge, store_build, store_write, worker_launch, model_choice, quota, backtest, blind_period, docs, tickets, colab, ocr, fetch, security, machine, git, research_method |
| `role` | ceo, architect, vp, worker, checker, auditor, or all |
| `scope` | where the rule applies, in a few words |
| `boundary_proposal` | legacy alias of `boundary` (kept in sync by the build) |
| `test_proposal` | legacy alias of `test_spec` (kept in sync by the build) |
| `enforced_by` | check/hook/script name if the sources say one enforces it, else `none` |
| `status` | `live`, `retired` (from `docs/rulings/RETIRED.md`), `merged` (Neon `merge_into` rows; never emitted), or `deferred` (Shivam 11 Dec: kept for later architecture, never emitted until he revives it) |
| `source_ref` | list of `file:line` refs the row was merged from (exact duplicates merged, all refs kept) |
| `boundary` | Neon's machine-checkable boundary, else `""` (curated rows) |
| `test_spec` | Neon's check/test spec, else `""` (curated rows) |
| `confidence` | Neon's confidence in the curated row (`low`/`medium`/`high`) |
| `decision` | Neon's decision: `keep`, `merge_into:R-xxxx`, or `propose_retire` |
| `curated_by` | `gemini-4-neon-xhigh 2026-12-11` on every curated row |
| `merged_into` | target row id, present only on `status: merged` rows |
| `retire_proposed` | `true` only on `propose_retire` rows (status stays `live`); set back to `false` with `retire_resolved` once Shivam decides |
| `pass3` | curation pass 3 (11 Dec): `decision` (keep/modify/retire/defer), `by`, `source`, `notes`. Applied from `D:/RealityEngine/blueprints/rules_curation/batch3_out.jsonl`, written by Claude Opus high because the Neon quota was out; folds Shivam's answers in `NEEDS_SHIVAM_answers_2026-12-11.md` |
| `verbatim_why`, `rule_before_pass3` | Shivam's own words for the reason; the wording a pass-3 modify replaced |
| `also_from` | on a merge target: the merged row's `source_ref` entries, plus its `verbatim` when non-empty and different from the target's |

Sources merged for the draft: `tasks/RULINGS.md`, the in-force wording in
`docs/rulings/RULINGS_FULL.md` (earlier-wording lines were used as evidence for
the live rule they became, not as separate rows),
`docs/rulings/RULINGS_VERBATIM.md` (exact words + reasons),
`docs/rulings/RETIRED.md`, AGENTS.md bold rulings, and the `Gate for ruling:`
tickets (T-158, T-184, T-206, T-265, T-266) in `tasks/TASKS.md` (those rows
carry `enforced_by: none` and the `tickets` tag).

## How to query

```
python -m reality_engine.scripts.rules_for --task "<brief text>" [--tags a,b] [--role worker] [--store docs/rulings/rules.jsonl] [--max 12]
```

Prints a `Rules:` block: section 1 **Core hard limits** (every live
`core: true` row, always), section 2 the top `--max` live rows matched by
tags (explicit `--tags`, else inferred from keywords in `--task`) and role.
Each line: `[R-id] rule — WHY: why_incident (enforced_by)`. Paste the block
into a worker brief so the worker sees the fence and its reason.

Default store is the curated `docs/rulings/rules.jsonl`; `rules_draft.jsonl`
is only a fallback while the curated store is absent (the output then starts
with `DRAFT rules (not yet curated)`). Rows with `status: merged` or
`status: retired` are never emitted; `retire_proposed` rows stay `live` and
are still emitted.

```
python -m reality_engine.scripts.render_rulings [--store <path>] [--out FILE]
```

Renders live rows only, grouped by first tag (round-robin thinned so every
tag appears), at most 8,000 characters, ending with
`full rows: docs/rulings/rules.jsonl`. Without `--out` it prints to stdout.
It never overwrites `tasks/RULINGS.md`. The generated view Shivam reviews
first is committed as `docs/rulings/RULINGS_GENERATED.md`; switching
`tasks/RULINGS.md` to it waits for his review.

## Build (step 5c, re-runnable)

```
python -m reality_engine.scripts.build_rules_store
```

Defaults read `docs/rulings/rules_draft.jsonl` and
`D:/RealityEngine/blueprints/rules_curation/batch1_out.jsonl` +
`batch2_out.jsonl` (notes beside them), and write `rules.jsonl`,
`proposed_retirements.md`, `NEEDS_SHIVAM.md`,
`curation_2026-12-11_notes.md`, and `RULINGS_GENERATED.md` into
`docs/rulings/`. The build is mechanical — it never changes a Neon
decision, invents a reason, or retires anything — and it fails loudly
(writing nothing) when a draft id is missing from both batches, appears in
both, or a merge target does not exist.

## Curation flow

1. **Ember drafts** (T-321 step 5a): mechanical extraction only.
   No live rule was changed, promoted or retired in the draft.
2. **Neon curates** (done, `gemini-4-neon-xhigh 2026-12-11`): confirmed core
   flags (12 live core rows), filled `why_incident`/`boundary`/`test_spec`,
   merged 7 rows (`merge_into`, provenance kept in `also_from`), and
   proposed retiring 8 rows. `build_rules_store.py` applies those decisions
   to publish `docs/rulings/rules.jsonl`.
3. **Scripts enforce**: briefs attach `rules_for.py` output before a worker
   starts; `render_rulings.py` can replace the short `tasks/RULINGS.md` view
   only after Shivam reviews `RULINGS_GENERATED.md`; existing checks named
   in `enforced_by` (doc_gate, read_gate, harness_quota, …) keep enforcing
   what they already enforce.

Retiring a policy rule needs Shivam's OK: the row goes to
`docs/rulings/RETIRED.md` (wording/date/reason/replaced-by/scope) and the
store row flips to `status: retired` in the same change. Until Shivam marks
a row in `proposed_retirements.md`, it stays `live` with
`retire_proposed: true`. The Markdown files remain the live wording; the
store is a queryable index over them, not a second authority.

**Pass 3 (11 Dec 2026).** Shivam answered all 22 NEEDS_SHIVAM questions. Outcome: 13 keep (reason replaced by his), 3 modify (R-0014 static ontology first; R-0015 also covers Ember reads, with a retire bar; R-0081 narrowed to personal identifiers, now core), 3 retire (R-0086, R-0101, R-0109; rows in `RETIRED.md`, AGENTS.md rules 3 and 11 marked), 3 defer (R-0103..R-0105; AGENTS.md rules 5-7 marked). Open: R-0020's 'regional text only when no English version' clause works against his stated reason (early regional notices); proposed change waits for his ruling. The R-0015 retire bar (100 figures, 20 companies, at most 2% off by over 1%) is the curator's proposal, not his.
