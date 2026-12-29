# discharge-summary-service

Claude drafts a discharge summary, a clinician approves that exact version, and the worker files it in the hospital's record system (EHR) once.

**Status: milestone M0 (foundations).** There are settings, start-up checks, the rules of a job, hashes, an in-memory store and the database schema. There is no API, worker, Claude call or EHR client yet: they come with M1. The database schema has **not** run on PostgreSQL yet. All data is synthetic, and no real patient data may be used (plan section 13.3).

Plan: [docs/use-cases/discharge-summary-service/plan](../../docs/use-cases/discharge-summary-service/plan/).

## Build and test

```bash
./gradlew :apps:discharge-summary-service:check        # lint, type check, unit tests (coverage >= 80%)
```

`uv.lock` does not list this project yet: run `./gradlew uvLock` first (T-203). Without `uv`, use the commands of plan section 3.2.

## Module map

| Module | HLSA component | Plan tasks |
|--------|----------------|------------|
| `config.py`, `startup.py` | C-02, C-03 | T-206 |
| `domain/states.py`, `domain/reasons.py`, `domain/models.py`, `domain/api_names.py` | C-11 | T-207 |
| `domain/hashing.py` | C-12 | T-208 |
| `domain/rules.py`, `ports.py`, `adapters/memory.py`, `adapters/system.py` | C-04, C-05, C-16, C-17 | T-209 |
| `adapters/postgres/migrations.py`, `db/bootstrap.sql`, `db/migrations/` | C-04 | T-210 |

The rules of a job are written twice, in `adapters/memory.py` and in the SQL. `tests/contract/store_contract.py` is one test suite for both. It passes on the in-memory store; on PostgreSQL it runs once the PostgreSQL store exists (T-212).

## Database

1. An administrator runs `db/bootstrap.sql` once. It creates `ds_api`, `ds_worker`, `ds_migration` and `ds_restore`, all without the right to sign in.
2. The operator gives the first three a secret and the right to sign in. `ds_restore` is enabled by a person for a restore only, and disabled afterwards.
3. The migrations run as `ds_migration`: `migrate(connection, load_migrations())`. They are forward only, and an altered file is refused.

A refused rule raises SQLSTATE `DS001` with a name from `domain/rules.py`. The tests that prove this on PostgreSQL 17 are in `qe/itest/discharge-summary-service`; they have not run yet.

## Configuration

Environment variables only. A value outside its bounds stops the start, and the error names the variable, never its value. Purpose and source of each key: plan section 4.3.

| Variable | Default | Bounds |
|----------|---------|--------|
| `DS_ENVIRONMENT` | `local` | `local`, `dev`, `test`, `pre-prod`, `prod` |
| `DS_LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING`, `ERROR` |
| `DS_STORE` | `postgres` | `memory` only in `local` and `test` |
| `DS_DATABASE_URL` | none | Required for `postgres`. Secret |
| `DS_OIDC_ISSUER`, `DS_OIDC_AUDIENCE` | none | Required in shared environments. Pre-prod and prod refuse an issuer without HTTPS, an IP address, a name without a dot, and stub names |
| `DS_MAX_SIGN_IN_AGE_SECONDS` | unset | 60 to 86,400 |
| `DS_EHR_BASE_URL` | none | Required in shared environments |
| `DS_EHR_ADAPTER` | `simulator` | Prod refuses `simulator`. `real` is refused everywhere until a release holds the PHI switch record (SC-34), so prod cannot start yet |
| `DS_EHR_HONOURS_KEYS`, `DS_EHR_RELIABLE_SEARCH` | `false` | Set to `true` only when a contract test proved it |
| `DS_EHR_API_TIMEOUT_SECONDS`, `DS_EHR_WORKER_TIMEOUT_SECONDS` | 2, 10 | Above 0, up to 10 and 60 |
| `DS_EHR_SETTLE_SECONDS` | 30 | 1 to 600, above the worker timeout |
| `DS_RELEASE_MANIFEST` | `stub` | Pre-prod and prod refuse `stub` |
| `DS_CLAUDE_ROUTE` | `anthropic` | `anthropic`, `bedrock` |
| `DS_CLAUDE_ATTEMPTS`, `DS_CLAUDE_TIMEOUT_SECONDS` | 5, 120 | 1 to 10; 30 to 600 |
| `DS_DAILY_TOKEN_BUDGET`, `DS_MONTHLY_BUDGET_USD` | none | Required in shared environments, above 0 |
| `DS_MAX_SOURCE_CHARS` | none | Required, 1,000 to 4,000,000 |
| `DS_DRAFT_DEADLINE_MINUTES` | 30 | 1 to 30 |
| `DS_LEASE_SECONDS`, `DS_DRAFT_SLOTS`, `DS_FILING_SLOTS` | 120, 10, 3 | 30 to 900 and above the worker timeout; 1 to 100; 1 to 50 |
| `DS_FILING_WINDOW_HOURS`, `DS_REPLAY_WINDOW_HOURS` | 24, 72 | 1 to 24; from the filing window to 168 |
| `DS_FILING_REPLAY_ENABLED` | `false` | Prod refuses `true` |
| `DS_DRAFT_EXPIRY_DAYS`, `DS_REMINDER_DAYS` | 7, 7 | 1 to 30 |
| `DS_CLOSE_DAYS`, `DS_CONTENT_DAYS` | 30, 30 | 30 to 365; 30 to 90. The database refuses anything earlier than 30 |
| `DS_HOLD_LIFT_WAIT_HOURS` | 12 | 12 to 24 |
| `DS_REQUESTS_PER_10_MINUTES` | 20 | 1 to 1,000 |
| `DS_ARCHIVE_BUCKET`, `DS_ARCHIVE_KMS_KEY_ARN`, `DS_ARCHIVE_INTERVAL_SECONDS` | none, none, 300 | 10 to 300 seconds |
| `DS_REQUEST_HASH_KEYS` | none | Required in shared environments. `version:hex` pairs with commas, 32 bytes or more each. Secret |
| `DS_REQUEST_HASH_KEY_VERSION` | none | A version in `DS_REQUEST_HASH_KEYS` |

These variables must not exist, not even empty, because they change the Anthropic SDK behind the service's back: `ANTHROPIC_LOG` and `ANTHROPIC_CUSTOM_HEADERS` anywhere; `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE` and `ANTHROPIC_BASE_URL` outside `local`.

## Rules to keep

- Start the API and the worker through `startup.start()`. It refuses variables before the SDK is imported and checks the logs after the imports.
- Logs hold codes and IDs of this service, never free text. Put a code in `event`.
- An exact reason stays in the database. Replies, logs and alerts use `JobView` and `GeneralReason`.
- Never change the text that `domain/hashing.py` hashes: it breaks stored approvals.

## Traceability

See the generated [`TRACEABILITY.md`](TRACEABILITY.md).
