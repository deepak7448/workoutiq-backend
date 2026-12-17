"""Body measurements and progress photos (DATA_MODEL §9). Private: only the owner ever reads them."""

import uuid
from datetime import date
from decimal import Decimal

from sqlalchemy import BigInteger, CheckConstraint, Index, Numeric, Text, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base, Timestamps, UuidPk
from app.models.auth import owner_fk

TAPE_FIELDS = ("chest_cm", "waist_cm", "arm_cm", "thigh_cm", "hip_cm")


class BodyMeasurement(UuidPk, Timestamps, Base):
    """One row per person and day: the weight and the tape measurements, any of them empty."""

    __tablename__ = "body_measurements"
    __table_args__ = (
        UniqueConstraint("user_id", "measured_on"),
        CheckConstraint("weight_kg BETWEEN 20 AND 400", name="weight_kg"),
        *(CheckConstraint(f"{name} BETWEEN 10 AND 300", name=name) for name in TAPE_FIELDS),
        CheckConstraint(f"num_nonnulls(weight_kg, {', '.join(TAPE_FIELDS)}) > 0", name="at_least_one"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    measured_on: Mapped[date]
    weight_kg: Mapped[Decimal | None] = mapped_column(Numeric(5, 2))
    chest_cm: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    waist_cm: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    arm_cm: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    thigh_cm: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    hip_cm: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))


class ProgressPhoto(UuidPk, Timestamps, Base):
    """A re-encoded photo (WebP, EXIF and GPS gone) and its thumbnail in the private bucket, under
    `users/{user_id}/photos/`. Read only through 5-minute presigned links made for the owner."""

    __tablename__ = "progress_photos"
    __table_args__ = (
        UniqueConstraint("user_id", "client_uuid"),
        Index("ix_progress_photos_user_id_taken_on_id", "user_id", "taken_on", "id"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(owner_fk())
    # The phone's id of the photo. The app always sets it; the default is only a safety net.
    client_uuid: Mapped[uuid.UUID] = mapped_column(server_default=func.gen_random_uuid())
    taken_on: Mapped[date]
    object_key: Mapped[str] = mapped_column(Text)
    thumb_object_key: Mapped[str] = mapped_column(Text)
    width_px: Mapped[int]
    height_px: Mapped[int]
    size_bytes: Mapped[int] = mapped_column(BigInteger)
