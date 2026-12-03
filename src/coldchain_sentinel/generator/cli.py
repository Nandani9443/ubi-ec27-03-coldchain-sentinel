"""Command-line interface for running the ColdChain Sentinel dataset generator."""

from __future__ import annotations

import argparse
from dataclasses import replace
from pathlib import Path
from typing import Sequence

from coldchain_sentinel.generator.config import AnomalyConfig, get_profile_config
from coldchain_sentinel.generator.exporter import generate_dataset


def build_parser() -> argparse.ArgumentParser:
    """Create the CLI argument parser."""
    parser = argparse.ArgumentParser(
        prog="coldchain-sentinel-generator",
        description="Generate reproducible synthetic ColdChain Sentinel datasets.",
    )
    parser.add_argument(
        "--profile",
        choices=("sample", "full"),
        default="sample",
        help="Generation profile preset ('sample' or 'full'). Default: sample.",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=42,
        help="Deterministic random seed. Default: 42.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        default=None,
        help=(
            "Override the default output directory "
            "(defaults to data/bronze/v<version>/seed_<seed>/<profile>)."
        ),
    )
    parser.add_argument(
        "--shipments",
        type=int,
        default=None,
        help="Override number of shipments for the selected profile.",
    )
    parser.add_argument(
        "--min-readings",
        type=int,
        default=None,
        help="Override minimum readings per shipment.",
    )
    parser.add_argument(
        "--max-readings",
        type=int,
        default=None,
        help="Override maximum readings per shipment.",
    )
    parser.add_argument(
        "--enable-anomalies",
        action="store_true",
        help="Enable optional data-quality anomaly injection (disabled by default).",
    )
    parser.add_argument(
        "--missing-rate",
        type=float,
        default=0.005,
        help="Probability of dropping an interior reading when --enable-anomalies is set.",
    )
    parser.add_argument(
        "--duplicate-rate",
        type=float,
        default=0.005,
        help="Probability of duplicating a reading when --enable-anomalies is set.",
    )
    parser.add_argument(
        "--invalid-unit-rate",
        type=float,
        default=0.002,
        help="Probability of injecting an invalid unit when --enable-anomalies is set.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """Parse CLI arguments, execute dataset generation, and print summary."""
    parser = build_parser()
    args = parser.parse_args(argv)

    anomalies = (
        AnomalyConfig(
            enabled=True,
            missing_reading_rate=args.missing_rate,
            duplicate_reading_rate=args.duplicate_rate,
            invalid_unit_rate=args.invalid_unit_rate,
        )
        if args.enable_anomalies
        else AnomalyConfig()
    )

    config = get_profile_config(
        args.profile,
        seed=args.seed,
        output_dir=args.output_dir,
        anomalies=anomalies,
    )

    if args.shipments is not None:
        config = replace(config, num_shipments=args.shipments)
    if args.min_readings is not None:
        config = replace(config, min_readings_per_shipment=args.min_readings)
    if args.max_readings is not None:
        config = replace(config, max_readings_per_shipment=args.max_readings)

    result = generate_dataset(config)
    counts = result.metadata["counts"]
    print(f"Generated '{config.profile}' dataset in: {result.output_dir}")
    print(
        f"Products: {counts['products']} | "
        f"Shipments: {counts['shipments']} | "
        f"Readings: {counts['readings']}"
    )
    print(f"Metadata: {result.metadata_path}")
    for file_info in result.files:
        print(
            f"  - {file_info.relative_path} ({file_info.format}, "
            f"{file_info.record_count} records, {file_info.size_bytes} bytes, "
            f"sha256={file_info.sha256})"
        )
    return 0
