"""Every public catalogue read, taken from the app's own routes: the body is exactly its documented response
model, and caching works the way API.md §6 promises the phone (ETag, 304, Vary: Accept-Encoding).

Catalogue routes send JSON they built and cached themselves, so FastAPI never checks it against the model;
this test does."""

from typing import Any

import pytest
from fastapi.responses import RedirectResponse
from fastapi.routing import APIRoute
from pydantic import TypeAdapter

from app.api.v1 import catalog, equipment, exercises, muscles, nutrition, programs
from tests.conftest import Api

pytestmark = pytest.mark.contract

# A real seed id for each path parameter; the program is a free one, so its body is public.
SAMPLE_IDS = {
    "muscle_id": "pectoralis_major_clavicular",
    "exercise_id": "flat_bench_press",
    "program_id": "full_body_3day",
    "food_id": "paneer",
}
QUERIES = {"/api/v1/exercises/search": "?q=bench"}
CACHED_TAGS = {"catalogue", "programs", "nutrition"}
CATALOGUE_ROUTERS = (catalog, muscles, exercises, equipment, programs, nutrition)

CATALOGUE_READS = [
    pytest.param(
        route.path.format(**SAMPLE_IDS) + QUERIES.get(route.path, ""), route.response_model, id=route.path
    )
    for module in CATALOGUE_ROUTERS
    for route in module.router.routes
    # The video redirect (a 302 to a short-lived link) is not a cached body.
    if isinstance(route, APIRoute) and route.response_class is not RedirectResponse
]


def test_every_cached_route_is_checked(openapi: dict[str, Any]) -> None:
    """A new catalogue router must be added to CATALOGUE_ROUTERS."""
    operations = [op for ops in openapi["paths"].values() for op in ops.values()]
    reads = [op for op in operations if "302" not in op["responses"]]
    cached = [op for op in reads if CACHED_TAGS & set(op.get("tags", []))]

    assert len(cached) == len(CATALOGUE_READS)


@pytest.mark.parametrize(("url", "model"), CATALOGUE_READS)
async def test_body_is_exactly_the_response_model(catalog_api: Api, url: str, model: Any) -> None:
    response = await catalog_api.client.get(url)
    assert response.status_code == 200, response.text

    adapter = TypeAdapter(model)
    body = response.json()
    # A dump of the validated body drops unknown keys and shows coerced types, so equal means exact.
    assert adapter.dump_python(adapter.validate_python(body), mode="json") == body


@pytest.mark.parametrize(("url", "model"), CATALOGUE_READS)
async def test_etag_304_and_vary(catalog_api: Api, url: str, model: Any) -> None:
    first = await catalog_api.client.get(url)
    # English only: a language header changes nothing.
    other_language = await catalog_api.client.get(url, headers={"Accept-Language": "hi"})
    again = await catalog_api.client.get(url, headers={"If-None-Match": first.headers["ETag"]})

    assert first.headers["Cache-Control"] == "public, max-age=300"
    assert "Accept-Encoding" in first.headers["Vary"].split(", ")
    assert "Accept-Language" not in first.headers["Vary"]
    assert other_language.headers["ETag"] == first.headers["ETag"]
    assert (again.status_code, again.content) == (304, b"")
    assert again.headers["ETag"] == first.headers["ETag"]
