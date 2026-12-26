# UltraCold-Delta Stability Summary

**Document type:** Fictional product stability reference for ColdChain Sentinel

> **PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**
>
> All excursion bands, duration allowances, and rule conditions in this summary are fictional project assumptions. They are not scientifically validated stability data or assignment-mandated values.

## Product

- **Product ID:** 4
- **Product name:** UltraCold-Delta
- **Normal storage range:** -80°C to -60°C, inclusive (existing synthetic product data)

## Excursion rule assumptions

**PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**

Temperatures are normalized Celsius values. Normal temperature is inclusive at both limits: `-80°C ≤ T ≤ -60°C`. A permitted high excursion is within `(-60°C, -55°C]`; its outer limit is inclusive and the normal-storage boundary is excluded. **No permitted low excursion band is defined.** The existing Silver physical validation lower bound is -80°C, equal to this product's normal minimum. A raw value below -80°C is invalid under that validation and cannot be treated as a valid stability-rule failure from Silver data alone; the affected shipment requires data-quality review. High events use the only cumulative allowance.

| Rule | Fictional project limit |
|---|---:|
| Maximum continuous out-of-range episode duration | 15 minutes, inclusive |
| Maximum cumulative duration of permitted high events | 30 minutes, inclusive |
| Above -55°C | Product-rule `FAIL` when the reading is valid and the evidence is sufficient |
| A low excursion below -80°C | No permitted band; if rejected by Silver physical validation, require `REVIEW` / `NOT_EVALUATED` because the evidence is incomplete |

## Implemented evaluation and episode semantics

**PROJECT ASSUMPTION ? NOT REAL PHARMACEUTICAL GUIDANCE**

Gold evaluates validated Silver Celsius readings using this product's configured bands and limits. Each continuous out-of-range episode is evaluated once against the maximum single-event limit (15 minutes, inclusive). A direct HIGH-to-LOW or LOW-to-HIGH transition remains in the same continuous episode and does not reset this timer. Separate directional events remain available for band checks.

The cumulative policy for this product is **HIGH events only**, with a configured inclusive maximum of 30 minutes. A shared policy counts each continuous episode once; it does not sum its directional segments as separate episode durations. The cumulative limit totals observed exposure across multiple distinct episodes under the configured scope. For HIGH-only policy, only qualifying HIGH exposure contributes. For this HIGH-only product, current G3 raises an unsupported-attribution error when one continuous episode contains both HIGH and LOW events; shipment Gold processing therefore cannot persist a new evaluation for that input.

A normal reading closes an episode at that first normal reading's timestamp. A gap strictly greater than 15 minutes closes a confirmed episode at its last observed out-of-range timestamp and marks it `GAP_AFFECTED`; Gold does not assume exposure through the gap. An episode still out of range at the end of available readings is `INCOMPLETE` and has no fabricated end timestamp or duration. Silver owns physical-range validation (-80 ?C to 60 ?C) and persists shipment gap/data-quality findings; Gold consumes that evidence and does not repair missing readings.

## Product-rule outcomes

- **PASS:** Silver coverage and required evidence are complete, and all applicable directional band, continuous episode, and cumulative checks pass.
- **FAIL:** Available evidence establishes a prohibited direction or a temperature/duration limit violation. An excursion inside its permitted band and limits is not automatically a failure.
- **NOT_EVALUATED:** Required evidence is missing or invalid, coverage is incomplete, or an episode/gap prevents a reliable compliance conclusion. `GAP_AFFECTED` and `INCOMPLETE` evidence cannot silently become PASS.

G4 MKT is supporting information only. Its scope is `COMPLETE_SHIPMENT`, `OBSERVED_ONLY`, or `NOT_EVALUATED`; observed-only MKT is not presented as complete-shipment MKT and MKT does not independently determine product-rule status.

## Recommendation and human approval

The provisional project mapping is `PASS -> RELEASE`, `FAIL -> QUARANTINE`, and `NOT_EVALUATED -> QUARANTINE`. This mapping is a project assumption, not validated pharmaceutical SOP guidance. The Agent may create a cited pending recommendation but cannot finalize a disposition. No Agent `REJECT` trigger is documented. Only an authorized QA approver may approve or reject/finalize through the backend, with the decision recorded for audit.
