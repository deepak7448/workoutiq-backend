import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, DateTime, MetaData, Text, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# Fixed constraint names so Alembic autogenerate and downgrades are stable across databases.
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    # Every timestamp is timestamptz (stored in UTC).
    type_annotation_map = {datetime: DateTime(timezone=True)}  # noqa: RUF012


class UuidPk:
    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, server_default=func.gen_random_uuid())


class Timestamps:
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class Translated:
    """Catalogue text in other languages, from fitzone-design/data/i18n: `{"hi": {"name": "…"}}`."""

    i18n: Mapped[dict[str, Any]] = mapped_column(JSONB, server_default="{}")


class CatalogueKey:
    """The readable id from fitzone-design/data (`flat_bench_press`), shown in the API as `id`; foreign keys
    use the UUID (DECISIONS D-17). Tables using it add `key_check()`."""

    key: Mapped[str] = mapped_column(Text, unique=True)


def key_check() -> CheckConstraint:
    return CheckConstraint("key ~ '^[a-z0-9_]+$'", name="key_format")


def max_length(column: str, limit: int) -> CheckConstraint:
    """DATA_MODEL's `text(n)`."""
    return CheckConstraint(f"char_length({column}) <= {limit}", name=f"{column}_length")


def one_of(column: str, *values: str) -> CheckConstraint:
    """DATA_MODEL's enums are text + CHECK, so adding a value is a one-line migration."""
    allowed = ", ".join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=column)
