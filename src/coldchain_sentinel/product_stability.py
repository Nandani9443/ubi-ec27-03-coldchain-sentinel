"""Load and validate machine-readable ColdChain Sentinel product rules."""

from __future__ import annotations

import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Literal

def _default_rules_path() -> Path:
    """Locate rules in a source checkout or the configured container workdir."""
    filename = Path("config") / "product_stability_rules.json"
    candidates = (
        Path(__file__).resolve().parents[2] / filename,
        Path.cwd() / filename,
    )
    return next((candidate for candidate in candidates if candidate.is_file()), candidates[0])
_SINGLE_EVENT_APPLICABILITY = {"continuous_out_of_range_episode"}
_CUMULATIVE_SCOPES = {"low_and_high_events_shared", "high_events_only"}


class ProductStabilityConfigurationError(ValueError):
    """Raised when product stability configuration is missing or invalid."""


@dataclass(frozen=True, slots=True)
class TemperatureBoundary:
    value: Decimal
    inclusive: bool


@dataclass(frozen=True, slots=True)
class ExcursionBand:
    status: Literal["PERMITTED", "NONE_PERMITTED"]
    minimum_c: TemperatureBoundary | None = None
    maximum_c: TemperatureBoundary | None = None
    source: str | None = None


@dataclass(frozen=True, slots=True)
class DurationLimit:
    minutes: Decimal
    inclusive: bool
    applies_to: str


@dataclass(frozen=True, slots=True)
class ProductStabilityRule:
    product_id: int
    product_name: str
    normal_minimum_c: TemperatureBoundary
    normal_maximum_c: TemperatureBoundary
    normal_storage_classification: str
    excursion_rules_classification: str
    permitted_low_band: ExcursionBand
    permitted_high_band: ExcursionBand
    duration_limits_classification: str
    maximum_single_event: DurationLimit
    maximum_cumulative: DurationLimit


@dataclass(frozen=True, slots=True)
class ProductStabilityRules:
    configuration_name: str
    temperature_unit: Literal["Celsius"]
    duration_unit: Literal["minutes"]
    rule_value_notice: str
    products: tuple[ProductStabilityRule, ...]


def _reject_nonstandard_constant(value: str) -> None:
    raise ValueError(f"non-standard JSON numeric constant {value!r}")


def _object(value: Any, location: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ProductStabilityConfigurationError(f"{location} must be a JSON object.")
    return value


def _required(mapping: dict[str, Any], key: str, location: str) -> Any:
    if key not in mapping:
        raise ProductStabilityConfigurationError(f"{location}.{key} is required.")
    return mapping[key]


def _nonempty_string(value: Any, location: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ProductStabilityConfigurationError(f"{location} must be a non-empty string.")
    return value.strip()


def _number(value: Any, location: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ProductStabilityConfigurationError(f"{location} must be a finite number.")
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ProductStabilityConfigurationError(
            f"{location} must be a finite number."
        ) from None
    if not number.is_finite():
        raise ProductStabilityConfigurationError(f"{location} must be a finite number.")
    return number


def _boolean(value: Any, location: str) -> bool:
    if not isinstance(value, bool):
        raise ProductStabilityConfigurationError(f"{location} must be true or false.")
    return value


def _boundary(value: Any, location: str) -> TemperatureBoundary:
    data = _object(value, location)
    number = _number(_required(data, "value", location), f"{location}.value")
    inclusive = _boolean(
        _required(data, "inclusive", location), f"{location}.inclusive"
    )
    return TemperatureBoundary(value=number, inclusive=inclusive)


def _band(
    value: Any,
    location: str,
    *,
    direction: Literal["low", "high"],
    normal_minimum: TemperatureBoundary,
    normal_maximum: TemperatureBoundary,
) -> ExcursionBand:
    data = _object(value, location)
    status = _required(data, "status", location)
    if status == "NONE_PERMITTED":
        if "minimum_c" in data or "maximum_c" in data:
            raise ProductStabilityConfigurationError(
                f"{location} cannot define temperature boundaries when status is NONE_PERMITTED."
            )
        source = _nonempty_string(
            _required(data, "source", location), f"{location}.source"
        )
        return ExcursionBand(status="NONE_PERMITTED", source=source)
    if status != "PERMITTED":
        raise ProductStabilityConfigurationError(
            f"{location}.status must be PERMITTED or NONE_PERMITTED."
        )

    minimum = _boundary(
        _required(data, "minimum_c", location), f"{location}.minimum_c"
    )
    maximum = _boundary(
        _required(data, "maximum_c", location), f"{location}.maximum_c"
    )
    if minimum.value >= maximum.value:
        raise ProductStabilityConfigurationError(
            f"{location} minimum_c must be lower than maximum_c."
        )

    if direction == "low":
        if not minimum.inclusive:
            raise ProductStabilityConfigurationError(
                f"{location}.minimum_c outer boundary must be inclusive."
            )
        overlaps_normal = maximum.value > normal_minimum.value or (
            maximum.value == normal_minimum.value and maximum.inclusive
        )
        if overlaps_normal:
            raise ProductStabilityConfigurationError(
                f"{location} must remain below the normal minimum and must not overlap "
                "the normal range."
            )
    else:
        if not maximum.inclusive:
            raise ProductStabilityConfigurationError(
                f"{location}.maximum_c outer boundary must be inclusive."
            )
        overlaps_normal = minimum.value < normal_maximum.value or (
            minimum.value == normal_maximum.value and minimum.inclusive
        )
        if overlaps_normal:
            raise ProductStabilityConfigurationError(
                f"{location} must remain above the normal maximum and must not overlap "
                "the normal range."
            )

    return ExcursionBand(
        status="PERMITTED", minimum_c=minimum, maximum_c=maximum
    )


def _duration_limit(
    value: Any,
    location: str,
    allowed_applicability: set[str],
) -> DurationLimit:
    data = _object(value, location)
    minutes = _number(
        _required(data, "minutes", location), f"{location}.minutes"
    )
    if minutes <= 0:
        raise ProductStabilityConfigurationError(
            f"{location}.minutes must be greater than zero."
        )
    inclusive = _boolean(
        _required(data, "inclusive", location), f"{location}.inclusive"
    )
    applies_to = _nonempty_string(
        _required(data, "applies_to", location), f"{location}.applies_to"
    )
    if applies_to not in allowed_applicability:
        allowed = ", ".join(sorted(allowed_applicability))
        raise ProductStabilityConfigurationError(
            f"{location}.applies_to must be one of: {allowed}."
        )
    return DurationLimit(minutes=minutes, inclusive=inclusive, applies_to=applies_to)


def _product(value: Any, index: int) -> ProductStabilityRule:
    location = f"products[{index}]"
    data = _object(value, location)

    product_id = _required(data, "product_id", location)
    if isinstance(product_id, bool) or not isinstance(product_id, int) or product_id <= 0:
        raise ProductStabilityConfigurationError(
            f"{location}.product_id must be a positive integer."
        )
    product_name = _nonempty_string(
        _required(data, "product_name", location), f"{location}.product_name"
    )

    normal_location = f"{location}.normal_storage_range"
    normal_data = _object(_required(data, "normal_storage_range", location), normal_location)
    normal_minimum = _boundary(
        _required(normal_data, "minimum_c", normal_location),
        f"{normal_location}.minimum_c",
    )
    normal_maximum = _boundary(
        _required(normal_data, "maximum_c", normal_location),
        f"{normal_location}.maximum_c",
    )
    if normal_minimum.value >= normal_maximum.value:
        raise ProductStabilityConfigurationError(
            f"{normal_location}.minimum_c must be lower than maximum_c."
        )
    if not normal_minimum.inclusive or not normal_maximum.inclusive:
        raise ProductStabilityConfigurationError(
            f"{normal_location} boundaries must both be inclusive."
        )
    normal_classification = _nonempty_string(
        _required(normal_data, "classification", normal_location),
        f"{normal_location}.classification",
    )

    excursion_location = f"{location}.excursion_rules"
    excursion_data = _object(
        _required(data, "excursion_rules", location), excursion_location
    )
    excursion_classification = _nonempty_string(
        _required(excursion_data, "classification", excursion_location),
        f"{excursion_location}.classification",
    )
    low_location = f"{excursion_location}.permitted_low_band"
    low_band = _band(
        _required(excursion_data, "permitted_low_band", excursion_location),
        low_location,
        direction="low",
        normal_minimum=normal_minimum,
        normal_maximum=normal_maximum,
    )
    high_location = f"{excursion_location}.permitted_high_band"
    high_band = _band(
        _required(excursion_data, "permitted_high_band", excursion_location),
        high_location,
        direction="high",
        normal_minimum=normal_minimum,
        normal_maximum=normal_maximum,
    )

    duration_location = f"{location}.duration_limits"
    duration_data = _object(
        _required(data, "duration_limits", location), duration_location
    )
    duration_classification = _nonempty_string(
        _required(duration_data, "classification", duration_location),
        f"{duration_location}.classification",
    )
    maximum_single_event = _duration_limit(
        _required(duration_data, "maximum_single_event", duration_location),
        f"{duration_location}.maximum_single_event",
        _SINGLE_EVENT_APPLICABILITY,
    )
    maximum_cumulative = _duration_limit(
        _required(duration_data, "maximum_cumulative", duration_location),
        f"{duration_location}.maximum_cumulative",
        _CUMULATIVE_SCOPES,
    )
    if (
        maximum_cumulative.applies_to == "high_events_only"
        and high_band.status != "PERMITTED"
    ):
        raise ProductStabilityConfigurationError(
            f"{duration_location}.maximum_cumulative applies to high events, "
            "but no permitted high band is configured."
        )
    if (
        maximum_cumulative.applies_to == "low_and_high_events_shared"
        and low_band.status != "PERMITTED"
        and high_band.status != "PERMITTED"
    ):
        raise ProductStabilityConfigurationError(
            f"{duration_location}.maximum_cumulative requires at least one permitted band."
        )

    return ProductStabilityRule(
        product_id=product_id,
        product_name=product_name,
        normal_minimum_c=normal_minimum,
        normal_maximum_c=normal_maximum,
        normal_storage_classification=normal_classification,
        excursion_rules_classification=excursion_classification,
        permitted_low_band=low_band,
        permitted_high_band=high_band,
        duration_limits_classification=duration_classification,
        maximum_single_event=maximum_single_event,
        maximum_cumulative=maximum_cumulative,
    )


def _parse_configuration(payload: Any) -> ProductStabilityRules:
    data = _object(payload, "configuration")
    configuration_name = _nonempty_string(
        _required(data, "configuration_name", "configuration"),
        "configuration.configuration_name",
    )
    units = _object(_required(data, "units", "configuration"), "configuration.units")
    temperature_unit = _nonempty_string(
        _required(units, "temperature", "configuration.units"),
        "configuration.units.temperature",
    )
    duration_unit = _nonempty_string(
        _required(units, "duration", "configuration.units"),
        "configuration.units.duration",
    )
    if temperature_unit != "Celsius":
        raise ProductStabilityConfigurationError(
            "configuration.units.temperature must be 'Celsius'."
        )
    if duration_unit != "minutes":
        raise ProductStabilityConfigurationError(
            "configuration.units.duration must be 'minutes'."
        )
    notice = _nonempty_string(
        _required(data, "rule_value_notice", "configuration"),
        "configuration.rule_value_notice",
    )
    raw_products = _required(data, "products", "configuration")
    if not isinstance(raw_products, list) or not raw_products:
        raise ProductStabilityConfigurationError(
            "configuration.products must be a non-empty JSON array."
        )

    products = tuple(_product(item, index) for index, item in enumerate(raw_products))
    ids = [product.product_id for product in products]
    if len(ids) != len(set(ids)):
        raise ProductStabilityConfigurationError(
            "configuration.products contains duplicate product_id values."
        )
    names = [product.product_name for product in products]
    if len(names) != len(set(names)):
        raise ProductStabilityConfigurationError(
            "configuration.products contains duplicate product_name values."
        )

    unresolved = _required(data, "unresolved_semantics", "configuration")
    if not isinstance(unresolved, list):
        raise ProductStabilityConfigurationError(
            "configuration.unresolved_semantics must be a JSON array."
        )
    for index, item in enumerate(unresolved):
        location = f"configuration.unresolved_semantics[{index}]"
        semantic = _object(item, location)
        for key in ("name", "status", "note"):
            _nonempty_string(_required(semantic, key, location), f"{location}.{key}")
        sources = _required(semantic, "source_documents", location)
        if not isinstance(sources, list) or any(
            not isinstance(source, str) or not source.strip() for source in sources
        ):
            raise ProductStabilityConfigurationError(
                f"{location}.source_documents must be an array of non-empty strings."
            )

    return ProductStabilityRules(
        configuration_name=configuration_name,
        temperature_unit="Celsius",
        duration_unit="minutes",
        rule_value_notice=notice,
        products=products,
    )


def load_product_stability_rules(
    path: str | Path | None = None,
) -> ProductStabilityRules:
    """Read, validate, and return the project product stability rules.

    If path is omitted, load config/product_stability_rules.json relative to the
    repository, independent of the caller's current working directory.
    """
    config_path = Path(path) if path is not None else _default_rules_path()
    try:
        raw = config_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ProductStabilityConfigurationError(
            f"Product stability configuration was not found: {config_path}. "
            "Provide an existing JSON file or restore config/product_stability_rules.json."
        ) from None
    except IsADirectoryError:
        raise ProductStabilityConfigurationError(
            f"Product stability configuration path is a directory, not a file: {config_path}."
        ) from None
    except OSError as exc:
        raise ProductStabilityConfigurationError(
            f"Cannot read product stability configuration {config_path}: {exc}."
        ) from None

    try:
        payload = json.loads(
            raw, parse_float=Decimal, parse_constant=_reject_nonstandard_constant
        )
    except json.JSONDecodeError as exc:
        raise ProductStabilityConfigurationError(
            f"Invalid JSON in product stability configuration {config_path} "
            f"at line {exc.lineno}, column {exc.colno}: {exc.msg}."
        ) from None
    except ValueError as exc:
        raise ProductStabilityConfigurationError(
            f"Invalid JSON in product stability configuration {config_path}: {exc}."
        ) from None

    try:
        return _parse_configuration(payload)
    except ProductStabilityConfigurationError as exc:
        raise ProductStabilityConfigurationError(
            f"Invalid product stability configuration {config_path}: {exc}"
        ) from None
