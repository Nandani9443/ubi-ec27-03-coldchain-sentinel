"""ColdChain Sentinel ingestion and processing pipelines."""

from coldchain_sentinel.pipeline.bronze_to_silver import (
    IngestionReport,
    ingest_bronze_dataset,
)

__all__ = ["IngestionReport", "ingest_bronze_dataset"]
