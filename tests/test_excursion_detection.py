"""Unit tests for Gold G2 excursion and continuous-episode detection."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

import pytest

from coldchain_sentinel.database.models import LoggerReading
from coldchain_sentinel.pipeline.excursion_detection import (
    EpisodeStatus,
    ExcursionDirection,
    classify_temperature,
    detect_shipment_excursions,
)
from coldchain_sentinel.product_stability import (
    load_product_stability_rules,
)

_BASE = datetime(2026, 12, 1, tzinfo=UTC)
_RULES = load_product_stability_rules()
_VAX_GUARD = _RULES.products[0]
_ULTRACOLD = _RULES.products[3]


def _reading(
    minute: int,
    temperature_c: str,
    *,
    shipment_id: str = "SHIP-1",
    timestamp: datetime | None = None,
) -> LoggerReading:
    return LoggerReading(
        reading_id=minute + 1,
        shipment_id=shipment_id,
        recorded_at=timestamp or _BASE + timedelta(minutes=minute),
        temperature_celsius=Decimal(temperature_c),
    )


def test_normal_readings_at_both_inclusive_boundaries_create_no_events() -> None:
    result = detect_shipment_excursions(
        [_reading(0, "2"), _reading(5, "8")], _VAX_GUARD
    )

    assert result.episodes == ()
    assert result.directional_events == ()
    assert classify_temperature(Decimal("2"), _VAX_GUARD).direction is None
    assert classify_temperature(Decimal("8"), _VAX_GUARD).direction is None


def test_consecutive_high_readings_form_one_event_and_complete_episode() -> None:
    result = detect_shipment_excursions(
        [_reading(0, "9"), _reading(5, "10"), _reading(10, "8")], _VAX_GUARD
    )

    assert len(result.episodes) == 1
    episode = result.episodes[0]
    assert episode.status is EpisodeStatus.COMPLETE
    assert episode.start_time == _BASE
    assert episode.end_time == _BASE + timedelta(minutes=10)
    assert episode.recovery_reading_timestamp == _BASE + timedelta(minutes=10)
    assert episode.directional_event_ids == (1,)
    assert result.shipment_id == "SHIP-1"
    assert result.reading_count == 3

    assert len(result.directional_events) == 1
    event = result.directional_events[0]
    assert event.direction is ExcursionDirection.HIGH
    assert event.episode_id == episode.episode_id
    assert event.start_time == _BASE
    assert event.last_reading_time == _BASE + timedelta(minutes=5)
    assert event.min_temperature_c == Decimal("9")
    assert event.max_temperature_c == Decimal("10")


def test_consecutive_low_readings_form_one_low_event() -> None:
    result = detect_shipment_excursions(
        [_reading(0, "1"), _reading(5, "0"), _reading(10, "2")], _VAX_GUARD
    )

    assert len(result.episodes) == 1
    assert result.episodes[0].status is EpisodeStatus.COMPLETE
    event = result.directional_events[0]
    assert event.direction is ExcursionDirection.LOW
    assert event.min_temperature_c == Decimal("0")
    assert event.max_temperature_c == Decimal("1")


def test_high_to_low_transition_keeps_one_episode_and_splits_directional_events() -> None:
    result = detect_shipment_excursions(
        [
            _reading(0, "9"),
            _reading(5, "10"),
            _reading(10, "1"),
            _reading(15, "0"),
            _reading(20, "2"),
        ],
        _VAX_GUARD,
    )

    assert len(result.episodes) == 1
    episode = result.episodes[0]
    assert episode.status is EpisodeStatus.COMPLETE
    assert episode.start_time == _BASE
    assert episode.end_time == _BASE + timedelta(minutes=20)
    assert episode.directional_event_ids == (1, 2)
    assert [event.direction for event in result.directional_events] == [
        ExcursionDirection.HIGH,
        ExcursionDirection.LOW,
    ]
    assert {event.episode_id for event in result.directional_events} == {
        episode.episode_id
    }


def test_high_low_high_low_high_transitions_remain_one_episode_with_five_events() -> None:
    result = detect_shipment_excursions(
        [
            _reading(0, "9"),
            _reading(5, "10"),
            _reading(10, "1"),
            _reading(15, "0"),
            _reading(20, "11"),
            _reading(25, "9"),
            _reading(30, "0.5"),
            _reading(35, "1.5"),
            _reading(40, "12"),
            _reading(45, "9"),
        ],
        _VAX_GUARD,
    )

    assert len(result.episodes) == 1
    episode = result.episodes[0]
    assert episode.status is EpisodeStatus.INCOMPLETE
    assert episode.end_time is None
    assert episode.directional_event_ids == (1, 2, 3, 4, 5)
    assert len(result.directional_events) == 5
    assert [event.direction for event in result.directional_events] == [
        ExcursionDirection.HIGH,
        ExcursionDirection.LOW,
        ExcursionDirection.HIGH,
        ExcursionDirection.LOW,
        ExcursionDirection.HIGH,
    ]
    assert {event.episode_id for event in result.directional_events} == {
        episode.episode_id
    }
    assert [
        (event.min_temperature_c, event.max_temperature_c)
        for event in result.directional_events
    ] == [
        (Decimal("9"), Decimal("10")),
        (Decimal("0"), Decimal("1")),
        (Decimal("9"), Decimal("11")),
        (Decimal("0.5"), Decimal("1.5")),
        (Decimal("9"), Decimal("12")),
    ]


def test_return_to_normal_closes_episode_before_a_later_excursion() -> None:
    result = detect_shipment_excursions(
        [
            _reading(0, "9"),
            _reading(5, "8"),
            _reading(10, "1"),
            _reading(15, "2"),
        ],
        _VAX_GUARD,
    )

    assert [episode.episode_id for episode in result.episodes] == [1, 2]
    assert [episode.status for episode in result.episodes] == [
        EpisodeStatus.COMPLETE,
        EpisodeStatus.COMPLETE,
    ]
    assert [episode.start_time for episode in result.episodes] == [
        _BASE,
        _BASE + timedelta(minutes=10),
    ]
    assert [episode.end_time for episode in result.episodes] == [
        _BASE + timedelta(minutes=5),
        _BASE + timedelta(minutes=15),
    ]
    assert [event.episode_id for event in result.directional_events] == [1, 2]


def test_gap_over_15_minutes_marks_episode_and_starts_new_episode() -> None:
    result = detect_shipment_excursions(
        [
            _reading(0, "9"),
            _reading(5, "10"),
            _reading(25, "9"),
            _reading(30, "8"),
        ],
        _VAX_GUARD,
    )

    first, second = result.episodes
    assert first.status is EpisodeStatus.GAP_AFFECTED
    assert first.end_time == _BASE + timedelta(minutes=5)
    assert second.status is EpisodeStatus.COMPLETE
    assert second.start_time == _BASE + timedelta(minutes=25)
    assert second.end_time == _BASE + timedelta(minutes=30)
    assert first.directional_event_ids == (1,)
    assert second.directional_event_ids == (2,)


def test_low_episode_gap_marks_old_episode_and_starts_new_low_episode() -> None:
    result = detect_shipment_excursions(
        [
            _reading(0, "1"),
            _reading(5, "0"),
            _reading(25, "1"),
            _reading(30, "2"),
        ],
        _VAX_GUARD,
    )

    first, second = result.episodes
    assert first.status is EpisodeStatus.GAP_AFFECTED
    assert first.end_time == _BASE + timedelta(minutes=5)
    assert second.status is EpisodeStatus.COMPLETE
    assert second.start_time == _BASE + timedelta(minutes=25)
    assert second.end_time == _BASE + timedelta(minutes=30)
    assert [event.direction for event in result.directional_events] == [
        ExcursionDirection.LOW,
        ExcursionDirection.LOW,
    ]
    assert [event.episode_id for event in result.directional_events] == [1, 2]


def test_normal_reading_after_gap_does_not_create_another_episode() -> None:
    result = detect_shipment_excursions(
        [_reading(0, "9"), _reading(5, "10"), _reading(25, "8")],
        _VAX_GUARD,
    )

    assert len(result.episodes) == 1
    assert result.episodes[0].status is EpisodeStatus.GAP_AFFECTED
    assert result.episodes[0].end_time == _BASE + timedelta(minutes=5)
    assert result.episodes[0].recovery_reading_timestamp is None
    assert result.episodes[0].directional_event_ids == (1,)
    assert len(result.directional_events) == 1


def test_exactly_15_minute_gap_does_not_split_episode() -> None:
    result = detect_shipment_excursions(
        [_reading(0, "9"), _reading(5, "10"), _reading(20, "9"), _reading(25, "8")],
        _VAX_GUARD,
    )

    assert len(result.episodes) == 1
    assert result.episodes[0].status is EpisodeStatus.COMPLETE
    assert result.episodes[0].end_time == _BASE + timedelta(minutes=25)
    assert result.episodes[0].directional_event_ids == (1,)


def test_open_episode_at_end_is_incomplete_with_null_end() -> None:
    result = detect_shipment_excursions(
        [_reading(0, "9"), _reading(5, "10")], _VAX_GUARD
    )

    assert len(result.episodes) == 1
    assert result.episodes[0].status is EpisodeStatus.INCOMPLETE
    assert result.episodes[0].end_time is None
    assert result.episodes[0].recovery_reading_timestamp is None
    assert result.directional_events[0].last_reading_time == _BASE + timedelta(minutes=5)


@pytest.mark.parametrize(
    ("temperature", "direction", "permitted"),
    [
        ("-0.0001", ExcursionDirection.LOW, False),
        ("0", ExcursionDirection.LOW, True),
        ("0.0001", ExcursionDirection.LOW, True),
        ("1.9999", ExcursionDirection.LOW, True),
        ("2", None, None),
        ("8", None, None),
        ("8.0001", ExcursionDirection.HIGH, True),
        ("10", ExcursionDirection.HIGH, True),
        ("10.0001", ExcursionDirection.HIGH, False),
    ],
)
def test_low_high_and_normal_band_boundary_inclusivity(
    temperature: str,
    direction: ExcursionDirection | None,
    permitted: bool | None,
) -> None:
    classification = classify_temperature(Decimal(temperature), _VAX_GUARD)

    assert classification.direction is direction
    assert classification.within_permitted_band is permitted


def test_no_permitted_low_band_still_detects_low_event_as_unpermitted() -> None:
    classification = classify_temperature(Decimal("-80.0001"), _ULTRACOLD)
    result = detect_shipment_excursions(
        [_reading(0, "-80.0001"), _reading(5, "-80")], _ULTRACOLD
    )

    assert classification.direction is ExcursionDirection.LOW
    assert classification.within_permitted_band is False
    assert len(result.episodes) == 1
    assert result.episodes[0].status is EpisodeStatus.COMPLETE
    assert result.directional_events[0].direction is ExcursionDirection.LOW


def test_ultracold_normal_and_high_band_boundaries_are_respected() -> None:
    cases = [
        (Decimal("-80"), None, None),
        (Decimal("-60"), None, None),
        (Decimal("-80.0001"), ExcursionDirection.LOW, False),
        (Decimal("-59.9999"), ExcursionDirection.HIGH, True),
        (Decimal("-55"), ExcursionDirection.HIGH, True),
        (Decimal("-54.9999"), ExcursionDirection.HIGH, False),
    ]

    for temperature, direction, permitted in cases:
        classification = classify_temperature(temperature, _ULTRACOLD)
        assert classification.direction is direction
        assert classification.within_permitted_band is permitted

    assert _ULTRACOLD.permitted_low_band.status == "NONE_PERMITTED"


def test_timestamp_offsets_are_normalized_to_utc() -> None:
    offset_timestamp = datetime(
        2026, 12, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30))
    )
    result = detect_shipment_excursions(
        [
            _reading(0, "9", timestamp=offset_timestamp),
            _reading(5, "8"),
        ],
        _VAX_GUARD,
    )

    assert result.episodes[0].start_time == _BASE
    assert result.episodes[0].end_time == _BASE + timedelta(minutes=5)
    assert result.episodes[0].start_time.utcoffset() == timedelta(0)


def test_naive_or_unordered_readings_are_rejected() -> None:
    naive = _reading(0, "9", timestamp=datetime(2026, 12, 1))
    with pytest.raises(ValueError, match="timezone-aware"):
        detect_shipment_excursions([naive], _VAX_GUARD)

    with pytest.raises(ValueError, match="strictly increasing"):
        detect_shipment_excursions(
            [_reading(5, "9"), _reading(0, "8")], _VAX_GUARD
        )


def test_readings_from_multiple_shipments_are_rejected() -> None:
    with pytest.raises(ValueError, match="single shipment"):
        detect_shipment_excursions(
            [
                _reading(0, "9", shipment_id="SHIP-A"),
                _reading(5, "8", shipment_id="SHIP-B"),
            ],
            _VAX_GUARD,
        )


def test_equal_timestamps_are_rejected() -> None:
    with pytest.raises(ValueError, match="strictly increasing"):
        detect_shipment_excursions(
            [
                _reading(0, "9"),
                _reading(0, "10", timestamp=_BASE),
            ],
            _VAX_GUARD,
        )
