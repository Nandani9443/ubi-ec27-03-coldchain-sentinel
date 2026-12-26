"""CLI entry point: ``python -m coldchain_sentinel.rag.ingest``."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

from sqlalchemy.exc import SQLAlchemyError

from coldchain_sentinel.rag.config import load_ingestion_settings
from coldchain_sentinel.rag.ingestion import ingest_knowledge_base


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Index managed ColdChain Sentinel Markdown knowledge documents."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Report new, changed and stale documents without embedding or writing.",
    )
    parser.add_argument("--project-root", type=Path, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    try:
        settings = load_ingestion_settings(args.project_root)
        report = ingest_knowledge_base(
            project_root=settings.project_root,
            settings=settings,
            dry_run=args.dry_run,
            progress=print,
        )
    except Exception as exc:
        if isinstance(exc, SQLAlchemyError):
            detail = f"database operation failed ({type(exc).__name__})"
        else:
            detail = f"{type(exc).__name__}: {exc}"
        print(f"RAG ingestion failed: {detail}", file=sys.stderr)
        return 2

    print(json.dumps(asdict(report), indent=2, sort_keys=True))
    return 1 if report.failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
