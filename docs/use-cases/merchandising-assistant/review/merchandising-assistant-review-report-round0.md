# Review: merchandising-assistant (M0-M3, commit 993bb73 plus uncommitted working tree)

**Verdict:** FAIL, because there are three High findings and four due Must requirements are Partial (FR-ING-01, FR-DQ-01, NFR-09, NFR-13). The review is also **incomplete**: Snyk, Sonar, the dependency audit, gitleaks and every Docker, Terraform and Helm check did not run. The findings alone mean FAIL.

Reviewed on 2026-12-29 by a reviewer who did not build it. M4 (people-only) is not due. Paths starting `src/` mean `apps/merchandising-assistant/src/merchandising_assistant/`.

## Scans

| Tool | Ran? | Critical | High | Medium | Low | Note |
|------|------|----------|------|--------|-----|------|
| Snyk (code, dependencies, IaC, container) | No | - | - | - | - | Not installed; uploads not approved |
| Sonar | No | - | - | - | - | `sonar-scanner` not installed |
| pip-audit | No | - | - | - | - | No `uv` or `pip-audit`: **dependency vulnerabilities are unchecked** |
| gitleaks | No | - | - | - | - | Fallback: regex search for key formats in changed and untracked files found only marked fake keys in tests |
| `ruff --select S,B,C90,SIM,PL` (fallback; app `src`, `libs`) | Yes | 0 | 0 | 0 | 116 | No `S` or `B` findings; all are complexity, argument-count and magic-number rules. Output in `build/reports/ai-reviewer/ruff-security.txt` |
| `ruff check apps libs qe .github` | Yes | | | | 1 | E501 at `.github/scripts/check_devops.py:9`, a file this work did not change |
| `ruff format --check` | Yes | | | | 0 | 236 files formatted |
| `mypy --strict` (app `src`) | Yes | | | | 0 | 96 source files |

### Test and check results

| Run | Result |
|-----|--------|
| App unit tests | 249 passed, 1 skipped (`pyarrow` missing, so **Parquet is unproven**), coverage 96% (gate 80%) |
| invoice-extraction-service unit tests | 66 passed |
| `.github/scripts/tests` | 61 passed |
| e2e against the in-memory stand-in (stub model and identity) | 43 passed |
| nft against the same stand-in | 8 passed, 1 skipped (restore drill); 5 users, 20 s, 2,000 lines, so it proves **no NFR** |
| ab-testing, offline (`-m "not live"`) | 8 passed, 3 deselected; 271 evaluation cases, 51 injection cases |
| itest | 25 skipped (no Docker) |
| `check_devops.py --all-apps` | 5/5 (static only; Helm not found) |
| `check_tests.py` | 6/6 (1 waived: EXIT-M4) |

Tests needed `PYTHONPATH` set to the source folders because the workspace is not synced. `./gradlew check` was not run.

## Findings

| # | Severity | Source | file:line | Problem and impact | Fix | Owner skill |
|---|----------|--------|-----------|--------------------|-----|-------------|
| 1 | High | manual, SC-06/SC-08 | `src/worker.py:216,227,240` (also 150) | Supplier files are downloaded whole before any size check; `check_size` runs only during parse. One huge upload can exhaust worker memory and, being re-read each cycle, stop all ingestion. Exploitable by any supplier once intake is enabled (it is off today). | Check the object size (HEAD/list) before `get`; reject and record oversize objects; enforce a limit at upload. | ai-developer |
| 2 | High | manual, NFR-01/05 | `src/worker.py:158-177,213-216,227,237-244` | Every cycle downloads every raw object ever received before checking whether it was processed (confirmed: an idle second cycle made 20 reads for 19 objects). With 3 years of raw data the cycle cannot finish inside the 15-minute target, and cost grows without bound. | Decide from the listing and registry (key, ETag or version) before reading; keep a per-prefix cursor. | ai-developer |
| 3 | High | manual, FR-ING-01/NFR-01 | `deploy/terraform/modules/dms/main.tf:1-3,86-125`; `modules/pipeline-app/main.tf:111-127`; `src/worker.py:158-165` | Real change capture cannot reach the worker: (a) nothing writes the `.watermark` markers it waits for; (b) no `source_position` column, which the validator requires; (c) DMS with date partitioning writes `raw/<source>/<schema>/<table>/YYYY/MM/DD/`, the app reads `raw/<source>/<table>/ingest_date=.../`; (d) one source and task per app and `source_name` never passed (default `pos`), so ERP cannot be captured. (a) is disclosed; (c) is from reading the config against DMS behaviour and needs confirmation on AWS. DMS is disabled. | Define the producer contract (markers, position column, layout) and build it; two sources; contract test on real DMS output. | ai-devops + ai-developer |
| 4 | Medium | manual | `src/worker.py:276-280,175` | An unexpected non-domain exception in one change file is re-raised and aborts the whole cycle, every cycle: later datasets, supplier files and review decisions stop. Reproduced with a deeply nested `.jsonl` line (`RecursionError`). The Parquet branch (`ingestion/cdc_reader.py:49-52`) is also unguarded, so a corrupt Parquet file should do the same (not run: no `pyarrow`). | Wrap parse errors as contract errors; isolate each dataset and file in the cycle. | ai-developer |
| 5 | Medium | manual | `src/worker.py:249-251` | A change file that is bad for good blocks its dataset forever; there is no discard operation (disclosed in the runbook). | Add an audited, two-role discard. | ai-developer |
| 6 | Medium | manual, SC-04 | `src/api/app.py:100-101` | The whole request body is read before authentication and before any size check. Confirmed: a 60 MiB anonymous POST was accepted in full, then answered 401. Memory denial of service. | Enforce a body limit while streaming, before `dispatch`. | ai-developer |
| 7 | Medium | manual, NFR-13 | `deploy/terraform/modules/pipeline-alarms/main.tf:6-60` | All freshness and pipeline alarms come from worker log events and treat missing data as healthy. A dead, hung or crash-looping worker raises none of them; only the daily retention and digest job alarms treat silence as a fault. | Add a heartbeat alarm (`breaching` on missing) and a queue-age alarm. | ai-devops |
| 8 | Medium | manual, FR-DQ-06/NFR-13 | `deploy/{dev,test,pre-prod,prod}-us/terraform/terraform.tfvars:21` | `alarm_emails = []`: every alarm and steward alert goes to an SNS topic with no subscriber. Nothing flags this as a placeholder to fill. | Require a non-empty list for pre-prod and prod. | ai-devops |
| 9 | Medium | manual, NFR-09 | `deploy/merchandising-assistant/chart/templates/jobs.yaml`; `runbooks/deletion-request.md` | No deployed way to request or approve a deletion (disclosed); only `deletion run --id` can run. The 45-day obligation cannot be met in operation. | Provide an audited request and approval path. | ai-devops + ai-developer |
| 10 | Medium | manual, FR-DQ-01 | `src/worker.py:336-338`; `src/pipeline/gate.py:127-129` | The acceptance criterion says the steward is alerted **before** publication; the volume (and freshness) alert is sent after the publication has committed. With no baseline the check is skipped silently to the steward. | Send the alert before commit, or agree a change to the criterion. | ai-developer |
| 11 | Medium | manual, FR-ASK-03 | `src/config_files/catalogue.yaml:60-66`; `contracts/order_line.yaml` | `open_order_quantity` says "lines that are still open", but the contract has no status column and the query filters none. Unless the source deletes closed lines, the answer is a wrong figure. | Add and filter on status, or rename the metric. | ai-developer |
| 12 | Medium | manual, NFR-04/05 | `src/adapters/postgres/stores.py:473-484` | `coverage()` aggregates a whole fact table on each Ask and Operations page load, under a 3 s statement timeout whose cancellation is not mapped to a domain error: likely 500s at real volume. Unproven (no PostgreSQL). | Store coverage at publication time. | ai-developer |
| 13 | Medium | manual, NFR-05 | `src/adapters/postgres/stores.py:231`; `src/pipeline/publisher.py:193,210`; `backfill.py:241` | One query per key in `latest_versions`; all quarantine items loaded on every publication; whole current tables held in memory for backfill and reconcile. | Batch and filter in SQL. | ai-developer |
| 14 | Medium | manual, FR-LIN-03 | `src/pipeline/backfill.py:214-216`; `broker/broker.py:103` | A backfill with more than one extract file records a combined hash that no raw object has, so trace cannot find source rows. This covers the initial 2-year load (A-18). Row numbers would also index the concatenation. | Keep the source object and row per row. | ai-developer |
| 15 | Medium | manual, FR-ING-04 | `src/worker.py:216,227,259` | Lateness is measured from when the worker registered the file, and files behind a blocked dataset are not registered until it is unblocked. After a block or outage near 7 days, on-time records are held as late. | Use the object's arrival time. | ai-developer |
| 16 | Medium | manual | `deploy/terraform/modules/pipeline-app/main.tf:99-109` | The transfer module is never given `allowed_cidrs` (and the config type has none), so an enabled SFTP endpoint would have no ingress rule and be unreachable. | Pass supplier CIDRs through. | ai-devops |
| 17 | Medium | manual, SC-16/NFR-03 | `.github/workflows/promote.yml`; `ma-evaluation.yml` | The evaluation and injection gate is a manual workflow; nothing stops promotion to prod without a passing run for that image. | Make promotion require the passing run, or record it as a release sign-off step. | ai-devops |
| 18 | Low | manual, FR-DQ-07 | `src/pipeline/publisher.py:214`; `pipeline/gate.py` (quarantine item key) | A record whose key column was invalid keeps the bad key, so after correction it publishes but is marked `superseded`. | Set status from the corrected key. | ai-developer |
| 19 | Low | manual | `src/api/routes.py:295-297` | `isdigit()` without `isascii()`: a crafted trace cursor offset such as `²` should raise and return 500 (not run against a completed trace). | Add `isascii()`, as `_limit` does. | ai-developer |
| 20 | Low | manual, SC-13 | `src/grounding/render.py:196-204` | Suffixes (`{r1.value}k`) and words such as "a third" or "quarter" are not rejected, so wording can rescale a figure. | Reject adjacent letters and fraction words. | ai-developer |
| 21 | Low | manual | `src/adapters/postgres` migration 0001 | `numeric(18,2)` silently rounds amounts with more decimals; the memory store does not. | Validate scale at the contract. | ai-developer |
| 22 | Low | manual, SC-05 | `/auth/login` handler in `src/api/routes.py` | Unauthenticated calls each insert a login row, unlimited; purged only daily. | Rate limit. | ai-developer |
| 23 | Low | manual, SC-23 | migration 0002 | `audit.feedback` has no refuse-change trigger (role grants still limit the web role). | Add it or drop the append-only claim. | ai-developer |
| 24 | Low | manual, FR-ASK-03 | `src/metrics/query.py` | A date range partly outside published coverage returns the partial sum for the whole range. | State the covered range or answer unavailable. | ai-developer |
| 25 | Low | manual, SC-20 | `src/cli.py:45-50` | "Two-person" deletion rests on two free-text names; one operator can supply both. | Take identities from authentication. | ai-developer |
| 26 | Low | manual | `modules/queue` against `src/worker.py:49,154` | The app's dead-letter step at 3 receives does not move the message; redrive is 5, so dead-letter alerts repeat. | Align the two. | ai-devops + ai-developer |
| 27 | Low | manual | `apps/merchandising-assistant/Dockerfile` | RDS trust bundle is added from a URL without a checksum; base image is not pinned by digest (as in the invoice Dockerfile). | Pin both. | ai-developer |

**Merge blocker, already known:** `uv.lock` does not list the new app and its dependencies, so the image build with `--frozen` and CI will fail until `uv lock` is run elsewhere.

## Regression review of the live eu-west-1 platform

No regression found by reading the diffs. New platform variables default to the previous behaviour, the eu root filters exclude the US app, the eu Argo CD project cannot deploy it, and the invoice service is still selected by all four ApplicationSets (its values name no `platform`). The 66 invoice and 61 CI-script tests pass. **Not proven:** no `terraform validate` or `plan`, no Argo CD rendering, no workflow run or `actionlint`. Before merge, a person must confirm that each eu plan shows no unintended change and that the generated Applications are unchanged (all four ApplicationSets gained a `selector`; dev, test and pre-prod should be checked for deletion of Applications).

## Requirements conformance

"Implemented" means proven by offline tests against stand-ins. PostgreSQL, S3, Parquet, real SSO and the real model are unproven throughout. Code and test names are under `src/` and `apps/merchandising-assistant/tests/unit/` or `qe/*/merchandising-assistant/`.

| ID | Priority | Verdict | Code | Test | Gap |
|----|----------|---------|------|------|-----|
| FR-ING-01 | Must | **Partial** | `ingestion/cdc_reader`, `pipeline/publisher` | unit, itest (skipped) | Finding 3; 15-minute criterion unprovable |
| FR-ING-02 | Must | Implemented | `ingestion/registry`, `adapters/s3`, `broker` | unit, itest (skipped) | Deletion rewrites raw by design |
| FR-ING-03 | Must | Implemented | `ingestion/registry`, `publisher` | unit; database test skipped | |
| FR-ING-04 | Must | Implemented | `ingestion/lateness` | unit | Finding 15 |
| FR-ING-05 | Should | Implemented | `lateness`, `review` | unit, e2e | |
| FR-ING-06 | Should | Implemented | `pipeline/backfill` | unit, e2e | Finding 14 |
| FR-DQ-01 | Must | **Partial** | `pipeline/gate` | unit | Finding 10 |
| FR-DQ-02 | Must | Implemented | `validator`, `gate` | unit | |
| FR-DQ-03 | Must | Implemented | `validator`, `gate` | unit | |
| FR-DQ-04 | Must | Implemented | `publisher`, `metrics/query` | unit | |
| FR-DQ-05 | Should | Implemented | `ingestion/supplier`, contracts | unit | Finding 1 |
| FR-DQ-06 | Should | Implemented | `observability/alerts` | unit | Delivery unverified; finding 8 |
| FR-DQ-07 | Should | Implemented | `review/apply` | unit | Finding 18 |
| FR-PRIV-01 | Must | Implemented | `privacy/`, contract allow-list | unit, ab offline | Names in free text are not detectable (accepted residual) |
| FR-PRIV-02 | Must | Implemented | `api/authz`, IAM | unit, e2e role matrix | IAM unverified on AWS |
| FR-PRIV-03 | Must | Implemented | `entities/` | unit | |
| FR-PRIV-04 | Should | Implemented | `entities/resolve` | unit, e2e | |
| FR-ASK-01 | Must | Implemented | `assistant/`, `metrics/` | unit, e2e | Real model not run; finding 11 |
| FR-ASK-02 | Must | Implemented | `grounding/render`, `web/pages` | unit, e2e | |
| FR-ASK-03 | Must | Implemented | `metrics/query`, `orchestrator` | unit, e2e | Findings 11, 24 |
| FR-ASK-04 | Must | Implemented | `adapters/oidc`, `api/auth` | unit (offline keys), e2e (stub) | Real SSO unverified |
| FR-ASK-05 | Could | Implemented | `api/routes` | unit, e2e | |
| FR-LIN-01 | Must | Implemented | `grounding/provenance` | unit, e2e | |
| FR-LIN-02 | Must | Implemented | lineage in `publisher`, `aggregates` | unit, e2e | |
| FR-LIN-03 | Should | Partial | `broker` | unit, e2e | Finding 14 |
| NFR-01 | Must | Unverifiable, at risk | `worker`, `monitor` | stand-in smoke only | Findings 2, 3 |
| NFR-02 | Should | Unverifiable | `worker`, `monitor` | stand-in only | Finding 2 |
| NFR-03 | Must | Unverifiable | `ma_eval` (synthetic, 271 cases) | offline only | Paid run not approved; business-verified questions are M4 |
| NFR-04 | Should | Unverifiable | `orchestrator`, HPA | stand-in only | Finding 12 |
| NFR-05 | Should | Unverifiable, at risk | | stand-in only | Findings 2, 12, 13 |
| NFR-06 | Should | Unverifiable | chart, database module | restore drill skipped | No AWS |
| NFR-07 | Must | Implemented (statically) | terraform, chart | unit, e2e; database grants skipped | No plan, scan or live check |
| NFR-08 | Must | Implemented in code | `tools`, `render` | 51 offline cases, e2e | Model resistance needs the live run |
| NFR-09 | Must | **Partial** | `pipeline/deletion`, `privacy/` | unit | Finding 9; monthly sampling is a person's task |
| NFR-10 | Must | Implemented | `retention`, migrations | unit | |
| NFR-11 | Should | Unverifiable | `web/pages` | markup checks only | No WCAG audit |
| NFR-12 | Could | Unverifiable | `web/pages` | | Needs a user |
| NFR-13 | Must | **Partial** | `monitor`, pipeline-alarms | unit | Findings 7, 8 |
| NFR-14 | Should | Implemented | `config`, `config_files/` | unit | Image rebuild needed if files are baked in: confirm that meets "without code release" |
| NFR-15 | Should | Implemented | `orchestrator`, `limits` | unit | Alarm unverified |

Business rules: BR-01, BR-02, BR-03, BR-05, BR-06 and BR-07 are covered by the requirements above and hold in offline tests. BR-04 (served figures keep their as-of time while blocked) is tested through FR-DQ-04, though no file mentions its ID.

No unrequested user-facing behaviour was noted. The API matched the OpenAPI contract tests; two spec gaps are already recorded (`signOut` has no 401; pages document no validation error).

## Dismissed findings

- Fallback ruff complexity and magic-number results (116): style and maintainability rules outside the repository's configured set.
- Database logging of statement parameters (security design HF-05): handled, `log_parameter_max_length` and `..._on_error` are `0` (`modules/pipeline-app/main.tf:141-144`).
- Secret-like strings in three test files: marked fake keys.
- Unicode digits in the answers `limit` and `cursor` parameters: probed, correctly 422.

## Not checked

- Snyk, Sonar, dependency audit, gitleaks, Trivy, semgrep: see Scans.
- `terraform fmt/validate/plan`, tflint, `helm lint/template`, Argo CD rendering, `actionlint`, image build, container scan, compose stack (never started).
- itest, restore drill, live evaluation, A/B experiments, any real Claude call, any AWS resource.
- Parquet reading (no `pyarrow`), PostgreSQL SQL, migrations and grants, S3 and SQS behaviour.
- Whether `openssl` exists in the runtime image for the chart's TLS init container.
- Accessibility with real tools; front-end behaviour in a browser.
- HLSA and data strategy were used only where a finding needed them, not audited.

## Needs a person

1. Run Snyk, Sonar and a dependency audit, or approve installing and uploading; run `uv lock`.
2. Review each eu-west-1 Terraform plan and the generated Argo CD Applications before merge.
3. Security sign-off on migration `0003`.
4. Choose the deletion request and approval path (privacy and platform owners).
5. Decide the DMS producer design with the source DBAs and confirm the S3 layout on AWS.
6. Approve the paid evaluation; provide business-verified questions.
7. Fill alarm recipients, incident contacts and other TODO values; all M4 work.
