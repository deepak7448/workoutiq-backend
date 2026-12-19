"""Three more food preferences: quick and easy, low-carb, low-fat.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-19 18:00:00
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_user_goals_diet_modifiers"


def upgrade() -> None:
    op.drop_constraint(op.f(NAME), "user_goals", type_="check")
    op.create_check_constraint(
        op.f(NAME),
        "user_goals",
        "diet_modifiers <@ ARRAY['high_protein', 'budget_friendly', 'quick_easy', 'low_carb', 'low_fat']",
    )


def downgrade() -> None:
    op.execute(
        "UPDATE user_goals SET diet_modifiers = "
        "array_remove(array_remove(array_remove(diet_modifiers, 'quick_easy'), 'low_carb'), 'low_fat')"
    )
    op.drop_constraint(op.f(NAME), "user_goals", type_="check")
    op.create_check_constraint(
        op.f(NAME), "user_goals", "diet_modifiers <@ ARRAY['high_protein', 'budget_friendly']"
    )
