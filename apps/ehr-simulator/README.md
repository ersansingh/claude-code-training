# ehr-simulator

A stand-in for the hospital's record system (HLSA component C-08), used by `discharge-summary-service` outside prod.

**Status: scaffold only (T-202).** The API comes with T-213 and the fault switches with T-214.

- Synthetic patients only, obviously invented.
- It shares no code with the service, and the two meet only over HTTP. Otherwise one mistake could hide in both.
- It never runs in prod: the service refuses it there. Its image file will not be called `Dockerfile` (T-280), because `check_devops.py` expects a prod folder for every app that has one.

```bash
./gradlew :apps:ehr-simulator:check
```

Plan: [docs/use-cases/discharge-summary-service/plan](../../docs/use-cases/discharge-summary-service/plan/).
