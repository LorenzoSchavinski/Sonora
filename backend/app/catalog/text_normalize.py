"""Text normalization for cross-script matching against the MusicBrainz DB, applied
to both user queries and MB rows so variants of one name share a key.
"""
from __future__ import annotations

import functools
import re
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

import pykakasi
import regex
from hangulpy import romanize as _hangul_romanize
from pypinyin import Style, pinyin

from app.config import get_settings

# Monkeypatch hangulpy: keep ㅎ in cluster jongseong, which RR drops as silent but
# user-typed "manh" needs. Via sys.modules because __init__ shadows the submodule.
import sys
import hangulpy.romanize  # noqa: F401  side effect: load submodule
_hangul_internals = sys.modules["hangulpy.romanize"]
_hangul_internals.REVISED_JONGSUNG["ㄶ"] = "nh"
_hangul_internals.REVISED_JONGSUNG["ㅀ"] = "lh"

# Kyuujitai → shinjitai (旧字体 → 新字体) folds, high-frequency forms only: MB
# normalizes many but not all variants.
_KYUUJITAI_TABLE = str.maketrans({
    "櫻": "桜", "鷗": "鴎", "舊": "旧", "國": "国", "圓": "円",
    "黨": "党", "藝": "芸", "團": "団", "點": "点", "聲": "声",
    "壽": "寿", "來": "来", "兒": "児", "假": "仮", "傳": "伝",
    "勞": "労", "勵": "励", "區": "区", "卽": "即", "雙": "双",
    "嚴": "厳", "壘": "塁", "壞": "壊", "圖": "図", "學": "学",
    "實": "実", "寳": "宝", "對": "対", "戰": "戦", "拂": "払",
    "拔": "抜", "晝": "昼", "舍": "舎", "氣": "気", "歸": "帰",
    "歡": "歓", "獨": "独", "獸": "獣", "畫": "画", "當": "当",
    "礙": "碍", "禮": "礼", "稱": "称", "穀": "谷", "竊": "窃",
    "縣": "県", "繪": "絵", "聽": "聴", "膽": "胆", "藏": "蔵",
    "處": "処", "蟲": "虫", "謠": "謡", "醫": "医", "釋": "釈",
    "鐵": "鉄", "關": "関", "雜": "雑", "靜": "静", "顏": "顔",
    "驗": "験", "髙": "高",
})

# Module-level: building pykakasi's converter costs ~50ms.
_KAKASI = pykakasi.kakasi()

_ALIAS_IDENTITY_OVERRIDE: ContextVar[bool | None] = ContextVar(
    "alias_identity_override", default=None
)

# Splits text into contiguous single-script runs, one per romanizer. ー and the
# ヽ ヾ marks sit in the Hiragana arm: pykakasi needs the kana they extend adjacent.
_SCRIPT_RUN = regex.compile(
    r"([\p{Script=Hiragana}ーヽヾゝゞ]+"
    r"|\p{Script=Katakana}+"
    r"|\p{Script=Han}+"
    r"|\p{Script=Hangul}+"
    r"|[^\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}\p{Script=Hangul}ーヽヾゝゞ]+)",
    regex.VERSION1,
)
# Disambiguates Han runs: kana present => JP kanji, no kana => Chinese.
_HAS_KANA = regex.compile(r"[\p{Script=Hiragana}\p{Script=Katakana}]", regex.VERSION1)
# The diacritic strip skips CJK: NFD decomposes が into か + combining dakuten
# (category Mn), which the strip would drop. Hangul decomposes to Jamo likewise.
_CJK_PRESERVE = regex.compile(
    r"[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}\p{Script=Hangul}]",
    regex.VERSION1,
)


def _katakana_to_hiragana(text: str) -> str:
    """Fold full-width katakana to hiragana; NFKC handles half-width upstream."""
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        # 0x60 is the katakana → hiragana offset for the basic kana set.
        if 0x30A1 <= cp <= 0x30F6:
            out.append(chr(cp - 0x60))
        elif ch == "ヽ":  # iteration marks have no hiragana equivalent
            out.append("ゝ")
        elif ch == "ヾ":
            out.append("ゞ")
        else:
            out.append(ch)
    return "".join(out)


# Keeps letters, numbers and whitespace. Punctuation (underscore included) is
# removed outright, not replaced with a separator.
_NON_ALNUM = regex.compile(r"[^\p{L}\p{N}\s]+", regex.VERSION1)
_WS = re.compile(r"\s+")


def _strip_diacritics(text: str) -> str:
    """Remove combining marks on Latin-like text, preserving CJK verbatim."""
    # Fast path: one whole-string NFD in C instead of a per-character NFD plus
    # category lookup. Both halves are load-bearing.
    if unicodedata.normalize("NFD", text) == text and not any(
        unicodedata.category(ch) == "Mn" for ch in text
    ):
        return text

    out: list[str] = []
    for ch in text:
        if _CJK_PRESERVE.match(ch):
            out.append(ch)
            continue
        decomposed = unicodedata.normalize("NFD", ch)
        for c in decomposed:
            if unicodedata.category(c) != "Mn":
                out.append(c)
    return "".join(out)


# Hiragana/Katakana run -> Hepburn via pykakasi.
def _romanize_japanese(text: str) -> str:
    try:
        converted = _KAKASI.convert(text)
        if not converted:
            return text
        return " ".join(part.get("hepburn") or part.get("orig") or "" for part in converted)
    except Exception:
        return text


# Hangul run -> Revised Romanization via hangulpy, which needs precomposed
# syllables: `_strip_diacritics` reassembles per-char NFD and leaves Jamo.
def _romanize_korean(text: str) -> str:
    try:
        return _hangul_romanize(unicodedata.normalize("NFC", text))
    except Exception:
        return text


# Han run -> tone-stripped Mandarin pinyin. Every reading of a char is emitted
# as its own token (行 -> "xing hang heng") so a query on any one still matches.
def _romanize_chinese(text: str) -> str:
    try:
        readings = pinyin(text, style=Style.NORMAL, heteronym=True)
        return " ".join(" ".join(alts) for alts in readings)
    except Exception:
        return text


def _romanize_multiscript(text: str) -> str:
    """Walk script runs and route each to the right romanizer."""
    has_kana = bool(_HAS_KANA.search(text))

    out: list[str] = []
    for run in _SCRIPT_RUN.findall(text):
        first = run[0]
        if regex.match(r"\p{Script=Hiragana}", first, regex.VERSION1):
            out.append(_romanize_japanese(run))
        elif regex.match(r"\p{Script=Katakana}", first, regex.VERSION1):
            # Rarely fires: the katakana→hiragana fold runs upstream.
            out.append(_romanize_japanese(run))
        elif regex.match(r"\p{Script=Hangul}", first, regex.VERSION1):
            out.append(_romanize_korean(run))
        elif regex.match(r"\p{Script=Han}", first, regex.VERSION1):
            # Kana anywhere in the input means JP kanji, else Chinese. No
            # fallback between them: pykakasi mis-segments and drops CN chars.
            if has_kana:
                out.append(_romanize_japanese(run))
            else:
                out.append(_romanize_chinese(run))
        else:
            out.append(run)
    return " ".join(out)


def normalize_loose(text: str) -> str:
    """Aggressive cross-script normalization to ASCII lowercase tokens: Hepburn for
    kana, Revised Romanization for Hangul, Han routed by kana presence."""
    if not text:
        return ""

    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_KYUUJITAI_TABLE)
    text = _katakana_to_hiragana(text)
    # Before romanization: pykakasi reads an accented letter as a morpheme
    # boundary and splits "café" into "caf" + "é".
    text = _strip_diacritics(text)

    text = _romanize_multiscript(text)

    text = text.casefold()
    text = _NON_ALNUM.sub("", text)
    return _WS.sub(" ", text).strip()


# Memoized: every turn re-keys the same blocklist, profile artists and exposure
# counters, and several stages key the same candidate batch.
@functools.lru_cache(maxsize=16384)
def normalize_dedup_key(text: str) -> str:
    """Stable cross-provider dedup key: NFKC + kyuujitai fold + casefold + diacritic
    strip, punctuation dropped. Never romanizes, so CJK keeps its script."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_KYUUJITAI_TABLE)
    text = text.casefold()
    text = _strip_diacritics(text)
    text = _NON_ALNUM.sub("", text)
    return _WS.sub(" ", text).strip()


# Trailing qualifier delimiters: "(...)", "[...]" or a dash-introduced suffix. The
# dash arm needs leading whitespace, so intra-word hyphens ("Semi-Live") are safe.
_QUALIFIER_SUFFIX = re.compile(
    r"""(?:
          \s*\(([^()]*)\)
        | \s*\[([^\[\]]*)\]
        | \s+[-–—]\s*([^-–—]*)
    )\s*$""",
    re.VERBOSE,
)

# Whitelist of qualifiers that do NOT change a track's identity, matched on the
# diacritic-stripped body; anything outside it is title ("Song (Reprise)").
_VERSION = r"(?:version|versao|versione)"
_QUALIFIER_BODY = re.compile(
    rf"""^(?:
          (?:[\w'.]+(?:\s[\w'.]+)*\s)?remix          # "Remix", "Fatboy Slim Remix"
        | (?:\d{{4}}\s)?(?:digital\s)?
          (?:remaster(?:ed)?|remasterizad[oa]|remasterisee?|rimasterizzat[oa])
          (?:\s\d{{4}})?
        | (?:{_VERSION}\s)?                         # "Live at Wembley", "Versão Ao Vivo em SP"
          (?:live|(?:ao|en|dal)\svivo|en\sdirecto?)(?:\s.*)?
        | radio\sedit
        | (?:single|album)\sversion
        | (?:{_VERSION}\s)?(?:acoustic|acustic[oa]|acoustique)(?:\s{_VERSION})?
        | demo
        | deluxe(?:\sedition)?
        | (?:edicao|edicion|edition|edizione)\sdeluxe
        | (?:\w+\s)?bonus(?:\s\w+)?                 # "Bonus Track", "Faixa Bônus"
        | mono
        | stereo
        | (?:feat\.?|ft\.?|featuring|with)\s.+      # credits
    )$""",
    re.VERBOSE,
)


# Memoized: opposite_scripts evaluates it on both sides of every compared pair.
@functools.lru_cache(maxsize=16384)
def contains_non_latin_letter(text: str) -> bool:
    """True if text carries a case-less-script letter (Unicode category 'Lo');
    accented Latin is 'Lu'/'Ll', so diacritics alone never take the loose path."""
    return any(unicodedata.category(ch) == "Lo" for ch in text)


def opposite_scripts(a: str, b: str) -> bool:
    """Gate for the loose cross-script fallback: exactly one side is non-Latin, since
    romanization is evidence of identity only across scripts."""
    if not alias_identity_enabled():
        return False
    return contains_non_latin_letter(a) != contains_non_latin_letter(b)


def alias_identity_enabled() -> bool:
    """Return the context-local override, or the ambient setting outside one."""
    override = _ALIAS_IDENTITY_OVERRIDE.get()
    return get_settings().ALIAS_IDENTITY_ENABLED if override is None else override


@contextmanager
def alias_identity_override(enabled: bool) -> Iterator[None]:
    """Apply alias identity for one context and restore its prior value."""
    token = _ALIAS_IDENTITY_OVERRIDE.set(enabled)
    try:
        yield
    finally:
        _ALIAS_IDENTITY_OVERRIDE.reset(token)


def mb_query_key(text: str) -> str:
    """Query key for the MB app_search `normalized_loose` columns: the romanizing
    alias when identity widening is on, else the exact dedup key."""
    if not alias_identity_enabled():
        return normalize_dedup_key(text)
    return normalize_loose(text)


# Memoized urgently: the romanizing path runs on the event loop, once per pool
# member. The mode is part of the cache key because the override is context-local.
@functools.lru_cache(maxsize=16384)
def _loose_key(text: str, enabled: bool) -> str:
    """The cross-script alias of a text: normalize_loose over its dedup key. Dedup
    key FIRST, so raw provider text and stored keys reach the same alias."""
    if not enabled:
        return normalize_dedup_key(text)
    return normalize_loose(normalize_dedup_key(text))


def loose_key(text: str) -> str:
    return _loose_key(text, alias_identity_enabled())


# Callers clear the romanization cache through here after changing the ambient
# setting, since the cache is keyed on the mode.
loose_key.cache_clear = _loose_key.cache_clear


def loose_equal(a: str, b: str) -> bool:
    """Equality on the alias key, meaningful only after `opposite_scripts`: alone it
    equates unrelated native strings that share a romanization."""
    return loose_key(a) == loose_key(b)


# Memoized: track_key runs it on every read and write, over repeating titles.
@functools.lru_cache(maxsize=16384)
def canonical_title(title: str) -> str:
    """Drop trailing whitelisted qualifiers so track versions share one identity;
    repeats, so "Song (Live) [Remastered 2011]" → "Song". Never empties the title."""
    if not title:
        return ""
    current = unicodedata.normalize("NFKC", title).strip()
    while match := _QUALIFIER_SUFFIX.search(current):
        body = next(g for g in match.groups() if g is not None).strip()
        if not _QUALIFIER_BODY.match(_strip_diacritics(body.casefold())):
            break
        stripped = current[: match.start()].strip()
        if not stripped:
            break
        current = stripped
    return current


# Trailing collaboration credit. Suffix-anchored: the lead artist is what
# precedes the marker, so a credit opening with it ("feat. X") is left whole.
_COLLABORATION_SUFFIX = re.compile(r"\s+(?:feat\.?|ft\.?|with)\s+.*$", re.IGNORECASE)


def primary_credit(credit: str) -> str:
    """The lead artist of a catalog credit: "X feat. Y" -> "X". Every source of
    artist strings must reduce this way before its output is compared."""
    return _COLLABORATION_SUFFIX.sub("", credit).strip()


# Separators between credited artists. A lone "x" beside " x " is a name's own
# letter ("Malcolm X"), never a second separator. " e " is too ambiguous to join.
_CREDIT_SEPARATOR = re.compile(
    r"\s*,\s*|\s+&\s+|(?<!\bx)\s+x\s+(?!x\b)|\s+(?:feat\.?|featuring|ft\.?|with)\s+",
    re.IGNORECASE,
)


def credit_names(credit: str) -> list[str]:
    """Names a source lookup tries for a credit, whole first: a duo's own name
    carries its separator ("Zé Neto & Cristiano"), so members are the fallback."""
    whole = _WS.sub(" ", credit).strip()
    names = [whole] if whole else []
    for part in _CREDIT_SEPARATOR.split(whole):
        part = part.strip()
        if part and part not in names:
            names.append(part)
    return names


def track_key(artist: str, title: str) -> tuple[str, str]:
    """The (artist_key, title_key) dedup pair used on every read and write."""
    return normalize_dedup_key(artist), normalize_dedup_key(canonical_title(title))


__all__ = [
    "normalize_loose",
    "normalize_dedup_key",
    "canonical_title",
    "primary_credit",
    "credit_names",
    "track_key",
    "contains_non_latin_letter",
    "opposite_scripts",
    "alias_identity_enabled",
    "alias_identity_override",
    "mb_query_key",
    "loose_key",
    "loose_equal",
]
