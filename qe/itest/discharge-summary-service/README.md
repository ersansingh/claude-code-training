# discharge-summary-service: integration tests

| File | Proves | Needs |
|------|--------|-------|
| `test_suite_setup.py` | Skips name their reason, CI fails instead of skipping, patients are invented | Nothing |
| `test_exit_m0.py`, `test_database_*.py` | Milestone M0 on PostgreSQL 17: migrations, rules and rights of every login (T-234) | A database |

**The database tests have never run.** They were written on a machine without PostgreSQL. A skip is not a pass: until they pass, T-210 and T-234 are "written, not verified".

The database tests need `psycopg` and one of these:

- Docker: the tests start `postgres:17.5`.
- `DS_TEST_DATABASE_URL`: an administrator's URL of a throw-away PostgreSQL 17 server. The tests create a database and the four `ds_*` roles there, and remove both afterwards. They refuse a server that already has these roles. If a run was killed, remove them by hand.

With `CI` or `QE_REQUIRE_DOCKER` set, a missing database fails the run.

```bash
./gradlew :qe:itest:discharge-summary-service:itest
```

No test calls Claude or costs money. `data/synthetic_patients.yaml` holds the invented patients.
