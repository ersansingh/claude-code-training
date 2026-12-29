# Pipeline, Quality and Lineage Guide

How to make data correct, fresh and traceable enough for an AI to use. A model given bad data answers confidently and wrongly, so these failures are rarely visible in the answer itself. Applies to every data tier: a single service processing files needs idempotency, a quality gate and provenance as much as a lakehouse does.

## Contents
1. Ingestion method per source
2. Idempotency, late data and backfills
3. Data contracts
4. Quality checks and gates
5. Lineage and AI-answer provenance
6. Preparing messy data for AI
7. Layer layout on object storage
8. Failure modes to design out

## 1. Ingestion method per source

Profile each table or feed first (size, change rate, whether rows are deleted or arrive late), then choose per table, not per system.

| Method | Freshness | Cost | Complexity | Captures deletes |
|---|---|---|---|---|
| Full batch (replace target) | Daily or slower | High at scale | Lowest | Yes, by replacement |
| Incremental (watermark, e.g. `updated_at` > last maximum, then merge) | Minutes to hours | Low | Low | No; needs reliable timestamps |
| Log-based CDC (database log, e.g. Debezium to Kafka) | Seconds | Medium (infrastructure) | Highest | Yes |

- Small or slow-changing: full batch. Otherwise incremental.
- Deletes matter on a large table: log-based CDC, or incremental plus a scheduled reconciliation.
- Query-based CDC misses deletes. Trigger-based CDC captures them but slows every source write.
- A new source needs an initial historical load and then incremental loads that apply the same transformation logic. Design both, and the handover point between them.
- For CDC, land raw events with operation and log sequence number, then derive current state as the latest event per key, dropping keys whose latest event is a delete.

## 2. Idempotency, late data and backfills

**Idempotent** means running a load twice gives the same result as running it once. Appending on retry duplicates data.

- Use MERGE on a business key (update only when the incoming row is newer), or replace a whole partition in one transaction. A MERGE that only inserts and updates does not remove deleted rows; handle deletes explicitly.
- For per-item processing (documents, messages), key results on a content hash or source ID so a redelivery overwrites instead of adding.
- Partition by **event date**, not load date, so late rows land where they belong. Set a lookback window from how late data really arrives (for example 7 days) and reprocess it. Streams use watermarks.
- A late dimension record uses an "unknown" member and is corrected afterwards.

**Backfills** are reruns of idempotent jobs: parameterised by date, one partition at a time, throttled or in a separate environment, reading from a replica rather than the primary. Reconcile counts and totals with the source, and tell consumers before and after.

## 3. Data contracts

An agreement between producer and consumers. Write one for every feed a critical consumer depends on.

```yaml
contract: erp.sales_order_line
version: 2.1.0
owner: <producing team>
schema:
  order_id: {type: string, required: true}
  quantity: {type: decimal, minimum: 0}
  status:   {type: string, enum: [OPEN, SHIPPED, CANCELLED]}
freshness_sla: 2h
changes: breaking = new major version, 30-day notice
```

It covers schema, meaning, allowed values, freshness SLA, owner and how changes are announced. Enforce it twice: in the producer's CI before a change merges, and again at ingestion. It turns a silent upstream rename (a column quietly loading as NULL) into a failed check.

## 4. Quality checks and gates

| Dimension | Example check | Catches |
|---|---|---|
| Completeness | required column is not null | Renamed or dropped columns |
| Validity | value is in the accepted set or format | Unmapped codes |
| Uniqueness | business key is unique | Duplicated loads |
| Consistency | every line has a header; sources do not contradict | Orphans |
| Freshness / timeliness | newest load is within the SLA | Stalled pipelines |
| Accuracy | row count or total within a band of the previous period | Partial or doubled days |

For AI data also check **bias** (are the groups and cases the AI will meet represented?) and **drift** (have input distributions moved since the evaluation set was built?).

Run checks at three points: at ingestion (schema, contract), after transformation (keys, relationships), and before publishing (counts, freshness). Decide the action for each check:

| On failure | Effect | Risk | Use for |
|---|---|---|---|
| Block | Nothing new is published | Stale data | Keys, schema, AI-facing tables |
| Quarantine | Good rows load; bad rows are held with a reason code | Partial picture | Row-level validity |
| Warn | Everything loads and an alert is sent | Bad data reaches users | Soft thresholds, trends |

Gate AI-facing data with block or quarantine, never warn alone. Stale but correct usually beats fresh but wrong: serve the last good data and show its as-of time. Give every quarantine an owner and a way to replay fixed rows.

## 5. Lineage and AI-answer provenance

Start from the question an auditor or user will ask ("where did this figure come from?") and work back to what each layer must record.

- **Lineage**: table level everywhere; column level for audit-sensitive figures. Capture automatically (OpenLineage-style events into the catalog).
- **Provenance**: log one record with every AI answer or output.

```json
{"answer_id": "...", "data_snapshot": ["table_or_index@version"], "rows_or_documents": "...",
 "pipeline_run": "...", "code_version": "...", "prompt_version": "...", "model": "..."}
```

The record can itself hold sensitive data, so give it access control and retention.

## 6. Preparing messy data for AI

Keep raw data immutable and apply these in order:

1. **Profile**: nulls, duplicates, formats.
2. **Standardise**: dates, currencies (record the rate and date used), units. Resolve ambiguous formats such as `03/11/26` from the source's locale, never by guessing.
3. **Resolve entities**: one identifier for the same customer, patient or supplier across spellings and ID schemes. State the matching rule, the threshold and who reviews uncertain matches.
4. **Extract**: text and fields from PDF, OCR, email.
5. **Redact**: PII and PHI before the AI-facing layer, so it never reaches prompts or logs. State how redaction is verified.
6. **Enrich**: source, owner, sensitivity tags.

A model can help classify and normalise, with output validation and sampled human review.

## 7. Layer layout on object storage

For the lakehouse tier (AWS example; the same idea applies elsewhere):

| Layer | Organise by | Formats |
|---|---|---|
| Bronze | source system, then ingestion date | As received (JSON, CSV, Avro, Parquet, binary) |
| Silver | business domain, then event date | Parquet in an open table format |
| Gold | subject area or mart, then event date | Parquet in an open table format |

Raw partitions use ingestion date because they record what arrived when; curated partitions use event date (section 2). Silver feeds embeddings from cleaned text and feature engineering; Gold feeds BI, features and curated retrieval content.

## 8. Failure modes to design out

| Mistake | Symptom | Design fix |
|---|---|---|
| Watermark misses hard deletes | Deleted records still reported | CDC or reconciliation |
| Append-only loads | Duplicates after a retry | MERGE or partition replace |
| Processing time used as event time | Late records in the wrong period | Event-date partitions and lookback |
| No owner for schema changes | Columns silently become NULL | Contract and CI checks |
| Backfill hits the primary | Source slows for users | Replica, throttling, time windows |
| Unredacted data reaches the AI | PII in prompts and logs | Redact before the curated layer |
| No lineage or provenance | Days to find a root cause | Capture both from the start |
