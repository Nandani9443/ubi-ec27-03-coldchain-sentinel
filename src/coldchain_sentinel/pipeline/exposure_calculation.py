"""Pure duration and cumulative exposure calculations for Gold episodes."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from enum import StrEnum
from typing import Literal

from coldchain_sentinel.pipeline.excursion_detection import (
    DirectionalEvent,
    EpisodeStatus,
    ExcursionDetectionResult,
    ExcursionDirection,
)
from coldchain_sentinel.product_stability import DurationLimit, ProductStabilityRule

CumulativeScope = Literal["low_and_high_events_shared", "high_events_only"]
_MICROSECONDS_PER_MINUTE = Decimal(60_000_000)


class LimitComparisonStatus(StrEnum):
    WITHIN_LIMIT = "WITHIN_LIMIT"
    EXCEEDED = "EXCEEDED"
    INDETERMINATE = "INDETERMINATE"


@dataclass(frozen=True, slots=True)
class EpisodeExposure:
    episode_id: int
    status: EpisodeStatus
    duration_minutes: Decimal | None
    minimum_temperature_c: Decimal
    maximum_temperature_c: Decimal
    directional_event_ids: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class ShipmentCoverage:
    """Caller-supplied Silver evidence needed to assess shipment coverage.

    ``silver_quality_complete`` is supplied by the caller from the relevant Silver
    checks. The caller must derive this metadata from the same shipment readings used
    by G2. Matching shipment IDs and counts do not prove that two reading sets are
    identical. ``None`` means coverage could not be established from available evidence.
    """

    shipment_id: str | None
    valid_reading_count: int | None
    silver_gap_count: int | None
    silver_quality_complete: bool | None


@dataclass(frozen=True, slots=True)
class CumulativeExposure:
    scope: CumulativeScope
    observed_duration_minutes: Decimal
    contributing_episode_ids: tuple[int, ...]
    gap_affected_episode_ids: tuple[int, ...]
    incomplete_episode_ids: tuple[int, ...]
    coverage: ShipmentCoverage | None
    complete: bool


@dataclass(frozen=True, slots=True)
class ExposureCalculationResult:
    episodes: tuple[EpisodeExposure, ...]
    cumulative: CumulativeExposure


@dataclass(frozen=True, slots=True)
class DurationLimitComparison:
    status: LimitComparisonStatus
    observed_duration_minutes: Decimal | None
    limit_minutes: Decimal
    inclusive: bool


def _utc(value: datetime, field_name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{field_name} must be a timezone-aware datetime")
    return value.astimezone(UTC)


def _duration_minutes(start_time: datetime, end_time: datetime) -> Decimal:
    elapsed = end_time - start_time
    microseconds = (
        (elapsed.days * 86_400 + elapsed.seconds) * 1_000_000
        + elapsed.microseconds
    )
    return Decimal(microseconds) / _MICROSECONDS_PER_MINUTE


def _finite_nonnegative_decimal(value: Decimal, field_name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite() or value < 0:
        raise ValueError(f"{field_name} must be a finite non-negative Decimal")
    return value


def _finite_decimal(value: Decimal, field_name: str) -> Decimal:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{field_name} must be a finite Decimal")
    return value


def _validated_episodes(
    detection: ExcursionDetectionResult,
) -> tuple[EpisodeExposure, ...]:
    event_by_id: dict[int, DirectionalEvent] = {}
    for event in detection.directional_events:
        if (
            isinstance(event.event_id, bool)
            or not isinstance(event.event_id, int)
            or event.event_id <= 0
        ):
            raise ValueError("directional event IDs must be positive integers")
        if event.event_id in event_by_id:
            raise ValueError(f"duplicate directional event ID: {event.event_id}")
        if (
            isinstance(event.episode_id, bool)
            or not isinstance(event.episode_id, int)
            or event.episode_id <= 0
        ):
            raise ValueError("directional event episode IDs must be positive integers")
        try:
            ExcursionDirection(event.direction)
        except ValueError:
            raise ValueError(f"invalid direction for event {event.event_id}") from None

        event_start = _utc(event.start_time, f"event {event.event_id} start_time")
        event_last = _utc(
            event.last_reading_time, f"event {event.event_id} last_reading_time"
        )
        if event_last < event_start:
            raise ValueError(f"event {event.event_id} ends before it starts")
        minimum = _finite_decimal(
            event.min_temperature_c, f"event {event.event_id} min_temperature_c"
        )
        maximum = _finite_decimal(
            event.max_temperature_c, f"event {event.event_id} max_temperature_c"
        )
        if minimum > maximum:
            raise ValueError(f"event {event.event_id} minimum exceeds its maximum")
        event_by_id[event.event_id] = event

    result: list[EpisodeExposure] = []
    seen_event_ids: set[int] = set()
    seen_episode_ids: set[int] = set()
    for episode in detection.episodes:
        if (
            isinstance(episode.episode_id, bool)
            or not isinstance(episode.episode_id, int)
            or episode.episode_id <= 0
        ):
            raise ValueError("episode IDs must be positive integers")
        if episode.episode_id in seen_episode_ids:
            raise ValueError(f"duplicate episode ID: {episode.episode_id}")
        seen_episode_ids.add(episode.episode_id)
        try:
            status = EpisodeStatus(episode.status)
        except ValueError:
            raise ValueError(f"invalid status for episode {episode.episode_id}") from None

        start_time = _utc(episode.start_time, f"episode {episode.episode_id} start_time")
        if status is EpisodeStatus.INCOMPLETE:
            if episode.end_time is not None:
                raise ValueError(
                    f"incomplete episode {episode.episode_id} must have no end_time"
                )
            if episode.recovery_reading_timestamp is not None:
                raise ValueError(
                    f"incomplete episode {episode.episode_id} must have no recovery reading"
                )
            duration = None
        else:
            if episode.end_time is None:
                raise ValueError(
                    f"{status.value} episode {episode.episode_id} requires an end_time"
                )
            end_time = _utc(
                episode.end_time, f"episode {episode.episode_id} end_time"
            )
            if end_time < start_time:
                raise ValueError(f"episode {episode.episode_id} ends before it starts")
            duration = _duration_minutes(start_time, end_time)

        event_ids = tuple(episode.directional_event_ids)
        if not event_ids:
            raise ValueError(f"episode {episode.episode_id} has no directional events")
        linked_events: list[DirectionalEvent] = []
        for event_id in event_ids:
            if event_id in seen_event_ids:
                raise ValueError(f"directional event {event_id} is linked more than once")
            event = event_by_id.get(event_id)
            if event is None:
                raise ValueError(f"episode {episode.episode_id} references missing event {event_id}")
            if event.episode_id != episode.episode_id:
                raise ValueError(
                    f"event {event_id} episode_id does not match its linked episode"
                )
            event_start = _utc(event.start_time, f"event {event_id} start_time")
            event_last = _utc(event.last_reading_time, f"event {event_id} last_reading_time")
            if event_start < start_time or (episode.end_time is not None and event_last > end_time):
                raise ValueError(f"event {event_id} timestamps fall outside its episode")
            seen_event_ids.add(event_id)
            linked_events.append(event)

        first_event_start = _utc(
            linked_events[0].start_time,
            f"first event for episode {episode.episode_id} start_time",
        )
        if first_event_start != start_time:
            raise ValueError(
                f"first directional event for episode {episode.episode_id} "
                "must start at the episode start_time"
            )
        last_observed_out_of_range = max(
            _utc(event.last_reading_time, f"event {event.event_id} last_reading_time")
            for event in linked_events
        )
        if status is EpisodeStatus.GAP_AFFECTED and end_time != last_observed_out_of_range:
            raise ValueError(
                f"GAP_AFFECTED episode {episode.episode_id} end_time must equal "
                "the last observed out-of-range timestamp"
            )
        if status is EpisodeStatus.GAP_AFFECTED and episode.recovery_reading_timestamp is not None:
            raise ValueError(
                f"GAP_AFFECTED episode {episode.episode_id} must have no recovery reading"
            )
        if status is EpisodeStatus.COMPLETE:
            if episode.recovery_reading_timestamp is None:
                raise ValueError(
                    f"COMPLETE episode {episode.episode_id} requires recovery reading evidence"
                )
            recovery_time = _utc(
                episode.recovery_reading_timestamp,
                f"episode {episode.episode_id} recovery_reading_timestamp",
            )
            if end_time != recovery_time:
                raise ValueError(
                    f"COMPLETE episode {episode.episode_id} end_time must equal "
                    "its recovery-reading timestamp"
                )
            if recovery_time <= last_observed_out_of_range:
                raise ValueError(
                    f"COMPLETE episode {episode.episode_id} recovery reading must follow "
                    "the last observed out-of-range timestamp"
                )

        event_minima = [event.min_temperature_c for event in linked_events]
        event_maxima = [event.max_temperature_c for event in linked_events]
        result.append(
            EpisodeExposure(
                episode_id=episode.episode_id,
                status=status,
                duration_minutes=duration,
                minimum_temperature_c=min(event_minima),
                maximum_temperature_c=max(event_maxima),
                directional_event_ids=event_ids,
            )
        )

    if seen_event_ids != set(event_by_id):
        orphan_ids = sorted(set(event_by_id) - seen_event_ids)
        raise ValueError(f"directional events are not linked to episodes: {orphan_ids}")
    return tuple(result)


def _validate_duration_limit(limit: DurationLimit) -> None:
    if not isinstance(limit.minutes, Decimal) or not limit.minutes.is_finite() or limit.minutes <= 0:
        raise ValueError("duration limit minutes must be a finite positive Decimal")
    if not isinstance(limit.inclusive, bool):
        raise ValueError("duration limit inclusive flag must be a boolean")


def calculate_exposure(
    detection: ExcursionDetectionResult,
    product_rule: ProductStabilityRule,
    coverage: ShipmentCoverage | None = None,
) -> ExposureCalculationResult:
    """Calculate episode durations/extrema and scope-based observed exposure.

    ``coverage`` must come from the caller's Silver reading and data-quality review.
    Its shipment ID and valid-reading count are checked against G2's input metadata.
    This does not establish dataset identity: the caller must ensure both inputs refer
    to the same Silver snapshot. Missing coverage never implies a complete timeline.
    """
    if detection.shipment_id is not None and (
        not isinstance(detection.shipment_id, str) or not detection.shipment_id
    ):
        raise ValueError("detection.shipment_id must be a non-empty string or None")
    if (
        isinstance(detection.reading_count, bool)
        or not isinstance(detection.reading_count, int)
        or detection.reading_count < 0
    ):
        raise ValueError("detection.reading_count must be a non-negative integer")
    limit = product_rule.maximum_cumulative
    _validate_duration_limit(limit)
    scope = limit.applies_to
    if scope not in ("low_and_high_events_shared", "high_events_only"):
        raise ValueError(f"unsupported cumulative exposure scope: {scope}")
    if coverage is not None:
        if coverage.shipment_id is not None and (
            not isinstance(coverage.shipment_id, str) or not coverage.shipment_id
        ):
            raise ValueError("coverage.shipment_id must be a non-empty string or None")
        if coverage.shipment_id is not None and coverage.shipment_id != detection.shipment_id:
            raise ValueError(
                "coverage.shipment_id does not match the detected shipment"
            )
        if (
            coverage.valid_reading_count is not None
            and coverage.valid_reading_count != detection.reading_count
        ):
            raise ValueError(
                "coverage.valid_reading_count does not match the detected reading count"
            )
        if coverage.valid_reading_count is not None and (
            isinstance(coverage.valid_reading_count, bool)
            or not isinstance(coverage.valid_reading_count, int)
            or coverage.valid_reading_count < 0
        ):
            raise ValueError("coverage.valid_reading_count must be a non-negative integer or None")
        if coverage.silver_gap_count is not None and (
            isinstance(coverage.silver_gap_count, bool)
            or not isinstance(coverage.silver_gap_count, int)
            or coverage.silver_gap_count < 0
        ):
            raise ValueError("coverage.silver_gap_count must be a non-negative integer or None")
        if coverage.silver_quality_complete is not None and not isinstance(
            coverage.silver_quality_complete, bool
        ):
            raise ValueError("coverage.silver_quality_complete must be a boolean or None")

    episodes = _validated_episodes(detection)
    directions_by_episode: dict[int, set[ExcursionDirection]] = {
        episode.episode_id: set() for episode in episodes
    }
    for event in detection.directional_events:
        directions_by_episode[event.episode_id].add(ExcursionDirection(event.direction))

    if scope == "high_events_only":
        for episode_id, directions in directions_by_episode.items():
            if ExcursionDirection.HIGH in directions and ExcursionDirection.LOW in directions:
                raise ValueError(
                    f"episode {episode_id} contains mixed HIGH/LOW events; "
                    "high_events_only cumulative attribution is unsupported"
                )

    cumulative_minutes = Decimal(0)
    contributing_ids: list[int] = []
    gap_ids = tuple(
        episode.episode_id
        for episode in episodes
        if episode.status is EpisodeStatus.GAP_AFFECTED
    )
    incomplete_ids = tuple(
        episode.episode_id
        for episode in episodes
        if episode.status is EpisodeStatus.INCOMPLETE
    )

    for episode in episodes:
        qualifies = scope == "low_and_high_events_shared" or (
            ExcursionDirection.HIGH in directions_by_episode[episode.episode_id]
        )
        if qualifies and episode.duration_minutes is not None:
            cumulative_minutes += episode.duration_minutes
            contributing_ids.append(episode.episode_id)

    cumulative = CumulativeExposure(
        scope=scope,
        observed_duration_minutes=cumulative_minutes,
        contributing_episode_ids=tuple(contributing_ids),
        gap_affected_episode_ids=gap_ids,
        incomplete_episode_ids=incomplete_ids,
        coverage=coverage,
        complete=(
            coverage is not None
            and coverage.shipment_id is not None
            and coverage.valid_reading_count is not None
            and coverage.valid_reading_count > 0
            and coverage.silver_gap_count == 0
            and coverage.silver_quality_complete is True
            and not gap_ids
            and not incomplete_ids
        ),
    )
    return ExposureCalculationResult(episodes=episodes, cumulative=cumulative)


def compare_duration_to_limit(
    duration_minutes: Decimal | None,
    limit: DurationLimit,
    *,
    complete: bool = True,
) -> DurationLimitComparison:
    """Compare observed duration to a configured limit without a disposition status.

    An observed exceedance is conclusive even when the observation is incomplete.
    An under-limit value from incomplete evidence is INDETERMINATE, never a pass.
    """
    _validate_duration_limit(limit)
    if not isinstance(complete, bool):
        raise ValueError("complete must be a boolean")
    if duration_minutes is not None:
        if (
            not isinstance(duration_minutes, Decimal)
            or not duration_minutes.is_finite()
            or duration_minutes < 0
        ):
            raise ValueError("duration_minutes must be a finite non-negative Decimal")

    if duration_minutes is None:
        status = LimitComparisonStatus.INDETERMINATE
    else:
        exceeded = (
            duration_minutes > limit.minutes
            if limit.inclusive
            else duration_minutes >= limit.minutes
        )
        if exceeded:
            status = LimitComparisonStatus.EXCEEDED
        elif complete:
            status = LimitComparisonStatus.WITHIN_LIMIT
        else:
            status = LimitComparisonStatus.INDETERMINATE

    return DurationLimitComparison(
        status=status,
        observed_duration_minutes=duration_minutes,
        limit_minutes=limit.minutes,
        inclusive=limit.inclusive,
    )
