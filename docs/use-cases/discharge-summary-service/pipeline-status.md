# discharge-summary-service: pipeline status

## Problem statement
From the user (2026-12-29): "use .claude/skills/ai-sdlc-orchestrator skill for use case mentioned at docs/training/fde-session10/16. Case Study - Discharge Summary Service.png"

The case study, transcribed (source: page 16 of `docs/training/fde-session10/Engineering_Reliable_AI_Services.pdf`):

> Case study: discharge-summary service. Illustrative US hospital network: EHR integration, HIPAA, peak-hour load, 99.9% uptime target.
>
> Flow: Clinician app -> FastAPI (OAuth, per-clinician authz) -> 202 + job_id. Queue -> Worker (pinned model + prompt) -> Claude (retries, jitter, fallback) -> EHR write-back + idempotency key.
>
> pytest: mocked Claude; contract tests vs EHR API; vault secrets. OpenTelemetry traces; PHI-safe logs (IDs only); BAA in place.
>
> Outcomes (illustrative): 99.95% uptime; 38 s p95 job time; 0 duplicate write-backs; incident resolution 4 h -> 25 min.
>
> Lessons for an FDE: Queue anything a clinician shouldn't wait on. Every EHR write carries an idempotency key. Traces turn "it's slow" into a span name.

The image adds these explanations, which are not in the PDF:

> Requirement, practice, result: clinicians not left waiting (a queue and a 202 reply); a clean patient record (an idempotency key on each EHR write, so a retry never adds a second summary); HIPAA compliance (per-clinician access, IDs-only logs, a BAA); service at peak hours (retries with jitter and a fallback: a busy API causes a delay, not an outage); fast answers when it breaks (traces across every step).
>
> Illustrative example: Dr. Lee asks for a summary and gets "In progress". The worker calls Claude; the first try returns 529. It waits, tries again and succeeds. The EHR saves the summary, but its reply is lost. The worker sends it again with the same key. The EHR keeps one copy.

## Stages
| # | Stage | Status | Output |
|---|-------|--------|--------|
| 1 | requirements-doc-generator | done (v0.1 draft, not reviewed by a person) | `discharge-summary-service-requirements.md` |
| 2 | hlsa-generator | done (v0.1 draft; diagrams not viewed as pictures) | `hlsa/` |
| 3 | security-architecture-generator | done (v0.1 draft; needs a human security review) | `security/` |
| 1b | requirements v0.2 (security findings and decisions) | done (v0.2; UD-3 corrected, the rest is assumption A-33) | `discharge-summary-service-requirements.md` |
| 2b | HLSA v0.2 (HF-01..14 and decisions) | done (v0.2 draft; diagrams not viewed as pictures) | `hlsa/` |
| 3b | security v0.2 (SC-17, SC-30, SC-32, legal hold, plus any API findings) | done (v0.2 draft; needs a human security review) | `security/` |
| 4 | api-spec-generator | done (0.1.0 draft; app team has not agreed the contract) | `api/` |
| 1c | requirements v0.3.1 (HF-16..20, UD-6, UD-7) | done (draft) | `discharge-summary-service-requirements.md` |
| 2c | HLSA v0.3 (HF-15..18, HF-22) | done (draft; diagrams not viewed as pictures) | `hlsa/` |
| 4b | API 0.2.0 (CR-18..21, CR-27, HLSA v0.3) | done (0.2.0 draft; app team has not agreed the contract) | `api/` |
| 5 | implementation-plan-generator | done (draft; 107 tasks, M0-M7) | `plan/` |
| - | Design pause | approved by the user, 2026-12-29 | |
| 3c | security recheck of requirements v0.3, HLSA v0.3, API 0.2.0 and the plan | done (v0.3 draft; M0 may start once 5 plan tasks change) | `security/` |
| 5b | plan v0.2.3 (109 tasks; requirements v0.3.5, HLSA v0.4.4, API 0.3.2) | done (draft) | `plan/` |
| 2d | HLSA v0.4 (HF-23..25, HF-29) | done (v0.4.4 draft) | `hlsa/` |
| 1d | requirements v0.3.2 (FR-DRAFT-12, FR-DRAFT-13, FR-AUTH-08, FR-RES-09) | done (draft) | `discharge-summary-service-requirements.md` |
| 4c | API 0.3.2 (protected and missing records; requirements v0.3.4, HLSA v0.4.3) | done (draft; app team has not agreed the contract) | `api/` |
| 6 | ai-engg-implementor: M0 | partly done: built, checks rerun by the orchestrator; T-210 and T-234 written, not verified (no PostgreSQL); T-201 and T-203 open; stuck-job fix done and rechecked | `apps/`, `libs/`, `qe/` |
| 6 | ai-engg-implementor: M1 without T-212 | paused by the orchestrator on 2026-12-29 (usage limit), no batch reported complete; resume from batch M1-a and check any files already written | `apps/`, `qe/` |
| 7 | ai-reviewer | not started | |

## Decisions
User, 2026-12-29:
- Q-1 / A-1: a clinician must approve in this service before anything is written to the EHR (option a). Confirmed.
- Q-2 / A-4: the clinician app already exists, so this project delivers the API only, with no UI. Confirmed.
- SQ-01 / DQ-3 / CF-3: a filing that fails for good is settled by an authorised clinician (file again, filed by hand, or not needed). Reminder at 7 days, automatic close at 30 days unless on legal hold. Adds one API operation.
- SQ-02 / CF-2: during an EHR outage, access is blocked, including the approver's own approved text (fail closed). An exception may be raised again for the pilot.
- SQ-03: assume the clinician app can be changed to send version, content hash, encounter ID and a decision on every flag when approving. The app team has not confirmed this.
- Q-19, conflicting copies: a failed filing waits for a clinician, even past the 30-day close. Confirmed at the pause.
- Q-18 / A-34: operator replay of failed filings stays off in production. Confirmed at the pause.
- For the CMIO and privacy: may a clinician keep text from a record that became protected after approval? Default no (HLSA DQ-10, requirements Q-8).
- Q-19, EHR without reliable search: still open, to be answered when the real EHR is chosen.

All other assumptions and open questions in the requirements remain unconfirmed.

## Approvals
- 2026-12-29: the user approved the design and the plan, a security recheck, and then building M0 in `apps/`, `libs/`, `qe/` and the root build files.
- 2026-12-29: the user approved building M1 in `apps/`, `libs/` and `qe/` without `uv` and Docker, once the M0 fix is done. M1 can therefore end only as "partly done": exactly-once filing is shown for the logic, not for PostgreSQL.
- Not approved: tool installation, paid Claude calls, cloud commands, uploads to outside services, commits and pushes.

## Missing tools (checked 2026-12-29)
Not on PATH: `uv`, Docker, `helm`, `terraform`, `snyk`, `sonar-scanner`, `gh`, `kubectl`. Java 25 is present.

## Review rounds used
0 of 2

## Notes
- 2026-12-29 13:28: the user's other session ("Skills from FDE session10 PDF") changed 11 files under `.claude/skills/` and added `ai-developer/references/reliable-ai-services.md` during stage 2. Stage 3 onwards uses the updated skills.
- Rerun by the orchestrator: `check_security_doc.py` 8/8. Confirmed by reading: `deploy/terraform/modules/database/main.tf` logs statements over 1 s and sets no bind-value limit unless the caller passes `extra_parameters`.

## For the user at the design pause
- HF-16 / CF-9: if the EHR has no reliable search, keep failed filings open with alerts (current default), or close at 30 days and block new requests until a clinician confirms (security recommends).
- HF-18 / SC-47: operator replay of failed filings off in production (security recommends; used as the default, not accepted yet).
- Q-19 (added): conflicting copies in the EHR. The automatic close waits for a clinician (HLSA 6.4), which also departs from the 30-day close in UD-3. Used as an assumption (A-33); needs the user's confirmation.
- Correction: for an EHR without a reliable search, requirements v0.3 (Q-19) set no default. The stand-in EHR has a search, so the build is not blocked.
- Tools not on PATH (2026-12-29): uv, Docker, PostgreSQL client, helm, terraform, snyk, sonar-scanner, gh, kubectl. Java 25 is present.
- Security v0.2 has not reviewed requirements v0.3, HLSA v0.3 or API 0.2.0.
- Before any PHI: the hospital confirms that the privacy officer and the compliance reviewer are different people, or names another recipient for the privacy alerts (HLSA v0.4.1). The service cannot check this.
- For the next security update: SC-21, SC-24 and SC-30 do not yet mention the restore moves, their exemptions, or who may read the archive (HLSA v0.4.2). Also the missing-record rule, where only the code refuses and not the database (HLSA v0.4.3). The renamed API field `unlisted_changes` too.
- Q-20, for the EHR team before the pilot: is a protected record still returned, and is a reason given when a record is removed or replaced? Default A-37 (assumption): a used record that is no longer returned needs a new draft.
- Requirements v0.3.4 and HLSA v0.4.3 hold the missing-record rule (A-36, A-37, Q-20); API 0.3.1 and plan v0.2.2 match them.
- API-A9, to settle in the requirements before M2: a record the draft did not use goes missing without a reason. The API does not list it and only sets `unlisted_changes`, which can be acknowledged.
- M0 checks rerun by the orchestrator, 2026-12-29: service 1058 passed (99% coverage), stand-in EHR 2, common-api 24, common-logging 25, invoice 66, merchandising 467 passed and 1 skipped (pyarrow missing), itest 8 passed and 342 skipped (psycopg missing), e2e/nft/ab 2 each; lint, mypy, check_code 6/6, check_tests 6/6 (109 of 114 IDs waived), check_devops 5/5. No SQL has ever run. uv.lock is out of date.
- M0 defect: a job in "approved" is stuck if a used record becomes protected (requirements 7.1 against HLSA 6.2). Requirements v0.3.5, then code.
- Plan corrections still to make: T-207 against section 9 (who creates queued jobs), lease columns for T-224, `bootstrap.sql` run once by an administrator (T-284).
- To confirm: marking text as lost during a restore also deletes older text left in the backup.
- Requirements v0.3.5 done (moves out of "approved", A-38). HLSA v0.4.4 done. Plan v0.2.3 done. M0 code fix done and rechecked (service 1077 passed, itest 8 passed and 357 skipped). API 0.3.2 done. In progress: neutral wording in requirements v0.3.6 and HLSA v0.4.5.
- To decide before T-261: a replayed draft can never be approved if the protected-record note was set before the job failed. Refuse such a replay, or never set the note before a draft exists.
- To resume: M1 is approved (without `uv` and Docker). Check that requirements v0.3.6 and HLSA v0.4.5 (neutral wording) were finished, then continue M1. M2 is not approved.
