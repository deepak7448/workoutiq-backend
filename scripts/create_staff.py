"""Make a staff account (the first admin can't be made through the API).

    uv run python -m scripts.create_staff --email admin@example.com --role admin [--name "Asha"]

Prompts for the password, so it never lands in shell history.
"""

import argparse
import asyncio
import getpass
import sys

from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.storage import s3_storage
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.permissions import STAFF_ROLES, StaffRole
from app.db.session import create_engine
from app.schemas.auth import check_new_password, normalize_email
from app.services.meta import ConfigCache, MetaService
from app.services.users import UsersService


async def create_staff(email: str, password: str, role: StaffRole, name: str | None) -> None:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session, s3_storage(settings) as storage:
            meta = MetaService(session, ConfigCache())
            user = await UsersService(session, storage, meta).create_staff(email, password, role, name)
    finally:
        await engine.dispose()
    print(f"Created {role} {user.id}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", required=True)
    parser.add_argument("--role", required=True, choices=STAFF_ROLES)
    parser.add_argument("--name")
    args = parser.parse_args()
    try:
        email = normalize_email(args.email)
        password = check_new_password(getpass.getpass("Password: "))
    except ValueError as exc:  # PydanticCustomError is a ValueError
        print(f"Not accepted: {exc}", file=sys.stderr)
        return 1
    try:
        asyncio.run(create_staff(email, password, args.role, args.name))
    except AppError:
        print("An account with that email already exists.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
