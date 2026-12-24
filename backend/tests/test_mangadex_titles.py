"""Русские названия тайтлов MangaDex.

Интерфейс приложения русскоязычный, а MangaDex отдаёт названия ромадзи/английским.
Пользовательские переводы лежат в ``altTitles`` — это список словарей с языковыми
ключами вида ``[{"ru": "Поднятие уровня в одиночку"}, {"en": "Solo Leveling"}]``.

Ключевое требование: выбирать именно ``ru``. Под «любой кириллицей» в данных
лежат украинские варианты («Бярсерк» вместо «Берсерк», «Людина-бензопила» вместо
«Человек-бензопила»), и показывать их русскому читателю нельзя.
"""

from __future__ import annotations

from typing import Any

from app.sources.builtin.mangadex import MangaDexAdapter


def _manga(attributes: dict[str, Any]) -> dict[str, Any]:
    """Минимальный объект MangaDex: адаптеру хватает id + attributes."""
    return {"id": "32d76d19-8a05-4db0-9fc2-e0b0648fe9d0", "attributes": attributes, "relationships": []}


def _adapter() -> MangaDexAdapter:
    return MangaDexAdapter()


class TestRussianTitle:
    def test_finds_ru_in_alt_titles(self) -> None:
        attrs = {
            "title": {"en": "Solo Leveling"},
            "altTitles": [{"ko": "나 혼자만 레벨업"}, {"ru": "Поднятие уровня в одиночку"}],
        }
        assert _adapter()._russian_title(attrs) == "Поднятие уровня в одиночку"

    def test_title_map_wins_over_alt_titles(self) -> None:
        attrs = {
            "title": {"ru": "Основное имя", "en": "Primary"},
            "altTitles": [{"ru": "Запасное имя"}],
        }
        assert _adapter()._russian_title(attrs) == "Основное имя"

    def test_ukrainian_is_not_russian(self) -> None:
        """Украинские варианты не должны подменять русское название."""
        attrs = {
            "title": {"en": "Berserk"},
            "altTitles": [{"uk": "Бярсерк"}, {"en": "Berserk"}],
        }
        assert _adapter()._russian_title(attrs) is None

    def test_russian_wins_even_when_ukrainian_comes_first(self) -> None:
        attrs = {
            "title": {"en": "Chainsaw Man"},
            "altTitles": [{"uk": "Людина-бензопила"}, {"ru": "Человек-бензопила"}],
        }
        assert _adapter()._russian_title(attrs) == "Человек-бензопила"

    def test_absent_or_blank_returns_none(self) -> None:
        adapter = _adapter()
        assert adapter._russian_title({"title": {"en": "X"}, "altTitles": []}) is None
        assert adapter._russian_title({"title": {"ru": "   "}}) is None
        assert adapter._russian_title({"altTitles": ["не словарь", None]}) is None
        assert adapter._russian_title({}) is None


class TestRawTitleUsesRussian:
    def test_title_becomes_russian_and_original_stays_searchable(self) -> None:
        raw = _adapter()._raw_title(
            _manga(
                {
                    "title": {"en": "Solo Leveling"},
                    "altTitles": [{"ko": "나 혼자만 레벨업"}, {"ru": "Поднятие уровня в одиночку"}],
                    "originalLanguage": "ko",
                }
            )
        )
        assert raw.title == "Поднятие уровня в одиночку"
        # Оригинал обязан остаться в alt_titles: по нему ищут и его показывает
        # карточка, если пользователь захочет исходное название.
        assert "Solo Leveling" in raw.alt_titles

    def test_without_russian_nothing_changes(self) -> None:
        raw = _adapter()._raw_title(
            _manga({"title": {"en": "Berserk"}, "altTitles": [{"uk": "Бярсерк"}]})
        )
        assert raw.title == "Berserk"
        # Украинское название остаётся в списке как альтернативное, но основным
        # не становится.
        assert raw.alt_titles == ["Бярсерк"]

    def test_russian_title_keeps_original_and_does_not_duplicate_entries(self) -> None:
        raw = _adapter()._raw_title(
            _manga({"title": {"ru": "Берсерк", "en": "Berserk"}, "altTitles": [{"ru": "Берсерк"}]})
        )
        assert raw.title == "Берсерк"
        # Оригинал сохраняем: по нему ищут и на него ссылается карточка.
        assert "Berserk" in raw.alt_titles
        # Русское имя остаётся и в alt_titles — это помогает дедупликации между
        # источниками, — но ровно один раз.
        assert raw.alt_titles.count("Берсерк") == 1
        assert len(raw.alt_titles) == len(set(raw.alt_titles))

    def test_alt_titles_are_deduplicated(self) -> None:
        raw = _adapter()._raw_title(
            _manga(
                {
                    "title": {"en": "Same"},
                    "altTitles": [{"ru": "Одно"}, {"en": "Same"}, {"en": "Same"}],
                }
            )
        )
        assert raw.title == "Одно"
        assert len(raw.alt_titles) == len(set(raw.alt_titles))
