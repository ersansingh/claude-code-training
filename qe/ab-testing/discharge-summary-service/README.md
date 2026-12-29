# discharge-summary-service: evaluation

Only a skeleton: `release-limits.yaml` holds the limits of NFR-09 and NFR-12, and `test_release_limits.py` checks them against the requirements and checks that a missing or too small evaluation does not pass. **No evaluation has run.** T-294 adds the harness and T-295 the cases.

```bash
./gradlew :qe:ab-testing:discharge-summary-service:abTest
```

No test calls Claude. The paid evaluation will need a flag and approval.
