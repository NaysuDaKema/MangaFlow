"""Cross-page term memory (D-04): a term from page 1 stays consistent on page 3."""

from __future__ import annotations

import asyncio

import pytest

from worker.context import CrossPageMemory, compose_context, is_term_candidate, merge_terms
from worker.stages import translate


class MappingEngine:
    """Translates known words, returns ``???`` for everything else."""

    def __init__(self, table: dict[str, str] | None = None, name: str = "echo") -> None:
        self.name = name
        self.table = dict(table or {})
        self.calls: list[list[str]] = []
        self.contexts: list[str | None] = []

    def available(self) -> bool:
        return True

    async def translate_batch(self, texts, source_lang, target_lang, *, context=None, glossary=None):
        self.calls.append(list(texts))
        self.contexts.append(context)
        return [self.table.get(text, f"???({text})") for text in texts]


def _translator(monkeypatch: pytest.MonkeyPatch, engine: MappingEngine, memory: CrossPageMemory, **kwargs):
    monkeypatch.setattr(translate, "get_engine", lambda name=None, timeout=None: engine)
    return translate.Translator(
        "echo",
        chain=["echo"],
        memory=translate.TermMemory(64),
        cross_page=memory,
        title_id="title-42",
        attempts=1,
        **kwargs,
    )


def test_term_from_page_one_is_reused_on_page_three(monkeypatch: pytest.MonkeyPatch) -> None:
    """Acceptance: the page-1 translation of a name is what page 3 gets."""
    memory = CrossPageMemory()

    page_one_engine = MappingEngine({"アリス": "Алиса"})
    page_one = asyncio.run(_translator(monkeypatch, page_one_engine, memory).translate(["アリス"], "ja", "ru"))
    assert page_one.translations == ["Алиса"]
    assert memory.terms("title-42") == {"アリス": "Алиса"}

    # page 2 is a different sentence and does not disturb the memory
    page_two_engine = MappingEngine()
    asyncio.run(_translator(monkeypatch, page_two_engine, memory).translate(["おはよう"], "ja", "ru"))
    assert memory.terms("title-42")["アリス"] == "Алиса"

    # page 3: the memory acts as a glossary -- the engine is not even called
    page_three_engine = MappingEngine()
    page_three = asyncio.run(_translator(monkeypatch, page_three_engine, memory).translate(["アリス"], "ja", "ru"))
    assert page_three.translations == ["Алиса"]
    assert page_three_engine.calls == [], "a remembered term must not be re-translated differently"


def test_cross_page_context_reaches_the_engine_prompt(monkeypatch: pytest.MonkeyPatch) -> None:
    memory = CrossPageMemory()
    memory.remember("title-42", {"アリス": "Алиса"}, trusted=True)
    engine = MappingEngine()
    translator = _translator(monkeypatch, engine, memory)
    asyncio.run(translator.translate(["アリスは強い"], "ja", "ru"))
    assert any(context and "アリス -> Алиса" in context for context in engine.contexts)


def test_cross_page_context_can_be_switched_off(monkeypatch: pytest.MonkeyPatch) -> None:
    memory = CrossPageMemory()
    memory.remember("title-42", {"アリス": "Алиса"}, trusted=True)
    engine = MappingEngine()
    translator = _translator(monkeypatch, engine, memory, use_cross_page=False)
    result = asyncio.run(translator.translate(["アリス"], "ja", "ru"))
    assert result.translations == ["???(アリス)"]
    assert engine.calls == [["アリス"]]


def test_memory_is_bounded_per_title() -> None:
    memory = CrossPageMemory(max_titles=2, max_terms=3)
    for index in range(5):
        memory.remember(f"title-{index}", {f"term{index}": f"слово{index}"}, trusted=True)
    assert len(memory.known_titles()) == 2
    assert len(memory.terms("title-4")) == 1
    memory.remember("title-4", {"a": "б", "c": "д", "e": "ж"}, trusted=True)
    assert len(memory.terms("title-4")) == 3
    memory.remember("title-4", {"g": "з"}, trusted=True)
    assert "a" not in memory.terms("title-4"), "the oldest term must be evicted"


def test_memory_forget_and_clear() -> None:
    memory = CrossPageMemory()
    memory.remember("t", {"a": "б"}, trusted=True)
    assert memory.forget("t") == 1
    assert memory.terms("t") == {}
    memory.remember("t", {"a": "б"}, trusted=True)
    assert memory.clear() == 1
    assert memory.known_titles() == []


def test_term_candidate_heuristic() -> None:
    assert is_term_candidate("アリス", "Алиса")
    assert is_term_candidate("ルフィ", "Луффи")
    assert not is_term_candidate("アリス", "アリス")
    assert not is_term_candidate("", "Алиса")
    assert not is_term_candidate("これは長い文章です、そして名前ではない", "Это длинное предложение, а не имя")
    assert not is_term_candidate("123", "число")
    assert not is_term_candidate("a b c d e", "ы")


def test_helpers() -> None:
    assert merge_terms({"a": "1"}, {"a": "2", "b": "3"}) == {"a": "1", "b": "3"}
    assert compose_context("story", "Known terms: a -> 1") == "story\nKnown terms: a -> 1"
    assert compose_context(None, None) == ""
    assert compose_context("  ", "") == ""
