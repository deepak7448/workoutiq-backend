"""The admin's `config.get` / `config.set` types (workoutiq-admin src/shared/lib/api/types.ts `ConfigValues`,
`AdminConfig`; src/shared/types/data.ts `Limits`, `LimitRanges`, …) against the server's real
GET /v1/admin/config body (API.md §19, §20), including the phase 5 keys `image_sizes`, `plans`, `uploads` and
the new daily caps, and phase 6 `coach`."""

import re
from pathlib import Path

import pytest

from tests.conftest import Api
from tests.integration.test_admin_config import CONFIG, patch, staff_headers

pytestmark = pytest.mark.contract

ADMIN_SRC = Path(__file__).resolve().parents[3] / "workoutiq-admin" / "src" / "shared"
TYPES_TS = ADMIN_SRC / "lib" / "api" / "types.ts"
DATA_TS = ADMIN_SRC / "types" / "data.ts"


def ts_fields(file: Path, name: str) -> set[str]:
    """Top-level field names of `interface Name { … }` or `type Name = { … };` (nested `{…}` and comments
    skipped)."""
    source = re.sub(r"/\*.*?\*/", "", file.read_text(), flags=re.DOTALL)
    found = re.search(rf"(?:interface {name}|type {name} =) \{{", source)
    assert found, f"{name} not found in {file.name}"
    top_level, depth = "", 1
    for char in source[found.end() :]:
        depth += {"{": 1, "}": -1}.get(char, 0)
        if depth == 0:
            break
        if depth == 1:
            top_level += char
    return set(re.findall(r"(\w+)\??:", top_level))


PHASE_10_GAP = pytest.mark.xfail(
    strict=True,
    reason="DRIFT: the admin's types lack the phase 10 keys `retention` and `grievance_contact` "
    "(DECISIONS D-9, D-11; admin-web-engineer, brief in pending.md)",
)

# (admin type file, type name, where its object is in the GET body)
SHAPES = [
    (TYPES_TS, "AdminConfig", ()),
    (TYPES_TS, "ConfigValues", ("values",)),
    (DATA_TS, "CoachLimits", ("values", "coach")),
    (DATA_TS, "ClientNames", ("values", "client_names")),
    (DATA_TS, "Limits", ("values", "limits")),
    (DATA_TS, "WorkoutLimits", ("values", "limits", "workout")),
    (DATA_TS, "DailyLimits", ("values", "limits", "daily")),
    (DATA_TS, "ImageSizes", ("values", "image_sizes")),
    (DATA_TS, "Plans", ("values", "plans")),
    (DATA_TS, "Uploads", ("values", "uploads")),
    (DATA_TS, "LimitRanges", ("limits_ranges",)),
    (DATA_TS, "Range", ("limits_ranges", "workout", "max_kg")),
]
PHASE_10_GAPS = {"ConfigValues", "LimitRanges"}
DRIFTS = {name: [PHASE_10_GAP] for name in PHASE_10_GAPS}


@pytest.mark.parametrize(
    ("file", "name", "path"),
    [pytest.param(*shape, id=shape[1], marks=DRIFTS.get(shape[1], [])) for shape in SHAPES],
)
async def test_admin_config_types_match_the_server(
    api: Api, file: Path, name: str, path: tuple[str, ...]
) -> None:
    body = (await api.client.get(CONFIG, headers=await staff_headers(api))).json()
    for key in path:
        body = body[key]

    assert ts_fields(file, name) == set(body)


async def test_every_range_names_a_value(api: Api) -> None:
    """The admin form finds a number's limits in `limits_ranges` by the value's own path."""
    body = (await api.client.get(CONFIG, headers=await staff_headers(api))).json()
    values, ranges = body["values"], body["limits_ranges"]

    for group, group_ranges in ranges.items():
        group_values = values["limits"][group] if group in ("workout", "daily") else values[group]
        assert set(group_ranges) <= set(group_values), group


async def test_the_admin_screen_saves_plans_as_one_value(api: Api) -> None:
    """`numberSettingFrom` (features/config/lib/config.ts) sends the whole `plans` object: the value it read
    with the form's fields set on it. The limits are saved while `limits_enabled` is off too (D-24)."""
    headers = await staff_headers(api)
    read = (await api.client.get(CONFIG, headers=headers)).json()["values"]["plans"]

    saved = await patch(api, headers, "plans", read | {"free_routines": 5, "free_progress_ranges": ["week"]})

    assert saved.status_code == 200, saved.text
    assert saved.json()["values"]["plans"] == {
        "limits_enabled": False,
        "free_routines": 5,
        "free_progress_ranges": ["week"],
    }


async def test_the_admin_can_set_coach_within_its_ranges(api: Api) -> None:
    """`config.set("coach", ConfigValues["coach"])` (API.md §19): the whole object; a value past its
    `limits_ranges.coach` max is a field error under `coach.`."""
    headers = await staff_headers(api)
    before = (await api.client.get(CONFIG, headers=headers)).json()
    ranges = before["limits_ranges"]["coach"]
    lowest = {name: limits["min"] for name, limits in ranges.items()}
    too_many = lowest | {"daily_messages": ranges["daily_messages"]["max"] + 1}

    saved = await patch(api, headers, "coach", lowest)
    refused = await patch(api, headers, "coach", too_many)

    assert saved.status_code == 200, saved.text
    assert saved.json()["values"]["coach"] == lowest
    assert refused.status_code == 422
    assert refused.json()["error"]["fields"] == {
        "coach.daily_messages": {
            "key": "errors.too_large",
            "params": {"max": ranges["daily_messages"]["max"]},
        }
    }
