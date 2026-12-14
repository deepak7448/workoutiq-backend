"""The HTTP side of catalogue caching: ETag, 304 and Cache-Control (ARCHITECTURE §19)."""

from collections.abc import Awaitable, Callable

from fastapi import Request, Response

from app.core.i18n import Language, language
from app.services.catalogue import Body, CatalogueService

MAX_AGE_S = 300


def matches(if_none_match: str | None, etag: str) -> bool:
    # No `*`: it would answer 304 for any URL, a missing id included.
    return etag in {tag.strip().removeprefix("W/") for tag in (if_none_match or "").split(",")}


async def catalog_response(
    request: Request,
    catalogue: CatalogueService,
    build: Callable[[Language], Awaitable[Body]],
    params: tuple[object, ...] = (),
    *,
    lang: Language | None = None,
    private: bool = False,
    cache: bool = True,
) -> Response:
    """The JSON for this path, its validated `params` and the language, or 304 when the caller already has
    it. The ETag and cache key come only from those (never the raw query), so unknown query parameters
    can't make new cache entries. `lang` overrides Accept-Language; `private` keeps a Premium body out of
    shared caches; `cache=False` skips Redis for free-text searches, which rarely repeat."""
    lang = lang or language(request.headers.get("Accept-Language"))
    etag = await catalogue.etag(lang, request.url.path, params)
    headers = {
        "ETag": etag,
        "Cache-Control": f"{'private' if private else 'public'}, max-age={MAX_AGE_S}",
        "Vary": "Accept-Language",
    }
    if matches(request.headers.get("If-None-Match"), etag):
        return Response(status_code=304, headers=headers)
    body = await catalogue.cached_json(etag, lambda: build(lang), store=cache)
    return Response(body, media_type="application/json", headers=headers)
