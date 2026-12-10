"""Command-line entry point for Bronze-to-Silver CSV ingestion."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Sequence

from coldchain_sentinel.pipeline.bronze_to_silver import ingest_bronze_dataset


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="coldchain-sentinel-ingest",
        description="Validate and import a Bronze CSV dataset into PostgreSQL.",
    )
    parser.add_argument(
        "--dataset-dir",
        type=Path,
        default=Path("data/bronze/v1.0.0/seed_42/sample"),
        help="Bronze dataset directory containing products/, shipments/ and temperature_readings/.",
    )
    parser.add_argument(
        "--batch-size", type=int, default=1000, help="Maximum readings per insert batch."
    )
    args = parser.parse_args(argv)

    try:
        report = ingest_bronze_dataset(args.dataset_dir, batch_size=args.batch_size)
    except Exception:
        parser.exit(
            2,
            "Ingestion failed and its transaction was rolled back. "
            "Check local configuration and database logs for details.\n",
        )

    payload = {
        "products_inserted": report.products_inserted,
        "shipments_inserted": report.shipments_inserted,
        "readings_inserted": report.readings_inserted,
        "exact_duplicate_readings": report.exact_duplicate_readings,
        "conflicting_readings": report.conflicting_readings,
        "invalid_records": report.invalid_records,
        "data_quality_checks_written": report.data_quality_checks_written,
        "check_statuses": report.check_statuses,
    }
    print(json.dumps(payload, indent=2, sort_keys=True))
    return 1 if report.has_failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
