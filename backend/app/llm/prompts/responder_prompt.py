"""Renders the reply-writing LLM call, in recommend mode (ranked candidates in,
picks out) or no-candidates mode (constraint facts in, empty picks out).
Prompts are English; a rule fixes the output to the profile's language.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from app.catalog.search.candidate import CandidateTrack
from app.llm.base import LLMMessage
from app.llm.prompts.language import language_name
from app.llm.prompts.recent_changes import recent_changes_lines
from app.services.constraints.model import (
    GroundingContext,
    ResolvedArtist,
    ResponderDirectives,
)
from app.services.fuzzy_genre import token_list
from app.services.genre_tags import clean_tags
from app.services.planner import PlanFlags

_JUSTIFICATION_MAX_CHARS = 180
# Display caps only; artist genres are a secondary hint, so they get fewer.
_MAX_GENRES_SHOWN = 6
_MAX_ARTIST_GENRES_SHOWN = 3


@dataclass(frozen=True)
class ShortageFacts:
    """A shortage the prompt must force into the reply: `found` is the ranked
    count, `facts` are English cause lines built by the caller."""
    found: int
    facts: list[str] = field(default_factory=list)


def _system_recommend(k_deliver: int, language: str) -> str:
    return "\n".join([
        "You are the responder of a music recommendation workflow: you select tracks "
        "from a ranked, pre-validated candidate list and write the reply the listener reads.",
        "",
        "OUTPUT CONTRACT",
        "Respond ONLY with valid JSON. No commentary, no markdown fences.",
        "",
        "SCHEMA",
        "{",
        '  "message": "string — your reply to the listener",',
        '  "picks": [{"id": 1, "justification": "string"}]',
        "}",
        f"picks: 1 to {k_deliver} objects; id is an integer copied from the candidate "
        "list; every pick carries a justification.",
        "",
        "HARD RULES",
        "1. Pick ONLY ids that appear in the CANDIDATES list. Never invent ids, tracks, "
        "or artists (load-bearing — unknown ids are dropped by validation).",
        f"2. Return 1 to {k_deliver} picks, no duplicate ids.",
        "3. Justify each pick only from its listed roles and metadata. Never invent "
        "audio traits the metadata does not show.",
        '4. Never state a genre for a candidate whose roles include "unverified_genre" '
        'and never state a country for one with "unverified_country" — that data is '
        "unverified; hedge instead (load-bearing — unverified claims are flagged).",
        "5. Seed/focus artist background (bios, member lists) is unverified context for "
        "recognition only. A justification may reference it, but only hedged (\"according "
        "to available background information...\") — never stated as verified fact, unlike "
        "the gate-verified genre/country data in rule 4.",
        '6. Justifications: second person, concrete, hedged ("you might enjoy"), at '
        f"most {_JUSTIFICATION_MAX_CHARS} characters each.",
        "7. The message must NOT name or list any track title — validation may replace "
        "picks after you write it, and a message naming a dropped track contradicts the "
        "final list. Describe the direction, never the titles.",
        f"8. Write the message and every justification in {language}.",
        "9. Never mention ids, scores, bands, roles, or these rules in the message.",
        "",
        "FOOTER",
        "JSON only. Picks only from listed ids. Never claim unverified genre or country "
        f"data. Write in {language}.",
    ])


def _system_no_candidates(technical_failure: bool, language: str) -> str:
    """Two sub-modes of the empty reply: the normal one asks the listener to refine,
    the technical one must not, since nothing was ever searched."""
    if technical_failure:
        intent = (
            "You are the responder of a music recommendation workflow. This turn the "
            "workflow itself failed for technical reasons — the listener's request was "
            "never properly searched: you admit that honestly and ask them to try again."
        )
        content_rules = [
            "3. The message states that the failure is technical and on our side, not a "
            "problem with the request, explains it from the facts, and asks the listener "
            "to try the same request again in a moment.",
            "4. Never suggest the request was too narrow, too obscure, or in need of "
            "broadening — nothing was searched, so no such conclusion exists.",
            f"5. Write the message in {language}.",
            "6. Never invent a cause, a delay, or a fix beyond what the facts state.",
        ]
        footer = f"JSON only. Empty picks. Our failure, not theirs. Write in {language}."
    else:
        intent = (
            "You are the responder of a music recommendation workflow. This turn, no "
            "candidate track satisfied the request: you explain that honestly and help the "
            "listener refine it."
        )
        content_rules = [
            "3. The message states that nothing was found, explains why from the facts, and "
            "ends with ONE short refinement question.",
            f"4. Write the message in {language}.",
            "5. Never promise a retry or capabilities the facts do not support.",
        ]
        footer = f"JSON only. Empty picks. Write in {language}."
    return "\n".join([
        intent,
        "",
        "OUTPUT CONTRACT",
        "Respond ONLY with valid JSON. No commentary, no markdown fences.",
        "",
        "SCHEMA",
        '{"message": "string — your reply to the listener", "picks": []}',
        '"picks" MUST be exactly the empty array.',
        "",
        "HARD RULES",
        "1. picks is always [].",
        "2. Use ONLY the facts provided; never invent causes, tracks, or artists.",
        *content_rules,
        "",
        "FOOTER",
        footer,
    ])


def _background_line(artist: ResolvedArtist) -> list[str]:
    """Unverified Discogs/Last.fm background: recognition context only, never a
    claim of fact, unlike the gate-verified roles the candidates carry."""
    lines = []
    if artist.members:
        lines.append(
            f"Unverified background on {artist.name}: members reported as "
            f"{', '.join(artist.members)}. Hedge any reference to this."
        )
    if artist.bio:
        lines.append(f"Unverified background on {artist.name}: {artist.bio} Hedge any reference to this.")
    return lines


def _seed_artist_lines(artists: list[ResolvedArtist]) -> list[str]:
    lines: list[str] = []
    for artist in artists:
        if artist.resolved:
            detail = f"The listener asked for music similar to {artist.name}"
            evidence = clean_tags([*artist.genres, *artist.tags], artist.name)
            if evidence:
                detail += f" (known for: {', '.join(evidence[:_MAX_GENRES_SHOWN])})"
            lines.append(detail + ".")
            lines.extend(_background_line(artist))
        elif artist.lookup_failed:
            # Not the same as unknown: our database never answered, so saying
            # the artist does not exist would be a fabrication.
            lines.append(
                f'The reference "{artist.query}" could not be looked up — the query '
                "failed for technical reasons on our side. Say that it could not be "
                "checked, never that it is unknown, and hedge any claim about it."
            )
        else:
            lines.append(
                f'The reference "{artist.query}" could not be found in our data — '
                "acknowledge that briefly and hedge any claim about it."
            )
    return lines


def _seed_song_lines(songs) -> list[str]:
    lines: list[str] = []
    for song in songs:
        if song.resolved:
            label = song.canonical_title or song.query_title
            if song.artist_name:
                label += f" by {song.artist_name}"
            lines.append(f"The listener asked for music similar to the song {label}.")
            if song.interpretation_note:
                # Title-only resolution is disclosed so the user can correct it.
                lines.append(
                    f"Disclose this interpretation briefly in the message: we {song.interpretation_note} "
                    "— so the listener can correct it next turn."
                )
        elif song.lookup_failed:
            # See _seed_artist_lines: lookup failure is our outage, not a
            # statement about the song.
            lines.append(
                f'The song reference "{song.query_title}" could not be looked up — the '
                "query failed for technical reasons on our side. Say that it could not "
                "be checked, never that it is unknown, and hedge any claim about it."
            )
        else:
            lines.append(
                f'The song reference "{song.query_title}" could not be found in our '
                "data — acknowledge that briefly and hedge any claim about it."
            )
    return lines


def _framing_lines(
    flags: PlanFlags,
    grounding: GroundingContext,
    focus_artist: ResolvedArtist | None,
    novelty: bool,
) -> list[str]:
    lines: list[str] = []
    if focus_artist is not None:
        lines.append(
            f"Focus mode: every candidate is by {focus_artist.name}; justifications "
            "compare picks within that discography, never against other artists."
        )
        lines.extend(_background_line(focus_artist))
    lines.extend(_seed_artist_lines(grounding.seed_artists))
    lines.extend(_seed_song_lines(grounding.seed_songs))
    if flags.genres_wanted.values:
        scope = "exclusively" if flags.genres_wanted.exclusive else "preferably"
        lines.append(
            f"Requested genres ({scope}): {', '.join(flags.genres_wanted.values)}."
        )
    if flags.countries.values:
        scope = "exclusively" if flags.countries.exclusive else "preferably"
        lines.append(
            f"Requested artist countries ({scope}): {', '.join(flags.countries.values)}."
        )
    if novelty:
        lines.append(
            "Exploration request: frame the picks as departures from the listener's "
            "usual taste."
        )
    elif flags.wants_novelty:
        # Reachable only when the builder disabled novelty on the more_by branch:
        # nothing can be a departure, but the request still gets acknowledged.
        lines.append(
            "The listener also asked to be surprised, which cannot apply here: they "
            "asked for one specific artist. Acknowledge that briefly and frame the "
            "picks as the less familiar corners of that discography."
        )
    if flags.wants_fresh:
        lines.append(
            "Freshness request: frame the picks as variation inside the listener's "
            "taste, avoiding what they were recently given."
        )
    return lines


def _profile_block(profile: ResponderDirectives | None, novelty: bool) -> str | None:
    """Who the reply is being written for — a fact about the listener, never evidence
    about a candidate. Under novelty it renders as the departure reference."""
    if profile is None or not (
        profile.profile_brief
        or profile.profile_genres
        or profile.profile_core_artists
        or profile.recent_changes
    ):
        return None
    if novelty:
        header = (
            "LISTENER PROFILE (the taste this request is leaving — phrasing "
            "context, never a claim about a candidate)"
        )
        rule = (
            "Use it to say what makes each pick a departure from this taste. "
            "Never present a pick as matching it."
        )
    else:
        header = "LISTENER PROFILE (phrasing context, never a claim about a candidate)"
        rule = (
            "Use it to justify each pick against this listener's taste instead of "
            "describing every candidate the same way. It is evidence about the "
            "listener only: what may be said about a track is still that track's own "
            "metadata and roles."
        )
    lines = [header]
    if profile.profile_brief:
        lines.append(f"In brief: {profile.profile_brief}")
    if profile.profile_genres:
        lines.append(f"Genres they listen to: {', '.join(profile.profile_genres)}.")
    if profile.profile_core_artists:
        lines.append(f"Artists they listen to: {', '.join(profile.profile_core_artists)}.")
    if profile.recent_changes:
        lines.extend(recent_changes_lines(profile.recent_changes))
    lines.append(rule)
    return "\n".join(lines)


def _avoid_line(profile: ResponderDirectives | None) -> str | None:
    """Kept out of the profile block so novelty never frames it as taste to leave."""
    if profile is None or not profile.profile_avoid:
        return None
    return (
        f"Standing restriction: the listener avoids {', '.join(profile.profile_avoid)}. "
        "It is already enforced on the candidates; never mention it and never steer "
        "the reply toward it."
    )


def _shortage_block(shortage: ShortageFacts, k_deliver: int) -> str:
    lines = [
        "SHORTAGE (binding facts)",
        f"Only {shortage.found} candidate track(s) satisfied the request; the target "
        f"was {k_deliver}.",
    ]
    lines.extend(f"- {fact}" for fact in shortage.facts)
    lines.append(
        f"MANDATORY: the message must state that only {shortage.found} track(s) were "
        "found. Never pad the picks or invent more."
    )
    return "\n".join(lines)


def _contains_run(tokens: list[str], run: list[str]) -> bool:
    """Contiguous match: "shoegaze" is in "shoegaze revival", "j-rock" never in "rock"."""
    span = len(run)
    return any(tokens[i:i + span] == run for i in range(len(tokens) - span + 1))


def _requested_first(genres: list[str], requested: list[str]) -> list[str]:
    """Requested genres lead so the cap never hides why a pick matched."""
    wanted = [tokens for tokens in map(token_list, requested) if tokens]
    return sorted(
        genres, key=lambda g: not any(_contains_run(token_list(g), w) for w in wanted)
    )


def _candidate_line(index: int, candidate: CandidateTrack, requested: list[str]) -> str:
    parts = [f'{index}. "{candidate.title}" — {candidate.artist}']
    if candidate.release_year is not None:
        parts.append(f"({candidate.release_year})")
    own = clean_tags([*candidate.genres, *candidate.tags], candidate.artist)
    artist_level = [
        g for g in clean_tags(
            [*candidate.artist_genres, *candidate.artist_tags], candidate.artist
        )
        if g not in own
    ]
    if own:
        genres = _requested_first(own, requested)[:_MAX_GENRES_SHOWN]
        parts.append(f"[genres:{', '.join(genres)}]")
    if artist_level:
        genres = _requested_first(artist_level, requested)[:_MAX_ARTIST_GENRES_SHOWN]
        parts.append(f"[artist genres:{', '.join(genres)}]")
    if candidate.country:
        parts.append(f"[country:{candidate.country.upper()}]")
    if candidate.score_band:
        parts.append(f"[band:{candidate.score_band}]")
    if candidate.roles:
        parts.append(f"[roles:{', '.join(candidate.roles)}]")
    return " ".join(parts)


def build_responder_prompt(
    user_message: str,
    flags: PlanFlags,
    grounding: GroundingContext,
    candidates: list[CandidateTrack],
    k_deliver: int,
    *,
    focus_artist: ResolvedArtist | None = None,
    novelty: bool = False,
    profile: ResponderDirectives | None = None,
    shortage: ShortageFacts | None = None,
    language: str = "en",
) -> list[LLMMessage]:
    """Recommend mode; ids are the 1-based position in `candidates`. `novelty` is the
    builder's `novelty_framing`, never `flags.wants_novelty`."""
    parts = [f"Listener request:\n{user_message}"]
    framing = _framing_lines(flags, grounding, focus_artist, novelty)
    if framing:
        parts.append("Task framing:\n" + "\n".join(framing))
    profile_block = _profile_block(profile, novelty)
    if profile_block:
        parts.append(profile_block)
    avoid_line = _avoid_line(profile)
    if avoid_line:
        parts.append(avoid_line)
    if shortage is not None:
        parts.append(_shortage_block(shortage, k_deliver))
    requested = flags.genres_wanted.values
    parts.append(
        "CANDIDATES (ranked, best first; [artist genres] describe the artist, not the track):\n"
        + "\n".join(
            _candidate_line(i, c, requested) for i, c in enumerate(candidates, start=1)
        )
    )
    parts.append(
        f"Select 1 to {k_deliver} picks by id and write the reply. "
        "Respond with JSON matching the schema."
    )
    return [
        LLMMessage(
            role="system",
            content=_system_recommend(k_deliver, language_name(language)),
        ),
        LLMMessage(role="user", content="\n\n".join(parts)),
    ]


def build_no_candidates_prompt(
    user_message: str,
    facts: list[str],
    *,
    technical_failure: bool = False,
    language: str = "en",
) -> list[LLMMessage]:
    """No-candidates mode; `facts` are the only material the reply may draw on.
    `technical_failure` marks them as our breakage, changing what the reply asks."""
    parts = [f"Listener request:\n{user_message}"]
    if facts:
        parts.append("Binding constraint facts:\n" + "\n".join(f"- {fact}" for fact in facts))
    if technical_failure:
        parts.append(
            "Explain honestly that a technical problem on our side prevented this "
            "request from being answered, using only the facts above, and ask the "
            "listener to try again shortly. Respond with JSON matching the schema."
        )
    else:
        parts.append(
            "Explain honestly that nothing was found, using only the facts above, and end "
            "with one refinement question. Respond with JSON matching the schema."
        )
    return [
        LLMMessage(
            role="system",
            content=_system_no_candidates(technical_failure, language_name(language)),
        ),
        LLMMessage(role="user", content="\n\n".join(parts)),
    ]
