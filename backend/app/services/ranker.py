from app.catalog.search.candidate import CandidateTrack


def _norm_set(values) -> set[str]:
    if not values:
        return set()
    return {str(v).strip().lower() for v in values if str(v).strip()}


def rank_candidates(
    candidates: list[CandidateTrack],
    taste_features: dict,
) -> list[CandidateTrack]:
    profile_genres = _norm_set(taste_features.get("genres"))
    profile_styles = _norm_set(taste_features.get("styles"))
    profile_tags = _norm_set(taste_features.get("tags"))
    profile_instruments = _norm_set(taste_features.get("instruments"))
    profile_avoid = _norm_set(taste_features.get("avoid"))
    profile_style_tags = profile_styles | profile_tags

    for c in candidates:
        cand_genres = _norm_set(c.genres)
        cand_styles = _norm_set(c.styles)
        cand_tags = _norm_set(c.tags)
        cand_instruments = _norm_set(c.instruments)
        cand_style_tags = cand_styles | cand_tags

        score = 0.0
        score += 3.0 * len(cand_genres & profile_genres)
        score += 1.5 * len(cand_style_tags & profile_style_tags)
        if cand_instruments:
            score += 1.0 * len(cand_instruments & profile_instruments)
        score -= 1.0 * len(cand_genres & profile_avoid)

        richness = sum(1 for lst in (c.genres, c.styles, c.tags, c.instruments) if lst)
        score += min(0.1 * richness, 0.4)

        c.rank_score = score

    return sorted(candidates, key=lambda c: c.rank_score, reverse=True)
