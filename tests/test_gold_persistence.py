"""G6 persistence mapping and PostgreSQL transactional acceptance tests."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session

from coldchain_sentinel.database.models import (
    Excursion, LoggerReading, Product, Shipment, ShipmentExcursionSummary,
)
from coldchain_sentinel.pipeline.excursion_detection import detect_shipment_excursions
from coldchain_sentinel.pipeline.exposure_calculation import ShipmentCoverage, calculate_exposure
from coldchain_sentinel.pipeline.gold_persistence import persist_shipment_gold
from coldchain_sentinel.pipeline.mkt_calculation import (
    MKTCalculationStatus,
    MKTResultScope,
    calculate_shipment_mkt,
)
from coldchain_sentinel.pipeline.product_rule_evaluation import evaluate_product_rules
from coldchain_sentinel.product_stability import load_product_stability_rules

RULE = load_product_stability_rules().products[0]
BASE = datetime(2026, 12, 1, tzinfo=UTC)


def _results(shipment_id: str, points: list[tuple[int, str]]):
    readings = [
        LoggerReading(
            reading_id=index,
            shipment_id=shipment_id,
            recorded_at=BASE + timedelta(minutes=minute),
            temperature_celsius=Decimal(value),
        )
        for index, (minute, value) in enumerate(points, 1)
    ]
    detection = detect_shipment_excursions(readings, RULE, shipment_id=shipment_id)
    coverage = ShipmentCoverage(shipment_id, len(readings), 0, True)
    exposure = calculate_exposure(detection, RULE, coverage)
    mkt = calculate_shipment_mkt(readings, coverage)
    evaluation = evaluate_product_rules(detection, exposure, RULE, mkt)
    peak = max((r.temperature_celsius for r in readings), default=None)
    return readings, detection, exposure, mkt, evaluation, peak


class CaptureSession:
    def __init__(self) -> None:
        self.added: list[object] = []
        self.executions = 0

    def execute(self, _statement: object) -> None:
        self.executions += 1

    def add(self, item: object) -> None:
        self.added.append(item)


def test_invalid_exposure_is_rejected_before_existing_rows_are_deleted() -> None:
    _, detection, exposure, mkt, evaluation, peak = _results("SHP-X", [(0, "9"), (5, "8")])
    bad_exposure = replace(exposure, episodes=())
    session = CaptureSession()
    with pytest.raises(ValueError, match="do not match exactly"):
        persist_shipment_gold(session, "SHP-X", detection, bad_exposure, mkt,
                              evaluation, total_readings=2, peak_temperature_c=peak)
    assert session.executions == 0
    assert session.added == []


def test_incomplete_episode_mapping_has_null_end_and_duration() -> None:
    _, detection, exposure, mkt, evaluation, peak = _results("SHP-X", [(0, "9"), (5, "9")])
    session = CaptureSession()
    persist_shipment_gold(session, "SHP-X", detection, exposure, mkt, evaluation,
                          total_readings=2, peak_temperature_c=peak)
    row = next(item for item in session.added if isinstance(item, Excursion))
    assert row.episode_status == "INCOMPLETE"
    assert row.end_time is None and row.duration_minutes is None


def test_gold_evaluation_reason_codes_are_persisted_from_g5_result() -> None:
    _, detection, exposure, mkt, evaluation, peak = _results(
        "SHP-X", [(0, "9"), (5, "8")]
    )
    session = CaptureSession()
    persist_shipment_gold(
        session,
        "SHP-X",
        detection,
        exposure,
        mkt,
        evaluation,
        total_readings=2,
        peak_temperature_c=peak,
    )
    summary = next(
        item for item in session.added if isinstance(item, ShipmentExcursionSummary)
    )
    assert summary.evaluation_reasons == [
        {"code": reason.code, "explanation": reason.explanation}
        for reason in evaluation.reasons
    ]


@pytest.mark.parametrize("scope", list(MKTResultScope))
def test_mkt_scope_is_persisted_with_gold_value(scope: MKTResultScope) -> None:
    _, detection, exposure, mkt, evaluation, peak = _results(
        "SHP-X", [(0, "9"), (5, "8")]
    )
    session = CaptureSession()
    persist_shipment_gold(
        session,
        "SHP-X",
        detection,
        exposure,
        replace(
            mkt,
            scope=scope,
            status=(
                MKTCalculationStatus.NOT_EVALUATED
                if scope is MKTResultScope.NOT_EVALUATED
                else MKTCalculationStatus.CALCULATED
            ),
            mkt_celsius=(None if scope is MKTResultScope.NOT_EVALUATED else mkt.mkt_celsius),
            display_mkt_celsius=(
                None if scope is MKTResultScope.NOT_EVALUATED else mkt.display_mkt_celsius
            ),
            coverage_complete=scope is MKTResultScope.COMPLETE_SHIPMENT,
        ),
        evaluation,
        total_readings=2,
        peak_temperature_c=peak,
    )
    summary = next(
        item for item in session.added if isinstance(item, ShipmentExcursionSummary)
    )
    assert summary.mkt_scope == scope.value


@pytest.fixture
def gold_db(isolated_postgres_connection):
    connection = isolated_postgres_connection
    tables = set(inspect(connection).get_table_names())
    if not {"excursions", "shipment_excursion_summary"}.issubset(tables):
        pytest.fail("Isolated test database is unmigrated; run the documented Alembic command")
    columns = {column["name"] for column in inspect(connection).get_columns("excursions")}
    if "episode_status" not in columns:
        pytest.fail("Isolated test database lacks G6 migration b61f4c6e2a10")
    summary_columns = {
        column["name"]
        for column in inspect(connection).get_columns("shipment_excursion_summary")
    }
    if "evaluation_reasons" not in summary_columns:
        pytest.fail("Isolated test database lacks Gold evaluation reason migration c5d8a2b137e4")
    if "mkt_scope" not in summary_columns:
        pytest.fail("Isolated test database lacks MKT scope migration d82f1b7c9a30")
    return connection


def _seed_shipment(connection, suffix: str) -> str:
    shipment_id = f"G6-{suffix}"
    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        with session.begin():
            product_id = 900000 + int(suffix[-5:], 16) % 9000
            product = Product(product_id=product_id, product_name=f"G6-{suffix}",
                min_temperature_c=Decimal("2"), max_temperature_c=Decimal("8"), description="test")
            session.add(product)
            session.add(Shipment(shipment_id=shipment_id, product_id=product_id,
                logger_id=f"LOG-{suffix}", lane="test", carrier="test", origin="a",
                destination="b", dispatch_time=BASE, delivery_time=BASE + timedelta(hours=1)))
    return shipment_id


def _db_persist(connection, shipment_id: str, points: list[tuple[int, str]]) -> None:
    readings, detection, exposure, mkt, evaluation, peak = _results(shipment_id, points)
    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        with session.begin():
            persist_shipment_gold(session, shipment_id, detection, exposure, mkt,
                evaluation, total_readings=len(readings), peak_temperature_c=peak)


def _rows(connection, model, shipment_id: str):
    # Connection.execute() treats this as Core and scalar() returns the first
    # selected column (the integer primary key). Use an ORM Session to materialize
    # mapped instances while remaining bound to the fixture's outer transaction.
    with Session(bind=connection, join_transaction_mode="create_savepoint") as session:
        return session.scalars(
            select(model).where(model.shipment_id == shipment_id)
        ).all()


def test_complete_and_gap_affected_episodes_persist(gold_db) -> None:
    complete_id = _seed_shipment(gold_db, uuid4().hex[:8])
    _db_persist(gold_db, complete_id, [(0, "9"), (5, "9"), (10, "8")])
    complete = _rows(gold_db, Excursion, complete_id)[0]
    assert (complete.episode_status, complete.duration_minutes, complete.end_time) == ("COMPLETE", Decimal("10.00"), BASE + timedelta(minutes=10))

    gap_id = _seed_shipment(gold_db, uuid4().hex[:8])
    _db_persist(gold_db, gap_id, [(0, "9"), (5, "9"), (25, "8")])
    gap = _rows(gold_db, Excursion, gap_id)[0]
    assert gap.episode_status == "GAP_AFFECTED"
    assert gap.end_time == BASE + timedelta(minutes=5)
    assert gap.duration_minutes == Decimal("5.00")


def test_no_excursion_summary_and_idempotent_rerun(gold_db) -> None:
    shipment_id = _seed_shipment(gold_db, uuid4().hex[:8])
    points = [(0, "2"), (5, "8")]
    _db_persist(gold_db, shipment_id, points)
    summary1 = _rows(gold_db, ShipmentExcursionSummary, shipment_id)[0]
    assert not _rows(gold_db, Excursion, shipment_id)
    assert summary1.total_readings == 2 and summary1.excursion_count == 0
    assert summary1.peak_temperature_c == Decimal("8.0000")
    _db_persist(gold_db, shipment_id, [(0, "9"), (5, "8")])
    _db_persist(gold_db, shipment_id, points)
    assert not _rows(gold_db, Excursion, shipment_id)
    summaries = _rows(gold_db, ShipmentExcursionSummary, shipment_id)
    assert len(summaries) == 1 and summaries[0].excursion_count == 0


def test_failed_replacement_rolls_back_and_isolated_by_shipment(gold_db) -> None:
    first = _seed_shipment(gold_db, uuid4().hex[:8])
    second = _seed_shipment(gold_db, uuid4().hex[:8])
    _db_persist(gold_db, first, [(0, "9"), (5, "8")])
    _db_persist(gold_db, second, [(0, "9"), (5, "8")])
    before_second = [(r.start_time, r.end_time, r.episode_status) for r in _rows(gold_db, Excursion, second)]
    readings, detection, exposure, mkt, evaluation, peak = _results(first, [(0, "2"), (5, "8")])
    with pytest.raises(RuntimeError, match="forced flush failure"):
        with Session(bind=gold_db, join_transaction_mode="create_savepoint") as session:
            with session.begin():
                persist_shipment_gold(session, first, detection, exposure, mkt, evaluation,
                    total_readings=len(readings), peak_temperature_c=peak)
                session.flush()
                raise RuntimeError("forced flush failure")
    assert len(_rows(gold_db, Excursion, first)) == 1
    after_second = [(r.start_time, r.end_time, r.episode_status) for r in _rows(gold_db, Excursion, second)]
    assert after_second == before_second
