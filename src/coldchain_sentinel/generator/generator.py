"""Core synthetic dataset generation logic for products, shipments, and readings."""

from __future__ import annotations

import random
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from decimal import Decimal

from coldchain_sentinel.generator.config import GeneratorConfig, ProductConfig
from coldchain_sentinel.generator.models import (
    GenerationStats,
    ProductRecord,
    ShipmentPlan,
    ShipmentRecord,
    TemperatureReading,
)
from coldchain_sentinel.generator.scenarios import (
    assign_scenarios,
    assign_units,
    build_excursion_windows,
    celsius_to_fahrenheit,
    scenario_for_directions,
    simulate_temperature_celsius,
)
from coldchain_sentinel.product_stability import load_product_stability_rules


def parse_utc_timestamp(iso_timestamp: str) -> datetime:
    """Parse an ISO-8601 UTC timestamp string into a timezone-aware UTC datetime."""
    normalized = iso_timestamp.strip()
    if normalized.endswith("Z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_utc_timestamp(dt: datetime) -> str:
    """Format a UTC datetime deterministically as ISO-8601 with 'Z' suffix."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def build_product_records(config: GeneratorConfig) -> list[ProductRecord]:
    """Convert configured vaccine products into serializable ProductRecord objects."""
    return [
        ProductRecord(
            product_id=product.product_id,
            product_name=product.product_name,
            min_temperature=round(product.min_temperature, 2),
            max_temperature=round(product.max_temperature, 2),
            description=product.description,
        )
        for product in config.products
    ]


def build_shipment_plans(
    config: GeneratorConfig,
    rng: random.Random,
) -> list[ShipmentPlan]:
    """Deterministically plan all shipments, their products, loggers, and scenarios."""
    base_dt = parse_utc_timestamp(config.base_start_time)
    stability_rules = load_product_stability_rules()
    stability_by_id = {rule.product_id: rule for rule in stability_rules.products}

    directions_by_product: dict[int, tuple[str, ...]] = {}
    for product in config.products:
        rule = stability_by_id.get(product.product_id)
        if rule is None:
            raise ValueError(
                f"No product stability rules are configured for product_id "
                f"{product.product_id} ({product.product_name})."
            )
        if (
            rule.product_name != product.product_name
            or rule.normal_minimum_c.value != Decimal(str(product.min_temperature))
            or rule.normal_maximum_c.value != Decimal(str(product.max_temperature))
        ):
            raise ValueError(
                f"Generator product {product.product_name!r} does not match its "
                "product stability rule identity or normal temperature range."
            )
        directions_by_product[product.product_id] = tuple(
            direction
            for direction, band in (
                ("high", rule.permitted_high_band),
                ("low", rule.permitted_low_band),
            )
            if band.status == "PERMITTED"
        )

    scenarios = assign_scenarios(
        config.num_shipments,
        config.excursions.scenario_weights,
        rng,
    )
    units = assign_units(
        config.num_shipments,
        config.fahrenheit_shipment_ratio,
        rng,
    )
    id_width = max(5, len(str(config.num_shipments)))
    interval = timedelta(minutes=config.interval_minutes)

    # Distribute products evenly first when num_shipments >= len(products), then shuffle
    products_pool = list(config.products)
    assigned_products: list[ProductConfig] = []
    while len(assigned_products) < config.num_shipments:
        batch = list(products_pool)
        rng.shuffle(batch)
        assigned_products.extend(batch)
    assigned_products = assigned_products[: config.num_shipments]

    plans: list[ShipmentPlan] = []
    for idx in range(config.num_shipments):
        seq = idx + 1
        shipment_id = f"SHP-{seq:0{id_width}d}"
        logger_id = f"LOG-{seq:0{id_width}d}"
        product = assigned_products[idx]
        permitted_directions = directions_by_product[product.product_id]
        scenario = scenario_for_directions(scenarios[idx], permitted_directions)
        lane_cfg = rng.choice(config.lanes)
        carrier = rng.choice(config.carriers)

        num_readings = rng.randint(
            config.min_readings_per_shipment,
            config.max_readings_per_shipment,
        )
        # Stagger dispatch times deterministically across a multi-day window
        dispatch_offset = timedelta(
            hours=rng.randint(0, max(24, config.num_shipments * 2)),
            minutes=rng.choice((0, 5, 10, 15, 20, 25, 30, 35, 40, 45, 50, 55)),
        )
        dispatch_dt = base_dt + dispatch_offset
        delivery_dt = dispatch_dt + (interval * (num_readings - 1))

        shipment = ShipmentRecord(
            shipment_id=shipment_id,
            product_id=product.product_id,
            logger_id=logger_id,
            lane=lane_cfg.lane,
            carrier=carrier,
            origin=lane_cfg.origin,
            destination=lane_cfg.destination,
            dispatch_time=format_utc_timestamp(dispatch_dt),
            delivery_time=format_utc_timestamp(delivery_dt),
        )
        plans.append(
            ShipmentPlan(
                shipment=shipment,
                num_readings=num_readings,
                scenario=scenario,
                unit=units[idx],
                permitted_directions=permitted_directions,
            )
        )

    return plans


def iter_shipment_readings(
    plan: ShipmentPlan,
    product: ProductConfig,
    config: GeneratorConfig,
    rng: random.Random,
    stats: GenerationStats,
) -> Iterator[TemperatureReading]:
    """Stream temperature readings for a single shipment without buffering the full dataset."""
    shipment = plan.shipment
    dispatch_dt = parse_utc_timestamp(shipment.dispatch_time)
    interval = timedelta(minutes=config.interval_minutes)
    windows = build_excursion_windows(
        plan.scenario,
        plan.num_readings,
        config.excursions,
        rng,
        plan.permitted_directions,
    )
    anomalies = config.anomalies
    stats.scenario_counts[plan.scenario] = stats.scenario_counts.get(plan.scenario, 0) + 1

    for idx in range(plan.num_readings):
        # Optional missing reading anomaly (never drop first or last boundary reading)
        if (
            anomalies.enabled
            and anomalies.missing_reading_rate > 0.0
            and 0 < idx < (plan.num_readings - 1)
            and rng.random() < anomalies.missing_reading_rate
        ):
            stats.missing_readings_injected += 1
            continue

        temp_c = simulate_temperature_celsius(idx, product, windows, rng)
        unit = plan.unit
        temp_value = celsius_to_fahrenheit(temp_c) if unit == "F" else temp_c

        if (
            anomalies.enabled
            and anomalies.invalid_unit_rate > 0.0
            and rng.random() < anomalies.invalid_unit_rate
        ):
            unit = rng.choice(anomalies.invalid_units)
            stats.invalid_units_injected += 1

        reading = TemperatureReading(
            shipment_id=shipment.shipment_id,
            logger_id=shipment.logger_id,
            timestamp=format_utc_timestamp(dispatch_dt + (interval * idx)),
            temperature=round(temp_value, 2),
            unit=unit,
            product_id=shipment.product_id,
            lane=shipment.lane,
            carrier=shipment.carrier,
        )

        stats.readings_count += 1
        stats.unit_counts[unit] = stats.unit_counts.get(unit, 0) + 1
        yield reading

        if (
            anomalies.enabled
            and anomalies.duplicate_reading_rate > 0.0
            and rng.random() < anomalies.duplicate_reading_rate
        ):
            stats.duplicate_readings_injected += 1
            stats.readings_count += 1
            stats.unit_counts[unit] = stats.unit_counts.get(unit, 0) + 1
            yield reading
