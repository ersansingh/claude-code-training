# Focused review: merchandising-assistant, findings R1 and R2 (data deletion), commit c6d8c45 plus uncommitted working tree

**Verdict:** FAIL. The reported R1 and R2 scenarios are fixed, but a file uploaded again under the same key during a run is silently dropped while the run reports success (D1). Scanners did not run, so the review is also incomplete.

Reviewed on 2026-12-29 by a reviewer who did not build or fix it. Scope: R1, R2 and what their fix touched. Paths starting `src/` mean `apps/merchandising-assistant/src/merchandising_assistant/`.

## R1 and R2

| ID | Verdict | Evidence (reviewer's own probes, in-memory store) |
|----|---------|---------------------------------------------------|
| R1 | **Partly** | Fixed as reported: a blocked sales file stays blocked after a deletion and publishes on replay; a blocked delta supplier file keeps its order (final cost 3.00); a discarded file stays discarded. The same effect (a file never loaded, no alert) still happens through D1, and through the runbook in D2. |
| R2 | **Partly** | The five reported paths (waiting delta file, file behind a blocked change file, identical twins, over the row limit, no contract) are all searched and blanked. Success still does not mean the data is gone for free-text phone numbers (D3) and the smaller paths in D8. |

## New findings

| # | Severity | Source | file:line | Problem and impact | Fix | Owner skill |
|---|----------|--------|-----------|--------------------|-----|-------------|
| D1 | **High** | manual, FR-DQ-02, FR-ING-02; introduced by the fix | `src/pipeline/deletion.py:131`, `:175-193`, `:225-227`, `:247`, `:254` | The run lists `raw/` once, then works for hours. `_rewrite` trusts that old listing's tag. (a) A supplier re-uploads a loaded file under the same name after the listing: `old` is taken from the previous content, so the new content inherits "processed". **The corrected file is never loaded** (curated stayed 1.00, file said 9.99); run reports success. (b) An upload between the read and the write is overwritten, then deleted as an "older version": **the upload is gone from every version**; success. Needs the file to hold the person, which every row of a supplier's file does for a supplier contact. | Re-stat each key just before reading it, and use `old` only if the bytes read hash to it. Write with `IfMatch`, and delete only the version IDs listed before the write. | ai-developer |
| D2 | Medium | manual, runbook | `deploy/merchandising-assistant/runbooks/deletion-request.md:42`; `src/pipeline/deletion.py:250-255` | If the run dies or the database call fails after the S3 write and before `complete_rewrite`, the rerun finds clean content and never completes it: two blocked loads stay for good. The runbook says **both are safe to discard**. Discarding the copy marks the current file processed: in the probe its sale was never loaded. | Let the rerun complete unfinished rewrites (from `ops.raw_rewrite`). Until then, tell the operator to replay, not discard. | ai-developer + ai-devops |
| D3 | Medium | manual, NFR-09 | `src/pipeline/raw_search.py:54-58`; `src/privacy/detectors.py` `_PHONE`; runbook `:24` | A phone number in free text is missed when the cell has any other digits and the number uses `/`, spaced hyphens, a non-breaking space, an en dash or a double space (`order 12: 415/555-0100`). The run reports success with the number still there. The runbook says phone punctuation does not matter. | Compare digit runs with wider separators, or name such cells for a person. Correct the runbook. | ai-developer |
| D4 | Medium (High before real volume) | manual, NFR-09, NFR-05 | `src/pipeline/deletion.py:38`, `:131-145`; `deploy/merchandising-assistant/chart/values.yaml:58` | **The 1 GiB Job is not credible.** Measured: listing structures alone take 589 MiB per million objects, and the second listing adds more. Measured: searching a 31 MiB CSV takes 328 MiB of heap, so the 128 MiB search limit means about 1.35 GiB (extrapolated). The run keeps no checkpoint, so it restarts from zero each time. It fails loudly, not falsely, but the 45-day deletion duty then cannot be met. | Stream the listing by prefix, checkpoint, lower the search limit or raise memory, and measure on a realistic bucket. | ai-developer + ai-devops |
| D5 | Medium | manual, NFR-09 | `src/privacy/subject_index.py:17-19`; `src/pipeline/raw_search.py:44-52` | Non-email identifiers are reduced to their digits, so `ACCT-7788` also matches another customer's `CUST-7788`. That record's personal columns are blanked and old versions purged: **irreversible loss of another person's data**, reported as normal success. The hashing is older; searching all of raw widens its reach. | Keep letters for identifiers that are not phone numbers (worker and deletion together). Report match counts before purging. | ai-developer |
| D6 | Medium, needs a person | manual, A-16 | `deploy/terraform/modules/storage/main.tf:55-69`; `src/pipeline/deletion.py:247` | S3 expiry counts from object creation. A rewrite creates a new version, so every rewritten file, with other people's data, is kept up to 3 more years. | Carry the original date as a tag and expire on it, or have legal accept it. | ai-devops + privacy |
| D7 | Low | manual | `src/pipeline/deletion.py:164-168`, `:187` | Older versions are read whole with `size=0`, so the search limit is applied only after loading (probe: 260 bytes read under a 50-byte limit). A large old version can kill the Job on every run. | Take version sizes from the version listing. | ai-developer |
| D8 | Low | manual, NFR-09 | `src/pipeline/raw_search.py:109-113`, `:232-235`; `deletion.py:141-144` | Success while data remains also for: an email as a folder name in a key (`customer=pat@person.example/…`, the last dot is stripped) or prefixed in a file name (`export_pat@…`); a short ID in a column whose header differs from the contract; `%40` encoding; a file arriving during the second pass (the runbook's caveat covers only this one). | Do not strip "extensions" from folder parts. State the other limits in the runbook. | ai-developer |
| D9 | Low | manual | `src/pipeline/deletion.py:198-205` | The comment says database faults stop the run. The store raises `DependencyUnavailableError`, a `DomainError`, so the run goes on and lists the key as needing a person. Not a false success. | Re-raise it. | ai-developer |
| D10 | Low, needs a person | manual, SC-24 | `src/db/migrations/0005_deletion_holds.sql` | `ma_deletion` can now update or delete any blocked load, so it could lift a hold without two-person discard. | Security sign-off, or a narrower function. | ai-developer |

## Could the rewrite or purge destroy data it should not?

- **Other people's records:** rows are kept and only matching cells or the row's personal columns are blanked. Exceptions: D5, D1(b), and a shared phone number or switchboard, which blanks every row carrying it (inherent).
- **Purging old versions** removes every older version of a rewritten file, including content the worker never read before it was replaced (probe: an earlier upload's second product is gone). HLSA 7.2 and ADR-14 ask for this. A version hidden behind a delete marker that holds the person is removed whole, with the other rows in it.
- **Write-once and legal:** the design puts no Object Lock on raw; the locked digest store is not touched by deletion. Whether deletion may override "raw is unmodified" (DQ-D3, SQ-02) is **still an open legal question** that the HLSA and security architecture require answering before real data.

## Read and found sound (not executed against real services)

- **PostgreSQL:** the SQL in `adapters/postgres/jobs.py` and `stores.py` reads as valid, and `0003` plus `0005` grant what the deletion job's statements need. **Never run.**
- **Chart:** only the deletion Job's deadline changed, to 48 h. A node drain or upgrade would end it (`backoffLimit: 0`).
- **IAM:** the deletion role has the list, read, write and version-delete actions the code uses (read of Terraform only).
- **Design documents are stale:** HLSA DF-12/C-06 and the security architecture still describe search by subject index. The index is still written and its keyed hashes of the deleted person remain.

## Is it safe to run deletion on real data?

**No, not yet.** Minimum conditions:

1. Fix D1. Until then, uploads and the worker would have to be stopped for the whole run.
2. Fix D2 or remove the "safe to discard" sentence.
3. Run it first against real PostgreSQL, S3 and Parquet on synthetic data, including a full run at expected object count and file size (D4).
4. Legal answers DQ-D3/SQ-02 and D6.
5. After each run, a person checks free-text columns for the identifier in other formats (D3, D8) and checks the row counts for over-matching (D5).

## Checks run

| Check | Result |
|-------|--------|
| App unit tests | 387 passed, 1 skipped (`pyarrow` missing: **Parquet unproven**), coverage 97% (`deletion.py` 93%, `raw_search.py` 95%) |
| `mypy --strict` on app `src` | No issues, 98 files |
| `ruff check`; `ruff check --select S,B` (fallback for security rules) | Passed; passed |
| `ruff format --check` | 119 files already formatted |
| `check_devops.py --all-apps` | 5/5 (static; Helm not found) |
| Reviewer's probes | `build/reports/ai-reviewer/probe_r1r2.py`, `probe_extra.py`, `probe_memory.py` |
| Memory measurements | 1,000,000 keys: 589 MiB. CSV 31 MiB (302,297 rows): 328 MiB traced heap. CSV 50/128 and JSONL runs did **not finish** on this machine and were stopped |

## Not checked

- Snyk, Sonar, dependency audit, gitleaks: not run. No uploads or installs.
- PostgreSQL, migration `0005`, S3 versioning behaviour, Parquet reading and rewriting (by reading only: a rewrite re-infers the schema, so timestamp columns become text and numeric types may change), Helm, Terraform, Docker, itest, e2e, nft.
- Run time at volume. **Estimate, not measured:** with 60-second DMS batches over 7 tables, up to about 10,000 files a day; at 2 sequential requests (assumed 20-50 ms) per file, 48 h covers about 3.5-8.6 million objects, so memory (D4) is reached first.
- Concurrency between a running worker and a deletion beyond D1.
- Everything outside R1 and R2; the earlier report's other findings are unchanged.

## Needs a person

1. Keep real-data deletion off until the conditions above are met; decide who fixes D1 and D2.
2. Legal/privacy: DQ-D3/SQ-02, D6, and whether the unmatched formats (D3, D8) are acceptable.
3. Security: sign off migration `0005` (D10).
4. Approve or provide an environment with PostgreSQL, S3 and `pyarrow`, and run Snyk, Sonar and a dependency audit.
