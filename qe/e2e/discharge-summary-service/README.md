# discharge-summary-service: end-to-end tests

Only a skeleton: `test_contract.py` checks offline that the contract tool reads the OpenAPI file, finds all 16 operations and that every error reply is a documented problem. No service runs yet. T-233 adds the tests against `BASE_URL`.

```bash
./gradlew :qe:e2e:discharge-summary-service:e2eTest
```

This suite never imports the service. No test costs money.
