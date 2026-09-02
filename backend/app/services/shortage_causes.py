"""Shortage diagnosis and its deterministic English: every zero-result turn
resolves to one `ShortageCause` naming how much of the search actually ran.
Specifics go to the log; the sentence names nothing of the system.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import Enum

from app.services.constraints.model import ConstraintSet, ResolvedArtist

logger = logging.getLogger(__name__)

# Funnel key prefix for the more_by discography fallback, completed with the
# serving source ("lastfm" | "deezer"). One key per source, not a flag.
DISCOGRAPHY_FALLBACK_PREFIX = "discography_fallback_"
# How many non-MB catalogs answered about a more_by artist, held tracks or not.
# The difference between "they hold nothing" and "nobody was ever asked".
DISCOGRAPHY_LISTED = "discography_listed"


class ShortageCause(Enum):
    """What a listener can be told about an empty turn, by how much of the
    search ran. `str()` is the user-facing sentence."""

    NOT_SEARCHED = "not_searched"
    PARTLY_SEARCHED = "partly_searched"
    NOTHING_FOUND = "nothing_found"
    ALL_REMOVED = "all_removed"

    def __str__(self) -> str:
        return _SENTENCES[self]


# The only sentences a listener can receive for an empty turn; the responder
# rewrites them in their language. No specifics ride here.
_SENTENCES: dict[ShortageCause, str] = {
    ShortageCause.NOT_SEARCHED: (
        "The search could not be completed, so nothing is known about this "
        "request either way."
    ),
    ShortageCause.PARTLY_SEARCHED: (
        "The search could only partly run, so we cannot be sure whether "
        "matching tracks exist."
    ),
    ShortageCause.NOTHING_FOUND: "The search ran and found nothing for this request.",
    # Worded for both uses: verified matches a rule removed, and a proposal
    # list cleaned to empty before any catalog was searched.
    ShortageCause.ALL_REMOVED: (
        "Tracks were suggested, but none of them could be recommended."
    ),
}


class _EvidenceKind(str, Enum):
    """The catalog-evidence states the cause builders branch on."""

    FAILED = "failed"
    HEALTHY_EMPTY = "healthy_empty"
    MIXED_OUTAGE = "mixed_outage"


@dataclass(frozen=True)
class _CatalogEvidence:
    kind: _EvidenceKind
    proposed: int = 0
    failed: int = 0


def _failed_proposal_count(funnel: dict[str, int]) -> int:
    if "total_failure" in funnel:
        return funnel["total_failure"]
    return max(funnel.get("search_error", 0), funnel.get("provider_parse_error", 0))


def _catalog_evidence(funnel: dict[str, int]) -> _CatalogEvidence | None:
    proposed = funnel.get("proposed", 0)
    mixed = funnel.get("mixed_failure", 0)
    failed = _failed_proposal_count(funnel) + mixed
    usable = funnel.get("verified_unique", 0)
    if proposed > 0 and usable == 0:
        if mixed:
            return _CatalogEvidence(
                _EvidenceKind.MIXED_OUTAGE,
                proposed,
                min(proposed, failed),
            )
        if failed >= proposed:
            return _CatalogEvidence(_EvidenceKind.FAILED, proposed, proposed)
        if failed:
            return _CatalogEvidence(_EvidenceKind.MIXED_OUTAGE, proposed, failed)
        return _CatalogEvidence(_EvidenceKind.HEALTHY_EMPTY, proposed, failed)
    return None


def request_descriptor(constraints: ConstraintSet) -> str:
    """A short English clause naming what was searched, parameterized from the
    ConstraintSet."""
    gates = constraints.gates
    if gates.focus_artist is not None and gates.focus_artist.resolved:
        return f"more tracks by {gates.focus_artist.name}"
    grounding = constraints.grounding
    seeds = [artist.name for artist in grounding.seed_artists if artist.resolved]
    seeds += [
        song.canonical_title or song.query_title
        for song in grounding.seed_songs
        if song.resolved
    ]
    if seeds:
        return f"music similar to {', '.join(seeds)}"
    if constraints.ranker.target_genres:
        return f"{', '.join(constraints.ranker.target_genres)} tracks"
    if constraints.ranker.target_countries:
        return f"tracks from {', '.join(constraints.ranker.target_countries)}"
    return "your request"


def _constraint_facts(constraints: ConstraintSet) -> list[str]:
    """English lines naming the binding constraints, for the prompt."""
    ranker = constraints.ranker
    facts: list[str] = []
    if ranker.target_genres:
        scope = "exclusively" if ranker.exclusive_genres else "preferably"
        facts.append(f"Requested genres ({scope}): {', '.join(ranker.target_genres)}.")
    if ranker.target_countries:
        scope = "exclusively" if ranker.exclusive_countries else "preferably"
        facts.append(
            f"Requested artist countries ({scope}): {', '.join(ranker.target_countries)}."
        )
    if constraints.gates.exclude_genres:
        facts.append(f"Excluded genres: {', '.join(constraints.gates.exclude_genres)}.")
    return facts


def _all_catalog_lookups_failed(funnel: dict[str, int]) -> bool:
    """True when EVERY proposal's catalog lookup errored out. `mixed_failure`
    marks a partial outage, which stays below this bar."""
    proposed = funnel.get("proposed", 0)
    return (
        proposed > 0
        and not funnel.get("mixed_failure", 0)
        and _failed_proposal_count(funnel) >= proposed
    )


@dataclass(frozen=True)
class _UnresolvedReference:
    """One planner reference the constraint builder could not canonicalize,
    typed so a failed song lookup is not confused with an unknown artist."""
    kind: str            # "artist" | "song" — rendered, so the listener sees which
    name: str            # the planner's own string for this reference
    lookup_failed: bool  # never looked up, as opposed to looked up and missing


def _unresolved_references(constraints: ConstraintSet) -> list[_UnresolvedReference]:
    """Every seed reference that did not resolve. Not the focus artist: the
    more_by branch skips seed resolution and `focus_cause` speaks for it."""
    grounding = constraints.grounding
    return [
        *(
            _UnresolvedReference("artist", artist.query, artist.lookup_failed)
            for artist in grounding.seed_artists
            if not artist.resolved
        ),
        *(
            _UnresolvedReference("song", song.query_title, song.lookup_failed)
            for song in grounding.seed_songs
            if not song.resolved
        ),
    ]


def failed_lookup_count(constraints: ConstraintSet) -> int:
    """How many references never got an answer — MB errored or the hang guard
    cut it off. Not reportable as unknown: the lookup did not happen."""
    count = sum(
        1 for reference in _unresolved_references(constraints) if reference.lookup_failed
    )
    focus = constraints.gates.focus_artist
    if focus is not None and focus.lookup_failed:
        count += 1
    return count


def resolution_outage(constraints: ConstraintSet) -> bool:
    """True when the empty pool traces back to MB being unavailable rather than
    to a request nothing matches. Only an ungrounded request qualifies."""
    focus = constraints.gates.focus_artist
    if focus is not None:
        return focus.lookup_failed
    references = [*constraints.grounding.seed_artists, *constraints.grounding.seed_songs]
    return not any(reference.resolved for reference in references) and any(
        reference.lookup_failed for reference in references
    )


def _dropped_match_reasons(funnel: dict[str, int]) -> list[str]:
    """Log fragments for catalog matches the verifier discarded as
    undeliverable, counted per reason so the diagnosis can name them."""
    reasons: list[str] = []
    no_preview = funnel.get("dropped_no_preview", 0)
    if no_preview:
        reasons.append(f"{no_preview} had no playable link or preview")
    invalid_id = funnel.get("dropped_invalid_source_id", 0)
    if invalid_id:
        reasons.append(f"{invalid_id} had no usable catalog id")
    return reasons


def _usable_matches(funnel: dict[str, int]) -> int:
    """Distinct deliverable tracks that reached the seen filter."""
    return funnel.get("verified_unique", 0)


def _proposer_output_unusable(funnel: dict[str, int]) -> bool:
    """True when the proposer answered but every suggestion was malformed and
    none was removed by policy: broken output is a technical failure."""
    return (
        funnel.get("proposed", 0) == 0
        and bool(funnel.get("proposer_malformed"))
        and not funnel.get("proposer_blocklisted")
    )


def technical_cause(constraints: ConstraintSet, funnel: dict[str, int]) -> str | None:
    """Which of our failures emptied the pool — MB, the proposer, the discography
    sources or the catalogs — or None when no matching music is the honest answer.
    The tag names the stage that broke and rides the turn's telemetry as `error`,
    so the diagnosis and the row cannot disagree. Earliest stage first."""
    if resolution_outage(constraints):
        return "mb_unavailable"
    if funnel.get("proposer_failed"):
        return "proposer_failed"
    if _proposer_output_unusable(funnel):
        return "proposer_output_unusable"
    fallback_served = discography_fallback_served(funnel)
    if funnel.get("discography_unavailable") and not fallback_served:
        return "discography_unavailable"
    if _all_catalog_lookups_failed(funnel):
        return "catalog_lookups_failed"
    return None


def technical_failure(constraints: ConstraintSet, funnel: dict[str, int]) -> bool:
    """Whether the empty pool is our fault rather than a genuine absence of
    matching music. The predicate side of `technical_cause`."""
    return technical_cause(constraints, funnel) is not None


def focus_unlistable(focus: ResolvedArtist) -> bool:
    """MB holds no entry for the focus artist, so it cannot list a discography
    and the turn depends entirely on the non-MB fallback."""
    return focus.mb_absent


def discography_fallback_served(funnel: dict[str, int]) -> bool:
    """Whether a non-MB source listed the focus artist's tracks this turn,
    keeping the never-listed diagnosis off a turn where a listing did run."""
    return any(key.startswith(DISCOGRAPHY_FALLBACK_PREFIX) for key in funnel)


def _discography_answered(funnel: dict[str, int]) -> bool:
    """Whether the whole non-MB chain answered about the focus artist; only a
    full answer makes an empty listing a fact about the artist."""
    return funnel.get(DISCOGRAPHY_LISTED, 0) > 0 and not funnel.get(
        "discography_unavailable"
    )


def _discography_partly_answered(funnel: dict[str, int]) -> bool:
    """Whether the non-MB chain half-answered: one catalog holds nothing,
    another could not be reached, so the emptiness is unestablished."""
    return funnel.get(DISCOGRAPHY_LISTED, 0) > 0 and bool(
        funnel.get("discography_unavailable")
    )


def focus_cause(focus: ResolvedArtist, funnel: dict[str, int]) -> ShortageCause:
    """more_by dead-end discriminator, technical branches before shortage ones
    at every stage: a failed MB lookup is not an unknown artist."""
    proposed = funnel.get("proposed", 0)
    name = focus.name
    fallback_served = discography_fallback_served(funnel)
    answered = _discography_answered(funnel)
    partly_answered = _discography_partly_answered(funnel)
    if focus.lookup_failed and not fallback_served:
        # A served fallback did check a catalog, so the never-checked
        # diagnosis cannot apply behind one.
        if answered:
            logger.warning(
                "shortage: MB lookup of %s failed; the non-MB chain answered and "
                "holds no tracks (listed_by=%d)",
                focus.query, funnel.get(DISCOGRAPHY_LISTED, 0),
            )
            return ShortageCause.PARTLY_SEARCHED
        if partly_answered:
            logger.warning(
                "shortage: MB lookup of %s failed; one non-MB catalog holds no "
                "tracks, another could not be reached", focus.query,
            )
            return ShortageCause.PARTLY_SEARCHED
        logger.warning(
            "shortage: MB lookup of %s failed and no non-MB catalog answered; the "
            "artist's catalog was never checked", focus.query,
        )
        return ShortageCause.NOT_SEARCHED
    if funnel.get("discography_unavailable") and not fallback_served:
        if partly_answered:
            logger.warning(
                "shortage: MB has no entry for %s; one non-MB catalog holds no "
                "tracks, another could not be reached", focus.query,
            )
            return ShortageCause.PARTLY_SEARCHED
        # Calling the artist unknown, or their catalog empty, would state a
        # search we could not run.
        logger.warning(
            "shortage: MB has no entry for %s and the non-MB chain could not be "
            "reached; the artist's recordings were never listed", focus.query,
        )
        return ShortageCause.NOT_SEARCHED
    if not focus.resolved:
        logger.warning("shortage: artist %s could not be found in MB", focus.query)
        return ShortageCause.NOTHING_FOUND
    if proposed == 0:
        if focus_unlistable(focus) and not fallback_served:
            if answered:
                # The catalogs that answered establish the zero-recordings fact.
                logger.warning(
                    "shortage: MB has no entry for %s and the non-MB chain answered "
                    "with no tracks (listed_by=%d)",
                    name, funnel.get(DISCOGRAPHY_LISTED, 0),
                )
                return ShortageCause.NOTHING_FOUND
            # No listing established anything: a gap in our index, not in the
            # artist's catalog.
            logger.warning(
                "shortage: MB has no entry for %s and no listing ran; the artist's "
                "recordings were never listed", name,
            )
            return ShortageCause.NOT_SEARCHED
        if funnel.get("proposer_blocklisted"):
            blocklisted = funnel["proposer_blocklisted"]
            if fallback_served:
                # Only the fallback listed, so the exhaustion covers just what
                # those catalogs hold.
                if focus.lookup_failed:
                    logger.warning(
                        "shortage: MB could not be reached about %s and every track "
                        "the fallback listed was already heard (blocklisted=%d)",
                        name, blocklisted,
                    )
                    return ShortageCause.ALL_REMOVED
                logger.warning(
                    "shortage: MB has no entry for %s and every track the fallback "
                    "listed was already heard (blocklisted=%d)", name, blocklisted,
                )
                return ShortageCause.ALL_REMOVED
            # The no-repeat rule emptied the whole MB discography before the
            # sample was drawn, so the exhaustion claim covers all of it.
            logger.warning(
                "shortage: the no-repeat rule emptied the whole MB discography of "
                "%s (blocklisted=%d)", name, blocklisted,
            )
            return ShortageCause.ALL_REMOVED
        logger.warning("shortage: MB lists no recordings by %s", name)
        return ShortageCause.NOTHING_FOUND
    evidence = _catalog_evidence(funnel)
    if evidence is not None and evidence.kind is _EvidenceKind.FAILED:
        logger.warning(
            "shortage: all %d catalog lookups for %s's recordings failed",
            proposed, name,
        )
        return ShortageCause.NOT_SEARCHED
    if evidence is not None and evidence.kind is _EvidenceKind.MIXED_OUTAGE:
        logger.warning(
            "shortage: %d of %d catalog lookups for %s's recordings failed and the "
            "rest produced no playable track",
            evidence.failed, evidence.proposed, name,
        )
        return ShortageCause.PARTLY_SEARCHED
    usable = _usable_matches(funnel)
    if usable == 0:
        reasons = _dropped_match_reasons(funnel)
        if reasons:
            logger.warning(
                "shortage: none of %s's %d sampled recordings came back usable (%s)",
                name, proposed, ", ".join(reasons),
            )
            return ShortageCause.ALL_REMOVED
        logger.warning(
            "shortage: none of %s's %d sampled recordings could be verified as "
            "playable", name, proposed,
        )
        return ShortageCause.NOTHING_FOUND
    if funnel.get("post_seen_filter", 0) == 0:
        # This turn's SAMPLE emptied, not the artist's catalog; the branch
        # above is where the whole-discography claim is earned.
        logger.warning(
            "shortage: all %d verified tracks sampled for %s this turn were "
            "already heard", usable, name,
        )
        return ShortageCause.ALL_REMOVED
    if funnel.get("validation_dropped_all"):
        # The focus identity test: the catalogs answered with other artists'
        # music, which a more_by turn may never pass off as the requested one's.
        logger.warning(
            "shortage: delivery validation rejected every ranked track as not "
            "%s's own recording",
            name,
        )
        return ShortageCause.ALL_REMOVED
    logger.warning(
        "shortage: all %d verified tracks by %s were removed by the request's "
        "filters", usable, name,
    )
    return ShortageCause.ALL_REMOVED


def _zero_proposal_cause(funnel: dict[str, int]) -> ShortageCause:
    """Split the meanings of `proposed == 0`: the model suggested nothing, or
    cleaning dropped every suggestion — malformed-only means nothing searched."""
    dropped = [
        (funnel.get("proposer_blocklisted", 0), "already recommended"),
        (funnel.get("proposer_malformed", 0), "malformed"),
    ]
    named = [f"{count} {reason}" for count, reason in dropped if count]
    if named:
        logger.warning(
            "shortage: %d proposals produced and none survived cleaning (%s)",
            funnel.get("proposer_raw", 0), ", ".join(named),
        )
        if _proposer_output_unusable(funnel):
            return ShortageCause.NOT_SEARCHED
        return ShortageCause.ALL_REMOVED
    logger.warning("shortage: the proposer produced no track suggestions at all")
    return ShortageCause.NOTHING_FOUND


def pipeline_cause(constraints: ConstraintSet, funnel: dict[str, int]) -> ShortageCause:
    """Which stage emptied the pool, earliest failing stage first: technical
    causes before shortage ones, verifier drops before the seen filter."""
    proposed = funnel.get("proposed", 0)
    if resolution_outage(constraints):
        logger.warning(
            "shortage: MB lookups of the request's references failed (failed=%d); "
            "the request was never grounded", failed_lookup_count(constraints),
        )
        return ShortageCause.NOT_SEARCHED
    if funnel.get("proposer_failed"):
        logger.warning("shortage: the proposer failed; the request was never searched")
        return ShortageCause.NOT_SEARCHED
    evidence = _catalog_evidence(funnel)
    if evidence is not None and evidence.kind is _EvidenceKind.FAILED:
        logger.warning(
            "shortage: all %d catalog lookups failed; no suggested track could be "
            "checked", proposed,
        )
        return ShortageCause.NOT_SEARCHED
    if evidence is not None and evidence.kind is _EvidenceKind.MIXED_OUTAGE:
        logger.warning(
            "shortage: %d of %d catalog lookups failed and the rest produced no "
            "playable track", evidence.failed, evidence.proposed,
        )
        return ShortageCause.PARTLY_SEARCHED
    if proposed == 0:
        # The model answered but nothing left the proposer, so verification
        # never ran and no verification cause applies.
        return _zero_proposal_cause(funnel)
    usable = _usable_matches(funnel)
    if usable == 0:
        reasons = _dropped_match_reasons(funnel)
        if reasons:
            logger.warning(
                "shortage: none of the %d suggested tracks came back usable (%s)",
                proposed, ", ".join(reasons),
            )
            return ShortageCause.ALL_REMOVED
        logger.warning(
            "shortage: none of the %d suggested tracks could be verified as "
            "playable", proposed,
        )
        return ShortageCause.NOTHING_FOUND
    if funnel.get("post_seen_filter", 0) == 0:
        logger.warning(
            "shortage: all %d verified tracks had already been recommended or heard",
            usable,
        )
        return ShortageCause.ALL_REMOVED
    if funnel.get("validation_dropped_all"):
        # The gates passed these and the ranker ordered them, so a filter
        # diagnosis would name a stage that let them through.
        logger.warning(
            "shortage: the final delivery checks rejected every ranked track"
        )
        return ShortageCause.ALL_REMOVED
    logger.warning(
        "shortage: all %d verified tracks were removed by the request's filters",
        usable,
    )
    return ShortageCause.ALL_REMOVED


def reference_facts(constraints: ConstraintSet) -> list[str]:
    """One line per unresolved seed reference, from the typed references: the
    display strings cannot tell a failed song lookup from an unknown artist."""
    facts: list[str] = []
    for reference in _unresolved_references(constraints):
        if reference.lookup_failed:
            facts.append(
                f'The {reference.kind} reference "{reference.name}" was never looked '
                "up: the query failed with a technical error, so nothing is known "
                "about it either way."
            )
        else:
            facts.append(
                f'The {reference.kind} reference "{reference.name}" could not be '
                "found in our data."
            )
    return facts


def no_candidate_facts(constraints: ConstraintSet, funnel: dict[str, int]) -> list[str]:
    """ranked=0 facts: constraints, cause, unresolved references."""
    focus = constraints.gates.focus_artist
    if focus is not None:
        # more_by has no seed references; its cause is the whole story.
        return [str(focus_cause(focus, funnel))]
    return [
        *_constraint_facts(constraints),
        str(pipeline_cause(constraints, funnel)),
        *reference_facts(constraints),
    ]


def shortage_facts(constraints: ConstraintSet, funnel: dict[str, int]) -> list[str]:
    """Partial-shortage facts, focus-aware on the more_by branch."""
    ranked = funnel.get("ranked", 0)
    focus = constraints.gates.focus_artist
    if focus is not None:
        return [
            f"Only {ranked} track(s) by {focus.name} could be verified as "
            "playable and passed the filters."
        ]
    return [
        *_constraint_facts(constraints),
        f"Only {ranked} track(s) passed verification and the request's filters.",
    ]
