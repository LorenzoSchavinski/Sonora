from __future__ import annotations

import json

from app.llm.prompts.recent_changes import recent_changes_lines
from app.services.constraints.builder import song_block_keys
from app.services.constraints.model import (
    ConstraintSet,
    HintList,
    ResolvedArtist,
    ResolvedSong,
)
from app.services.genre_tags import clean_tags
from app.services.planner import PlanDecision


_HINT_SOURCE_ORDER = (
    "mb_tag_neighbors",
    "mb_relationships",
    "lastfm_similar",
    "deezer_related",
)


def _quoted(values: list[str]) -> str:
    return ", ".join(json.dumps(value, ensure_ascii=False) for value in values) or "none"


def _merge_values(*groups: list[str]) -> list[str]:
    return list(dict.fromkeys(value for group in groups for value in group if value))


def _ordered_hints(hints: list[HintList]) -> list[HintList]:
    """Keep source order stable when a caller assembled hints from a fan-out."""
    order = {source: index for index, source in enumerate(_HINT_SOURCE_ORDER)}
    return sorted(
        hints,
        key=lambda hint: (
            order.get(hint.source, len(order)),
            hint.source,
            hint.trust,
            tuple(hint.names),
        ),
    )


def _artist_context(artist: ResolvedArtist) -> str:
    # Canonical names ground only after a successful resolution: an unresolved
    # record may carry its query in `canonical_name` as a bare fallback.
    grounding_name = (
        artist.canonical_name if artist.resolved and artist.canonical_name else artist.query
    )
    label = json.dumps(grounding_name, ensure_ascii=False)
    if artist.resolved and artist.query != grounding_name:
        label += f" (request name {json.dumps(artist.query, ensure_ascii=False)})"
    state = "resolved" if artist.resolved else "unresolved"
    if not artist.resolved and artist.lookup_failed:
        state += "; lookup failed"
    details = [f"{label} [{state}]"]
    genres = clean_tags(artist.genres, artist.name)
    tags = [t for t in clean_tags(artist.tags, artist.name) if t not in genres]
    if genres:
        details.append(f"genres: {_quoted(genres)}")
    if tags:
        details.append(f"tags: {_quoted(tags)}")
    if artist.country:
        details.append(f"country: {artist.country}")
    # A Discogs members list and a Last.fm bio can both be present; render both,
    # hedged the same way.
    if artist.members:
        details.append(f"background (unverified): members {_quoted(artist.members)}")
    if artist.bio:
        details.append(f"background (unverified): {json.dumps(artist.bio, ensure_ascii=False)}")
    return " ; ".join(details)


def _song_context(song: ResolvedSong) -> str:
    request = song.query_title
    if song.query_artist:
        request = f"{song.query_artist} / {request}"
    grounding_title = (
        song.canonical_title if song.resolved and song.canonical_title else song.query_title
    )
    grounding_artist = (
        song.artist_name if song.resolved and song.artist_name else song.query_artist
    )
    if song.resolved and grounding_artist:
        label = (
            f"{json.dumps(grounding_artist, ensure_ascii=False)} / "
            f"{json.dumps(grounding_title, ensure_ascii=False)}"
        )
        rendered_label = label
    else:
        label = grounding_title
        if grounding_artist:
            label = f"{grounding_artist} / {label}"
        rendered_label = json.dumps(label, ensure_ascii=False)
    state_parts = ["resolved" if song.resolved else "unresolved"]
    if song.lookup_failed:
        state_parts.append("lookup failed")
    if song.lastfm_grounded:
        state_parts.append("lower-trust Last.fm tags")
    details = [
        f"{rendered_label} [{'; '.join(state_parts)}; request {json.dumps(request, ensure_ascii=False)}]"
    ]
    tags = clean_tags(song.tag_vector, song.artist_name)
    if tags:
        details.append(f"tags: {_quoted(tags)}")
    if song.interpretation_note:
        details.append(f"interpretation: {song.interpretation_note}")
    return " ; ".join(details)


def build_proposer_prompt(plan: PlanDecision, constraints: ConstraintSet) -> str:
    """Proposer instructions and constraint context as one string; more_by_artist
    skips the proposer."""
    flags = plan.flags
    gates = constraints.gates
    ranker = constraints.ranker
    directives = constraints.proposer
    desired_count = min(max(directives.desired_count, 0), 30)
    profile_context = bool(
        directives.profile_brief
        or directives.profile_genres
        or directives.profile_core_artists
        or directives.profile_instruments
        or directives.recent_changes
    )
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

    if directives.profile_grounded_only:
        # Similarity lines would invite guessing neighbours of names nothing is known about.
        lines.append(
            "The named seeds could not be resolved, so nothing is known about them: "
            "lean on the explicit intent and the listener profile below, and do not "
            "guess their neighbours."
            if profile_context
            else "The named seeds could not be resolved, so nothing is known about them: "
            "lean on the explicit intent only, and do not guess their neighbours."
        )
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
            lines.append(
                "Retrieval: no seed context is available; ground the proposal in the "
                "explicit intent and the listener profile below."
                if profile_context
                else "Retrieval: no seed context is available; use explicit intent only."
            )

    if flags.genres_wanted.values:
        scope = "exclusive" if flags.genres_wanted.exclusive else "preferred"
        lines.append(
            f"Genre direction: {_quoted(flags.genres_wanted.values)} ({scope})."
        )
    elif ranker.target_genres:
        lines.append(
            "Target genre space (the requested genres; with none requested, the "
            f"seeds' tags): {_quoted(ranker.target_genres)}."
        )

    if flags.countries.values:
        scope = "exclusive" if flags.countries.exclusive else "preferred"
        lines.append(
            f"Country direction: {_quoted(flags.countries.values)} ({scope})."
        )
    if ranker.target_countries:
        lines.append(
            "Target artist countries (ISO codes of the requested countries): "
            f"{_quoted(ranker.target_countries)}."
        )

    if ranker.novelty:
        lines.append("Exploration: leave the listener profile and seek a different musical area.")
        lines.append(
            "Novelty profile genres to depart from: "
            f"{_quoted(directives.novelty_profile_genres)}."
        )
        lines.append(
            "Exploration drops tracks whose primary artist is one of the listener's "
            f"core artists; never propose them: {_quoted(directives.avoid_core_artists)}."
        )
    if directives.fresh_instruction:
        if ranker.fresh:
            lines.append("Freshness: vary the proposal within the listener profile and recent exposure.")
        else:
            lines.append("Freshness: vary the proposal within the listener profile.")

    lines.extend(["", "GROUNDING CONTEXT"])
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

    if profile_context:
        # One steer per turn: a resolved seed leads and the taste only breaks ties.
        seeded = any(artist.resolved for artist in constraints.grounding.seed_artists) or any(
            song.resolved for song in constraints.grounding.seed_songs
        )
        lines.append(
            "Listener profile — the taste this listener has established. Context for "
            "judging fit, not a request and not a restriction:"
        )
        if directives.profile_brief:
            lines.append(f"  in brief: {directives.profile_brief}")
        if directives.profile_genres:
            lines.append(f"  genres they listen to: {_quoted(directives.profile_genres)}")
        if directives.profile_instruments:
            lines.append(
                f"  instruments in the music they listen to: "
                f"{_quoted(directives.profile_instruments)}"
            )
        if directives.profile_core_artists:
            # Most of what they already play is blocklisted, so these steer rather than target.
            steer = (
                "." if seeded
                else ": prefer their stylistic neighbors and other artists in the same space."
            )
            lines.append(
                f"  artists they already listen to: {_quoted(directives.profile_core_artists)}"
                f" — a reference point, not a target{steer}"
            )
        if directives.recent_changes:
            lines.extend(recent_changes_lines(directives.recent_changes, "  "))
        if seeded:
            lines.append(
                "  The seeds above lead: propose tracks in their stylistic space. This "
                "taste only breaks ties between tracks that already fit the seeds."
            )
        else:
            lines.append(
                "  Propose tracks that fit this taste unless the intent above asks for "
                "something else."
            )
        if gates.genre_gate is not None or gates.country_gate is not None:
            # The profile reaches the proposer even under an exclusive gate, so the
            # gate is restated as the harder rule: drift costs the request its pool.
            lines.append(
                "  The exclusive gate below overrides this taste: a proposal must "
                "satisfy the gate first, and the taste only chooses among tracks that "
                "already do. Never leave the gate to stay closer to the taste."
            )

    if constraints.grounding.hints:
        lines.extend(
            [
                "Related artist hints are low trust context only.",
                "They are unverified, may be wrong, and are optional stylistic context. They are never candidates or proof of catalog existence.",
            ]
        )
        for hint in _ordered_hints(constraints.grounding.hints):
            lines.append(f"  {hint.source} [{hint.trust} trust]: {_quoted(hint.names)}")
    else:
        lines.append("No related artist hints are available.")

    if constraints.degraded:
        lines.extend([
            "DEGRADED GROUNDING",
            "The following lookup or enrichment limitations are binding context. "
            "Do not treat missing grounding as verified evidence:",
        ])
        lines.extend(f"  {tag}" for tag in sorted(constraints.degraded))
    else:
        lines.append("No grounding degradation was recorded.")

    excluded_artists = _merge_values(flags.exclude_artists)
    lines.extend(
        [
            "",
            "HARD RESTRICTIONS",
            "Artist background context (marked \"background (unverified)\") may help you "
            "recognize an artist but is never a verified fact. Never assert it and never let "
            "it appear in the output tracks.",
        ]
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
    if flags.similar_to_artists:
        lines.append(
            f"Seed artists are also prohibited as recommendations: {_quoted(flags.similar_to_artists)}."
        )

    seed_song_keys = sorted(
        {
            pair
            for song in constraints.grounding.seed_songs
            for pair in song_block_keys(song)
        }
    )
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
    # Stated so the proposer doesn't spend slots on rejected terms.
    lines.append(
        f"Listener avoids (never propose): {_quoted(gates.avoid)}. "
        "Each is a genre or an artist this listener rejected for good."
    )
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
            "Every pair below is prohibited. Compare proposals against the normalized"
            " artist key and canonical title key before emitting them.",
            "artist_key | canonical_title_key",
        ]
    )
    # Sorted only for deterministic rendering.
    if directives.active_blocklist:
        lines.extend(
            f"{json.dumps(artist, ensure_ascii=False)} | {json.dumps(title, ensure_ascii=False)}"
            for artist, title in sorted(directives.active_blocklist)
        )
    else:
        lines.append("none")

    lines.extend(
        [
            "",
            "Use the explicit intent, resolved grounding, and hard restrictions above."
            " Return the JSON object now.",
            '{"tracks":[{"artist":"Artist Name","title":"Track Title"}]}',
        ]
    )
    return "\n".join(lines)
