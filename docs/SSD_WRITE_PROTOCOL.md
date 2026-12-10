# SSD write protocol: building and rebuilding the stores without burning the drive (T-248, Shivam 3 Dec 2026)

Reads cost no wear; every byte written does. The main PC's Crucial P3 (QLC) is rated for 220 TB of writes,
about **120 GB/day over 5 years** (`docs/DISK_HEALTH.md`). The PC's daily limit for 5 *more* years from its last reading (9 Dec 2026) is **84 GB/day** (`docs/DISK_HEALTH.md`, section "PC daily write limit"). The stores will grow large and be rebuilt many times,
so every builder, loader, recheck and computation follows this protocol.

## What the measurements show (3 Dec 2026, 600k-row SQLite table with one index; bytes the process wrote to disk ÷ final DB size)
| How the table was built | Disk writes ÷ DB size |
|---|---|
| WAL, index created first, 1,000-row transactions, unsorted (the common pattern today) | **x42** |
| WAL, index first, 50,000-row transactions, unsorted | x22 |
| WAL, index first, small transactions, rows sorted by the index key | x2.3 |
| WAL, index built after the load | x2.2 |
| **New file, `journal_mode=OFF`, `synchronous=OFF`, sorted, index after load** | **x1.0** |

| Repair on an 87 MB store | Written |
|---|---|
| Update 5% of rows scattered across the store | 137 MB (more than the whole DB) |
| Update one company's rows | 0.1 MB |
| Full copy of the store | 87 MB |
| `VACUUM` | 261 MB (x3) |

**The lessons.** An index kept up to date while unsorted rows arrive rewrites random pages again and again;
WAL then writes each page twice. Scattered small updates touch nearly every page, so they cost as much as a
rebuild. Scoped updates are almost free.

## The protocol
### A. Building a store from scratch (or a full rebuild)
1. Build into a **new file**, never on top of the live store: `PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;`
   a large `cache_size` (e.g. `-1000000`, about 1 GB). If the build dies, delete the file and rerun; there is
   nothing to protect.
2. **Sort rows by the main index key** (ISIN, period, item) before inserting; insert in large transactions
   (50,000+ rows or one company per transaction).
3. **Create indexes after the load**, then `ANALYZE`. Never `VACUUM` a fresh build (it is already compact).
4. Finish with `PRAGMA journal_mode=DELETE`, then swap it in by **rename** (an atomic move on the same volume
   writes nothing), keeping the old file only until the new one passes its checks.
5. Only the live, served store runs in WAL (readers need it). Bulk work never runs against the live store.

### B. Repairs, rechecks and status moves
6. **Scope every repair** to the companies, documents or pages it fixes (the fix loop, `--only selector.json`,
   `docs/FIX_LOOP.md`). A repair that would touch more than ~10% of a store's rows is a rebuild: do it by protocol A.
7. **Keep volatile columns out of big tables.** Row status (`verified`/`unverified`/`quarantined`), check
   results and grades change on every recheck; store them in a narrow side table keyed by row id, so a recheck
   rewrites that small table, not the wide observation rows. (Applies to new tables and migrations from now on.)
8. **Shard by company** (as the Telegram stores `c01..c91` already are): a fix rewrites one shard, not the market.
9. **No routine `VACUUM`.** Only when free pages exceed ~25% of the file (`PRAGMA freelist_count` × `page_size`),
   and then as a protocol-A rebuild.
10. **One working copy per fix round**, deleted when the round merges or fails (24 h, like branches). Never two
   copies of a store kept side by side on the same SSD; older copies go to Drive.

### C. Queries, computations and threads
11. **Queries are read-only** (`connect_ro`, the reality-data tools): no wear. Never open a store read-write to query it.
12. **Computations write results, not intermediates.** Sorts and joins stay in RAM (`PRAGMA temp_store=MEMORY`,
    bounded by `cache_size`); scratch tables live in `:memory:` or a temp file deleted at the end of the job.
    Results that can be recomputed in minutes are not stored.
13. **DuckDB snapshots**: keep the latest two locally; write only changed tables when the engine allows; older
    snapshots go to Drive compressed.
14. **Embeddings**: computed once per model and appended; store vectors as float16 where the search allows (half
    the bytes). Never re-embed what has not changed.
15. **Workers and threads**: each worktree is deleted when its branch merges; one shared model/HF cache; parallel
    jobs within RAM (16 GB on the PC) so Windows never pages to the SSD; logs rotate and are capped.

### D. Planning, measuring and limits
16. **Estimate before a big job.** Any job expected to write more than **20 GB** states its estimate (output size ×
    the factor from the table above) in its brief. Any job above **100 GB**, close to a day's budget, needs Shivam's OK.
17. **Measure after.** Long jobs record the bytes they wrote (`psutil.Process().io_counters().write_bytes` at
    start and end) in the run ledger, so the write factor of every pipeline is known and its worst offenders get fixed first.
18. **Daily check.** `RE-DiskHealth` flags any day over budget; the monthly review ranks the jobs that wrote most.
19. **Cold data off the SSD.** Raw files live on Drive (standing rule). On the MSI, bulk scratch and cold copies
    go on its hard disk (D:). On the PC, a cheap second drive used as a scratch disk for downloads,
    staging and rebuild copies would take most of the wear off the main SSD (Shivam to decide).

## Enforcement (hooks, 3 Dec 2026)
| Layer | Where | What it stops | Applies to |
|---|---|---|---|
| Commit gate | `reality_engine/scripts/ssd_write_lint.py`, called by `reality_engine/scripts/doc_gate.py` from `.git/hooks/pre-commit` on `main` (install on a machine: `python reality_engine/scripts/doc_gate.py --install`) | New or touched code with SSD-INDEX-FIRST, SSD-ROW-COMMIT, SSD-VACUUM or SSD-STORE-COPY (AST checks; only findings on lines the commit adds or changes, so legacy code does not block unrelated work) | Every agent and person committing to `main` (Claude, OpenCode, agy, dsh merges) |
| Shell guard | `reality_engine/scripts/rule_guard.py` rule `ssd_write` (PreToolUse hook) | `VACUUM` or a local copy of a `.db`/`.duckdb`/`.sqlite` file typed into Bash/PowerShell | Claude Code sessions |
| Daily budget | `reality_engine/scripts/ops_gate.py` `ssd_budget_lines` (Stop hook), limits in `reality_engine/scripts/ops_rules.json` `ssd_budget` | Bytes written to the SSD today above the daily budget (PC 120 GB, MSI 164 GB, laptop `agavaibh`: no cap while its latest wear reading in `disk_health.jsonl` is below 1% and at most 8 days old (Shivam 9 Dec, 300 TB assumed), else 192 GB/day and a once-a-day line asking for a reading or for his decision, `docs/DISK_HEALTH.md`; one disk `PhysicalDrive0`, D: maps to `C:\RealityEngine_D`); reported once a day | Every Claude session; the daily `RE-DiskHealth` log covers the rest |
| Health log | `reality_engine/scripts/disk_health.py` (`docs/DISK_HEALTH.md`) | Wear, writes, temperature, unsafe shutdowns, free space | Every machine, daily |

**Waiver.** A deliberate case carries `# ssd-ok: <reason>` on the flagged code line (or `ssd-ok <reason>` in a
shell command). A waiver without a reason does not count. Test code is exempt.

**Legacy code.** The first full audit (3 Dec) found 67 findings: 28 SSD-ROW-COMMIT, 21 SSD-INDEX-FIRST,
18 SSD-STORE-COPY (list: `D:/RealityEngine/reports/2026-12-03_ssd_lint_audit.txt`; most in `store_repair.py`,
`v2/observations.py`, `structured/universe_build.py`, `pilot/extract60.py`). They do not block unless touched;
they are fixed worst-writer first under T-248. Re-run: `python -m reality_engine.scripts.ssd_write_lint <files>`.
`ops_gate`'s older `ssd_only` rule (no databases on the hard disk) now runs on the MSI only, where D: is a hard disk;
on the laptop `agavaibh` D: is the same SSD, so only the daily budget applies there (T-253, 5 Dec).

## Next steps (T-248)
- Audit the builders and loaders for pattern A (index first, small batches, WAL) and the volatile-column pattern;
  convert the worst writers first, measured by rule 17.

## Retention (Shivam, 11 Dec 2026)
- Keep only the current and the previous `truth_<date>` snapshot; delete older ones after the newer one passes its audits (archive to `gdrive:InfoDiffusion_archive/` first if not already there).
- Delete raw copies (`raw_<date>/`), stage silos and `*.building` files as soon as the build that used them passes its checks.
- Finished build/work folders that no live code, MCP config or job references go to `gdrive:InfoDiffusion_archive/laptop_archive_<yyyy-mm>/` (rclone copy + `rclone check` clean) and are then deleted locally; log each in `D:/RealityEngine/reports/` and the control room. Anything over 50 GB without a verified Drive copy needs Shivam.
- Clean T3 worktrees (no changes, branch merged or pushed, no live thread) and package caches are pruned weekly.
