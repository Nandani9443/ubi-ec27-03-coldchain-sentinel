"""Focused tests for loading and validating Gold product stability rules."""

from __future__ import annotations

import json
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

import pytest

from coldchain_sentinel.product_stability import (
    ProductStabilityConfigurationError,
    load_product_stability_rules,
)

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_CONFIG_PATH = _PROJECT_ROOT / "config" / "product_stability_rules.json"


def _valid_payload() -> dict[str, Any]:
    return json.loads(_CONFIG_PATH.read_text(encoding="utf-8"))


def _write_payload(tmp_path: Path, payload: object) -> Path:
    path = tmp_path / "product_stability_rules.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_loads_all_five_products_and_preserves_rule_values() -> None:
    config = load_product_stability_rules()

    assert len(config.products) == 5
    assert [product.product_id for product in config.products] == [1, 2, 3, 4, 5]
    assert config.temperature_unit == "Celsius"
    assert config.duration_unit == "minutes"
    assert config.products[0].normal_minimum_c.value == Decimal("2")
    assert config.products[0].maximum_single_event.applies_to == (
        "continuous_out_of_range_episode"
    )

    ultra_cold = config.products[3]
    assert ultra_cold.product_name == "UltraCold-Delta"
    assert ultra_cold.normal_minimum_c.value == Decimal("-80")
    assert ultra_cold.normal_maximum_c.value == Decimal("-60")
    assert ultra_cold.permitted_low_band.status == "NONE_PERMITTED"
    assert ultra_cold.permitted_high_band.minimum_c.value == Decimal("-60")
    assert ultra_cold.permitted_high_band.maximum_c.value == Decimal("-55")
    assert ultra_cold.maximum_single_event.minutes == Decimal("15")
    assert ultra_cold.maximum_cumulative.minutes == Decimal("30")


def test_missing_configuration_file_has_actionable_error(tmp_path: Path) -> None:
    missing = tmp_path / "missing.json"

    with pytest.raises(ProductStabilityConfigurationError, match="was not found"):
        load_product_stability_rules(missing)


def test_invalid_json_reports_location(tmp_path: Path) -> None:
    path = tmp_path / "invalid.json"
    path.write_text('{"products": [}', encoding="utf-8")

    with pytest.raises(ProductStabilityConfigurationError, match=r"line 1, column"):
        load_product_stability_rules(path)


def test_missing_required_product_field_is_reported(tmp_path: Path) -> None:
    payload = _valid_payload()
    del payload["products"][0]["product_name"]

    with pytest.raises(
        ProductStabilityConfigurationError,
        match=r"products\[0\]\.product_name is required",
    ):
        load_product_stability_rules(_write_payload(tmp_path, payload))


def test_duplicate_product_ids_are_rejected(tmp_path: Path) -> None:
    payload = _valid_payload()
    payload["products"][1]["product_id"] = payload["products"][0]["product_id"]

    with pytest.raises(ProductStabilityConfigurationError, match="duplicate product_id"):
        load_product_stability_rules(_write_payload(tmp_path, payload))


def test_excursion_band_boundaries_match_documented_inclusivity() -> None:
    product = load_product_stability_rules().products[0]

    assert product.permitted_low_band.minimum_c.inclusive is True
    assert product.permitted_low_band.maximum_c.inclusive is False
    assert product.permitted_high_band.minimum_c.inclusive is False
    assert product.permitted_high_band.maximum_c.inclusive is True


@pytest.mark.parametrize(
    ("band_name", "boundary_name"),
    [
        ("permitted_low_band", "minimum_c"),
        ("permitted_high_band", "maximum_c"),
    ],
)
def test_noninclusive_excursion_outer_boundary_is_rejected(
    tmp_path: Path, band_name: str, boundary_name: str
) -> None:
    payload = _valid_payload()
    payload["products"][0]["excursion_rules"][band_name][boundary_name][
        "inclusive"
    ] = False

    with pytest.raises(
        ProductStabilityConfigurationError, match="outer boundary must be inclusive"
    ):
        load_product_stability_rules(_write_payload(tmp_path, payload))


@pytest.mark.parametrize(
    ("band_name", "boundary_name"),
    [
        ("permitted_low_band", "maximum_c"),
        ("permitted_high_band", "minimum_c"),
    ],
)
def test_excursion_band_cannot_include_normal_adjacent_boundary(
    tmp_path: Path, band_name: str, boundary_name: str
) -> None:
    payload = _valid_payload()
    payload["products"][0]["excursion_rules"][band_name][boundary_name][
        "inclusive"
    ] = True

    with pytest.raises(
        ProductStabilityConfigurationError, match="must remain|must not overlap"
    ):
        load_product_stability_rules(_write_payload(tmp_path, payload))


def _remove_product_zero_excursion_bands(payload: dict[str, Any]) -> None:
    rules = payload["products"][0]["excursion_rules"]
    rules["permitted_low_band"] = {
        "status": "NONE_PERMITTED",
        "source": "test configuration",
    }
    rules["permitted_high_band"] = {
        "status": "NONE_PERMITTED",
        "source": "test configuration",
    }


@pytest.mark.parametrize(
    ("scope", "message"),
    [
        ("high_events_only", "no permitted high band"),
        (
            "low_and_high_events_shared",
            "requires at least one permitted band",
        ),
    ],
)
def test_cumulative_scope_requires_matching_permitted_bands(
    tmp_path: Path, scope: str, message: str
) -> None:
    payload = _valid_payload()
    _remove_product_zero_excursion_bands(payload)
    payload["products"][0]["duration_limits"]["maximum_cumulative"][
        "applies_to"
    ] = scope

    with pytest.raises(ProductStabilityConfigurationError, match=message):
        load_product_stability_rules(_write_payload(tmp_path, payload))


def test_valid_cumulative_scopes_load(tmp_path: Path) -> None:
    payload = _valid_payload()
    payload["products"][0]["duration_limits"]["maximum_cumulative"][
        "applies_to"
    ] = "low_and_high_events_shared"
    payload["products"][3]["duration_limits"]["maximum_cumulative"][
        "applies_to"
    ] = "high_events_only"

    path = _write_payload(tmp_path, payload)
    rules = load_product_stability_rules(path)

    assert rules.products[0].maximum_cumulative.applies_to == (
        "low_and_high_events_shared"
    )
    assert rules.products[3].maximum_cumulative.applies_to == "high_events_only"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda payload: payload["products"][0]["normal_storage_range"][
                "minimum_c"
            ].update(value=8),
            "minimum_c must be lower than maximum_c",
        ),
        (
            lambda payload: payload["products"][0]["excursion_rules"][
                "permitted_low_band"
            ]["maximum_c"].update(value=3),
            "must remain below the normal minimum",
        ),
        (
            lambda payload: payload["products"][0]["duration_limits"][
                "maximum_single_event"
            ].update(minutes=0),
            "minutes must be greater than zero",
        ),
        (
            lambda payload: payload["products"][0]["duration_limits"][
                "maximum_cumulative"
            ].update(minutes=-1),
            "minutes must be greater than zero",
        ),
    ],
)
def test_invalid_boundaries_and_duration_values_are_rejected(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], None], message: str
) -> None:
    payload = _valid_payload()
    mutate(payload)

    with pytest.raises(ProductStabilityConfigurationError, match=message):
        load_product_stability_rules(_write_payload(tmp_path, payload))


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        (
            "maximum_single_event",
            "each_low_or_high_event",
            "maximum_single_event.applies_to",
        ),
        ("maximum_cumulative", "per_direction", "maximum_cumulative.applies_to"),
    ],
)
def test_invalid_duration_applicability_is_rejected(
    tmp_path: Path, field: str, value: str, message: str
) -> None:
    payload = _valid_payload()
    payload["products"][0]["duration_limits"][field]["applies_to"] = value

    with pytest.raises(ProductStabilityConfigurationError, match=message):
        load_product_stability_rules(_write_payload(tmp_path, payload))


def test_missing_top_level_field_is_reported(tmp_path: Path) -> None:
    payload = _valid_payload()
    del payload["units"]

    with pytest.raises(
        ProductStabilityConfigurationError, match="configuration.units is required"
    ):
        load_product_stability_rules(_write_payload(tmp_path, payload))
