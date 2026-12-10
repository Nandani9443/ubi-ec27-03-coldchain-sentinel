# ColdChain Sentinel — Entity Relationship Diagram

**Version:** 0.1  
**Status:** Draft  
**Date:** 2 December 2026

## 1. Overview

The database uses PostgreSQL to store shipment information, temperature readings, detected excursions, shipment-level metrics, user information, AI investigation records, QA decisions, audit logs, and document metadata for RAG.

The design contains 14 tables:

| # | Table | Purpose |
|---|---|---|
| 1 | products | Vaccine product details and basic temperature limits |
| 2 | shipments | Shipment information and assigned logger |
| 3 | logger_readings | Temperature readings associated with shipments |
| 4 | excursions | Detected out-of-range temperature events |
| 5 | shipment_excursion_summary | Gold-level shipment metrics and product-rule evaluation status |
| 6 | data_quality_checks | Data validation results |
| 7 | users | Application users and roles |
| 8 | agent_runs | Individual AI investigation executions |
| 9 | agent_tool_calls | Tool-call traces for agent executions |
| 10 | dispositions | AI-generated disposition recommendations |
| 11 | approvals | Final human QA decisions |
| 12 | audit_log | History of important system actions |
| 13 | documents | SOP and product stability document metadata |
| 14 | document_chunks | Chunked document content and embeddings |

## 2. Entity Relationship Diagram

```mermaid
erDiagram
    PRODUCTS ||--o{ SHIPMENTS : contains
    SHIPMENTS ||--o{ LOGGER_READINGS : has
    SHIPMENTS ||--o{ EXCURSIONS : experiences
    SHIPMENTS ||--o| SHIPMENT_EXCURSION_SUMMARY : summarized_by
    SHIPMENTS ||--o{ DATA_QUALITY_CHECKS : evaluated_by

    USERS ||--o{ AGENT_RUNS : initiates
    SHIPMENTS ||--o{ AGENT_RUNS : investigated_in
    AGENT_RUNS ||--o{ AGENT_TOOL_CALLS : executes
    AGENT_RUNS ||--o| DISPOSITIONS : generates
    SHIPMENTS ||--o{ DISPOSITIONS : receives
    DISPOSITIONS ||--o| APPROVALS : reviewed_by
    USERS ||--o{ APPROVALS : approves
    USERS o|--o{ AUDIT_LOG : performs

    PRODUCTS o|--o{ DOCUMENTS : documented_by
    DOCUMENTS ||--o{ DOCUMENT_CHUNKS : contains

    PRODUCTS {
        int product_id PK
        varchar product_name UK
        numeric min_temperature_c
        numeric max_temperature_c
        text description
        timestamptz created_at
    }

    SHIPMENTS {
        varchar shipment_id PK
        int product_id FK
        varchar logger_id UK
        varchar lane
        varchar carrier
        varchar origin
        varchar destination
        timestamptz dispatch_time
        timestamptz delivery_time
        timestamptz created_at
    }

    LOGGER_READINGS {
        bigint reading_id PK
        varchar shipment_id FK
        timestamptz recorded_at
        numeric source_temperature
        varchar source_unit
        numeric temperature_celsius
        text source_file_path
        varchar source_file_sha256
        bigint source_record_number
    }

    EXCURSIONS {
        bigint excursion_id PK
        varchar shipment_id FK
        timestamptz start_time
        timestamptz end_time
        numeric duration_minutes
        numeric min_temperature_c
        numeric max_temperature_c
        varchar excursion_type
    }

    SHIPMENT_EXCURSION_SUMMARY {
        bigint summary_id PK
        varchar shipment_id FK_UK
        int total_readings
        int excursion_count
        numeric total_time_out_of_range_minutes
        numeric peak_temperature_c
        numeric mkt_celsius
        varchar product_rule_status
        timestamptz processed_at
    }

    DATA_QUALITY_CHECKS {
        bigint check_id PK
        varchar shipment_id FK
        varchar check_name
        varchar check_status
        int failed_records_count
        jsonb details
        timestamptz checked_at
    }

    USERS {
        int user_id PK
        varchar name
        varchar email UK
        varchar password_hash
        varchar role
        boolean is_active
        timestamptz created_at
    }

    AGENT_RUNS {
        bigint agent_run_id PK
        varchar shipment_id FK
        int requested_by FK
        varchar status
        timestamptz started_at
        timestamptz completed_at
        text error_message
    }

    AGENT_TOOL_CALLS {
        bigint tool_call_id PK
        bigint agent_run_id FK
        int sequence_number
        varchar tool_name
        jsonb input
        jsonb output
        varchar execution_status
        timestamptz created_at
    }

    DISPOSITIONS {
        bigint disposition_id PK
        varchar shipment_id FK
        bigint agent_run_id FK_UK
        varchar recommended_action
        text reasoning
        varchar status
        timestamptz created_at
    }

    APPROVALS {
        bigint approval_id PK
        bigint disposition_id FK_UK
        int approver_id FK
        varchar decision
        varchar final_action
        text comments
        timestamptz approved_at
    }

    AUDIT_LOG {
        bigint audit_id PK
        int user_id FK
        varchar action
        varchar entity_type
        varchar entity_id
        jsonb details
        timestamptz created_at
    }

    DOCUMENTS {
        bigint document_id PK
        int product_id FK
        varchar document_name
        varchar document_type
        varchar version
        varchar file_path
        varchar checksum
        timestamptz uploaded_at
    }

    DOCUMENT_CHUNKS {
        bigint chunk_id PK
        bigint document_id FK
        int chunk_index
        text chunk_text
        varchar section_reference
        vector embedding
    }
```

## 3. Important relationship rules

1. One product can be associated with multiple shipments. Each shipment has exactly one product.
2. Each shipment has exactly one logger in Version 1. A logger is uniquely assigned to one shipment.
3. One shipment can have many temperature readings.
4. One shipment can experience zero or more excursions.
5. Each shipment has at most one current summary record in `shipment_excursion_summary`.
6. A shipment can have multiple data-quality check results.
7. A user can initiate multiple agent runs.
8. Each agent run can execute multiple tool calls.
9. An agent run can generate at most one disposition draft.
10. Each disposition can have at most one approval record in Version 1.
11. One document can contain multiple document chunks.
12. A product stability document is associated with a product. An SOP can be general and therefore need not be associated with a particular product.

## 4. Important database constraints

- Primary keys uniquely identify records.
- Foreign keys maintain referential integrity.
- `products.product_name` and `users.email` must be unique.
- `shipments.logger_id` must be unique and NOT NULL.
- `shipment_excursion_summary.shipment_id` must be unique.
- `agent_tool_calls` should have a unique `(agent_run_id, sequence_number)` combination.
- `document_chunks` should have a unique `(document_id, chunk_index)` combination.
- `dispositions.agent_run_id` and `approvals.disposition_id` should be unique.
- Product minimum temperature must be lower than maximum temperature.
- Delivery time, when present, must not precede dispatch time.
- Excursion end time must not precede excursion start time.
- `shipment_excursion_summary.product_rule_status` must be NOT NULL and restricted to `PASS`, `FAIL`, or `NOT_EVALUATED` (`NOT_EVALUATED` means missing or invalid data prevents reliable evaluation).
- Recommended actions and final actions must be restricted to `RELEASE`, `QUARANTINE`, or `REJECT`.
- User roles must be restricted to the supported application roles.
- Only authorized QA approvers can create approval records and finalize decisions.

## 5. Notes

- Temperature readings are stored in the database after the required validation and normalization process. Silver rows retain the original temperature/unit, normalized Celsius, and Bronze source path, SHA-256 checksum, and source record number. Original uploaded files remain in Bronze storage. Product, logger, lane, and carrier are derived from the referenced shipment rather than duplicated in each Silver row.
- Basic product temperature limits are maintained in the `products` table in Celsius. Deterministic machine-readable excursion rules will initially reside in structured Python configuration and be used by the pipeline for product-rule evaluation; no product-stability-rules table is introduced in this design.
- Five fictional vaccine stability sheets are planned as human-readable reference documents for QA users and RAG retrieval, alongside SOP documents. Product data and rules are fictional/synthetic and are not real medical guidance. The sheets and structured configuration must be kept consistent, preferably by generating the sheets from the configuration or validating their values against it.
- Detailed stability evidence and SOP instructions are planned to be stored as documents and retrieved through RAG. Moving machine-readable rules into PostgreSQL may be considered later if administrative editing through the application becomes necessary.
- The `embedding` column uses PostgreSQL pgvector. Its vector dimension will be selected after choosing the embedding model.
- `shipment_excursion_summary` represents the latest processed summary for a shipment. `processed_at` records the summary's processing timestamp but is not a complete processing-run history. Durable execution history, including run status, configuration version, and execution timestamps, remains a future design consideration; no pipeline-run table is included in the initial six-table implementation.
- Excursion start/end determination, duration calculation from five-minute readings, treatment of missing readings/gaps, and grouping of multiple events remain pipeline implementation decisions. Peak-temperature meaning and the MKT formula, input readings, units, and rounding policy must also be finalized in the Gold pipeline design.
- `data_quality_checks.shipment_id` may be NULL for dataset-level checks that do not belong to a single shipment.

## 6. Design status

This is the initial logical database design. Physical implementation details, exact SQL constraints, indexes, embedding dimensions, and migration scripts will be finalized during implementation.
