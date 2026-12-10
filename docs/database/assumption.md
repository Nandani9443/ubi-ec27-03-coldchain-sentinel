# ColdChain Sentinel — Business and Technical Assumptions

**Version:** 0.1  
**Status:** Draft  
**Date:** 2 December 2026

This document records the assumptions used while designing the database, data pipeline, and application workflow. These assumptions define the scope of Version 1 and prevent ambiguity during implementation.

## 1. Business assumptions

### 1.1 One product per shipment

For Version 1, each application shipment contains exactly one vaccine product.

A physical vehicle may carry multiple application shipments, but each application shipment is evaluated independently.

**Reason:** This simplifies temperature evaluation, excursion detection, and QA disposition decisions.

### 1.2 One logger per shipment

Each shipment has exactly one temperature logger.

Each logger is uniquely assigned to one shipment, and all temperature readings from that logger are associated with that shipment.

**Reason:** This simplifies the data model and provides one temperature stream for each shipment.

**Future enhancement:** Support multiple loggers per shipment.

### 1.3 Independent shipment evaluation

Every shipment is evaluated independently.

An excursion in one shipment does not automatically mean that other shipments carried in the same vehicle must be rejected.

### 1.4 Excursion does not automatically mean rejection

An out-of-range temperature event triggers investigation. It does not automatically result in rejection.

The final decision depends on:
- Excursion duration and severity.
- Deterministic product-rule evaluation performed by the Python pipeline.
- Product-specific stability information.
- Applicable SOP instructions.
- AI-generated evidence-based recommendation.
- Authorized human QA review.

The pipeline calculates and records the product-rule result. The Disposition Agent interprets those calculated results together with retrieved SOP and stability evidence; it does not replace the pipeline calculations.

### 1.5 Human approval is mandatory

The AI agent can recommend one of the following actions:

- RELEASE
- QUARANTINE
- REJECT

The Disposition Agent may interpret evidence and draft a recommendation with reasoning and document citations, but it cannot replace deterministic pipeline calculations or finalize the shipment disposition.

Only an authorized QA approver can review the draft and evidence, approve or override the recommendation, and finalize the disposition. The backend must enforce this restriction, and all decisions and overrides must be auditable.

## 2. Dataset assumptions

### 2.1 Synthetic dataset

The project uses a student-generated synthetic dataset rather than real shipment or patient information.

The dataset generator must produce:
- Five fictional vaccine products.
- At least 500 shipments.
- Approximately 1.5 million temperature readings.
- Both CSV and JSON formats.
- Synthetic temperature excursion events.

### 2.2 Reading frequency

Temperature readings are generated at five-minute intervals.

The generator should also support configurable shipment durations and excursion patterns.

### 2.3 Required reading fields

Each generated temperature reading contains:

- `shipment_id`
- `logger_id`
- `timestamp`
- `temperature`
- `unit`
- `product_id`
- `lane`
- `carrier`

### 2.4 Reproducibility

The generator uses a documented random seed.

The same seed, generator version, configuration, and deterministic serialization should reproduce identical dataset outputs.

Dataset metadata should record:
- Dataset version.
- Generator version.
- Random seed.
- Generation configuration.
- Number of shipments.
- Number of readings.
- Output formats.
- File checksums, where implemented.

### 2.5 Temperature units

The input dataset may contain Celsius and Fahrenheit readings.

The Silver layer normalizes temperature readings to Celsius before evaluation and storage.

All product temperature limits are maintained in Celsius.

## 3. Database assumptions

### 3.1 Logger information

A separate `loggers` table is not required in Version 1 because each logger belongs to exactly one shipment and is not independently managed.

The `logger_id` is stored in the `shipments` table.

### 3.2 Excursion records

Excursions are derived from validated temperature readings by the processing pipeline.

The `excursions` table stores detected events rather than storing a separate event record for every out-of-range reading.

The following excursion-calculation decisions remain for the pipeline implementation phase:
- How excursion start and end times are determined.
- How duration is calculated from five-minute readings.
- How missing readings and gaps affect exposure duration.
- How multiple excursion events are grouped.

### 3.3 Shipment summary

The `shipment_excursion_summary` table stores the latest processed shipment-level metrics.

It includes metrics such as:
- Total readings.
- Number of excursions.
- Total time out of range.
- Peak temperature.
- Mean Kinetic Temperature (MKT).
- Product-rule evaluation status (`PASS`, `FAIL`, or `NOT_EVALUATED`), calculated deterministically by the Python pipeline. `NOT_EVALUATED` means the required data was missing or invalid, so evaluation could not be performed reliably.

Historical processing runs are not maintained in this table in Version 1.
The `processed_at` value does not provide complete processing-run history. Durable pipeline execution history, including run status, configuration version, and execution timestamps, remains a future design consideration.

The following Gold metric definitions must be finalized during pipeline implementation:
- The exact meaning of peak temperature.
- The MKT formula, input readings, units, and rounding policy.

### 3.4 Product stability information

The `products` table stores basic operating temperature limits.

Machine-readable product-specific excursion rules will initially reside in structured Python configuration and be applied by the pipeline for deterministic evaluation. No `product_stability_rules` table is used in Version 1. The five fictional vaccine stability sheets are planned human-readable reference documents for QA users and RAG evidence; supporting SOP documents are also retrieved through RAG. The product data and rules are synthetic and are not real medical guidance. Keep the sheets consistent with the configuration, preferably by generating them from it or validating their values against it. Moving rules into PostgreSQL may be considered later if application-based administrative editing becomes necessary.

### 3.5 Documents and chunks

Original SOP documents and the five fictional product stability reference sheets are planned as human-readable files for QA users and RAG retrieval.

The database stores their metadata in `documents` and extracted chunks in `document_chunks`.

Each chunk retains a document reference and section or page reference to support citations.

### 3.6 Agent execution history

Each AI investigation is stored as an `agent_runs` record.

Individual tool calls are stored in `agent_tool_calls`, including their input, output, execution status, and sequence.

This allows the application to display the agent's execution trace.

### 3.7 Disposition and approval

An AI-generated recommendation is stored in `dispositions`.

The final human decision is stored separately in `approvals`.

The approval record must identify the approving user, decision, final action, and decision time.

### 3.8 Audit history

Important application actions, including AI investigations and QA decisions, must be recorded in `audit_log`.

System-generated events may have a NULL user reference when no individual user initiated the action.

## 4. Architecture and implementation assumptions

1. PostgreSQL is the primary relational database.
2. pgvector is used for vector storage and similarity search.
3. React is used for the frontend.
4. FastAPI is used for backend APIs.
5. The data pipeline is implemented in Python.
6. Raw uploaded files are initially stored in local filesystem storage.
7. The backend coordinates pipeline execution and AI agent interactions.
8. The LLM runtime is planned to use Ollama, subject to hardware and performance testing.
9. Docker Compose is used to run the application services together.
10. Authentication and role-based authorization are enforced by the backend.

## 5. Open decisions

The following details remain to be finalized during implementation:

| Decision | Current direction |
|---|---|
| LLM model | Select after hardware testing |
| Embedding model | Select before creating vector columns |
| Vector dimensions | Determined by embedding model |
| Excursion start/end determination | Define in pipeline design |
| Duration calculation from five-minute readings | Define in pipeline design |
| Missing readings and gaps' effect on exposure duration | Define in pipeline design |
| Grouping multiple excursion events | Define in pipeline design |
| Peak temperature definition | Define in pipeline design |
| MKT formula, inputs, units, and rounding | Define in pipeline design |
| Missing reading handling | Define in data-quality and pipeline design |
| Duplicate reading handling | Define in pipeline design |
| Data-quality check execution history | Refine during implementation |
| Dataset file organization | Finalize before generator implementation |
| Historical shipment summaries | Not required for Version 1 |

## 6. Change management

Any change to these assumptions that affects the database, data pipeline, business workflow, or API contracts must be reflected in the relevant design document.

Changes to important architectural decisions should also be recorded as Architecture Decision Records (ADRs).
