# Standing-rules store (T-321)

One queryable row per standing rule, so a brief can attach only the rules that
bite it — with the reason each rule exists (the incident/failure behind the
fence), instead of trimming reasons away to fit an 8,000-character file.

Files in this change:

- `docs/rulings/rules_draft.jsonl` — the mechanical draft store (128 rows:
  118 live incl. 5 gate-ticket rows, 10 retired). Not yet curated.
- `docs/rulings/rules_draft_summary.md` — counts and the list of rows with an
  empty `why_incident` (these need Neon/Shivam).
- `reality_engine/scripts/rules_for.py` — prints the relevant rules for a brief.
- `reality_engine/scripts/render_rulings.py` — renders the short Markdown view.
- `reality_engine/tests/test_rules_store.py` — store/script tests.

## Fields (one JSON object per line in the store)

| Field | Meaning |
|---|---|
| `id` | `R-0001`, `R-0002`, … stable row id |
| `core` | `true` = hard limit, always attached by `rules_for.py` section 1 (draft proposals until Neon confirms) |
| `rule` | the rule, short and plain |
| `verbatim` | Shivam's exact words from `docs/rulings/RULINGS_VERBATIM.md`, else `""` |
| `why_incident` | the failure/incident/reason as written in the sources, with date; `""` if none was found (never invented) |
| `date` | date the rule was set (`YYYY-MM-DD`), else `""` |
| `tags` | from: merge, store_build, store_write, worker_launch, model_choice, quota, backtest, blind_period, docs, tickets, colab, ocr, fetch, security, machine, git, research_method |
| `role` | ceo, architect, vp, worker, checker, auditor, or all |
| `scope` | where the rule applies, in a few words |
| `boundary_proposal` | a machine-checkable boundary where one is obvious, else `""` |
| `test_proposal` | a proposed check/test where one is obvious, else `""` |
| `enforced_by` | check/hook/script name if the sources say one enforces it, else `none` |
| `status` | `live` or `retired` (retired rows come from `docs/rulings/RETIRED.md`) |
| `source_ref` | list of `file:line` refs the row was merged from (exact duplicates merged, all refs kept) |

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

Default store is `docs/rulings/rules.jsonl`; while the curated store does not
exist yet, `rules_draft.jsonl` is used and the output starts with
`DRAFT rules (not yet curated)`.

```
python -m reality_engine.scripts.render_rulings [--store <path>] [--out FILE]
```

Renders live rows only, grouped by first tag (round-robin thinned so every
tag appears), at most 8,000 characters, ending with
`full rows: docs/rulings/rules.jsonl`. Without `--out` it prints to stdout.
It never overwrites `tasks/RULINGS.md` — that switch waits for curation.

## Curation flow

1. **Ember drafts** (this change, T-321 step 5a): mechanical extraction only.
   No live rule was changed, promoted or retired in the draft.
2. **Neon curates**: confirm/adjust `core` flags, fill or accept the empty
   `why_incident` rows listed in `docs/rulings/rules_draft_summary.md`, merge
   the gate-ticket rows into their live rules or keep them separate, fix tags
   and roles, then publish the result as `docs/rulings/rules.jsonl`.
3. **Scripts enforce**: briefs attach `rules_for.py` output before a worker
   starts; `render_rulings.py` can replace the short `tasks/RULINGS.md` view
   only after curation; existing checks named in `enforced_by` (doc_gate,
   read_gate, harness_quota, …) keep enforcing what they already enforce.

Retiring a policy rule needs Shivam's OK: the row goes to
`docs/rulings/RETIRED.md` (wording/date/reason/replaced-by/scope) and the
store row flips to `status: retired` in the same change. Until curation, the
Markdown files remain the live wording; the store is a queryable index over
them, not a second authority.
