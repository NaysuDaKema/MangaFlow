"""Title glossary (D-04): placeholder masking, case sensitivity, API field."""

from __future__ import annotations

import asyncio

import pytest

from worker.context import CrossPageMemory
from worker.glossary import (
    MASK_OPEN,
    Glossary,
    GlossaryEntry,
    is_token,
    make_token,
    parse_env_glossary,
    strip_tokens,
)
from worker.stages import translate


class RecordingEngine:
    def __init__(self, name: str = "echo") -> None:
        self.name = name
        self.calls: list[list[str]] = []
        self.contexts: list[str | None] = []

    def available(self) -> bool:
        return True

    async def translate_batch(self, texts, source_lang, target_lang, *, context=None, glossary=None):
        self.calls.append(list(texts))
        self.contexts.append(context)
        return [f"MT({text})" for text in texts]


def _translator(monkeypatch: pytest.MonkeyPatch, engine: RecordingEngine, **kwargs) -> translate.Translator:
    monkeypatch.setattr(translate, "get_engine", lambda name=None, timeout=None: engine)
    return translate.Translator(
        "echo",
        chain=["echo"],
        memory=translate.TermMemory(64),
        cross_page=CrossPageMemory(),
        use_cross_page=False,
        attempts=1,
        **kwargs,
    )


def test_placeholder_roundtrip_keeps_the_name_out_of_mt() -> None:
    glossary = Glossary([GlossaryEntry("アリス", "Алиса")])
    masked, mapping = glossary.mask("アリスは強い")
    assert "アリス" not in masked
    assert MASK_OPEN in masked
    assert len(mapping) == 1
    restored, missing = glossary.restore(f"MT({masked})", mapping)
    assert restored == "MT(Алисаは強い)"
    assert missing == []


def test_longer_terms_win_over_shorter_ones() -> None:
    glossary = Glossary([GlossaryEntry("ルフィ", "Луффи"), GlossaryEntry("モンキー・D・ルフィ", "Монки Д. Луффи")])
    masked, mapping = glossary.mask("モンキー・D・ルフィ")
    restored, _missing = glossary.restore(masked, mapping)
    assert restored == "Монки Д. Луффи"
    assert len(mapping) == 1


def test_case_sensitivity_flag() -> None:
    sensitive = Glossary([GlossaryEntry("Alice", "Алиса", True)])
    assert sensitive.direct("Alice") == "Алиса"
    assert sensitive.direct("alice") is None
    insensitive = Glossary([GlossaryEntry("Alice", "Алиса", False)])
    assert insensitive.direct("alice") == "Алиса"
    assert insensitive.direct("ALICE") == "Алиса"


def test_payload_shapes_are_accepted() -> None:
    from_mapping = Glossary.from_payload({"アリス": "Алиса"})
    assert from_mapping.direct("アリス") == "Алиса"
    from_list = Glossary.from_payload([{"source": "ボブ", "target": "Боб", "case_sensitive": True}])
    assert from_list.direct("ボブ") == "Боб"
    from_pairs = Glossary.from_payload([["キャット", "Кэт"]])
    assert from_pairs.direct("キャット") == "Кэт"
    assert len(Glossary.from_payload(None)) == 0
    assert len(Glossary.from_payload("nonsense")) == 0


def test_env_glossary_parser() -> None:
    assert parse_env_glossary("a=b,c=d").direct("a") == "b"
    assert parse_env_glossary('{"x": "y"}').direct("x") == "y"
    assert len(parse_env_glossary("")) == 0


def test_strip_tokens_removes_leftovers() -> None:
    text, count = strip_tokens(f"x{make_token(3)}y{make_token(12)}")
    assert count == 2 and text == "xy"
    assert strip_tokens("без токенов") == ("без токенов", 0)
    assert is_token(make_token(31))
    assert not is_token("plain")


def test_glossary_changes_the_translation(monkeypatch: pytest.MonkeyPatch) -> None:
    """Acceptance: the same text with and without a glossary translates differently."""
    engine = RecordingEngine()
    translator = _translator(monkeypatch, engine, glossary={"アリス": "Алиса"})
    with_glossary = asyncio.run(translator.translate(["アリスは強い"], "ja", "ru"))

    engine_plain = RecordingEngine()
    translator_plain = _translator(monkeypatch, engine_plain)
    without_glossary = asyncio.run(translator_plain.translate(["アリスは強い"], "ja", "ru"))

    assert with_glossary.translations != without_glossary.translations
    assert with_glossary.translations == ["MT(Алисаは強い)"]
    assert without_glossary.translations == ["MT(アリスは強い)"]

    # the provider never saw the name, only the placeholder token
    assert "アリス" not in engine.calls[0][0]
    assert MASK_OPEN in engine.calls[0][0]
    assert "アリス" in engine_plain.calls[0][0]

    # ... and the glossary is also visible to LLM engines as a term list
    assert engine.contexts is not None


def test_whole_block_glossary_hit_skips_mt(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = RecordingEngine()
    translator = _translator(monkeypatch, engine, glossary={"アリス": "Алиса"})
    result = asyncio.run(translator.translate(["アリス"], "ja", "ru"))
    assert result.translations == ["Алиса"]
    assert engine.calls == [], "a whole-block glossary hit must not call the provider"


def test_glossary_can_be_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    engine = RecordingEngine()
    translator = _translator(monkeypatch, engine, glossary={"アリス": "Алиса"}, glossary_enabled=False)
    result = asyncio.run(translator.translate(["アリス"], "ja", "ru"))
    assert result.translations == ["MT(アリス)"]
    assert engine.calls == [["アリス"]]


def test_lost_placeholder_is_reported_not_crashed(monkeypatch: pytest.MonkeyPatch) -> None:
    class DroppingEngine(RecordingEngine):
        async def translate_batch(self, texts, source_lang, target_lang, *, context=None, glossary=None):
            self.calls.append(list(texts))
            return ["переведено"]  # token dropped entirely

    engine = DroppingEngine()
    translator = _translator(monkeypatch, engine, glossary={"アリス": "Алиса"})
    result = asyncio.run(translator.translate(["アリスは強い"], "ja", "ru"))
    assert result.translations == ["переведено"]
    assert any("placeholder" in warning for warning in result.warnings)


# ---------------------------------------------------------------------------
# API surface
# ---------------------------------------------------------------------------
def test_translate_text_accepts_the_glossary_field(client) -> None:
    payload = {"texts": ["アリス"], "source_lang": "ja", "target_lang": "ru", "engine": "echo"}
    plain = client.post("/translate-text", json=payload).json()
    assert plain["translations"] == ["[ru] アリス"]

    enriched = client.post("/translate-text", json={**payload, "glossary": {"アリス": "Алиса"}}).json()
    assert enriched["translations"] == ["Алиса"]
    assert enriched["engine"] == "echo"


def test_translate_text_accepts_glossary_entries_with_case_flag(client) -> None:
    payload = {
        "texts": ["Alice"],
        "source_lang": "en",
        "target_lang": "ru",
        "engine": "echo",
        "glossary": [{"source": "Alice", "target": "Алиса", "case_sensitive": True}],
    }
    assert client.post("/translate-text", json=payload).json()["translations"] == ["Алиса"]
    payload["texts"] = ["alice"]
    assert client.post("/translate-text", json=payload).json()["translations"] == ["[ru] alice"]


def test_translate_page_accepts_the_glossary_field(client, synthetic_png) -> None:
    """The optional field is backwards compatible and really changes the result.

    The lite test install has no OCR engine, so every block carries the stub
    marker; a glossary entry for that marker proves the value travelled from the
    request into the translation stage.
    """
    import base64

    payload = {
        "image_base64": base64.b64encode(synthetic_png).decode("ascii"),
        "source_lang": "auto",
        "target_lang": "ru",
        "engine": "echo",
    }
    plain = client.post("/translate-page", json=payload).json()
    assert plain["blocks"] and all(
        block["translated_text"] == "[ru] [OCR unavailable]" for block in plain["blocks"]
    )

    body = client.post("/translate-page", json={**payload, "glossary": {"[OCR unavailable]": "Распознано"}}).json()
    assert body["blocks"], "the lite detector must still find blocks"
    assert all(block["translated_text"] == "Распознано" for block in body["blocks"]), body["blocks"]


def test_glossary_changes_the_cache_key(client, synthetic_png) -> None:
    import base64

    base = {
        "image_base64": base64.b64encode(synthetic_png).decode("ascii"),
        "source_lang": "auto",
        "target_lang": "ru",
        "engine": "echo",
    }
    first = client.post("/translate-page", json={**base, "glossary": {"a": "b"}}).json()
    second = client.post("/translate-page", json={**base, "glossary": {"c": "d"}}).json()
    assert first["page_hash"] != second["page_hash"], "different glossaries must not share a cache entry"


def test_multipart_carries_the_glossary_as_json(client, synthetic_png) -> None:
    """The multipart path accepts ``glossary`` as a JSON string (and ignores junk)."""
    import json

    response = client.post(
        "/translate-page",
        files={"file": ("page.png", synthetic_png, "image/png")},
        data={
            "target_lang": "ru",
            "engine": "echo",
            "title_id": "title-7",
            "context": "школьная история",
            "inpaint_mode": "opencv",
            "glossary": json.dumps([{"source": "[OCR unavailable]", "target": "Распознано"}]),
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert all(block["translated_text"] == "Распознано" for block in body["blocks"]), body["blocks"]

    broken = client.post(
        "/translate-page",
        files={"file": ("page.png", synthetic_png, "image/png")},
        data={"target_lang": "ru", "engine": "echo", "glossary": "{not json"},
    )
    assert broken.status_code == 200, "a malformed glossary must be ignored, not fatal"
