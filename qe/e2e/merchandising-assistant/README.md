# merchandising-assistant: e2e tests

Black-box contract, acceptance, role-matrix and injection tests against a running environment (`BASE_URL`).

Against the local stack each test signs in through the identity stand-in. Start the stack with the limits raised,
or the suite runs into them:

```bash
MA_RATE_PER_MIN_USER=10000 MA_RATE_PER_MIN_TOTAL=100000 MA_DAILY_QUESTIONS_USER=100000 \
MA_LOGIN_RATE_PER_MIN_CLIENT=10000 MA_LOGIN_RATE_PER_MIN_TOTAL=100000 \
MA_TRACE_DAILY_USER=10000 MA_TRACE_DAILY_TOTAL=10000 MA_RETRIEVAL_DAILY_USER=10000 MA_RETRIEVAL_DAILY_TOTAL=10000 \
uv run python -m merchandising_assistant_standins serve --port 8000

BASE_URL=http://127.0.0.1:8000 ./gradlew :qe:e2e:merchandising-assistant:e2eTest
```

A deployed environment has no stand-in. Set `E2E_SESSION_COOKIE_<ROLE>` and `E2E_CSRF_TOKEN_<ROLE>` for
`MERCHANDISER`, `MERCHANDISER2`, `DATA_STEWARD`, `AUDITOR` and `DATA_ENGINEER`.

With the stub model these tests prove the application's rules, not model quality.
