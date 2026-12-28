# Command tools

Run from the outer checkout on the PC. The CLI and local stdio server share
`reality_engine/scripts/command_ops.py`. The server uses Python's `mcp` 2.x
(tested with 2.3.0). After review and landing, register locally from that root.

```powershell
claude mcp add --scope local --transport stdio command-ops -- python -I -B C:/Users/user1/Downloads/Info_Diffusion_Model/reality_engine/scripts/command_ops.py serve
```

Only register for trusted command sessions. These tools reserve quota and can commit
on main. They never launch a worker or push. Keep the existing intake, authority,
T3 capability and close checks in [CONTROLLER.md](CONTROLLER.md).

## Send one job

```powershell
python -I -B reality_engine/scripts/command_ops.py dispatch review claude briefs/check.md --machine auto
```

Use `dispatch(role, author_family, task_file, machine="auto")`. Roles are
`review`, `test`, `implementation`, `complex_solo` and `routine_research`.
Give one family to exclude, such as gpt, gemini, claude or deepseek.
Use an authorised UTF-8 .md or .txt brief under D:/RealityEngine/controller/command.
The delegate receives its contents. Keep secrets and personal information out.
Include permission, scope, evidence, budget and stop rule. A review brief starts like this.

```text
Review: 0123456789abcdef0123456789abcdef01234567
Self-contained: yes
Review branch work at this exact commit. Check tests and sample. Return the report below.
```

Only mark work portable when the brief and linked checkout contain everything needed.
Put both headers within the first four lines. Omit Review for other roles.
Auto tries HP, MSI then PC for portable work. Otherwise it uses PC.
A named machine never falls back. Supply the reviewed HP link per CONTROLLER.md.
Set T3_MSI_ENVIRONMENT_ID privately only after verifying the MSI link and project
in T3. MSI trusts this operator binding and shares PC meters. HP only routes
standard DeepSeek max. The router decides eligible roles, peak hours and holds.

Pass only the returned `delegate_task` object unchanged before `dispatch_before`.
Implementation uses a worktree. Reviews, tests and research share the checkout.
`role_router.py` now emits explicit default service for astra_medium.
Dispatch excludes high Astra and checks the exact target after reservation.
Each release queue row records the job, reviewed SHA, role, excluded family,
assigned family and launch deadline. Close with the executed provider, model
and effort per CONTROLLER.md. A failure after reserve can leave a hold.
Check `role_router.py --machine PC --status JOB` with the actual machine.
Cancel only a confirmed non-launch. Never replay an uncertain dispatch.

Dispatch serialises the duplicate check, reservation and queue update under the
ops lock. Job IDs include a digest of the role and brief contents (for reviews,
the role and reviewed commit). Switching machine or author cannot bypass it.
A matching open router hold blocks a second reservation even after a lost
queue write or expired launch deadline. Reconcile that hold first. A matching
reserved queue row also blocks retries until its launch deadline.

## Land a review job

Save the independent reviewer's JSON in
`D:/RealityEngine/controller/command/jobs/<review-job>.json`.
The queue and verified router completion establish the assigned family.
The report and declared author are trusted local evidence, without signatures.
Use exactly these fields. Omitting files requests the whole local branch.

```json
{
  "verdict": "GO",
  "commit": "0123456789abcdef0123456789abcdef01234567",
  "branch": "work",
  "author": "claude",
  "reviewer": "gpt",
  "files": ["sample.py", "test_sample.py", "docs/sample.md"],
  "state": "Sample fix landed. Check next run."
}
```

```powershell
python -I -B reality_engine/scripts/command_ops.py land JOB
python -I -B reality_engine/scripts/command_ops.py land JOB --apply
```

`land(job)` previews. Only `apply=true` writes the release. Use a clean index
on main, clean affected paths and one writer. Git merge-tree may create
unreferenced objects during preview. Named files must be exact changed paths
untouched on main since divergence. The tool adds tasks/STATE.md itself.
Branch mode uses a non-fast-forward merge. Conflicts, deletions, symlinks,
database files, missing changed docs and invalid STATE refuse the release.
The tool replaces its own `- Land <9 hex digits>` line in STATE. It shortens
only its note to fit 4,000 characters and preserves the full note in the commit.
The first marker needs 17 characters including the newline and one free line
within the 40-line limit. Notes must be single lines under 4,000 characters.

Preview checks documentation and SSD writes against the proposed changes.
Tracker lint reads the proposed tracker pair and tickets.jsonl if present.
In named mode, unselected files come from the starting main commit. Preview
lists the generated ledger paths and marks installed Git hooks as unchecked.

Apply uses an isolated temporary Git repository with its own main branch and
index. It reads existing objects through Git alternates. Sparse checkout keeps
tracked database fixtures out. The tool lints trackers again in this checkout
and runs the installed pre-commit, commit-msg and post-commit hooks on main.
The standard pre-commit hook runs doc_ledger.py and doc_gate.py. Generated
ledgers for STATE, AGENTS, RULINGS and TASKS and the full rulings copy are
included when applicable. Missing ledger changes or other hook edits refuse
the release. Temporary Git commands override both REALITY_REPORTS_DIR and
DSH_RULE_EVENTS with paths under the temporary repository's .git folder.
Preview and refused landings leave the live reports and event log unchanged.

The tool imports the verified commit locally without moving shared refs.
It rechecks the review inputs, index, affected paths including ledgers, branch
and HEAD, then runs `git merge --ff-only --no-autostash --no-overwrite-ignore`
on main. A refusal leaves the queue pending. Inspect local changes before
retrying. The shared checkout has no rollback step. A process kill may leave
an ops-land- temporary directory.

Only after verifying the fast-forward does land append the saved gate events
to DSH_RULE_EVENTS or the usual shared log. It regenerates the ticket board
for tasks/TASKS* and the standing rules reports for tasks/RULINGS.md from
the landed checkout, respecting the caller's REALITY_REPORTS_DIR. Check
`output_failures` for a failed log append or report command. The commit
has already landed in that case. Do not repeat the landing.

Git and the external Markdown queue cannot commit
atomically. If the commit succeeded and the row update failed, reconcile
that row with the reported commit. Do not land it twice.

`test_command_ops.py` exercises the wire protocol, refusal paths and temporary
Git releases, including concurrent staging, untracked path collisions, STATE
edits and a moving main branch. `test_quota_allocator.py` isolates DeepSeek in the peak-hour test
because other OpenCode models use the same meter. Run from the outer root.

```powershell
python -B -m pytest -q reality_engine/tests/test_command_ops.py reality_engine/tests/test_role_router.py reality_engine/tests/test_quota_allocator.py
```
