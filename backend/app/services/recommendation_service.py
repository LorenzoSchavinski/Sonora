from __future__ import annotations

import asyncio
import json
from collections import Counter

from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog import enrichment_cascade
from app.catalog.search.candidate import CandidateTrack
from app.catalog.search.deezer_search import search_deezer
from app.catalog.search.itunes_search import search_itunes
from app.catalog.search.spotify_search import search_spotify
from app.catalog.search.youtube_search import search_youtube
from app.config import get_settings
from app.llm import get_llm_provider
from app.llm.base import extract_json_object
from app.llm.prompts.query_prompt import build_query_prompt
from app.llm.prompts.recommendation_prompt import build_recommendation_prompt
from app.models.profile import RECENT_RECS_MAX, UserProfile
from app.services.dedup import dedup_and_merge
from app.services.ranker import rank_candidates


class QueryGenerationError(Exception):
    pass


_PER_PROVIDER_LIMIT = 10
_ENRICH_CAP = 80
_ENRICH_CONCURRENCY = 10
_LLM_TOP_K = 25
_DEFAULT_LIMIT = 5
_LIMIT_MIN = 1
_LIMIT_MAX = 10
_DEFAULT_SUMMARY = "Tracks selected from your profile."
_DEFAULT_REASON = "Selected from your profile."
_MAX_QUERIES = 8
_KNOWN_PROVIDERS = {"deezer", "itunes", "youtube", "spotify"}


def _enabled_providers() -> set[str]:
    raw = get_settings().CATALOG_PROVIDERS or ""
    return {p.strip().lower() for p in raw.split(",") if p.strip()} & _KNOWN_PROVIDERS


async def generate_recommendations(
    profile: UserProfile,
    message: str | None,
    limit: int,
    db: AsyncSession,
) -> dict:
    taste_features = _parse_taste_features(profile.taste_features)
    recent_recs = _parse_recent_recs(profile.recent_recs)
    final_limit = _clamp_limit(limit)
    profile_text = (profile.profile_text or profile.display_text or "").strip()

    llm = get_llm_provider()

    queries = await _generate_queries(llm, message, profile_text, taste_features, recent_recs)

    flat_candidates, source_counts = await _fan_out_searches(queries)

    deduped = dedup_and_merge(flat_candidates, profile.preferred_catalog)
    deduped, dropped = _filter_already_recommended(deduped, recent_recs)
    print(
        f"[recommend-filter] dropped {dropped} candidates already in recent_recs (kept {len(deduped)})",
        flush=True,
    )
    to_enrich = deduped[:_ENRICH_CAP]
    await _enrich_candidates(to_enrich)

    ranked = rank_candidates(to_enrich, taste_features)

    # Dev visibility: dump every ranked candidate with its score + enrichment
    # before the top-K slice, so ranking quality (and the long tail dropped
    # before the selector LLM) is inspectable from the uvicorn console.
    total_ranked = len(ranked)
    print(
        f"[recommend-rank] {total_ranked} candidates ranked, top {_LLM_TOP_K} sent to selector",
        flush=True,
    )
    for idx, c in enumerate(ranked, start=1):
        genres = getattr(c, "genres", None) or []
        tags = getattr(c, "tags", None) or []
        instruments = getattr(c, "instruments", None) or []
        genres_str = ",".join(genres) if genres else "-"
        tags_str = ",".join(tags) if tags else "-"
        instruments_str = ",".join(instruments) if instruments else "-"
        rank_score = getattr(c, "rank_score", 0.0) or 0.0
        print(
            f"[recommend-rank] {idx}/{total_ranked} | rank={rank_score:.3f} | "
            f"{c.source}:{c.source_id} | {c.artist} — {c.title} | "
            f"genres={genres_str} | tags={tags_str} | instruments={instruments_str}",
            flush=True,
        )

    top_ranked = ranked[:_LLM_TOP_K]

    llm_picks, summary = await _ask_llm(
        llm, profile_text, message, top_ranked, final_limit, taste_features
    )

    selected_ids = _select_final_ids(llm_picks, top_ranked, final_limit)
    reasons = {pick["id"]: pick.get("reason") or _DEFAULT_REASON for pick in llm_picks}
    by_id = {c.id: c for c in top_ranked}

    items = [
        _candidate_to_item(by_id[cid], reasons.get(cid, _DEFAULT_REASON))
        for cid in selected_ids
        if cid in by_id
    ]

    # Prepend newest, dedup keeping first occurrence, cap to most-recent N.
    updated = [f"{item['artist']} — {item['title']}" for item in items] + recent_recs
    seen: set[str] = set()
    merged: list[str] = []
    for entry in updated:
        if entry in seen:
            continue
        seen.add(entry)
        merged.append(entry)
    profile.recent_recs = json.dumps(merged[:RECENT_RECS_MAX])
    await db.commit()

    return {
        "items": items,
        "summary": summary or _DEFAULT_SUMMARY,
        "source_counts": source_counts,
    }


async def _generate_queries(
    llm,
    message: str | None,
    profile_text: str,
    taste_features: dict,
    recent_recs: list[str],
) -> list[str]:
    """LLM-driven artist query generation. Raises QueryGenerationError on failure."""
    messages = build_query_prompt(message, profile_text, taste_features, recent_recs)
    # Two transport paths against the same LLM: structured JSON mode first,
    # then plain text + manual JSON extraction. Both failing means the
    # provider is unreachable or broken.
    try:
        data = await llm.generate_json(messages, temperature=0.4)
    except Exception as primary_exc:
        try:
            response = await llm.generate(messages, temperature=0.4)
            data = json.loads(extract_json_object(response.content))
        except Exception as fallback_exc:
            raise QueryGenerationError(str(fallback_exc) or str(primary_exc)) from fallback_exc

    if not isinstance(data, dict):
        raise QueryGenerationError("LLM returned no usable search queries")
    raw = data.get("search_queries")
    if not isinstance(raw, list):
        raise QueryGenerationError("LLM returned no usable search queries")
    queries: list[str] = []
    seen: set[str] = set()
    for q in raw:
        if not isinstance(q, str):
            continue
        clean = q.strip()
        key = clean.lower()
        if not clean or key in seen:
            continue
        seen.add(key)
        queries.append(clean)
        if len(queries) >= _MAX_QUERIES:
            break
    if not queries:
        raise QueryGenerationError("LLM returned no usable search queries")
    return queries


def _parse_taste_features(raw: str | None) -> dict:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _parse_recent_recs(raw: str | None) -> list[str]:
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(parsed, list):
        return []
    return [entry for entry in parsed if isinstance(entry, str)]


def _filter_already_recommended(
    candidates: list[CandidateTrack],
    recent_recs: list[str],
) -> tuple[list[CandidateTrack], int]:
    """Drop candidates whose Artist - Title already appears in recent_recs.
    Returns (filtered_candidates, dropped_count)."""
    if not candidates or not recent_recs:
        return candidates, 0

    def _norm(s: str) -> str:
        s = s.lower().strip()
        s = "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in s)
        return " ".join(s.split())

    seen = {_norm(entry) for entry in recent_recs}
    kept: list[CandidateTrack] = []
    dropped = 0
    for cand in candidates:
        artist = (cand.artist or "").strip()
        title = (cand.title or "").strip()
        if not artist or not title:
            kept.append(cand)
            continue
        if _norm(f"{artist} — {title}") in seen:
            dropped += 1
            continue
        kept.append(cand)
    return kept, dropped


def _clamp_limit(limit: int | None) -> int:
    if limit is None:
        return _DEFAULT_LIMIT
    try:
        value = int(limit)
    except (TypeError, ValueError):
        return _DEFAULT_LIMIT
    if value < _LIMIT_MIN or value > _LIMIT_MAX:
        return _DEFAULT_LIMIT
    return value


_PROVIDER_SEARCHERS = {
    "deezer": search_deezer,
    "itunes": search_itunes,
    "youtube": search_youtube,
    "spotify": search_spotify,
}


async def _fan_out_searches(
    queries: list[str],
) -> tuple[list[CandidateTrack], dict[str, int]]:
    enabled = _enabled_providers()
    if not enabled:
        raise RuntimeError("No catalog providers enabled (CATALOG_PROVIDERS is empty)")
    searchers = [_PROVIDER_SEARCHERS[name] for name in _PROVIDER_SEARCHERS if name in enabled]

    async def _one_query(query: str) -> list[list[CandidateTrack]]:
        return await asyncio.gather(
            *[fn(query, _PER_PROVIDER_LIMIT) for fn in searchers]
        )

    per_query = await asyncio.gather(*[_one_query(q) for q in queries])

    flat: list[CandidateTrack] = []
    counts: Counter[str] = Counter()
    for provider_results in per_query:
        for tracks in provider_results:
            for track in tracks:
                flat.append(track)
                counts[track.source] += 1
    return flat, dict(counts)


async def _enrich_candidates(candidates: list[CandidateTrack]) -> None:
    if not candidates:
        return
    sem = asyncio.Semaphore(_ENRICH_CONCURRENCY)

    async def _one(cand: CandidateTrack) -> None:
        async with sem:
            try:
                enriched, _stats = await enrichment_cascade.enrich_track(
                    {
                        "title": cand.title,
                        "artist": cand.artist,
                        "deezer_album_id": cand.deezer_album_id,
                    }
                )
            except Exception as exc:
                print(
                    f"[recommend-enrich] failed for {cand.artist} — {cand.title}: "
                    f"{type(exc).__name__}: {exc}",
                    flush=True,
                )
                return
            cand.genres = list(enriched.get("genres") or [])
            cand.tags = list(enriched.get("tags") or [])
            cand.instruments = list(enriched.get("instruments") or [])
            cand.bpm = enriched.get("bpm") or cand.bpm
            country = enriched.get("country")
            if not country and enriched.get("isrc"):
                isrc = enriched["isrc"]
                if isinstance(isrc, str) and len(isrc) >= 2:
                    country = isrc[:2].upper()
            cand.country = country or cand.country
        # post-cascade itunes fallback: cascade decides "enough signal" from
        # genres + tags, so merging the iTunes broad label earlier would
        # short-circuit deeper sources. Only fold it in once enrichment is done.
        if not cand.genres and (cand.itunes_broad_genre or cand.itunes_genres):
            cand.genres = _merge_itunes_genres(cand)

    await asyncio.gather(*[_one(c) for c in candidates])


def _merge_itunes_genres(cand: CandidateTrack) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    if cand.itunes_broad_genre:
        key = cand.itunes_broad_genre.strip().lower()
        if key:
            out.append(cand.itunes_broad_genre.strip())
            seen.add(key)
    for g in cand.itunes_genres or []:
        if not isinstance(g, str):
            continue
        clean = g.strip()
        key = clean.lower()
        if not clean or key in seen:
            continue
        out.append(clean)
        seen.add(key)
    return out


async def _ask_llm(
    llm,
    profile_text: str,
    message: str | None,
    top_ranked: list[CandidateTrack],
    limit: int,
    taste_features: dict,
) -> tuple[list[dict], str]:
    candidates_text = _format_candidates_text(top_ranked)
    messages = build_recommendation_prompt(
        profile_text=profile_text,
        user_message=message or "",
        candidates_text=candidates_text,
        requested_count=limit,
        taste_features=taste_features,
    )

    try:
        data = await llm.generate_json(messages, temperature=0.4)
    except Exception:
        try:
            response = await llm.generate(messages, temperature=0.4)
            data = json.loads(extract_json_object(response.content))
        except Exception:
            return [], ""

    if not isinstance(data, dict):
        return [], ""

    valid_ids = {c.id for c in top_ranked}
    items: list[dict] = []
    seen: set[str] = set()
    recs_raw = data.get("recommendations")
    if isinstance(recs_raw, list):
        for rec in recs_raw:
            if not isinstance(rec, dict):
                continue
            source = rec.get("source")
            source_id = rec.get("source_id")
            if not source or source_id is None:
                continue
            # LLM emits source + source_id separately; CandidateTrack.id is
            # "{source}:{source_id}", so we recompose to match.
            cid = f"{source}:{source_id}"
            if cid not in valid_ids or cid in seen:
                continue
            seen.add(cid)
            items.append({"id": cid, "reason": rec.get("explanation")})

    summary = data.get("text", "")
    return items, str(summary or "")


def _format_candidates_text(candidates: list[CandidateTrack]) -> str:
    """Render the candidate list as the per-line bracket format the prompt expects."""
    lines: list[str] = []
    for c in candidates:
        parts = [f"[{c.source}:{c.source_id}] {c.artist} - {c.title}"]
        if c.genres:
            parts.append(f"[genres:{','.join(c.genres[:3])}]")
        if c.tags:
            parts.append(f"[tags:{','.join(c.tags[:3])}]")
        if c.instruments:
            parts.append(f"[instruments:{','.join(c.instruments[:3])}]")
        lines.append(" ".join(parts))
    return "\n".join(lines)


def _select_final_ids(
    llm_picks: list[dict],
    top_ranked: list[CandidateTrack],
    limit: int,
) -> list[str]:
    valid_ids = {c.id for c in top_ranked}
    selected: list[str] = []
    seen: set[str] = set()
    for pick in llm_picks:
        cid = pick["id"]
        if cid in valid_ids and cid not in seen:
            selected.append(cid)
            seen.add(cid)
            if len(selected) >= limit:
                return selected
    for cand in top_ranked:
        if cand.id in seen:
            continue
        selected.append(cand.id)
        seen.add(cand.id)
        if len(selected) >= limit:
            break
    return selected


def _candidate_to_item(cand: CandidateTrack, reason: str) -> dict:
    return {
        "id": cand.id,
        "title": cand.title,
        "artist": cand.artist,
        "album": cand.album,
        "cover_url": cand.cover_url,
        "preview_url": cand.preview_url,
        "external_url": cand.external_url,
        "source": cand.source,
        "alt_sources": list(cand.alt_sources),
        "genres": list(cand.genres),
        "styles": list(cand.styles),
        "tags": list(cand.tags),
        "instruments": list(cand.instruments),
        "country": cand.country,
        "bpm": cand.bpm,
        "reason": reason,
    }
