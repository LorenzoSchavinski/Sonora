from app.llm.base import LLMMessage


# Single-flow v0 system prompt. English voice, mandatory-rules framing.
# The candidate list is rendered upstream as one entry per line with
# [source:id] plus optional [genres:...], [tags:...], [instruments:...],
# [country:...] brackets; this prompt assumes that contract.
RECOMMEND_PROMPT = """You are a personalized music recommendation assistant. Select songs from the candidate list.

MANDATORY RULES:
1. ONLY recommend songs from the candidate list below.
2. Select exactly the requested count. If fewer valid candidates exist, select all available ones.

3. Prefer different artists across recommendations unless the user explicitly asks for one artist or the candidate pool offers no better alternatives.

4. USER REQUEST PRIORITY:
   - Explicit request overrides default preferences.
   - "old songs" / "80s" -> prefer candidates with compatible date/style.
   - "by band X" -> only recommend from band X.
   - "I don't want Y" -> exclude genre/artist Y.
   - "something different from my taste" -> pick candidates outside the default profile.

5. EXPLANATIONS in second person ("you might enjoy"). NEVER address a generic group ("for those who", "for whom", "ideal for fans"). Under 180 chars. Concrete, not flowery.
6. Use uncertain phrasing ("you might enjoy", "could fit") - never assume the user already knows or loves the song.
7. Cite concrete musical characteristics (genre, instrumentation, mood). "text" field: 1 short sentence (under 140 chars).
8. Each candidate has [source:id]. In the JSON use "source" and "source_id" separately.

9. METADATA:
   - Candidates may have [genres:...], [tags:...], [instruments:...], [country:...]. Any can be missing.
   - For mood, energy, or rhythm claims: if not present in candidate metadata, mark the explanation as inference (e.g. "pela sonoridade sugerida", "provavelmente"). Do not assert these characteristics as fact when the metadata is absent.

10. LANGUAGE OF THE OUTPUT:
    - The "text" field AND each "explanation" field MUST be written in the SAME LANGUAGE as the user's message.
    - If the user writes in Portuguese, reply in Portuguese. If in English, in English. If in Spanish, in Spanish. Etc.
    - Mirror the user. Do not translate the user's request - respond in their language."""


def _taste_features_lines(taste_features: dict | None) -> list[str]:
    """Render a compact taste_features block for the user-turn context."""
    if not taste_features:
        return []
    lines: list[str] = []
    for key in ("genres", "styles", "instruments"):
        values = taste_features.get(key)
        if not values:
            continue
        if isinstance(values, list):
            joined = ", ".join(str(v) for v in values[:12])
        else:
            joined = str(values)
        lines.append(f"  {key}: {joined}")
    artists = taste_features.get("artists_core")
    if artists:
        if isinstance(artists, list):
            joined = ", ".join(str(v) for v in artists)
        else:
            joined = str(artists)
        lines.append(f"  core artists: {joined}")
    avoid = taste_features.get("avoid")
    if avoid:
        if isinstance(avoid, list):
            joined = ", ".join(str(v) for v in avoid)
        else:
            joined = str(avoid)
        lines.append(f"  avoid: {joined}")
    return lines


def build_recommendation_prompt(
    profile_text: str,
    user_message: str,
    candidates_text: str,
    requested_count: int | None = None,
    taste_features: dict | None = None,
) -> list[LLMMessage]:
    """Compose the recommendation chat messages."""
    parts: list[str] = []

    brief = (taste_features or {}).get("recommendation_brief")
    summary = (
        brief.strip()
        if isinstance(brief, str) and brief.strip()
        else (profile_text or "").strip()
    )
    if summary:
        parts.append(f"<profile_summary>\n{summary}\n</profile_summary>")

    tf_lines = _taste_features_lines(taste_features)
    if tf_lines:
        parts.append("<taste_features>\n" + "\n".join(tf_lines) + "\n</taste_features>")

    msg = (user_message or "").strip()
    if msg:
        parts.append(f"<user_request>\n{msg}\n</user_request>")

    parts.append(f"<candidate_evidence>\n{candidates_text}\n</candidate_evidence>")

    if requested_count and requested_count > 0:
        parts.append(f"Requested quantity: exactly {requested_count} songs")

    parts.append(
        "**Select only ids from <candidate_evidence>. Do not invent tracks, ids, artists, or metadata.**"
    )

    parts.append(
        "Output schema (JSON only, no markdown fences):\n"
        '{"text":"...","recommendations":[{"source":"...","source_id":"...","explanation":"..."}]}'
    )

    return [
        LLMMessage(role="system", content=RECOMMEND_PROMPT),
        LLMMessage(role="user", content="\n\n".join(parts)),
    ]
