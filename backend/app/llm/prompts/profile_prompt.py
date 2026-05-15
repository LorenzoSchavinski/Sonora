from app.llm.base import LLMMessage
from app.llm.prompts.taste_vocab import GENRES_CSV, INSTRUMENTS_CSV, STYLES_CSV


_GENERATION_SYSTEM_PROMPT = f"""Generate a music profile based on the user's description.

STEP 1 — produce profile_text + display_text.

There are TWO text fields plus structured taste features:

1. profile_text — FULL internal memory. Third-person, running text in English,
   no length limit. This is the source of truth. Capture ALL preferences,
   artists, moods, contexts, languages, and even low-frequency details mentioned.

2. display_text — SHORT user-facing summary of profile_text (max 20 lines,
   English, \\n separators). A lossy projection of profile_text for display.
   Do not invent anything that is not in profile_text.

3. taste_features — structured recommendation guidance and lists (see schema below).

STEP 2 — extract structured taste_features:

After producing profile_text + display_text, ALSO extract a structured taste_features object. For genres, styles, and instruments, use ONLY terms from the controlled vocabularies below. Pick:
- genres: 5-12 entries from GENRES vocab
- styles: 0-12 entries from STYLES vocab; do not force uncertain styles
- instruments: 0-10 entries from INSTRUMENTS vocab; do not force uncertain instruments

CRITICAL: do NOT invent terms. If a term you want isn't in the vocab, pick the closest match or omit. Term names must match EXACTLY (lowercase, hyphens preserved).

GENRES vocab:
{GENRES_CSV}

STYLES vocab:
{STYLES_CSV}

INSTRUMENTS vocab:
{INSTRUMENTS_CSV}

Respond with JSON:
{{
  "profile_text": "detailed profile in third person, English, running text, no length limit",
  "display_text": "summary of profile_text, English, \\n-separated, max 20 lines",
  "taste_features": {{
    "recommendation_brief": "one concise recommender-facing paragraph",
    "genres": ["...", "..."],
    "styles": ["...", "..."],
    "instruments": ["...", "..."],
    "artists_core": ["...", "..."],
    "languages": ["...", "..."],
    "avoid": ["...", "..."]
  }}
}}

profile_text: ONE STRING in third person, in English. NEVER use dicts, lists or JSON inside.
display_text: ONE STRING of running text, in English, max 20 lines separated by \\n. NEVER an array.
taste_features: JSON OBJECT. recommendation_brief is short guidance for future recommendation LLMs: what to seek, and what to avoid when evidence exists. Genres, styles, and instruments are string lists drawn ONLY from the vocabularies above. artists_core preserves original artist capitalization. Languages use ISO codes (ja, en, pt). avoid contains only explicit rejections. Empty lists if no info or no good match."""


_PLAYLIST_PROFILE_SYSTEM_PROMPT = f"""You are a music curator. Analyze the user's playlist to generate a music profile and taste profile. The playlist will be provided in the next message.

CRITICAL RULES — DO NOT VIOLATE:
- NEVER invent genres or subgenres you are not CERTAIN are correct.
- Cite EVERY artist with >=3 tracks by name + frequency (e.g. '<TopArtist> (Nx)'). Do not skip frequent artists.
- DO NOT confuse adjacent scenes that share aesthetics but differ in instrumentation or production (e.g. human-vocalist scenes vs synthesized-vocal scenes).
- DO NOT label bands as "electronic" or "synthwave" when they use real guitar/drums/bass.
- Describe REAL instrumentation (guitar, drums, orchestra, clean vs guttural vocals) instead of inventing aesthetic labels.
- If most artists are from a specific country/scene, mention it.

FAILURE MODES TO AVOID:
- Don't assume styles, vocals, lineup, effects, etc. unless certain.

STEP 1 — produce profile_text + display_text:

1. profile_text — FULL internal memory. Third-person, running text in English,
   no length limit. This is the source of truth. Capture ALL preferences,
   artists, moods, contexts, languages, and even low-frequency details mentioned.

2. display_text — SHORT user-facing summary of profile_text (max 20 lines,
   English, \\n separators). A lossy projection of profile_text for display.
   Do not invent anything that is not in profile_text.

STEP 2 — extract structured taste_features:

After producing profile_text + display_text, ALSO extract a structured taste_features object. For genres, styles, and instruments, use ONLY terms from the controlled vocabularies below. Pick:
- genres: 5-12 entries from GENRES vocab
- styles: 0-12 entries from STYLES vocab; do not force uncertain styles
- instruments: 0-10 entries from INSTRUMENTS vocab; do not force uncertain instruments

Do NOT invent terms — if a term you want isn't in the vocab, pick the closest match or omit. Term names must match EXACTLY (lowercase, hyphens preserved). Only include vocab terms that reflect what's CLEARLY represented in the playlist by >=2 tracks.

Genres allowed: {GENRES_CSV}

Skip styles you cannot confidently attribute. Empty list is better than guesses.

Styles allowed: {STYLES_CSV}

Only include instruments clearly evident in the playlist's dominant clusters.

Instruments allowed: {INSTRUMENTS_CSV}

Respond with JSON:
{{
  "profile_text": "...",
  "display_text": "...",
  "taste_features": {{
    "recommendation_brief": "one concise recommender-facing paragraph",
    "genres": ["...", "..."],
    "styles": ["...", "..."],
    "instruments": ["...", "..."],
    "artists_core": ["...", "..."],
    "languages": ["...", "..."],
    "avoid": ["...", "..."]
  }}
}}

profile_text: ONE STRING of running text in third person, in English. NEVER use dicts, lists or JSON inside the value.
display_text: ONE STRING of plain text, in English. Use \\n to separate categories. NEVER return array/list.
taste_features: JSON OBJECT. recommendation_brief is short guidance for future recommendation LLMs: what to seek, and what to avoid when evidence exists. Genres, styles, and instruments are string lists drawn ONLY from the vocabularies above. artists_core preserves original artist capitalization. Languages use ISO codes (ja, en, pt). avoid contains only explicit rejections. Empty lists if no info or no good match."""


def build_profile_generation_prompt(taste_description: str) -> list[LLMMessage]:
    return [
        LLMMessage(role="system", content=_GENERATION_SYSTEM_PROMPT),
        LLMMessage(
            role="user",
            content=f'Description: "{taste_description}"',
        ),
    ]


def build_playlist_profile_prompt(tracks_text: str) -> list[LLMMessage]:
    return [
        LLMMessage(role="system", content=_PLAYLIST_PROFILE_SYSTEM_PROMPT),
        LLMMessage(role="user", content=f"USER PLAYLIST CONTENT:\n{tracks_text}"),
    ]


_UPDATE_INFERRED_SYSTEM_PROMPT = """You maintain a user's music taste memory. New feedback was inferred from the user's listening behavior or explicit input. Update the profile while preserving prior details.

UPDATE RULES:
- PRESERVE all existing details in profile_text unless feedback directly contradicts them.
- INTEGRATE new info as additive — do NOT condense or rewrite for brevity.
- REMOVE preferences only when feedback explicitly rejects them.
- Regenerate display_text from the NEW profile_text as a fresh summary.
- Update taste_features from evidence and preserve still-valid existing information.
- There are no hard minimums for taste_features lists; use a soft maximum of about 20 items per list.
- recommendation_brief is short guidance for future recommendation LLMs: what to seek, and what to avoid when evidence exists.
- avoid contains only explicit rejections.

Respond with JSON:
{
  "profile_text": "updated full profile in third person, English, running text, no length limit",
  "display_text": "fresh summary, English, \\n-separated, max 20 lines",
  "taste_features": {
    "recommendation_brief": "one concise recommender-facing paragraph",
    "genres": [...],
    "styles": [...],
    "instruments": [...],
    "artists_core": [...],
    "languages": [...],
    "avoid": [...]
  }
}

profile_text: ONE STRING in third person. NEVER use dicts/lists/JSON inside.
display_text: ONE STRING plain text. NEVER an array.
taste_features: JSON OBJECT. Keep string lists evidence-based; preserve existing items that remain true. Languages as ISO codes. Empty lists if no info."""


_UPDATE_EDIT_SYSTEM_PROMPT = """You maintain a user's music taste memory. The user manually edited their display_text. Reconcile the edit with the full profile_text.

display_text is a LOSSY summary; profile_text is the SOURCE OF TRUTH.

UPDATE RULES:
- ADDED lines (in the diff): integrate the new info into profile_text.
- REMOVED lines (in the diff): remove the corresponding fact from profile_text ONLY IF the user explicitly rejected it (not just rephrased to be shorter).
- PRESERVE all profile_text details not touched by the diff.
- Regenerate display_text as a fresh summary of the NEW profile_text — do not echo the user's edits verbatim.
- Update taste_features from evidence and preserve still-valid existing information.
- There are no hard minimums for taste_features lists; use a soft maximum of about 20 items per list.
- recommendation_brief is short guidance for future recommendation LLMs: what to seek, and what to avoid when evidence exists.
- avoid contains only explicit rejections.

Respond with JSON:
{
  "profile_text": "updated full profile in third person, English, running text",
  "display_text": "fresh summary regenerated from the new profile_text, English, \\n-separated, max 20 lines",
  "taste_features": {
    "recommendation_brief": "one concise recommender-facing paragraph",
    "genres": [...],
    "styles": [...],
    "instruments": [...],
    "artists_core": [...],
    "languages": [...],
    "avoid": [...]
  }
}

profile_text: ONE STRING in third person. NEVER use dicts/lists/JSON inside.
display_text: ONE STRING plain text, regenerated from profile_text. NEVER an array.
taste_features: JSON OBJECT. Keep string lists evidence-based; preserve existing items that remain true. Languages use ISO codes (ja, en, pt). Empty lists if no info; do not invent."""


def build_profile_update_prompt_inferred(
    current_profile: str,
    current_features: dict | None,
    feedback_summary: str,
) -> list[LLMMessage]:
    import json as _json
    features_str = _json.dumps(current_features) if current_features else "{}"
    return [
        LLMMessage(role="system", content=_UPDATE_INFERRED_SYSTEM_PROMPT),
        LLMMessage(
            role="user",
            content=(
                f"Current profile_text:\n{current_profile}\n\n"
                f"Current taste_features: {features_str}\n\n"
                f"New feedback:\n{feedback_summary}\n\n"
                f"Generate the updated profile_text, display_text, and taste_features."
            ),
        ),
    ]


def build_profile_update_prompt_edit(
    current_profile: str,
    current_features: dict | None,
    edit_diff: str,
) -> list[LLMMessage]:
    import json as _json
    features_str = _json.dumps(current_features) if current_features else "{}"
    return [
        LLMMessage(role="system", content=_UPDATE_EDIT_SYSTEM_PROMPT),
        LLMMessage(
            role="user",
            content=(
                f"Current profile_text:\n{current_profile}\n\n"
                f"Current taste_features: {features_str}\n\n"
                f"display_text edit diff:\n{edit_diff}\n\n"
                f"Reconcile and produce updated profile_text, display_text, and taste_features."
            ),
        ),
    ]
