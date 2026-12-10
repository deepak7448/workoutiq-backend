"""The HTTP side of catalogue caching: ETag, 304 and Cache-Control (ARCHITECTURE §19)."""

from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from app.core.i18n import Language, language
from app.services.catalogue import Body, CatalogueService

MAX_AGE_S = 300


def matches(if_none_match: str | None, etag: str) -> bool:
    tags = {tag.strip().removeprefix("W/") for tag in (if_none_match or "").split(",")}
    return etag in tags or "*" in tags


async def catalog_response(
    request: Request,
    catalogue: CatalogueService,
    build: Callable[[Language], Awaitable[Body]],
    *,
    private: bool = False,
) -> Response:
    """The cached JSON for this URL and language, or 304 when the caller already has it. `private` keeps a
    Premium body out of shared caches (proxies, CDNs)."""
    lang = language(request.headers.get("Accept-Language"))
    etag = await catalogue.etag(lang, f"{request.url.path}?{request.url.query}")
    headers = {
        "ETag": etag,
        "Cache-Control": f"{'private' if private else 'public'}, max-age={MAX_AGE_S}",
        "Vary": "Accept-Language",
    }
    if matches(request.headers.get("If-None-Match"), etag):
        return Response(status_code=304, headers=headers)
    body = await catalogue.cached_json(etag, lambda: build(lang))
    return Response(body, media_type="application/json", headers=headers)
