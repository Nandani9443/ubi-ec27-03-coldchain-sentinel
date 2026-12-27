# AC-01 — Deterministic Seed Dataset

## Objective
Verify that the dataset generator produces identical output when run with the same seed and configuration.

## Configuration
- Profile: full
- Seed: 42
- Products: 5
- Shipments: 500
- Temperature readings: 1,498,386
- Reading interval: 5 minutes
- Fahrenheit shipment ratio: 0.30
- Anomaly injection: Disabled

## Verification procedure
1. Generated a fresh dataset in a separate temporary directory.
2. Preserved the original dataset without modification.
3. Calculated SHA-256 hashes for all six CSV/JSON data files.
4. Compared original and regenerated hashes.

## Result
- Products CSV: MATCH
- Products JSON: MATCH
- Shipments CSV: MATCH
- Shipments JSON: MATCH
- Temperature readings CSV: MATCH
- Temperature readings JSON: MATCH

All six SHA-256 hashes matched.

## Verdict
PASS — deterministic dataset generation verified.

## Evidence files
- metadata.json
- checksum-comparison.txt
