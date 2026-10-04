from __future__ import annotations

import json

from app.services.constraints.builder import song_block_keys
from app.services.constraints.model import (
    ConstraintSet,
    HintList,
    ResolvedArtist,
    ResolvedSong,
)
from app.services.planner import PlanDecision


# The full active blocklist goes to the model even when a playlist import makes
# it thousands of pairs; sorting only keeps the rendering deterministic.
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
    details = [f"{label} [{'resolved' if artist.resolved else 'unresolved'}]"]
    if artist.genres:
        details.append(f"genres: {_quoted(artist.genres)}")
    if artist.tags:
        details.append(f"tags: {_quoted(artist.tags)}")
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
    if song.tag_vector:
        details.append(f"tags: {_quoted(song.tag_vector)}")
    if song.interpretation_note:
        details.append(f"interpretation: {song.interpretation_note}")
    return " ; ".join(details)


def build_proposer_prompt(
    plan: PlanDecision, constraints: ConstraintSet, *, minimal: bool = False
) -> str:
    """Proposer instructions and constraint context as one string; more_by_artist
    skips the proposer. `minimal` keeps only request, profile, restrictions and contract."""
    flags = plan.flags
    gates = constraints.gates
    ranker = constraints.ranker
    directives = constraints.proposer
    desired_count = min(max(directives.desired_count, 0), 30)
    profile_context = bool(
        directives.profile_genres
        or directives.profile_core_artists
        or directives.profile_instruments
        or directives.recent_feedback
    )
    grounding = "the listener profile" if minimal else "the grounding"
    lines = [
        "You are the proposer in a music recommendation workflow.",
        f"Name tracks for deterministic catalog verification using the request intent and {grounding} below.",
        "",
        "OUTPUT CONTRACT",
        'Your entire response must be exactly one JSON object with a single key "tracks" holding an array.',
        "Do not emit any text before or after that JSON object.",
        f"Return up to {desired_count} objects in the array.",
        'Each array object must have exactly these two keys: "artist" and "title".',
        'Both values must be non empty strings. Never add any other key inside an array object, explanation, or markdown.',
    ]
    if not minimal:
        lines.append("Every item must be released, canonical, catalog-findable.")
    lines.extend([
        "Fewer items are allowed when fewer tracks satisfy all rules. Never pad the array.",
        "",
        "EFFECTIVE INTENT",
    ])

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
            "Novelty profile genres to depart from: "
            f"{_quoted(directives.novelty_profile_genres)}."
        )
        lines.append(
            "Novelty avoid_core_artists: "
            f"{_quoted(directives.avoid_core_artists)}."
        )
    if directives.fresh_instruction:
        if ranker.fresh:
            lines.append("Freshness: vary the proposal within the listener profile and recent exposure.")
        else:
            lines.append("Freshness: vary the proposal within the listener profile.")
    if directives.profile_grounded_only:
        lines.append("The named seed references were not resolved; keep them as explicit context.")

    if minimal:
        lines.append("")
    else:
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
        lines.append(
            "Listener profile — the taste this listener has established. Context for "
            "judging fit, not a request and not a restriction:"
        )
        if directives.profile_genres:
            lines.append(f"  genres they listen to: {_quoted(directives.profile_genres)}")
        if directives.profile_instruments:
            lines.append(
                f"  instruments in the music they listen to: "
                f"{_quoted(directives.profile_instruments)}"
            )
        if directives.profile_core_artists:
            core_artists = (
                f"  artists they already listen to: {_quoted(directives.profile_core_artists)}"
            )
            if not minimal:
                # A reference point on purpose: most of what the listener already
                # plays is on the blocklist, so targeting these wastes the proposal.
                core_artists += (
                    " — a reference point, not a target: prefer their stylistic neighbors"
                    " and other artists in the same space."
                )
            lines.append(core_artists)
        if directives.recent_feedback:
            lines.append(
                "  Recent confirmed changes (+ added line, - removed line), newer than the "
                "profile they summarize; where they conflict, these win:"
            )
            lines.extend(f"    {line}" for line in directives.recent_feedback)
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

    if not minimal:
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
    lines.extend(["", "HARD RESTRICTIONS"])
    if not minimal:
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

    blocklist_rule = "Every pair below is prohibited."
    if not minimal:
        blocklist_rule += (
            " Compare proposals against the normalized artist key and canonical title key"
            " before emitting them."
        )
    lines.extend(["", "ACTIVE BLOCKLIST", blocklist_rule, "artist_key | canonical_title_key"])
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
            f"Use the explicit intent, {'listener profile' if minimal else 'resolved grounding'},"
            " and hard restrictions above. Return the JSON object now.",
            '{"tracks":[{"artist":"Artist Name","title":"Track Title"}]}',
        ]
    )
    return "\n".join(lines)
