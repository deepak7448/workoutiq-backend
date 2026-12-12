"""Muscles, equipment, exercises and their media, the 3D model manifests, and featured items (DATA_MODEL §2,
§14). Loaded from fitzone-design/data by app/seed; read by the public catalogue endpoints."""

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Column,
    ForeignKey,
    Index,
    LargeBinary,
    Numeric,
    SmallInteger,
    Table,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import (
    Base,
    CatalogueKey,
    Timestamps,
    Translated,
    UuidPk,
    key_check,
    max_length,
    one_of,
)


def trigram_index(name: str, column: str) -> Index:
    """For `q=` search: ILIKE and pg_trgm similarity (ARCHITECTURE §14)."""
    return Index(name, column, postgresql_using="gin", postgresql_ops={column: "gin_trgm_ops"})


class MuscleGroup(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    __tablename__ = "muscle_groups"
    __table_args__ = (key_check(), max_length("display_name", 60), max_length("group_word", 40))

    display_name: Mapped[str] = mapped_column(Text, unique=True)
    group_word: Mapped[str] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(SmallInteger)
    # Made in the admin; only these can be deleted, and only when empty.
    custom: Mapped[bool] = mapped_column(server_default="false")
    # The staff member who last edited it (NULL once that account is purged).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set by every admin edit; NULL = an untouched seed row, which the seed may update (DATA_MODEL §17).
    admin_edited_at: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]


muscle_related = Table(
    "muscle_related",
    Base.metadata,
    Column("muscle_id", ForeignKey("anatomical_muscles.id", ondelete="CASCADE"), primary_key=True),
    Column("related_muscle_id", ForeignKey("anatomical_muscles.id", ondelete="CASCADE"), primary_key=True),
    # The seed's list order, which the app shows.
    Column("position", SmallInteger, nullable=False),
    CheckConstraint("muscle_id <> related_muscle_id", name="not_self"),
)


class AnatomicalMuscle(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    """Never deleted. `key` is the spec §6 id and the 3D mesh base name."""

    __tablename__ = "anatomical_muscles"
    __table_args__ = (
        key_check(),
        max_length("display_name", 120),
        max_length("common_name", 120),
        max_length("location", 600),
        max_length("primary_function", 600),
        max_length("secondary_function", 600),
        one_of("layer", "superficial", "deep"),
        CheckConstraint("views <@ ARRAY['front', 'back', 'left', 'right']", name="views"),
    )

    display_name: Mapped[str] = mapped_column(Text)
    common_name: Mapped[str] = mapped_column(Text)
    group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("muscle_groups.id", ondelete="RESTRICT"), index=True
    )
    location: Mapped[str] = mapped_column(Text)
    primary_function: Mapped[str] = mapped_column(Text)
    secondary_function: Mapped[str | None] = mapped_column(Text)
    layer: Mapped[str] = mapped_column(Text)
    views: Mapped[list[str]] = mapped_column(ARRAY(Text))
    # The staff member who last edited it (NULL once that account is purged).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set by every admin edit; NULL = an untouched seed row, which the seed may update (DATA_MODEL §17).
    admin_edited_at: Mapped[datetime | None]

    group: Mapped[MuscleGroup] = relationship(lazy="raise")
    related: Mapped[list["AnatomicalMuscle"]] = relationship(
        secondary=muscle_related,
        primaryjoin=lambda: AnatomicalMuscle.id == muscle_related.c.muscle_id,
        secondaryjoin=lambda: AnatomicalMuscle.id == muscle_related.c.related_muscle_id,
        order_by=lambda: muscle_related.c.position,
        lazy="raise",
    )


class Equipment(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    __tablename__ = "equipment"
    __table_args__ = (key_check(), max_length("display_name", 60))

    display_name: Mapped[str] = mapped_column(Text)


class WorkoutCategory(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    __tablename__ = "workout_categories"
    __table_args__ = (
        key_check(),
        max_length("name", 60),
        max_length("description", 300),
        max_length("equipment_note", 200),
    )

    name: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    level: Mapped[str] = mapped_column(Text)
    days_per_week: Mapped[int] = mapped_column(SmallInteger)
    equipment_note: Mapped[str] = mapped_column(Text)


exercise_equipment = Table(
    "exercise_equipment",
    Base.metadata,
    Column("exercise_id", ForeignKey("exercises.id", ondelete="CASCADE"), primary_key=True),
    Column("equipment_id", ForeignKey("equipment.id", ondelete="RESTRICT"), primary_key=True, index=True),
    # The seed's list order, which the app shows.
    Column("position", SmallInteger, nullable=False),
)


class Exercise(UuidPk, Timestamps, CatalogueKey, Translated, Base):
    __tablename__ = "exercises"
    __table_args__ = (
        key_check(),
        max_length("name", 80),
        max_length("description", 600),
        max_length("unlisted_equipment", 120),
        max_length("starting_position", 600),
        max_length("breathing", 600),
        max_length("recommended_sets", 40),
        max_length("recommended_reps", 40),
        max_length("recommended_rest", 40),
        one_of("difficulty", "beginner", "intermediate", "advanced"),
        one_of("exercise_type", "compound", "isolation"),
        one_of("equipment_match", "all", "any"),
        one_of("status", "draft", "published"),
        Index("ix_exercises_status_category", "status", "category"),
        trigram_index("ix_exercises_name_trgm", "name"),
    )

    slug: Mapped[str] = mapped_column(Text, unique=True)
    name: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    description: Mapped[str] = mapped_column(Text)
    difficulty: Mapped[str] = mapped_column(Text, index=True)
    exercise_type: Mapped[str] = mapped_column(Text)
    equipment_match: Mapped[str] = mapped_column(Text)
    unlisted_equipment: Mapped[str | None] = mapped_column(Text)
    starting_position: Mapped[str] = mapped_column(Text)
    breathing: Mapped[str] = mapped_column(Text)
    movement_steps: Mapped[list[str]] = mapped_column(ARRAY(Text))
    common_mistakes: Mapped[list[str]] = mapped_column(ARRAY(Text))
    safety: Mapped[list[str]] = mapped_column(ARRAY(Text))
    recommended_sets: Mapped[str] = mapped_column(Text)
    recommended_reps: Mapped[str] = mapped_column(Text)
    recommended_rest: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="draft")
    # The staff member who last edited it (NULL once that account is purged).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set by every admin edit; NULL = an untouched seed row, which the seed may update (DATA_MODEL §17).
    admin_edited_at: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]

    equipment: Mapped[list[Equipment]] = relationship(
        secondary=exercise_equipment, order_by=lambda: exercise_equipment.c.position, lazy="raise"
    )
    muscles: Mapped[list["ExerciseMuscle"]] = relationship(lazy="raise")
    media: Mapped[list["ExerciseMedia"]] = relationship(lazy="raise")


class ExerciseMuscle(Base):
    __tablename__ = "exercise_muscles"
    __table_args__ = (
        one_of("role", "primary", "secondary"),
        Index("ix_exercise_muscles_muscle_id_role", "muscle_id", "role"),
    )

    exercise_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("exercises.id", ondelete="CASCADE"), primary_key=True
    )
    muscle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("anatomical_muscles.id", ondelete="RESTRICT"), primary_key=True
    )
    role: Mapped[str] = mapped_column(Text)
    # Spec §10 "where supported by validated content"; no data has it yet.
    contribution: Mapped[Decimal | None] = mapped_column(Numeric(3, 2))

    muscle: Mapped[AnatomicalMuscle] = relationship(lazy="joined")


class ExerciseMedia(UuidPk, Timestamps, Base):
    """The admin's media slot. `pending` until a real file exists: no invented exercise media."""

    __tablename__ = "exercise_media"
    __table_args__ = (
        UniqueConstraint("exercise_id", "kind"),
        one_of("kind", "image", "video"),
        one_of("status", "pending", "ready", "failed"),
    )

    exercise_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("exercises.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text, server_default="pending")
    # use_alter: media_files points back at this table.
    current_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("media_files.id", ondelete="SET NULL", use_alter=True)
    )

    # Every version ever uploaded, newest first (removing a file only clears `current_file_id`).
    files: Mapped[list["MediaFile"]] = relationship(
        foreign_keys="MediaFile.exercise_media_id", order_by="MediaFile.version.desc()", lazy="raise"
    )


class MediaFile(UuidPk, Timestamps, Base):
    """Every uploaded version of an exercise media slot or a 3D model (phase 9)."""

    __tablename__ = "media_files"
    __table_args__ = (
        UniqueConstraint("exercise_media_id", "version"),
        CheckConstraint("num_nonnulls(exercise_media_id, anatomy_model_id) = 1", name="one_owner"),
        max_length("file_name", 200),
    )

    exercise_media_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("exercise_media.id", ondelete="CASCADE")
    )
    anatomy_model_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("anatomy_models.id", ondelete="CASCADE"), index=True
    )
    version: Mapped[int]
    bucket: Mapped[str] = mapped_column(Text)
    object_key: Mapped[str] = mapped_column(Text)
    file_name: Mapped[str] = mapped_column(Text)
    content_type: Mapped[str] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    width_px: Mapped[int | None]
    height_px: Mapped[int | None]
    duration_s: Mapped[Decimal | None] = mapped_column(Numeric(6, 2))
    sha256: Mapped[bytes] = mapped_column(LargeBinary)
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class MediaUpload(UuidPk, Timestamps, Base):
    """Staging for every upload (phases 5 and 9)."""

    __tablename__ = "media_uploads"
    __table_args__ = (
        one_of(
            "purpose", "exercise_image", "exercise_video", "anatomy_glb", "progress_photo", "profile_photo"
        ),
        one_of("status", "awaiting_upload", "pending", "ready", "rejected", "expired"),
        Index("ix_media_uploads_expires_at", "expires_at"),  # the retention sweep (any status)
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str] = mapped_column(Text)
    target_ref: Mapped[dict[str, Any]] = mapped_column(JSONB)
    declared_type: Mapped[str] = mapped_column(Text)
    declared_size: Mapped[int] = mapped_column(BigInteger)
    staging_key: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(Text)
    # An ErrorCode value: why it was rejected.
    reason: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime]


class AnatomyBody(Base):
    """Version counter per body, so a version number is never reused."""

    __tablename__ = "anatomy_bodies"
    __table_args__ = (one_of("body", "male", "female"),)

    body: Mapped[str] = mapped_column(Text, primary_key=True)
    last_version: Mapped[int]


class AnatomyModel(UuidPk, Timestamps, CatalogueKey, Base):
    __tablename__ = "anatomy_models"
    __table_args__ = (
        key_check(),
        UniqueConstraint("body", "version"),
        one_of("status", "current", "draft", "previous", "rolled_back"),
        max_length("display_name", 120),
        # At most one current and one draft version per body.
        Index(
            "uq_anatomy_models_body_current", "body", unique=True, postgresql_where=text("status = 'current'")
        ),
        Index("uq_anatomy_models_body_draft", "body", unique=True, postgresql_where=text("status = 'draft'")),
    )

    body: Mapped[str] = mapped_column(ForeignKey("anatomy_bodies.body"))
    version: Mapped[int]
    status: Mapped[str] = mapped_column(Text)
    # The seed mannequin is a placeholder, labelled as one everywhere.
    placeholder: Mapped[bool]
    display_name: Mapped[str] = mapped_column(Text)
    format: Mapped[str] = mapped_column(Text)
    format_note: Mapped[str | None] = mapped_column(Text)
    # NULL for the procedural placeholder (no file).
    glb_file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("media_files.id", use_alter=True))
    generated_at: Mapped[datetime | None]
    generator: Mapped[str | None] = mapped_column(Text)
    published_at: Mapped[datetime | None]
    uploaded_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # The staff member who last edited it (NULL once that account is purged).
    updated_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Set by every admin edit; NULL = an untouched seed row, which the seed may update (DATA_MODEL §17).
    admin_edited_at: Mapped[datetime | None]


class AnatomyMesh(UuidPk, Timestamps, Base):
    __tablename__ = "anatomy_meshes"
    __table_args__ = (
        UniqueConstraint("model_id", "mesh_name"),
        max_length("mesh_name", 120),
        one_of("side", "left", "right"),
    )

    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("anatomy_models.id", ondelete="CASCADE"))
    mesh_name: Mapped[str] = mapped_column(Text)
    # Where the name comes in the file (the manifest keeps the file's order).
    position: Mapped[int]
    side: Mapped[str | None] = mapped_column(Text)
    layer: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str | None] = mapped_column(Text)


class AnatomyModelStructure(UuidPk, Timestamps, Base):
    """Mesh → muscle, per model version. Each mesh is used once."""

    __tablename__ = "anatomy_model_structures"
    __table_args__ = (Index("ix_anatomy_model_structures_model_id_muscle_id", "model_id", "muscle_id"),)

    model_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("anatomy_models.id", ondelete="CASCADE"))
    mesh_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("anatomy_meshes.id", ondelete="CASCADE"), unique=True
    )
    muscle_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("anatomical_muscles.id", ondelete="RESTRICT"))

    mesh: Mapped[AnatomyMesh] = relationship(lazy="joined")
    muscle: Mapped[AnatomicalMuscle] = relationship(lazy="joined")


class AnatomyNoMeshDecision(Base):
    """The admin's "No mesh in this model" / "Publish without {mesh}" (phase 9)."""

    __tablename__ = "anatomy_no_mesh_decisions"

    model_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("anatomy_models.id", ondelete="CASCADE"), primary_key=True
    )
    muscle_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("anatomical_muscles.id", ondelete="RESTRICT"), primary_key=True
    )
    mesh_names: Mapped[list[str]] = mapped_column(ARRAY(Text))
    partial: Mapped[bool]
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime] = mapped_column(server_default=func.now())


class FeaturedItem(UuidPk, Timestamps, Base):
    """The admin's Featured slots; dates are inclusive and can't overlap within a slot."""

    __tablename__ = "featured_items"
    __table_args__ = (
        one_of("slot", "home_program", "explore_exercise", "nutrition_food"),
        CheckConstraint("end_on >= start_on", name="dates"),
        ExcludeConstraint(
            ("slot", "="),
            (text("daterange(start_on, end_on, '[]')"), "&&"),
            name="featured_items_no_overlap",
            using="gist",
        ),
    )

    slot: Mapped[str] = mapped_column(Text)
    item_key: Mapped[str] = mapped_column(Text)
    start_on: Mapped[date]
    end_on: Mapped[date]
