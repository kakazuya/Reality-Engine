# Front desk (T-319): one thread that files Shivam's asks

Shivam drops thoughts and questions at any time. They were being lost across
threads: a harvest on 11 Dec 2026 found 9 asks answered but never done. So one
standing "front desk" thread on a cheap model files every ask the moment it
lands. The thread does no other work; it writes only through
`reality_engine/scripts/front_desk_intake.py` (tests:
`reality_engine/tests/test_front_desk_intake.py`).

## What the desk thread does

1. Shivam states a thought, question or request (text, often with an image).
2. The desk runs `ticket` below. His words are filed verbatim, so no paraphrase
   can lose the ask, and the ticket exists before the conversation moves on.
3. If Shivam instead answers a question a thread asked, the desk runs
   `answer` so the answer is stored once and found by every later thread.
4. Before asking Shivam anything already answered, the desk (and every other
   thread) runs `search`.

## Commands

File a ticket from Shivam's words:

```text
python -m reality_engine.scripts.front_desk_intake ticket --text "<verbatim>" \
  [--image <path> ...] [--section <section>] [--priority P1|P2|P3] \
  [--title "<plain title>"] [--accept "<cmd or Shivam>"] \
  [--close-when "<condition>"] [--force]
```

Sections are the task_board sections: Workspace, Data, OCR and extraction,
Schema and question map, Bank, Research, Machines. Defaults: section
Workspace, priority P2, accept `Shivam`, close-when "Shivam reviews the ticket
and marks it done or dropped", title derived from the text. The ticket is
filed via `task_board add` with `--why` holding the verbatim text dated in
IST and `--from "Shivam <date> front desk"`. Each `--image` is copied to
`tasks/ticket_files/T-<id>/` and the path is linked on the row.

Before filing, the desk checks `tasks/TASKS.md` (and the tickets sidecar) for
a near-duplicate title: token overlap at least 0.6 against the new title. On a
hit it prints the candidate ticket and refuses; `--force` files anyway. This
stops the same ask becoming two tickets when Shivam repeats himself.

Store an answer Shivam gave:

```text
python -m reality_engine.scripts.front_desk_intake answer \
  --question "<q>" --text "<answer verbatim>" --kind one_off|standing \
  [--asked-by <thread link>]
```

Check stored answers before asking again:

```text
python -m reality_engine.scripts.front_desk_intake search --text "<q>"
```

`search` covers `tasks/decisions/answers.jsonl`,
`docs/rulings/proposed_rules.jsonl` and `docs/rulings/rules.jsonl` when that
file is present, best match first.

## Why answers are stored

An answer given in one thread dies there unless it is written down. Stored
answers (one-off facts in `tasks/decisions/answers.jsonl`) let every later
thread find the answer with `search` instead of asking Shivam again, and an
auditor can see who asked, when, and what Shivam actually said.

## Why standing rules go to proposed first

A standing answer sounds like a rule, and a rule mis-stated becomes every
worker's wrong instruction. So `--kind standing` appends to
`docs/rulings/proposed_rules.jsonl` with status `proposed` and never writes
`docs/rulings/rules.jsonl`. A Neon curation pass turns proposals into live
rules only after Shivam confirms the wording. One-off answers are facts about
one moment, so they go straight to `tasks/decisions/answers.jsonl`.

## Limits

The desk files tickets and stores answers; it does not do the work, pick
priorities beyond proposing them, or close tickets. Closing stays with the
normal `task_board done/close` flow once the accept check passes.
