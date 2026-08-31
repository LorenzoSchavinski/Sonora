import asyncio
import logging
from collections.abc import Callable

import httpx

from app.catalog.search.candidate import (
    CandidateTrack,
    MAX_DURATION_MILLISECONDS,
    ProviderFieldError,
    provider_id,
    provider_number,
    provider_text,
    provider_text_list,
    provider_url,
)

logger = logging.getLogger(__name__)

ITUNES_SEARCH_URL = "https://itunes.apple.com/search"
_TIMEOUT = 10.0
_PROVIDER = "itunes"
# Storefront the API serves when no `country` parameter is sent. A hint equal
# to it adds nothing, so it keeps the single-request path.
_DEFAULT_STOREFRONT = "US"
_client: httpx.AsyncClient | None = None


def _field(field_name: str) -> str:
    return f"{_PROVIDER}.{field_name}"


def _get_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _client


async def search_itunes(
    query: str,
    limit: int = 10,
    country: str | None = None,
    on_hint_failure: Callable[[], None] | None = None,
) -> list[CandidateTrack]:
    """Search iTunes, merging the default and hinted storefronts when they differ.

    Raises only when both fail; `on_hint_failure` signals a swallowed hint failure.
    """
    hint = (country or "").strip().upper()
    if not hint or hint == _DEFAULT_STOREFRONT:
        return await _search_storefront(query, limit, None)
    if not _plausible_storefront(hint):
        logger.debug(
            "itunes ignoring malformed storefront hint %r for %r; "
            "searching the default storefront alone",
            hint, query,
        )
        return await _search_storefront(query, limit, None)

    default_result, hinted_result = await asyncio.gather(
        _search_storefront(query, limit, None),
        _search_storefront(query, limit, hint),
        return_exceptions=True,
    )
    for result in (default_result, hinted_result):
        # Cancellation and shutdown are not storefront outcomes to trade away.
        if isinstance(result, BaseException) and not isinstance(result, Exception):
            raise result
    if isinstance(default_result, Exception) and isinstance(hinted_result, Exception):
        # Chained, not dropped: only one exception can leave here, and the
        # hinted storefront's is the one no other line reports.
        raise default_result from hinted_result
    default_rows: list[CandidateTrack] = []
    hinted_rows: list[CandidateTrack] = []
    if isinstance(default_result, Exception):
        logger.warning(
            "itunes default storefront failed for %r (%s: %s); "
            "serving the %s storefront alone",
            query, type(default_result).__name__, default_result, hint,
        )
    else:
        default_rows = default_result
    if isinstance(hinted_result, Exception):
        logger.warning(
            "itunes storefront %s failed for %r (%s: %s); "
            "serving the default storefront alone",
            hint, query, type(hinted_result).__name__, hinted_result,
        )
        if on_hint_failure is not None:
            on_hint_failure()
    else:
        hinted_rows = hinted_result
    seen_ids = {row.source_id for row in default_rows}
    return default_rows + [
        row for row in hinted_rows if row.source_id not in seen_ids
    ]


def _plausible_storefront(hint: str) -> bool:
    """Shape check only: two ASCII letters, like every ISO alpha-2 code."""
    return len(hint) == 2 and hint.isascii() and hint.isalpha()


async def _search_storefront(
    query: str, limit: int, country: str | None
) -> list[CandidateTrack]:
    params: dict[str, object] = {
        "term": query,
        "media": "music",
        "entity": "song",
        "limit": limit,
    }
    if country is not None:
        params["country"] = country
    try:
        response = await _get_client().get(ITUNES_SEARCH_URL, params=params)
        response.raise_for_status()
    except httpx.HTTPError as exc:
        # DEBUG, not WARNING: whoever catches this logs it once with the context
        # that matters. This line only adds which storefront was in flight.
        logger.debug(
            "itunes search %s for %r on the %s storefront",
            type(exc).__name__, query, country or _DEFAULT_STOREFRONT,
        )
        raise

    try:
        data = response.json()
    except ValueError as exc:
        raise ProviderFieldError(_field("response"), "expected valid JSON") from exc
    if not isinstance(data, dict):
        raise ProviderFieldError(_field("response"), "expected an object")
    items = data.get("results")
    if not isinstance(items, list):
        raise ProviderFieldError(_field("results"), "expected a list")
    parsed: list[CandidateTrack] = []
    for item in items:
        if not isinstance(item, dict):
            raise ProviderFieldError(_field("results[]"), "expected an object")
        if item.get("kind") == "song":
            parsed.append(_parse(item))
    return parsed


def _parse(item: dict) -> CandidateTrack:
    if not isinstance(item, dict):
        raise ProviderFieldError(_field("item"), "expected an object")
    source_id = provider_id(item.get("trackId"), _field("trackId"), required=True)
    artist_name = provider_text(
        item.get("artistName"), _field("artistName"), required=True
    )
    title = provider_text(item.get("trackName"), _field("trackName"), required=True)
    cover = provider_url(item.get("artworkUrl100"), _field("artworkUrl100"))
    if cover:
        cover = cover.replace("100x100bb", "600x600bb")
    preview = provider_url(item.get("previewUrl"), _field("previewUrl"))
    # iTunes serves DRM-protected previews as .p.m4a (audio/x-m4p); browsers can't play them.
    if preview and (".p.m4a" in preview or preview.endswith(".m4p")):
        preview = None
    duration_ms = provider_number(
        item.get("trackTimeMillis"),
        _field("trackTimeMillis"),
        integer=True,
        maximum=MAX_DURATION_MILLISECONDS,
    )
    return CandidateTrack(
        source="itunes",
        source_id=source_id,
        title=title,
        artist=artist_name,
        primary_artist=artist_name,
        album=provider_text(item.get("collectionName"), _field("collectionName")),
        cover_url=cover or None,
        preview_url=preview,
        external_url=provider_url(item.get("trackViewUrl"), _field("trackViewUrl")),
        duration_ms=duration_ms,
        itunes_broad_genre=provider_text(
            item.get("primaryGenreName"), _field("primaryGenreName")
        ),
        itunes_genres=provider_text_list(item.get("genres"), _field("genres")),
        release_date=provider_text(item.get("releaseDate"), _field("releaseDate")),
    )
