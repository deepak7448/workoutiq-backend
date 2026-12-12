"""Admin API (BUILD_PLAN phase 9; the plan's `0011_admin`, renumbered after the subscription migrations).

- `user_reports` (the admin's Reports screen, `POST /v1/reports`).
- `updated_by` on the other catalogue tables the admin edits (muscle groups, muscles, programs, foods, 3D
  model versions), so the seed keeps admin edits as it already does for exercises.
- Indexes for the admin lists (users, audit, name search) and the dashboard's counts of recent workouts.
- The D-14 admin upload limits (user decision 2026-12-11) added to a saved `uploads` setting.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-11
"""

import json
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The new `uploads` fields and their defaults (written out: migrations never import app code). A saved value
# keeps what it has.
NEW_UPLOAD_FIELDS = {
    "image_max_mb": 5,
    "image_min_px": 600,
    "video_max_mb": 100,
    "video_max_s": 60,
    "glb_max_mb": 25,
}


def upgrade() -> None:
    op.create_table(
        "user_reports",
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("status", sa.Text(), server_default="open", nullable=False),
        sa.Column("reporter_user_id", sa.Uuid(), nullable=True),
        sa.Column("target_type", sa.Text(), nullable=True),
        sa.Column("target_id", sa.Text(), nullable=True),
        sa.Column("coach_message_id", sa.Uuid(), nullable=True),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("assigned_to", sa.Uuid(), nullable=True),
        sa.Column("platform", sa.Text(), nullable=True),
        sa.Column("app_version", sa.Text(), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('open', 'in_review', 'resolved')", name=op.f("ck_user_reports_status")
        ),
        sa.CheckConstraint(
            "target_type IN ('exercise', 'food', 'program')", name=op.f("ck_user_reports_target_type")
        ),
        sa.CheckConstraint(
            "type IN ('content_error', 'bug', 'coach_answer')", name=op.f("ck_user_reports_type")
        ),
        sa.CheckConstraint("char_length(app_version) <= 20", name=op.f("ck_user_reports_app_version_length")),
        sa.CheckConstraint(
            "char_length(description) <= 1000", name=op.f("ck_user_reports_description_length")
        ),
        sa.CheckConstraint("char_length(note) <= 1000", name=op.f("ck_user_reports_note_length")),
        sa.CheckConstraint("char_length(platform) <= 20", name=op.f("ck_user_reports_platform_length")),
        sa.CheckConstraint("char_length(target_id) <= 64", name=op.f("ck_user_reports_target_id_length")),
        sa.ForeignKeyConstraint(
            ["assigned_to"], ["users.id"], name=op.f("fk_user_reports_assigned_to_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["coach_message_id"],
            ["coach_messages.id"],
            name=op.f("fk_user_reports_coach_message_id_coach_messages"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["reporter_user_id"],
            ["users.id"],
            name=op.f("fk_user_reports_reporter_user_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_reports")),
    )
    op.create_index(
        op.f("ix_user_reports_coach_message_id"), "user_reports", ["coach_message_id"], unique=False
    )
    op.create_index(
        op.f("ix_user_reports_reporter_user_id"), "user_reports", ["reporter_user_id"], unique=False
    )
    op.create_index(
        "ix_user_reports_status_created_at", "user_reports", ["status", "created_at"], unique=False
    )
    op.add_column("anatomical_muscles", sa.Column("updated_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_anatomical_muscles_updated_by_users"),
        "anatomical_muscles",
        "users",
        ["updated_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("anatomy_models", sa.Column("updated_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_anatomy_models_updated_by_users"),
        "anatomy_models",
        "users",
        ["updated_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_audit_logs_created_at_id", "audit_logs", ["created_at", "id"], unique=False)
    op.add_column("muscle_groups", sa.Column("updated_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_muscle_groups_updated_by_users"),
        "muscle_groups",
        "users",
        ["updated_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.add_column("nutrition_foods", sa.Column("updated_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_nutrition_foods_updated_by_users"),
        "nutrition_foods",
        "users",
        ["updated_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_profiles_full_name_trgm",
        "profiles",
        ["full_name"],
        unique=False,
        postgresql_using="gin",
        postgresql_ops={"full_name": "gin_trgm_ops"},
    )
    op.create_index("ix_user_workouts_started_at", "user_workouts", ["started_at"], unique=False)
    op.create_index("ix_users_created_at_id", "users", ["created_at", "id"], unique=False)
    op.add_column("workout_plans", sa.Column("updated_by", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_workout_plans_updated_by_users"),
        "workout_plans",
        "users",
        ["updated_by"],
        ["id"],
        ondelete="SET NULL",
    )
    op.execute(
        sa.text(
            "UPDATE configuration SET value = CAST(:added AS jsonb) || value WHERE key = 'uploads'"
        ).bindparams(added=json.dumps(NEW_UPLOAD_FIELDS))
    )


def downgrade() -> None:
    op.execute(
        sa.text(
            "UPDATE configuration SET value = value - CAST(:removed AS text[]) WHERE key = 'uploads'"
        ).bindparams(removed=list(NEW_UPLOAD_FIELDS))
    )
    op.drop_constraint(op.f("fk_workout_plans_updated_by_users"), "workout_plans", type_="foreignkey")
    op.drop_column("workout_plans", "updated_by")
    op.drop_index("ix_users_created_at_id", table_name="users")
    op.drop_index("ix_user_workouts_started_at", table_name="user_workouts")
    op.drop_index(
        "ix_profiles_full_name_trgm",
        table_name="profiles",
        postgresql_using="gin",
        postgresql_ops={"full_name": "gin_trgm_ops"},
    )
    op.drop_constraint(op.f("fk_nutrition_foods_updated_by_users"), "nutrition_foods", type_="foreignkey")
    op.drop_column("nutrition_foods", "updated_by")
    op.drop_constraint(op.f("fk_muscle_groups_updated_by_users"), "muscle_groups", type_="foreignkey")
    op.drop_column("muscle_groups", "updated_by")
    op.drop_index("ix_audit_logs_created_at_id", table_name="audit_logs")
    op.drop_constraint(op.f("fk_anatomy_models_updated_by_users"), "anatomy_models", type_="foreignkey")
    op.drop_column("anatomy_models", "updated_by")
    op.drop_constraint(
        op.f("fk_anatomical_muscles_updated_by_users"), "anatomical_muscles", type_="foreignkey"
    )
    op.drop_column("anatomical_muscles", "updated_by")
    op.drop_index("ix_user_reports_status_created_at", table_name="user_reports")
    op.drop_index(op.f("ix_user_reports_reporter_user_id"), table_name="user_reports")
    op.drop_index(op.f("ix_user_reports_coach_message_id"), table_name="user_reports")
    op.drop_table("user_reports")
