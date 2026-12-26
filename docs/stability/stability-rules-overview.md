# ColdChain Sentinel ? Stability Rules Overview

> **PROJECT ASSUMPTION ? NOT REAL PHARMACEUTICAL GUIDANCE**
>
> All excursion bands, duration allowances, and stability conditions in this document and the five linked product summaries are fictional project assumptions. They are for deterministic software development and testing only, not real or scientifically validated pharmaceutical guidance.

## Product comparison

Temperatures are Celsius. Normal ranges reflect existing synthetic product data. Excursion bands and duration values are project assumptions synchronized with `config/product_stability_rules.json`.

| ID | Product | Normal range (inclusive) | Permitted LOW band | Permitted HIGH band | Maximum continuous episode | Maximum cumulative |
|---:|---|---|---|---|---:|---:|
| 1 | [VaxGuard-Alpha](VaxGuard-Alpha.md) | [2, 8] ?C | [0, 2) ?C | (8, 10] ?C | 30 min/episode | 90 min (HIGH and LOW events shared) |
| 2 | [ImmunoShield-Beta](ImmunoShield-Beta.md) | [2, 8] ?C | [-2, 2) ?C | (8, 12] ?C | 45 min/episode | 120 min (HIGH and LOW events shared) |
| 3 | [CryoVax-Gamma](CryoVax-Gamma.md) | [-25, -15] ?C | [-35, -25) ?C | (-15, -5] ?C | 20 min/episode | 60 min (HIGH and LOW events shared) |
| 4 | [UltraCold-Delta](UltraCold-Delta.md) | [-80, -60] ?C | None permitted | (-60, -55] ?C | 15 min/episode | 30 min (HIGH events only) |
| 5 | [AeroMune-Epsilon](AeroMune-Epsilon.md) | [2, 8] ?C | [-5, 2) ?C | (8, 14] ?C | 60 min/episode | 180 min (HIGH and LOW events shared) |

Normal-range boundaries are inclusive. Parentheses exclude a boundary and square brackets include it. UltraCold-Delta has no permitted LOW band.

## Implemented G1?G5 responsibilities

- **G1 ? Rule loading:** `config/product_stability_rules.json` is the machine-readable source for product IDs, normal bounds, directional bands, limits, and cumulative scope.
- **G2 ? Detection:** Ordered Silver readings produce separate directional HIGH/LOW events and continuous episodes. A direct HIGH-to-LOW transition remains one episode. A normal reading closes it at the first normal timestamp. A gap strictly greater than 15 minutes closes a confirmed episode at the last observed out-of-range reading and marks it `GAP_AFFECTED`; no exposure is assumed across the gap. An episode open at end of readings is `INCOMPLETE` with null end time.
- **G3 ? Exposure:** Duration is calculated at continuous episode level. Shared HIGH + LOW cumulative scope counts a continuous episode once. Product-specific cumulative scope is applied as configured. For the current HIGH-only policy, G3 raises an unsupported-attribution error for a mixed HIGH/LOW continuous episode; shipment Gold processing does not persist a new result for that input. The single-event limit applies to one continuous episode; cumulative duration is the total across multiple distinct episodes under the configured scope.
- **G4 ? MKT:** Arrhenius MKT is a supporting metric, not an independent PASS/FAIL criterion. Scope is `COMPLETE_SHIPMENT`, `OBSERVED_ONLY`, or `NOT_EVALUATED`. Gaps are excluded without interpolation; observed-only MKT is never described as complete-shipment MKT.
- **G5 ? Product evaluation:** `PASS` requires complete evidence and all applicable checks passing. A confirmed prohibited direction or band/duration limit violation yields `FAIL`. Insufficient or incomplete evidence yields `NOT_EVALUATED` unless another check has already conclusively failed.

Silver owns reading normalization, physical validation (-80 ?C to 60 ?C), duplicate handling, and persisted data-quality/gap findings. Gold consumes Silver's accepted readings and coverage evidence; it does not fabricate readings or duplicate Silver gap findings.

## Recommendation and approval workflow

The current provisional project mapping is:

| Persisted Gold status | Agent draft action |
|---|---|
| PASS | RELEASE |
| FAIL | QUARANTINE |
| NOT_EVALUATED | QUARANTINE |

This mapping is a **PROJECT ASSUMPTION ? NOT REAL PHARMACEUTICAL GUIDANCE**. The Agent drafts and cites a recommendation; it does not finalize a shipment disposition. No documented Agent trigger currently permits `REJECT`. An authorized QA approver must review and approve or reject/finalize the draft through the backend. The approver decision and audit event are persisted separately from Gold product-rule status.

## Evidence interpretation

QA review should consider source provenance, Silver quality checks and gaps, normalized readings, product-specific limits, Gold episode/event findings, summary metrics, MKT scope, and cited SOP/stability sections. A permitted excursion within configured limits is not automatically a failure. No excursion does not establish PASS when coverage is incomplete.

All values in this overview are synthetic project assumptions except the product identities and normal ranges explicitly identified as existing synthetic product data. They are not official product specifications or real medical guidance.
