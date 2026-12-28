# Reading investor presentations: two paths tested (T-255, 22 Dec 2026)

Three decks already read with the V6 prompt: BDL (16 pages), HFCL (22), BPCL (26). 64 pages, at most two passes per path. No store was written. Report: `D:/RealityEngine/reports/2026-12-22_deck_read_two_paths.html`. Working files, frozen scripts and every reading: `D:/RealityEngine/experiments/deck_read_v8_20261222/`.

## The two paths

- **Path A, Muse Ember 1.1 High on page images.** Prompts `reality_engine/prompts/deck_facts_v8.txt` (pass 1) and `deck_facts_v9.txt` (pass 2). Each row keeps the printed part (figure, unit, period, owner, conditions) apart from the labels (category, standard name, standard period, basis, nature, direction, printed reason). Labels never change the printed part. Eight readers, 7 to 9 pages each. Role `deck_reading` in `role_router.json`.
- **Path B, script on this PC.** `python -m reality_engine.scripts.deck_local_read deck.pdf out.json --no-ocr`. It reads the PDF text layer with positions and takes each figure's labels from the row label, column head, axis, tile, title bar and legend colour. The `by` field records whether script or model wrote the metric, period and owner. `--url` adds a small local model and OCR is on unless `--no-ocr` is given.

**Do not use `--url` with a model on this PC's GPU.** The PC lost power during that run and Owner stopped GPU use the same night.

## Results

| | V6 | A pass 1 | A pass 2 | B pass 1 (with model) | B scripts alone |
|---|---|---|---|---|---|
| Printed numbers kept, of 1,010 | 998 | 973 | 989 | 1,006 | 1,006 |
| Evidence figures fully labelled, of 49 | 42 | 40 | 45 | 33 | 36 |
| Figures with a unit | 82% | 97% | 99% | 60% | 65% |
| Conflict with A pass 2, comparable figures | 0.4% | 4.5% | - | 15.0% | 10.0% |

- The numbers A pass 2 lacks are page numbers, contact, date and legal references, and two figures split over two lines in the PDF text. No business figure was found missing.
- The 4.5% for A pass 1 is a naming choice on BPCL pages (capacity or production), not a wrong figure.
- B pass 2 finished BDL and HFCL only: conflicts 2.5%, against 15.9% for pass 1 and 4.2% for scripts alone on the same two decks. BPCL was cut by the power loss and not repeated.

## Limits of this test

- A pass 2 is the yardstick for conflicts, so its own errors are not counted there. V6, from a different model, agrees with it on 99.6% of 474 comparable figures. Some pages were also checked by eye.
- The script and both prompts were tuned on these same decks. An unseen deck is needed before trusting either score. The first prompt uses a few printed figures of these decks as examples.
- The author of the script and prompts also graded them. The 140 investor questions were not regraded in full. The check used the 49 figures behind the 36 questions that the decks can answer fully or partly.
- All three decks have a text layer. Decks made of images need OCR, which was not tested without the GPU.
- Fixed on 22 Dec under T-256: the "−" character was not read as a minus sign, and tight table rows took a neighbour's label. Later work: `docs/DECK_BULK_PLAN.md`.
- Known script faults: figures inside sentences often get a weak metric, and owner, nature and reasons need a model.

## Time and quota

Muse: under three minutes for 64 pages with eight readers. Both passes (128 pages) moved the 5-hour allowance from 5% to 16% and the weekly allowance from 3% to 6%. These are rounded readings. That is roughly 110 average decks a week.
Scripts alone: 1.3 seconds for 64 pages. Script plus local model: 10 min 49 s in pass 1.

Tests: `reality_engine/tests/test_deck_local_read.py`.
