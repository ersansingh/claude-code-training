# merchandising-assistant

A gated retail data pipeline and a grounded Claude assistant. **Milestones M0 to M2 are built on stand-ins**:
a blocking quality gate, twelve governed metrics, the API of the specification (30 operations) with role
checks, server-rendered pages, review and backfill, lineage and trace, deletion and retention. Nothing has run on
PostgreSQL, S3 or AWS, no real model or identity provider has been called, and all data is synthetic.

Design: [docs/use-cases/merchandising-assistant](../../docs/use-cases/merchandising-assistant/).

## Run it locally

No key, database or cloud account is needed: the Claude stub and the in-memory store are the defaults.

```bash
uv run python -m merchandising_assistant_standins erp                 # master data, stock, orders
uv run python -m merchandising_assistant_standins cdc                 # 7 days of sales and returns
uv run python -m merchandising_assistant_standins supplier            # one supplier CSV
uv run merchandising-assistant worker --once                          # without --once: every 5 minutes
uv run merchandising-assistant ask "What were net sales for store S001?"
uv run python -m merchandising_assistant_standins scenario --name delay   # or delete, rename, negative, ...
uv run python -m merchandising_assistant_standins extract --id h1 --days 30
uv run merchandising-assistant backfill --dataset sales --id h1 --requested-by you
uv run merchandising-assistant reconcile --dataset sales --end-date 2026-12-27
```

Generated events end yesterday by default. A record that first arrives more than 7 days after its event date
is held, so older files are loaded with `backfill`, not as changes.

Without `uv`, set `PYTHONPATH=apps/merchandising-assistant/src` and use `python -m merchandising_assistant.cli`
in place of `uv run merchandising-assistant`.

Files go to `.ma-local/` (ignored by Git). With the in-memory store every command starts empty; `ask` replays the raw folder first, because
nothing else survives between processes; publish IDs are therefore not stable between runs. Provenance is
appended to `.ma-local/provenance.jsonl` before the answer is printed. The stub understands only ISO dates,
`store S001`, `product P100` and questions about sales.

### Web application

```bash
uv run python -m merchandising_assistant_standins serve --port 8000    # web app and worker, one process
```

Open <http://localhost:8000/auth/login> and pick a stand-in user (`merchandiser`, `steward`, `auditor`,
`engineer`). Cookies are `Secure`: browsers accept them on `localhost` only. State is in memory and lost on exit.
The metrics are in `config_files/catalogue.yaml`; the stub itself only asks for net sales.

`create_app` alone (`uvicorn ... --factory`) starts the web workload without a worker, so queued decisions,
backfills, traces and file links stay pending.

### Operator commands

```bash
merchandising-assistant retention | reports | sample | digest [--date YYYY-MM-DD]
MA_DELETION_SUBJECT=<email or phone> merchandising-assistant deletion request --requested-by <you>
merchandising-assistant deletion approve --id <id> --approved-by <second person>
merchandising-assistant deletion run --id <id>          # or: deletion approve ... --run
merchandising-assistant discard request --load-id <id> --reason <why> --requested-by <steward>
merchandising-assistant discard approve --load-id <id> --approved-by <engineer>
```

In a deployed environment these run as Jobs that the `ma-operator` workflow requests by pull request.

A deletion reads every object and version under `raw/`, so it needs no index and no re-indexing of older data. It
keeps blocked and waiting files blocked and waiting. Uploads may go on: writes are conditional (`If-Match` on S3),
only versions listed before a write are removed, and the run lists again until nothing has changed. A value that only
resembles the identifier is left unchanged and named. It succeeds only if nothing in its last listing holds or may
hold the identifier; otherwise it fails and names the objects for a person (see the
[runbook](../../deploy/merchandising-assistant/runbooks/deletion-request.md)).

`deletion` and `discard` need `MA_STORE_BACKEND=postgres`, because a request has to outlive the command. Set `MA_DB_USER`
to the role of the job: `ma_worker`, `ma_retention` or `ma_deletion`.

### Container image and delivery

`Dockerfile` builds one image: the web workload runs `python -m merchandising_assistant.server`; the worker and
the jobs run the `merchandising-assistant` command. The stand-ins are not in the image. The chart, Compose stack
and runbooks are under [deploy/merchandising-assistant](../../deploy/merchandising-assistant/). The image cannot be
built until `uv.lock` is refreshed, and it has never been built.

## How the two workloads split (ADR-13)

The web workload reads curated data and audit records and can only **queue** changes in `ops.work_request`:
replays, corrections, late decisions, match decisions, backfills, traces and supplier-file links. It holds no
raw store. The worker applies each request through `ReviewService`, the backfiller or the broker, which check
it again. The reviewer's decision is audited by the web workload when it is made. Until the worker has run, the
queue views show the pending state and a second decision is a 409.

## Module map

| Component | Module |
|-----------|--------|
| C-02 Raw store | `adapters/{files,s3,memory}.py` |
| C-03 Supplier intake | `ingestion/{intake,supplier}.py`, `adapters/sqs.py` |
| C-04 Ingest and contract | `ingestion/{contracts,validator,registry,lateness,cdc_reader}.py` |
| C-05 Minimisation | `privacy/{allowlist,detectors,subject_index,masking}.py` |
| C-06 Gate, publisher, backfill | `pipeline/{gate,publisher,aggregates,registry,backfill}.py`, `worker.py` |
| C-07 Quarantine and review | `review/{service,apply,requests}.py`, `work.py` |
| C-08 Entity resolution | `entities/{resolve,publish}.py` |
| C-09, C-10, C-20 Stores | `adapters/memory.py`, `adapters/postgres/`, `db/migrations/`, `domain/tables.py` |
| C-11 Metric query | `metrics/`, `assistant/switches.py` |
| C-12 Grounding and provenance | `grounding/` |
| C-13 Deletion and retention | `pipeline/{deletion,retention}.py` |
| C-14 Alerts, monitoring, reports | `observability/{alerts,monitor,reports}.py` |
| C-16 Pages | `web/` |
| C-15 Stand-ins | `../merchandising_assistant_standins/` (not in the wheel) |
| C-17 API and access control | `api/`, `adapters/oidc.py` |
| C-19 Trace and raw access broker | `broker/` |
| C-18 Orchestrator | `assistant/`, `adapters/claude.py` |

## Pipeline rules

| Situation | Behaviour |
|-----------|-----------|
| Missing column, wrong type, bad envelope, duplicate key, personal data in promoted free text | Block the dataset, record the load, alert. Later change files wait until `replay` |
| Missing, negative or out-of-range value; unknown reference | Quarantine that record; unknown references retry for 24 hours |
| First arrival more than 7 days after the event date | Hold for a steward. Updates and deletes of published records apply at once |
| Volume more than 20% from last week; stale watermark; large supplier change | Alert, publish anyway |
| Supplier file breaks its contract | Reject the whole file. A snapshot feed carries on; a delta feed waits |

Contracts are in `config_files/contracts/` and `config_files/suppliers/`, thresholds in
`config_files/thresholds.yaml`. They are read at start-up.

## Change files (DMS)

The worker reads `raw/<source>/<table>/LOAD*.parquet` (full load) and
`raw/<source>/<table>/YYYY/MM/DD/<name>.parquet` (changes), with columns `Op`, `commit_time` (UTC) and
`source_position` (empty in a full load). There is no marker file: the watermark is the newest commit time in the
file. `.jsonl` is accepted in local and CI only.

## Configuration

Environment variables only; thresholds, contracts, catalogue, prices and prompts are files under `MA_CONFIG_DIR`.
The keys and defaults of plan section 4.3 are all accepted.

| Key | Default | Meaning |
|-----|---------|---------|
| `MA_ENVIRONMENT` | `local` | `local`, `ci`, `dev`, `test`, `pre-prod`, `prod` |
| `MA_QUEUE_URL`, `MA_ALERT_TOPIC_ARN` | none | Supplier events (SQS) and alerts (SNS). Without them: folder scan and log alerts |
| `MA_SUBJECT_HMAC_KEY` | random per process in local and CI | Keys the deletion index. **Required elsewhere** |
| `MA_LOOKBACK_DAYS`, `MA_VOLUME_BAND`, `MA_MATCH_MERGE`, `MA_MATCH_REVIEW` | `7`, `0.20`, `0.95`, `0.80` | Gate and matching thresholds |
| `MA_STORE_BACKEND` | `memory` | `memory` or `postgres`. Added in M0; `memory` is refused in pre-prod and prod |
| `MA_MODEL_BACKEND` | `stub` | `stub` or `anthropic`. Added in M0; `stub` is refused in pre-prod and prod |
| `MA_LOCAL_DIR` | `.ma-local` | Local raw folder and provenance file. Added in M0 |
| `MA_CODE_VERSION` | `0.1.0` | Recorded in provenance. Added in M0 |
| `MA_DB_HOST`, `MA_DB_NAME`, `MA_DB_USER`, `MA_DB_AUTH` | none, `merchandising`, `ma_web`, `iam` | PostgreSQL. `iam` signs a short-lived RDS token; `password` reads `PGPASSWORD` and is refused in pre-prod and prod. Neither has run against a server |
| `MA_RAW_BUCKET`, `AWS_REGION`, `AWS_ENDPOINT_URL` | none, `us-east-1`, none | S3 raw store |
| `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` | none | Needed only with `MA_MODEL_BACKEND=anthropic`. **That spends money** |
| `MA_MODEL`, `MA_EFFORT`, `MA_INFERENCE_GEO` | `claude-sonnet-5-6`, `low`, `us` | Model call |
| `MA_MODEL_FALLBACK` | `off` | Only `off` is implemented |
| `MA_IDENTITY_BACKEND` | `stub` | `stub` or `oidc`. `stub` is refused in pre-prod and prod |
| `MA_OIDC_ISSUER`, `MA_OIDC_CLIENT_ID`, `MA_OIDC_CLIENT_SECRET` | none | Required with `oidc`. The issuer must be https outside local and CI and equal the one in its discovery document |
| `MA_OIDC_REDIRECT_URI` | the request's own address | Required with `oidc` outside local and CI; register it with the provider |
| `MA_ROLE_GROUPS` | groups named like the roles | `role=group,...`, matched against the ID token's `groups` list |
| `MA_SESSION_KEYS` | random per process in local and CI | Comma-separated, at least 32 characters each; the first signs, all verify. **Required elsewhere** |
| `MA_ASSISTANT_ENABLED`, `MA_DISABLED_DATASETS`, `MA_PINNED_PUBLISH_IDS`, `MA_FEEDBACK_ENABLED` | `true`, none, none, `true` | Switches. Pins are `dataset=publish_id,...` |
| `MA_RATE_PER_MIN_USER`, `MA_RATE_PER_MIN_TOTAL`, `MA_DAILY_QUESTIONS_USER`, `MA_DAILY_COST_CAP_USD` | `10`, `120`, `200`, `30` | Counted in the database |
| `MA_TRACE_DAILY_*`, `MA_RETRIEVAL_DAILY_*` | `50`/`200`, `20`/`100` | Per user and total; web and broker both check |
| `MA_DIGEST_BUCKET` | none | Added in M2. Write-once bucket for the daily digest; without it, a local folder |
| `MA_TLS_CERT_FILE`, `MA_TLS_KEY_FILE` | none | Server certificate. Both or neither; required in pre-prod and prod |
| `MA_WORKLOAD` | `web` | `pipeline` for the worker and jobs, which hold no model key |
| `MA_HEARTBEAT_FILE` | none | The worker touches it after each clean cycle, for the liveness probe |
| `MA_ANSWER_DEADLINE_S`, `MA_MAX_MODEL_CALLS`, `MA_MAX_TOKENS` | `10`, `4`, `2000` | Bounds |

## Sign-in

`adapters/oidc.py` runs the authorization code flow with PKCE and verifies the ID token with PyJWT: signature
against the provider's JWKS (RS256, PS256 or ES256 only), issuer, audience and expiry (30 seconds of skew);
the nonce is compared with this sign-in's value. Keys are cached for an hour and refetched for an unknown key ID
at most once a minute. Sign-in is denied when the provider or its keys cannot be reached. Each host named in the
discovery document (issuer, token endpoint, JWKS) must be in the egress allow-list
(`egress_allowed_domains` in `deploy/<env>-us/terraform/terraform.tfvars`).

## Blocked or unproven

| Item | State |
|------|-------|
| Real sign-in (OIDC) | Built, **unproven against a real provider**: tested offline with locally generated keys and a fake provider. The provider must put a `groups` list in the ID token with scope `openid` only, accept `client_secret_basic`, and sign with RS256, PS256 or ES256 (a key published without `alg` is taken as RS256 or ES256 by its type). MFA is the provider's job (DQ-4) |
| `uv.lock` | **Stale.** `uv` is absent. Run `./gradlew uvLock` before committing; CI and the image build fail until then |
| Parquet (`pyarrow`) | Not installed. The simulator uses `.jsonl`, accepted only in local and CI |
| PostgreSQL (`psycopg`) | Not installed, no server. SQL, migrations (including `0003`), grants, triggers, locks and transactions are unproven; the adapters ran only against a recording cursor |
| S3, SQS, SNS (`boto3`) | Not installed. Adapters, including presigned links and version deletion, ran only against fake clients |
| Deletion drill on LocalStack (T-136) | Not run: it ran against the in-memory and local-folder stores only |
| Real Claude call | Never made |
| IAM database authentication | Built (`rds` auth token), never run against RDS |
| Time zones | Windows has no zone database without `tzdata`, so a fixed offset (UTC-5) applies there |

`pyarrow`, `psycopg[binary]`, `boto3` and `tzdata` are declared in `pyproject.toml` but never installed or locked.
`PyJWT[crypto]` is declared and installed (PyJWT 2.15.1, cryptography 51.0.1), but not in `uv.lock`.

## Known gaps and open questions

- An oversize object is refused from the listing without being loaded. A supplier's file is streamed once to index
  its people; a deletion opens objects up to 128 MiB and names larger ones. S3 and SFTP cannot enforce the limit at
  upload.
- A deletion scans all of `raw/` one object at a time and holds the listing in memory. Neither its run time nor its
  memory has been measured at three years of files. The subject index is still written, but deletion no longer reads
  it (the HLSA describes a search by index).
- Each cycle still lists the whole raw prefix (only the database lookup is incremental). Bounding the listing needs
  a design change: a cursor over key names could skip a late file.
- `ma_web` can now **read** the review queues (`quarantine.*`, `ops.blocked_load`, `ops.backfill`; migration
  `0003`). The security architecture's least-privilege table needs sign-off for this.
- The review screens and the crosswalk lookup read whole tables, and a backfill holds its whole range. Not sized for
  the 3x load of NFR-05.
- `lagging_sources` comes from each dataset's watermark, so it cannot name one store that is behind.
- A source that changes nothing writes no file, so its watermark ages and the freshness alert fires. Each dataset
  has its own alarm; telling idle from stalled needs a signal from the source, which the design does not have.
- A sales or return date before 2000 or more than a day after its commit is quarantined. A wrong date inside that
  range still widens the covered period. Orders and supplier files have no coverage guard.
- A trace reads at most 1,000 published rows.
- Entity similarity uses `difflib`, not `rapidfuzz`. No read-only curated views.
- Initial load has no date loop. Schedules for reconciliation and the jobs are in the chart (never run).
- The worker's database connection does not reconnect; the liveness probe restarts the pod.

## Checks

```bash
./gradlew :apps:merchandising-assistant:check
```
