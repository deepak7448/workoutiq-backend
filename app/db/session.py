from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def create_engine(database_url: str) -> AsyncEngine:
    # pool_pre_ping drops connections the server closed while idle (restarts, timeouts). hide_parameters keeps
    # values (kg, reps, emails, ids) out of database error messages, which end up in logs.
    return create_async_engine(database_url, pool_pre_ping=True, hide_parameters=True)
