from __future__ import annotations

import json

from app.catalog.text_normalize import track_key
from app.services.constraints.model import ConstraintSet, ResolvedArtist, ResolvedSong
from app.services.planner import PlanDecision


# Blocklist pairs rendered into the prompt. The listing is advisory only —
# _clean_tracks drops every blocklisted proposal deterministically against the
# full set — so a playlist-import user's thousands of pairs would be pure input
# token cost. Sorted then truncated keeps the rendered slice deterministic.
_MAX_RENDERED_BLOCKLIST = 200


def _quoted(values: list[str]) -> str:
    return ", ".join(json.dumps(value, ensure_ascii=False) for value in values) or "none"


def _merge_values(*groups: list[str]) -> list[str]:
    return list(dict.fromkeys(value for group in groups for value in group if value))


def _artist_context(artist: ResolvedArtist) -> str:
    label = json.dumps(artist.name, ensure_ascii=False)
    if artist.query != artist.name:
        label += f" (request name {json.dumps(artist.query, ensure_ascii=False)})"
    state = "resolved" if artist.resolved else "unresolved"
    details = [f"{label} [{state}]"]
    if artist.genres:
        details.append(f"genres: {_quoted(artist.genres)}")
    if artist.tags:
        details.append(f"tags: {_quoted(artist.tags)}")
    if artist.country:
        details.append(f"country: {artist.country}")
    # Discogs members-only hits no longer null out a Last.fm bio (§5.1/§5.3
    # gap-fill fix), so both can be present at once — render both when so,
    # it's more grounding context and still hedged the same way.
    if artist.members:
        details.append(f"background (unverified): members {_quoted(artist.members)}")
    if artist.bio:
        details.append(f"background (unverified): {json.dumps(artist.bio, ensure_ascii=False)}")
    return " ; ".join(details)


def _song_context(song: ResolvedSong) -> str:
    query = song.query_title
    if song.query_artist:
        query = f"{song.query_artist} / {query}"
    label = song.canonical_title or song.query_title
    if song.artist_name:
        label = f"{song.artist_name} / {label}"
    state = "resolved" if song.resolved else "unresolved"
    details = [
        f"{json.dumps(label, ensure_ascii=False)} [{state}; request {json.dumps(query, ensure_ascii=False)}]"
    ]
    if song.tag_vector:
        details.append(f"tags: {_quoted(song.tag_vector)}")
    if song.interpretation_note:
        details.append(f"interpretation: {song.interpretation_note}")
    return " ; ".join(details)


def _seed_song_keys(songs: list[ResolvedSong]) -> list[tuple[str, str]]:
    keys: set[tuple[str, str]] = set()
    for song in songs:
        artist = song.artist_name or song.query_artist
        title = song.canonical_title or song.query_title
        if artist and title:
            keys.add(track_key(artist, title))
    return sorted(keys)


def build_proposer_prompt(plan: PlanDecision, constraints: ConstraintSet) -> str:
    """Return the proposer instructions and constraint context as one string."""
    flags = plan.flags
    gates = constraints.gates
    ranker = constraints.ranker
    directives = constraints.proposer
    desired_count = min(max(directives.desired_count, 0), 30)
    lines = [
        "You are the proposer in a music recommendation workflow.",
        "Name tracks for deterministic catalog verification using the request intent and the grounding below.",
        "",
        "OUTPUT CONTRACT",
        'Your entire response must be exactly one JSON object with a single key "tracks" holding an array.',
        "Do not emit any text before or after that JSON object.",
        f"Return up to {desired_count} objects in the array.",
        'Each array object must have exactly these two keys: "artist" and "title".',
        'Both values must be non empty strings. Never add any other key inside an array object, explanation, or markdown.',
        "Every item must be released, canonical, catalog-findable.",
        "Fewer items are allowed when fewer tracks satisfy all rules. Never pad the array.",
        "",
        "EFFECTIVE INTENT",
    ]

    if gates.focus_artist is not None:
        focus = gates.focus_artist.name
        requested_focus = flags.more_by_artist or focus
        focus_line = f"Retrieval: find tracks by {json.dumps(requested_focus, ensure_ascii=False)} only."
        if requested_focus != focus:
            focus_line += f" The catalog name is {json.dumps(focus, ensure_ascii=False)}."
        lines.append(focus_line)
    else:
        if flags.similar_to_artists:
            lines.append(
                "Artist similarity: find stylistic neighbors of "
                f"{_quoted(flags.similar_to_artists)}; do not propose those seed artists."
            )
        if flags.similar_to_songs:
            song_seeds = [
                f"{entry.get('artist') or 'artist not specified'} / {entry['title']}"
                for entry in flags.similar_to_songs
            ]
            lines.append(
                "Song similarity: use these songs as stylistic seeds: "
                f"{_quoted(song_seeds)}; do not propose the seed recordings."
            )
        if not flags.similar_to_artists and not flags.similar_to_songs:
            lines.append("Retrieval: no seed context is available; use explicit intent only.")

    if flags.genres_wanted.values:
        scope = "exclusive" if flags.genres_wanted.exclusive else "preferred"
        lines.append(
            f"Genre direction: {_quoted(flags.genres_wanted.values)} ({scope})."
        )
    if ranker.target_genres:
        lines.append(f"Effective genre space: {_quoted(ranker.target_genres)}.")

    if flags.countries.values:
        scope = "exclusive" if flags.countries.exclusive else "preferred"
        lines.append(
            f"Country direction: {_quoted(flags.countries.values)} ({scope})."
        )
    if ranker.target_countries:
        lines.append(f"Effective country codes: {_quoted(ranker.target_countries)}.")

    if ranker.novelty:
        lines.append("Exploration: leave the listener profile and seek a different musical area.")
        lines.append(
            "Novelty avoid_profile_genres: "
            f"{_quoted(getattr(directives, 'avoid_profile_genres', []))}."
        )
        lines.append(
            "Novelty avoid_core_artists: "
            f"{_quoted(getattr(directives, 'avoid_core_artists', []))}."
        )
    if directives.fresh_instruction:
        if ranker.fresh:
            lines.append("Freshness: vary the proposal within the listener profile and recent exposure.")
        else:
            lines.append("Freshness: vary the proposal within the listener profile.")
    if directives.profile_grounded_only:
        lines.append("The named seed references were not resolved; keep them as explicit context.")

    lines.extend(["", "GROUNDING CONTEXT"])
    if gates.focus_artist is not None:
        lines.append("Focus artist context:")
        lines.append(f"  {_artist_context(gates.focus_artist)}")
    if constraints.grounding.seed_artists:
        lines.append("Resolved artist seeds:")
        lines.extend(
            f"  {_artist_context(artist)}" for artist in constraints.grounding.seed_artists
        )
    if constraints.grounding.seed_songs:
        lines.append("Resolved song seeds:")
        lines.extend(
            f"  {_song_context(song)}" for song in constraints.grounding.seed_songs
        )
    if not constraints.grounding.seed_artists and not constraints.grounding.seed_songs:
        lines.append("No resolved seed context is available.")

    if constraints.grounding.hints:
        lines.extend(
            [
                "Related artist hints are low trust context only.",
                "They are unverified, may be wrong, and are optional stylistic context. They are never candidates or proof of catalog existence.",
            ]
        )
        for hint in constraints.grounding.hints:
            lines.append(f"  {hint.source} [{hint.trust} trust]: {_quoted(hint.names)}")
    else:
        lines.append("No related artist hints are available.")

    excluded_artists = _merge_values(flags.exclude_artists)
    lines.extend(["", "HARD RESTRICTIONS"])
    lines.append(
        "Artist background context (marked \"background (unverified)\") may help you "
        "recognize an artist but is never a verified fact. Never assert it and never let "
        "it appear in the output tracks."
    )
    lines.append(f"Excluded artist names: {_quoted(excluded_artists)}.")
    lines.append(
        "An excluded artist means the track's primary credit. Do not reject a track "
        "only because an excluded artist is featured or a guest credit."
    )
    lines.append(
        "Never propose an artist whose normalized key is in the deterministic artist gate: "
        f"{_quoted(sorted(gates.artist_blocks))}."
    )
    if flags.similar_to_artists and gates.focus_artist is None:
        lines.append(
            f"Seed artists are also prohibited as recommendations: {_quoted(flags.similar_to_artists)}."
        )

    seed_song_keys = _seed_song_keys(constraints.grounding.seed_songs)
    lines.append("Seed song exclusions use canonical normalized track key pairs:")
    lines.append("artist_key | canonical_title_key")
    if seed_song_keys:
        lines.extend(
            f"{json.dumps(artist, ensure_ascii=False)} | {json.dumps(title, ensure_ascii=False)}"
            for artist, title in seed_song_keys
        )
    else:
        lines.append("none")

    excluded_genres = _merge_values(flags.exclude_genres, gates.exclude_genres)
    lines.append(f"Excluded genres: {_quoted(excluded_genres)}. Do not propose a track that violates them.")
    if gates.genre_gate is not None:
        lines.append(
            "Exclusive genre gate: keep proposals within "
            f"{_quoted(gates.genre_gate)}; do not use a track known to violate this gate."
        )

    if gates.country_gate is not None:
        lines.append(
            "Exclusive country gate: keep proposals within these artist country codes: "
            f"{_quoted(gates.country_gate)}; do not use an artist known to be outside them."
        )
    elif flags.countries.values:
        lines.append(
            "Country preference: use artists from the requested countries when the catalog provides that context."
        )
    else:
        lines.append("Country exclusions: none.")

    lines.extend(
        [
            "",
            "ACTIVE BLOCKLIST",
            "Every pair below is prohibited. Compare proposals against the normalized artist key and canonical title key before emitting them.",
            "artist_key | canonical_title_key",
        ]
    )
    if directives.active_blocklist:
        blocklist = sorted(directives.active_blocklist)
        lines.extend(
            f"{json.dumps(artist, ensure_ascii=False)} | {json.dumps(title, ensure_ascii=False)}"
            for artist, title in blocklist[:_MAX_RENDERED_BLOCKLIST]
        )
        # Name the remainder so the model reads the list as partial and does not
        # infer that an unlisted track is therefore allowed.
        hidden = len(blocklist) - _MAX_RENDERED_BLOCKLIST
        if hidden > 0:
            lines.append(f"...and {hidden} more prohibited pairs not listed here.")
    else:
        lines.append("none")

    lines.extend(
        [
            "",
            "Use the explicit intent, resolved grounding, and hard restrictions above. Return the JSON object now.",
            '{"tracks":[{"artist":"Artist Name","title":"Track Title"}]}',
        ]
    )
    return "\n".join(lines)
