# invoice-extraction-service

Extracts and validates supplier invoice data with Claude

Built from the implementation plan in [`docs/use-cases/invoice-extraction-service/plan/`](../../docs/use-cases/invoice-extraction-service/plan/).

## Build and test

```bash
./gradlew :apps:invoice-extraction-service:check        # lint, type check, unit tests (coverage >= 80%)
./gradlew :apps:invoice-extraction-service:dockerBuild  # container image invoice-extraction-service:dev
```

## Module map

| Module | HLSA component | Plan tasks |
|--------|----------------|------------|
| `cli.py` | C-01 CLI | T-008 |
| `config.py` | C-02 Config loader | T-003, T-004 |
| `services/ingestion.py` | C-03 Ingestion guard | T-009 |
| `services/pipeline.py`, `ports.py` | C-04 Run orchestrator | T-010, T-015 |
| `adapters/anthropic_extractor.py` | C-05 Extraction client | T-012, T-016 |
| `services/registry.py`, `prompts/` | C-06 Prompt and schema registry | T-011 |
| `domain/models.py` | C-07 Validation engine (schema stage) | T-006 |
| `services/router.py` | C-09 Outcome router and writer | T-014 |
| `services/cost.py` | C-10 Usage and cost ledger | T-013 |
| `common_storage` (lib) | C-11 File / object store | T-014 |
| `api/app.py`, `common_api` (lib) | C-12 HTTP API (Phase 2) | T-034 |
| `common_logging` (lib) | C-15 Structured logger | T-005 |
| `wiring.py` | composition root | T-015 |

Not built yet: business rules and retries (C-07 stage 2, C-08, milestone M2), concurrency (T-020), the extract endpoint (T-035..T-037), batch (C-13) and the results index (C-16).

## Configuration

| Variable | Default | Purpose |
|----------|---------|---------|
| `ANTHROPIC_API_KEY` | (required for extraction) | Claude API key; read only from the environment |
| `ANTHROPIC_BASE_URL` | Anthropic API | Override for a stub in local and integration tests |
| `IES_MODEL` | `claude-opus-5-5` | Model; must have a price entry |
| `IES_EFFORT` | `medium` | `output_config.effort` |
| `IES_TOOL_CHOICE_MODE` | `auto` | `auto` (prompt names the tool; required on Opus 5.5) or `tool` (forced) |
| `IES_REFUSAL_FALLBACK` | `true` | Server-side refusal fallback (`fallbacks: "default"`) |
| `IES_MAX_TOKENS` | `16000` | Output cap; a cut-off response becomes `TRUNCATED` |
| `IES_PROMPT_VERSION` | `1.0.0` | Selects `prompts/extraction-<version>.md` |
| `IES_MAX_MB` / `IES_MAX_PAGES` | `30` / `20` | Ingestion limits (`FILE_TOO_LARGE`) |
| `IES_TOLERANCE_TOTAL` / `IES_TOLERANCE_LINE` | `0.02` / `0.01` | Reconciliation tolerances (rules arrive in M2) |
| `IES_LOG_LEVEL` | `INFO` | JSON log level (stderr for the CLI, stdout for the API) |

Out-of-range values stop the program at start-up with exit code 2, naming the setting.

## Run locally

```bash
export ANTHROPIC_API_KEY=...   # or a key from your secret manager
uv run extract-invoices --input ./invoices --output ./out
uv run uvicorn invoice_extraction_service.api.app:create_app --factory --port 8000
```

Exit codes: 0 when every invoice reached `valid/` or `needs_review/`, 1 when any ended in `errors/`, 2 for configuration or usage errors.

## Traceability

See the generated [`TRACEABILITY.md`](TRACEABILITY.md).
