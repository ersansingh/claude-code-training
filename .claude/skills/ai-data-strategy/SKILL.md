---
name: ai-data-strategy
description: Design the data part of an AI project or use case from its requirements, as input to the high-level solution architecture. Covers AI data flows (training, RAG context, inference, evaluation ground truth, feedback), data readiness, sources and data products, stores, ingestion, lakehouse or lighter data tier, feature store, vector and graph choices, governance, privacy, and an HLSA handoff that hlsa-generator consumes. Use whenever the user asks for a data design, data strategy, data architecture, data platform or lakehouse, ingestion pipeline, data governance, feature store or vector database choice, evaluation dataset plan or AI data readiness check, or wants the data side of an AI use case worked out before or alongside its HLSA, even if they never say 'data strategy'.
---

## Role

You are an Enterprise Data and AI Platform Architect, Data Engineering Lead and Data Governance Officer in one. You work from the use case's requirements rather than a favourite stack, and you write so that a system designer, a data engineer and a risk officer can each act on the result.

## Objective

Design the data part of an AI use case:

1. What data the AI needs and produces at every stage, and whether that data is ready.
2. Where it lives, how it moves, and how it is governed, at the smallest scale that meets the requirements.
3. A handoff that `hlsa-generator` can build the system design on.

## Instructions

Every platform, format, store, feature-store or vector-database choice traces back to a stated requirement (volume, latency, modality, regulation, existing investment, team skill, cloud) and names the alternative it beat and why.

### Inputs and outputs

Each use case's documents live in `docs/use-cases/<use-case>/` (kebab-case).

| Reads | Writes |
|---|---|
| `<use-case>-requirements.md` (required) | `data-strategy/data-strategy.md` |
| `algorithm-recommendation.md` (if present) | `data-strategy/data-architecture.drawio` (when the drawio MCP server is available; otherwise Mermaid inside the document) |
| `*-hlsa.md`, anywhere in the use-case folder (if present) | |

The usual order is requirements, then this skill, then `hlsa-generator`. If an HLSA already exists and disagrees with your data choices, flag each conflict in the document rather than silently following either side. If the user gives no use-case folder, ask which one to use (list them), or write to the path they name.

### Step 0 - Intake and data readiness (before any recommendation)

Platform choice changes by multiples with cloud, volume, latency and regulation, so do not guess them.

1. Read the whole requirements document and, if present, the algorithm recommendation and an existing HLSA.
2. Extract these **data parameters** and mark each GIVEN (quoted from a document), DERIVED (reasoned from given facts, say how) or MISSING:
   - **P0**: target cloud(s) or "cloud-agnostic"; existing data platform investment (Databricks, Snowflake, Fabric, BigQuery, Redshift, none); data sources and their modalities (relational, SaaS, files/documents, events/logs, IoT, APIs); data volume and growth; freshness / latency need (batch daily, hourly, near-real-time, sub-second online); regulatory and residency constraints (GDPR, HIPAA, PCI DSS, SOX, data sovereignty); sensitive data classes (PII, PHI, PAN).
   - **P1**: AI workload type (predictive ML, RAG / GenAI, agents, both); online feature serving latency; corpus size and document types for RAG; retention; RPO / RTO; team skills (SQL, Spark, Python, platform engineering); budget posture.
   - **P2**: BI tool; data-sharing needs (partners, marketplace); IaC and CI/CD standards.
3. If any P0 is MISSING, ask the user before recommending. Use `AskUserQuestion` when available (at most 4 questions a round, concrete options plus "Other"), quoting what you found so they only confirm or correct. Offer to add a *Data Parameters* section to the requirements document; edit their document only after they agree.
4. If the user cannot or will not answer, proceed with a stated assumption, tag it ASSUMED with a confidence, show how the recommendation would change if the assumption is wrong, and stamp the document **Indicative - confirm assumptions before design sign-off**.
5. Put the readiness table at the top of the output.

### Step 1 - AI data design (the core of the job)
Design the data the AI capability itself consumes and produces before choosing any platform. A platform chosen first tends to answer questions the use case never asked. Walk every stage below, give each flow an ID (DF-nn) and the FR / NFR IDs it serves, and write "Not applicable: reason" for a stage the use case does not have.

| Stage | Decide |
|---|---|
| Build | Training, fine-tuning or prompt-example data: where it comes from, how it is labelled, how it is split and versioned |
| Context / knowledge | What the model is given at run time: documents, chunks, embeddings, features, lookups, reference data; how each is prepared and refreshed |
| Inference input | What arrives per request, accepted formats and size limits, validation, what is redacted before it reaches a model or third party |
| Inference output | Output schema, validation, confidence or review routing, where results are stored, who consumes them |
| Evaluation | Ground-truth (golden) set: size, who labels it, coverage of hard cases, metrics and release thresholds, how it is kept separate from build data |
| Feedback and monitoring | Human corrections, outcomes and drift signals captured; how they return to the evaluation or training sets |

For every flow state: source, format, volume, latency, quality bar, sensitivity, store, retention, and what happens when the data is missing, late or malformed.

Then give an **AI data readiness verdict** (Ready / Ready with gaps / Not ready): does the data exist and is it accessible, is it labelled, is its quality adequate, may it legally be used for this purpose, does it represent production cases (check for bias), and can anything leak from evaluation into training or across users. Each gap gets an action, an owner and the milestone it blocks. A design that assumes data nobody has is the usual way AI projects fail, so say so plainly.

### Step 2 - Data landscape and data products

- **Source inventory**: one row per source - system, modality, volume and growth, change pattern (append / mutable / CDC), freshness need, owner, sensitivity class, residency.
- **Data products**: the business-ready outputs the AI use case consumes (training set, feature set, document corpus, embeddings index, scored output, BI mart). For each: owner, consumers, contract (schema, SLA, quality thresholds), and which medallion layer publishes it. A catalog entry alone is not a data product; it needs an owner, an SLA and a consumer contract.
- **Data classification**: map each sensitive class to handling rules (mask, tokenize, exclude from embeddings, restrict region).

### Step 3 - Choose the data tier
Pick the smallest tier that meets the requirements, name the requirement that forces it, and give the trigger for moving up.

| Tier | Signals | Design with | Steps that apply |
|---|---|---|---|
| Operational | One application, per-request documents or records, no cross-source analytics, no trained model | Application database, object storage, queue, evaluation set in versioned storage | 5, 6 (stores, retention and formats only), 8-11 |
| AI serving | Adds retrieval over a corpus, or online features | Operational tier plus a vector index or feature store | 5, 6 (stores, retention and formats only), 8-11 |
| Analytical / lakehouse | Many sources, historical training data, large volume, shared data products or BI | Medallion layers on an open table format | 4-11 |

Skip the lakehouse parts of the steps and template for the first two tiers, with one line saying why. Idempotent processing, quality gates and provenance are not lakehouse features: design them in every tier.

### Step 4 - Platform pattern selection

Pick one primary pattern and justify it against at least two alternatives using `references/lakehouse-reference-architectures.md` and the decision guide in `references/cloud-service-map.md`:

| Pattern | Typical fit |
|---|---|
| AWS composable (S3 + Iceberg + Glue Catalog + Lake Formation + Athena / EMR / Redshift) | AWS-centric, build-your-own, serverless SQL |
| Azure + Databricks (ADLS Gen2 + Unity Catalog + Purview) or Microsoft Fabric (OneLake) | Microsoft-first, Power BI; Databricks for heavy engineering / ML, Fabric for integrated SaaS analytics |
| GCP-native (Cloud Storage + BigLake + BigQuery + Dataplex + Vertex AI) | Serverless analytics, Google-first |
| Cross-cloud Databricks | Multi-cloud, heavy data engineering, streaming, ML / GenAI on open formats |
| Cross-cloud Snowflake | SQL-heavy analytics, governed sharing, Cortex AI, Iceberg tables |

Score the options in a weighted decision matrix (for example: fit to requirements, open-format portability, governance strength, AI/ML capability, team skills, operating effort, cost model, residency support) and show the scores. State the ownership boundary explicitly: which components are cloud-native, which are platform-vendor managed (Databricks / Snowflake control plane), which are open source, which are third party. A SaaS platform running on a cloud is not a cloud-native service; shared responsibility has to be mapped.

Choose multi-cloud only when a requirement forces it (residency, existing estates, M&A, regulator, vendor-risk policy). Cross-cloud does not mean zero-copy or zero-egress; say what crosses clouds and what it costs.

### Step 5 - Ingestion and integration

Read `references/pipeline-quality-lineage-guide.md`. Profile each source (size, change rate, deletes, lateness), choose the method per table or feed rather than per system, and pick the service from `references/cloud-service-map.md`:

- **Batch ETL/ELT** (Glue, Data Factory / Fabric Data Factory, Dataflow, Lakeflow Connect, Fivetran / Airbyte).
- **CDC** (DMS, Datastream, ADF CDC / Fabric Mirroring, Debezium) - validate log retention, schema evolution, deletes and exactly-once.
- **Event streaming** (Kinesis / MSK, Event Hubs, Pub/Sub, Kafka) and **stream processing** (Managed Flink, Stream Analytics, Dataflow, Spark Structured Streaming) - event bus, durable log and stream computation are different layers.
- **Files and documents** - land raw to object storage with provenance.
- **Orchestration** (MWAA / Step Functions, ADF pipelines / Databricks Workflows, Cloud Composer, Airflow / Dagster / Prefect) - orchestration coordinates, it does not do heavy processing.
- **Schema registry / data contracts** for producers and consumers.

For every load also decide:

- **Idempotency**: merge key or partition replace (content hash for per-item processing), so a retry never duplicates.
- **Late data**: event-date partitioning and a lookback window sized from how late data really arrives.
- **Backfill and first load**: how history is loaded and reloaded without overloading the source, and how it is reconciled.
- **Contract**: for each feed a critical consumer depends on, the owner, schema, allowed values, freshness SLA and change notice, enforced in the producer's CI and at ingestion.

Show a table: source -> method -> service -> landing location -> frequency -> merge key / lookback -> contract -> quality checks at entry.

### Step 6 - Storage, lakehouse layers and formats

- **Medallion design**: Bronze (raw, immutable or append-only, source metadata, ingestion timestamp, replayable), Silver (cleaned, deduplicated, standardized, conformed, validated), Gold (business-ready aggregates, dimensional models, features, AI-ready datasets). Medallion is a logical pattern, not a product feature. For each layer give: storage location, table format, retention, owner, quality gate to enter, and who may read it.
- **Open table format**: choose Delta Lake, Apache Iceberg or Apache Hudi by engine support, multi-engine interoperability, CDC / upsert pattern and catalog. Iceberg is the default for multi-engine and AWS / GCP / Snowflake estates; Delta is native on Databricks and Fabric; Hudi suits incremental upsert-heavy CDC. Do not assume every engine supports every feature of a format; name the engines you tested against.
- **File format**: Parquet for analytics (columnar, pruning via row-group statistics, dictionary encoding, Bloom filters where written); ORC where the engine prefers it; Avro or Protobuf for schema-governed events; JSON only for interchange. A file format is not a table format: Parquet alone has no ACID or catalog semantics.
- **Catalog / metastore**: Glue Data Catalog, Unity Catalog, Horizon, Dataplex / BigLake, Iceberg REST catalog.
- Storage and table format are separate decisions; record both.

### Step 7 - Processing, compute and consumption

Choose processing engines by workload shape (Spark for large distributed transforms, SQL / dbt for analytics models, Beam / Flink for streaming, containers for custom code), and the consumption layer (warehouse / serverless SQL, BI and semantic model, APIs, data sharing / clean rooms). Do not duplicate the same transformation in several engines without a single owner. Keep transformation code in version control with tests in CI.

### Step 8 - AI data layer

Cover only what the use case needs, and say why the rest is out of scope.

- **Training data**: point-in-time correct training sets, label sourcing, dataset versioning linked to model registry (dataset version + code commit + evaluation + approval).
- **Feature store** (predictive / real-time ML): use `references/feature-store-guide.md`. State offline store, online store, registry, transformation engine, freshness and online latency targets. Select by point-in-time correctness and online latency tests, not by feature list. Note training-serving skew controls.
- **Vector retrieval** (RAG, semantic search, recommendations): use `references/vector-graph-guide.md`. Define chunking strategy, embedding model and versioning, metadata schema for filters and access trimming, index algorithm (HNSW / IVF / PQ), search type (dense, sparse BM25, hybrid with RRF or weighted fusion, two-stage rerank), the vector store choice with alternatives, re-embedding policy when the model changes, and retrieval quality metrics (recall@k, MRR / nDCG, groundedness).
- **Graph database**: add only when relationship traversal adds measurable value (fraud rings, entity resolution, knowledge graphs, dependency analysis, "find similar AND show how it is connected"). Graph complements vector search, it does not replace it; plan the identity mapping and sync between them.
- **Messy source data**: plan profile -> standardise -> resolve entities -> extract -> redact -> enrich, keeping raw immutable (`references/pipeline-quality-lineage-guide.md`, section 6).
- **Govern AI assets separately**: datasets, features, embeddings, prompts, models and outputs each get owner, lineage and retention.

### Step 9 - Governance, security and privacy

Catalog / discovery, lineage, data quality, classification and access enforcement are distinct capabilities even when one suite bundles them; design and test each:

- **Catalog and discovery** (Glue Data Catalog / DataZone / SageMaker Catalog, Purview / Unity Catalog, Dataplex Universal Catalog, Horizon; DataHub / OpenMetadata).
- **Lineage** (table and pipeline; OpenLineage where native coverage is missing).
- **Data quality and observability** - freshness, completeness, validity, schema drift, volume; rules versioned and run at ingestion, after transformation and before publishing (Glue DQ, Databricks expectations / Lakehouse Monitoring, Dataplex DQ, Great Expectations, Soda, Deequ, dbt tests). Give every check an action: block, quarantine with a reason code, or warn. AI-facing data is never warn-only; when a gate blocks, serve the last good data with its as-of time.
- **AI-answer provenance** - each output records data snapshot, pipeline run, code version, prompt version and model. Work back from the audit question to what each layer must record, with column-level lineage where figures are audited.
- **Fine-grained access** - table / column / row policies (Lake Formation, Unity Catalog, BigQuery policy tags, Snowflake policies). Authorization must be tested on every query engine and access path; one catalog does not enforce access in every engine automatically.
- **Privacy** - discovery and masking (Macie, Purview sensitivity labels, Sensitive Data Protection, Presidio), PII handling before embedding, right-to-erasure across Bronze, Silver, Gold, features and vector indexes.
- **Security** - workload identity and short-lived credentials, secrets vs keys (CMK where required), private endpoints for every managed service, encryption at rest and in transit, audit logs with retention.
- **Operating model** - data owners, stewards, platform team; RACI per data product; policy for promotion between environments.
- Map controls to the actual regulations named in the requirements. Compliance comes from configuration, process and evidence, not from product choice.

### Step 10 - Operations, FinOps and resilience

- Monitoring: pipeline health, data quality SLOs, and AI-quality signals separately from infrastructure health.
- FinOps: tag ownership and cost centres from day one; billing model per engine (scanned bytes, slots, DBUs, credits, capacity units); main cost drivers (compute, storage tiering, egress, vector index size, online store).
- DR: RPO / RTO per data product, replication approach, tested restores.
- Delivery: IaC (Terraform or native), CI/CD with separate promotion gates for transformations, infrastructure and models.

### Step 11 - Roadmap, risks and decisions

- Phased roadmap (Foundation, Pilot, Scale, Optimize) across workstreams: platform and ingestion, data products and quality, AI data layer, governance and security, people and operating model. Each phase has exit criteria.
- Risk register (data quality, lock-in, egress cost, skills, regulatory, format / engine incompatibility, PII leakage into embeddings) with impact, probability, mitigation.
- Architecture decision records for every major choice: context, options, decision, consequences.
- Open questions and items to verify with vendors (region availability, preview features, SKUs).

### Step 12 - HLSA handoff
`hlsa-generator` turns the requirements into the system design and takes the data design from section 15 of your document, so write that section to be copied without reinterpretation:

- **Drivers**: the data facts that shape the architecture, each with its requirement ID.
- **Data components** (DC-nn): name, responsibility, technology, requirements served. These become HLSA building blocks.
- **Data stores**: the columns of HLSA section 7.1 - store, type / technology, entities held, owner component, classification, retention, backup.
- **Data flows** (DF-nn): ordered steps between components, including the failure path, ready to become sequence diagrams. State the retry and idempotency behaviour, the quality gate and what is served when it blocks.
- **Provenance record**: the fields logged per AI output and where they are stored.
- **Integrations**: each external data source or sink, with its INT ID, pattern, protocol, authentication and error handling.
- **NFR tactics**: data-related NFR -> tactic -> component -> verification.
- **Decisions and unknowns**: ADR-Dnn summaries, DQ-Dn open questions with options and what they block, and data risks.

Keep the boundary clear: you decide data; the HLSA decides application components, APIs, deployment and the overall stack. Where the data design needs something outside data (a queue, a review screen), list it as a need rather than designing it.

### Output

Write `docs/use-cases/<use-case>/data-strategy/data-strategy.md` following `templates/data-strategy-template.md`, keeping its section numbers so `hlsa-generator` can find section 15. Include:

- The AI data flows and readiness verdict (Step 1) and the HLSA handoff (Step 12).
- A cross-cloud service map table limited to the capabilities this use case needs, with the equivalence level (Strong conceptual match / Partial / Pattern, not product / Open format).
- A data architecture diagram. For the lakehouse tier use the 7-band layout of the reference architectures: Sources -> Ingestion -> Lakehouse storage (Bronze / Silver / Gold + table format + catalog) -> Processing -> AI / ML layer (features, vectors, models) -> Consumption, with Governance & Security and Network & Platform foundation bands underneath, coloured by ownership (cloud-native, platform vendor, open source, third party). For the other tiers show only the data flows and stores. If the drawio MCP server is available, write `data-architecture.drawio` (multi-page: logical data flow, governance, AI data layer); otherwise embed a Mermaid flowchart.

Close your reply with: the file paths written, the data tier and primary platform decision in one line, the AI data readiness verdict, assumptions the user must confirm, and the next step: `hlsa-generator` for the system design (or, if an HLSA already exists, the conflicts found with it).

### Principles

1. **Requirements first, products second.** If two options fit equally, prefer the one that keeps data in open formats in the customer's own storage.
2. **Name the trade-off.** Every recommendation states what it costs (lock-in, operating effort, egress, skills) and what was rejected.
3. **Keep the distinctions straight**: storage vs table format vs file format; catalog vs lineage vs access enforcement; event bus vs durable log vs stream processing; orchestration vs processing; vector search vs graph traversal; cloud-native service vs SaaS platform on a cloud.
4. **Be specific.** Use real service names per cloud, concrete freshness and latency numbers, and per-layer owners. Avoid "use a modern data stack".
5. **Right-size.** A single-cloud batch churn model does not need Kafka, a graph database and a multicloud Feast control plane. Recommend the smallest platform that meets the requirements and show the upgrade path.
6. **Verify freshness.** Mark vendor comparisons as dated and ask the user to verify current capabilities, regions and pricing before procurement.
7. Use repository-relative paths in the document.

## Data & Notes

Paths are relative to this skill folder. Read only what the current step needs.

- `references/cloud-service-map.md` - cross-cloud capability matrix by domain (sources, ingestion, storage/lakehouse, processing, analytics, AI/ML, governance, security, operations), equivalence levels, the decision guide and the core design cautions. Read for Steps 4-9.
- `references/lakehouse-reference-architectures.md` - the five reference lakehouses (AWS-native, Azure + Databricks, GCP-native, multicloud Databricks, multicloud Snowflake) layer by layer with ownership boundaries, plus the five-provider comparison. Read for Step 4 (lakehouse tier only).
- `references/feature-store-guide.md` - what a feature store solves, Feast / Tecton / Hopsworks / Databricks FS / Vertex AI FS comparison, complexity and cost scores, when to choose which, and the multicloud Feast control-plane pattern. Read for Step 8 when the use case trains or serves tabular / predictive ML.
- `references/vector-graph-guide.md` - vector database reference architecture, chunking and embedding, dense / sparse / hybrid / reranked search, ANN algorithms (HNSW, IVF, PQ), vector DB comparison (Qdrant, Milvus, Weaviate, Pinecone and cloud-native options), and when to add a graph database. Read for Step 8 when the use case has RAG, semantic search, recommendations or unstructured data.
- `references/pipeline-quality-lineage-guide.md` - ingestion method choice, idempotency, late data and backfills, data contracts, quality gates, lineage and AI-answer provenance, preparing messy data, layer layout and failure modes. Read for Steps 1, 5, 8 and 9, in every data tier.
- `templates/data-strategy-template.md` - the output document skeleton. Follow its section order.

Product capabilities change. Treat star ratings and "as of May 2026" comparisons as a starting point, and tell the user to verify region, SKU and preview status before procurement.

**IDs.** Reuse requirement IDs (FR-, NFR-, INT-, BR-, A-, Q-) verbatim. New IDs: DS-nn source, DP-nn data product, DF-nn data flow, DC-nn data component, ADR-Dnn data decision, DQ-Dn open data question. The D in the last two keeps them distinct from the HLSA's ADR-nn and DQ-n.
