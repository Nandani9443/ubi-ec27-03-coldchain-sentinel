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
| Maximum duration of any single permitted high event | 15 minutes, inclusive |
| Maximum cumulative duration of permitted high events | 30 minutes, inclusive |
| Above -55°C | Product-rule `FAIL` when the reading is valid and the evidence is sufficient |
| A low excursion below -80°C | No permitted band; if rejected by Silver physical validation, require `REVIEW` / `NOT_EVALUATED` because the evidence is incomplete |

## Rule outcomes

**PROJECT ASSUMPTION — NOT REAL PHARMACEUTICAL GUIDANCE**

- **PASS:** Silver data is sufficient to evaluate the shipment; every valid high-excursion reading lies in `(-60°C, -55°C]`; every event duration is at most 15 minutes; and total high-event duration is at most 30 minutes. A complete shipment with no excursions can pass; an excursion within these allowances does not automatically fail.
- **FAIL:** Reliable, valid evidence shows a high reading above -55°C, a single high event longer than 15 minutes, or cumulative high-event duration longer than 30 minutes. A valid reading below the product's normal minimum would also fail because no low-excursion allowance is defined, though the current Silver physical-range constraint prevents readings below -80°C from being accepted as valid Silver data.
- **REVIEW:** Required readings are missing or invalid, including a physically rejected value that may represent a low excursion, or a gap makes event duration or boundaries unreliable. The Gold product-rule status for this case is `NOT_EVALUATED` under the current data model.
- **QUARANTINE:** Keep the shipment on QA hold while a `FAIL` or `REVIEW` case is assessed. This is a disposition recommendation/hold, not a product-rule status or an automatic final disposition.

Durations are compared using the event durations supplied by Gold. The exact event boundary, gap, and duration calculation remains a pipeline design decision; this summary does not define it. An invalid or absent low reading cannot be converted into a valid product-rule failure without sufficient evidence.

## QA evidence and approval

QA review should include the shipment's normalized Celsius timeline, source-file provenance, data-quality results and gap context, excursion temperatures and Gold-calculated durations, any rejected readings, this product summary, and applicable SOP citations. The disposition agent may explain evidence and draft a recommendation. Only an authorized QA approver may approve or override a disposition through the backend; the decision and any override reason must be auditable. A Gold `PASS` does not itself release a shipment.
