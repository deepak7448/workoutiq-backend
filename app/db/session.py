import ssl
from pathlib import Path
from typing import Any

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from app.core.config import Settings

# A request's query is cut off by the database after 5 s (the client would have given up long before);
# jobs, the seed and the restore script get 60 s for their batches.
API_STATEMENT_TIMEOUT_S = 5
JOB_STATEMENT_TIMEOUT_S = 60
CONNECT_TIMEOUT_S = 5
# asyncpg's own deadline: a backstop if the server or the pooler stops answering. Later than the server's
# statement_timeout, so a slow query normally ends with the server's clearer error.
COMMAND_TIMEOUT_MARGIN_S = 5


def tls_connect_args(ssl_root_cert: Path | None) -> dict[str, ssl.SSLContext]:
    """verify-full when a CA file is set: the connection is encrypted and the server's certificate must chain
    to that CA and name the host dialled (Python's default context checks both). It takes the place of the
    URL's `?ssl=`. Unset = the URL's `?ssl=` decides (staging and prod refuse to start without one that
    encrypts)."""
    if ssl_root_cert is None:
        return {}
    return {"ssl": ssl.create_default_context(cafile=ssl_root_cert)}


def create_engine(
    settings: Settings, database_url: str | None = None, *, statement_timeout_s: int = API_STATEMENT_TIMEOUT_S
) -> AsyncEngine:
    """The engine for `settings.database_url`, or for `database_url` (another database reached the same way:
    `scripts.after_restore`'s live one)."""
    # pool_pre_ping drops connections the server closed while idle (restarts, timeouts). hide_parameters keeps
    # values (kg, reps, emails, ids) out of database error messages, which end up in logs.
    engine = create_async_engine(
        database_url or settings.database_url,
        pool_pre_ping=True,
        hide_parameters=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        connect_args={
            **tls_connect_args(settings.database_ssl_root_cert),
            "timeout": CONNECT_TIMEOUT_S,
            "command_timeout": statement_timeout_s + COMMAND_TIMEOUT_MARGIN_S,
        },
    )

    # A plain SET on each new connection, not asyncpg's `server_settings`: those travel as startup
    # parameters, which poolers (PgBouncer, Supavisor) may refuse. Supabase's session pooler keeps one
    # server connection per client connection, so the setting lasts. Autocommit, or the pool's rollback on
    # check-in would undo it.
    @event.listens_for(engine.sync_engine, "connect")
    def set_statement_timeout(dbapi_connection: Any, _record: Any) -> None:
        autocommit = dbapi_connection.autocommit
        dbapi_connection.autocommit = True
        cursor = dbapi_connection.cursor()
        cursor.execute(f"SET statement_timeout = '{statement_timeout_s}s'")
        cursor.close()
        dbapi_connection.autocommit = autocommit

    return engine
