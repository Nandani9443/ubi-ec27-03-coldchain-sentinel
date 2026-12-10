# ColdChain Sentinel
## High-Level Design (HLD)

**Document Version:** 0.1  
**Status:** Draft – Subject to changes  
**Date:** 2 December 2026

---

## 1. Project Overview

ColdChain Sentinel is a vaccine cold-chain monitoring and temperature excursion analysis system.

The system processes temperature logger data collected during vaccine transportation, identifies temperature excursions, calculates shipment-level metrics, and assists Quality Assurance (QA) teams in making evidence-based shipment disposition decisions.

The system uses an AI-powered assistant to analyze shipment information alongside Standard Operating Procedures (SOPs) and vaccine product stability documents.

The AI assistant can recommend a disposition, but the final decision must always be made by an authorized human QA approver.

## 2. Project Objectives

- Generate and process synthetic temperature logger datasets.
- Monitor temperature conditions across vaccine shipments.
- Identify and analyze temperature excursions.
- Calculate shipment-level temperature metrics.
- Provide a dashboard for shipment monitoring.
- Use RAG to retrieve relevant SOP and product stability information.
- Generate AI-assisted disposition recommendations.
- Maintain human approval and a complete audit trail.

## 3. Proposed System Architecture

The application will consist of the following major components:

1. Frontend Layer
2. Backend Layer
3. Data Engineering Layer
4. Database and Storage Layer
5. AI and RAG Layer

### 3.1 Architecture Diagram

```mermaid
flowchart TD
    U["Users"]
    FE["React Frontend"]
    API["FastAPI Backend"]

    UP["File Upload"]
    BR["Bronze: Raw CSV / JSON"]
    SIL["Silver: Cleaned and Validated Data"]
    CFG["Structured Python product-rule configuration"]
    GOLD["Gold: Shipment Metrics and Product-Rule PASS / FAIL / NOT_EVALUATED"]

    DB[("PostgreSQL + pgvector")]

    AG["Disposition Agent: interprets evidence and drafts recommendation"]
    RAG["RAG Document Retrieval"]
    DOC["SOPs and five fictional product stability sheets"]
    LLM["LLM via Ollama (proposed)"]

    U --> FE
    FE <--> API

    API --> UP
    UP --> BR
    BR --> SIL
    SIL --> GOLD
    CFG --> GOLD
    GOLD --> DB

    API <--> DB
    API --> AG
    DB -->|calculated metrics and product limits| AG
    AG -->|draft recommendation and tool trace| DB
    AG --> RAG
    DOC --> RAG
    RAG --> LLM
    AG --> LLM
    AG --> API
```

*Note: This is a conceptual architecture. Component interactions and deployment details will be refined during implementation.*

## 4. Component Description

### 4.1 Frontend – React

The frontend provides the user interface for the application.

Responsibilities:
- Display shipment monitoring dashboard.
- Allow logistics coordinators to upload logger files.
- Display shipment details and temperature excursions.
- Provide an AI assistant interface.
- Display disposition recommendations.
- Allow authorized QA approvers to approve or override recommendations.

### 4.2 Backend – FastAPI

FastAPI is the Python web framework used to develop the application's backend APIs.

Responsibilities:
- Handle requests from the frontend.
- Validate uploaded files and user inputs.
- Coordinate data processing.
- Register and coordinate pipeline jobs, and expose their execution status and results.
- Retrieve shipment information from PostgreSQL.
- Manage business rules and user permissions.
- Communicate with the AI agent.
- Enforce QA approval requirements.
- Maintain audit records.

### 4.3 Data Engineering Pipeline – Python

The data pipeline processes temperature logger data using a Bronze–Silver–Gold architecture.

**Bronze Layer**
- Stores original generated CSV and JSON files.
- Preserves raw data without modification.

**Silver Layer**
- Cleans and validates temperature readings.
- Normalizes temperature units.
- Handles duplicate and missing readings.
- Validates timestamps and shipment information.
- Identifies invalid records.

**Gold Layer**
- Calculates shipment-level metrics.
- Calculates cumulative excursion duration.
- Calculates excursion event counts.
- Calculates minimum, maximum and peak temperatures.
- Calculates Mean Kinetic Temperature (MKT).
- Detects and groups excursions using product-specific temperature limits and configured excursion rules.
- Calculates the product-rule evaluation result and stores it in the Gold shipment excursion summary: `PASS` when evaluated rules pass, `FAIL` when evaluated rules fail, or `NOT_EVALUATED` when missing or invalid data prevents reliable evaluation.

Machine-readable product-specific excursion rules will initially be maintained in structured Python configuration. All product data and rules are fictional and synthetic, not real medical guidance. The five human-readable fictional product stability sheets will support QA review and RAG retrieval; their values will be kept consistent with the structured configuration, preferably by generating the sheets from it or validating them against it.

### 4.4 Database and Storage

**PostgreSQL** will be used as the relational database.

Proposed information to store:
- Vaccine product details.
- Shipment information.
- Cleaned logger readings.
- Detected excursions.
- Shipment-level metrics.
- Users and roles.
- Disposition recommendations.
- QA approvals.
- Audit logs.

**pgvector** will be used as a PostgreSQL extension for storing and retrieving document embeddings for semantic search.

Raw Bronze files will initially be stored in the local project filesystem.

### 4.5 AI and RAG Layer

The AI layer will assist QA analysts in investigating temperature excursions.

**RAG responsibilities:**
- Retrieve relevant SOP sections.
- Retrieve relevant sections from five human-readable fictional vaccine stability sheets.
- Use product-specific metadata to retrieve applicable documents.
- Provide relevant evidence to the language model.
- Support answers with document citations.

**Disposition Agent responsibilities:**
- Retrieve calculated shipment metrics and product limits from the database.
- Retrieve relevant SOP and product stability evidence through RAG.
- Interpret the combined calculated results and retrieved evidence, and explain its findings with document citations.
- Draft a `RELEASE`, `QUARANTINE` or `REJECT` recommendation with supporting reasoning.
- Record the draft recommendation and tool-call trace.

The agent must not replace deterministic pipeline calculations or independently finalize shipment disposition. An authorized human QA approver must review the draft and evidence, then approve or override the recommendation through backend-enforced authorization. Decisions and overrides must be recorded in the audit log.

### 4.6 LLM Runtime

Ollama is the proposed local LLM runtime.

It will be evaluated during implementation based on:
- Available hardware.
- Model performance.
- Response quality.
- Resource requirements.

The final model and runtime choice may change.

## 5. End-to-End Business Workflow

1. A logistics coordinator uploads temperature logger data.
2. The backend validates the uploaded file and saves the original file in Bronze storage.
3. The Python data pipeline processes the uploaded data.
4. Cleaned readings are stored in the Silver layer.
5. The pipeline detects and groups excursions, calculates shipment metrics, applies deterministic product-specific rules, and stores `PASS`, `FAIL`, or `NOT_EVALUATED` in the Gold shipment summary.
6. Processed information is stored in PostgreSQL.
7. The dashboard displays shipment conditions and alerts.
8. A QA analyst requests an AI-assisted shipment investigation.
9. The disposition agent retrieves calculated metrics and product limits, searches relevant SOP and stability sheets through RAG, and interprets the combined evidence.
10. The agent drafts a cited disposition recommendation with supporting reasoning; it does not recalculate pipeline metrics or finalize the disposition.
11. The draft remains pending until an authorized QA approver reviews the recommendation and evidence.
12. The approver approves or overrides the recommendation through backend-enforced authorization.
13. The final decision and related actions are recorded in the audit log.

## 6. Proposed Technology Stack

| Component | Proposed Technology |
|---|---|
| Frontend | React |
| Backend | Python FastAPI |
| Data Processing | Python, Pandas |
| Database | PostgreSQL |
| Vector Search | pgvector |
| LLM Runtime | Ollama |
| AI/RAG Framework | To be evaluated |
| Containerization | Docker |
| Service Management | Docker Compose |
| Version Control | Git and GitHub |
| CI/CD | GitHub Actions |

## 7. Proposed Data Storage Structure

Bronze storage is organized by dataset version, random seed, and generation profile (`sample` or `full`). Silver and Gold are planned for processed outputs and are not yet implemented:

```text
data/
├── bronze/
│   └── v1.0.0/
│       └── seed_42/
│           └── sample/
│               ├── products/
│               │   ├── products.csv
│               │   └── products.json
│               ├── shipments/
│               │   ├── shipments.csv
│               │   └── shipments.json
│               ├── temperature_readings/
│               │   ├── temperature_readings.csv
│               │   └── temperature_readings.json
│               └── dataset_metadata.json
│
├── silver/
│   └── processed_readings/
│
└── gold/
    └── shipment_summaries/
```

The dataset generator exports products, shipments, and temperature readings in both CSV and standard JSON (valid JSON array) formats, alongside `dataset_metadata.json`.

Each reading contains a shipment identifier to associate it with the correct shipment.

The original Bronze files remain unchanged.

## 8. Proposed Application Security

- User authentication will be required for protected application endpoints.
- Role-Based Access Control (RBAC) will distinguish logistics coordinators, QA analysts and QA approvers.
- Only authorized QA approvers can finalize disposition decisions.
- The backend will enforce approval permissions.
- Every disposition decision and override must be recorded.
- Application credentials and API keys must not be committed to GitHub.

## 9. Deployment Approach

Docker Compose is proposed to manage the application's services.

The initial application may include:
- React frontend.
- FastAPI backend.
- PostgreSQL database.
- Supporting AI and data-processing services as required.

The exact container configuration will be finalized during implementation.

## 10. Initial Architecture Decisions

| Decision | Proposed Approach | Status |
|---|---|---|
| Raw file storage | Local filesystem | Proposed |
| Dataset organization | Versioned and seeded Bronze folders with CSV and standard JSON files | Confirmed |
| Database | PostgreSQL | Accepted |
| Vector search | pgvector | Accepted |
| Backend | FastAPI | Accepted |
| Data processing | Separate Python pipeline | Accepted |
| Pipeline triggering | Backend-coordinated processing job | Accepted |
| LLM runtime | Ollama | Proposed |
| Human approval | Backend-enforced QA approval | Required |
| Deployment | Docker Compose | Proposed |

## 11. Assumptions and Open Questions

The following decisions may be refined during development:

1. Exact mechanism for triggering and monitoring pipeline jobs.
2. Final raw and processed data storage structure.
3. Whether to use Pandas chunk processing or another approach for large datasets.
4. Final LLM model and runtime.
5. Exact database schema and entity relationships.
6. Authentication implementation.
7. Detailed AI agent tools and execution workflow.
8. Final deployment configuration.
9. Exact excursion start/end, duration, gap-handling, and event-grouping rules.
10. Peak-temperature meaning and MKT calculation inputs, formula, units, and rounding.
11. Whether durable pipeline execution history (run status, configuration version, and execution timestamps) is needed beyond the latest summary timestamp.

## 12. Document Change History

| Version | Date | Description |
|---|---|---|
| 0.1 | 2 December 2026 | Initial proposed architecture and system design |

---

**Document Status:** Draft. This document will be updated as implementation progresses. The final HLD must accurately reflect the architecture actually implemented and tested.
