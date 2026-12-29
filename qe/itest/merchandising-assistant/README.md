# merchandising-assistant: integration tests

Needs Docker; without it every test skips (CI sets `QE_REQUIRE_DOCKER=1` so it fails instead).
No test spends money: Claude is a WireMock stub.

| File | Proves | Also needs |
|------|--------|------------|
| `test_walking_skeleton.py` | M0 exit and the Messages request on the wire | WireMock image |
| `test_database.py` | Migrations, grants, triggers, atomic publication | `psycopg` (not yet a locked dependency: skips) |
| `test_pipeline.py` | M1: freshness, redaction, blocked load, quarantine, backfill, supplier events and alerts | `psycopg`, `boto3` (skips) |
| `test_raw_store.py` | Write-once raw objects on LocalStack | `boto3` (not yet a locked dependency: skips) |

```bash
./gradlew :qe:itest:merchandising-assistant:itest
```

**None of these has ever run.** They were written on a machine without Docker.
