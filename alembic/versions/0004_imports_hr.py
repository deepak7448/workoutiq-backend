"""Imports and heart rate (BUILD_PLAN phase 4a).

Workouts imported from the health app, heart-rate summaries (DATA_MODEL §4, §5), the import branch of the
`workout_history` view, and the `heart_rate` consent kind (the switch's consent, DPDP).

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-10
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# The naming convention makes "kind" into this name.
CONSENT_KIND = "ck_user_consents_kind"

# Migration 0003's view: the logged workouts only.
APP_WORKOUTS = """
SELECT w.id, w.user_id, w.client_uuid, 'app'::text AS source, w.name, w.started_at, w.tz_offset_min,
       w.duration_s,
       (SELECT count(*) FROM workout_exercises e WHERE e.user_workout_id = w.id)::int AS exercise_count,
       (SELECT count(*) FROM workout_sets s WHERE s.user_workout_id = w.id AND s.done)::int AS set_count
FROM user_workouts w
"""
# Imports shown in History, as the phone shows them (wearables_service.dart historyImports): kept as a
# separate workout, or not overlapping any logged workout. A merged or undecided overlapping one stays out.
# Imports have no name or sets: `name` carries the type key, which the app puts in its own words.
SHOWN_IMPORTS = """
SELECT i.id, i.user_id, NULL::uuid, 'imported'::text, i.type, i.started_at, i.tz_offset_min, i.duration_s,
       0, 0
FROM imported_workouts i
WHERE i.duplicate_choice = 'keep_both'
   OR (i.duplicate_choice IS NULL AND i.overlaps_workout_client_uuid IS NULL)
"""


def upgrade() -> None:
    op.drop_constraint(op.f(CONSENT_KIND), "user_consents", type_="check")
    op.create_check_constraint("kind", "user_consents", "kind IN ('terms', 'privacy_notice', 'heart_rate')")
    op.create_table(
        "heart_rate_summaries",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("subject_kind", sa.Text(), nullable=False),
        sa.Column("subject_ref", sa.Text(), nullable=False),
        sa.Column("average_bpm", sa.SmallInteger(), nullable=False),
        sa.Column("max_bpm", sa.SmallInteger(), nullable=False),
        sa.Column("device_name", sa.Text(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "subject_kind IN ('workout', 'imported')", name=op.f("ck_heart_rate_summaries_subject_kind")
        ),
        sa.CheckConstraint(
            "average_bpm BETWEEN 25 AND 250", name=op.f("ck_heart_rate_summaries_average_bpm")
        ),
        sa.CheckConstraint(
            "char_length(device_name) <= 248", name=op.f("ck_heart_rate_summaries_device_name_length")
        ),
        sa.CheckConstraint(
            "char_length(subject_ref) <= 270", name=op.f("ck_heart_rate_summaries_subject_ref_length")
        ),
        sa.CheckConstraint(
            "max_bpm >= average_bpm", name=op.f("ck_heart_rate_summaries_max_not_below_average")
        ),
        sa.CheckConstraint("max_bpm BETWEEN 25 AND 250", name=op.f("ck_heart_rate_summaries_max_bpm")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_heart_rate_summaries_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_heart_rate_summaries")),
        sa.UniqueConstraint(
            "user_id",
            "subject_kind",
            "subject_ref",
            name=op.f("uq_heart_rate_summaries_user_id_subject_kind_subject_ref"),
        ),
    )
    op.create_index(
        "ix_heart_rate_summaries_user_id_created_at_id",
        "heart_rate_summaries",
        ["user_id", "created_at", "id"],
        unique=False,
    )
    op.create_table(
        "imported_workouts",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("source_platform", sa.Text(), nullable=False),
        sa.Column("source_record_id", sa.Text(), nullable=False),
        sa.Column("type", sa.Text(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("tz_offset_min", sa.SmallInteger(), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=False),
        sa.Column("recorded_by", sa.Text(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("duplicate_choice", sa.Text(), nullable=True),
        sa.Column("overlaps_workout_client_uuid", sa.Uuid(), nullable=True),
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "duplicate_choice IN ('merge', 'keep_both')", name=op.f("ck_imported_workouts_duplicate_choice")
        ),
        sa.CheckConstraint(
            "source_platform IN ('health_connect', 'healthkit')",
            name=op.f("ck_imported_workouts_source_platform"),
        ),
        sa.CheckConstraint(
            "type IN ('strength_training', 'walking', 'other')", name=op.f("ck_imported_workouts_type")
        ),
        sa.CheckConstraint("char_length(note) <= 500", name=op.f("ck_imported_workouts_note_length")),
        sa.CheckConstraint(
            "char_length(recorded_by) <= 120", name=op.f("ck_imported_workouts_recorded_by_length")
        ),
        sa.CheckConstraint(
            "char_length(source_record_id) <= 255", name=op.f("ck_imported_workouts_source_record_id_length")
        ),
        sa.CheckConstraint("duration_s BETWEEN 1 AND 86400", name=op.f("ck_imported_workouts_duration_s")),
        sa.CheckConstraint(
            "tz_offset_min BETWEEN -1080 AND 1080", name=op.f("ck_imported_workouts_tz_offset_min")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_imported_workouts_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_imported_workouts")),
        sa.UniqueConstraint(
            "user_id",
            "source_platform",
            "source_record_id",
            name=op.f("uq_imported_workouts_user_id_source_platform_source_record_id"),
        ),
    )
    op.create_index(
        "ix_imported_workouts_user_id_started_at_id",
        "imported_workouts",
        ["user_id", "started_at", "id"],
        unique=False,
    )
    op.execute(f"CREATE OR REPLACE VIEW workout_history AS {APP_WORKOUTS} UNION ALL {SHOWN_IMPORTS}")


def downgrade() -> None:
    op.execute("DELETE FROM user_consents WHERE kind = 'heart_rate'")
    op.drop_constraint(op.f(CONSENT_KIND), "user_consents", type_="check")
    op.create_check_constraint("kind", "user_consents", "kind IN ('terms', 'privacy_notice')")
    op.execute(f"CREATE OR REPLACE VIEW workout_history AS {APP_WORKOUTS}")
    op.drop_index("ix_imported_workouts_user_id_started_at_id", table_name="imported_workouts")
    op.drop_table("imported_workouts")
    op.drop_index("ix_heart_rate_summaries_user_id_created_at_id", table_name="heart_rate_summaries")
    op.drop_table("heart_rate_summaries")
