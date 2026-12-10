import json

import pytest

from app.core.config import Settings
from app.core.permissions import can, parse_matrix

pytestmark = pytest.mark.unit


def admin_demo(settings: Settings) -> dict[str, object]:
    data: dict[str, object] = json.loads((settings.seed_data_dir / "admin_demo.json").read_text())
    return data


def test_matrix_equals_admin_demo(settings: Settings) -> None:
    raw = admin_demo(settings)["roles"]["matrix"]  # type: ignore[index]
    matrix = parse_matrix(admin_demo(settings))

    assert {
        role: {area: sorted(actions) for area, actions in areas.items()} for role, areas in matrix.items()
    } == {role: {area: sorted(actions) for area, actions in areas.items()} for role, areas in raw.items()}


@pytest.mark.parametrize(
    ("role", "area", "action", "allowed"),
    [
        ("admin", "users", "delete", True),
        ("support", "users", "delete", False),
        ("support", "users", "edit", True),
        ("content_editor", "exercises", "publish", True),
        ("content_editor", "config", "view", False),
        ("user", "dashboard", "view", False),
    ],
)
def test_can(settings: Settings, role: str, area: str, action: str, allowed: bool) -> None:
    assert can(parse_matrix(admin_demo(settings)), role, area, action) is allowed


def test_unknown_role_set_is_refused() -> None:
    with pytest.raises(ValueError, match="exactly"):
        parse_matrix({"roles": {"matrix": {"admin": {}, "owner": {}}}})
