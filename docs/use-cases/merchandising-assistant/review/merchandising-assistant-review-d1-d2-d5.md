# Focused review: merchandising-assistant, findings D1, D2 and D5 (data deletion), commit b7f632f

**Verdict:** FAIL. D1 and D2 are fixed in the in-memory probes. D5 is only partly fixed: a deletion can still irreversibly blank another person's data, and can still report success while the person's data remains. Scanners did not run, so the review is also incomplete.

Reviewed on 2026-12-29 by a reviewer who did not build or fix the code. Scope: D1, D2, D5, what their fixes touched, and R1/R2 only as far as these fixes could reopen them. `src/` means `apps/merchandising-assistant/src/merchandising_assistant/`. All probes are the reviewer's own, on synthetic data.

## D1, D2, D5

| ID | Verdict | Evidence |
|----|---------|----------|
| D1 upload during a run | **Fixed** (in memory; S3 by reading) | A corrected file was uploaded before and after each of 13 storage and database calls (1st to 3rd use): 76 runs with an upload, none lost it, took it as already loaded or reported success while the person remained. Leftovers: N4, N7. |
| D2 holds after a failed rewrite; runbook | **Fixed** for the main path | Crash before the write, after recording, after the write and at completion: discard is refused while two holds exist, and the rerun leaves one hold, with the original ID, on the current content. "Discard neither, rerun" is correct advice there. Leftovers: N5, N6. |
| D5 ID matching destroys other data | **Partly** | `CUST-7788` is now kept when `ACCT-7788` is deleted. Other people's records are still blanked (N1, N2), with success reported. |

R1/R2: no probe lost a held or waiting file or published it wrongly. R2's effect (success while data remains) is still present through N3.

## Findings

| # | Severity | Source | file:line | Problem and practical consequence | Fix | Owner skill |
|---|----------|--------|-----------|-----------------------------------|-----|-------------|
| N1 | **High** | manual, NFR-09 (D5) | `src/privacy/detectors.py:15`; `src/pipeline/raw_search.py:70-80` | The email pattern starts in the middle of an address that has `'`, `&` or a non-ASCII letter before the match, and the "joined to letters" guard is skipped for emails. Deleting `brien@company.example` blanked `o'brien@company.example`; likewise `josépat@` for `pat@` and `mary&jones@` for `jones@`. **Another person's personal columns are blanked and old versions purged; the run reports success.** | Compare the whole address token. Name, do not blank, a match preceded by any character legal in a local part. | ai-developer |
| N2 | **High** where IDs use these prefixes, else Medium | manual, NFR-09 (D5) | `src/privacy/subject_index.py:17`, `:32-36` | An ID starting `PH-`, `MOB-`, `CELL-`, `TEL-` or `FAX-` with 7 or more digits is taken for a labelled phone number and reduced to digits. Deleting `PH-1234567` blanked a bare `1234567`; deleting phone `123-4567` blanked customer `PH-1234567`. Success both times. `PH1234567` is only named, not recognised as the same ID. | Treat a label as a phone label only when followed by `.`, `:` or a space and phone-shaped text, and never for the request identifier without confirmation. | ai-developer |
| N3 | **High** until privacy accepts it | manual, NFR-09, SC-20 (D5, R2) | `src/pipeline/raw_search.py:89-108` | **Success while the data remains**, for request `ACCT-7788`, in a personal-data column: `ACC-7788`, `Account 7788`, `Loyalty #7788`, `Acct No. 7788`, `7788 (Pat)`. A 36-character UUID, or `CUST-12-34-56-78`, inside longer text is also missed (only 4 parts are joined). The runbook says an ID "inside a longer value" is named; for these it is not. See below. | In a personal-data column, or a file without a contract, name (never blank) any value containing the request's digit run. Compare as many parts as the request has. | ai-developer |
| N4 | Medium (**High before real volume**) | manual, NFR-09; introduced by the D1 fix | `src/pipeline/deletion.py:156-163`, `:190-194` | **A run cannot succeed while sources keep writing.** Any new file seen by the final listing fails the run. DMS writes every 60 s (`deploy/terraform/modules/dms/main.tf`, `cdc_max_batch_interval = 60`), and listing all keys and versions of a large bucket takes about that long or longer (estimate). Probe: one unrelated new file per listing gave `DELETION_INCOMPLETE` naming a file that did not hold the person. It fails safely, but the 45-day duty needs DMS and supplier intake stopped, which the runbook does not say (it speaks of "an object that keeps changing"). | Fix a cut-off time: search everything that existed at it, read later arrivals once, and report success "as of" it. Or document pausing all sources. | ai-developer + ai-devops |
| N5 | Low | manual (D2) | `src/pipeline/deletion.py:250-262` | An interrupted rewrite is "completed" whenever the current content is not the old one, although it may never have been written. Crash between recording and writing, then a new upload: the blocked load moves to a hash that no object has. The upload still loaded; an orphan hold and a false link in the hash chain remain. | Complete only when current equals the new hash; otherwise name it for a person. | ai-developer |
| N6 | Low | manual (D2), runbook | `src/pipeline/deletion.py:301-308`; runbook "Two blocked loads" | A file over the worker's size limit is recorded only **after** the write. A crash in between leaves the old hold on content that no longer exists, a new one appears at the next worker cycle, and the rerun does not merge them. The runbook's "rerun leaves one blocked load" is wrong for this case. | Record before writing, or describe the case. | ai-developer + ai-devops |
| N7 | Low | manual (D1) | `src/pipeline/deletion.py:190-194` | A key already hidden behind a delete marker that is uploaded and deleted again during the run is not reread: success, with the person still in a version (probe on a fake S3). | Compare version lists, not only current objects. | ai-developer |
| N8 | Low | manual (D5) | `src/privacy/subject_index.py:39`; `src/pipeline/raw_search.py:49-57` | Separator removal makes `AB-1-234` and `AB-12-34` one ID. A 10-digit numeric account ID also matches the 11-digit ID `1` + it. Both blanked the other record. | State it, or apply these rules only to values that look like phone numbers. | ai-developer |

## The admitted gap (same ID, other prefix or wording)

It does **not** meet NFR-09 ("deletion requests met within 45 days") or the SC-20 verification ("no version holds the test subject"). The run says success, so nobody looks again, and monthly sampling is unlikely to find a short loyalty number. The runbook's one sentence ("not recognised") covers `ACC-7788` but not `Account 7788` or `7788 (Pat)`. The N3 fix only names values and destroys nothing, so there is little reason to accept the gap. If privacy accepts it, record that, and require a person to search for the bare number after each run.

## Slower unit tests (61 s to 226 s)

This is **not evidence of a performance defect** in the deletion code, but the whole increase is not explained.

- Measured here: 467 passed, 1 skipped in 204 s and 211 s without coverage.
- The new file `test_deletion_concurrency_and_matching.py` (80 tests) takes 46 s; `test_deletion_holds_and_coverage.py` (88 tests) takes 65 s. In both, the local-folder store variants are most of the time (72 of 111 s): Windows file calls, and `LocalRawStore.stat` walks the whole tree. That store is for local development only.
- A profile of two test files shows time in pure-Python YAML loading of the configuration at every application build, `nt.stat`/`scandir` and imports. No deletion function is among the top entries.
- The other tests also take far longer here than 61 s. I have no earlier per-test timings, so I infer, but have not shown, that the machine is slower or busier.
- Calls in one run grow linearly (100 objects: 100 reads; 400: 400). Per object there are now about 2 key listings, 1 version listing, 1 read and **1 database transaction** (`unfinished_rewrites`, a three-way join on an unindexed JSON field). On S3 and PostgreSQL this adds to D4's run-time risk (not measured). Query unfinished rewrites once per run.

## Read, not executed

- **S3 adapter:** `put_object` with `IfMatch` using the listing's ETag, and 412, 409 and 404 mapped to "changed", reads correctly. Only versions listed before the write are deleted; delete markers are not data. Terraform enables versioning and grants the version actions. With versioning suspended, deleting version `null` after a rewrite would delete the new content: never suspend it.
- **PostgreSQL:** the new statements read as valid and `ma_deletion` has the needed grants. Never run.
- **Outside this scope, needs checking:** `deploy/terraform/modules/storage/main.tf` denies `PutObject` with `StringNotEqualsIfExists` on the KMS key header, and `src/adapters/s3.py` sends no such header. As I read AWS's `IfExists` rule, a missing header matches the Deny, so **every rewrite would be refused** on real S3. It would fail loudly, not falsely.

## Is it safe to run deletion on real data?

**No, not yet.** Minimum conditions:

1. Fix N1 and N2. Until then, run only identifiers that cannot hit them, and have a person review what will be matched; there is no dry run.
2. Fix N3, or have privacy accept it in writing and search by hand after each run.
3. Stop DMS and supplier intake for the run, or fix N4. Do not replay or discard during a run or before a rerun.
4. Run it against real S3 (including the bucket policy), PostgreSQL and Parquet on synthetic data, at expected volume.
5. The earlier conditions still stand: D3, D4, D6, legal answer on DQ-D3/SQ-02. They were not re-reviewed.

## Checks run

| Check | Result |
|-------|--------|
| App unit tests | 467 passed, 1 skipped (`pyarrow` missing: **Parquet unproven**). Coverage not measured this time |
| `mypy --strict`, app `src` | No issues, 98 files |
| `ruff check`; `ruff format --check`; `ruff check --select S,B` (fallback for security rules) | Passed; 118 files formatted; passed |
| Probes | `build/reports/ai-reviewer/probe_d125.py`, `probe_d125_races.py`, `probe_d125_scale.py`. A first, larger upload-race run was stopped as too slow and replaced by the 76-run one |

## Not checked

- Snyk, Sonar, dependency audit, gitleaks. No uploads or installs.
- PostgreSQL, real S3, Parquet, Docker, Helm, Terraform, itest, e2e, nft.
- A worker and a deletion running truly at the same time.
- D3, D4, D6 to D10, and everything outside D1, D2 and D5.

## Needs a person

1. Keep real-data deletion off; decide who fixes N1 to N4.
2. Privacy: the N3 gap, and which ID formats the sources really use (this decides how serious N2 and N8 are).
3. Platform: confirm the bucket-policy point before relying on any rewrite.
4. Provide an environment with PostgreSQL, S3 and `pyarrow`, and approve Snyk, Sonar and a dependency audit.
