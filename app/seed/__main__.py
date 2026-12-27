"""Loads the catalogue from seed_data/, the backend's copy of fitzone-design/data (DATA_MODEL §17;
`make seed-sync` refreshes the copy).

uv run python -m app.seed               check the files, then load them (one transaction)
uv run python -m app.seed --check       only check the files
uv run python -m app.seed --with-demo   also make the demo account (dev and staging; needs DEMO_PASSWORD)
uv run python -m app.seed --set KEY JSON   save one admin setting, checked like the admin's edit; e.g.
    grievance_contact before production's first start (it refuses to start without it)
"""

import argparse
import asyncio
import json
import sys

from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import Settings, get_settings
from app.core.errors import AppError
from app.core.security import hash_password
from app.db.session import JOB_STATEMENT_TIMEOUT_S, create_engine
from app.models.configuration import ConfigKey
from app.schemas.auth import check_new_password
from app.seed.load import DEMO_EMAIL, load_catalogue, load_demo_account, load_store_product_ids
from app.seed.read import read_seed
from app.seed.report import Report, SeedError
from app.services.meta import ConfigCache, MetaService, ensure_config_defaults


def demo_password(settings: Settings) -> str:
    if settings.env == "prod":
        raise SeedError(["--with-demo is refused when ENV=prod"])
    if not settings.demo_password:
        raise SeedError(["--with-demo needs DEMO_PASSWORD in the environment"])
    try:
        return check_new_password(settings.demo_password)
    except ValueError as exc:  # PydanticCustomError is a ValueError
        raise SeedError([f"DEMO_PASSWORD is not accepted: {exc}"]) from exc


async def seed(settings: Settings, *, with_demo: bool = False) -> tuple[Report, bool]:
    """Returns the report and whether the demo account was made. Raises SeedError, writing nothing, when
    the files have problems or the demo isn't allowed."""
    password = demo_password(settings) if with_demo else None
    data = read_seed(settings.seed_data_dir)
    password_hash = await hash_password(password) if password else None
    engine = create_engine(settings, statement_timeout_s=JOB_STATEMENT_TIMEOUT_S)
    try:
        async with engine.begin() as conn:
            await ensure_config_defaults(conn)
            report = await load_catalogue(conn, data)
            await load_store_product_ids(conn, settings.play_product_ids, settings.appstore_product_ids)
            made_demo = await load_demo_account(conn, data, password_hash) if password_hash else False
    finally:
        await engine.dispose()
    return report, made_demo


async def set_config(settings: Settings, key: str, value: str) -> None:
    """Saved and audited as `system`; refused like the admin's edit (unknown key, wrong value)."""
    engine = create_engine(settings, statement_timeout_s=JOB_STATEMENT_TIMEOUT_S)
    try:
        async with async_sessionmaker(engine)() as session:
            await MetaService(session, ConfigCache()).set_config(
                None, "system", ConfigKey(key), json.loads(value)
            )
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--check", action="store_true", help="only check the files")
    parser.add_argument("--with-demo", action="store_true", help="also make the demo account")
    parser.add_argument("--set", nargs=2, metavar=("KEY", "JSON"), help="save one admin setting")
    args = parser.parse_args()
    settings = get_settings()
    if args.set:
        try:
            asyncio.run(set_config(settings, *args.set))
        except (ValueError, AppError) as exc:  # an unknown key, bad JSON, or a value the rules refuse
            print(f"Nothing was saved: {exc!r}", file=sys.stderr)
            return 1
        print(f"{args.set[0]}: saved")
        return 0
    try:
        if args.check:
            read_seed(settings.seed_data_dir)
            print(f"{settings.seed_data_dir}: no problems")
            return 0
        report, made_demo = asyncio.run(seed(settings, with_demo=args.with_demo))
    except SeedError as exc:
        print("\n".join([f"Nothing was written. {exc}:", *exc.problems]), file=sys.stderr)
        return 1
    print("\n".join(report.lines()))
    if args.with_demo:
        print(f"demo account {DEMO_EMAIL}: {'made' if made_demo else 'already there'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
