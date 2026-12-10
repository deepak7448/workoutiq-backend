"""Every public catalogue read, taken from the app's own routes: the body is exactly its documented response
model, and caching works the way API.md §6 promises the phone (ETag, 304, Vary: Accept-Language).

Catalogue routes send JSON they built and cached themselves, so FastAPI never checks it against the model;
this test does."""

from typing import Any

import pytest
from fastapi.routing import APIRoute
from pydantic import TypeAdapter

from app.api.v1 import anatomy, equipment, exercises, muscles, nutrition, programs
from tests.conftest import Api

pytestmark = pytest.mark.contract

# A real seed id for each path parameter; the program is a free one, so its body is public.
SAMPLE_IDS = {
    "muscle_id": "pectoralis_major_clavicular",
    "exercise_id": "flat_bench_press",
    "model_id": "male_placeholder_v1",
    "program_id": "full_body_3day",
    "food_id": "paneer",
}
QUERIES = {"/api/v1/exercises/search": "?q=bench"}
CACHED_TAGS = {"catalogue", "programs", "nutrition"}
CATALOGUE_ROUTERS = (muscles, anatomy, exercises, equipment, programs, nutrition)

CATALOGUE_READS = [
    pytest.param(
        route.path.format(**SAMPLE_IDS) + QUERIES.get(route.path, ""), route.response_model, id=route.path
    )
    for module in CATALOGUE_ROUTERS
    for route in module.router.routes
    if isinstance(route, APIRoute)
]


def test_every_cached_route_is_checked(openapi: dict[str, Any]) -> None:
    """A new catalogue router must be added to CATALOGUE_ROUTERS."""
    operations = [op for ops in openapi["paths"].values() for op in ops.values()]
    cached = [op for op in operations if CACHED_TAGS & set(op.get("tags", []))]

    assert len(cached) == len(CATALOGUE_READS)


@pytest.mark.parametrize(("url", "model"), CATALOGUE_READS)
async def test_body_is_exactly_the_response_model(catalog_api: Api, url: str, model: Any) -> None:
    response = await catalog_api.client.get(url, headers={"Accept-Language": "hi"})
    assert response.status_code == 200, response.text

    adapter = TypeAdapter(model)
    body = response.json()
    # A dump of the validated body drops unknown keys and shows coerced types, so equal means exact.
    assert adapter.dump_python(adapter.validate_python(body), mode="json") == body


@pytest.mark.parametrize(("url", "model"), CATALOGUE_READS)
async def test_etag_304_and_vary(catalog_api: Api, url: str, model: Any) -> None:
    english = await catalog_api.client.get(url)
    hindi = await catalog_api.client.get(url, headers={"Accept-Language": "hi"})
    again = await catalog_api.client.get(url, headers={"If-None-Match": english.headers["ETag"]})

    assert english.headers["Cache-Control"] == "public, max-age=300"
    assert "Accept-Language" in english.headers["Vary"].split(", ")
    assert english.headers["ETag"] != hindi.headers["ETag"]
    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["ETag"] == english.headers["ETag"]
