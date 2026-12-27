# AC-05 — Fahrenheit/Celsius Equivalence Evidence

## Acceptance Criterion
Temperature values supplied in Fahrenheit and Celsius must normalize to equivalent Celsius values, with a maximum difference of 0.1°C.

## 1. Implementation
The Bronze-to-Silver ingestion pipeline normalizes temperature readings into Celsius before persistence.

The normalization uses Decimal arithmetic and stores values to four decimal places.

## 2. Equivalence Test

Test file:
`tests/test_bronze_to_silver.py`

Test:
`test_normalize_temperature_uses_decimal_and_four_places`

Verified inputs and outputs:

| Input | Normalized Celsius |
|---|---:|
| 41.45°F | 5.2500°C |
| 5.25°C | 5.2500°C |

Absolute difference:

`|5.2500 - 5.2500| = 0.0000°C`

Acceptance tolerance: 0.1°C

Result: PASS

## 3. Test Execution

Command:

`python -m pytest tests/test_bronze_to_silver.py::test_normalize_temperature_uses_decimal_and_four_places -q`

Observed result:

`1 passed, 17 warnings in 0.72s`

The warnings are third-party LangSmith deprecation warnings.

## 4. Conclusion

The focused automated test confirms that equivalent Fahrenheit and Celsius inputs normalize to the same Celsius value.

Observed difference: 0.0000°C.

This is within the required 0.1°C tolerance.

**AC-05 Result: PASS for temperature normalization equivalence.**

Note: This evidence establishes conversion equivalence; it does not independently claim full downstream Gold evaluation parity.
