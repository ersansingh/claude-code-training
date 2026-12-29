<!-- Implements: T-111, T-140, T-148 -->
# merchandising-assistant: local stack

The built image with PostgreSQL (5433), LocalStack (4567), a Claude stub (8090) and an identity stub (8091).
Services `migrate`, `seed`, `worker` and `app` run the image; the app listens on <http://localhost:8005>.

```bash
./gradlew uvLock                                   # once: the lock must list the app
docker compose -f deploy/merchandising-assistant/local/compose.yaml up --build -d --wait app
docker compose -f deploy/merchandising-assistant/local/compose.yaml down --volumes
```

The automated end-to-end check of this stack is `qe/itest/merchandising-assistant/tests/test_compose_stack.py`.
The image excludes the stand-ins, so `seed` and `app` mount them from the source tree. The dummy keys are
ignored by the stubs and nothing is spent. **This stack has never been started**: it was written on a machine
without Docker. `localstack/init-aws.sh` must have the executable bit when committed.
