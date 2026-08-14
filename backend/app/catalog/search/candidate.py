from dataclasses import dataclass, field


@dataclass
class CandidateTrack:
    source: str
    source_id: str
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
    youtube_video_id: str | None = None
    youtube_artist_id: str | None = None
    youtube_album_id: str | None = None
    deezer_track_id: str | None = None
    deezer_artist_id: str | None = None
    deezer_album_id: str | None = None
    release_date: str | None = None
    country: str | None = None
    bpm: float | None = None
    genres: list[str] = field(default_factory=list)
    styles: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    instruments: list[str] = field(default_factory=list)
    alt_sources: list[str] = field(default_factory=list)
    rank_score: float = 0.0
    primary_artist: str | None = None

    @property
    def id(self) -> str:
        return f"{self.source}:{self.source_id}"
