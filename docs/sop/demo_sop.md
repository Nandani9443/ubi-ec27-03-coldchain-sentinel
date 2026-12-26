# DEMO SOP-001: Temperature Excursion Handling Procedure

**Project:** ColdChain Sentinel  
**Document Type:** Synthetic Demonstration SOP  
**Version:** 1.0  
**Status:** Draft  
**Effective Date:** For project demonstration only

> **Important:** This is a fictional SOP created exclusively for the ColdChain Sentinel academic project. It is not an approved pharmaceutical SOP, regulatory standard, or real-world vaccine handling instruction.

## 1. Purpose

To define a consistent, auditable workflow for identifying, evaluating, reviewing, and recording temperature excursions during simulated vaccine shipments.

## 2. Scope

This procedure applies to shipments and temperature logger readings processed by the ColdChain Sentinel application.

It covers:
- Temperature logger data submission.
- Data quality validation.
- Temperature excursion evaluation.
- Shipment disposition recommendations.
- Human approval and audit recording.

## 3. Roles and Responsibilities

| Role | Responsibility |
|---|---|
| Standard User | Upload logger data, view shipment information, request disposition recommendations. |
| Approver | Review recommendations and approve or reject proposed dispositions. |
| ColdChain Sentinel | Validate data, calculate excursion metrics, generate recommendations, and maintain records. |

## 4. Procedure

### 4.1 Logger Data Submission

1. The user selects an existing shipment.
2. The user uploads its temperature logger data in CSV or JSON format.
3. The system validates the uploaded file and checks its format and contents.
4. The original file is stored in the Bronze data layer.
5. A SHA-256 checksum is generated to identify duplicate uploads.

### 4.2 Data Quality Validation

1. Silver validates required fields, timestamps, shipment/product references, numeric temperatures, units, duplicates, and the physical temperature range (-80 ?C to 60 ?C).
2. Silver normalizes accepted readings to Celsius, retains original temperature/unit and source provenance, and persists data-quality findings.
3. Silver detects and persists gaps strictly greater than 15 minutes. Gold reuses these shipment-level gap results; it does not create duplicate gap findings or infer readings across a gap.
4. Invalid or incomplete input is not silently treated as valid evidence. A failed check or incomplete coverage can result in Gold `NOT_EVALUATED` unless another validated condition conclusively establishes `FAIL`.

### 4.3 Gold Evaluation (G1?G5)

The configured product rules are maintained in `config/product_stability_rules.json`. Product bands and duration limits are **PROJECT ASSUMPTIONS ? NOT REAL PHARMACEUTICAL GUIDANCE**.

- **G1** loads and validates the product-specific normal range, permitted HIGH/LOW bands, duration limits, and cumulative scope.
- **G2** detects directional HIGH/LOW events and groups consecutive out-of-normal readings into continuous episodes. A direct HIGH-to-LOW transition remains one episode and does not reset its single-episode timer. A normal reading closes an episode at the first normal reading. A gap greater than 15 minutes closes the prior episode at its last observed out-of-range timestamp and marks it `GAP_AFFECTED`; later out-of-range readings start a new episode. An episode still out of range at the end of available readings is `INCOMPLETE`, with no fabricated end timestamp or duration.
- **G3** calculates duration per continuous episode and cumulative exposure using the configured product scope. A shared HIGH + LOW policy counts an episode once. A HIGH-only policy counts only supported HIGH exposure. Current G3 raises an unsupported-attribution error when one continuous episode contains both HIGH and LOW events; Gold does not silently persist a new evaluation for that input. The single-event limit applies to one continuous episode; cumulative duration totals exposure across multiple distinct episodes under the configured scope.
- **G4** calculates MKT as supporting information. It reports `COMPLETE_SHIPMENT`, `OBSERVED_ONLY`, or `NOT_EVALUATED`; it does not interpolate over gaps and does not independently set product-rule PASS/FAIL.
- **G5** evaluates permitted bands, continuous-episode and cumulative limits, and evidence completeness. It returns `PASS`, `FAIL`, or `NOT_EVALUATED`. A permitted excursion is not automatically a failure; incomplete coverage is not a pass.

Silver owns physical-range and data-quality validation. Gold consumes accepted Silver readings and persisted coverage evidence. The system must not invent readings or exposure across missing intervals.

### 4.4 Disposition Recommendation

The provisional deterministic project mapping is:

| Persisted Gold evaluation | Proposed disposition |
|---|---|
| PASS | RELEASE |
| FAIL | QUARANTINE |
| NOT_EVALUATED | QUARANTINE |

This is a **PROJECT ASSUMPTION ? NOT REAL PHARMACEUTICAL GUIDANCE**, not a validated pharmaceutical SOP. The Agent may prepare a cited draft from persisted Gold results and eligible SOP/stability evidence. It must not recalculate Gold, finalize a disposition, or propose `REJECT`; no documented Agent trigger for `REJECT` exists.

### 4.5 Human Approval

1. Only an authenticated, authorized QA approver with the `APPROVER` role may finalize a disposition.
2. The approver reviews the pending recommendation and evidence, then approves with a final action or rejects the recommendation.
3. A standard user cannot approve or reject. No shipment is finally released solely because Gold is PASS or because the Agent drafted RELEASE.
4. Approval/rejection, actor, timestamp, action and audit event are persisted transactionally. Human approval remains mandatory.

## 5. Audit and Traceability

The application maintains records of relevant workflow events, including:

- Disposition draft creation.
- Approval or rejection.
- Approver identity.
- Event timestamps.

These records support traceability within the demonstration application.

## 6. Exception Handling

The shipment should remain subject to review when:

- Logger data is invalid or incomplete.
- Required shipment evidence is unavailable.
- Product stability rules cannot be evaluated.
- The system produces a NOT_EVALUATED result.
- An approver rejects a recommendation.

The application must not invent missing temperature readings or assume that incomplete evidence demonstrates product safety.

## 7. Related Project Resources

- `config/product_stability_rules.json`
- `docs/stability/stability-rules-overview.md`
- `docs/stability/VaxGuard-Alpha.md`
- `docs/stability/ImmunoShield-Beta.md`
- `docs/stability/CryoVax-Gamma.md`
- `docs/stability/UltraCold-Delta.md`
- `docs/stability/AeroMune-Epsilon.md`

## 8. Document Control

**Document Owner:** ColdChain Sentinel Project  
**Version:** 1.0  
**Classification:** Synthetic Academic Demonstration  
**Review Status:** Not approved for real-world operational use
