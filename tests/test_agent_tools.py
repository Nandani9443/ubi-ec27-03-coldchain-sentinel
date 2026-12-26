"""Unit tests for the read-only Disposition Agent tools."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace

import pytest

from coldchain_sentinel.agent import tools
from coldchain_sentinel.rag.config import IngestionSettings
from coldchain_sentinel.rag.retrieval import RetrievedChunk


class _Rows:
    def __init__(self, rows):
        self.rows = rows

    def all(self):
        return self.rows


class _Session:
    def __init__(self, scalars, rows=(), quality_rows=()):
        self.scalar_values = iter(scalars)
        self.scalar_rows = iter((rows, quality_rows))
        self.statements = []

    def scalar(self, statement):
        self.statements.append(statement)
        return next(self.scalar_values)

    def scalars(self, statement):
        self.statements.append(statement)
        return _Rows(next(self.scalar_rows))


def _gold():
    product = SimpleNamespace(product_name="VaxGuard-Alpha")
    shipment = SimpleNamespace(product_id=1, product=product)
    summary = SimpleNamespace(
        product_rule_status="PASS", total_readings=20, excursion_count=1,
        total_time_out_of_range_minutes=Decimal("5"),
        peak_temperature_c=Decimal("9"), mkt_celsius=Decimal("5.2"),
        mkt_scope="OBSERVED_ONLY",
        processed_at=datetime(2026, 1, 2, tzinfo=UTC),
        evaluation_reasons=[
            {"code": "EVENT_OUTSIDE_PERMITTED_BAND", "explanation": "Example persisted reason."}
        ],
    )
    excursion = SimpleNamespace(
        excursion_id=7, start_time=datetime(2026, 1, 1, tzinfo=UTC),
        end_time=datetime(2026, 1, 1, 0, 5, tzinfo=UTC),
        duration_minutes=Decimal("5"), min_temperature_c=Decimal("8.5"),
        max_temperature_c=Decimal("9"), excursion_type="OUT_OF_RANGE",
        episode_status="COMPLETE",
    )
    return shipment, summary, excursion


@pytest.mark.parametrize(
    "mkt_scope", ["COMPLETE_SHIPMENT", "OBSERVED_ONLY", "NOT_EVALUATED"]
)
def test_get_excursion_metrics_returns_persisted_gold_and_product(mkt_scope):
    shipment, summary, excursion = _gold()
    summary.mkt_scope = mkt_scope
    if mkt_scope == "NOT_EVALUATED":
        summary.mkt_celsius = None
    quality = SimpleNamespace(
        check_id=11,
        shipment_id="SHP-1",
        check_name="upload_readings_validation",
        check_status="FAIL",
        failed_records_count=2,
        checked_at=datetime(2026, 1, 2, tzinfo=UTC),
        details={
            "dataset_fingerprint": "fp-current",
            "records_seen": 10,
            "failed_records": [{"record": 7}, {"record": 8}],
            "warnings": [],
        },
    )
    matching_global_quality = SimpleNamespace(
        check_id=12,
        shipment_id=None,
        check_name="readings_validation",
        check_status="PASS",
        failed_records_count=0,
        checked_at=datetime(2026, 1, 2, tzinfo=UTC),
        details={"dataset_fingerprint": "fp-current", "records_seen": 20},
    )
    gap_quality = SimpleNamespace(
        check_id=14,
        shipment_id="SHP-1",
        check_name="reading_gap_detection",
        check_status="PASS",
        failed_records_count=0,
        checked_at=datetime(2026, 1, 2, tzinfo=UTC),
        details={
            "dataset_fingerprint": "fp-current",
            "records_seen": 20,
            "gap_count": 0,
        },
    )
    unrelated_global_quality = SimpleNamespace(
        check_id=13,
        shipment_id=None,
        check_name="readings_validation",
        check_status="FAIL",
        failed_records_count=9,
        checked_at=datetime(2025, 12, 1, tzinfo=UTC),
        details={"dataset_fingerprint": "fp-old", "records_seen": 99},
    )
    session = _Session(
        [shipment, summary],
        [excursion],
        [quality, gap_quality, matching_global_quality, unrelated_global_quality],
    )
    result = tools.get_excursion_metrics(
        "SHP-1", session,
    )
    assert result.product_name == "VaxGuard-Alpha"
    assert result.product_rule_status == "PASS"
    assert result.mkt_celsius == summary.mkt_celsius
    assert result.mkt_scope == mkt_scope
    assert result.mkt_scope_available is True
    assert result.excursions[0]["duration_minutes"] == Decimal("5")
    assert result.excursions[0]["episode_status"] == "COMPLETE"
    assert result.evaluation_reasons == (
        {"code": "EVENT_OUTSIDE_PERMITTED_BAND", "explanation": "Example persisted reason."},
    )
    assert result.evaluation_reasons_available is True
    assert result.data_quality_checks[0]["check_name"] == "upload_readings_validation"
    assert result.data_quality_checks[0]["failed_records_count"] == 2
    assert result.data_quality_checks[0]["failed_record_example_count"] == 2
    assert "failed_records" not in result.data_quality_checks[0]
    assert result.global_quality_evidence_available is True
    assert any(
        item["check_name"] == "readings_validation"
        and item["dataset_fingerprint"] == "fp-current"
        for item in result.data_quality_checks
    )
    assert all(
        item["dataset_fingerprint"] != "fp-old"
        for item in result.data_quality_checks
    )
    assert all("logger_readings" not in str(statement) for statement in session.statements)


def test_get_excursion_metrics_marks_missing_gold_reasons_unavailable():
    shipment, summary, excursion = _gold()
    summary.evaluation_reasons = None
    result = tools.get_excursion_metrics(
        "SHP-1", _Session([shipment, summary], [excursion])
    )
    assert result.evaluation_reasons is None
    assert result.evaluation_reasons_available is False


def test_get_excursion_metrics_marks_historical_missing_mkt_scope_unavailable():
    shipment, summary, excursion = _gold()
    del summary.mkt_scope
    result = tools.get_excursion_metrics(
        "SHP-1", _Session([shipment, summary], [excursion])
    )
    assert result.mkt_celsius == summary.mkt_celsius
    assert result.mkt_scope is None
    assert result.mkt_scope_available is False


def test_get_excursion_metrics_missing_shipment():
    with pytest.raises(tools.ShipmentNotFoundError):
        tools.get_excursion_metrics("missing", _Session([None]))


def test_get_excursion_metrics_missing_gold_summary():
    shipment, _, _ = _gold()
    with pytest.raises(tools.GoldSummaryNotFoundError):
        tools.get_excursion_metrics("SHP-1", _Session([shipment, None]))


def test_get_product_limits_selects_existing_configured_rule(monkeypatch):
    configured = SimpleNamespace(products=(SimpleNamespace(product_id=4),))
    monkeypatch.setattr(tools, "load_product_stability_rules", lambda: configured)
    assert tools.get_product_limits(4) is configured.products[0]


def test_get_product_limits_resolves_all_five_configured_product_ids():
    configured = tools.load_product_stability_rules()

    assert len(configured.products) == 5
    for rule in configured.products:
        assert tools.get_product_limits(rule.product_id) == rule


def test_get_product_limits_unknown_product(monkeypatch):
    monkeypatch.setattr(tools, "load_product_stability_rules", lambda: SimpleNamespace(products=()))
    with pytest.raises(tools.ProductLimitsNotFoundError):
        tools.get_product_limits(404)


def _settings():
    return IngestionSettings(
        project_root=Path("."), ollama_base_url="http://localhost:11434",
        embedding_model="nomic-embed-text", ollama_timeout_seconds=30,
        embedding_batch_size=4, chunk_size_chars=1200, chunk_overlap_chars=200,
    )


def test_search_sop_preserves_source_and_citation_metadata(monkeypatch):
    chunk = RetrievedChunk(
        "C1", 17, "docs/sop/stability.md", "stability.md", "Excursions", 3,
        "Source text", 0.82,
    )
    captured = {}

    def retrieve(query, session, settings, **kwargs):
        captured.update(query=query, session=session, settings=settings, **kwargs)
        return [chunk]

    monkeypatch.setattr(tools, "retrieve_chunks", retrieve)
    session = object()
    result = tools.search_sop(
        "excursion rules", session, settings=_settings(), product_name="VaxGuard-Alpha"
    )
    assert result.chunks == (chunk,)
    assert result.chunks[0].citation_id == "C1"
    assert result.chunks[0].source_name == "stability.md"
    assert result.chunks[0].section_title == "Excursions"
    assert result.chunks[0].chunk_id == 17
    assert captured["session"] is session
    assert captured["source_path_prefixes"] == ("docs/sop/",)
    assert captured["source_paths"] == (
        "docs/stability/stability-rules-overview.md",
        "docs/stability/VaxGuard-Alpha.md",
    )


def test_search_sop_without_product_keeps_only_general_knowledge_sources(monkeypatch):
    captured = {}

    def retrieve(_query, _session, _settings, **kwargs):
        captured.update(kwargs)
        return []

    monkeypatch.setattr(tools, "retrieve_chunks", retrieve)
    tools.search_sop("rules", object(), settings=_settings())
    assert captured["source_path_prefixes"] == ("docs/sop/",)
    assert captured["source_paths"] == ("docs/stability/stability-rules-overview.md",)


def test_search_sop_empty_retrieval(monkeypatch):
    monkeypatch.setattr(tools, "retrieve_chunks", lambda *_args, **_kwargs: [])
    assert tools.search_sop("no match", object(), settings=_settings()).chunks == ()
