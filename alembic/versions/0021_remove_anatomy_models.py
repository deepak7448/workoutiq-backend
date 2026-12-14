"""Remove the 3D body model from the server (user decision 2026-12-12, DECISIONS D-22).

The 3D body ships inside the phone app and the admin; the server keeps only the body data (muscles, groups,
exercises, the mapping, equipment, categories). This drops the five anatomy tables, the GLB upload purpose,
the `media_files` column that pointed at a model, and `glb_max_mb` from a saved `uploads` setting.

Any uploaded model file in storage is left there (only its rows go); no environment has one yet.

The downgrade recreates the tables, column and checks **empty** (schema only): the models, meshes, mappings
and GLB uploads are not restored. `make seed` with the old code fills the seed models again.

Revision ID: 0021
Revises: 0020
Create Date: 2026-12-12
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | Sequence[str] | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PURPOSES = "'exercise_image', 'exercise_video', 'progress_photo', 'profile_photo'"
# The 0013 default, put back on downgrade (a saved value keeps what it has).
GLB_MAX_MB = 25


def upgrade() -> None:
    op.drop_constraint(
        op.f("fk_anatomy_models_glb_file_id_media_files"), "anatomy_models", type_="foreignkey"
    )
    op.execute("DELETE FROM media_files WHERE anatomy_model_id IS NOT NULL")
    op.drop_constraint(op.f("ck_media_files_one_owner"), "media_files", type_="check")
    op.drop_index(op.f("ix_media_files_anatomy_model_id"), table_name="media_files")
    op.drop_column("media_files", "anatomy_model_id")  # and its foreign key
    op.alter_column("media_files", "exercise_media_id", existing_type=sa.Uuid(), nullable=False)

    op.execute("DELETE FROM media_uploads WHERE purpose = 'anatomy_glb'")
    op.drop_constraint(op.f("ck_media_uploads_purpose"), "media_uploads", type_="check")
    op.create_check_constraint(op.f("ck_media_uploads_purpose"), "media_uploads", f"purpose IN ({PURPOSES})")

    # Children first; their indexes and constraints go with them.
    for table in (
        "anatomy_no_mesh_decisions",
        "anatomy_model_structures",
        "anatomy_meshes",
        "anatomy_models",
        "anatomy_bodies",
    ):
        op.drop_table(table)

    # Else a saved `uploads` value would fail its (extra="forbid") type and fall back to the defaults.
    op.execute("UPDATE configuration SET value = value - 'glb_max_mb' WHERE key = 'uploads'")


def downgrade() -> None:
    """Schema only: every table comes back empty (see the module docstring)."""
    op.execute(
        sa.text(
            "UPDATE configuration SET value = jsonb_build_object('glb_max_mb', CAST(:mb AS int)) || value"
            " WHERE key = 'uploads'"
        ).bindparams(mb=GLB_MAX_MB)
    )
    create_anatomy_tables()

    op.drop_constraint(op.f("ck_media_uploads_purpose"), "media_uploads", type_="check")
    op.create_check_constraint(
        op.f("ck_media_uploads_purpose"),
        "media_uploads",
        "purpose IN ('exercise_image', 'exercise_video', 'anatomy_glb', 'progress_photo', 'profile_photo')",
    )

    op.alter_column("media_files", "exercise_media_id", existing_type=sa.Uuid(), nullable=True)
    op.add_column("media_files", sa.Column("anatomy_model_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        op.f("fk_media_files_anatomy_model_id_anatomy_models"),
        "media_files",
        "anatomy_models",
        ["anatomy_model_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(op.f("ix_media_files_anatomy_model_id"), "media_files", ["anatomy_model_id"])
    op.create_check_constraint(
        op.f("ck_media_files_one_owner"),
        "media_files",
        "num_nonnulls(exercise_media_id, anatomy_model_id) = 1",
    )
    op.create_foreign_key(
        op.f("fk_anatomy_models_glb_file_id_media_files"),
        "anatomy_models",
        "media_files",
        ["glb_file_id"],
        ["id"],
    )


def timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def create_anatomy_tables() -> None:
    """The tables as 0002, 0013, 0014 and 0015 left them."""
    op.create_table(
        "anatomy_bodies",
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("last_version", sa.Integer(), nullable=False),
        sa.CheckConstraint("body IN ('male', 'female')", name=op.f("ck_anatomy_bodies_body")),
        sa.PrimaryKeyConstraint("body", name=op.f("pk_anatomy_bodies")),
    )
    op.create_table(
        "anatomy_models",
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.Text(), nullable=False),
        sa.Column("placeholder", sa.Boolean(), nullable=False),
        sa.Column("display_name", sa.Text(), nullable=False),
        sa.Column("format", sa.Text(), nullable=False),
        sa.Column("format_note", sa.Text(), nullable=True),
        sa.Column("glb_file_id", sa.Uuid(), nullable=True),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("generator", sa.Text(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("uploaded_by", sa.Uuid(), nullable=True),
        *timestamps(),
        sa.Column("key", sa.Text(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("admin_edited_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("key ~ '^[a-z0-9_]+$'", name=op.f("ck_anatomy_models_key_format")),
        sa.CheckConstraint(
            "status IN ('current', 'draft', 'previous', 'rolled_back')", name=op.f("ck_anatomy_models_status")
        ),
        sa.CheckConstraint(
            "char_length(display_name) <= 120", name=op.f("ck_anatomy_models_display_name_length")
        ),
        sa.ForeignKeyConstraint(
            ["body"], ["anatomy_bodies.body"], name=op.f("fk_anatomy_models_body_anatomy_bodies")
        ),
        sa.ForeignKeyConstraint(
            ["uploaded_by"],
            ["users.id"],
            name=op.f("fk_anatomy_models_uploaded_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_anatomy_models_updated_by_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomy_models")),
        sa.UniqueConstraint("body", "version", name=op.f("uq_anatomy_models_body_version")),
        sa.UniqueConstraint("key", name=op.f("uq_anatomy_models_key")),
    )
    for status in ("current", "draft"):
        op.create_index(
            f"uq_anatomy_models_body_{status}",
            "anatomy_models",
            ["body"],
            unique=True,
            postgresql_where=sa.text(f"status = '{status}'"),
        )
    op.create_table(
        "anatomy_meshes",
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("mesh_name", sa.Text(), nullable=False),
        sa.Column("side", sa.Text(), nullable=True),
        sa.Column("layer", sa.Text(), nullable=True),
        sa.Column("category", sa.Text(), nullable=True),
        *timestamps(),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("side IN ('left', 'right')", name=op.f("ck_anatomy_meshes_side")),
        sa.CheckConstraint("char_length(mesh_name) <= 120", name=op.f("ck_anatomy_meshes_mesh_name_length")),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_anatomy_meshes_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomy_meshes")),
        sa.UniqueConstraint("model_id", "mesh_name", name=op.f("uq_anatomy_meshes_model_id_mesh_name")),
    )
    op.create_table(
        "anatomy_model_structures",
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("mesh_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        *timestamps(),
        sa.ForeignKeyConstraint(
            ["mesh_id"],
            ["anatomy_meshes.id"],
            name=op.f("fk_anatomy_model_structures_mesh_id_anatomy_meshes"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_anatomy_model_structures_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_anatomy_model_structures_muscle_id_anatomical_muscles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anatomy_model_structures")),
        sa.UniqueConstraint("mesh_id", name=op.f("uq_anatomy_model_structures_mesh_id")),
    )
    op.create_index(
        "ix_anatomy_model_structures_model_id_muscle_id",
        "anatomy_model_structures",
        ["model_id", "muscle_id"],
    )
    op.create_table(
        "anatomy_no_mesh_decisions",
        sa.Column("model_id", sa.Uuid(), nullable=False),
        sa.Column("muscle_id", sa.Uuid(), nullable=False),
        sa.Column("mesh_names", postgresql.ARRAY(sa.Text()), nullable=False),
        sa.Column("partial", sa.Boolean(), nullable=False),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["decided_by"],
            ["users.id"],
            name=op.f("fk_anatomy_no_mesh_decisions_decided_by_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["model_id"],
            ["anatomy_models.id"],
            name=op.f("fk_anatomy_no_mesh_decisions_model_id_anatomy_models"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["muscle_id"],
            ["anatomical_muscles.id"],
            name=op.f("fk_anatomy_no_mesh_decisions_muscle_id_anatomical_muscles"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("model_id", "muscle_id", name=op.f("pk_anatomy_no_mesh_decisions")),
    )
