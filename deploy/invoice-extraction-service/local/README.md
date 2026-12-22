# Local environment

Docker Compose stack that mirrors the deployed runtime without AWS or an Anthropic key.

| Service | Stands in for | Port |
|---------|---------------|------|
| `app` | the API pod (same image, read-only root FS, UID 10001, no capabilities) | 8000 |
| `claude-stub` | Claude Messages API (WireMock, mapping in `wiremock/mappings/`) | 8089 |
| `localstack` | S3 bucket `ies-local-invoices` and Secrets Manager (`localstack/init-aws.sh`) | 4566 |
| `postgres` | RDS results index | 5432 |

```bash
docker compose -f deploy/invoice-extraction-service/local/compose.yaml up --build -d
curl http://localhost:8000/health
BASE_URL=http://localhost:8000 ./gradlew :qe:e2e:invoice-extraction-service:e2eTest
docker compose -f deploy/invoice-extraction-service/local/compose.yaml down -v
```

Integration tests (`qe/itest`) start their own containers with Testcontainers and do not need this stack.
To use the real Claude API, put `ANTHROPIC_BASE_URL=` and your key in `deploy/invoice-extraction-service/local/.env` (git-ignored).
