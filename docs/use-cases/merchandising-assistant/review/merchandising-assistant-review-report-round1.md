# Review: merchandising-assistant (M0-M3, commit 993bb73 plus uncommitted working tree), after fix round 1

**Verdict:** FAIL, because one High finding remains (real change capture cannot write to S3) and due Must requirements FR-ING-01 and NFR-13 are Partial. The review is also **incomplete**: Snyk, Sonar, the dependency audit, gitleaks and every Docker, Terraform and Helm check did not run. The findings alone mean FAIL.

Reviewed on 2026-12-29 by a reviewer who did not build or fix it. M4 (people-only) is not due. The previous report is kept as `merchandising-assistant-review-report-round0.md`. Paths starting `src/` mean `apps/merchandising-assistant/src/merchandising_assistant/`.

## Scans

| Tool | Ran? | Critical | High | Medium | Low | Note |
|------|------|----------|------|--------|-----|------|
| Snyk (code, dependencies, IaC, container) | No | - | - | - | - | Not installed; uploads not approved |
| Sonar | No | - | - | - | - | `sonar-scanner` not installed |
| pip-audit | No | - | - | - | - | Not installed: **dependency vulnerabilities are unchecked** |
| gitleaks | No | - | - | - | - | Fallback: regex for key formats in the app, `deploy`, `qe`, `.github`; no match |
| `ruff --select S,B,C90,SIM,PL` (fallback; app `src`, `libs`) | Yes | 0 | 0 | 0 | 123 | No `S` or `B`; complexity, argument-count, magic-number and loop rules (`build/reports/ai-reviewer/ruff-security-round1.txt`) |
| `ruff check apps libs qe .github` | Yes | | | | 1 | E501 at `.github/scripts/check_devops.py:9`, not changed by this work |
| `ruff format --check` | Yes | | | | 0 | 241 files |
| `mypy --strict` (app package) | Yes | | | | 0 | 87 files (stand-ins package not included in this run) |

### Test and check results

| Run | Result |
|-----|--------|
| App unit tests | 281 passed, 1 skipped (`pyarrow` missing: **Parquet unproven**), coverage 96% |
| invoice-extraction-service unit tests | 66 passed |
| `.github/scripts/tests` | 77 passed |
| e2e against the local stand-in (fresh data folder) | 43 passed |
| nft against the same stand-in, `.venv/Scripts` on `PATH` | **8 passed, 1 skipped** (restore drill, no DSN). The reported "locust is not installed" failures were a `PATH` problem. 5 users, 20 s, 2,000 lines: proves no NFR |
| `check_devops.py --all-apps` | 5/5 (static; Helm not found) |
| `check_tests.py` | 6/6 (74 IDs tested, 1 waived) |

A first e2e and nft run failed because it reused a raw folder in the old `ingest_date=` layout left in the temp directory; on a fresh folder all passed. Tests ran with `PYTHONPATH` set to the source folders; `./gradlew check` and itest were not run.

## Earlier findings

| # | Was | Status | Evidence and residual |
|---|-----|--------|-----------------------|
| 1 | High | Fixed | Size checked from the listing before download (`src/worker.py:360`, `:303`), also in the broker. SC-06 upload limit still not enforced; see N4 |
| 2 | High | **Partly (Medium)** | Loaded objects are no longer downloaded. Each cycle still lists every object ever received and loads every `ops.raw_seen` row (`worker.py:213-215,251-255`); with 3 years of 60-second DMS files this is unbounded |
| 3 | High | **Partly (High)** | Markers gone, `source_position` added, DMS layout read, two sources. But DMS cannot reach S3 (N1). Layout unproven on AWS; `dms.sources` empty |
| 4 | Medium | Fixed | Per step, dataset and file isolation; parse errors wrapped. Parquet guard not run |
| 5 | Medium | Fixed | Audited two-name discard of blocked loads. Failures that never block are not covered (N3) |
| 6 | Medium | Fixed | Body read stops past 64 KiB (`api/app.py:100-107`) |
| 7 | Medium | Fixed | Heartbeat (15 min) and queue-age alarms. Terraform unproven; see N5 |
| 8 | Medium | Fixed | Empty `alarm_emails` fails the plan in pre-prod and prod. dev and test still empty; SNS subscriptions need confirming |
| 9 | Medium | Fixed (unproven) | `ma-operator` workflow and deletion Job; no Helm or cluster run |
| 10 | Medium | Fixed | Volume and freshness alerts sent before commit; missing baseline alerted |
| 11 | Medium | Fixed | Renamed `order_quantity` with an honest description |
| 12 | Medium | Fixed (unproven) | Coverage stored at publication; timeouts mapped. No PostgreSQL |
| 13 | Medium | **Partly (Low)** | Version lookups batched, items filtered. Backfill and reconcile still hold whole ranges; review applies load all items each cycle |
| 14 | Medium | Fixed | Backfill rows name their own extract and row |
| 15 | Medium | Fixed | Arrival time is the object's |
| 16 | Medium | Fixed (unproven) | `allowed_cidrs` passed, with a precondition |
| 17 | Medium | Fixed | Promotion to prod requires a passed `ma-evaluation gate` run for the commit |
| 18 | Low | Fixed | Status follows the published row |
| 19 | Low | Fixed | `isascii()` added |
| 20 | Low | Fixed | Suffixes and fraction words rejected; small gaps in N7 |
| 21 | Low | Fixed | Excess scale quarantined |
| 22 | Low | Fixed | Sign-in rate limit; see N8 |
| 23 | Low | Fixed (unproven) | Trigger in migration 0004 |
| 24 | Low | Fixed | Partial periods refused; residuals in N6 |
| 25 | Low | **Partly (Low)** | Deployed Job takes GitHub logins; CLI still takes free text, no role check, enforcement rests on branch protection |
| 26 | Low | Fixed | Redrive and `MAX_RECEIVES` both 3 |
| 27 | Low | Fixed | All three digests exist and match (checked by public read-only requests to Docker Hub, ghcr.io and the RDS trust store) |

23 fixed, 4 partly (2, 3, 13, 25).

## Open and new findings

| # | Severity | Source | file:line | Problem and impact | Fix | Owner skill |
|---|----------|--------|-----------|--------------------|-----|-------------|
| N1 (3) | High | manual | `deploy/terraform/modules/dms/main.tf:29-35` | The DMS security group allows egress only to `10.0.0.0/8`. The S3 target is reached through a **gateway** endpoint, whose addresses are public S3 ranges, so the replication instance cannot write: no POS or ERP change would arrive once enabled. Missed in round 0. Also confirm the account-level `dms-vpc-role`, which nothing here creates. | Add an egress rule to the S3 prefix list; document or create the role; test on AWS. | ai-devops |
| 2 | Medium | manual, NFR-05 | `src/worker.py:212-220,250-259` | See earlier finding 2. | Per-prefix cursor or date-bounded listing; query only listed keys. | ai-developer |
| N2 | Medium (new with the fix) | manual, NFR-13, FR-ASK-02 | `src/ingestion/cdc_reader.py:76-90`; `src/observability/monitor.py:39-48`; `src/assistant/orchestrator.py:222-232`; `deploy/terraform/modules/pipeline-alarms/main.tf:19` | Watermarks now come from file content, so an idle table (master data, stores closed overnight) looks stale. All CDC contracts have a 15-minute target. The `freshness` alarm takes the maximum across datasets with no dimension, so it would stay in ALARM and not notify a real breach; the app's alert also stays "open" for an idle dataset; answers list POS or ERP as lagging. Seen in the stand-in: master datasets alert at once. | A source heartbeat or "caught up to" signal (HLSA C-01), or per-dataset rules and alarm dimensions. | ai-developer + ai-devops |
| N3 | Medium | manual | `src/worker.py:395-399`; `src/ingestion/validator.py:73-108` | A failure that is not a contract or gate error creates no blocked load: the file is retried every cycle, its dataset waits, and discard cannot apply. A reachable case: `convert("integer", "3000000000")` passes, but `line_no` and `lead_time_days` are PostgreSQL `integer` (the database failure itself is inferred, not run). | Range-check integers; turn data errors into a blocked load. | ai-developer |
| N4 | Low (new with the fix) | manual, NFR-09 | `src/worker.py:320-338` | Oversize files are never read, so their people are not indexed; a deletion request misses them though they stay in raw for 3 years. SC-06 has no upload size limit either. | Stream and index, expire rejected oversize objects, or limit at upload. | ai-developer + ai-devops |
| N5 | Low | manual | `src/worker.py:160-176`; `deploy/merchandising-assistant/chart/templates/worker.yaml` | The heartbeat is written only between cycles. A cycle over 15-20 minutes (initial load, backlog) raises the alarm and the liveness probe restarts the worker. | Beat between files. | ai-developer |
| N6 | Low (new with the fix) | manual, FR-ASK-03 | `src/metrics/query.py:127-145`; `src/adapters/postgres/stores.py` `_record_coverage` | Coverage only widens, so one future-dated or very old record defeats the guard; orders and supplier data are not checked. A period ending after the latest sale (for example, month end) is refused, and grounding stops the model stating the covered dates. | Bound event dates; let the answer cite covered dates by reference. | ai-developer |
| 13 | Low | manual | `src/pipeline/backfill.py`, `review/apply.py` | See earlier finding 13. | Batch and filter in SQL. | ai-developer |
| 25 | Low | manual, SC-20 | `src/cli.py`, `src/pipeline/discard.py:51-58` | See earlier finding 25. | Require review on operator PRs; check roles. | ai-developer + ai-devops |
| N7 | Low | manual, SC-13 | `src/grounding/render.py:22-39` | `{r1.value} lakhs`, `{r1.value} mil` and "a couple of {r1.value}" are accepted. | Add them. | ai-developer |
| N8 | Low | manual | `docs/use-cases/merchandising-assistant/api/merchandising-assistant-openapi.yaml`, `/auth/login` | The new 429 is not in the contract (disclosed). | Add it to the spec. | stage 4 (api-spec-generator) |

**Merge blocker, already known:** `uv.lock` does not list the new app, so the `--frozen` image build and CI fail until `uv lock` is run elsewhere.

## Regression review of the live eu-west-1 platform

No regression found by reading the diffs, including those changed in fix round 1. New platform variables default to the previous behaviour, eu roots skip apps that name another platform, the invoice service is still selected by all four ApplicationSets, the new promote step applies only to merchandising-assistant to prod, and the invoice and CI-script tests pass. **Not proven:** no `terraform validate` or `plan`, no Argo CD rendering, no workflow run or `actionlint`.

## Requirements conformance

"Implemented" means proven by offline tests against stand-ins. PostgreSQL, S3, Parquet, real SSO and the real model are unproven. Code paths are under `src/`, tests under `apps/merchandising-assistant/tests/unit/` or `qe/*/merchandising-assistant/`.

| ID | Priority | Verdict | Code | Test | Gap |
|----|----------|---------|------|------|-----|
| FR-ING-01 | Must | **Partial** | `ingestion/cdc_reader`, DMS module | unit, itest (not run) | N1 |
| FR-ING-02 | Must | Implemented | `ingestion/registry`, `adapters/s3`, `broker` | unit | |
| FR-ING-03 | Must | Implemented | `registry`, `publisher` | unit | |
| FR-ING-04 | Must | Implemented | `ingestion/lateness` | unit | |
| FR-ING-05 | Should | Implemented | `lateness`, `review` | unit, e2e | |
| FR-ING-06 | Should | Implemented | `pipeline/backfill` | unit, e2e | |
| FR-DQ-01 | Must | Implemented | `pipeline/gate`, `publisher`, `worker` | unit | |
| FR-DQ-02 | Must | Implemented | `validator`, `gate` | unit | N3 (retried, not blocked; nothing is published) |
| FR-DQ-03 | Must | Implemented | `validator`, `gate` | unit | |
| FR-DQ-04 | Must | Implemented | `publisher`, `metrics/query` | unit | |
| FR-DQ-05 | Should | Implemented | `ingestion/supplier` | unit | |
| FR-DQ-06 | Should | Implemented | `observability/alerts` | unit | Delivery unverified |
| FR-DQ-07 | Should | Implemented | `review/apply`, `pipeline/discard` | unit | |
| FR-PRIV-01 | Must | Implemented | `privacy/` | unit, ab offline | Free-text names not detectable (accepted) |
| FR-PRIV-02 | Must | Implemented | `api/authz`, IAM | unit, e2e | IAM unverified |
| FR-PRIV-03 | Must | Implemented | `entities/` | unit | |
| FR-PRIV-04 | Should | Implemented | `entities/resolve` | unit, e2e | |
| FR-ASK-01 | Must | Implemented | `assistant/`, `metrics/` | unit, e2e | Real model not run |
| FR-ASK-02 | Must | Implemented | `grounding/render`, `web/pages` | unit, e2e | N2 affects lagging notes |
| FR-ASK-03 | Must | Implemented | `metrics/query` | unit, e2e | N6 |
| FR-ASK-04 | Must | Implemented | `adapters/oidc`, `api/auth` | unit, e2e (stub) | Real SSO unverified |
| FR-ASK-05 | Could | Implemented | `api/routes` | unit, e2e | |
| FR-LIN-01 | Must | Implemented | `grounding/provenance` | unit, e2e | |
| FR-LIN-02 | Must | Implemented | `publisher`, `aggregates` | unit, e2e | |
| FR-LIN-03 | Should | Implemented | `broker` | unit, e2e | |
| NFR-01 | Must | Unverifiable, at risk | `worker`, `monitor` | stand-in only | N1, finding 2, N2 |
| NFR-02 | Should | Unverifiable | `worker`, `monitor` | stand-in only | |
| NFR-03 | Must | Unverifiable | `ma_eval` | offline only | Paid run not approved |
| NFR-04 | Should | Unverifiable | `orchestrator`, HPA | stand-in only | |
| NFR-05 | Should | Unverifiable, at risk | `publisher` | stand-in only | Findings 2, 13 |
| NFR-06 | Should | Unverifiable | chart, database | drill judged only; live part skipped | No AWS |
| NFR-07 | Must | Implemented (statically) | terraform, chart | unit, e2e | No plan or scan |
| NFR-08 | Must | Implemented in code | `tools`, `render` | offline cases, e2e | Live run needed |
| NFR-09 | Must | Implemented | `pipeline/deletion`, `ma-operator` | unit, script tests | N4; deployed path unproven; sampling is a person's task |
| NFR-10 | Must | Implemented | `retention`, migrations | unit | |
| NFR-11 | Should | Unverifiable | `web/pages` | markup only | No WCAG audit |
| NFR-12 | Could | Unverifiable | `web/pages` | | Needs a user |
| NFR-13 | Must | **Partial** | `monitor`, pipeline-alarms | unit | N2 |
| NFR-14 | Should | Implemented | `config_files/` | unit | Confirm baked-in files meet "without code release" |
| NFR-15 | Should | Implemented | `orchestrator`, `api/limits` | unit | Alarm unverified |

Business rules BR-01, 02, 03, 05, 06 and 07 hold through the requirements above. BR-04 is tested through FR-DQ-04, though no file names it.

## Dismissed findings

- The 123 fallback ruff results: outside the repository's configured rule set.
- First-run e2e (2) and nft failures: stale temp data in the old layout, not a defect. Nothing is deployed, so no old-layout data needs migrating.

## Not checked

- Snyk, Sonar, dependency audit, gitleaks, Trivy, semgrep.
- `terraform fmt/validate/plan`, tflint, `helm lint/template`, Argo CD rendering, `actionlint`, image build, container scan, compose stack.
- itest, live restore drill, live evaluation, A/B experiments, any Claude call, any AWS resource.
- Parquet, PostgreSQL SQL, migrations (including 0004), grants and triggers, S3 and SQS behaviour.
- Accessibility with real tools. HLSA and data strategy were used only where a finding needed them.

## Needs a person

1. Run Snyk, Sonar and a dependency audit, or approve installing and uploading; run `uv lock`.
2. Review each eu-west-1 Terraform plan and the generated Argo CD Applications before merge.
3. Security sign-off on migration `0003`, and review of `0004`.
4. Decide the source "caught up to" signal (N2) with the source DBAs; prove DMS on AWS.
5. Switch on branch protection and CODEOWNERS teams (operator steps rely on it); protect the `ma-eval` environment.
6. Approve the paid evaluation; provide business-verified questions.
7. Fill alarm recipients, confirm SNS subscriptions, fill other TODO values; all M4 work.
