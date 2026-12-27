"""Test accounts for the load test (loadtest/locustfile.py), signed in here so the run doesn't hit the sign-in
limits (20 an hour per IP). Dev and staging only: never real people.

    uv run python -m scripts.loadtest_users 200 build/loadtest_tokens.json

Writes a JSON list of access tokens (15 minutes each, so run the test right after) to the file, readable by
you only; it never prints them (a task's output goes to its log). Running it again signs the same accounts
in again. The accounts are `loadtest-<n>@example.com` with a random password nobody knows;
delete them with the admin when done.
"""

import asyncio
import json
import secrets
import sys
from datetime import UTC, datetime
from pathlib import Path

from arq.connections import ArqRedis
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.clients.email import QueuedEmailClient
from app.core.config import REDIS_OPTIONS, get_settings
from app.core.security import hash_password
from app.db.session import create_engine
from app.models.auth import Profile, User, UserSettings
from app.repositories import users
from app.services.auth import AuthService
from app.services.meta import ConfigCache, MetaService
from app.services.otp import CODE_TTL


async def account(session: AsyncSession, number: int, password_hash: str) -> User:
    email = f"loadtest-{number}@example.com"
    user = await users.get_by_email(session, email)
    if user is not None:
        return user
    # staff_role=None: known to be no staff, so the sign-in doesn't lazy-load it.
    user = User(
        email=email, email_verified_at=datetime.now(UTC), password_hash=password_hash, staff_role=None
    )
    session.add(user)
    await session.flush()
    session.add_all(
        [Profile(user_id=user.id, full_name=f"Load test {number}"), UserSettings(user_id=user.id)]
    )
    return user


async def main(count: int) -> list[str]:
    settings = get_settings()
    if settings.env not in ("dev", "staging"):
        sys.exit(f"load-test accounts are for dev and staging only, not ENV={settings.env}")
    engine = create_engine(settings)
    # The queue for the new-sign-in emails.
    redis = ArqRedis.from_url(settings.redis_url, **REDIS_OPTIONS)
    password_hash = await hash_password(secrets.token_urlsafe(24))  # one hash: nobody signs in with it
    tokens = []
    async with async_sessionmaker(engine, expire_on_commit=False)() as session:
        meta = MetaService(session, ConfigCache(live=False))
        email = QueuedEmailClient(redis, expires=CODE_TTL)
        auth = AuthService(session, redis, email, settings, meta, storage=None)  # type: ignore[arg-type]
        for number in range(count):
            user = await account(session, number, password_hash)
            tokens.append((await auth.sign_in_on(user, "mobile")).access_token)
            await session.commit()
    await redis.aclose()
    await engine.dispose()
    return tokens


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python -m scripts.loadtest_users <count> <tokens file>")
    out = Path(sys.argv[2])
    out.touch(mode=0o600)  # private before any token is in it
    out.chmod(0o600)  # touch keeps an existing file's mode
    out.write_text(json.dumps(asyncio.run(main(int(sys.argv[1])))))
    print(f"loadtest_users: access tokens written to {out}")
