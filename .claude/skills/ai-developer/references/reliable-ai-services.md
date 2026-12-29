# Reliable AI Services (ai-developer)

How to build a Claude-backed service that stays fast, safe and debuggable under load. Read it when a task in scope calls a model, exposes an endpoint that does, or runs work in the background. Build only what the plan calls for; if one of these safeguards is missing from the plan, report it in the reply instead of adding new scope.

## Contents
1. Five questions per endpoint
2. Execution patterns
3. Layers and the request path
4. Calling Claude: timeouts, retries, fallback
5. Idempotency
6. Background jobs
7. Model, prompt and configuration
8. Tracing, metrics and logs
9. Unit tests
10. Symptoms and causes

---

## 1. Five questions per endpoint

| Question | If yes, build |
|----------|---------------|
| How long does the work take? | The matching pattern from section 2 |
| Does it write or trigger an action? | Idempotency key with a stored result (section 5) |
| Does it call an external service? | Timeout, bounded retries, fallback (section 4) |
| Do other apps depend on it? | Contract tests and a versioned path (`/v1`) |
| Is it going to production? | Traces, metrics, pinned model and prompt version (sections 7 and 8) |

## 2. Execution patterns

| Pattern | Use for | Watch out for |
|---------|---------|---------------|
| Synchronous | Short answers, under about 10 s | Total time includes retries, not one attempt |
| Streaming (SSE) | Long text a person reads live | An error can arrive after the 200; the SDK does not retry it. Send an error event and never treat a partial output as complete |
| Queue job | Minutes of work, or work that must survive a restart | 202 + job status; needs a DLQ and its own timeouts (section 6) |
| Message Batches API | Thousands of items, not urgent, 50% lower cost | Up to 24 h, then items expire; results come in any order, so match on `custom_id`. Not eligible for HIPAA or zero data retention |

FastAPI `BackgroundTasks` run in the API process and are lost on restart: use them only for light work after the response, never for a model call whose result matters.

## 3. Layers and the request path

Routers never call Claude. They call a service, which calls the LLM port; the adapter owns the SDK. `Depends()` injects the user, repositories and services, so tests can replace each one.

Order inside a request: authenticate → validate input (size, enum, length) → load the object **for this caller** → call Claude → validate the output → respond. Everything that can reject the request runs before money is spent.

```python
@router.post("/v1/claims/{claim_id}/summary", response_model=SummaryOut, operation_id="summarizeClaim")
async def summarize_claim(
    claim_id: str,
    body: SummaryIn,
    user: Annotated[User, Depends(current_user)],
    service: Annotated[SummaryService, Depends(get_summary_service)],
) -> SummaryOut:
    return await service.summarize(claim_id, body, user)  # NotFound if the claim is not the caller's
```

- Scope the query by caller (`get_for_user(claim_id, user)`) and return 404 for someone else's object, so responses don't reveal which IDs exist. If the API spec says 403, follow the spec.
- Allow only known CORS origins; never `*` with credentials.
- Validate model output against a strict schema and check `stop_reason` first: a refusal or a `max_tokens` cut-off is not a valid answer.

## 4. Calling Claude: timeouts, retries, fallback

The SDK already retries: 2 retries by default, for connection errors, timeouts, 408, 409, 429 and 5xx (including 529). It honours `retry-after` and `x-should-retry` and otherwise backs off exponentially. So:

- Set `timeout` and `max_retries` on the client from `Settings`. **Do not wrap the call in a second retry layer** (tenacity, a loop): attempts multiply, and so does spend.
- The default non-streaming timeout is 10 minutes, far too long for a request a person waits on.
- A timeout is per attempt. Worst case ≈ `timeout × (max_retries + 1)` + waits. Keep that below the caller's, load balancer's or job's own limit.
- Never retry 400, 401, 403, 404 or 413: fix the request or credential.
- A 429 for the monthly spend cap (`EnforcedSpendLimitReachedError`, where the installed SDK has it) keeps failing until access resumes. Alert; don't retry or requeue in a loop.
- Every other outbound call (database, HTTP, queue) also needs an explicit timeout. For hand-written retries use a cap and exponential backoff **with jitter**, or clients retry in step after an outage.
- When retries run out, degrade as the plan says (queue it, route to review, return 503 with `Retry-After`). Add a circuit breaker where many callers share a failing dependency. A fallback model must have passed the same evaluation.

A retry for a *content* failure (output fails the schema) is separate: it is a new, deliberate call with its own cap, counted in cost.

## 5. Idempotency

Any POST that creates something, triggers an action or spends real money takes an `Idempotency-Key`:

1. Store `(caller, operation, key)` under a **unique constraint**, with a hash of the request body, before doing the work. A "check, then insert" lets two simultaneous clicks through.
2. Same key, same body: return the stored result (or the same job).
3. Same key, different body: 422. First request still running on a synchronous endpoint: 409. Use the spec's codes if they differ.
4. Give keys a documented lifetime longer than any client retry window.

Pass a key derived from the job or request to downstream writes too (case system, EHR, payment). If the downstream has no idempotency support, look up by your own reference before creating.

## 6. Background jobs

```python
@router.post("/v1/claims/{claim_id}/analysis", status_code=202, operation_id="submitAnalysis")
async def submit_analysis(claim_id: str, user: CurrentUser, jobs: Jobs,
                          idempotency_key: Annotated[str, Header(max_length=255)]) -> JobAccepted:
    job = await jobs.submit(claim_id=claim_id, user=user, key=idempotency_key)
    return JobAccepted(job_id=job.id, status_url=f"/v1/jobs/{job.id}")
```

- States: `queued → running → succeeded | failed`. A job that exhausts its attempts is `failed` for the client **and** in the dead-letter queue for operators.
- `submit` checks access to the claim, and the job-status route checks that the job belongs to the caller.
- Creating the job row and publishing the message are two writes. If the process dies between them, a repeat submit finds the job and never queues it. Use an outbox, or a sweeper that republishes old `queued` jobs.
- Queues deliver at least once: the worker must be safe to run twice. Check the job state first and make every side effect idempotent.
- Set a job time limit, and a visibility timeout longer than it, or a second worker picks up the running job.
- Queue redelivery multiplies SDK retries. Budget both together and send non-retryable errors straight to `failed`.
- Limit worker concurrency to stay inside the Claude rate limit; at peak the queue absorbs the burst.
- Messages carry IDs, not documents or personal data.

## 7. Model, prompt and configuration

- `model_id` is a setting without a hidden default in code. Every current Claude ID is a pinned snapshot, **including dateless ones** such as `claude-opus-5-6`. Only the short names of Claude 4.5 models (for example `claude-haiku-4-5`) are moving aliases: use their dated ID in production.
- Changing a model or prompt is a release: run the evaluation first.
- Prompts are versioned files. Record `model_id` and `prompt_version` with every result and log event, so "answers got worse overnight" can be answered.
- Secrets are `SecretStr` in `Settings`, injected at runtime. Call `get_secret_value()` only where the client is built.

## 8. Tracing, metrics and logs

- One `request_id` per request, in the response, the problem body and every log line, and passed into the job message. Log Claude's request ID too (`message._request_id`, `error.request_id`).
- Spans for each step that can be slow: auth, each database call, each Claude call, queue wait, each downstream write. The Anthropic SDK emits its own OpenTelemetry spans when a tracer provider is registered; check they appear before adding duplicates.
- Record per call: duration, attempts, input and output tokens, cost, model, prompt version, outcome.
- Log IDs, counts and codes; never prompts, documents, model output or personal data. `ANTHROPIC_LOG=debug` writes request bodies to the logs, so never set it in a shared environment.
- `/health` must not call Claude: a provider outage would restart healthy pods.

## 9. Unit tests

- Replace the LLM port with a fake (`app.dependency_overrides[...]`, cleared after the test). No unit test reaches the real API: that is the usual cause of flaky, expensive CI.
- Assert structure (schema, required fields, allowed values), never exact model wording.
- Cover at least: another user's object gives 404 and makes no model call; invalid input makes no model call; the same key twice creates one record; the same key with a different body is rejected; a worker run twice has one side effect; malformed or truncated output is handled; no secret or prompt appears in logs.

## 10. Symptoms and causes

| Symptom | Likely cause | Fix |
|---------|--------------|-----|
| Hung workers, exhausted pools | Missing timeout | Timeout on every outbound call |
| The same 400 repeated, wasted spend | Retrying non-retryable errors | Retry only what section 4 lists |
| Load spikes after an outage | No jitter, or stacked retries | Jitter; one retry layer |
| Duplicate cases or payments | No idempotency on writes | Key with stored result |
| Answers changed, no deploy | Moving alias or unversioned prompt | Compare logged model ID and prompt version |
| p95 latency doubled | Retries, more tokens, queue depth, slow dependency | Compare trace waterfalls, then profile (`py-spy`) only if the time is in our code |
| Flaky, costly CI | Unit tests call the real API | Fake the client |
| Keys or personal data in logs | Debug logging, logged prompts | Allow-listed fields; rotate the key |

Sources: course module "Engineering Reliable AI Services" (`docs/training/fde-session10/`), checked against the Claude API docs (errors, Python SDK, model IDs, batch processing) in December 2026. Recheck SDK defaults when upgrading it.
