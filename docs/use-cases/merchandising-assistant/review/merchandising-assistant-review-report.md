# Review: merchandising-assistant (M0-M3, commit 993bb73 plus uncommitted working tree), final review after fix round 2

**Verdict:** FAIL. The deletion process (NFR-09) reports success while copies of the person's data remain, and it silently drops blocked files from loading. The review is also **incomplete**: Snyk, Sonar, the dependency audit, gitleaks and every Docker, Terraform and Helm check did not run. **The findings alone mean FAIL.**

Reviewed on 2026-12-29 by a reviewer who did not build or fix it. M4 (people-only) is not due. Earlier reports are kept as `-round0.md` and `-round1.md`. Paths starting `src/` mean `apps/merchandising-assistant/src/merchandising_assistant/`.

## Scans

| Tool | Ran? | Critical | High | Medium | Low | Note |
|------|------|----------|------|--------|-----|------|
| Snyk (code, dependencies, IaC, container) | No | - | - | - | - | Not installed; uploads not approved |
| Sonar | No | - | - | - | - | `sonar-scanner` not installed |
| pip-audit | No | - | - | - | - | Not installed: **dependency vulnerabilities are unchecked** |
| gitleaks | No | - | - | - | - | Fallback: regex for key formats in the app, `deploy`, `qe`, `.github`; one hit, a deliberately fake test key (`test_walking_skeleton.py:18`) |
| `ruff --select S,B` (fallback; app `src`, `libs`) | Yes | 0 | 0 | 0 | 0 | |
| `ruff check apps libs qe .github` | Yes | | | | 1 | E501 at `.github/scripts/check_devops.py:9`, a file this work did not change |
| `ruff format --check apps libs qe .github` | Yes | | | | 0 | Over `.` it stops on a skill template that is not valid TOML |
| `mypy --strict` (app `src`) | Yes | | | | 0 | 97 files |

## Test and check results (this review's own runs)

| Run | Result |
|-----|--------|
| App unit tests | 299 passed, 1 skipped (`pyarrow` missing: **Parquet unproven**), coverage 97% |
| invoice-extraction-service unit tests | 66 passed |
| `.github/scripts/tests` | 80 passed |
| e2e against the local stand-in, fresh data folder | 43 passed |
| nft against the same stand-in | 8 passed, 1 skipped (restore drill, no DSN). 5 users, 20 s, 2,000 lines: proves no NFR |
| `check_devops.py --all-apps` | 5/5 (static; Helm not found) |
| `check_tests.py` | 6/6 (74 IDs tested, 1 waived) |
| Reviewer's deletion probes | 6 ran, all reproduced R1 or R2 (copies in `build/reports/ai-reviewer/`) |

Tests ran with `PYTHONPATH` set to the source folders. `./gradlew check` and itest were not run.

## Open findings

| # | Severity | Source | file:line | Problem and impact | Fix | Owner skill |
|---|----------|--------|-----------|--------------------|-----|-------------|
| R1 | High | manual, NFR-09, FR-DQ-02; present before the fix rounds | `src/adapters/postgres/jobs.py:126-131`; `src/adapters/memory.py:554-558`; `src/pipeline/deletion.py:137-141` | A rewritten object is always registered as **processed**. If the deletion rewrites a blocked (or otherwise unloaded) file, the worker then skips it for good: **every record in that file is silently never published**, the dataset's later files apply past the hold with no two-person discard or audit entry, and the blocked load stays listed as `blocked`. Reproduced for a blocked sales file (0 of its rows loaded) and a blocked delta supplier file. People are indexed before checks, so blocked files are the normal target. Consequence: wrong sales, stock and supplier figures with no alert. | Carry over the old object's processed state; move the blocked load to the new hash. | ai-developer |
| R2 | High | manual, NFR-09 | see below | **A deletion completes and reports success while the person's data stays in raw** (up to 3 years). Nothing tells the operator. | Index at registration for every file, whatever happens next; index by every key; make `run` fail or list unindexed raw objects. | ai-developer |
| | | | `src/worker.py:322-327` | (a) The fixer's item, **confirmed**: delta supplier files waiting behind a blocked file are registered but not indexed. Probe: `objects=0`, file unchanged. | | |
| | | | `src/worker.py:253-258` | (b) Wider than (a): change files behind a blocked file are never read, so never indexed. One blocked sales file leaves every later sales file invisible to deletion until it is cleared. Reproduced. | | |
| | | | `src/adapters/postgres/jobs.py:77-87`, `stores.py:394-407` | (c) Identical content under two keys (a supplier redelivery) is registered once; only the first key is rewritten. Reproduced. | | |
| | | | `src/worker.py:262-266`, `:273-275` | (d) A file over the **row** limit is rejected before indexing. Reproduced. | | |
| | | | `src/worker.py:358-361`, `:341-343` | (e) By reading: change files over the size limit, and files of a supplier with no contract, are never indexed. | | |
| N2 | Medium (partly fixed) | manual, NFR-13, FR-ASK-02 | `src/observability/monitor.py:36-46`; `src/ingestion/cdc_reader.py`; `deploy/terraform/modules/pipeline-alarms/main.tf` (freshness), `variables.tf:11-22`; `src/assistant/orchestrator.py` `_dataset` | Alarms are now per dataset, so one idle table no longer hides the others. Freshness still comes from file content: an idle table (master data, stores closed) sits in ALARM, so a later real delay on **that** dataset raises nothing new, stores alarm every night, and answers call the source lagging. The 15-minute values also repeat the contracts by hand. | A "caught up to" heartbeat from capture (HLSA C-01). | ai-developer + ai-devops |
| 2 | Medium (partly fixed) | manual, NFR-05, NFR-01 | `src/worker.py:129`, `:209-215`, `:252-253`, `:289-293` | Loaded objects are no longer re-downloaded or re-queried. Every cycle still lists every object ever received, and the new `_loaded` cache keeps one entry per object for the life of the process. At 60-second DMS files that can reach millions of entries within a year or two, against a 2 GiB limit (estimate, not measured). | Date-bounded listing or a per-prefix cursor; bound the cache. | ai-developer |
| N6 | Low (partly fixed) | manual, FR-ASK-03 | `src/ingestion/validator.py:165-172`; `src/review/service.py:25-41` | Sales and returns dates are now bounded and the covered dates can be cited. By reading: a steward's correction is not held to the bound, so it can publish a future date and widen coverage; a mistyped year from 2000 on still widens it; order and supplier data are unchecked. | Apply the bound to corrections. | ai-developer |
| 13 | Low (partly fixed) | manual, NFR-05 | `src/pipeline/backfill.py` (`run`, `_candidate`) | Reconcile now reads one day at a time. Backfill still holds the whole extract and range in memory. | Batch. | ai-developer |
| 25 | Low (not fixed) | manual, SC-20 | `src/cli.py`, `src/pipeline/discard.py`, `deletion.py:98-102` | The app only checks that two free-text names differ and checks no role. Two-person control rests on CODEOWNERS and branch protection, which are not switched on by this work. | Switch on protection; check roles. | ai-devops + ai-developer |
| N7 | Low (mostly fixed) | manual, SC-13 | `src/grounding/render.py` `_QUANTITY_WORDS`, `_RESCALED` | `{r1.value} trillion` and `{r1.value} percent` are accepted (checked). | Add them. | ai-developer |

**Merge blocker, already known:** `uv.lock` does not list the new app, so the frozen image build and CI fail until `uv lock` is run elsewhere.

## Round 1 findings, verified

| # | Status now | Evidence |
|---|------------|----------|
| 2 | Partly (Medium) | See above |
| 3 / N1 | Fixed in code, **unproven** | S3 prefix-list egress rule and `dms-vpc-role` handling in `modules/dms/main.tf`. No `terraform validate` or plan; `dms.enabled` is false and `sources` empty everywhere, so no capture is configured |
| N2 | Partly (Medium) | See above |
| N3 | Fixed | Integers range-checked; database data errors now block the load; tests pass. PostgreSQL itself not run |
| N4 | Partly | Oversize supplier files are streamed and indexed; the rest of the gap is R2 |
| N5 | Fixed | Beats between files. One file that takes over 20 minutes would still trip it |
| N6 | Partly (Low) | See above |
| N7 | Mostly fixed (Low) | See above |
| N8 | Fixed | 429 is in the OpenAPI spec for `/auth/login` |
| 13 | Partly (Low) | See above |
| 25 | Not fixed (Low) | As the fixer stated |

## Regression review of the live eu-west-1 platform

No regression found by reading the diffs. New platform variables default to the previous behaviour; the eu roots skip apps that name another platform; the four ApplicationSets gained a selector that the invoice service still matches; the S3 endpoint policy and CloudTrail data events are off when their lists are empty; the new promote step applies only to merchandising-assistant to prod. Invoice and CI-script tests pass. **Not proven:** no `terraform validate` or `plan`, no Argo CD rendering, no workflow run or `actionlint`.

## Requirements conformance

"Implemented" means proven by offline tests against stand-ins. PostgreSQL, S3, Parquet, real SSO and the real model are unproven. Rows not tied to a finding rest on this run's passing tests and the earlier reviews' reading; I did not re-read every module for them.

| ID | Priority | Verdict | Gap |
|----|----------|---------|-----|
| FR-ING-01 | Must | Unverifiable | Code and Terraform present; DMS disabled, never run |
| FR-ING-02, 03, 04 | Must | Implemented | |
| FR-ING-05, 06 | Should | Implemented | |
| FR-DQ-01, 03, 04 | Must | Implemented | |
| FR-DQ-02 | Must | **Partial** | R1: a deletion lifts the hold and drops the blocked file |
| FR-DQ-05, 06, 07 | Should | Implemented | Alert delivery unverified |
| FR-PRIV-01, 02, 03 | Must | Implemented | IAM unverified; free-text names not detectable (accepted) |
| FR-PRIV-04 | Should | Implemented | |
| FR-ASK-01, 02, 04 | Must | Implemented | Real model and real SSO not run; N2 affects lagging notes |
| FR-ASK-03 | Must | Implemented | N6 |
| FR-ASK-05 | Could | Implemented | |
| FR-LIN-01, 02 | Must | Implemented | |
| FR-LIN-03 | Should | Implemented | |
| NFR-01 | Must | Unverifiable, at risk | Findings 2, N2 |
| NFR-02 | Should | Unverifiable | |
| NFR-03 | Must | Unverifiable | Paid evaluation not approved |
| NFR-04 | Should | Unverifiable | Reduced stand-in load only |
| NFR-05 | Should | Unverifiable, at risk | Findings 2, 13 |
| NFR-06 | Should | Unverifiable | Restore drill skipped |
| NFR-07 | Must | Implemented (statically) | No plan or scan |
| NFR-08 | Must | Implemented in code | Live run needed |
| NFR-09 | Must | **Partial** | R1, R2; monthly sampling is a person's task |
| NFR-10 | Must | Implemented | |
| NFR-11 | Should | Unverifiable | No WCAG audit |
| NFR-12 | Could | Unverifiable | Needs a user |
| NFR-13 | Must | **Partial** | N2 (a judgement: other alarms cover failures; the verdict is FAIL without it) |
| NFR-14 | Should | Implemented | Freshness alarm values are a second copy (N2) |
| NFR-15 | Should | Implemented | Alarm unverified |

BR-01 to BR-07 follow the requirements above; BR-01 is weakened by R1 only in that the hold is lifted (the dropped file is never published).

## Dismissed findings

- E501 in `check_devops.py` and the TOML template that stops `ruff format .`: not from this work.

## Not checked

- Snyk, Sonar, dependency audit, gitleaks, Trivy, semgrep.
- `terraform fmt/validate/plan`, tflint, `helm lint/template`, Argo CD rendering, `actionlint`, image build, container scan, compose stack.
- itest, live restore drill, live evaluation, A/B experiments, any Claude call, any AWS resource.
- Parquet (including how a deletion rewrites a Parquet file), PostgreSQL SQL, migrations, grants and triggers, S3 and SQS behaviour.
- The pipeline-status, requirements tables, DMS, alarm, chart and workflow files were read; the HLSA, data strategy, security architecture and plan were not re-read in full.

## Needs a person (priority order)

1. **Do not run any deletion request on real data until R1 and R2 are fixed.** Decide who fixes them; there is no further automated fix round. After the fix, re-index raw objects already received.
2. Run Snyk, Sonar and a dependency audit (or approve installing and uploading), and run `uv lock`.
3. Review each eu-west-1 Terraform plan and the generated Argo CD Applications before merge.
4. Switch on branch protection and CODEOWNERS teams (finding 25); protect the `ma-eval` environment.
5. Security sign-off on migration `0003`, and review of `0004`.
6. With the source DBAs, decide the "caught up to" signal (N2), fill DMS sources and prove capture, Parquet and PostgreSQL on AWS.
7. Approve the paid evaluation and provide business-verified questions.
8. Fill alarm recipients and other TODO values, confirm SNS subscriptions; all M4 work.
