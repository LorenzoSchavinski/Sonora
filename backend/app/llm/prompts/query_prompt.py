from app.llm.base import LLMMessage


QUERY_SYSTEM_PROMPT = """You generate concrete artist names for catalog search.
Output 5-8 STRINGS in "search_queries". Respond ONLY with valid JSON. No markdown fences.

Inputs you receive: user message (may be empty), profile signature, taste features.

RULES:
- Ground queries in the user's profile and (when present) the user's message.
- If no user message is given, propose 5-8 artists that fit the profile well.
- Only genre seeds (no artists) -> output canonical artists OF that genre.
- Hard constraint: do not emit any artist whose primary genre appears in <taste_features> avoid list. Absolute exclusion, not a preference.
- Hard constraint: do not emit any artist that appears in the recent_recommendations block. Absolute exclusion.
- Match the user's intent: if a specific genre is requested, queries MUST be artists OF THAT genre.
- If the user did not request a specific genre, spread the artist suggestions across at least 3 distinct genres from <taste_features> genres.
- Query text is for catalog search. Use names as they appear in catalogs, regardless of the user's message language.

Examples:
{"search_queries":["Caetano Veloso","Gilberto Gil","Maria Bethânia","Chico Buarque","Elis Regina"]}
{"search_queries":["Bill Evans","Keith Jarrett","Brad Mehldau","Chick Corea","Herbie Hancock"]}
{"search_queries":["Tame Impala","Mac DeMarco","The Strokes","Yo La Tengo","Phoenix","Beach House"]}"""


def build_query_prompt(
    user_message: str | None,
    profile_text: str,
    taste_features: dict,
    recent_recs: list[str] | None = None,
) -> list[LLMMessage]:
    """Query-gen messages. Surfaces taste context for LLM-driven artist expansion."""
    parts: list[str] = []

    brief = (taste_features or {}).get("recommendation_brief")
    summary = brief.strip() if isinstance(brief, str) and brief.strip() else (profile_text or "").strip()
    if summary:
        parts.append(f"<profile_summary>\n{summary}\n</profile_summary>")

    if taste_features:
        tf_lines: list[str] = []
        if taste_features.get("genres"):
            tf_lines.append(f"  genres: {', '.join(taste_features['genres'])}")
        if taste_features.get("styles"):
            tf_lines.append(f"  styles: {', '.join(taste_features['styles'])}")
        if taste_features.get("instruments"):
            tf_lines.append(f"  instruments: {', '.join(taste_features['instruments'])}")
        if taste_features.get("languages"):
            tf_lines.append(f"  languages: {', '.join(taste_features['languages'][:3])}")
        if taste_features.get("artists_core"):
            tf_lines.append(f"  core artists: {', '.join(taste_features['artists_core'])}")
        if taste_features.get("avoid"):
            tf_lines.append(f"  avoid: {', '.join(taste_features['avoid'])}")
        if tf_lines:
            parts.append("<taste_features>\n" + "\n".join(tf_lines) + "\n</taste_features>")

    if recent_recs:
        rec_lines = "\n".join(f"  - {entry}" for entry in recent_recs)
        parts.append(
            "<recent_recommendations>\n"
            "  DO NOT repeat these artists or tracks; propose different ones:\n"
            f"{rec_lines}\n"
            "</recent_recommendations>"
        )

    msg = (user_message or "").strip()
    if msg:
        parts.append(f"<user_request>\n{msg}\n</user_request>")

    parts.append(
        "Output (required format):\n"
        "{\"search_queries\": [\"ArtistName1\", \"ArtistName2\", ...]}\n"
        "Count: exactly 5 to 8 strings."
    )

    return [
        LLMMessage(role="system", content=QUERY_SYSTEM_PROMPT),
        LLMMessage(role="user", content="\n\n".join(parts)),
    ]
