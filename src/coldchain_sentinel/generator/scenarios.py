"""Scenario assignment, excursion window placement, and temperature curve helpers."""

from __future__ import annotations

import math
import random

from coldchain_sentinel.generator.config import ExcursionScenarioConfig, ProductConfig
from coldchain_sentinel.generator.models import ExcursionWindow


def celsius_to_fahrenheit(temp_c: float) -> float:
    """Convert a Celsius temperature value to Fahrenheit."""
    return (temp_c * 9.0 / 5.0) + 32.0


def assign_scenarios(
    num_shipments: int,
    scenario_weights: dict[str, float],
    rng: random.Random,
) -> list[str]:
    """Deterministically assign excursion scenarios across shipments via largest remainder."""
    total_weight = sum(scenario_weights.values())
    items = list(scenario_weights.items())

    raw_counts = [(name, (weight / total_weight) * num_shipments) for name, weight in items]
    counts = {name: int(math.floor(val)) for name, val in raw_counts}
    remainder = num_shipments - sum(counts.values())

    ranked = sorted(
        raw_counts,
        key=lambda pair: (pair[1] - math.floor(pair[1]), pair[0]),
        reverse=True,
    )
    for idx in range(remainder):
        counts[ranked[idx % len(ranked)][0]] += 1

    assignments: list[str] = []
    for name, _ in items:
        assignments.extend([name] * counts[name])

    rng.shuffle(assignments)
    return assignments


def scenario_for_directions(
    scenario: str,
    permitted_directions: tuple[str, ...],
) -> str:
    """Keep the scenario shape while replacing any disallowed direction."""
    allowed = set(permitted_directions)
    if not allowed:
        return "normal"
    if not allowed <= {"high", "low"}:
        raise ValueError("permitted_directions may contain only 'high' and 'low'")

    if scenario in {"short_high", "long_high"} and "high" not in allowed:
        replacement = "low"
        return scenario.replace("high", replacement) if replacement in allowed else "normal"
    if scenario in {"short_low", "long_low"} and "low" not in allowed:
        replacement = "high"
        return scenario.replace("low", replacement) if replacement in allowed else "normal"
    return scenario


def assign_units(
    num_shipments: int,
    fahrenheit_ratio: float,
    rng: random.Random,
) -> list[str]:
    """Deterministically assign 'C' or 'F' logger units across shipments."""
    if fahrenheit_ratio <= 0.0:
        return ["C"] * num_shipments
    if fahrenheit_ratio >= 1.0:
        return ["F"] * num_shipments

    f_count = round(num_shipments * fahrenheit_ratio)
    if num_shipments >= 2:
        f_count = max(1, min(num_shipments - 1, f_count))
    c_count = num_shipments - f_count

    units = (["F"] * f_count) + (["C"] * c_count)
    rng.shuffle(units)
    return units


def _bounded_window_length(
    num_readings: int,
    min_len: int,
    max_len: int,
    rng: random.Random,
    max_fraction: float = 0.35,
) -> int:
    """Choose a window length that fits comfortably inside the shipment duration."""
    cap = max(1, int(num_readings * max_fraction))
    effective_max = max(1, min(max_len, cap))
    effective_min = max(1, min(min_len, effective_max))
    return rng.randint(effective_min, effective_max)


def build_excursion_windows(
    scenario: str,
    num_readings: int,
    excursion_cfg: ExcursionScenarioConfig,
    rng: random.Random,
    permitted_directions: tuple[str, ...] = ("high", "low"),
) -> list[ExcursionWindow]:
    """Plan non-overlapping excursion windows within a shipment's reading indices."""
    if not permitted_directions:
        return []
    if not set(permitted_directions) <= {"high", "low"}:
        raise ValueError("permitted_directions may contain only 'high' and 'low'")
    scenario = scenario_for_directions(scenario, permitted_directions)
    if scenario == "normal":
        return []

    margin = max(2, min(12, num_readings // 12))
    usable_start = margin
    usable_end = max(usable_start + 2, num_readings - margin)
    usable_span = usable_end - usable_start

    if scenario in ("short_high", "short_low"):
        direction = "high" if scenario == "short_high" else "low"
        length = min(
            usable_span,
            _bounded_window_length(
                num_readings,
                excursion_cfg.short_min_readings,
                excursion_cfg.short_max_readings,
                rng,
                max_fraction=0.25,
            ),
        )
        start = rng.randint(usable_start, usable_end - length)
        peak_delta = rng.uniform(excursion_cfg.short_min_delta_c, excursion_cfg.short_max_delta_c)
        return [ExcursionWindow(start, start + length, direction, peak_delta)]

    if scenario in ("long_high", "long_low"):
        direction = "high" if scenario == "long_high" else "low"
        length = min(
            usable_span,
            _bounded_window_length(
                num_readings,
                excursion_cfg.long_min_readings,
                excursion_cfg.long_max_readings,
                rng,
                max_fraction=0.35,
            ),
        )
        start = rng.randint(usable_start, usable_end - length)
        peak_delta = rng.uniform(excursion_cfg.long_min_delta_c, excursion_cfg.long_max_delta_c)
        return [ExcursionWindow(start, start + length, direction, peak_delta)]

    if scenario == "multiple":
        event_count = rng.randint(
            excursion_cfg.multiple_min_events,
            excursion_cfg.multiple_max_events,
        )
        slot_width = max(4, usable_span // event_count)
        windows: list[ExcursionWindow] = []
        gap = max(2, slot_width // 5)

        for slot_idx in range(event_count):
            slot_start = usable_start + (slot_idx * slot_width)
            slot_end = min(usable_end, slot_start + slot_width - gap)
            available = slot_end - slot_start
            if available < 2:
                continue

            is_long = rng.random() < 0.35
            if is_long:
                length = min(
                    available,
                    _bounded_window_length(
                        available * 2,
                        excursion_cfg.long_min_readings,
                        excursion_cfg.long_max_readings,
                        rng,
                        max_fraction=0.50,
                    ),
                )
                peak_delta = rng.uniform(
                    excursion_cfg.long_min_delta_c,
                    excursion_cfg.long_max_delta_c,
                )
            else:
                length = min(
                    available,
                    _bounded_window_length(
                        available * 3,
                        excursion_cfg.short_min_readings,
                        excursion_cfg.short_max_readings,
                        rng,
                        max_fraction=0.40,
                    ),
                )
                peak_delta = rng.uniform(
                    excursion_cfg.short_min_delta_c,
                    excursion_cfg.short_max_delta_c,
                )

            start = rng.randint(slot_start, slot_end - length)
            if slot_idx == 0:
                candidate = rng.choice(("high", "low"))
            else:
                # Alternate or vary direction across multi-event shipments
                prev_dir = windows[-1].direction if windows else "high"
                candidate = (
                    "low" if (prev_dir == "high" and rng.random() < 0.65) else "high"
                )
            direction = (
                candidate
                if candidate in permitted_directions
                else permitted_directions[0]
            )
            windows.append(ExcursionWindow(start, start + length, direction, peak_delta))

        return windows

    raise ValueError(f"Unsupported excursion scenario: {scenario}")


def simulate_temperature_celsius(
    reading_index: int,
    product: ProductConfig,
    windows: list[ExcursionWindow],
    rng: random.Random,
) -> float:
    """Simulate a single temperature value in Celsius for the given reading index."""
    midpoint = (product.min_temperature + product.max_temperature) / 2.0
    half_band = (product.max_temperature - product.min_temperature) / 2.0
    safe_margin = min(0.5, half_band * 0.25)

    for window in windows:
        if window.start_index <= reading_index < window.end_index:
            span = window.end_index - window.start_index
            if span == 1:
                envelope = 1.0
            else:
                progress = (reading_index - window.start_index) / (span - 1)
                # Smooth ramp-up, plateau, and ramp-down staying strictly above 0.45 * peak
                envelope = 0.45 + (0.55 * math.sin(math.pi * progress))
            jitter = rng.uniform(-0.20, 0.20)
            offset = max(0.85, (window.peak_delta_c * envelope) + jitter)

            if window.direction == "high":
                return product.max_temperature + offset
            return product.min_temperature - offset

    # Normal in-range operation with bounded Gaussian jitter strictly inside product limits
    noise = rng.gauss(0.0, half_band * 0.28)
    raw = midpoint + noise
    lower_bound = product.min_temperature + safe_margin
    upper_bound = product.max_temperature - safe_margin
    return max(lower_bound, min(upper_bound, raw))
