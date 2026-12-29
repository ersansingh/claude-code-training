# merchandising-assistant: pipeline status

## Problem statement
From the user: "generate requirement docs from th use case mentioned at of docs/training/fde-session9/Data_Pipelines_Quality__Lineage.pdf", then "use ai-sdlc-orchesterator skill for this use case".

The case study (page 16): "Illustrative US retail chain: dozens of store systems, supplier schema changes, returns posted days late." POS / ERP by CDC and supplier files with contracts; landing, staged, blocking gate, curated; MERGE loads, 7-day lookback, entity resolution, PII removed; Claude merchandising assistant; column-level lineage and answer provenance log.

## Stages
| # | Stage | Status | Output |
|---|-------|--------|--------|
| 1 | requirements-doc-generator | done | `merchandising-assistant-requirements.md` |
| 1b | ai-data-strategy (added by user) | done (marked Indicative) | `data-strategy/data-strategy.md` |
| 2 | hlsa-generator | done (v0.2, HF-01..14 applied) | `hlsa/` |
| 3 | security-architecture-generator | done | `security/` |
| 4 | api-spec-generator | done (checker 7/8; redirect-only sign-in routes have no 2xx) | `api/` |
| 5 | implementation-plan-generator | done (51 tasks, M0-M4) | `plan/` |
| 6 | ai-engg-implementor | M0-M3 written; OIDC verifier done, tested offline only; nothing proven on PostgreSQL/AWS/Docker (`uv.lock` stale); M4 is people-only | `apps/merchandising-assistant/`, `qe/`, `deploy/merchandising-assistant/local/` |
| 7 | ai-reviewer | D1/D2/D5 review FAIL: D1, D2 fixed; D5 partly; new High N1-N3; scanners not run; waiting for the user | `review/` |

## Decisions (user, 2026-12-28)
- Add the ai-data-strategy stage before the HLSA.
- Cloud: AWS.
- Claude through the Anthropic API.
- Scope: all requirements (Must, Should and Could), not only an MVP.

## Approvals
2026-12-28: user approved the design and its listed assumptions and said to start implementation without installing anything (no Docker on this machine; `uv` also absent).
2026-12-29: user approved installing PyJWT (with its crypto extra) into `.venv`; installed PyJWT 2.15.1 and cryptography 51.0.1.
Not approved: paid tests, cloud commands, uploads, any other install, commits or pushes.
Consequence: `uv.lock` cannot be regenerated here; do not commit until `uv lock` has been run elsewhere.

## Missing tools (checked 2026-12-28)
`uv`, Docker, `helm`, `terraform`, `snyk`, `sonar-scanner` are not on PATH. Java is present.

## Review rounds used
2 of 2

## M2 result (2026-12-29)
- Unit tests rerun by the orchestrator: merchandising-assistant 210 passed, 1 skipped (no `pyarrow`); invoice-extraction-service 66 passed.
- Agent-reported: coverage 96%; ruff and mypy pass; check_code M2 6/6; e2e 43 passed against stand-ins; itest 24 skipped (no Docker); nft 1 skipped; check_tests 5/6 (EXIT-M3, EXIT-M4, NFR-03, NFR-04 uncovered); check_devops 5/7 (M3 items); `./gradlew check` not run.
- T-128 partly done: ID token signatures cannot be verified for a real provider, and `MA_IDENTITY_BACKEND=oidc` is refused. T-131 and T-136 partly proven (no real S3 or LocalStack).
- Needs a person: security sign-off on migration `0003` (`ma_web` can read `quarantine.*`, `ops.blocked_load`, `ops.backfill`; new `ma_deletion` role).
- Open: a permanently bad blocked load cannot be discarded; API spec gaps (`signOut` has no 401; pages document no validation error) belong to stage 4.

## M3 result (2026-12-29)
- Rerun by the orchestrator: app unit tests 216 passed, 1 skipped; invoice 66 passed; CI script tests 61 passed; `check_devops.py --all-apps` 5/5.
- Agent-reported: check_tests 6/6 (1 waived); check_code M3 6/6; e2e 43 and nft 8 passed against a local stand-in (reduced load, proves no NFR); itest 25 skipped; no Docker, helm, terraform, actionlint, trivy, snyk or sonar run.
- `check_devops.py --use-case ... --run-tools` 6/7: traceability fails because the script scans all of `deploy/` and `.github/` for every use case (script lives under `.claude/`, not changed).
- T-148 partly (runbooks unreviewed, contacts blank); M3 exit not met.
- Before any merge: run `uv lock`; review the Terraform plan and the generated Argo CD Applications (all four ApplicationSets gained a `selector`, existing shared modules changed).
- Blocks a real deployment: no `.watermark` / `source_position` producer for DMS; no deployed way to request or approve a deletion.

## Fix round 1 (2026-12-29)
- Agent-reported: 24 of 27 findings fixed, 3 partly (2, 13, 25); Terraform, Helm, workflow, SQL and DMS fixes unproven.
- Rerun by the orchestrator: app 281 passed, 1 skipped; invoice 66; CI scripts 77; `check_devops.py --all-apps` 5/5.
- nft: agent reported 2 failures "locust not installed"; locust 2.48.0 is in `.venv`, so likely a `PATH` problem, to be confirmed by the re-review.
- Open questions: watermark derived from DMS file content instead of HLSA 6.1's C-01 marker; idle sources raise freshness alarms; DMS sources empty (engines and tables unknown); backfill `source_position` supply; DMS reload does not update existing keys; `429` on sign-in not in the OpenAPI spec; HLSA `extract/` prefix differs from the app.

## Re-review after round 1 (2026-12-29)
- FAIL: 23 of 27 fixed, 4 partly (2, 3, 13, 25); new N1 (High, DMS cannot reach S3), N2-N3 (Medium), N4-N8 (Low).
- Reviewer: nft 8 passed, 1 skipped with `.venv/Scripts` on `PATH`; scanners, Docker, Terraform, Helm not run.

## Fix round 2 (2026-12-29, last round)
- Agent-reported: N1, N3, N5, N7 and CSRF denial log fixed; 2, N2, N4, N6, 13 partly; 25 not fixed. N8 added to the API spec (checker 6/7: redirect-only routes have no 2xx).
- Final review running; anything still open goes to the user.

## Final review (2026-12-29)
- FAIL; both fix rounds used. High: R1 (deletion rewrite of a blocked file silently drops it), R2 (deletion can report success while data stays in raw).
- Medium: N2, 2. Low: N6, 13, 25, N7. Partial Must: NFR-09, FR-DQ-02, NFR-13.
- Do not run deletion on real data until R1 and R2 are fixed. Waiting for the user's decision.

## Extra fix round (2026-12-29, approved by the user beyond the two-round limit)
- User: "yes, fix the two deletion defects and review them". Scope: R1 and R2 only, then a focused review of them.
- Fix agent: R1 and R2 reported fixed on in-memory and local-folder stores (deletion now searches all raw objects; migration `0005`); PostgreSQL, S3, Parquet and volume unproven. Focused review running.
- Stale design (stage 2 and 3): HLSA DF-12/C-06 and the security architecture still describe deletion through the subject index.

## Focused R1/R2 review (2026-12-29)
- FAIL: R1 and R2 partly fixed; reported scenarios fixed, but new High D1 (upload during a deletion run can be lost or overwritten and purged, run reports success). Medium D2-D6, Low D7-D10. Report: `review/merchandising-assistant-review-r1-r2.md`.
- Do not run deletion on real data. No further round approved.

## Second extra fix round (2026-12-29, approved by the user)
- User: "fix those three deletion problems and review them". Scope: D1 (upload during a run), D2 (runbook discard advice), D5 (ID matching by digits). D3, D4, D6-D10 stay open.

## D1/D2/D5 review (2026-12-29)
- FAIL: D1 and D2 fixed (S3 by reading only); D5 partly. High N1 (email with other characters before it is blanked), N2 (phone-like ID prefixes), N3 (success while differently written IDs remain); Medium N4; Low N5-N8. Report: `review/merchandising-assistant-review-d1-d2-d5.md`.
- Reading only: the storage bucket policy would likely refuse rewrites, which send no KMS key header.
- Commits `c6d8c45` and `b7f632f` appeared on `main` during the run (not made by any pipeline agent) and match `origin/main`; `uv.lock` status and triggered workflows to be checked by the user.
