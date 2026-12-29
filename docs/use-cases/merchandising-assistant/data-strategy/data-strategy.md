# Data Strategy & Architecture - Merchandising Assistant

| Field | Value |
|---|---|
| Use case | `docs/use-cases/merchandising-assistant/` |
| Inputs read | `docs/use-cases/merchandising-assistant/merchandising-assistant-requirements.md` (v0.1). No algorithm recommendation or HLSA exists yet |
| Status | **Indicative - confirm assumptions before design sign-off** |
| Data tier | Analytical (layered, many sources), in a lightweight form without an open table format |
| Primary platform decision | AWS: DMS and supplier uploads to S3 (raw), Python pipeline on EKS, Amazon RDS for PostgreSQL as the gated, history-preserving curated store |
| AI data readiness | **Not ready** for a pilot on real data. Building and testing on synthetic stand-ins can start |
| Date | 2026-12-28 |

## 0. Data Readiness

| Parameter | Priority | Value | Status | Source / confidence |
|---|---|---|---|---|
| Target cloud(s) | P0 | AWS; Terraform, EKS, Argo CD, S3, RDS | GIVEN | User decision, 2026-12-28; repository delivery setup |
| Region | P0 | One US region, `us-east-1` | ASSUMED | US retailer. Medium |
| Model access | P0 | Claude through the Anthropic API, redacted data only | GIVEN | User decision (answers Q-4) |
| Existing data platform | P0 | None reused | ASSUMED | Q-2 covers the platform too and only the cloud is answered. Low |
| Sources and modalities | P0 | POS (relational, dozens of stores), ERP (relational), supplier files | GIVEN | INT-01..03 |
| POS / ERP engines and topology | P0 | Database engines with log-based CDC that AWS DMS supports; reachable from one VPC | ASSUMED | R-1. Low |
| Volume and growth | P0 | Sizing basis: 60 stores, 180,000 sale lines per day, returns about 8%, 100 suppliers with one file of at most 50 MB per day; 3× growth | ASSUMED (3× is GIVEN, NFR-05) | Low. No volumes are stated |
| Freshness / latency | P0 | POS/ERP ≤ 15 min p95; supplier ≤ 1 h; answer p95 ≤ 10 s at 50 users | GIVEN | NFR-01, NFR-02, NFR-04 |
| History | P0 | 2 years initial load; 3 years retention | GIVEN | §7.2, §7.1 (A-16, A-18) |
| Regulation and residency | P0 | US state privacy law including CCPA; no residency rule stated | GIVEN / DERIVED | NFR-09, A-15 |
| Sensitive data classes | P0 | Names, emails, phone numbers, card numbers in POS; confidential stock and supplier data | GIVEN | FR-PRIV-01 acceptance, §7.1 |
| AI workload type | P1 | GenAI question answering over structured data with tool calls. No training, no document corpus | DERIVED | §3, FR-ASK-01 |
| RPO / RTO | P1 | RPO ≤ 1 h, RTO ≤ 4 h | GIVEN | NFR-06 |
| Team skills | P1 | Python, SQL, Terraform, Kubernetes | DERIVED | Repository conventions. Medium |
| Budget | P1 | Not set; favour low fixed cost | ASSUMED | Q-6, A-17 |
| BI tool / sharing | P2 | Existing dashboards unchanged; no sharing | GIVEN | §3.2 |
| IaC / CI/CD | P2 | Terraform, GitHub Actions, Argo CD | GIVEN | `CLAUDE.md` |

**What changes if the assumptions are wrong**

| Assumption | If wrong | Change |
|---|---|---|
| Volume | Above about 1 TB or 2 billion curated rows | Move curated history to S3 + Iceberg with Athena or Redshift (ADR-D01 trigger) |
| CDC available | A source cannot provide it | Incremental extract by watermark plus daily key reconciliation for that source (R-1) |
| No existing platform | Retailer already runs Redshift, Snowflake or Databricks | Re-score section 3; contracts, gates and provenance carry over |
| File shape | Suppliers send Excel, XML or EDI | Add a converter per format in front of the same contract check |

## 1. Executive Summary

- **Pattern:** a small layered pipeline. Raw objects stay unmodified in S3; staged, quarantine, curated, lineage and provenance live in PostgreSQL. A dataset is published in one database transaction, only after its gate passes.
- **No open table format, vector index, feature store or graph.** The data is structured, the volume is modest, and nothing is trained.
- **AI data layer:** a governed metric catalogue. Claude selects a metric, dimensions and filters; application code builds and runs the SQL; figures in the answer are filled in from query results.
- **Governance anchor:** versioned data contracts in Git, column-level lineage generated from the transformation registry, one provenance record written before any answer is returned.
- **First milestone:** synthetic stand-ins plus the CDC path to a gated daily net sales figure with lineage.
- **Rejected:** S3 + Iceberg + Athena (cannot be run faithfully on a developer machine or in CI, and not needed at this volume); Redshift, Snowflake or Databricks (fixed cost and a platform the case does not require); free-form text-to-SQL (unverifiable figures and a wider injection surface).
- **Top risks:** no real source data or CDC capability has been seen; no business-verified evaluation questions exist; raw data holds personal data that must be both unmodified (FR-ING-02) and deletable (NFR-09).
- **Confirm:** the assumptions above, the net sales definition (DQ-D1) and the deletion-versus-raw-retention rule (DQ-D3).

## 2. Data Landscape

### 2.1 Source inventory

Volumes are sizing assumptions, not measurements.

| ID | Source | Modality | Volume / growth | Change pattern | Freshness need | Owner | Sensitivity | Residency |
|---|---|---|---|---|---|---|---|---|
| DS-01 | POS sales and returns (INT-01) | Relational | 180k sale lines, 15k returns per day; 3× | CDC: insert, update, delete; returns late by days | 15 min p95 | POS system owner | Personal data, card data, confidential | US |
| DS-02 | ERP stock and orders (INT-02) | Relational | About 200k changes per day; 3× | CDC, mutable | 15 min p95 | ERP system owner | Confidential | US |
| DS-03 | ERP master data: product (with category), store, supplier (INT-02) | Relational | Under 100k rows | CDC, slowly changing | 15 min p95 | ERP system owner | Confidential; supplier contacts are personal data | US |
| DS-04 | Supplier files (INT-03): cost, availability, lead time | CSV | 100 files per day, ≤ 50 MB each | Snapshot or delta, declared per contract | 1 h | Each supplier; data steward internally | Confidential, untrusted content, may hold contacts | US |
| DS-05 | Identity and roles (INT-05) | Token claims | About 50 users | Per request | Per request | IT | Personal data of staff | US |
| DS-06 | Steward and user input: corrections, match decisions, feedback | Application records | Low | Append | Immediate | Data steward | Confidential | US |

### 2.2 Data products

| ID | Data product | Layer | Owner | Consumers | Contract (schema, SLA, quality thresholds) |
|---|---|---|---|---|---|
| DP-01 | Sales and returns (transaction level and daily store-product aggregate) | Curated | Data steward | Metric query, auditor | Key `(source_system, sale_id, line_no)` or `(source_system, return_id)`; 15 min p95; 0 failed blocking checks |
| DP-02 | Stock and orders | Curated | Data steward | Metric query | Key `(store_id, product_id, as_of)` / order line; 15 min p95; quantity ≥ 0 unless the contract allows negative stock |
| DP-03 | Unified product, store, supplier with source crosswalk | Curated | Data steward | All datasets | One identifier per entity; merges only above threshold or by steward decision |
| DP-04 | Supplier offers | Curated | Data steward | Metric query | Per-supplier contract version; 1 h; required columns present |
| DP-05 | Metric catalogue (definitions, allowed dimensions, lineage mapping) | Git, loaded at runtime | Head of Merchandising (meaning), data engineering (code) | Assistant, auditor | Versioned; every metric has a definition, unit and lineage mapping |
| DP-06 | Answer and provenance log | Audit | Internal audit | Auditor, evaluation | Exactly one complete record per delivered answer |
| DP-07 | Evaluation, injection and redaction test sets | Git (synthetic) | Head of Merchandising, security | Release gate | ≥ 200 questions; ≥ 95%; 0 successful injections |

### 2.3 Classification and handling

| Class | Where it appears | Handling rule |
|---|---|---|
| Card numbers (PAN) | POS raw records, stray free text | Never promoted past raw. Ask POS owners to truncate or exclude at source (keeps PCI DSS scope out, DQ-D4) |
| Customer name, email, phone, customer ID | POS raw records | Column allow-list: only contracted non-personal columns are parsed into staged and curated |
| Free text (notes, return comments) | POS, ERP, supplier files | Not promoted unless a contract names it and it passes the detectors |
| Supplier contact names and emails | Supplier files, ERP supplier master | Dropped; company name kept |
| Staff identity | Provenance, audit | Store the identity provider's subject ID, not name or email |
| Confidential business data | Curated, supplier data, provenance | Encrypted with customer-managed KMS keys; role-based access |
| User-typed personal data | Questions and feedback comments | Detected and masked before storage and before the model call |

### 2.4 AI data flows

| ID | Stage | Source | Format | Volume / latency | Quality bar | Sensitivity | Store / retention | On missing, late or bad data | Requirements |
|---|---|---|---|---|---|---|---|---|---|
| DF-01 | Context | DS-01..03 CDC | Parquet change files | Micro-batch every 5 min; ≤ 15 min p95 | Contract, key and validity checks | Personal data in raw only | Raw S3 3 y; curated 3 y | Serve last published version with as-of time | FR-ING-01..03, FR-DQ-01..04, FR-PRIV-01, NFR-01 |
| DF-02 | Context | DS-04 files | CSV (UTF-8, header) | Event driven; ≤ 1 h | Supplier contract version | Confidential, untrusted | Raw S3 3 y; curated 3 y | Hold file, alert, keep last good | FR-ING-02, FR-ING-03, FR-DQ-05, FR-DQ-06, NFR-02, NFR-08 |
| DF-03 | Context | Failed gate | Run record | Alert ≤ 5 min | n/a | Confidential | Ops 1 y | Block, alert, replay in order | FR-DQ-02, FR-DQ-04, FR-DQ-06, NFR-13 |
| DF-04 | Feedback | Steward correction | Record overlay | On demand | Same checks as the original | Redacted | Quarantine 90 d; correction kept with curated | Stays quarantined | FR-DQ-03, FR-DQ-07 |
| DF-05 | Context | Late records | As DF-01 | Within 7 days automatic | Event date preserved | As DF-01 | Review queue until decided | Over 7 days: hold | FR-ING-04, FR-ING-05 |
| DF-06 | Context | Initial load and backfill | Parquet extract plus control totals | 2 years once; ranges on request | Counts and totals equal source | As DF-01 | As DF-01 | Range not published; difference reported | FR-ING-06, §7.2 |
| DF-07 | Inference input | User question | Text ≤ 1,000 characters | p95 ≤ 10 s end to end | Authenticated, PII-masked | Confidential | Provenance ≥ 13 months | Reject or say data is unavailable | FR-ASK-01..04, FR-PRIV-01, NFR-04 |
| DF-07 | Inference output | Claude plus query results | Structured output | As above | Every figure comes from a query result | Confidential | Provenance ≥ 13 months | No provenance, no answer | FR-ASK-02, FR-ASK-03, FR-LIN-01 |
| DF-08 | Feedback and monitoring | Auditor lookup | Answer ID | ≤ 10 min (target: seconds) | Complete lineage | Confidential | Read only | "No record exists" | FR-LIN-02, FR-LIN-03, NFR-10 |
| DF-09 | Context | Entity matching | Names and source IDs | Per publish | Threshold | Company data only | Crosswalk kept while active | Keep entities separate and queue | FR-PRIV-03, FR-PRIV-04 |
| DF-10 | Evaluation | Golden, injection and redaction sets | YAML in Git | Before each release | ≥ 95%, 0 injections | Synthetic only | Versioned with code | Release blocked | NFR-03, NFR-08 |
| DF-11 | Feedback and monitoring | "Wrong answer" marks | Answer ID plus comment | Low | Comment PII-masked | Confidential | With provenance | Feature can be switched off | FR-ASK-05 |
| DF-12 | Feedback and monitoring | Deletion request | Subject identifiers | ≤ 45 days | Verified by search | Personal data | Request log 24 months | Escalate before day 45 | NFR-09 |
| DF-13 | Build | Metric catalogue, prompts, few-shot examples | Versioned files | Per release | Passes DF-10 | No real data | Git | Release blocked | FR-ASK-01, FR-ASK-03 |

**Build (training / fine-tuning):** not applicable; no model is trained (§3.2). DF-13 covers the only build-time data.

### 2.5 AI data readiness

**Verdict: Not ready** for a pilot on real data. No source has been profiled, no contract exists and no verified question set exists. Implementation can proceed on synthetic stand-ins, which proves behaviour but not data quality.

| Question | Finding | Gap action | Owner | Blocks |
|---|---|---|---|---|
| Exists | Sources are named; history of 2 years is assumed (A-18) | Confirm history depth per source | Data engineering | Pilot initial load |
| Accessible | CDC capability unknown (R-1); supplier delivery route unknown (Q-3) | Assess each source; agree file route | POS/ERP owners, data engineering | Pilot |
| Labelled | No evaluation questions or verified answers | Collect ≥ 200 questions with verified answers (A-6) | Head of Merchandising | Release (NFR-03) |
| Quality | Unmeasured: lateness, duplicates, name variants, nulls | Profile 4 weeks of each feed; tune band, lookback and match thresholds | Data steward | Pilot thresholds |
| Legal use | Redacted data may go to the Anthropic API (user decision); POS personal data not inventoried (Q-5) | Personal data inventory; confirm API retention terms and contract | Privacy, security | Pilot |
| Representative | Synthetic data reflects only scenarios we thought of | Build the evaluation set from pilot stores and suppliers, including late returns, renames and unanswerable questions | Data steward | Release |
| Leakage | Few-shot examples could copy evaluation questions; no cross-user data besides feedback and history | Keep sets in separate files with a CI overlap test; users see only their own history; auditors see all | Data engineering | Release |

## 3. Platform Pattern Decision

The signals are the Analytical tier: many sources, cross-source questions, layered and historical data (G-1..G-3, §10). The forcing requirements are FR-ING-02, FR-DQ-02, FR-DQ-04 and FR-LIN-02. Volume does not force a lakehouse engine or open table format, so the layers are built on S3 (raw) and PostgreSQL (everything else). This deliberately departs from the usual Analytical-tier design.

**Move up** to S3 + Iceberg with Athena or Redshift when any of these holds: curated data above 1 TB or 2 billion rows; publish duration p95 above 5 minutes; metric query p95 above 3 seconds after indexing and aggregation; a second consumer needs large analytical scans.

### 3.1 Options considered

- **A. S3 raw + RDS PostgreSQL** with a Python pipeline on EKS.
- **B. S3 + Iceberg + Glue + Lake Formation + Athena.**
- **C. S3 + Redshift Serverless.**
- **D. Databricks or Snowflake on AWS.**

### 3.2 Weighted decision matrix

Scores 1 (poor) to 5 (strong); judgement, not benchmarks.

| Criterion | Weight | A | B | C | D |
|---|---|---|---|---|---|
| Fit to requirements (atomic publish, history, lineage) | 25% | 4 | 4 | 4 | 4 |
| Buildable and testable locally and in CI | 20% | 5 | 2 | 2 | 1 |
| Operating effort | 15% | 4 | 4 | 4 | 3 |
| Cost model at this volume | 15% | 5 | 4 | 2 | 2 |
| Team and repository fit | 10% | 5 | 3 | 3 | 2 |
| Scale headroom | 10% | 3 | 5 | 5 | 5 |
| Open-format portability | 5% | 3 | 5 | 2 | 3 |
| **Weighted total** | 100% | **4.30** | **3.65** | **3.20** | **2.80** |

### 3.3 Decision and ownership boundary

Option A. It costs some scale headroom, and lineage is generated by our code rather than bought.

| Component | Ownership | Operated by |
|---|---|---|
| S3, RDS for PostgreSQL, DMS, SQS, SNS, CloudWatch, KMS, Secrets Manager, CloudTrail | Cloud-native | AWS service, configured by data engineering |
| EKS, Argo CD | Cloud-native / open source | Platform team |
| Pipeline workers, gate, entity resolution, metric query, lineage, provenance | Own code | Data engineering |
| Claude | Third party (Anthropic API) | Anthropic |
| Single sign-on | Third party / existing | IT |

## 4. Target Data Architecture

The drawio MCP server failed to connect, so the diagrams are Mermaid and no `data-architecture.drawio` was written. Blue is AWS, green is our code, orange is third party, grey is a source.

```mermaid
flowchart LR
  subgraph SRC[Sources]
    POS[POS databases]:::src
    ERP[ERP database]:::src
    SUP[Supplier files]:::src
  end
  subgraph ING[Ingestion]
    DMS[DC-01 AWS DMS CDC]:::aws
    INT[DC-03 Supplier intake]:::aws
  end
  RAW[(DC-02 S3 raw, unmodified)]:::aws
  subgraph PIPE[Pipeline on EKS]
    VAL[DC-04 Contract validator]:::own
    RED[DC-05 Allow-list and redaction]:::own
    GATE[DC-06 Gate and publisher]:::own
    ER[DC-08 Entity resolution]:::own
    REV[DC-07 Quarantine and review]:::own
  end
  subgraph PG[RDS for PostgreSQL]
    STG[(staged and quarantine)]:::aws
    CUR[(DC-09 curated, versioned)]:::aws
    LIN[(DC-10 lineage and provenance)]:::aws
  end
  subgraph AI[Assistant]
    MQ[DC-11 Metric query]:::own
    GR[DC-12 Grounding and provenance writer]:::own
    CL[Claude API]:::third
  end
  USR[Merchandiser, steward, auditor]:::src

  POS --> DMS --> RAW
  ERP --> DMS
  SUP --> INT --> RAW
  RAW --> VAL --> RED --> STG --> GATE --> CUR
  ER --> CUR
  STG --> REV --> STG
  GATE --> LIN
  USR --> GR
  GR <--> CL
  GR --> MQ --> CUR
  GR --> LIN
  GR --> USR

  classDef aws fill:#dbeafe,stroke:#1d4ed8,color:#111
  classDef own fill:#dcfce7,stroke:#15803d,color:#111
  classDef third fill:#ffedd5,stroke:#c2410c,color:#111
  classDef src fill:#e5e7eb,stroke:#4b5563,color:#111
```

Governance and platform foundation under all of it: IAM and EKS Pod Identity, KMS, Secrets Manager, VPC endpoints, egress firewall, CloudTrail, CloudWatch and SNS.

**Publication rule** (the core of G-2):

```mermaid
flowchart TD
  A[New raw object] --> B{Schema, contract, key checks}
  B -- fail --> C[Block dataset, keep last published version, alert]
  B -- pass --> D{Row validity}
  D -- bad rows --> E[Quarantine with reason code]
  D -- good rows --> F{Redaction check on candidate}
  F -- fail --> C
  F -- pass --> G{Volume within band}
  G -- no --> H[Alert steward before publication]
  G -- yes --> I[One transaction: merge, aggregates, lineage, publish ID]
  H --> I
```

### 4.1 Cross-cloud service map

| Capability | Chosen service | AWS equivalent | Azure equivalent | GCP equivalent | Equivalence level | Note |
|---|---|---|---|---|---|---|
| CDC | AWS DMS | DMS | Data Factory CDC / Fabric Mirroring | Datastream | Partial | Source support differs |
| Raw object store | S3 | S3 | ADLS Gen2 | Cloud Storage | Strong conceptual match | |
| Relational curated store | RDS PostgreSQL 17 | RDS / Aurora | Azure Database for PostgreSQL | Cloud SQL | Strong conceptual match | |
| Event queue | SQS | SQS | Service Bus | Pub/Sub | Partial | |
| Alerts | CloudWatch + SNS | same | Azure Monitor | Cloud Monitoring | Strong conceptual match | |
| Compute | EKS | EKS | AKS | GKE | Strong conceptual match | |
| Lineage format | OpenLineage-shaped records | same | same | same | Open format | Stored in PostgreSQL |

## 5. Ingestion and Integration

| Source | Method | Service | Landing | Frequency | Merge key and lookback | Contract (owner, version, freshness SLA) | Entry quality checks |
|---|---|---|---|---|---|---|---|
| DS-01 POS | Full load, then log-based CDC | DMS to S3, Parquet, operation and commit time on every row | `raw/pos/<table>/ingest_date=/` | Files at most every 60 s; pipeline every 5 min | Business key with source position; 7-day lookback | POS owner, v1, 15 min | Schema, types, required columns, row count |
| DS-02 ERP stock, orders | Full load, then CDC | Same | `raw/erp/<table>/...` | Same | Business key with source position | ERP owner, v1, 15 min | Same |
| DS-03 ERP master | Full load, then CDC | Same | `raw/erp/<table>/...` | Same | Source ID; no lookback | ERP owner, v1, 15 min | Same, plus uniqueness |
| DS-04 Supplier | File upload | S3 upload, event to SQS | `raw/supplier/<supplier_id>/ingest_date=/<sha256>.csv` | On arrival | `(supplier_id, contract key)` | Supplier and steward, per supplier, 1 h | Size, encoding, header, contract columns, content hash |

**Capture details.** DMS writes CSV by default, so set Parquet explicitly, set `IncludeOpForFullLoad` and `TimestampColumnName`, set `CdcMaxBatchInterval` to 60 seconds, and add the source stream position as a column through a table-mapping transformation. Verify the position expression for each source engine before build. Production needs source log retention longer than the longest tolerated outage (proposed: 72 hours).

**Watermark.** Each CDC feed keeps a "caught up to" time: the source commit time up to which all changes have landed. It moves even when nothing changes, so a quiet store does not look stale. A dataset's as-of time is the lowest watermark among its sources at publish; lagging stores are listed. The stand-ins write a marker file each minute; in production derive it from DMS latency metrics or a source heartbeat table (verify with source owners).

**NFR-01 budget (15 min):** capture and landing ≤ 2 min, wait for micro-batch ≤ 5 min, validate, gate and publish ≤ 5 min, margin 3 min.

**Idempotency.**

- A raw object is registered once by key and SHA-256. A redelivered supplier file with the same hash is recorded and skipped.
- Change events are deduplicated on `(source_system, table, business key, source position)`. A row is applied only if its position is newer.
- A delete closes the current curated version. It is never ignored.
- Publication is one transaction with one writer per dataset (advisory lock). A failed run leaves nothing published, so a rerun gives exactly the same result (FR-ING-03).

**Late data (FR-ING-04, FR-ING-05).** Lateness is the arrival date in the store's local time minus the event date. Days 0 to 7 apply automatically to the event date's period; day 8 or later goes to the review queue. The rule applies to the **first arrival** of a sale or return. Updates and deletes of an already published record apply at once, so a deleted order stops counting (FR-ING-01). After a long outage, a steward can release held records in bulk. The window is configuration (NFR-14).

**Initial load and backfill (FR-ING-06).** Extract one business date at a time from a replica or in an off-peak window, with a manifest of row counts and amount totals. Load into a candidate set, compare with the manifest, and replace that date range in one transaction only if both match. Rows missing from the source extract are closed. The lookback rule does not apply to backfills. CDC starts from a position taken before the full load, and position-based merge removes the overlap. A nightly reconciliation compares the last 8 days with source totals.

**Orchestration and contracts.** A long-running worker plus Kubernetes CronJobs, with run state in PostgreSQL; no Airflow or Step Functions at this size. Contracts are YAML files in Git (schema, meaning, allowed values, keys, `personal_data` flags, `load_mode` snapshot or delta, freshness SLA, owner, change notice). They are loaded at runtime from versioned configuration, so a contract change needs no code release. Producers who can run CI get the validator to check changes before release. No schema registry service.

**Supplier delivery route** is open (Q-3). The design takes an S3 object; SFTP through AWS Transfer Family can be put in front without changing the pipeline.

**Local stand-ins (needed because no real system exists).**

| Stand-in | Behaviour | Replaces |
|---|---|---|
| POS and ERP simulator | Seeded synthetic data in PostgreSQL; writes the same Parquet layout as DMS (operation, commit time, position, columns) and watermark markers; can delete, delay, duplicate, rename columns, go offline and resume, and produce control totals | DS-01..03 and DMS |
| Supplier file generator | Valid, renamed-column, missing-column, redelivered, injection and personal-data files | DS-04 |
| Identity stub | Test OIDC tokens with role claims | DS-05 |
| Object store and queue | LocalStack S3 and SQS | S3, SQS |
| Claude stub | Recorded responses; live calls only with approval | Claude API |

The simulator proves pipeline behaviour, not DMS behaviour. A DMS proof against each real source engine is a pilot entry criterion.

## 6. Storage, Lakehouse Layers and Formats

### 6.1 Medallion layers

| Layer | Location | Table format | Retention | Owner | Quality gate to enter | Readers |
|---|---|---|---|---|---|---|
| Bronze (landing) | S3, versioned, KMS | As received (Parquet, CSV) | 3 years | Data engineering | None; registered with hash | Pipeline, data engineer, steward (FR-PRIV-02) |
| Silver (staged, quarantine) | PostgreSQL schemas `staged`, `quarantine` | Relational | Staged 30 days; quarantine 90 days | Data engineering / steward | Contract and schema; allow-list removes personal data on parse | Pipeline, steward |
| Gold (curated) | PostgreSQL schema `curated` | Relational, partitioned by event month | 3 years | Data steward | Blocking gate | Assistant (read-only role), auditor |

Master data is kept while active (§7.1).

Supporting schemas: `ops` (runs, datasets, publications, watermarks, gate results; 1 year), `lineage` (kept as long as curated), `audit` (answers, provenance, feedback, access denials; 13 months, configurable).

**History-preserving curated rows.** Every curated row carries `valid_from_publish`, `valid_to_publish`, `raw_object_id` and `raw_row_no`. An update or delete closes the old version and adds a new one. Any past publish ID can be queried again, which is what makes an answer reproducible. Daily aggregates are versioned the same way and recomputed for affected dates inside the publish transaction.

**Size estimate (assumed volumes):** about 200 million sale lines over 3 years, roughly 80 GB with indexes; about 250 GB at 3× for sales, plus stock history of the same order. This fits one PostgreSQL instance; load-test at 3× before relying on it (NFR-05). The initial load of about 130 million lines needs a rehearsal to size its duration.

### 6.2 Table format, file format and catalog decision

- **Table format:** none. PostgreSQL gives transactions and atomic publication. Iceberg is the choice when the move-up trigger is met.
- **File format:** Parquet for CDC and extracts (typed, self-describing, so renames are detected); supplier files stay byte-for-byte as received (FR-ING-02).
- **Catalog:** contracts, dataset registry and metric catalogue in Git, mirrored to `ops`. Glue Data Catalog is rejected because no AWS query engine reads the data.

## 7. Processing, Compute and Consumption

- **Engine:** Python 3.12 workers on EKS running versioned SQL; bulk loads use `COPY`; merges use `MERGE` or partition replace. Spark and Glue are rejected: the peak is a few thousand rows per 5-minute batch. dbt is rejected for now because column lineage and the gate would still need custom code.
- **Single definition:** each published column is produced by one entry in the transformation registry, which also yields its lineage.
- **Week and calendar:** a calendar table as configuration; default ISO 8601 weeks until DQ-D2 is answered.
- **Consumption:** the assistant, steward and auditor views only. No BI layer, export or sharing.

## 8. AI Data Layer

### 8.1 Training data and versioning
Not applicable: no model is trained. Prompts, examples, metric catalogue and evaluation sets are versioned in Git, and each release records their versions with the model ID and evaluation result.

### 8.2 Feature store
Not applicable: no predictive model.

### 8.3 Vector retrieval
Not applicable: questions are answered from structured data with exact filters and sums. A vector index would add approximation where figures must be exact. Revisit if documents such as supplier agreements come into scope.

**Instead, a governed metric catalogue (ADR-D02).**

| Item | Design |
|---|---|
| Metrics (proposed, confirm with Q-1) | gross sales, refunds, net sales, units sold, units returned, return rate, stock on hand, open order quantity, supplier unit cost, available quantity, lead time, period-over-period change |
| Dimensions and filters | store, product, category, supplier, day, week, date range; bounded row limit |
| Model role | Chooses metric, dimensions and filters as a typed tool call; asks or declines when nothing fits |
| Execution | Parameterised SQL built by code, run with a read-only role on `curated` views, in one repeatable-read transaction so all figures come from one snapshot |
| Grounding | The model returns text with references to result cells; code inserts the values and rejects any other figure (FR-ASK-03, BR-06) |
| Coverage answers | Tools report which stores, dates and datasets exist, so "no data for that store" is factual |
| Cost of this choice | Questions outside the catalogue are declined until a metric is added |

**What the model sees:** the masked question, metric definitions, matching entity names and IDs, aggregated results and dataset as-of times. It never sees raw records or personal data (BR-05). Supplier-originated strings (product names and the like) are length-limited, stripped of control characters, and passed only as tool-result data, never as instructions. No tool writes data (NFR-08).

**Entity resolution (FR-PRIV-03, FR-PRIV-04, DF-09).** Stores match on ERP store ID with a POS crosswalk; products on GTIN, then normalised description with brand; suppliers on ERP ID, then normalised name (case folding, punctuation removed, legal suffixes such as Corp, Corporation, Inc, LLC, Ltd stripped). "ACME Corp.", "Acme Corporation" and "acme corp" therefore become one. Similarity at or above 0.95 merges automatically, 0.80 to 0.95 is queued for the steward, below 0.80 stays separate. Thresholds are configuration and starting values to tune. The crosswalk is versioned by publish ID, so a later merge does not rewrite what an earlier answer showed.

### 8.4 Graph
Not applicable: no relationship traversal question; joins on unified identifiers are enough.

### 8.5 AI asset governance

| Asset | Owner | Versioned in | Lineage / record | Retention |
|---|---|---|---|---|
| Datasets | Data steward | Publish ID | Column lineage | 3 years |
| Metric catalogue | Head of Merchandising, data engineering | Git | Version in provenance | With code |
| Prompts and examples | Data engineering | Git | Prompt version in provenance | With code |
| Model | Data engineering | Configuration (exact model ID) | Model in provenance | n/a |
| Outputs | Internal audit | `audit` schema | Provenance record | ≥ 13 months |
| Evaluation sets | Head of Merchandising, security | Git | Result per release | With code |

### 8.6 Data preparation
Keep raw immutable, then: **profile** (nulls, duplicates, formats, lateness) -> **standardise** (UTC timestamps plus store-local business date, USD, units per contract; ambiguous dates are a contract failure, never guessed) -> **resolve entities** (§8.3) -> **extract**: not applicable, no documents -> **redact** (allow-list on parse, then detectors for email, phone and Luhn-valid card numbers over every candidate text value; typed identifiers such as GTINs are checked by format and exempt from the card detector) -> **enrich** (source, contract version, sensitivity).

Name detection by rules is unreliable, so protection against names rests on not promoting personal or free-text columns. Verification: seeded test records (FR-PRIV-01), a blocking check before publish, and monthly sampling of curated data, prompts and logs (NFR-09). A hit blocks the whole dataset.

## 9. Governance, Security and Privacy

| Capability | Service | Scope | How it is verified |
|---|---|---|---|
| Catalog / discovery | Contracts and dataset registry in Git and `ops` | All datasets and metrics | CI: every curated table has owner and contract |
| Lineage | Transformation registry to column-lineage records | Source column to published column | CI: every published column has a mapping; golden test for weekly net sales |
| Data quality | Gate in DC-06 | All publications | Failure-injection integration tests |
| Fine-grained access | PostgreSQL roles and schema grants; S3 and KMS IAM policies | Pipeline, assistant, steward, auditor, data engineer | Tested on both paths: SQL and S3; denial is logged |
| Classification / masking | Contract flags, allow-list, detectors | All fields | Redaction test set; monthly sampling. Macie on raw is optional |
| Audit | CloudTrail (including S3 data events on raw), RDS logs, `audit` schema (insert-only for the app) | Access and answers | Review of denied-access events |
| Identity / secrets / keys | SSO for users; EKS Pod Identity and RDS IAM auth for services; Secrets Manager for the Anthropic key; customer-managed KMS keys | All | No long-lived database passwords in pods |
| Network isolation | Private subnets, VPC endpoints, egress allow-list including `api.anthropic.com` | All | Terraform review; egress test |

TLS 1.2+ in transit and AES-256 at rest everywhere (NFR-07). Row-level security is not designed in (Q-7); store and category keys are present so it can be added.

**Anthropic API handling.** Redacted data only. API data retention depends on the organisation's arrangement and the model: some models are designated "Covered Models" that require 30-day retention (Claude Opus 5.6 and the Fable and Mythos models are listed; Claude Sonnet 5.6 is not) per [API and data retention](https://platform.claude.com/docs/en/manage-claude/api-and-data-retention), checked 2026-12-28. Security must confirm the terms. Setting `inference_geo: "us"` keeps inference in the US at 1.1 times the token price ([data residency](https://platform.claude.com/docs/en/manage-claude/data-residency)); no requirement demands it, so it is a configuration option, proposed on.

### 9.1 Quality gates

Thresholds are configuration (NFR-14). "Feed" means one dataset, not one store.

| Check | Dimension | Where it runs | On failure | Owner |
|---|---|---|---|---|
| Schema and types against contract; missing or renamed column | Completeness / validity | Ingest | **Block** dataset | Steward |
| Unexpected extra column | Validity | Ingest | Warn; column is not promoted | Steward |
| Duplicate business key (two inserts without a delete; duplicate key in one file) | Uniqueness | After staging | **Block** | Steward |
| Required value, range, allowed value (for example negative quantity) | Validity | After staging | Quarantine row with reason code | Steward |
| Return with unknown sale; unknown product or store | Consistency | After staging | Quarantine, retried automatically for 24 h | Steward |
| Redaction check | Privacy | Before publish | **Block** | Security |
| Rows today against same day and time last week, ±20% (A-7) | Accuracy | Before publish | Alert steward, then publish; skipped with a note when no baseline | Steward |
| Watermark age above SLA | Freshness | Before publish and every minute | Alert; as-of time shown | Data engineering |
| Backfill counts and totals equal source | Accuracy | Before publish | **Block** range | Data engineering |
| Lateness above 7 days | Timeliness | Staging | Hold for review | Steward |
| Store and supplier coverage against pilot list | Bias / coverage | Daily | Alert | Steward |
| Category and question mix drift against evaluation set | Drift | Monthly | Review evaluation set | Head of Merchandising |

Rules for blocking:

- A blocked CDC dataset holds all its later batches and replays them in order, so changes are never applied out of sequence.
- A supplier dataset is per supplier and feed: one bad file does not block other suppliers.
- A blocked dataset serves its last publication with its as-of time; a never-published dataset is reported as unavailable (FR-DQ-04).
- The volume check only alerts, as A-7 and FR-DQ-01 specify. A large silent loss could therefore publish (DQ-D5).

**Quarantine and replay (FR-DQ-07).** The quarantine row holds the redacted record, reason code and a pointer to the raw row. A steward correction is stored as a separate overlay keyed by `(quarantine_id, correction_version)`; raw is untouched. Replaying twice publishes once. A later change from the source supersedes the correction.

### 9.2 Lineage and AI-answer provenance

**Audit question:** "Where did this figure in answer X come from?" Column-level lineage is required for every published figure.

Path: answer -> metric definition and query parameters -> publish IDs -> curated or aggregate columns -> staged columns -> raw object, row and source column -> source system.

**Provenance record** (one per answer, `audit` schema, written and committed **before** the answer is shown; if the write fails, no answer is delivered, FR-LIN-01, A-11):

| Field | Content |
|---|---|
| `answer_id`, `user_subject`, `created_at` | Identity of the answer |
| `question_redacted`, `answer_text`, `outcome` | answered, declined or unavailable |
| `data_snapshot` | Dataset to publish ID and as-of time |
| `records_used` | Metric ID, parameters, SQL, result rows and source row count; record keys for transaction-level results |
| `pipeline_runs` | Run IDs behind those publications |
| `code_version`, `metric_catalogue_version`, `prompt_version` | Git SHA and versions |
| `model`, `request_ids`, `input_tokens`, `output_tokens`, `cost` | Exact model ID, API request IDs, spend (NFR-15) |

Source records are found by re-running the stored query at the stored publish IDs and following `raw_object_id` and `raw_row_no`. Retention conflict: an answer about data near the 3-year limit can outlive its source rows (DQ-D6).

**Regulation to control mapping**

| Obligation | Control |
|---|---|
| CCPA data minimisation | Allow-list; personal data only in raw |
| CCPA deletion within 45 days | DF-12: an index of keyed hashes of subject identifiers to raw objects; affected raw objects rewritten by a controlled job that records old and new hashes; versions purged. Curated figures are unaffected. Needs legal confirmation (DQ-D3); do not enable S3 Object Lock in compliance mode before then |
| CCPA security | Encryption, least privilege, access logs |

**Operating model**

| Data product | Accountable | Responsible | Consulted |
|---|---|---|---|
| DP-01, DP-02 | Data steward | Data engineering | POS/ERP owners |
| DP-03, DP-04 | Data steward | Data engineering | Suppliers, buyers |
| DP-05, DP-07 | Head of Merchandising | Data engineering | Security |
| DP-06 | Internal audit | Data engineering | Privacy |

Contracts, thresholds and catalogue changes are pull requests approved by the steward and promoted through environments by GitOps.

## 10. Operations, FinOps and Resilience

**Data SLOs**

| Signal | Target | Alert |
|---|---|---|
| POS/ERP freshness, source commit to published | ≤ 15 min p95 | Watermark age > 15 min, within 5 min |
| Supplier file received to published | ≤ 1 h | > 45 min |
| Blocked load to steward alert | ≤ 5 min | Missed alert is a fault |
| Failed blocking data reaching the assistant | 0 | Any |
| Pipeline run failure | n/a | ≤ 5 min (NFR-13) |

Reports (§7.2): gate results, quarantine backlog, freshness, evaluation accuracy, model cost. AI-quality signals (declines, wrong-answer marks, grounding rejections) are tracked apart from infrastructure health.

**Cost drivers:** RDS instance and storage (Multi-AZ), DMS instance, EKS share, S3, then model tokens. Indicative model cost: at about 6,000 input and 800 output tokens per question on Claude Sonnet 5.6 ($2 / $10 per million, [models overview](https://platform.claude.com/docs/en/models/overview), 2026-12-28), about $0.02 per question; 50 users × 20 questions × 22 days is about **$440 a month**, before caching or the 1.1× US routing factor. Token counts and usage are guesses. The model choice belongs to the HLSA and the evaluation results. Log cost per answer, alert at 80% of budget, and set a spend limit (NFR-15).

**Resilience (NFR-06):** RDS Multi-AZ with point-in-time recovery, backups retained 35 days; S3 versioning. RPO ≤ 1 h and RTO ≤ 4 h apply to all data products; raw data plus the recorded positions allow curated data to be rebuilt, but provenance cannot be rebuilt, so restore tests must cover it. Cross-region replication is not required.

**Delivery:** Terraform for DMS, queue, bucket, database and alarms; separate CI promotion for pipeline code, contracts and catalogue, and infrastructure.

## 11. Roadmap

The release scope is all requirements (user decision). Phases order the work; durations are not estimated without a team (Q-6).

| Phase | Duration | Workstreams delivered | Exit criteria |
|---|---|---|---|
| Foundation | Not estimated | Stand-ins, contracts, raw landing, CDC path, gate, curated history, lineage | FR-ING-01..04, FR-DQ-01..04 pass on stand-ins |
| Pilot | Not estimated | Supplier path, redaction, entity resolution, review and backfill, assistant, provenance, feedback, evaluation; then real sources | All requirements pass; DMS proof per source; initial load reconciled; ≥ 95% on verified questions; 0 injections |
| Scale | Not estimated | All stores and suppliers; 3× load test | NFR-04, NFR-05 met |
| Optimize | Not estimated | Tune thresholds from profiling; review move-up trigger | Freshness and quality SLOs held for a month |

## 12. Risks

| Risk | Impact | Probability | Mitigation | Owner |
|---|---|---|---|---|
| Source cannot do CDC (R-1) | High | Med | Early assessment; watermark extract with key reconciliation | Data engineering |
| Stand-ins differ from real sources or DMS | High | High | DMS proof and profiling before pilot | Data engineering |
| Plausible but wrong answer (R-4) | High | Med | Metric catalogue, grounded figures, evaluation gate | Head of Merchandising |
| Personal data passes redaction (R-5) | High | Low | Allow-list, blocking check, sampling | Security |
| Deletion duty conflicts with unmodified raw | High | Med | DQ-D3 before real data lands | Privacy |
| Supplier content injection (R-6) | High | Low | Data-only handling, read-only tools, tests | Security |
| Stale data while blocked (R-7) | Med | Med | Alerts, steward ownership, visible as-of time | Data steward |
| PostgreSQL outgrown | Med | Low | 3× load test; move-up trigger | Data engineering |
| Anthropic API unavailable or rate limited | Med | Low | Clear error, no partial answer; confirm limits for 50 concurrent users | Data engineering |

## 13. Architecture Decision Records

### ADR-D01 PostgreSQL, not a lakehouse engine, for staged and curated data
- **Context:** atomic gated publication, reproducible history and local testing; assumed volume of a few hundred million rows.
- **Options:** RDS PostgreSQL; S3 + Iceberg + Athena; Redshift; Databricks or Snowflake.
- **Decision:** S3 for raw, RDS PostgreSQL for the rest.
- **Consequences:** less scale headroom; a migration if the trigger in section 3 is met.

### ADR-D02 Governed metric queries, not free-form text-to-SQL
- **Context:** figures must be correct, traceable and never invented.
- **Options:** text-to-SQL with a SQL guard; typed metric tool; pre-built reports only.
- **Decision:** typed metric tool with code-inserted figures.
- **Consequences:** narrower questions; each new metric needs a definition, test and lineage mapping.

### ADR-D03 AWS DMS for capture, with a file-compatible simulator
- **Options:** DMS; Debezium with Kafka; scheduled incremental extracts.
- **Decision:** DMS to S3. Debezium and Kafka add a platform for a 15-minute target; incremental extracts miss deletes.
- **Consequences:** DMS behaviour is unproven until tested on real sources.

### ADR-D04 Own column lineage from a transformation registry
- **Options:** DataHub or OpenMetadata; SageMaker Catalog / DataZone; own records.
- **Decision:** own records in an OpenLineage-compatible shape.
- **Consequences:** no extra service; no discovery UI; CI must enforce completeness.

### ADR-D05 History-preserving curated rows for reproducibility
- **Options:** overwrite in place and store only results; snapshot copies; version ranges by publish ID.
- **Decision:** version ranges.
- **Consequences:** more storage and every query filters by publish ID.

### ADR-D06 Personal data stops at raw
- **Options:** mask at query time; redact on parse with an allow-list; redact raw.
- **Decision:** allow-list on parse; raw stays unmodified and restricted.
- **Consequences:** raw carries the privacy burden (DF-12); a new column is unused until contracted.

## 14. Open Questions and Vendor Verifications

| ID | Question | Assumed until answered | Owner | Blocks |
|---|---|---|---|---|
| DQ-D1 | Net sales definition: tax, discounts, exchanges, which date a return counts on | Line amount after discounts, before tax, minus refunds on the return's own event date (FR-ING-04 example) | Head of Merchandising | Evaluation set, aggregates |
| DQ-D2 | ISO weeks or a retail 4-5-4 calendar | ISO 8601 | Head of Merchandising | Week figures |
| DQ-D3 | Does a deletion request override unmodified raw retention? | Yes, by controlled rewrite | Privacy, legal | Real data in raw |
| DQ-D4 | Do POS records carry full card numbers? | Test data does; production should truncate at source | Privacy, POS owner | PCI DSS scope |
| DQ-D5 | Should an extreme volume drop block rather than alert? | Alert only; a block threshold stays off | Data steward | Gate settings |
| DQ-D6 | May sources be kept until the last answer citing them expires (beyond 3 years)? | No; lineage is guaranteed within source retention | Internal audit, privacy | Retention job |
| DQ-D7 | Which data is in supplier files? | Cost, available quantity, lead time per product | Data engineering | Supplier contracts and metrics |
| DQ-D8 | One central POS database or one per store? | Reachable databases, one DMS task per database or group | POS owners | DMS sizing |

Carried from the requirements: Q-1 (launch questions), Q-3 (supplier formats and route), Q-5, Q-6, Q-7.

**Verify before procurement or pilot:** DMS support and stream-position column per source engine; DMS S3 settings; Anthropic retention terms, rate limits and model availability; AWS region, instance sizes and prices.

## 15. HLSA Handoff

Consumed by `hlsa-generator`. Carry IDs across unchanged.

### 15.1 Data drivers

| Driver | Requirements | Architectural consequence |
|---|---|---|
| Changes including deletes visible within 15 minutes | FR-ING-01, NFR-01 | Log-based CDC, 5-minute micro-batches |
| Unchecked data never reaches the assistant | FR-DQ-01..04, BR-01 | Staged and curated separated; atomic publish; assistant reads curated only |
| Figures reproducible and traceable | FR-LIN-01..03, NFR-10 | Versioned rows, column lineage, provenance before answer |
| Retries never duplicate | FR-ING-03, FR-DQ-07 | Content hash, position-based merge, one writer |
| Personal data never reaches the model | FR-PRIV-01, BR-05 | Allow-list on parse; question masking |
| No invented figures | FR-ASK-03, BR-06, NFR-03 | Metric tool; code inserts values |
| Untrusted supplier content | NFR-08 | Data-only handling; read-only tools |
| 3× growth, modest volume | NFR-05 | PostgreSQL with partitions and aggregates; stated move-up trigger |

### 15.2 Data components

| ID | Component | Responsibility | Technology | Key requirements |
|---|---|---|---|---|
| DC-01 | Source capture | Full load and CDC with watermark | AWS DMS to S3 | FR-ING-01, NFR-01 |
| DC-02 | Raw store | Keep every record and file unmodified | S3 with versioning, KMS | FR-ING-02, FR-PRIV-02 |
| DC-03 | Supplier intake | Receive files, emit an event | S3 upload + SQS (Transfer Family if SFTP) | FR-DQ-05, NFR-02 |
| DC-04 | Ingest and contract validator | Register objects, check contracts, parse allowed columns, apply lateness rule | Python worker on EKS | FR-ING-03..05, FR-DQ-05 |
| DC-05 | Minimisation and redaction | Allow-list, detectors, question masking | Python library | FR-PRIV-01, NFR-09 |
| DC-06 | Quality gate and publisher | Run checks, merge, aggregate, publish atomically, backfill and reconcile | Python + SQL on EKS | FR-DQ-01..04, FR-ING-06 |
| DC-07 | Quarantine and review | Queues, corrections, releases, match decisions | Python service; `quarantine` schema | FR-DQ-03, FR-DQ-07, FR-ING-05, FR-PRIV-04 |
| DC-08 | Entity resolution | Unified identifiers and crosswalk | Python + `pg_trgm` or a string-similarity library | FR-PRIV-03, FR-PRIV-04 |
| DC-09 | Curated store | Versioned facts, masters, aggregates | RDS PostgreSQL 17 | FR-ASK-01, NFR-05 |
| DC-10 | Lineage and provenance store | Column lineage, answer records, trace query | PostgreSQL `lineage`, `audit` | FR-LIN-01..03, NFR-10 |
| DC-11 | Metric query | Catalogue, parameterised read-only queries, as-of and coverage | Python module | FR-ASK-01..03, NFR-04 |
| DC-12 | Grounding and provenance writer | Insert figures, reject unsupported ones, write record then release | Python module | FR-ASK-02, FR-ASK-03, FR-LIN-01, NFR-15 |
| DC-13 | Evaluation harness | Golden, injection and redaction runs as release gates | Test suites | NFR-03, NFR-08 |
| DC-14 | Data observability | Freshness, gate and failure alerts; reports; sampling | CloudWatch, SNS | FR-DQ-06, NFR-13, NFR-09 |
| DC-15 | Stand-ins and synthetic data (non-production) | Simulate POS, ERP, DMS output and suppliers | Python, PostgreSQL, LocalStack | Testability of FR-ING, FR-DQ |

### 15.3 Data stores

| Store | Type / Technology | Entities held | Owner component | Classification | Retention | Backup |
|---|---|---|---|---|---|---|
| Raw bucket | S3 | Change files, extracts, supplier files | DC-02 | Restricted (personal data) | 3 years | Versioning |
| `staged` | PostgreSQL | Parsed allowed columns | DC-04 | Confidential | 30 days | Rebuildable from raw |
| `quarantine` | PostgreSQL | Rejected and held records, corrections, match queue | DC-07 | Confidential, redacted | 90 days | RDS backup |
| `curated` | PostgreSQL, partitioned by event month | Sales, returns, stock, orders, product, store, supplier, offers, aggregates, crosswalk | DC-09 | Confidential | 3 years; master data while active | Multi-AZ, PITR |
| `ops` | PostgreSQL | Raw registry, runs, publications, watermarks, gate results, contract versions | DC-06 | Internal | 1 year (publications as long as curated) | Multi-AZ, PITR |
| `lineage` | PostgreSQL | Column lineage | DC-10 | Internal | As curated | Multi-AZ, PITR |
| `audit` | PostgreSQL, insert-only for the app | Answers, provenance, feedback, denials, deletion requests | DC-10 | Confidential | ≥ 13 months (deletion requests 24) | Multi-AZ, PITR |
| Subject index | PostgreSQL, restricted schema | Keyed hashes of subject identifiers to raw objects | DC-04 | Restricted | As raw | Multi-AZ, PITR |
| Configuration and Git | Versioned files / config maps | Contracts, thresholds, catalogue, prompts, calendar, evaluation sets | DC-06, DC-11 | Internal | All versions | Git |

### 15.4 Data flows for runtime diagrams

**DF-01 CDC to publication**
1. DC-01 writes a change file and watermark to DC-02.
2. DC-04 registers it by hash (already registered: stop) and checks the contract.
3. DC-04 with DC-05 parses allowed columns into `staged`, records subject hashes, and holds records more than 7 days late.
4. DC-06 runs key, validity, consistency, redaction, volume and freshness checks.
5. DC-06 in one transaction merges by source position, updates aggregates, writes lineage and a publication.
- Failure: a blocking check leaves curated unchanged, holds later batches, alerts through DC-14 within 5 minutes. Infrastructure errors retry three times with backoff, then alert; rerun is safe.

**DF-02 Supplier file**
1. Supplier file lands in DC-02 through DC-03; an SQS message wakes DC-04.
2. Same hash seen before: record and stop.
3. Validate against that supplier's contract version. Failure: reject whole file, record version and violation, alert; the file stays byte-for-byte.
4. Pass: DF-01 steps 3 to 5 for that supplier's dataset. Poison messages go to a dead-letter queue with an alert.

**DF-03 Blocked and replay:** steward gets dataset, check and count -> fixes the contract or gets a corrected file -> replays -> DC-06 processes held batches in order -> freshness restored. Meanwhile DC-11 serves the last publication with its as-of time.

**DF-04 Quarantine correction:** steward edits in DC-07 -> overlay saved -> DC-06 revalidates and publishes once -> quarantine item closed.

**DF-05 Late record:** DC-04 computes lateness -> ≤ 7 days continues DF-01 -> > 7 days to review -> steward releases (publishes to its event date) or rejects.

**DF-06 Backfill:** engineer requests a date range -> extract and manifest to DC-02 -> candidate load -> compare counts and totals -> equal: replace range atomically; different: publish nothing, report.

**DF-07 Ask**
1. User signs in; DC-05 masks personal data in the question.
2. The assistant calls Claude with the question and metric tool definitions.
3. DC-11 resolves entities and runs the queries in one snapshot, returning values, coverage, publish IDs and as-of times.
4. Claude returns text referencing result cells; DC-12 inserts values and rejects anything unsupported.
5. DC-12 writes the provenance record; only then is the answer shown with as-of time and datasets.
- Failure: no matching metric or data -> say so, no estimate. Write request -> decline. Claude error or timeout -> at most one retry, then a clear error, no partial answer. Provenance write fails -> no answer.

**DF-08 Audit:** auditor enters an answer ID -> DC-10 returns the record -> re-runs at the stored publish IDs -> follows lineage to raw rows -> shows redacted source records. Unknown ID: say no record exists.

**DF-09 Entity match:** DC-08 normalises new names -> ≥ 0.95 merge -> 0.80 to 0.95 queue for steward, keep separate -> decision updates the crosswalk at the next publication.

**DF-10 Evaluation:** load the frozen synthetic snapshot -> run questions -> compare figures and outcomes with expected values -> below 95% or any injection success blocks the release. Proposed mix of 200: sales 50, returns and late data 30, stock 30, supplier 30, unanswerable or out of pilot 30, write requests and personal data 15, ambiguous 15; plus at least 50 injection cases held separately.

**DF-11 Feedback:** user marks an answer wrong -> stored against `answer_id` -> steward triages -> confirmed cases become new evaluation questions, never prompt examples.

**DF-12 Deletion:** verified request -> subject hash lookup -> rewrite raw objects and purge old versions -> search to confirm -> close within 45 days.

**DF-13 Build assets:** pull request changes catalogue, prompt or examples -> CI runs overlap and lineage checks -> DF-10 before release.

**Provenance record:** the fields in section 9.2, stored in `audit`.

### 15.5 Data integrations

| INT ID | External system | Pattern | Protocol & format | AuthN/AuthZ | Error handling & retries | Owner component |
|---|---|---|---|---|---|---|
| INT-01 | Store POS databases | Full load + CDC | Database protocol over TLS; Parquet to S3 | Read/replication-only account in Secrets Manager; private connectivity | DMS resumes from checkpoint; alert on lag or task failure | DC-01 |
| INT-02 | ERP database | Full load + CDC | Same | Same | Same | DC-01 |
| INT-03 | Suppliers | File drop | CSV to S3 (or SFTP) | Per-supplier credential limited to its prefix | Reject and alert; redelivery is safe | DC-03 |
| INT-04 | Claude API | Request/response with tool use | HTTPS, JSON | API key from Secrets Manager; egress allow-list | Timeout, one retry on 429/5xx within the 10 s budget; spend alert | DC-12 |
| INT-05 | Identity provider | Sign-in and group claims | OIDC (assumed) | Groups mapped to merchandiser, steward, auditor, data engineer | Deny when unavailable | Application (HLSA) |

### 15.6 Data NFR tactics

| NFR | Target | Tactic | Component | Verification |
|---|---|---|---|---|
| NFR-01 | ≤ 15 min p95 | CDC, 5-min micro-batch, incremental aggregates | DC-01, DC-06 | Timed end-to-end test; watermark metric |
| NFR-02 | ≤ 1 h | Event-driven intake | DC-03, DC-04 | Timed file test |
| NFR-03 | ≥ 95% of ≥ 200 | Metric tool, grounded figures, release gate | DC-11..13 | DF-10 |
| NFR-04 | p95 ≤ 10 s, 50 users | Aggregates, indexes, bounded results, small prompts | DC-09, DC-11 | Load test |
| NFR-05 | 3× | Partitions, configurable workers, move-up trigger | DC-06, DC-09 | 3× synthetic load test |
| NFR-06 | 99.5%; RPO ≤ 1 h, RTO ≤ 4 h | Multi-AZ, PITR, S3 versioning | DC-02, DC-09, DC-10 | Restore test |
| NFR-07 | TLS 1.2+, AES-256, least privilege | KMS, roles per component | All | Policy and access tests |
| NFR-08 | 0 successes | Untrusted text as data; read-only tools | DC-11, DC-12 | Injection set |
| NFR-09 | 0 items; 45 days | Allow-list, blocking check, subject index | DC-05, DC-14 | Redaction tests, monthly sampling, deletion drill |
| NFR-10 | ≥ 1 year | 13-month audit retention, 3-year data | DC-10 | Retention configuration test |
| NFR-13 | ≤ 5 min | Metrics and alarms | DC-14 | Failure-injection test |
| NFR-14 | Configuration only | Versioned runtime configuration | DC-04, DC-06 | Change threshold without rebuild |
| NFR-15 | Cost logged; alert at 80% | Cost in provenance; budget metric | DC-12, DC-14 | Unit test and alarm test |

NFR-11 (WCAG 2.1 AA) and NFR-12 (first correct answer in 3 minutes) are interface concerns for the HLSA.

### 15.7 Decisions, open questions, risks and needs from the HLSA

- **ADR-D01:** S3 raw, RDS PostgreSQL staged and curated; no open table format yet.
- **ADR-D02:** governed metric tool, no free-form text-to-SQL; code inserts figures.
- **ADR-D03:** AWS DMS to S3; file-compatible simulator for build and test.
- **ADR-D04:** own column lineage from a transformation registry.
- **ADR-D05:** version ranges by publish ID.
- **ADR-D06:** personal data stops at raw.
- **DQ-D1..D8:** see section 14, with assumed answers and what each blocks.
- **Risks to carry:** unprofiled sources and unproven DMS; no verified evaluation set; deletion versus unmodified raw; personal data leakage; wrong-but-plausible answers.
- **Needs outside the data design:** web application with merchandiser, steward and auditor views (FR-ASK-04, FR-LIN-03, FR-DQ-07, NFR-11); API for asking, feedback, review, backfill and trace; OIDC sign-in and role mapping; Claude orchestration and model choice; alert delivery by email or chat (A-8); Terraform modules not in `deploy/terraform/modules` today (DMS, SQS, SNS if not covered by existing alarms, optional Transfer Family); egress allow-list entry for `api.anthropic.com`; production database sizing with Multi-AZ and longer backup retention than the module default.
