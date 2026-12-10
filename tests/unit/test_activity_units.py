"""Activity unit conversions (API.md §9 units table): every unit a metric takes, to the stored unit, 0.01."""

from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.schemas.activity import DAY_MAX, MAX_SENT_VALUE, UNITS, DayTotal, to_stored_unit

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    ("metric", "value", "unit", "stored"),
    [
        ("steps", "8432", "count", "8432.00"),
        ("distance", "1", "m", "1.00"),
        ("distance", "6.1", "km", "6100.00"),
        ("distance", "1", "mi", "1609.34"),
        ("distance", "26.2188", "mi", "42195.07"),  # a marathon
        ("active_energy", "350.5", "kcal", "350.50"),
        ("active_energy", "4184", "kJ", "1000.00"),
        ("active_energy", "1", "kJ", "0.24"),
        ("exercise_duration", "2700", "s", "45.00"),
        ("exercise_duration", "90", "s", "1.50"),
        ("exercise_duration", "1", "s", "0.02"),  # 0.0166… rounds half up
        ("sleep_duration", "7.5", "h", "450.00"),
        ("sleep_duration", "431", "min", "431.00"),
        ("steps", "0", "count", "0.00"),  # a real zero stays zero
    ],
)
def test_to_stored_unit(metric: str, value: str, unit: str, stored: str) -> None:
    assert to_stored_unit(metric, Decimal(value), unit) == Decimal(stored)


def test_the_largest_value_accepted_converts_in_every_unit() -> None:
    """MAX_SENT_VALUE keeps quantize within Decimal's 28 digits (else InvalidOperation, a 500); the per-day
    bound then refuses it."""
    for metric, units in UNITS.items():
        for unit in units:
            assert to_stored_unit(metric, Decimal(MAX_SENT_VALUE), unit) > DAY_MAX[metric]


def test_the_stored_value_is_in_the_stored_unit() -> None:
    row = DayTotal.model_validate({"day": "2026-12-08", "metric": "distance", "value": 6.1, "unit": "km"})

    assert (row.stored_value(), row.unit) == (Decimal("6100.00"), "km")


def test_null_means_no_data_now() -> None:
    row = DayTotal.model_validate({"day": "2026-12-08", "metric": "steps", "value": None, "unit": "count"})

    assert row.stored_value() is None
    assert row.in_range()


def test_a_float_is_read_exactly_as_written() -> None:
    """JSON 0.1 is read as Decimal("0.1"), not the binary float 0.1000000000000000055…"""
    row = DayTotal.model_validate({"day": "2026-12-08", "metric": "distance", "value": 0.1, "unit": "km"})

    assert row.value == Decimal("0.1")
    assert row.stored_value() == Decimal("100.00")


def test_a_unit_of_another_metric_is_refused() -> None:
    with pytest.raises(ValidationError) as error:
        DayTotal.model_validate({"day": "2026-12-08", "metric": "sleep_duration", "value": 1, "unit": "km"})

    assert [entry["loc"] for entry in error.value.errors()] == [("unit",)]
