"""Script detection: Japanese, Korean, Chinese, Russian, English."""

from __future__ import annotations

import pytest

from worker import languages


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("こんにちは", "ja"),
        ("マンガを読む", "ja"),
        ("カタカナ", "ja"),
        ("すし", "ja"),
        ("漢字とかな", "ja"),
        ("안녕하세요", "ko"),
        ("한국어 만화", "ko"),
        ("你好世界", "zh"),
        ("漫画很好看", "zh"),
        ("Привет, мир!", "ru"),
        ("Как дела?", "ru"),
        ("Hello there", "en"),
        ("manga reader v2", "en"),
    ],
)
def test_detect_language(text: str, expected: str) -> None:
    assert languages.detect_language(text) == expected


def test_kana_wins_over_han() -> None:
    """A single kana makes Han-heavy text Japanese, not Chinese."""
    text = "日本語のマンガ" * 5 + "漢"
    assert languages.detect_language(text) == "ja"


def test_undecided_text() -> None:
    assert languages.detect_language("") == "unknown"
    assert languages.detect_language("123 456 !!! ...") == "unknown"
    assert languages.detect_script_language("?!") is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ja", "ja"),
        ("JP", "ja"),
        ("Japanese", "ja"),
        ("zh-CN", "zh"),
        ("zh_Hant", "zh"),
        ("KR", "ko"),
        ("Russian", "ru"),
        ("EN", "en"),
        ("auto", "auto"),
        (None, "auto"),
        ("klingon", "auto"),
    ],
)
def test_normalize_lang(raw: str | None, expected: str) -> None:
    assert languages.normalize_lang(raw) == expected


def test_majority_language_is_character_weighted() -> None:
    assert languages.majority_language(["こんにちは", "你好", "你好世界"]) == "zh"
    assert languages.majority_language(["こんにちは", "さようなら"]) == "ja"
    assert languages.majority_language([]) == "unknown"


def test_ocr_lang_codes() -> None:
    assert languages.ocr_lang_code("ja", "tesseract") == "jpn"
    assert languages.ocr_lang_code("zh", "tesseract") == "chi_sim"
    assert languages.ocr_lang_code("ko", "paddle") == "korean"
    assert languages.ocr_lang_code("ru", "paddle") == "cyrillic"


def test_script_stats_and_helpers() -> None:
    stats = languages.script_stats("Привет world")
    assert stats.counts.get("ru") == 6 and stats.counts.get("en") == 5
    assert languages.looks_translatable("こんにちは！")
    assert not languages.looks_translatable("！？「」")
    assert not languages.looks_translatable("!!!...")
    assert languages.is_cjk("ko") and not languages.is_cjk("ru")
