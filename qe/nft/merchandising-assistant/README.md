# merchandising-assistant: nft tests

Non-functional tests: load, latency and availability against BASE_URL for merchandising-assistant.

```bash
./gradlew :qe:nft:merchandising-assistant:nftTest
```

Tests marked `needs_task("T-nnn")` are written ahead of the feature and skip until the app's code carries `Implements: T-nnn`.
Traceability: `covers(...)` markers, reported in `qe/TRACEABILITY-merchandising-assistant.md` by the ai-tester `check_tests.py`.

| Test | Needs |
|------|-------|
| `test_load.py` (`health`, `ask` at 50 users) | `BASE_URL`; outside the local stack `NFT_SESSION_COOKIE`, `NFT_CSRF_TOKEN` |
| `test_pipeline_volume.py` (freshness, 3x volume) | `BASE_URL` and `NFT_RAW_DIR` or `NFT_RAW_BUCKET` |
| `test_restore_drill.py` (RPO, RTO, provenance, deletion log) | two database DSNs and the drill's timestamps |

Sizing: `NFT_USERS`, `NFT_ASK_USERS`, `NFT_DURATION`, `NFT_VOLUME_LINES`, `NFT_RAW_SUFFIX`. A reduced run is a
smoke test and proves no NFR. Start the target with its rate and daily limits raised:

```bash
MA_RATE_PER_MIN_USER=100000 MA_RATE_PER_MIN_TOTAL=100000 MA_DAILY_QUESTIONS_USER=1000000 MA_DAILY_COST_CAP_USD=1000000
```

A load run against a real model **spends money**: use the stub, or get approval first.
