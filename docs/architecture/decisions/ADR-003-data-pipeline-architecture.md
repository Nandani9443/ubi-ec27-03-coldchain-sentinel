# ADR-003: Data Pipeline Architecture

**Status:** Accepted

## Context

ColdChain Sentinel must preserve incoming synthetic or uploaded CSV and JSON logger files, validate readings, normalize Celsius and Fahrenheit values, identify data-quality issues, and produce shipment-level excursion metrics. The HLD proposes a Bronze–Silver–Gold pipeline: raw files in Bronze, cleaned and validated readings in Silver, and shipment summaries in Gold. The ERD includes logger readings, excursions, shipment excursion summaries, and data-quality checks.

The repository implements a seeded Python generator that writes reproducible Bronze-style sample datasets and supports a larger full profile. It does not yet implement file ingestion, Silver or Gold processing, persistence of processing results, or FastAPI coordination of pipeline jobs.

## Decision

Use a separate Python data-processing pipeline with Bronze → Silver → Gold stages, coordinated by FastAPI. Bronze preserves the original uploaded files unchanged, along with ingestion metadata such as source filename, upload time, and checksum. Silver validates readings, normalizes units to Celsius, handles duplicates and missing readings according to defined rules, and records quality results. Gold derives shipment-level excursion events and summaries, including time out of range, peak temperature, Mean Kinetic Temperature (MKT), and product-rule status. Excursion detection applies product-specific temperature limits and configured excursion rules; an out-of-range reading alone does not determine the final QA disposition, which is informed by SOP and product stability evidence and requires authorized human approval. The stages and coordination are planned architecture; only synthetic Bronze dataset generation currently exists.

Heavy or long-running processing must not execute inside API request handlers. The API should register or coordinate processing and expose its status and results, while processing runs outside the request-response path. The specific job execution mechanism remains to be designed; this ADR does not select or claim an implemented queue or scheduler.

## Alternatives considered

- **Process files synchronously inside API handlers:** Fewer moving parts initially, but large datasets can make requests slow or time out, couple API availability to processing load, and complicate retries.
- **Keep only a flat raw-data store and calculate metrics on demand:** Simpler initial storage, but mixes source preservation with transformation and makes validated, reusable shipment summaries harder to serve consistently.

## Consequences

**Positive**

- Preserved Bronze inputs provide a reproducible source for reprocessing and investigation.
- Silver makes unit normalization and data-quality handling explicit before evaluation.
- Gold separates business-ready shipment metrics from raw readings and gives the dashboard and disposition workflow a stable summary to consume.
- Separate processing reduces request latency and allows pipeline retries and workload management to be addressed independently of API traffic.

**Negative**

- Multiple stages require clear schemas, lineage, validation rules, and operational visibility.
- Processing status, failures, and retry behavior must be designed and surfaced to users.
- Persisting raw, cleaned, and summary data increases storage and requires consistency rules when a shipment is reprocessed.
- Excursion grouping, missing and duplicate reading behavior, and product-specific pass/fail rules need precise definitions before results can be relied upon.

## Rationale

The three-layer model follows the HLD and distinguishes immutable source evidence from validated measurements and application-ready metrics. That separation supports traceability and repeatable analysis while keeping computation away from latency-sensitive API requests. The existing generator is a useful source for Bronze data, but it does not establish that the rest of the pipeline has been built.
