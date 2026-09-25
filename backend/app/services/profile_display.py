"""The profile summary in the language the user reads: display_text is the
English canonical, display_text_pt its line-by-line translation."""
import logging
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace

from app.models.profile import UserProfile
from app.services.profile_diff import ProfileDiff
from app.services.translation import translate_lines

logger = logging.getLogger(__name__)


def display_lines(text: str | None) -> list[str]:
    """The summary's lines: stripped, blank-free, deduplicated, in stored order."""
    return list(dict.fromkeys(line.strip() for line in (text or "").splitlines() if line.strip()))


# A play count the playlist analysis leaked into the summary, e.g. "(12x)".
_PLAY_COUNT = re.compile(r"\s*\(\s*\d+\s*x\s*\)", re.IGNORECASE)
# A "Reference points:"-style heading of at most three words.
_LABEL = re.compile(r"^\s*(?:\S+\s+){0,2}\S+\s*:")
_WORD = re.compile(r"\w+")
# A wrapped span: **bold**, __bold__, *italic*. An asterisk inside a word
# (an artist name like "M*A*S*H") opens nothing.
_EMPHASIS = re.compile(r"(\*\*|__|(?<![\w*])\*(?![\s*]))(.+?)\1(?![\w*])")


def strip_emphasis(text: str) -> str:
    """The text with markdown emphasis unwrapped: the summary card shows plain text."""
    return _EMPHASIS.sub(r"\2", text)


def drop_artist_list_lines(lines: list[str], artists_core: list[str]) -> list[str]:
    """LLM-written summary lines with play counts stripped and artist-list lines
    dropped: the summary describes sound, it never enumerates the core artists."""
    names = sorted(
        (name.casefold() for name in map(str.strip, artists_core) if name),
        key=len,
        reverse=True,
    )
    kept = []
    for line in lines:
        line = _PLAY_COUNT.sub("", line)
        if _is_artist_list(line, names):
            logger.info("Dropped artist-list display line: %r", line)
            continue
        kept.append(line)
    return kept


def _is_artist_list(line: str, names: list[str]) -> bool:
    """Core-artist names make up half or more of the line's words: a list, not a description."""
    rest = _LABEL.sub(" ", line.casefold())
    total_words = len(_WORD.findall(rest))
    name_words = 0
    for name in names:
        rest, count = re.subn(rf"(?<!\w){re.escape(name)}(?!\w)", " ", rest)
        name_words += count * len(_WORD.findall(name))
    return name_words > 0 and name_words * 2 >= total_words


def _translated(profile: UserProfile) -> bool:
    return profile.language == "pt-BR" and bool(profile.display_text_pt)


def shown_display_text(profile: UserProfile) -> str:
    """What the user reads: the translation when the profile holds one."""
    return profile.display_text_pt if _translated(profile) else profile.display_text


async def _translation(display_text: str, language: str) -> str | None:
    lines = display_lines(display_text)
    if language != "pt-BR" or not lines:
        return None
    translated = await translate_lines(lines, language)
    return None if translated is None else "\n".join(translated)


async def translation_values(
    profile: UserProfile, values: Mapping[str, object]
) -> dict[str, object]:
    """The display_text_pt write a profile update implies: a display_text write
    clears and refills it, a switch to pt-BR fills it when empty."""
    if "display_text_pt" in values:
        return {}
    language = values.get("language", profile.language)
    if "display_text" in values:
        return {"display_text_pt": await _translation(values["display_text"], language)}
    if "language" in values and language == "pt-BR" and profile.display_text_pt is None:
        return {"display_text_pt": await _translation(profile.display_text, language)}
    return {}


async def shown_diffs(
    profile: UserProfile | None, diffs: Sequence[ProfileDiff]
) -> list[ProfileDiff]:
    """The diffs as the user reads them: lines the profile holds map onto their
    translation, new lines are translated; feature moves stay English. Every new
    line across the diffs goes in one translation call."""
    if profile is None or not _translated(profile):
        return list(diffs)
    shown = dict(zip(display_lines(profile.display_text), display_lines(profile.display_text_pt)))
    new = list(
        dict.fromkeys(line for diff in diffs for line in diff.added if line not in shown)
    )
    shown |= dict(zip(new, await translate_lines(new, "pt-BR") or new))
    return [
        replace(
            diff,
            added=tuple(shown[line] for line in diff.added),
            removed=tuple(shown.get(line, line) for line in diff.removed),
        )
        for diff in diffs
    ]


async def shown_diff(profile: UserProfile | None, diff: ProfileDiff) -> ProfileDiff:
    return (await shown_diffs(profile, [diff]))[0]


def shown_lines(
    profile: UserProfile, english: str, diff: ProfileDiff, shown: ProfileDiff
) -> dict[str, str]:
    """English summary lines mapped to how the user reads them, through the translations
    the profile and the diff's shown form already hold; a line neither holds stays English."""
    translations = dict(
        zip(display_lines(profile.display_text), display_lines(shown_display_text(profile)))
    ) | dict(zip(diff.added, shown.added))
    return {line: translations.get(line, line) for line in display_lines(english)}


async def english_edit(
    profile: UserProfile, edited: list[str], known: Iterable[tuple[str, str]] = ()
) -> tuple[list[str], dict[str, str]]:
    """The user's edited lines as English, with the column values storing them: lines the
    profile or the known (English, shown) pairs hold map back, only the rest are translated."""
    if not _translated(profile):
        return edited, {"display_text": "\n".join(edited)}
    pairs = [
        *zip(display_lines(profile.display_text), display_lines(profile.display_text_pt)),
        *known,
    ]
    english = {pt.casefold(): en for en, pt in pairs}
    new = [line for line in edited if line.casefold() not in english]
    translated = await translate_lines(new, "en") if new else []
    if translated is None and new:
        logger.warning("pt edit stores %d new lines untranslated as English", len(new))
    english |= {pt.casefold(): en for pt, en in zip(new, translated or new)}
    lines = [english[line.casefold()] for line in edited]
    return lines, {"display_text": "\n".join(lines), "display_text_pt": "\n".join(edited)}
