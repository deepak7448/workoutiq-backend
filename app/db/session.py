from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine


def create_engine(database_url: str) -> AsyncEngine:
    # pool_pre_ping drops connections the server closed while idle (restarts, timeouts).
    return create_async_engine(database_url, pool_pre_ping=True)
