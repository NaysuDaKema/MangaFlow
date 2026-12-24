"""Script / language detection for source pages.

Only five buckets matter for the worker: ``ja``, ``ko``, ``zh``, ``ru`` and
``en``.  Detection is pure-Python and dependency free (used by the OCR stage to
route per-block crops and to re-detect the language of recognised text).
"""

from __future__ import annotations

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass

#: Languages the worker can name.  ``unknown`` is the "no opinion" bucket.
KNOWN_LANGS: tuple[str, ...] = ("ja", "ko", "zh", "ru", "en")
SUPPORTED_SOURCES: tuple[str, ...] = ("auto", *KNOWN_LANGS)

JA_LIKE = frozenset({"ja"})
CJK_LANGS = frozenset({"ja", "zh", "ko"})
RTL_LANGS = frozenset({"ar", "he", "fa", "ur"})

#: Human readable names (used in prompts / logs).
LANGUAGE_NAMES: dict[str, str] = {
    "ja": "Japanese",
    "ko": "Korean",
    "zh": "Chinese",
    "ru": "Russian",
    "en": "English",
    "auto": "auto-detected",
    "unknown": "unknown",
}

#: Aliases accepted from clients / env vars.
_ALIASES: dict[str, str] = {
    "auto": "auto",
    "ja": "ja",
    "jp": "ja",
    "jpn": "ja",
    "japanese": "ja",
    "ko": "ko",
    "kr": "ko",
    "kor": "ko",
    "korean": "ko",
    "zh": "zh",
    "cn": "zh",
    "zh-cn": "zh",
    "zh_cn": "zh",
    "zh-hans": "zh",
    "zh-hant": "zh",
    "zh-tw": "zh",
    "chi": "zh",
    "chinese": "zh",
    "ru": "ru",
    "rus": "ru",
    "russian": "ru",
    "en": "en",
    "eng": "en",
    "english": "en",
}

_HIRAGANA = (0x3040, 0x309F)
_KATAKANA = (0x30A0, 0x30FF)
_KATAKANA_PHONETIC = (0x31F0, 0x31FF)
_HALFWIDTH_KATAKANA = (0xFF66, 0xFF9D)
_CJK_UNIFIED = (0x4E00, 0x9FFF)
_CJK_EXT_A = (0x3400, 0x4DBF)
_CJK_COMPAT = (0xF900, 0xFAFF)
_HANGUL_SYLLABLES = (0xAC00, 0xD7A3)
_HANGUL_JAMO = (0x1100, 0x11FF)
_HANGUL_COMPAT = (0x3130, 0x318F)
_HANGUL_HALFWIDTH = (0xFFA0, 0xFFDC)
_CYRILLIC = (0x0400, 0x04FF)
_CYRILLIC_SUPPLEMENT = (0x0500, 0x052F)
_LATIN_BASIC = (0x0041, 0x024F)

_RANGE_SCRIPTS: tuple[tuple[tuple[int, int], str], ...] = (
    (_HIRAGANA, "ja"),
    (_KATAKANA, "ja"),
    (_KATAKANA_PHONETIC, "ja"),
    (_HALFWIDTH_KATAKANA, "ja"),
    (_HANGUL_SYLLABLES, "ko"),
    (_HANGUL_JAMO, "ko"),
    (_HANGUL_COMPAT, "ko"),
    (_HANGUL_HALFWIDTH, "ko"),
    (_CJK_UNIFIED, "han"),
    (_CJK_EXT_A, "han"),
    (_CJK_COMPAT, "han"),
    (_CYRILLIC, "ru"),
    (_CYRILLIC_SUPPLEMENT, "ru"),
    (_LATIN_BASIC, "en"),
)

#: Punctuation / whitespace characters that carry no script information.
_IGNORED_CATEGORIES = frozenset(
    {"Zs", "Zl", "Zp", "Cc", "Cf", "Mn", "Me", "Po", "Ps", "Pe", "Pi", "Pf", "Sm", "Sk", "Sc", "So", "No"}
)
_IGNORED_CHARS = set("。、！？「」『』（）…‥・ー〜～—–―«»“”‘’\"'.,!?()[]{}<>:;/\\|@#$%^&*_+=~`\n\r\t 　")

_JA_KANA_RE = re.compile(r"[\u3040-\u30ff\uff66-\uff9d]")
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3\uffa0-\uffdc]")
_CYRILLIC_RE = re.compile(r"[\u0400-\u052f]")
_LATIN_RE = re.compile(r"[A-Za-z\u00c0-\u024f]")
_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


@dataclass(frozen=True)
class ScriptStats:
    """Character counts per script bucket."""

    counts: dict[str, int]
    total: int

    @property
    def dominant(self) -> str:
        if not self.counts:
            return "unknown"
        return max(self.counts.items(), key=lambda item: item[1])[0]


def normalize_lang(code: str | None, *, default: str = "auto") -> str:
    """Normalise a language code (``jp``, ``zh-CN``, ``Japanese``...)."""
    if code is None:
        return default
    text = str(code).strip().lower().replace("_", "-")
    if not text:
        return default
    if text in _ALIASES:
        return _ALIASES[text]
    head = text.split("-", 1)[0]
    return _ALIASES.get(head, default)


def is_cjk(lang: str | None) -> bool:
    return normalize_lang(lang) in CJK_LANGS


def char_script(char: str) -> str | None:
    """Return the script bucket for a single character (or ``None``)."""
    if char in _IGNORED_CHARS:
        return None
    try:
        category = unicodedata.category(char)
    except TypeError:  # pragma: no cover - defensive
        return None
    if category in _IGNORED_CATEGORIES:
        return None
    code = ord(char)
    for (low, high), script in _RANGE_SCRIPTS:
        if low <= code <= high:
            return script
    return None


def script_stats(text: str | None) -> ScriptStats:
    """Count characters per script bucket."""
    counts: Counter[str] = Counter()
    if text:
        for char in text:
            script = char_script(char)
            if script:
                counts[script] += 1
    return ScriptStats(counts=dict(counts), total=sum(counts.values()))


def detect_language(text: str | None, *, fallback: str = "unknown") -> str:
    """Detect ``ja`` / ``ko`` / ``zh`` / ``ru`` / ``en`` from raw text.

    Heuristics:
    * any kana              -> ``ja`` (kana are unique to Japanese)
    * any hangul            -> ``ko``
    * Han without kana/hangul -> ``zh``
    * Cyrillic letters      -> ``ru``
    * Latin letters         -> ``en``
    """
    stats = script_stats(text)
    if not stats.counts:
        return fallback
    if stats.counts.get("ja"):
        return "ja"
    if stats.counts.get("ko"):
        return "ko"
    if stats.counts.get("han"):
        # Han-only text is Chinese unless kana/hangul were seen above.
        return "zh"
    if stats.counts.get("ru"):
        return "ru"
    if stats.counts.get("en"):
        return "en"
    return fallback


def detect_script_language(text: str | None) -> str | None:
    """Like :func:`detect_language` but returns ``None`` when undecided."""
    found = detect_language(text, fallback="unknown")
    return None if found == "unknown" else found


def has_letters(text: str | None) -> bool:
    return bool(text) and any(char_script(char) for char in text or "")


def looks_translatable(text: str | None) -> bool:
    """True when ``text`` holds at least one real letter (not just symbols)."""
    return bool(_WORD_RE.search(text or "")) or bool(
        _JA_KANA_RE.search(text or "") or _HAN_RE.search(text or "") or _HANGUL_RE.search(text or "")
    )


def majority_language(texts: list[str] | tuple[str, ...]) -> str:
    """Dominant language over many OCR results (weighted by characters)."""
    totals: Counter[str] = Counter()
    for text in texts:
        stats = script_stats(text)
        if stats.counts.get("ja"):
            totals["ja"] += stats.counts["ja"] + stats.counts.get("han", 0)
        elif stats.counts.get("ko"):
            totals["ko"] += stats.counts["ko"]
        elif stats.counts.get("han"):
            totals["zh"] += stats.counts["han"]
        elif stats.counts.get("ru"):
            totals["ru"] += stats.counts["ru"]
        elif stats.counts.get("en"):
            totals["en"] += stats.counts["en"]
    if not totals:
        return "unknown"
    return totals.most_common(1)[0][0]


def ocr_lang_code(lang: str, engine: str) -> str:
    """Map a language code to a backend specific code (tesseract/paddle)."""
    lang = normalize_lang(lang)
    if engine == "tesseract":
        return {
            "ja": "jpn",
            "ko": "kor",
            "zh": "chi_sim",
            "ru": "rus",
            "en": "eng",
        }.get(lang, "eng")
    if engine == "paddle":
        return {
            "ja": "japan",
            "ko": "korean",
            "zh": "ch",
            "ru": "cyrillic",
            "en": "en",
        }.get(lang, "ch")
    return lang


__all__ = [
    "CJK_LANGS",
    "KNOWN_LANGS",
    "LANGUAGE_NAMES",
    "RTL_LANGS",
    "SUPPORTED_SOURCES",
    "ScriptStats",
    "char_script",
    "detect_language",
    "detect_script_language",
    "has_letters",
    "is_cjk",
    "looks_translatable",
    "majority_language",
    "normalize_lang",
    "ocr_lang_code",
    "script_stats",
]
