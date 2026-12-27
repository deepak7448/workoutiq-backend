import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import create_async_engine

import app.models  # noqa: F401  (registers the tables)
from app.core.config import get_settings
from app.db.base import Base
from app.db.session import tls_connect_args

config = context.config
if config.config_file_name is not None:
    # Keep the app's loggers alive when tests run migrations in-process.
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = Base.metadata
# Tests pass their own (local) database through `Config.attributes`; everything else uses DATABASE_URL, with
# the server's TLS rules (DATABASE_SSL_ROOT_CERT = verify-full).
if "database_url" in config.attributes:
    database_url, ssl_root_cert = config.attributes["database_url"], None
else:
    settings = get_settings()
    database_url, ssl_root_cert = settings.database_url, settings.database_ssl_root_cert


def run_migrations_offline() -> None:
    """`alembic upgrade --sql`: print the SQL instead of running it."""
    context.configure(url=database_url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(
        database_url, poolclass=pool.NullPool, connect_args=tls_connect_args(ssl_root_cert)
    )
    async with engine.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
