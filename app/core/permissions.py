"""Staff roles and the RBAC matrix (ARCHITECTURE §6.4).

The matrix is read from `seed_data/admin_demo.json roles.matrix` at startup (the admin app uses a copy of the
same file), so the two can't drift. Everyone else has the role `user` and no staff permissions.
"""

from typing import Any, Literal, get_args

StaffRole = Literal["admin", "content_editor", "support"]
Role = Literal["user", "admin", "content_editor", "support"]
STAFF_ROLES: tuple[str, ...] = get_args(StaffRole)

Matrix = dict[str, dict[str, frozenset[str]]]


def parse_matrix(admin_demo: dict[str, Any]) -> Matrix:
    matrix = admin_demo["roles"]["matrix"]
    if set(matrix) != set(STAFF_ROLES):
        raise ValueError(f"admin_demo.json roles.matrix must list exactly {STAFF_ROLES}")
    return {
        role: {area: frozenset(actions) for area, actions in areas.items()} for role, areas in matrix.items()
    }


def can(matrix: Matrix, role: str, area: str, action: str) -> bool:
    return action in matrix.get(role, {}).get(area, frozenset())
