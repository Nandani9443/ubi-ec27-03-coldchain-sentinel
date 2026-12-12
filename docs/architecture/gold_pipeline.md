# Gold Pipeline Design — ColdChain Sentinel

## 1. Objective

The Gold pipeline processes validated Silver-layer data to produce shipment-level temperature excursion metrics and deterministic product-rule evaluation results.

Its responsibilities are:

- Detect high- and low-temperature excursions.
- Calculate excursion start times, end times and durations.
- Calculate cumulative excursion duration.
- Calculate Mean Kinetic Temperature (MKT).
- Evaluate shipment readings against product-specific stability rules.
- Persist excursion records, shipment summaries and data-quality findings.
- Support parameterised and idempotent execution.

Gold does not make final shipment-release decisions. Final disposition requires authorised human QA approval.

## 2. Architecture and Data Flow

This is a planned design, not implemented functionality. The current pipeline imports Bronze CSV data into Silver and persists Silver validation and reading-gap checks. No Gold calculation or persistence code was found. The ORM and initial migration define the proposed Gold tables, but their existence does not mean Gold processing is implemented.

```text
Bronze Dataset
      |
      v
Silver Layer (PostgreSQL)
      |
      v
Gold Pipeline
      |
      +--> Excursion Detection
      |
      +--> Duration Calculation
      |
      +--> Gap and Data Quality Evaluation
      |
      +--> MKT Calculation
      |
      +--> Product Rule Evaluation
      |
      v
Gold Tables (PostgreSQL)
      |
      v
Backend API
      |
      +--> Dashboard
      |
      +--> AI / RAG Agent
      |
      +--> QA Review and Approval
```

## 3. Input Data

The Gold pipeline reads validated and normalised data from PostgreSQL.

### Required source tables

**products**
- product_id
- product_name
- min_temperature_c
- max_temperature_c

**shipments**
- `shipment_id`
- product_id
- logger_id
- lane
- carrier
- dispatch_time
- delivery_time

**logger_readings**
- reading_id
- `shipment_id`
- `recorded_at`
- temperature_celsius
- source_temperature
- source_unit

**data_quality_checks**
- Existing persisted Silver-layer data-quality results, including reading-gap findings.

The implementation must verify actual ORM models and database column names before using them.

## 4. Product Stability Configuration

The machine-readable product stability rules are maintained in `config/product_stability_rules.json` and loaded through the reusable `coldchain_sentinel.product_stability` configuration module. The loader validates file structure, product identities, temperature boundaries and bands, duration limits, and applicability scopes; it does not perform Gold calculations. The existing generator configuration remains separate and does not contain the complete stability bands and duration rules. No `product_stability_rules` database table is included in Version 1.

The configuration should contain, for each product:

- Product ID.
- Normal minimum and maximum temperatures.
- Permitted low and high excursion bands.
- Maximum single-event duration.
- Maximum cumulative excursion duration.
- Cumulative calculation policy.
- Boundary inclusivity rules.

The five Markdown documents in docs/stability/ are the human-readable documentation. Configuration values must remain consistent with those documents and the basic product limits in the database. The current stability sheets identify their bands and duration limits as fictional project assumptions, not real pharmaceutical guidance or assignment-mandated values.

The Gold implementation must load and validate configuration before processing. Missing, malformed, or contradictory rules must not silently produce PASS.

## 5. Excursion Detection

### 5.1 Normal temperature range

For each shipment, retrieve its product-specific normal temperature range.

A reading is:

- Normal when it falls within the inclusive normal range.
- A high excursion when it exceeds the normal maximum.
- A low excursion when it falls below the normal minimum.

A reading exactly equal to either normal boundary is considered normal.

### 5.2 Event grouping

The approved design distinguishes directional reporting events from continuous out-of-range episodes:

- Report high and low excursion segments as separate directional events.
- Consecutive readings outside the normal range form one continuous episode, regardless of whether the direction changes.
- A direct HIGH-to-LOW or LOW-to-HIGH transition ends one directional event and starts the other, but does not end the continuous episode or reset its single-event duration timer.
- A reading back inside the inclusive normal range ends the episode. A later out-of-range reading begins a new episode.
- Evaluate the configured maximum single-event duration against the continuous episode, not each directional segment.
- Calculate cumulative duration across distinct episodes using the configured product cumulative policy.

A gap greater than 15 minutes ends the current episode at its last observed out-of-range reading as specified in Section 7.

### 5.3 Permitted excursion bands

A valid Silver reading outside the normal range must also be compared with the product's permitted excursion bands.

Classify valid readings as:

- Normal.
- Permitted low excursion.
- Permitted high excursion.
- Outside permitted excursion bands.

A valid reading outside all permitted bands is a product-rule failure. A reading rejected by Silver's physical validation is not a valid Gold measurement; use its data-quality evidence and do not treat it as a confirmed product-rule failure. This distinction matters for UltraCold-Delta: its normal minimum is -80°C, equal to Silver's physical lower bound, and it has no permitted low band. A rejected raw reading below -80°C is incomplete evidence and may require `NOT_EVALUATED`, as stated in the stability documents.

## 6. Excursion Duration Calculation

For a completed continuous episode, duration is elapsed time from the first out-of-range reading to the first subsequent normal reading. A direct high/low direction change does not reset the episode timer.

When a gap greater than 15 minutes ends an episode, use the timestamp of the last observed out-of-range reading as the episode end and calculate elapsed time only through that observation. Do not assume exposure across the gap.

If available readings end while still out of range, mark the episode INCOMPLETE. Do not fabricate an end time or duration; both remain NULL at episode level. The episode start remains the first out-of-range reading timestamp.

## 7. Reading Gap Handling

Silver is responsible for detecting and persisting per-shipment gaps greater than 15 minutes. Gold reuses Silver's reading_gap_detection findings together with ordered reading timestamps to associate affected intervals with episodes. Silver gap examples may be capped, so Gold may inspect adjacent timestamps to locate the interval, but must not create duplicate Gold gap data-quality records.

For an episode affected by a gap greater than 15 minutes:

- Mark the episode GAP_AFFECTED.
- End it at the last observed out-of-range reading before the gap.
- Calculate elapsed duration only through that observed timestamp; do not assume exposure across the gap.
- If a later reading is out of range, treat it as a new episode because continuity across the gap is unknown.

A gap during normal observations remains a Silver data-quality finding and must not stop Gold processing. Missing evidence that could change product-rule evaluation must not result in PASS; a definitive failure independently established by valid observations may still be reported.

## 8. MKT Calculation

Mean Kinetic Temperature (MKT) is calculated using the approved Arrhenius-based time-weighted equation:

\[
MKT_C =
\frac{-E_a/R}
{\ln\left(
\frac{\sum_i w_i e^{-E_a/(R T_{i,K})}}{\sum_i w_i}
\right)}
- 273.15
\]

Where:

- \(E_a = 83.144\) kJ/mol.
- \(R = 0.0083144\) kJ/mol/K.
- \(T_{i,K} = T_{i,C} + 273.15\); convert normalized Celsius readings to Kelvin before calculation.
- \(w_i\) is the approved time weight for each observation.

Do not interpolate missing temperatures. Identify incomplete observation coverage using Silver gap findings and the available reading timestamps. If readings or coverage are insufficient for a reliable calculation, return NOT_EVALUATED, persist no fabricated numeric metric, and record an insufficient-MKT data-quality finding. The summary's nullable mkt_celsius field can remain NULL; do not conflate MKT evaluation status with product_rule_status.

Display a calculated MKT result in Celsius rounded to two decimal places. MKT is a supporting thermal metric and does not independently determine QA disposition.

## 9. Product Rule Evaluation

Gold evaluates each shipment against its product-specific rules.

### 9.1 Rules

For each shipment:

1. Classify valid readings against the product's normal range and permitted directional bands.
2. Preserve high and low segments as separate directional reporting events and associate them with their continuous episode.
3. Evaluate the configured maximum single-event duration against the continuous episode, including direct high/low transitions within it.
4. Calculate cumulative duration across distinct continuous episodes according to that product's configured cumulative scope.
5. Determine whether the evidence is sufficient for reliable product-rule evaluation.

An in-range reading closes an episode. A later out-of-range reading begins a distinct episode. Gap handling follows Section 7.

### 9.2 Status values

The existing database design uses three product-rule statuses:

| Status | Meaning |
|---|---|
| PASS | Available evidence satisfies the configured product rules. |
| FAIL | Observed evidence violates at least one product rule. |
| `NOT_EVALUATED` | Missing, incomplete or unreliable evidence prevents a reliable decision. |

An excursion within its permitted temperature band and duration allowance does not automatically mean FAIL.

Duration equal to the configured maximum is permitted. Duration exceeding the maximum results in FAIL.

A reading outside the permitted excursion bands results in FAIL.

When a known failure is established, it must not be hidden by an unrelated data-quality warning.

When there is no established failure but missing evidence could affect the result, use `NOT_EVALUATED` rather than PASS.

## 10. Gold Output Tables

The following is the proposed Gold persistence design. It is not implemented in the current ORM or migration.

### 10.1 excursion_episodes

Add a proposed episode-level table with:

- episode_id: primary key.
- shipment_id: foreign key to shipments.
- start_time: first out-of-range reading timestamp, NOT NULL.
- end_time: first subsequent normal timestamp for a completed episode; the last observed out-of-range timestamp when a gap ends it; NULL for an INCOMPLETE episode.
- duration_minutes: elapsed episode duration under Section 6; NULL for an INCOMPLETE episode.
- episode_status: COMPLETE, GAP_AFFECTED, or INCOMPLETE.

A COMPLETE episode has an observed normal recovery. A GAP_AFFECTED episode ends at the last observed out-of-range timestamp before a greater-than-15-minute gap and excludes the unobserved gap. An INCOMPLETE episode is still out of range when available readings end and has NULL end_time and duration_minutes.

### 10.2 excursions

Keep one directional event row per HIGH or LOW segment for reporting. Add an episode_id foreign key to excursion_episodes so one continuous episode can contain multiple directional rows.

Preserve for each directional event:

- Start and end timestamps for the directional segment.
- Minimum and maximum observed temperatures within that segment.
- Excursion type (HIGH or LOW).

The continuous episode duration is stored on excursion_episodes and is the duration used for the maximum single-event rule. Do not use a directional row's duration as the episode duration. The current excursions table requires end_time and duration_minutes to be NOT NULL; the proposed schema must permit missing values for an open directional segment linked to an INCOMPLETE episode, rather than fabricating a recovery time or duration.

### 10.3 shipment_excursion_summary

Persist one latest summary per shipment using the existing summary fields.

excursion_count is the number of continuous episodes. Directional event count can be derived by counting linked excursions; add a separate summary field only if a consumer requires it.

The peak_temperature_c and mkt_celsius fields remain nullable. MKT insufficiency is represented by a NULL metric and an insufficient-MKT data-quality finding, not by overloading product_rule_status.

### 10.4 data_quality_checks

Reuse the existing table for Gold-specific findings, including INCOMPLETE_EXCURSION when an episode remains out of range at the end of available readings. Reuse Silver's reading_gap_detection finding for gaps; do not create duplicate Gold gap findings. Silver currently writes validation checks and per-shipment gap checks, but no Gold DQ implementation exists.

The table has shipment_id, check_name, check_status, failed_records_count, JSONB details, and checked_at. Its allowed check_status values are PASS, FAIL, and WARN. It has no pipeline-run foreign key or uniqueness constraint, so Gold DQ identity and idempotent persistence must use the existing design's fingerprint/upsert approach or another approved implementation policy; durable run history remains future work.

## 11. Idempotency and Transaction Management

Gold must support safe reruns. Running the same input readings and configuration must not change resulting values or create duplicate excursion, summary, or data-quality records.

The current schema provides a unique event key on (`shipment_id`, start_time, end_time, excursion_type) and a unique summary per shipment. These constraints prevent identical event-key or summary duplicates but do not remove stale excursion rows when recalculation changes an event boundary. `data_quality_checks` has no uniqueness constraint.

Requirements and decisions to settle:

- Define how event identity and stale events are reconciled when a shipment is recalculated with changed readings or rules; the existing event key is based on calculated start/end/type.
- Enforce existing database uniqueness constraints.
- Update or replace the affected shipment's Gold outputs atomically. Define transaction scope and ensure a filtered run cannot alter unselected shipments.
- Persist summary, excursions, and related DQ results consistently.
- Define the Gold DQ deduplication/upsert key; the Silver fingerprint-based behavior is not a Gold implementation.

A rerun with changed source data or product configuration must not silently retain stale results. `processed_at` is only the latest summary timestamp, not durable processing-run history. Run status, configuration version, and execution timestamps remain a future design consideration; the current schema has no pipeline-run table.

## 12. Pipeline Parameterisation

Filtering is a proposed capability; no Gold filtering implementation was found. The pipeline should support optional filtering by:

- Start date and end date, with the timestamp field, timezone, and inclusive/exclusive boundary semantics to be decided before implementation.
- Shipment IDs.
- Product IDs.

When no filters are supplied, process all eligible shipments. Define whether date filters select shipments by dispatch/delivery or readings by `recorded_at`; the existing architecture does not specify this. Filtered runs must leave unselected shipment outputs unchanged.

## 13. Error Handling

The pipeline must distinguish between shipment-level and pipeline-level errors.

Shipment-level errors:
- Missing product configuration.
- Insufficient readings.
- Invalid or incomplete evidence.
- MKT calculation failure for a particular shipment.

These should be recorded and should not automatically stop processing other eligible shipments.

Pipeline-level errors:
- Database unavailable.
- Migration/schema mismatch.
- Invalid global configuration.
- Transaction or infrastructure failure.

These may stop the pipeline because reliable processing cannot continue.

All failures must be logged with sufficient context for troubleshooting.

## 14. Testing Strategy

No Gold-specific implementation tests were found. The following is a proposed test plan, not evidence of existing coverage.

### 14.1 Excursion detection

Test:

- All-normal readings.
- Consecutive high readings and consecutive low readings.
- A direct high-to-low transition remains one continuous episode but produces separate directional events.
- Returning to normal closes the episode; a later excursion creates a new episode.
- Multiple distinct episodes and their cumulative duration.
- Temperature exactly at normal boundaries.
- Temperature outside permitted excursion bands.
- Directional-event minimum and maximum observed temperatures.

### 14.2 Duration calculation

Test:

- Duration from the first out-of-range reading to the first subsequent normal reading.
- A direction change does not reset the single-event duration timer.
- Duration equal to and exceeding the configured episode limit.
- An episode ending at a gap uses the last observed out-of-range timestamp and excludes the gap interval.
- An episode still out of range at end of available data is INCOMPLETE with no end time or duration.
- Cumulative duration sums distinct episodes under the configured product scope.

### 14.3 Gap handling

Test:

- Exactly 15-minute gap and gap greater than 15 minutes.
- Gap during normal observations and during an out-of-range episode.
- GAP_AFFECTED episode end timestamp/duration use the last observed out-of-range reading.
- No Gold duplicate gap DQ is created; the Silver finding is reused.
- Gold creates INCOMPLETE_EXCURSION only for an episode still out of range when available data ends.
- Processing unaffected shipments when one shipment has a gap.

### 14.4 Product-rule evaluation

Test:

- PASS.
- FAIL due to single-event duration.
- FAIL due to cumulative duration.
- FAIL due to excursion outside permitted bands.
- `NOT_EVALUATED` due to incomplete evidence.
- Missing product configuration.

### 14.5 MKT

Test:

- Constant-temperature and varying-temperature observations using the approved constants and time weights.
- Celsius-to-Kelvin input conversion and Celsius output.
- No interpolation across missing temperatures.
- Incomplete observation coverage is identified.
- Insufficient data returns NOT_EVALUATED and persists no fabricated numeric MKT.
- Display rounding to two decimal places in Celsius.

### 14.6 Persistence and reliability

Test:

- Excursion records persist correctly.
- Shipment summaries persist correctly.
- DQ findings persist correctly.
- Rerunning Gold creates no duplicates.
- Changed source data updates affected outputs.
- Filtered execution does not modify unrelated shipments.

### 14.7 Assignment acceptance criteria (unverified)

The assignment brief is not present in this repository. The following AC identifiers and targets are retained from this draft and must be checked against the assignment pack before being treated as mandatory:

- AC-02: Five hand-checked shipments with excursion metrics matching within one reading interval.
- AC-03: Gold-backed dashboard loads 500 shipments under two seconds.
- AC-05: Fahrenheit metrics agree with Celsius equivalents within 0.1°C.
- AC-07: Full application starts through Docker Compose.
- AC-08: CI runs lint and tests.
- AC-09: Backend test coverage reaches at least 60%.

Other assignment criteria involving API, authentication, RAG, and QA approval must be verified against the assignment brief and in their respective components.

## 15. Implementation Sequence

Implement incrementally.

**G1 — Excursion detection**
- Read Silver data.
- Apply product normal ranges and excursion bands.
- Group high/low events.
- Calculate event durations.
- Add focused unit tests.

**G2 — Gap and uncertainty handling**
- Integrate Silver DQ results.
- Handle gaps and incomplete events.
- Add tests for affected shipments.

**G3 — MKT**
- Implement configurable Arrhenius-based calculation.
- Apply interval weighting.
- Add numerical and unit-equivalence tests.

**G4 ? Product-rule evaluation**
- Load and validate structured Python product-rule configuration aligned with the five stability sheets; exact module location and validation approach remain to be defined.
- Calculate single-event and cumulative exposure.
- Produce PASS, FAIL or `NOT_EVALUATED`.

**G5 — Gold persistence**
- Persist excursions and shipment summaries.
- Persist Gold DQ results.
- Implement transaction handling and idempotent reruns.

**G6 — Integration and verification**
- Run against the sample dataset.
- Verify hand-calculated shipments.
- Test filtered runs and reruns.
- Run full CI tests.
- Record evidence against the assignment acceptance criteria.

## 16. Important Design Principles

1. Gold calculations must be deterministic.
2. Product rules must come from validated machine-readable configuration.
3. Silver physical validation currently accepts normalized temperatures from -80°C to 60°C; keep that validation separate from product-specific stability limits.
4. Missing temperatures must never be invented.
5. Missing evidence must not silently produce PASS.
6. Gold product-rule status is separate from QA disposition.
7. No shipment status may change without an authorised approval record.
8. Use existing tables and architecture wherever possible.
9. Avoid unnecessary schema and pipeline redesign.
10. Every important calculation must have an automated test and demonstrable evidence.

---

**Document status:** Proposed technical design. The approved duration, gap, episode, and MKT rules require implementation in ORM models and migrations before Gold persistence can run.
