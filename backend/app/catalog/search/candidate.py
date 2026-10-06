import math
from dataclasses import dataclass, field
from numbers import Real
from urllib.parse import urlsplit


MAX_TEXT_LENGTH = 500
MAX_SOURCE_ID_LENGTH = 255
MAX_URL_LENGTH = 1000
MAX_DURATION_SECONDS = 24 * 60 * 60
MAX_DURATION_MILLISECONDS = MAX_DURATION_SECONDS * 1000
MAX_POPULARITY = 100


class ProviderFieldError(ValueError):
    """A provider result contained a field outside the catalog contract."""

    def __init__(self, field_name: str, message: str) -> None:
        super().__init__(f"{field_name}: {message}")
        self.field_name = field_name


def provider_text(
    value: object,
    field_name: str,
    *,
    required: bool = False,
    max_length: int = MAX_TEXT_LENGTH,
) -> str | None:
    if value is None and not required:
        return None
    if not isinstance(value, str):
        raise ProviderFieldError(field_name, "expected a string")
    value = value.strip()
    if required and not value:
        raise ProviderFieldError(field_name, "must not be blank")
    if len(value) > max_length:
        raise ProviderFieldError(field_name, "exceeds the field length")
    return value or None


def provider_id(value: object, field_name: str, *, required: bool = False) -> str | None:
    if value is None and not required:
        return None
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ProviderFieldError(field_name, "expected a string or integer id")
    if isinstance(value, int) and value < 0:
        raise ProviderFieldError(field_name, "must not be negative")
    text = str(value).strip()
    if not text:
        if required:
            raise ProviderFieldError(field_name, "must not be blank")
        return None
    if len(text) > MAX_SOURCE_ID_LENGTH:
        raise ProviderFieldError(field_name, "exceeds the source id length")
    return text


def provider_url(value: object, field_name: str) -> str | None:
    value = provider_text(value, field_name, max_length=MAX_URL_LENGTH)
    if value is None:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ProviderFieldError(
            field_name, "expected an absolute http(s) URL"
        ) from exc
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ProviderFieldError(field_name, "expected an absolute http(s) URL")
    return value


def bounded_source_id(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    return value if value and len(value) <= MAX_SOURCE_ID_LENGTH else None


def bounded_url(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    value = value.strip()
    if not value or len(value) > MAX_URL_LENGTH:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        return None
    return value


def provider_text_list(value: object, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ProviderFieldError(field_name, "expected a list")
    result: list[str] = []
    for item in value:
        text = provider_text(item, f"{field_name}[]", required=True)
        if text is not None:
            result.append(text)
    return result


def provider_id_list(value: object, field_name: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ProviderFieldError(field_name, "expected a list")
    result: list[str] = []
    for item in value:
        identifier = provider_id(item, f"{field_name}[]")
        if identifier is not None:
            result.append(identifier)
    return result


def provider_number(
    value: object,
    field_name: str,
    *,
    integer: bool = False,
    maximum: int | float | None = None,
) -> int | float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ProviderFieldError(field_name, "expected a finite number")
    try:
        finite = math.isfinite(value)
    except (OverflowError, TypeError):
        finite = False
    if not finite:
        raise ProviderFieldError(field_name, "expected a finite number")
    if value < 0:
        raise ProviderFieldError(field_name, "must not be negative")
    if maximum is not None and value > maximum:
        raise ProviderFieldError(field_name, "exceeds the field limit")
    if integer:
        try:
            whole = float(value).is_integer()
        except OverflowError:
            whole = False
        if not whole:
            raise ProviderFieldError(field_name, "expected an integer")
    return int(value) if integer else value


@dataclass
class CandidateTrack:
    source: str
    source_id: str | None
    title: str
    artist: str
    album: str | None = None
    cover_url: str | None = None
    preview_url: str | None = None
    external_url: str | None = None
    duration_ms: int | None = None
    itunes_broad_genre: str | None = None
    itunes_genres: list[str] = field(default_factory=list)
    spotify_track_id: str | None = None
    spotify_artist_ids: list[str] = field(default_factory=list)
    spotify_popularity: int | None = None
    # Popularity instrument, measurement only and never a ranking input.
    nb_fan: int | None = None
    youtube_video_id: str | None = None
    youtube_artist_id: str | None = None
    youtube_album_id: str | None = None
    deezer_track_id: str | None = None
    deezer_artist_id: str | None = None
    deezer_album_id: str | None = None
    release_date: str | None = None
    release_year: int | None = None
    country: str | None = None
    bpm: float | None = None
    genres: list[str] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    # MusicBrainz artist-level evidence, apart from the track's own genres and tags.
    artist_genres: list[str] = field(default_factory=list)
    artist_tags: list[str] = field(default_factory=list)
    instruments: list[str] = field(default_factory=list)
    rank_score: float = 0.0
    primary_artist: str | None = None
    # Canonical MusicBrainz artist MBID, populated only by track enrichment.
    artist_id: str | None = None
    # enrichment field → source that filled it
    provenance: dict[str, str] = field(default_factory=dict)
    # responder evidence stamped by the gates and the ranker
    roles: list[str] = field(default_factory=list)
    score_band: str | None = None

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"
