"""Text normalization for cross-script matching against the MusicBrainz DB.

Pipeline (applied to both user-side queries and MB-side rows):
    1. NFKC Unicode normalization (collapses full-width / half-width / compatibility forms).
    2. Kyuujitai → shinjitai folding (古字体 → 新字体, e.g. 櫻 → 桜).
    3. Katakana → hiragana folding (e.g. ハナ → はな).
    4. Diacritic strip on Latin (so pykakasi doesn't split "café" on the accent).
    5. Per-script romanization, routed by Unicode script of each run:
         - Hiragana/Katakana → pykakasi Hepburn (e.g. はな → "hana").
         - Hangul → hangulpy Revised Romanization (e.g. 안녕 → "annyeong").
         - Han → kana present in same input means JP kanji (Hepburn via
           pykakasi); no kana means CN, routed to pypinyin with heteronym
           expansion (all readings concatenated per char) for recall on
           chars like 行 (xing/hang).
         - Anything else (Latin, Cyrillic, digits, punct) passes through.
    6. Casefold + non-alnum strip + whitespace collapse.

Public API: normalize_loose(text) — the full pipeline above. Aggressive —
produces a pure-ASCII lowercase searchable form. Used to build a single match
key that survives kanji/kana/romaji variants and CJK script differences.

Performance: pykakasi caches its converter internally; reuse the module-level
`_KAKASI` instance to avoid the ~50ms startup cost per call. pypinyin and
hangulpy keep their own internal caches.

Examples:
    normalize_loose("櫻ノ詩") == normalize_loose("桜の詩") == "sakura no shi"
    normalize_loose("はな") == normalize_loose("ハナ") == "hana"
    normalize_loose("你好") == "ni hao"
    normalize_loose("안녕") == "annyeong"
"""
from __future__ import annotations

import re
import unicodedata

import pykakasi
import regex
from hangulpy import romanize as _hangul_romanize
from pypinyin import Style, pinyin

# Monkeypatch hangulpy: keep ㅎ in cluster jongseong (ㄶ, ㅀ) as a
# transliteration artifact for fuzzy match. RR-spec drops ㅎ in syllable-final
# position (silent), but our use case is matching user-typed romanized queries
# against indexed text — preserving ㅎ ensures "manh" matches "many" syllables
# like 많/않/잖. Lone final ㅎ ("ㅎ" -> "t") left RR-correct, rarely typed.
# Use sys.modules to reach the submodule — hangulpy/__init__.py re-exports the
# `romanize` function at top level, which shadows the submodule attribute.
import sys
import hangulpy.romanize  # noqa: F401  side effect: load submodule
_hangul_internals = sys.modules["hangulpy.romanize"]
_hangul_internals.REVISED_JONGSUNG["ㄶ"] = "nh"
_hangul_internals.REVISED_JONGSUNG["ㅀ"] = "lh"

# Most common kyuujitai → shinjitai (旧字体 → 新字体) folds. Not exhaustive —
# this covers the high-frequency forms used in music titles. MB normalizes
# many but not all variants.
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

_KAKASI = pykakasi.kakasi()

# Splits text into contiguous runs of a single script so each run can be routed
# to the correct romanizer. VERSION1 enables full \p{Script=...} Unicode props.
# Note: U+30FC (ー long-vowel mark) and U+30FD/U+30FE (ヽ ヾ iteration marks)
# have Script=Katakana but pykakasi needs them adjacent to the preceding kana
# to extend its vowel/repeat its mora. Include them in the Hiragana arm so
# they stick to a Hiragana run after katakana→hiragana fold.
_SCRIPT_RUN = regex.compile(
    r"([\p{Script=Hiragana}ーヽヾゝゞ]+"
    r"|\p{Script=Katakana}+"
    r"|\p{Script=Han}+"
    r"|\p{Script=Hangul}+"
    r"|[^\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}\p{Script=Hangul}ーヽヾゝゞ]+)",
    regex.VERSION1,
)
# Used once per call to disambiguate Han runs: kana present => JP kanji
# (pykakasi Hepburn); no kana => CN (pypinyin with heteronym expansion).
_HAS_KANA = regex.compile(r"[\p{Script=Hiragana}\p{Script=Katakana}]", regex.VERSION1)
# Diacritic strip skips chars in CJK scripts — NFD on voiced kana decomposes
# が (U+304C) into か + ゛(combining dakuten, category Mn) which would then be
# filtered, turning が into か. Same risk on Hangul (decomposes to Jamo).
_CJK_PRESERVE = regex.compile(
    r"[\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Han}\p{Script=Hangul}]",
    regex.VERSION1,
)


def _katakana_to_hiragana(text: str) -> str:
    """Fold full-width katakana (U+30A0..30FF) to hiragana (U+3040..309F).

    Half-width katakana is already collapsed by NFKC into full-width katakana
    earlier in the pipeline.
    """
    out: list[str] = []
    for ch in text:
        cp = ord(ch)
        # Hiragana range 0x3040-0x309F. Katakana range 0x30A0-0x30FF.
        # The shift of 0x60 maps katakana → hiragana for the basic kana set.
        if 0x30A1 <= cp <= 0x30F6:
            out.append(chr(cp - 0x60))
        elif ch == "ヽ":  # iteration marks have no hiragana equivalent
            out.append("ゝ")
        elif ch == "ヾ":
            out.append("ゞ")
        else:
            out.append(ch)
    return "".join(out)


# Keep Unicode letters, numbers, and whitespace. Punctuation is removed rather
# than replaced with a separator; underscore is punctuation for this contract.
_NON_ALNUM = regex.compile(r"[^\p{L}\p{N}\s]+", regex.VERSION1)
_WS = re.compile(r"\s+")


def _strip_diacritics(text: str) -> str:
    """Remove combining marks (accents) on Latin-like text. CJK chars (kana,
    Han, Hangul, including their extension blocks) are preserved verbatim —
    see _CJK_PRESERVE comment for why.
    """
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


# Hangul run -> Revised Romanization via hangulpy.
# Re-NFC: upstream `_strip_diacritics` runs NFD per-char and reassembles,
# which leaves Hangul as Jamo. hangulpy expects precomposed syllables.
# hangulpy uses Unicode arithmetic decomposition with a complete 28-entry
# JONGSUNG_LIST so it cannot KeyError on any precomposed syllable. Keep
# try/except as belt-and-suspenders for any unexpected input shape.
def _romanize_korean(text: str) -> str:
    try:
        return _hangul_romanize(unicodedata.normalize("NFC", text))
    except Exception:
        return text


# Han run -> Mandarin pinyin via pypinyin with heteronym expansion. All
# readings per char are emitted as separate tokens so a user query matching
# any single reading hits the index via exact match (e.g. 行 -> "xing hang
# heng"). Tone-stripped via Style.NORMAL.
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
            # Defensive: katakana→hiragana fold runs upstream, so this rarely fires.
            out.append(_romanize_japanese(run))
        elif regex.match(r"\p{Script=Hangul}", first, regex.VERSION1):
            out.append(_romanize_korean(run))
        elif regex.match(r"\p{Script=Han}", first, regex.VERSION1):
            # Han disambiguation: kana present in same input means JP kanji
            # (Hepburn via pykakasi); otherwise treat as CN with heteronym
            # expansion via pypinyin. Pure-CN routing through pykakasi
            # mis-segments and drops chars, so we don't try the fallback.
            if has_kana:
                out.append(_romanize_japanese(run))
            else:
                out.append(_romanize_chinese(run))
        else:
            out.append(run)
    return " ".join(out)


def normalize_loose(text: str) -> str:
    """Aggressive cross-script normalization. Produces ASCII lowercase tokens.

    Romanizes per-script: Hepburn for kana, Revised Romanization for Hangul,
    and Han routed by kana presence — kana in the same input means JP kanji
    (Hepburn via pykakasi); no kana means CN, routed to pypinyin with
    heteronym expansion for recall on chars like 行. Same-meaning kanji
    written in kyuujitai or shinjitai collapse via the kyuujitai map +
    pykakasi's kanji-reading dictionary.

    Examples:
        normalize_loose("櫻ノ詩") == normalize_loose("桜の詩") == "sakura no shi"
        normalize_loose("はな") == normalize_loose("ハナ") == "hana"
        normalize_loose("你好") == "ni hao"
        normalize_loose("안녕") == "annyeong"
    """
    if not text:
        return ""

    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_KYUUJITAI_TABLE)
    text = _katakana_to_hiragana(text)
    # Strip diacritics on Latin BEFORE romanization — otherwise pykakasi treats
    # accented letters as morpheme boundaries (e.g. "café" → "caf"+"é") and
    # splits them with whitespace, which inflates token count downstream.
    text = _strip_diacritics(text)

    text = _romanize_multiscript(text)

    text = text.casefold()
    text = _NON_ALNUM.sub("", text)
    return _WS.sub(" ", text).strip()


def normalize_dedup_key(text: str) -> str:
    """Stable cross-provider dedup key: NFKC + kyuujitai fold + casefold +
    diacritic strip, drops punctuation, preserves CJK (and any other Unicode
    word characters).

    Unlike normalize_loose this never romanizes — "桜の歌" keeps its CJK form
    so unrelated CJK titles whose transliterations happen to match do NOT
    collapse, while "Hello!" and "Hello," still produce the same key. This is
    the spec §0 "normalized comparison" used for the blocklist and dedup.
    """
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_KYUUJITAI_TABLE)
    text = text.casefold()
    text = _strip_diacritics(text)
    text = _NON_ALNUM.sub("", text)
    return _WS.sub(" ", text).strip()


# Trailing qualifier delimiters: "(...)", "[...]" or a dash-introduced suffix.
# The dash arm stops at the next dash so only the last segment is considered,
# and requires whitespace before the dash so intra-word hyphens ("Semi-Live")
# are never read as a qualifier delimiter.
_QUALIFIER_SUFFIX = re.compile(
    r"""(?:
          \s*\(([^()]*)\)
        | \s*\[([^\[\]]*)\]
        | \s+[-–—]\s*([^-–—]*)
    )\s*$""",
    re.VERBOSE,
)

# Versioned whitelist of qualifiers that do NOT change the identity of a track
# (spec §8). Anything outside this list is part of the title and is kept —
# "Song (Reprise)" is a different track, "Song (Remastered 2011)" is not.
_QUALIFIER_BODY = re.compile(
    r"""^(?:
          (?:[\w'.]+(?:\s[\w'.]+)*\s)?remix          # "Remix", "Fatboy Slim Remix"
        | (?:\d{4}\s)?(?:digital\s)?remaster(?:ed)?(?:\s\d{4})?
        | live(?:\s.*)?                             # "Live", "Live at Wembley"
        | radio\sedit
        | (?:single|album)\sversion
        | acoustic(?:\sversion)?
        | demo
        | deluxe(?:\sedition)?
        | mono
        | stereo
        | (?:feat\.?|ft\.?|featuring|with)\s.+      # credits
    )$""",
    re.VERBOSE,
)


def canonical_title(title: str) -> str:
    """Drop trailing whitelisted qualifiers so track versions share one identity.

    Runs before normalization (spec §0 / §8) and repeats so stacked qualifiers
    collapse: "Song (Live) [Remastered 2011]" → "Song". Stripping never empties
    the title — a title that is nothing but a qualifier keeps its own text.

    NFKC first so full-width delimiters （） ［］ － strip like their ASCII
    forms; the never-empty guard then operates on the NFKC'd text.
    """
    if not title:
        return ""
    current = unicodedata.normalize("NFKC", title).strip()
    while match := _QUALIFIER_SUFFIX.search(current):
        body = next(g for g in match.groups() if g is not None).strip()
        if not _QUALIFIER_BODY.match(body.casefold()):
            break
        stripped = current[: match.start()].strip()
        if not stripped:
            break
        current = stripped
    return current


def track_key(artist: str, title: str) -> tuple[str, str]:
    """The (artist_key, title_key) dedup pair used on every read and write."""
    return normalize_dedup_key(artist), normalize_dedup_key(canonical_title(title))


__all__ = ["normalize_loose", "normalize_dedup_key", "canonical_title", "track_key"]
