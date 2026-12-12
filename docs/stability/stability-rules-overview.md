# ColdChain Sentinel — Stability Rules Overview

> **PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**
>
> Every excursion band, duration allowance, and stability condition in this document and the five linked product summaries is a fictional project assumption. These values are for deterministic software development and testing only; they are not real or scientifically validated pharmaceutical guidance and are not numerical requirements from the assignment.

## Product comparison

All temperatures are normalized Celsius. Normal storage ranges below are the existing synthetic product values. Excursion bands and durations are project assumptions.

| ID | Product | Normal range (inclusive) | Permitted low excursion band | Permitted high excursion band | Max single event | Max cumulative, shared across directions |
|---:|---|---|---|---|---:|---:|
| 1 | [VaxGuard-Alpha](VaxGuard-Alpha.md) | [2, 8]°C | [0, 2)°C | (8, 10]°C | 30 min | 90 min |
| 2 | [ImmunoShield-Beta](ImmunoShield-Beta.md) | [2, 8]°C | [-2, 2)°C | (8, 12]°C | 45 min | 120 min |
| 3 | [CryoVax-Gamma](CryoVax-Gamma.md) | [-25, -15]°C | [-35, -25)°C | (-15, -5]°C | 20 min | 60 min |
| 4 | [UltraCold-Delta](UltraCold-Delta.md) | [-80, -60]°C | None | (-60, -55]°C | 15 min | 30 min |
| 5 | [AeroMune-Epsilon](AeroMune-Epsilon.md) | [2, 8]°C | [-5, 2)°C | (8, 14]°C | 60 min | 180 min |

Every band and duration value in the comparison table is a **PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**. Square brackets include the boundary; parentheses exclude it. Normal range boundaries are inclusive. Excursion bands exclude their adjacent normal-range boundary and include their outer limit. UltraCold-Delta has no low excursion allowance: the existing Silver physical lower bound is -80°C, so a lower raw reading is invalid/incomplete Silver evidence and requires review rather than an assumed tolerance.

## Deterministic evaluation semantics

**PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**

For each product, Gold should apply the linked summary to validated normalized-Celsius readings and the event durations it calculates:

1. Treat readings inside the inclusive normal range as normal.
2. Check out-of-normal readings against that product's low or high excursion band, including the stated inclusive/exclusive boundaries. A valid reading outside every permitted band is a definitive rule failure.
3. For each event, compare its duration to the product's maximum single-event allowance. Equality passes; exceeding the limit fails.
4. Sum duration across **all** excursion events, both low and high where both bands exist. The cumulative allowance is shared, not a separate budget per direction. Equality passes; exceeding it fails.
5. Return `PASS` only when coverage is sufficient and all applicable temperature and duration checks pass. No excursion is not enough to pass if data is incomplete or unreliable.
6. A missing/invalid required reading or a gap that makes event boundaries or exposure duration unreliable requires `REVIEW`; Gold stores `NOT_EVALUATED` as the product-rule status. A failure may be assigned only when valid evidence definitively exceeds a documented limit.

The current ERD and ORM restrict `shipment_excursion_summary.product_rule_status` to `PASS`, `FAIL`, or `NOT_EVALUATED`. Therefore `REVIEW` describes a QA/data-evidence response to `NOT_EVALUATED`, while `QUARANTINE` is a hold/disposition recommendation pending review. Neither is a product-rule status. A rule `FAIL` or `NOT_EVALUATED` may warrant quarantine, but only an authorized QA approver makes the final disposition; `PASS` never automatically releases a shipment.

## QA evidence and workflow

QA evidence should include the source file and provenance, normalized temperature timeline, product limits, Silver data-quality findings and relevant gaps, Gold event timestamps/durations and metrics, the applicable product sheet, and cited SOP sections. The disposition agent may interpret this combined evidence and draft a recommendation, but must not redo deterministic calculations or finalize the shipment. An authorized approver reviews the recommendation and evidence, approves or overrides it with a reason, and the backend records the decision for audit. These are planned project responsibilities, not a claim that the workflow is implemented.

## Shared assumptions, differences, and open design points

- All five product identities and normal ranges come from the existing synthetic product data. The excursions, durations, and decision conditions above are invented, varied project assumptions.
- High and low event time consumes one shared per-shipment cumulative allowance. The per-product duration limits intentionally vary to exercise Gold evaluation.
- An allowed excursion is not an automatic failure. Conversely, no detected excursion is not an automatic pass without adequate data coverage.
- The assignment requires student-authored stability summaries for five fictional products and a seeded synthetic dataset; it does not prescribe these numerical bands or durations. The specific thresholds here are project choices.
- The current documentation says machine-readable product rules will live in structured Python configuration, but no product stability configuration was found in the inspected source tree. These documents therefore propose values; Gold implementation must add or synchronize structured configuration and validate it against these sheets.
- Event start/end rules, duration calculation from five-minute readings, gap treatment, and event grouping remain unresolved in the project assumptions. These sheets consume Gold-calculated event durations and do not define that upstream algorithm. Gold must settle those semantics before rule outcomes can be implementation-complete.
- Peak-temperature and MKT semantics are separate Gold decisions and do not change the threshold comparisons defined here.
