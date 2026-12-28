# One facts table for presentations, transcripts and annual reports (proposal, T-258, 22 Dec 2026)

Nothing is built or changed. It needs approval and belongs to the schema step of the golden order.

## What is reused
The `observation` table (`reality_engine/v2/observations.py`, contract section 17) already holds what all three document
types need: measure and printed label, value, unit, period, basis, segment, product, geography, statement, speaker,
direction, status and read time. **Keep its column names and meanings.** Do not design a second fact schema.

## What changes
| Change | Why |
|---|---|
| `doc` table: doc_id, doc_key, doc_type (deck, transcript, ar), symbol, isin, known_at, reader, read_at | repeated on every row today; `observation` has no ISIN, the permanent anchor |
| `term` table: id, text; repeated text columns store the id | measured on 93,214 reader rows: named JSON 51.8 MB, flat table 29.0 MB, short ids with indexes 14.6 MB |
| `label_source` (reader, chooser, old_store) and `certainty` on the fact | hand grading: chooser labels it is unsure of are right on the metric 38% of the time |
| A view named `observation` that joins the three tables back | existing queries keep working |

Original model replies stay as compressed JSON beside the table, for audit and re-parsing.

## Small example
```
doc   1 | pdf/ab12.pdf | deck | XYZ | INE000000000 | 2025-05-20 | subq-savant-1.4
term  1 ebitda | 2 EBITDA | 3 INR Cr | 4 FY25 | 5 consolidated | 6 verified | 7 reader

fact  doc page measure label value unit period basis segment status label_source
        1   12       1     2  42.5    3      4     5    null      6            7
```
A model is given grouped lines, not JSON (42 EBITDA facts: 23,407 characters as JSON, 1,125 grouped):
```
# XYZ known 2025-05-20
p12 EBITDA [INR Cr] consolidated: FY24=38.1; FY25=42.5
```

## How each document type maps
| Field | Presentation | Transcript | Annual report |
|---|---|---|---|
| page | slide | page of the call PDF | page |
| region | chart or table title | question or answer block | note or statement name |
| statement, speaker | empty | verbatim text, speaker | verbatim text for non-numbers |
| period, basis | from the slide | from the words, else the call's quarter, marked `period_source` | from the column header |

## Open before building
- Size at full scale is an estimate: about 330 figures a deck in the trial, so roughly 8.6 million rows and 1.4 GB for
  26,000 decks at the short-id rate. Transcripts and annual reports are not measured.
- Units need one scale rule (`scale` column) before cross-company sums.
