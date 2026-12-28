# General Context Assembly, Offline Task Planner, Acceptance Contracts, and Reviewed Offline Workflow (Review Candidate v5.1)

Versioned offline execution-controller candidate turning a one-line natural-language request into a scoped, evidence-bearing, resumable proposal plan (`PLAN_SCHEMA_VERSION = 2`), a verifier-authoritative frozen task acceptance contract (`CONTRACT_VERSION = 1`), and a reviewed offline workflow (`WORKFLOW_VERSION = 3`) ending strictly at `accepted_offline` (or an explicit fail-closed refusal/hold).

Status: **Enabled for supervised PC trials.** Read [the T3 operating guide](T3_SUPERVISED.md) first. The [independent offline recheck](D:/RealityEngine/reports/2026-12-21_round5_recheck/report.html) verified the prior frozen revision. The live PC catalogue now records the supervised rollout. Prior review receipts stay bound to the prior catalogue. There is no automatic launch, paid model call, merge, publication or live store write.

## Files

Original five candidate paths:
- [context_planner.json](../reality_engine/scripts/context_planner.json): catalog schema v1 (`CATALOG_VERSION = 1`). Holds policy limits, `routing_aliases`, `intent_vocabulary` (`primary_source_objects`, `reference_source_objects`, `subordinate_noun_cues`, `operations`, `objects`, `qualifiers`, `basis_aliases` including standalone/individual/separate/group-figure paraphrases, `method_cues`, `delivery_exclusion_cues`), forbidden-path/content patterns, escalations, sources, rules (with verbatim anchors and rationale), decisions, experiments, assets, and 12 task definitions including `optional_objects` and structured `acceptance_spec` metadata for domain-verified tasks (`filing-pair-reconcile`, `fast-fix-loop-regress`).
- [context_planner.py](../reality_engine/scripts/context_planner.py): stdlib-only planner engine exposing typed contracts (`ConstraintSpan`, `InstructionSplit`, `RoutingConstraint`, `ParsedIntent`, `PlanStep`, `MatchCandidate`, `OmittedItem`, `SourceRef`, `BoundaryReport`), `parse_intent`, `reconcile_advisory`, `verify_plan_conformance`, `evaluate_readiness`, `plan_request`, `verify_resume`, `list_catalog_tasks`, and `cli`. Projects host-configured absolute input paths (e.g., `decision_log`) to logical `<host_source:*>` aliases in worker packets without disabling leak guards.
- [workflow.py](../reality_engine/scripts/workflow.py): narrow `+6/-0` offline entry points: `plan` (legacy read-only preview delegating to `context_planner.cli`) and `review` (reviewed offline workflow delegating to `offline_review.cli`). All existing workflow subcommands stay unchanged.
- [test_context_planner.py](../reality_engine/tests/test_context_planner.py): 109 focused offline planner tests covering original regressions, Round 3 families A–E, Round 4 basis/action/exclusion/routing regressions, and Round 5 `at`/`with` effort, participial vs imperative verbs, basis conflicts, excluded method/delivery separation, and unrelated board-hit non-masking.
- [CONTEXT_PLANNER.md](CONTEXT_PLANNER.md): this specification, architecture drift matrix, migration notes, blind-worker mechanism, and verification guide.

Focused offline acceptance, adapter, workflow, and test modules:
- [acceptance_contracts.py](../reality_engine/scripts/acceptance_contracts.py): verifier-authoritative versioned acceptance contracts (`CONTRACT_VERSION = 1`, `obligation_proof_map`), closed trusted verifier registry (`TRUSTED_VERIFIERS`: `paired_filing_reconcile_v1`, `scoped_regression_v1`, component-only `declarative_json_v1`), recursive public-vs-restricted evidence anchor validation (`validate_evidence_anchor`, `_scan_recursive_restricted`), monotonic contract verification (`verify_monotonic_contract`), and criterion-by-criterion pure-Python domain evaluation (`evaluate_candidate`, zero worker code execution or dynamic imports).
- [decision_adapter.py](../reality_engine/scripts/decision_adapter.py): post-plan Decision 2 review packet builder (`build_review_packet`, `verify_plan_projection_consistency`), strict Gemini Decision 2 SystemOne response parser (`parse_decision_response`), typed 12-field `ReviewCorrelation`, exact `Decimal` top-two gap (`>= 0.15`), and offline injected transport seam (`run_injected_transport`).
- [offline_review.py](../reality_engine/scripts/offline_review.py): persistent, atomic, sandboxed reviewed offline state machine (`WORKFLOW_VERSION = 3`) with `start_run` (including pre-review `awaiting_evidence` hold for unanchored domain tasks), `export_review`, `export_assignment`, `controller_audit`, `handoff_owner`, `ingest_review`, `replan_run`, `submit_candidate`, `accept_candidate`, `resume_run`, and `cli`.
- [test_offline_review.py](../reality_engine/tests/test_offline_review.py): 48 focused tests covering Decision 2 packet/adapter, 12-field correlation, `Decimal` gap, v4 component preservation, domain E2E CLI roundtrips, monotonic replans, forged-stage/expiry/tamper integrity, and default-root CLI execution.
- [test_acceptance_contracts.py](../reality_engine/tests/test_acceptance_contracts.py): 25 focused tests covering exact `Decimal` 1% boundary + zero handling, paired-filing domain edge cases & counterexamples, scoped-regression counterexamples, 3rd unseen data-only overlay task reusing a verifier, uncovered/unknown verifier tasks blocking completion, explicit owner handoff, contract tampering, and run-ref routing pin checks.
- [test_round5_hardening.py](../reality_engine/tests/test_round5_hardening.py): 45 focused corrective & proactive hardening tests using fresh independent fixtures (`MERIDIAN_SYN`, `alpha.db`) covering Families A–F, all disclosed mid-run semantic/local-basis/multi-value/year/unit/guidance-value/malformed-nested-data findings, verifier-authoritative exact canonical contract completeness (including rejecting `"Reporting unchanged row counts"` and extra conjuncts), cross-run `run_id` replay, filing conflict vs restatement, and mixed regression diffs (including CLI exit-2 malformed-input verification).

Untouched: `role_router.py`, `role_router.json`, `workflow_context.py`, `docs/CONTROLLER.md`, `AGENTS.md`, `tasks/*`, `DECISION_LOG.md`, other test suites, and frozen replay archives.

## Data Flow

```text
one-line immutable request + trusted host inputs
  -> canonical outer root + handoff validation (load_context.handoff)
  -> deterministic parse_intent (at/with effort, read-only modifier masking, participial vs
     imperative verbs, standalone/separate/group-figure basis aliases & excluded_bases,
     excluded_methods vs excluded_actions, excluded_deliveries vs excluded_objects,
     routing pins & exclusions, ConstraintSpan provenance)
  -> compatibility filter BEFORE scoring + optional-object dominance for paired+guidance
  -> order-independent bound-ticket board checks + transitive blocked_by + byte-budgeted packet
     (host-configured absolute paths projected to <host_source:*> aliases in worker view)
  -> independent verify_plan_conformance + evaluate_readiness
  -> [LEGACY PREVIEW ONLY: workflow.py plan -> PLAN_SCHEMA_VERSION=2 preview (NOT a review receipt)]
  -> [REVIEWED PATH: workflow.py review (WORKFLOW_VERSION=3)]
       start -> derive & freeze verifier-authoritative AcceptanceContract (CONTRACT_VERSION=1)
                with explicit obligation_proof_map over ALL required checks, acceptance,
                prohibitions, allowed_outputs, step rules, and step human gates
             -> if automated_complete_possible and fixture_anchor is None:
                  HOLD at stage="awaiting_evidence" BEFORE Decision 2 review or worker export
             -> if fixture_anchor given: validate recursive schema, confidentiality, paired cohort,
                non-empty in-cutoff filings (with restatement/conflict check), and unique goldens
             -> build_review_packet -> export-review -> Decision 2 adapter (advisory only)
             -> conflict -> max 1 monotonic catalog_refinement (monotonic contract + evidence_ref)
             -> aligned  -> export-assignment (worker-visible ONLY; recursive leak scan)
                         -> submit-candidate (distinct host worker_run_ref + domain verifier JSON)
                         -> accept (distinct reviewer + distinct review_run_ref + matching
                            simulation mode + distinct blind_reread_file when required)
                         -> accepted_offline ONLY (published=False, dispatched=False, reserved=False)
             -> uncovered / partial_manual / visual-pending -> pending_manual_proof
             -> expired / tampered / drifted / forged / rev-0 catalog swap -> hold/integrity_failure
```

## Architecture Drift Matrix (Input -> Acceptance -> Resume)

Every boundary below identifies the **evidence owner**, distinguishes **tested defects** from **proactive/plausible risks**, and records the exact enforcement location, regression coverage, and remaining host dependency.

| Boundary / Stage | Evidence Owner | Failure Mode (Type) | Root Cause | Enforced Invariant | Enforcement Location | Tests | Residual Host Risk |
|---|---|---|---|---|---|---|---|
| 1. Intent & Basis Parsing | Controller (`context_planner`) | Individual/separate company accounts or "exclude group figures" matched consolidated task (**Tested**); `read-only mode` leaked `extract` (**Tested**); paired+guidance falsely `ambiguous` (**Tested**) | Incomplete basis paraphrase vocabulary; `read` inside hyphenated modifier `read-only` matched `extract`; optional `guidance` object competed equally with `guidance-chain-check` | Map individual/separate/solo/parent-only and excluded group figures to standalone/excluded-consolidated; mask `read-only`/`write-only` before verb matching; prefer primary+optional task when all requested objects are covered | `context_planner.json` (`basis_aliases`, `optional_objects`); `context_planner.py` (`_extract_bases`, `_extract_actions`, `_match_request`) | `test_round5_hardening.py` (Family F); `review_intent.py` (`50/50`, `11/11`) | Novel unseen NL phrasing can still require clarification or Decision 2 conflict hold; no claim of universal NLU |
| 2. Worker Packet & Assignment Projection | Controller (`context_planner`, `offline_review`) | `controller-context-plan` tripped absolute-path leak guard (`D:/RealityEngine/plans/DECISION_LOG.md`) on `export-assignment` (**Tested**); nested `golden_expectations` inside `sources[0]` bypassed top-level key filter (**Tested**) | Raw host-configured paths entered `worker_packet`; confidentiality check scanned only top-level dict keys | Project host-configured paths to `<host_source:*>` aliases in worker surfaces without disabling guards; recursively scan all dicts/lists/strings (`_scan_recursive_restricted`) AND enforce strict recursive allowlisted schemas | `context_planner.py` (`_project_host_allowed_inputs`); `acceptance_contracts.py` (`_scan_recursive_restricted`, `_validate_paired_public_schema`, `_validate_regression_public_schema`); `offline_review.py` (`export_assignment`) | `test_round5_hardening.py` (Family A, B); `review_evidence.py` (`nested_key`); `review_intent.py` | Host must deliver ONLY `export-assignment` + public input file; Python cannot prevent host/T3 from exposing raw filesystem paths or parent chat |
| 3. Contract Completeness & Intake Hold | Controller (`acceptance_contracts`, `offline_review`) | Unanchored domain tasks advertised `complete` and exported worker assignments without inputs (**Tested**); omitting criteria from `acceptance_spec`, demoting `required=False`, adding `requires_human=True` operator signoff, adding second-baseline step check, adding `"Reporting unchanged row counts"` / extra conjuncts, or adding unmapped prohibition/output still reached `accepted_offline` (**Tested**) | `start_run` entered `pending_review` without pinned anchor; `build_acceptance_contract` trusted catalog author's criteria list and partial regex matched noun-overlapping qualifiers; `evaluate_candidate` looped only over `contract.criteria` | Hold unanchored domain tasks at `awaiting_evidence` BEFORE review/assignment; require ALL `vspec.required_checks` (and re-check inside `evaluate_candidate`); match EVERY `acceptance`, `forbidden`, `allowed_outputs`, `step` title/output/acceptance, and `requires_human` gate against exact full-string canonical approved obligations (`_CANONICAL_OBLIGATIONS` + tight single-word topic `re.fullmatch` overlays only — zero partial regex), forcing `uncovered`/`partial_manual` on any unfamiliar obligation or extra qualifier | `acceptance_contracts.py` (`_CANONICAL_OBLIGATIONS`, `_match_obligation_proof`, `_step_human_covered_by_verifier`, `build_acceptance_contract`, `validate_evidence_anchor`, `evaluate_candidate`); `offline_review.py` (`start_run`) | `test_round5_hardening.py` (Family A, mid-run architecture suite x9 + direct defense-in-depth); `test_acceptance_contracts.py` | Operator must still inspect `obligation_proof_map` when adding novel verifiers; offline `blind_review` uses separate-session reread, not live human signoff |
| 4. Source Cohort & Filing Adequacy | Controller-pinned anchor (`acceptance_contracts`) | Deck-only cohort (no transcript) passed (**Tested**); `filings: []` with all-unverified rows passed (**Tested**); conflicting duplicate filings without restatement (**Proactive**) | Validator checked only supplied subset of docs and allowed empty filings / zero verified facts | Require paired `deck`+`transcript` for every eligible `(isin, period_end)`; require non-empty in-cutoff reference filings; reject duplicate `(isin, period, concept, basis)` unless explicit `restates_filing_id` with later `known_at <= cutoff`; require `verified_n > 0` for reconciliation completion | `acceptance_contracts.py` (`_resolve_eligible_filings`, `_validate_paired_public_schema`, `_eval_paired_filing_reconcile`) | `test_round5_hardening.py` (Family B, restatement/conflict); `review_evidence.py` (`deck_only`, `no_filings`) | Controller must pin authentic source/filing files before work starts; verifier checks pinned JSON truth, not live exchange feeds |
| 5. Semantic Evidence & Local Basis Binding | Verifier over pinned source pages + filings (`acceptance_contracts`) | `Finance Costs` accepted as `revenue` (**Tested**); `'INR'` passed as `basis_quote` (**Tested**); nonexistent `MISSING-FILE-999` passed (**Tested**); `Standalone Revenue` under generic `Consolidated Financial Highlights` heading passed (**Tested**); contradictory years, multi-value lines, proximity-fooled conflicting labels, unit/header mismatches (**Tested**) | Checked raw number membership + substring presence only; ignored line semantics, directional label ownership, local basis overrides, page-header units, years/FYs, and exact `filing_id` | Require directional preceding owning label for concept, single unambiguous metric value per clause, local quote + nearest preceding section heading basis check, period/FY/calendar-year check, quote + preceding page-header unit/currency match, basis-proving `basis_quote`, and exact `filing_id` match before applying exact `Decimal` 1% rule | `acceptance_contracts.py` (`_extract_metric_value_tokens`, `_check_quote_local_basis`, `_check_quote_period_years`, `_quote_semantically_binds_concept`, `_quote_unit_consistent`, `_basis_quote_proves_basis`, `_eval_paired_filing_reconcile`) | `test_round5_hardening.py` (Family C, mid-run semantic x9); `review_api.py` (`mislabelled_line`, `basis_citation`, `wrong_filing`, `wrong_basis`) | Complex multi-column tables with no local headers require visual/manual review; open-universe custom concepts benefit from `allowed_labels`/`forbidden_labels` in pinned filings |
| 6. Independent Evidence, Omissions, Guidance & Page Flags | Verifier + separate reviewer (`acceptance_contracts`) | All values nulled as `unverified` despite extractable text passed (**Tested**); empty blind reread quote `""` passed (**Tested**); invented guidance speaker/horizon/conditions, dropped guidance, and fabricated guidance `value="9999"` passed (**Tested**); invented page `999` passed (**Tested**) | `"" in ptxt` is `True`; omissions trusted worker nulls; guidance metadata & optional `value` unverified; page flags checked subset only | Controller page scan (`_doc_has_extractable_concept`) rejects unjustified omissions; blind reread requires non-empty semantically/locally/period/unit-grounded quote and distinct file/bytes; guidance grounds speaker/horizon/conditions/optional `value` verbatim and enforces completeness; `flagged_pages` enforces exact bounded set equality (`1..max_pages`) | `acceptance_contracts.py` (`_doc_has_extractable_concept`, `_doc_has_forward_guidance`, `_eval_paired_filing_reconcile`); `offline_review.py` (`accept_candidate`) | `test_round5_hardening.py` (Family D, mid-run guidance value + positive `'12%'`); `review_api.py` (`unverified_all`, `empty_reread`, `invented_guidance`, `missing_guidance`, `extra_page`) | Verifier checks self-reported packet split and host-supplied distinct `review_run_ref`; actual separate session / thread isolation and blind prompt delivery remain host-enforced |
| 7. Scoped Regression Derived Diff & Crash Safety | Verifier over pinned baseline + goldens (`acceptance_contracts`) | False `after.value="44000"`, `fixed=1000`, key moved page `14->400`, `RIGHT` row unit mutated under sparse golden, duplicate audit row, omitted all audit rows passed (**Tested**); `reported_diff.rows=[None]` raised `TypeError` (**Tested**); unhashable nested types (**Proactive**) | Checked only `changed_keys` set, sparse `expect` subset, and `newly_broken` count; missed `continue` after non-dict row check and non-string key guards | Enforce before+after `store`/`doc_key`/`page` immutability on existing keys; preserve `_RIGHT_SEMANTIC_FIELDS` on `RIGHT` rows even with sparse goldens; require exact 1-to-1 `reported_diff.rows` with actual baseline/candidate `before`/`after` values; reconcile ALL summary counts as strict `type(v) is int`; guard all dict/str/list accesses before indexing/hashing | `acceptance_contracts.py` (`_selector_valid`, `_eval_scoped_regression`, `_eval_paired_filing_reconcile`) | `test_round5_hardening.py` (Family E, malformed API+CLI, mixed add/noop); `review_api.py` (`reg_*` x6) | Verifier proves snapshot diff against controller-pinned baseline/goldens; producing those read-only snapshots from live SQLite remains host-mediated |
| 8. Lifecycle, Replan, Replay & Reload Integrity | Sandbox ledger (`offline_review`) | Rev-0 `active_catalog_path` swap could override host catalog on reload (**Proactive**); mixed `simulation` flags (**Proactive**); cross-run `worker_run_ref.run_id` / `review_run_ref.run_id` replay across runs in one ledger (**Proactive**); forged stage / expired approval / post-submit tamper (**Tested**) | Reload trusted stored `active_catalog_path` on rev 0; did not compare worker/reviewer `simulation` modes or ledger-wide `run_id` uniqueness | Pin rev-0 `active_catalog_path` and saved root to trusted host args on reload; reject mixed `simulation` flags; reject cross-run `run_id` reuse in ledger; suppress `handoff_bundle` on any integrity/expiry failure | `offline_review.py` (`_verify_stored_integrity`, `submit_candidate`, `accept_candidate`, `replan_run`, `resume_run`) | `test_round5_hardening.py` (Family F, cross-run replay); `test_offline_review.py` | Local JSON ledger and SHA-256 digests provide host-mediated tamper detection, NOT cryptographic identity authentication or OS process isolation |

## Invocation

Run from `C:\Users\user1\Downloads\Info_Diffusion_Model`:

### 1. Legacy read-only plan preview (distinct from reviewed path; never a review receipt)

```powershell
python -I -B reality_engine/scripts/workflow.py plan "Cross-check investor presentations and earnings call transcripts against consolidated filings." --summary-only
python -I -B reality_engine/scripts/context_planner.py --list-tasks
python -I -B reality_engine/scripts/context_planner.py --verify-resume saved_plan.json
```

Exit codes: `0` = ready/resumable preview, `2` = semantic refusal or non-resumable saved plan, `1` = invalid CLI/catalog/unreadable input.

### 2. Reviewed offline workflow (`workflow.py review`, sandboxed store only)

```powershell
# Start run, freeze AcceptanceContract, and pin controller-only evidence anchor
# (Omitting --fixture-anchor on a domain-verified task holds at stage="awaiting_evidence" with exit 2)
python -I -B reality_engine/scripts/workflow.py review start RUN_ID "<one-line request>" --store <sandbox>/runs.json --fixture-anchor <sandbox>/anchor.json

# Export correlated Decision 2 wire request (pending_review only)
python -I -B reality_engine/scripts/workflow.py review export-review RUN_ID --store <sandbox>/runs.json

# Ingest correlated Decision 2 response envelope (exit 0 on review_aligned; exit 2 on conflict/hold)
python -I -B reality_engine/scripts/workflow.py review ingest-review RUN_ID <sandbox>/d2_response.json --store <sandbox>/runs.json

# Bounded monotonic replan (max 1 per run from conflict_replan_eligible; updates & verifies monotonic contract)
python -I -B reality_engine/scripts/workflow.py review replan RUN_ID <sandbox>/replan_proposal.json --store <sandbox>/runs.json

# Export strictly worker-visible assignment (review_aligned+ only; recursive leak scan)
python -I -B reality_engine/scripts/workflow.py review export-assignment RUN_ID --store <sandbox>/runs.json

# Submit domain candidate JSON with host-supplied worker_run_ref (zero worker code execution)
python -I -B reality_engine/scripts/workflow.py review submit-candidate RUN_ID <sandbox>/submission.json --store <sandbox>/runs.json

# Separate independent acceptance with distinct review_run_ref (+ blind_reread_file when required)
python -I -B reality_engine/scripts/workflow.py review accept RUN_ID <sandbox>/acceptance.json --store <sandbox>/runs.json

# Fresh-process read-only resume restoring owner, frozen obligations, progress, remaining scope, rework record
python -I -B reality_engine/scripts/workflow.py review resume RUN_ID --store <sandbox>/runs.json

# Explicit authorised owner handoff across sessions/operators
python -I -B reality_engine/scripts/workflow.py review handoff-owner RUN_ID --owner OLD --new-owner NEW --reason "<why>" --store <sandbox>/runs.json

# Controller-only audit summary (criterion-level verdicts, digests, run-ref bindings)
python -I -B reality_engine/scripts/workflow.py review audit RUN_ID --store <sandbox>/runs.json
```

## Generic Blind-Worker Mechanism (Without Parent Messages)

For a future host-orchestrated blind evaluation on a frozen candidate:
1. The host runs `workflow.py review start` with the operator's uncoached one-line request and a controller-pinned evidence anchor (`public_input_file` + `restricted_expected_file`). Missing anchors on domain-verified tasks hold immediately at `awaiting_evidence` before Decision 2 review or worker export.
2. After Decision 2 alignment (`ingest-review`), the host runs `workflow.py review export-assignment RUN_ID --store <sandbox>/runs.json` and passes ONLY that sanitized JSON (plus the public input file referenced by `public_input_manifest`) to a fresh worker session. No parent chat, answer keys, hidden golden grades, restricted file paths, or prior reviewer conclusions appear in the assignment; host-configured paths (such as `decision_log`) appear only as `<host_source:*>` logical aliases.
3. The worker writes a declarative JSON candidate artifact matching the public schema named in `public_definition_of_done` and returns its path/content to the host.
4. The host binds its own unique `worker_run_ref` (`session_id`, `run_id`, `provider`, `model`, `effort`, `simulation`) and runs `workflow.py review submit-candidate`.
5. For independent acceptance, the host starts a separate fresh review session (distinct `session_id`, distinct `run_id`, matching `simulation` flag), obtains the reviewer's verdict (and distinct `blind_reread_file` for paired-filing tasks) without leaking author answers, binds `review_run_ref` and exact hashes (`bound_contract_sha256`, `bound_plan_fingerprint`, `bound_review_receipt_sha256`, `bound_candidate_sha256`), and runs `workflow.py review accept`.
6. If interrupted or moved across operators/models, the host runs `workflow.py review resume` (and `handoff-owner` when changing owners) in a fresh process to restore exact frozen obligations, verified progress, remaining scope, and concise `rework_record` without chat history.

## Changed v5 Test Assumptions (No Weakening)

Where prior v5 positive tests encoded flaws closed in this revision, each positive fixture was updated to satisfy the stricter invariant AND paired with explicit negative regressions proving the old relaxed input now fails closed:
1. **Unanchored domain runs (`test_offline_review.py`):** Four replan/resume tests previously called `start_run(..., fixture_anchor=None)` on `filing-pair-reconcile` or `fast-fix-loop-regress` expecting `pending_review`. They now pass valid anchors while `test_r5_start_and_resume_...` and `test_family_a_intake_holds_without_evidence_anchor_before_review` assert `fixture_anchor=None` holds at `awaiting_evidence`.
2. **Verifier-enforced replan tightenings (`test_offline_review.py`):** Four replan state-machine tests previously appended `"external network calls"` (which an offline JSON verifier cannot prove!) as a dummy prohibition tightening. They now tighten with verifier-enforced prohibitions (`"post-cutoff document leakage"`, `"leaking unchanged rows in diff report"`), while `test_midrun_architecture_contract_completeness_independent_of_catalog_author[add_unmapped_prohibition]` proves `"external network calls or third-party FX table lookups"` is now caught as `uncovered`.
3. **Exact `filing_id` on `reconciliation_report` (`test_acceptance_contracts.py`):** `test_paired_filing_positive_with_zero_value_...` previously omitted `filing_id` on verified report entries, and `test_paired_filing_missing_or_disagreeing_blind_reread_and_visual_pending_hold` left a stale `filing_id` on a `flagged_visual_review` entry; both fixtures now bind exact `filing_id` (or `None` when unverified/flagged), while `test_family_cd_paired_filing_semantic_and_completeness_probes_rejected[nonexistent_filing_id]` rejects missing/wrong `filing_id`.
4. **9th paired-filing criterion (`test_offline_review.py`):** `test_end_to_end_direct_pass_and_fresh_process_cli_roundtrip` updated `passed_criteria_count` from `8` to `9` for newly added `pfr_guidance_grounded`.
5. **Cross-run unique `run_id` (`test_acceptance_contracts.py`, `test_offline_review.py`):** Multi-run tests sharing a single ledger now use distinct `worker_run_ref.run_id` / `review_run_ref.run_id` per run, while `test_proactive_cross_run_replay_...` proves cross-run `run_id` reuse fails closed.

## Honest Trust Limits (Host-Dependent)

- **No cryptographic identity authentication:** host-supplied `worker_run_ref`, `review_run_ref`, reviewer names, correlation envelopes, and SHA-256 digests prevent accidental reuse and single-artifact tampering, NOT a malicious host rewriting the local JSON ledger.
- **Simulated vs live execution:** all tests and CLI traces in this candidate use synthetic local fixtures, injected offline Decision 2 transports (`transport_mode="injected_offline"`), and `simulation=True` run refs (`execution_mode="simulated_offline"`). No live model calls, quota reservations, T3 launches, or production store writes occur.
- **Evidence prose semantics:** `_verify_evidence_ref` proves the referenced repo/source file exists and binds its SHA-256; judging whether its prose semantically justifies a replan remains a human/reviewer responsibility.
- **No T3 or OS isolation:** new-thread automatic startup, parent-chat isolation, separate Windows accounts/VMs, real T3 `delegate_task` dispatch, and Antigravity fail-open hooks remain host dependencies outside Python.
- **Saved plan external anchor limit:** an internally consistent replacement plan for a different request can pass local `verify_resume` without an external commitment even if no local source files changed.

## Verification Commands

```powershell
python -B -m pytest -q --tb=short -p no:cacheprovider reality_engine/tests/test_context_planner.py reality_engine/tests/test_offline_review.py reality_engine/tests/test_acceptance_contracts.py reality_engine/tests/test_round5_hardening.py reality_engine/tests/test_workflow.py reality_engine/tests/test_batch_routing.py reality_engine/tests/test_role_router.py reality_engine/tests/test_paired_filings.py reality_engine/tests/test_june_pairs.py reality_engine/tests/test_proposal_guard.py reality_engine/tests/test_proposal_scope.py reality_engine/tests/test_quota_observations.py reality_engine/tests/test_project_context.py reality_engine/tests/test_task_board.py
python -B -m pytest -q --tb=short -p no:cacheprovider reality_engine/tests/test_load_context.py
python -I -B D:/RealityEngine/reports/2026-12-21_round5_independent/review_api.py
python -I -B D:/RealityEngine/reports/2026-12-21_round5_independent/review_evidence.py
python -I -B D:/RealityEngine/reports/2026-12-21_round5_recheck/check_stops.py
python -I -B D:/RealityEngine/reports/2026-12-21_round5_independent/review_intent.py
python -I -B reality_engine/scripts/workflow_replay.py
python -I -B reality_engine/scripts/paired_filings.py
python -I -B reality_engine/scripts/june_pairs_replay.py
git diff --check
```
