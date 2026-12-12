"""Pure detection of directional excursions and continuous episodes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Iterable

from coldchain_sentinel.database.models import LoggerReading
from coldchain_sentinel.product_stability import (
    ExcursionBand,
    ProductStabilityRule,
    TemperatureBoundary,
)

_MAX_READING_GAP = timedelta(minutes=15)


class ExcursionDirection(StrEnum):
    HIGH = "HIGH"
    LOW = "LOW"


class EpisodeStatus(StrEnum):
    COMPLETE = "COMPLETE"
    GAP_AFFECTED = "GAP_AFFECTED"
    INCOMPLETE = "INCOMPLETE"


@dataclass(frozen=True, slots=True)
class TemperatureClassification:
    """Normal/out-of-range direction and permitted-band membership for a reading."""

    direction: ExcursionDirection | None
    within_permitted_band: bool | None


@dataclass(frozen=True, slots=True)
class DirectionalEvent:
    """One observed HIGH or LOW segment belonging to a continuous episode.

    ``last_reading_time`` is the timestamp of the last reading in this direction;
    it is not an exposure end-time or a calculated duration.
    """

    event_id: int
    episode_id: int
    direction: ExcursionDirection
    start_time: datetime
    last_reading_time: datetime
    min_temperature_c: Decimal
    max_temperature_c: Decimal


@dataclass(frozen=True, slots=True)
class ContinuousEpisode:
    """Continuous out-of-normal episode, with a null end while incomplete."""

    episode_id: int
    start_time: datetime
    end_time: datetime | None
    status: EpisodeStatus
    directional_event_ids: tuple[int, ...]
    recovery_reading_timestamp: datetime | None


@dataclass(frozen=True, slots=True)
class ExcursionDetectionResult:
    episodes: tuple[ContinuousEpisode, ...]
    directional_events: tuple[DirectionalEvent, ...]
    shipment_id: str | None
    reading_count: int


def _contains(
    value: Decimal,
    minimum: TemperatureBoundary,
    maximum: TemperatureBoundary,
) -> bool:
    above_minimum = value > minimum.value or (
        value == minimum.value and minimum.inclusive
    )
    below_maximum = value < maximum.value or (
        value == maximum.value and maximum.inclusive
    )
    return above_minimum and below_maximum


def _within_band(value: Decimal, band: ExcursionBand) -> bool:
    if band.status != "PERMITTED":
        return False
    assert band.minimum_c is not None and band.maximum_c is not None
    return _contains(value, band.minimum_c, band.maximum_c)


def classify_temperature(
    temperature_c: Decimal, product_rule: ProductStabilityRule
) -> TemperatureClassification:
    """Classify one Celsius value without making a shipment-level rule decision."""
    if not isinstance(temperature_c, Decimal) or not temperature_c.is_finite():
        raise ValueError("temperature_c must be a finite Decimal value")

    if _contains(
        temperature_c,
        product_rule.normal_minimum_c,
        product_rule.normal_maximum_c,
    ):
        return TemperatureClassification(direction=None, within_permitted_band=None)

    below_normal = temperature_c < product_rule.normal_minimum_c.value or (
        temperature_c == product_rule.normal_minimum_c.value
        and not product_rule.normal_minimum_c.inclusive
    )
    if below_normal:
        return TemperatureClassification(
            direction=ExcursionDirection.LOW,
            within_permitted_band=_within_band(
                temperature_c, product_rule.permitted_low_band
            ),
        )
    return TemperatureClassification(
        direction=ExcursionDirection.HIGH,
        within_permitted_band=_within_band(
            temperature_c, product_rule.permitted_high_band
        ),
    )


def _utc_timestamp(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("reading timestamps must be timezone-aware")
    return value.astimezone(UTC)


def detect_shipment_excursions(
    readings: Iterable[LoggerReading],
    product_rule: ProductStabilityRule,
    *,
    shipment_id: str | None = None,
) -> ExcursionDetectionResult:
    """Form directional segments and continuous episodes from ordered readings.

    Readings must belong to one shipment and be strictly ordered by timestamp. The
    product rule must correspond to that shipment's product. IDs are deterministic,
    one-based ordinals within this result and remain in memory only.
    """
    if shipment_id is not None and (not isinstance(shipment_id, str) or not shipment_id):
        raise ValueError("shipment_id must be a non-empty string or None")
    episodes: list[ContinuousEpisode] = []
    events: list[DirectionalEvent] = []
    episode_event_ids: list[int] = []
    active_episode_id: int | None = None
    active_episode_start: datetime | None = None
    active_episode_last_out_of_range: datetime | None = None
    active_direction: ExcursionDirection | None = None
    previous_timestamp: datetime | None = None
    result_shipment_id = shipment_id
    reading_count = 0

    def finish_directional_event() -> None:
        nonlocal active_direction
        active_direction = None

    def finish_episode(status: EpisodeStatus, end_time: datetime | None) -> None:
        nonlocal active_episode_id, active_episode_start
        nonlocal active_episode_last_out_of_range, episode_event_ids
        if active_episode_id is None or active_episode_start is None:
            return
        episodes.append(
            ContinuousEpisode(
                episode_id=active_episode_id,
                start_time=active_episode_start,
                end_time=end_time,
                status=status,
                directional_event_ids=tuple(episode_event_ids),
                recovery_reading_timestamp=(
                    end_time if status is EpisodeStatus.COMPLETE else None
                ),
            )
        )
        active_episode_id = None
        active_episode_start = None
        active_episode_last_out_of_range = None
        episode_event_ids = []

    for reading in readings:
        if result_shipment_id is None:
            result_shipment_id = reading.shipment_id
        elif reading.shipment_id != result_shipment_id:
            raise ValueError("readings must belong to a single shipment")
        reading_count += 1

        timestamp = _utc_timestamp(reading.recorded_at)
        temperature = reading.temperature_celsius
        classification = classify_temperature(temperature, product_rule)

        if previous_timestamp is not None:
            if timestamp <= previous_timestamp:
                raise ValueError("readings must have strictly increasing timestamps")
            if timestamp - previous_timestamp > _MAX_READING_GAP:
                if active_episode_id is not None:
                    finish_directional_event()
                    finish_episode(
                        EpisodeStatus.GAP_AFFECTED,
                        active_episode_last_out_of_range,
                    )

        if classification.direction is None:
            if active_episode_id is not None:
                finish_directional_event()
                finish_episode(EpisodeStatus.COMPLETE, timestamp)
        else:
            if active_episode_id is None:
                active_episode_id = len(episodes) + 1
                active_episode_start = timestamp
            if active_direction != classification.direction:
                finish_directional_event()
                event_id = len(events) + 1
                event = DirectionalEvent(
                    event_id=event_id,
                    episode_id=active_episode_id,
                    direction=classification.direction,
                    start_time=timestamp,
                    last_reading_time=timestamp,
                    min_temperature_c=temperature,
                    max_temperature_c=temperature,
                )
                events.append(event)
                episode_event_ids.append(event_id)
                active_direction = classification.direction
            else:
                prior = events[-1]
                events[-1] = DirectionalEvent(
                    event_id=prior.event_id,
                    episode_id=prior.episode_id,
                    direction=prior.direction,
                    start_time=prior.start_time,
                    last_reading_time=timestamp,
                    min_temperature_c=min(prior.min_temperature_c, temperature),
                    max_temperature_c=max(prior.max_temperature_c, temperature),
                )
            active_episode_last_out_of_range = timestamp

        previous_timestamp = timestamp

    if active_episode_id is not None:
        finish_episode(EpisodeStatus.INCOMPLETE, None)

    return ExcursionDetectionResult(
        episodes=tuple(episodes),
        directional_events=tuple(events),
        shipment_id=result_shipment_id,
        reading_count=reading_count,
    )
