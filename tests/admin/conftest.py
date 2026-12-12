from collections.abc import AsyncIterator

import pytest
from sqlalchemy import text

from tests.conftest import Api

# Every catalogue table the seed fills (the rest cascade from them).
CATALOGUE_TABLES = (
    "muscle_groups, equipment, workout_categories, exercises, workout_plans, nutrition_foods, meal_plans, "
    "anatomy_bodies, featured_items, subscription_products"
)


@pytest.fixture
async def edited_catalog(catalog_api: Api) -> AsyncIterator[Api]:
    """`catalog_api` for tests that change the catalogue: emptied afterwards, so the next test's seed load
    puts the files' catalogue back (0.2 s) instead of meeting this test's edits."""
    yield catalog_api
    async with catalog_api.app.state.engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {CATALOGUE_TABLES} CASCADE"))
