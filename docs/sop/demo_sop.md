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

1. The system validates incoming readings.
2. Invalid or incomplete records are identified through data quality checks.
3. Missing readings and time gaps are evaluated.
4. Validated readings are processed into the Silver data layer.
5. Data quality results are retained for traceability.

### 4.3 Temperature Excursion Evaluation

The Gold processing layer evaluates temperature readings against the configured product stability rules.

The system calculates:

- Excursion duration.
- Peak temperature.
- Mean Kinetic Temperature (MKT).
- Single excursion exposure.
- Cumulative excursion exposure.
- Product rule evaluation status.

The configured product rules are maintained in:

`config/product_stability_rules.json`

These thresholds are fictional project assumptions.

### 4.4 Disposition Recommendation

The system generates a proposed disposition based on the persisted Gold evaluation:

| Gold evaluation | Proposed disposition |
|---|---|
| PASS | RELEASE |
| FAIL | QUARANTINE |
| NOT_EVALUATED | QUARANTINE |

A recommendation is not a final shipment decision.

### 4.5 Human Approval

1. An authorized approver reviews the proposed disposition.
2. The approver reviews the available shipment and excursion information.
3. The approver may approve or reject the recommendation.
4. The system records the final decision, approver identity, timestamp, and corresponding audit event.

No shipment is considered finally released solely because its Gold evaluation is PASS.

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