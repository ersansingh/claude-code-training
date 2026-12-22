# CLAUDE.md

Guidance for Claude Code when working in this repository.

## Overview

A Claude Code training repo that is also a Python mono-repo (Gradle drives the build, uv resolves Python).

- `docs/training/`: course material (PDFs and images).
- `docs/use-cases/<use-case>/`: requirements, and for some use cases architecture, API spec and plan.
- One service is built: `invoice-extraction-service`, which extracts and validates supplier invoice data with Claude.

## Layout

| Path | Contents |
|------|----------|
| `apps/<use-case>/` | Deployable service (`src/`, `tests/unit/`, `Dockerfile`) |
| `libs/common-*/` | Shared code: `api`, `logging`, `storage`, `testkit` |
| `qe/{itest,e2e,nft,ab-testing}/<use-case>/` | Black-box and container-based test suites |
| `deploy/` | Terraform, Helm charts, Argo CD, local Docker Compose stack |
| `.github/` | CI/CD workflows and their helper scripts |
| `build-logic/` | Gradle convention plugins |
| `.claude/skills/` | Skills that generate the documents, code, tests and delivery files |

Gradle discovers any `apps/*`, `libs/*` or `qe/*/*` folder that has a `build.gradle.kts`.

## Commands

On Windows PowerShell use `.\gradlew.bat` in place of `./gradlew`. Gradle needs `uv` on `PATH` (or `-Puv=<path>`, or the `UV` variable).

```bash
./gradlew check                                        # lint, type check, unit tests
./gradlew :apps:invoice-extraction-service:check       # one project
./gradlew :apps:invoice-extraction-service:dockerBuild # image invoice-extraction-service:dev
./gradlew uvLock                                       # after any dependency change; commit uv.lock

./gradlew uvSync                                       # install the workspace into .venv
uv run --no-sync pytest apps/invoice-extraction-service/tests/unit/test_router.py -k <name>
uv run ruff format                                     # fix formatting
```

Test suites are not part of `check`:

| Task | Needs |
|------|-------|
| `:qe:itest:invoice-extraction-service:itest` | Docker |
| `:qe:e2e:invoice-extraction-service:e2eTest` | `BASE_URL` |
| `:qe:nft:invoice-extraction-service:nftTest` | `BASE_URL` |
| `:qe:ab-testing:invoice-extraction-service:abTest` | `AB_DATASET`, `ANTHROPIC_API_KEY` |

A missing Docker or target skips locally, so read the skip summary before calling a suite passed. Tests marked `live` and the A/B experiments spend API money: ask before running them.

Run the service (needs `ANTHROPIC_API_KEY`):

```bash
uv run extract-invoices --input ./invoices --output ./out
uv run uvicorn invoice_extraction_service.api.app:create_app --factory --port 8000
docker compose -f deploy/invoice-extraction-service/local/compose.yaml up --build -d  # stubbed Claude, no key
```

## Service architecture

Code is in `apps/invoice-extraction-service/src/invoice_extraction_service/`.

`cli.py` → `wiring.py` → `services/pipeline.py`, which runs each file through:

1. `services/ingestion.py`: type, size and page checks.
2. `adapters/anthropic_extractor.py`: the Claude call, using the versioned prompt in `prompts/`.
3. `domain/models.py`: schema validation.
4. `services/router.py`: the only writer of `valid/`, `needs_review/` and `errors/`.

`services/cost.py` records token usage and cost. Services depend on the protocols in `ports.py`; only `wiring.py` chooses concrete adapters. One failing invoice must not stop a run.

`api/app.py` currently serves only `/health` and `/docs`. Not built yet: the extract endpoint, business rules, retries, concurrency, batch and the results index. Check the [app README](apps/invoice-extraction-service/README.md) for status and configuration (`IES_*` variables).

## Conventions

The full rules are in [monorepo-conventions.md](.claude/skills/ai-developer/references/monorepo-conventions.md).

- Python 3.12, `mypy --strict` on `src/`, ruff with line length 120.
- Unit tests run offline, with a coverage gate of 80%.
- Configuration comes only from environment variables. Logs are JSON, one event per line.
- A module docstring ends with `Implements: T-012, FR-EXT-01` (delivery files use a comment).
- Tests carry `@pytest.mark.covers("<ids>")`. `needs_task("T-017")` skips a QE test until that task is implemented.

## Rules and pitfalls

- Never commit secrets, real customer documents or personal data, including in fixtures and logs.
- `TRACEABILITY*.md` files are generated. Do not edit them by hand.
- `monorepo-conventions.md` is copied into the `ai-developer`, `ai-tester` and `ai-devops` skills. Change all three together.
- `check_devops.py` and `pin_actions.py` exist in both `.github/scripts/` and the `ai-devops` skill. Keep each pair identical.
- GitHub Actions are pinned to commit SHAs with `pin_actions.py`. Never type a SHA by hand.
- Deployments are Git changes that Argo CD applies. CI does not run `kubectl` or `helm upgrade`.
- Unit tests also run with the network blocked in CI, and `check` runs on Linux, Windows and macOS.

## Skills workflow

Requirements (`requirements-doc-generator`) → architecture (`hlsa-generator`, `security-architecture-generator`) → API (`api-spec-generator`) → plan (`implementation-plan-generator`) → code (`ai-developer`), tests (`ai-tester`), delivery (`ai-devops`).

`ai-developer` owns `apps/`, `libs/` and the root build files, `ai-tester` owns `qe/`, and `ai-devops` owns `.github/` and `deploy/`.
