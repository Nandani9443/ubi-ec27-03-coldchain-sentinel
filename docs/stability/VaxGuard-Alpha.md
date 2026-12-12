# VaxGuard-Alpha Stability Summary

**Document type:** Fictional product stability reference for ColdChain Sentinel

> **PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**
>
> All excursion bands, duration allowances, and rule conditions in this summary are fictional project assumptions. They are not scientifically validated stability data or assignment-mandated values.

## Product

- **Product ID:** 1
- **Product name:** VaxGuard-Alpha
- **Normal storage range:** 2°C to 8°C, inclusive (existing synthetic product data)

## Excursion rule assumptions

**PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**

Temperatures are normalized Celsius values. Normal temperature is inclusive at both limits: `2°C ≤ T ≤ 8°C`. A low excursion is within `[0°C, 2°C)`; a high excursion is within `(8°C, 10°C]`. The excursion-band outer limits are inclusive; the adjacent normal-storage boundary is excluded from the excursion band. Low and high events share one cumulative allowance.

| Rule | Fictional project limit |
|---|---:|
| Maximum duration of any single excursion event | 30 minutes, inclusive |
| Maximum cumulative duration across all low and high events | 90 minutes, inclusive |
| Above the single-event or cumulative maximum | Product-rule `FAIL` |
| Below 0°C or above 10°C | Product-rule `FAIL` when the reading is valid and the evidence is sufficient |

## Rule outcomes

**PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**

- **PASS:** Silver data is sufficient to evaluate the shipment; every excursion reading lies in an allowed band; every event duration is at most 30 minutes; and the shared cumulative duration is at most 90 minutes. A complete shipment with no excursions can pass; an excursion within these allowances does not automatically fail.
- **FAIL:** Reliable, valid evidence shows a reading outside both permitted excursion bands, a single event longer than 30 minutes, or shared cumulative duration longer than 90 minutes.
- **REVIEW:** Required readings are missing or invalid, or a gap makes exposure duration or event boundaries unreliable. The Gold product-rule status for this case is `NOT_EVALUATED` under the current data model.
- **QUARANTINE:** Keep the shipment on QA hold while a `FAIL` or `REVIEW` case is assessed. This is a disposition recommendation/hold, not a product-rule status or an automatic final disposition.

Durations are compared using the event durations supplied by Gold. The exact event boundary, gap, and duration calculation remains a pipeline design decision; this summary does not define it. A valid but out-of-band temperature is a rule failure; a rejected or missing source value that prevents a reliable evaluation requires review instead.

## QA evidence and approval

QA review should include the shipment's normalized Celsius timeline, source-file provenance, data-quality results and gap context, excursion temperatures and Gold-calculated durations, this product summary, and applicable SOP citations. The disposition agent may explain evidence and draft a recommendation. Only an authorized QA approver may approve or override a disposition through the backend; the decision and any override reason must be auditable. A Gold `PASS` does not itself release a shipment.
