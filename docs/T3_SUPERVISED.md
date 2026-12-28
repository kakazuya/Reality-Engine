# Supervised work in T3 on Perfect_Machine

Open **T3 Reality Engine Shared** on this PC and give the lead a task in ordinary language. No setup prompt is needed. A first example is “Audit the extracted KPI rows with the independent row checker and flag unsupported claims.” The assistant performs intake and tells you what can be verified. **Supervised status** is the project's optional read-only health check.

## Start and resume

The project instructions in [AGENTS.md](../AGENTS.md) direct the lead to run the following from the outer checkout on every new or resumed thread. A provider must follow those instructions. T3 does not intercept arbitrary prompts or shell actions.

```powershell
python -I -B reality_engine/scripts/load_context.py --handoff
python -I -B reality_engine/scripts/supervised.py status
```

Use `C:\Users\user1\Downloads\Info_Diffusion_Model`. On a handoff or status error stop changes and report the cause. An absent ledger before the first review is normal. Status lists recorded IDs and stages only. It does not revalidate a result. Never infer an assignment from an old board row or load parent chat to recover one.

For new actionable work, preserve the verbatim request. The example below is fixed text. Use an argument array or pass a single UTF-8 line on stdin to `intake -` for arbitrary input. Never interpolate user text into shell source. Do not include secrets. Keep shared constraints when separating multiple goals. Conversation, status checks and workers following an assigned brief do not trigger another intake.

```powershell
python -I -B reality_engine/scripts/supervised.py intake "Audit extracted KPI rows with the independent row check layer."
```

## What the lead does next

1. **Check intent.** Compare the objective, allowed files and sources, exclusions, evidence, dependencies and model pins to the original. Exit 0 means a proposed scope. Exit 2 is a hold. Exit 1 is invalid input or unavailable infrastructure. A match never grants authority. Never drop a constraint to obtain a match.
2. **Choose the evidence path.** For a valid ordinary code change or unmapped task, use the ticket and a bounded manual brief with the approved outcome, relevant rule rationales, inputs, tests and stop conditions. The lead may inspect and scope it within the existing request. Keep unsupported work out of automated acceptance. Resolve an ambiguity before delegation. A conflict, missing permission or failed prerequisite stays blocked. Do not use manual work to bypass a veto.
3. **Control execution.** Follow [controller routing](CONTROLLER.md) for every authorised delegation, including repair and review. Check setup and runtime before preparation. Preserve provider, model and effort pins. Use a fresh reservation and confirm its persisted job status before dispatch. If a role cannot be reserved, keep the job pending. No silent substitution. Verify actual identity and settle the reservation when the worker finishes. Apply tighter scopes on disposable copies. Full access in earlier experiments is not a general production permission.
4. **Check the result.** The lead checks the diff or rows against the original request, runs the appropriate tests and obtains independent review. Authors cannot sign off their own work. For filings, check every citation against its own page and match entity, metric, period, units, basis and cutoff before applying tolerance. For regression, compare both snapshots and verify every changed row. A model vote or numeric checksum alone is insufficient.
5. **Record and recover.** Keep the requested outcome, evidence, remaining gaps and next action with the ticket or run. Update live state and documentation together. Stop on scope drift. A reviewed conflict allows at most one evidenced narrowing and requires fresh review. Verify a resumed run again. Do not treat an interrupted, unverified or simulated result as accepted.

## Reviewed offline path

Two task families have automated domain checks, paired filing reconciliation and scoped regression. Supply the controller-pinned public inputs and restricted reference evidence at the start. Keep the reference files separate from worker folders. The other families need manual or external proof. Without a current budget and an approved decision call, do not send a packet externally. No earlier test allowance transfers. A manual investigation is allowed within scope, but its result is never a reviewed workflow receipt.

Example syntax for the lead, with a unique run ID, the exact request and an existing trusted anchor. Use the dedicated PC store for real trials. See [the reviewed workflow guide](CONTEXT_PLANNER.md) for the evidence format.

```powershell
$store = 'D:/RealityEngine/controller/supervised/jobs.json'
python -I -B reality_engine/scripts/workflow.py review start RUN_ID "request" --fixture-anchor ANCHOR.json --store $store
python -I -B reality_engine/scripts/workflow.py review resume RUN_ID --store $store
```

Only a fresh aligned review allows `export-assignment`. Use `export-review` and `ingest-review` for real correlated decisions. Submit the candidate with its worker receipt and use a distinct reviewer and run for `accept`. Inspect `audit` for proof. Use `handoff-owner` only for an authorised transfer. Never fabricate votes or mark a manual check complete by proxy. If context changes, retain the old audit and plan afresh.

## When a request mentions quota or a previous session

“Audit extracted KPI rows using the remaining Muse Code quota” selects the row audit and retains Muse as the provider. “Check my remaining quota” requests an inspection. A resource deadline alone does not supply a missing objective. A separate inspection plus an audit needs separate scopes. Keep all original constraints, including accounting basis, when splitting work. Requests for raw provider cache contents must stop. Only aggregate quota information is suitable for a report. Check the exact wording even after a successful preview.

On resume, a missing evidence anchor, inconsistent public input manifest, broken ownership chain or changed evaluation invalidates the handoff. A failed integrity check withholds the bundle and clears verified progress. Preserve the ledger and evidence, then investigate the cause. Do not rebuild the missing approval from chat. Rejected work cannot be treated as a successful submission. These checks detect inconsistent records and depend on a trusted host.

The focused tests are [test_intake_intent.py](../reality_engine/tests/test_intake_intent.py), [test_supervised_recovery.py](../reality_engine/tests/test_supervised_recovery.py) and [test_reservation_commit.py](../reality_engine/tests/test_reservation_commit.py).

## Boundaries

The maximum result is offline acceptance. No automated database writes, publication, deployment, merge, provider calls or unrestricted dispatch. The user authorises consequential actions separately. Perfect_Machine is the only orchestration checkout. MSI and User2_HP supply on-demand compute when authorised. Stage versioned minimal inputs, retrieve and verify results before cleanup. A T3 link does not sync files. No permanent remote project clones, extra accounts or VMs. Keep blind experiments, their snapshots and their review stores separate.

## Code named in this guide

- [supervised.py](../reality_engine/scripts/supervised.py) — supervised intake and status (preview only).
- [test_supervised.py](../reality_engine/tests/test_supervised.py) — tests for the above.
- [workflow.py](../reality_engine/scripts/workflow.py) — existing offline workflow plus the `plan` and `review` CLIs.
- [offline_review.py](../reality_engine/scripts/offline_review.py), [context_planner.py](../reality_engine/scripts/context_planner.py), [acceptance_contracts.py](../reality_engine/scripts/acceptance_contracts.py), [decision_adapter.py](../reality_engine/scripts/decision_adapter.py) — planning, frozen contract, and reviewed offline acceptance.
- [role_router.py](../reality_engine/scripts/role_router.py) / [role_router.json](../reality_engine/scripts/role_router.json) — fresh subscription routing and reservations; see [CONTROLLER.md](CONTROLLER.md).
- [load_context.py](../reality_engine/scripts/load_context.py) — the startup handoff that gates every session.
