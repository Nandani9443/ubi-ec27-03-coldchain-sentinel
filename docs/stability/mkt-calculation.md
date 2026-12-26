# Mean Kinetic Temperature (MKT) Calculation

> **PROJECT IMPLEMENTATION DOCUMENTATION — NOT PHARMACEUTICAL GUIDANCE**
>
> This document describes ColdChain Sentinel's software calculation. It does not establish product safety, shelf life, or handling guidance. Product limits and any product examples elsewhere in this project are fictional project assumptions, not real pharmaceutical guidance.

## Purpose and role

Mean Kinetic Temperature (MKT) is a temperature-exposure summary calculated from observed logger readings and their time intervals. ColdChain Sentinel includes MKT as a supporting Gold metric so a reviewer can see a time-weighted temperature summary alongside excursion episodes and product-rule findings.

MKT does **not** independently determine a product-rule `PASS` or `FAIL`, and it is not a disposition. G5 evaluates the configured product bands, duration limits, and evidence completeness. A human QA approver remains responsible for final disposition.

## Arrhenius calculation

The implementation uses the Arrhenius-based expression below. For each eligible interval `i`, the temperature from the reading at the interval's start is `T_i`, converted to Kelvin, and `w_i` is the interval duration:

```text
MKT_K = (-E_a / R) / ln( sum_i(w_i * exp(-E_a / (R * T_i))) / sum_i(w_i) )
MKT_C = MKT_K - 273.15
```

Where:

- `MKT_K` is the calculated MKT in Kelvin.
- `MKT_C` is the same result converted to Celsius.
- `E_a` is the activation energy, `83.144 kJ/mol`.
- `R` is the gas constant, `0.0083144 kJ/(mol·K)`.
- `T_i` is the starting reading's Celsius temperature plus `273.15`.
- `w_i` is the elapsed time from that reading to the next reading, represented in integer microseconds by the implementation. The common time-unit scale cancels in the weighted mean.
- `exp` and `ln` are the Decimal exponential and natural logarithm operations.

The calculation first forms the duration-weighted mean of the Arrhenius terms, then converts the resulting Kelvin MKT to Celsius. It does not calculate an arithmetic average of the Celsius readings.

## Numerical precision and display

`calculate_shipment_mkt()` performs the calculation in a local Python `Decimal` context with precision set to 50 digits. Inputs must already be finite `Decimal` temperatures; the MKT implementation does not convert input temperatures through binary floating point. This precision is used for the exponential, logarithm, weighted sum, division, and Kelvin-to-Celsius calculation before display rounding.

The result retains the calculated `Decimal` in `mkt_celsius`. `display_mkt_celsius` is rounded to two decimal places using `ROUND_HALF_UP`. The persisted `shipment_excursion_summary.mkt_celsius` database column is `NUMERIC(7,4)`, so the database representation has four decimal places; the in-memory calculation result retains its higher precision.

## Time weighting and gaps

Readings must belong to one shipment, have timezone-aware timestamps, and be strictly increasing after timestamp normalization to UTC. Each reading's temperature applies from its timestamp until the next reading:

- An interval of **15 minutes or less** contributes its full elapsed duration as weight.
- An interval **greater than 15 minutes** is excluded from the weighted sum. No temperature is interpolated or assigned across that interval.
- The final reading has no following interval and receives no forward weight.

Intervals are evaluated independently. A long interval does not prevent a later interval of 15 minutes or less from contributing. However, the presence of any interval greater than 15 minutes makes the MKT coverage incomplete, even when other intervals are usable.

The implementation does not extrapolate into missing observation periods because there is no observed temperature or duration evidence for those periods. Excluding a long interval can still leave enough positive-weight observed intervals to calculate an **observed-only** MKT; that value must not be presented as the complete shipment's MKT.

## MKT status and coverage scope

The calculation result contains both a calculation status and a coverage scope:

| Scope | Meaning in the implementation |
|---|---|
| `COMPLETE_SHIPMENT` | A numeric MKT was calculated and coverage metadata matches the shipment and reading count, reports zero Silver gaps, reports complete Silver quality, readings are present, and no observed interval exceeds 15 minutes. |
| `OBSERVED_ONLY` | A numeric MKT was calculated from one or more positive-weight intervals, but complete-shipment coverage was not established. This includes missing/incomplete coverage metadata, Silver gaps or incomplete Silver quality, and any interval greater than 15 minutes. |
| `NOT_EVALUATED` | No positive-weight interval was available, so no numeric MKT is returned. Examples include empty input, a single reading, or input whose intervals are all greater than 15 minutes. |

`ShipmentCoverage` must describe the same shipment and reading count for completeness to be true. The calculation validates matching shipment identity and count when supplied. Those identifiers and counts alone do not prove that the coverage record and readings are the same dataset snapshot; the caller remains responsible for supplying matching snapshot evidence.

When the result is `NOT_EVALUATED`, both the numeric and display MKT values are `None`. With incomplete coverage but at least one eligible interval, the calculation returns a numeric MKT with scope `OBSERVED_ONLY` and `coverage_complete=False`. Only `COMPLETE_SHIPMENT` identifies the numeric result as complete-shipment MKT.

## Relationship to Gold evaluation

G5 receives the MKT result as supporting information and validates that its shipment identity and reading count match the G2 detection result. MKT does not replace excursion detection, duration calculations, product-specific rule evaluation, or Silver data-quality checks. G5's product-rule status remains the authority for `PASS`, `FAIL`, or `NOT_EVALUATED`; MKT alone cannot cause a pass or a failure.

Gold persistence stores the MKT value and its scope together. The Agent reads those persisted fields; it does not recalculate MKT. A missing scope on a historical summary is treated as unavailable, not assumed to mean `COMPLETE_SHIPMENT`.

## Implementation references

- Calculation: `src/coldchain_sentinel/pipeline/mkt_calculation.py` (`calculate_shipment_mkt`, `_validate_coverage`).
- Gold use and persistence: `src/coldchain_sentinel/pipeline/gold_runner.py`, `src/coldchain_sentinel/pipeline/gold_persistence.py`.
- Product-rule relationship: `src/coldchain_sentinel/pipeline/product_rule_evaluation.py` (`evaluate_product_rules`).
- Persisted summary precision and scope: `src/coldchain_sentinel/database/models.py` (`ShipmentExcursionSummary`).
- Focused behavior tests: `tests/test_mkt_calculation.py`.
