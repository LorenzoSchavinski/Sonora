from __future__ import annotations


def build_raw_llm_prompt(message: str, profile_text: str, count: int) -> str:
    """The naive-baseline prompt: the listener's own words, their stored profile
    and the output contract, with none of the pipeline's grounding or restrictions."""
    return "\n".join([
        "Recommend music tracks to this listener, answering their message.",
        "",
        "OUTPUT CONTRACT",
        'Your entire response must be exactly one JSON object with a single key "tracks" holding an array.',
        "Do not emit any text before or after that JSON object.",
        f"Return exactly {count} objects in the array.",
        'Each array object must have exactly these two keys: "artist" and "title".',
        "Both values must be non empty strings. Never add any other key, explanation, or markdown.",
        "",
        f"<listener_profile>\n{profile_text.strip() or 'none'}\n</listener_profile>",
        "",
        f"<user_message>\n{message}\n</user_message>",
        "",
        "Return the JSON object now.",
        '{"tracks":[{"artist":"Artist Name","title":"Track Title"}]}',
    ])
