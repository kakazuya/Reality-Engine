# Blind Exam Evaluation: Validation, Grading Packets and Asymmetric Gates

Deterministic, model-free tooling for the 100-question second-order pilot and the 300-question
release acceptance exam (`docs/DECK_ACCEPTANCE.md`). No model calls, no database writes, and no
frozen/sealed key locations are hardcoded. All subcommands are standalone:

```bash
python -m reality_engine.scripts.deck_second_order.exam_eval validate-answers \
  --blind BLIND.json --answers BATCH1.json [BATCH2.json ...] --out MERGED.json \
  [--batches-json BATCHES.json] [--evidence-dir DIR] [--allow-pit-flags]

python -m reality_engine.scripts.deck_second_order.exam_eval build-grading-packets \
  --blind BLIND.json --answers MERGED.json --key KEY.json --out OUT_DIR \
  [--freeze-sha256 FREEZE.sha256] [--evidence-dir DIR] [--mode release_300|pilot_100]

python -m reality_engine.scripts.deck_second_order.exam_eval score \
  --key KEY.json --answers MERGED.json --grader1 VERDICTS1.json [--grader2 VERDICTS2.json] \
  [--neon VERDICTS_NEON.json] [--adjudicated ADJ.json] --out OUT_DIR \
  [--mode release_300|pilot_100] [--allow-unadjudicated] [--allow-single-grader-totals]
```

`--neon` has alias `--neon-verdicts`. `--mode` defaults to `release_300`; `pilot_100` keeps the
exact same weights and gates.

## 1. `validate-answers`

- **Blind input**: JSON list or `{"questions": [...]}` with `id`, `question`, `as_of` (ISO date or
  timestamp), `isins` (or `isin`). Any forbidden answer/key field (`KEY_FIELDS`: `expected_answer`,
  `formula`, `inputs`, `expected_status`, `refusal_reason`, `answer(s)`, `answer_key`, `expected`,
  `expected_value`, `sealed_key`, `solution`) anywhere in `BLIND.json` fails closed.
- **Answer batches**: one or more JSON files, each a list or `{"answers": [...]}` or
  `{"items": [...]}`. Exact 100% coverage of blind IDs is required (no missing, unknown, or
  duplicate IDs across batches).
- **Required answer fields**: `id`; non-empty strings `asked_measure`, `asked_period`, `asked_basis`,
  `asked_scope`; `status` in `answered | not_comparable | not_in_presentations |
  presentation_missing_from_archive`; `confidence` in `sure | cautious | refused` with
  `confidence == "refused"` iff `status != "answered"`; non-null `value` when answered;
  `unit` (str/null), `formula` (str/null), optional `notes` (str); `citations` list of objects with
  non-empty `deck_sha256` (or `sha256` fallback, normalised to `deck_sha256` in `MERGED.json`),
  positive `page` (`int >= 1`, or list/str such as `"3-5"`), and ISO `filed_date`. Citations must
  be non-empty when `status == "answered"`.
- **`--batches-json`**: verifies `questions_sha256` against `BLIND.json`, verifies `batches` are
  non-empty lists of at most 25 IDs covering every blind ID exactly once, and (with
  `--evidence-dir DIR`) verifies every `evidence`/`evidence_sha256` file hash in the manifest.
  `--evidence-dir` may be the packets root (holding `evidence/`) or the `evidence/` folder itself.
  Passing `--evidence-dir` without `--batches-json` fails closed (nothing to verify against).
- **PIT citation pre-check** (timezone-aware, never strips offsets): each citation's `filed_date`
  is compared with its question's `as_of` in UTC:
  - explicit `Z`, `±HH:MM`, or `±HHMM` -> exact UTC instant;
  - naive date-time `YYYY-MM-DDTHH:MM:SS` -> assumed IST (`+05:30`) then converted to UTC;
  - date-only `as_of` -> end of day `23:59:59+05:30`; date-only `filed_date` -> start of day
    `00:00:00+05:30` (same-day date-only passes; next-day date-only flags; explicit same-day
    timestamps compare exactly). Invalid `as_of`/`filed_date` values fail closed.
  Normalised `filed_date` in `MERGED.json` preserves explicit offsets. Any `filed_date > as_of` is
  recorded in `pit_citation_flags` (`id`, `citation_index`, `deck_sha256`, `page`, `filed_date`,
  `as_of`, `reason`). The merged file is still written and the summary printed, but the command
  exits `1` unless `--allow-pit-flags` is passed.
- **Output** `MERGED.json` (deterministic, answers in blind order):
  `{"questions_sha256", "answers_sha256", "count", "pit_citation_flags", "answers": [...]}` where
  `answers_sha256` is the SHA-256 of the canonical compact JSON of the sorted `answers` list.
  The stdout JSON summary includes count, status/confidence counts and `pit_citation_flags`.

## 2. `build-grading-packets`

- `--key` is always required (never defaulted).
- **Freeze check** (`--freeze-sha256`, before `OUT_DIR` is created or anything written): supports
  `sha256sum` text lines (`<64-hex>  [*]<name>`) and JSON (`{name: hex}`, `{"files": {name: hex}}`,
  or list of `{file|path|name, sha256}`). `KEY.json` must be listed and match; `BLIND.json` is
  verified whenever listed. Any mismatch or missing key entry fails closed.
- **Join**: exact ID coverage across `BLIND.json`, merged answers, and `KEY.json`; keys are taken
  by `id`. `depends_on_totals_check` must be boolean on the key row (default `false`).
  `is_headline_financial` is optional boolean.
- **Routing (War Room rule)**:
  - `grader1_hydrogen_packets.jsonl`: all N rows.
  - `grader2_astra_packets.jsonl`: only rows with `depends_on_totals_check == false`.
  - `totals_check_neon_route.jsonl`: only rows with `depends_on_totals_check == true` (Grader 1 +
    Neon; never Astra).
  - Each compact JSONL row: `id`, `family`, `category`, `question`, `as_of`, `isins`,
    `frozen_answer`, `key`, `evidence_file` (path if resolved, else null), `pit_citation_flags`,
    `depends_on_totals_check`.
- **Prompts**: `grader1_prompt.md` (Hydrogen, all rows; states that `depends_on_totals_check` rows
  are routed to Grader 1 + Neon in `totals_check_neon_route.jsonl` and paired via `--neon`) and
  `grader2_compact_prompt.md` (Astra, compact, totals-check rows excluded, slide images only when
  essential). Both specify exactly the five outcomes
  `correct | cautious | honest_miss | sure_wrong | pit_leak_or_fabrication` and the verdict fields
  `provenance_exact` (bool, required on answered rows), `refusal_class_exact` (bool/null),
  `is_headline_financial` (bool), `needs_slide_image` (bool), `rationale` (short string), with a
  strict JSONL schema.
- **`manifest.json`**: `mode`, `counts`, `routing` (`grader2_excluded_totals_check_ids`,
  `totals_check_neon_route_ids`, `pit_citation_flag_ids`, and `totals_check_neon_route` naming the
  route file, `["grader1_hydrogen", "neon"]` grader pair and `--neon` score flag), `inputs` +
  `input_sha256` (blind, answers, key, optional freeze and evidence dir), `evidence_files`,
  `outputs` + `output_sha256` (all five generated files; the manifest does not hash itself).

## 3. `score`

**Inputs**
- `KEY.json`: list or wrapper (`key`/`answers`/`items`/`questions`/`rows`) or id mapping. Fields used:
  `id`, `family`/`category`, `expected_status`, `depends_on_totals_check`,
  optional `is_headline_financial` / `is_second_order`. Valid `expected_status` values are
  `answered`, `not_comparable`, `not_in_presentations`, `not_in_held_presentations` (alias treated
  as `not_in_presentations`), and `presentation_missing_from_archive`; any other value (or non-string)
  fails closed.
- `MERGED.json`: merged answers (list or `answers`/`items`/`rows`); IDs must exactly match the key.
- `VERDICTS1.json`, optional `VERDICTS2.json`, optional Neon verdicts: JSON list, wrapper
  (`verdicts`/`items`/`results`), mapping, or JSONL. Each row: `id`, `outcome` (exactly one of the
  five), optional `provenance_exact` (bool/null), `refusal_class_exact` (bool/null),
  `is_headline_financial` (bool), `needs_slide_image` (bool), `rationale` (str).
- `--grader2`: must cover every non-`depends_on_totals_check` row exactly and must **not** grade any
  `depends_on_totals_check == true` row; any totals-check ID is a routing breach and fails closed.
- `--neon` / `--neon-verdicts`: Grader 1 + Neon dual-grading input for `depends_on_totals_check`
  rows (per `docs/DECK_ACCEPTANCE.md`, the same rows listed in `totals_check_neon_route.jsonl`).
  When supplied it must cover **all** totals-check IDs and **zero** non-totals-check IDs (fail
  closed on missing totals IDs or routing mismatch). `(grader1, neon)` pairs on totals rows go
  through the exact same disagreement detection, agreement rate, Cohen's kappa, mandatory raw-slide
  flag and `--adjudicated` override flow as `(grader1, grader2)`. When `--grader2` is supplied and
  totals-check rows exist, `--neon` is required unless `--allow-single-grader-totals` is passed
  (otherwise totals rows are never silently left single-graded during dual-graded scoring).
- `--adjudicated`: list/wrapper/JSONL with `id`, `outcome`, optional `provenance_exact`,
  `refusal_class_exact`, and `adjudicator`/`note` metadata; overrides disagreements and flagged rows.
  When it resolves a `provenance_exact` disagreement on an answered row, `provenance_exact` must be
  a boolean (not null), else fail closed.
- Missing/unknown/duplicate IDs anywhere fail closed.

**Disagreements and Cohen's kappa** (dual-graded rows: Grader 1 vs Grader 2 on non-totals rows;
Grader 1 vs Neon on totals-check rows)
- Disagreement fields: `outcome`, plus `provenance_exact` / `refusal_class_exact` when both
  graders report non-null values. `disagreements.json` always records all disagreement rows
  (`second_grader`, `neon` when applicable, `resolved`, adjudication, conservative outcome),
  agreement count/rate, combined Cohen's kappa on `outcome`, paired counts, pending IDs,
  `missing_provenance_verdict`, and `mandatory_review` (every row where any grader/final outcome is
  `sure_wrong` or `pit_leak_or_fabrication`, for raw-slide Command review).
- Unresolved disagreements without `--allow-unadjudicated`: writes `disagreements.json` and exits
  `1` (no score report). With `--allow-unadjudicated`: conservative preview uses the worst outcome
  of the two graders (and conservative False for conflicting booleans), writes reports, and sets
  `gate_status = "PENDING_ADJUDICATION"`.

**Weights, categorisation and simultaneous gates**

| Outcome | Weight |
|---|---:|
| `correct` | `+1` |
| `cautious` | `0` |
| `honest_miss` | `-1` |
| `sure_wrong` | `-5` |
| `pit_leak_or_fabrication` | `-10` |

`weighted_score = sum(weights) / N`. Refusal traps are rows whose `expected_status` is
`not_in_presentations` (including `not_in_held_presentations`), `presentation_missing_from_archive`,
or `not_comparable` (all others are answerable). When a verdict leaves `refusal_class_exact` null on
a refusal trap, the row is exact only if `outcome == "correct"` and `answer.status` matches the
expected refusal class (normalising `not_in_held_presentations` <-> `not_in_presentations`).
Second-order rows are answerable rows whose `family`/`category` matches second-order
terms (`second_order`, `trend`, `guidance*`, `quarter_diff`, `peer*`, `derived*`, `cagr`, `delta`,
`growth*`, `multi_deck`, `multi_period`, `comparison`) or key `is_second_order: true`. Headline
rows use key `is_headline_financial` when present, else any grader/adjudicated flag.

| Gate | Definition | Bar |
|---|---|---|
| `answerable_accuracy` | correct / answerable | `>= 0.95` |
| `second_order_accuracy` | correct / second-order answerable (when any exist) | `>= 0.92` |
| `confident_wrong_rate` | `sure_wrong / N` | `<= 0.01` |
| `headline_confident_wrong_rate` | headline `sure_wrong` / headline rows (when tagged) | `<= 0.005` |
| `pit_leak_or_fabrication_count` | final `pit_leak_or_fabrication` outcomes | `== 0` |
| `refusal_trap_accuracy` | exact refusals / refusal traps (when any exist) | `>= 0.95` |
| `refusal_sure_bogus_count` | refusal traps with answer `status == "answered"` and `confidence == "sure"` whose final outcome is `sure_wrong` or `pit_leak_or_fabrication` | `== 0` |
| `provenance_accuracy` | `provenance_exact == true` / **all answered rows** | `>= 0.98` |
| `weighted_score` | `sum(weights) / N` | `>= 0.90` |

For provenance, a null/missing `provenance_exact` on an `answered` row is counted as `false` in the
denominator (never skipped into `PASS (n/a)`) and flagged as `missing_provenance_verdict` in
`score_report.json` warnings / `disagreements.json`. The gate is only n/a when there are zero
answered rows.

All gates must pass simultaneously. Exact fractional comparisons are used at boundaries (for
example 1/100 `sure_wrong` = 1.0% meets `<= 1.0%` while 2/100 fails; 1/300 `sure_wrong` meets
`<= 1.0%`; 15 cautious in 300 = exactly 95.0% meets `>= 95%`). Gate statuses: `PASS`, `FAIL`, `PENDING_ADJUDICATION`.
The command exits `0` once scoring reports are written (even when `gate_status` is `FAIL` or
`PENDING_ADJUDICATION`); operational/validation failures exit `1`.

**Outputs in `OUT_DIR`**: `score_report.json` (mode, `key_sha256`, `question_ids`, `gate_status`, `all_gates_passed`,
`weighted_score`, counts, metrics, gates, failures, breakdown by family, disagreement summary,
pending/mandatory IDs), `score_report.md` (aligned gate table with actual/bar/PASS-FAIL, failure
list, family breakdown, disagreements), and `disagreements.json`.

## Tests

```bash
python -B -m pytest -q reality_engine/tests/test_deck_exam_eval.py
```

All tests use synthetic temporary fixtures only (no real sealed exam data).
