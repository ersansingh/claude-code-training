# discharge-summary-service: non-functional tests

Only a skeleton: `thresholds.yaml` holds the limits of NFR-01 to NFR-06, and `test_thresholds.py` checks them against the requirements. **Nothing has been measured.** T-293 adds the Locust scenarios.

```bash
./gradlew :qe:nft:discharge-summary-service:nftTest
```

No test costs money.
