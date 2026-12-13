"""Command-line runner for shipment-level Gold calculations."""

from __future__ import annotations

import argparse
import json

from coldchain_sentinel.pipeline.gold_runner import run_gold


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="coldchain-sentinel-gold")
    parser.add_argument("--shipment-id", action="append", dest="shipment_ids")
    args = parser.parse_args(argv)
    try:
        report = run_gold(tuple(args.shipment_ids) if args.shipment_ids else None)
    except Exception as exc:
        parser.exit(2, f"Gold processing failed; shipment transaction rolled back: {exc}\n")
    print(json.dumps({"shipments_processed": report.shipments_processed}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
