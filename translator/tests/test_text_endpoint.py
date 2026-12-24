"""``POST /translate-text`` with the offline echo engine."""

from __future__ import annotations

import pytest

from worker.stages import translate


@pytest.fixture(autouse=True)
def clean_term_memory():
    translate.GLOBAL_MEMORY.clear()
    yield
    translate.GLOBAL_MEMORY.clear()


def test_echo_roundtrip(client) -> None:
    response = client.post(
        "/translate-text",
        json={"texts": ["こんにちは", "Привет"], "source_lang": "ja", "target_lang": "ru", "engine": "echo"},
    )
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {"translations", "engine", "cached"}
    assert body["engine"] == "echo"
    assert body["translations"] == ["[ru] こんにちは", "[ru] Привет"]
    assert body["cached"] == [False, False]


def test_default_engine_comes_from_the_env(client, api_env) -> None:
    """``api_env`` sets MANGAFLOW_MT_ENGINE=echo before the app starts."""
    assert api_env["MANGAFLOW_MT_ENGINE"] == "echo"
    response = client.post("/translate-text", json={"texts": ["тест"]})
    assert response.status_code == 200
    assert response.json()["engine"] == "echo"


def test_repeat_call_hits_the_term_memory(client) -> None:
    payload = {"texts": ["Уникальная строка один"], "source_lang": "ru", "target_lang": "ru", "engine": "echo"}
    first = client.post("/translate-text", json=payload).json()
    second = client.post("/translate-text", json=payload).json()
    assert first["cached"] == [False]
    assert second["cached"] == [True]
    assert first["translations"] == second["translations"] == ["[ru] Уникальная строка один"]


def test_duplicate_strings_are_translated_once(client) -> None:
    payload = {"texts": ["Повтор", "Повтор", "Повтор"], "target_lang": "ru", "engine": "echo"}
    body = client.post("/translate-text", json=payload).json()
    assert body["translations"] == ["[ru] Повтор"] * 3
    assert body["cached"] == [False, False, False]


def test_batching_handles_more_than_one_chunk(client) -> None:
    texts = [f"строка номер {index}" for index in range(120)]
    body = client.post(
        "/translate-text",
        json={"texts": texts, "source_lang": "ru", "target_lang": "ru", "engine": "echo"},
    ).json()
    assert len(body["translations"]) == 120
    assert body["translations"][0] == "[ru] строка номер 0"
    assert body["translations"][-1] == "[ru] строка номер 119"


def test_empty_texts_rejected(client) -> None:
    response = client.post("/translate-text", json={"texts": [], "target_lang": "ru"})
    assert response.status_code == 400
    assert "no texts provided" in response.json()["detail"]


def test_too_many_texts_rejected(client) -> None:
    response = client.post("/translate-text", json={"texts": ["x"] * 201, "target_lang": "ru"})
    assert response.status_code == 400
    assert "too many texts" in response.json()["detail"]


def test_unsupported_target_language_rejected(client) -> None:
    response = client.post("/translate-text", json={"texts": ["x"], "target_lang": "tlh"})
    assert response.status_code == 400
    assert "unsupported target language" in response.json()["detail"]


def test_unsupported_engine_rejected(client) -> None:
    response = client.post("/translate-text", json={"texts": ["x"], "target_lang": "ru", "engine": "deepl"})
    assert response.status_code == 400
    assert "unsupported engine" in response.json()["detail"]


def test_unconfigured_engine_reports_400(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("MANGAFLOW_YANDEX_API_KEY", raising=False)
    monkeypatch.delenv("MANGAFLOW_YANDEX_FOLDER_ID", raising=False)
    response = client.post("/translate-text", json={"texts": ["x"], "target_lang": "ru", "engine": "yandex"})
    assert response.status_code == 400
    assert "not configured" in response.json()["detail"]


def test_engine_failure_degrades_to_source_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """A permanent engine error must never raise -- the source text comes back."""
    import asyncio

    async def boom(*args, **kwargs):
        raise translate.PermanentTranslateError("boom")

    engine = translate.EchoEngine()
    monkeypatch.setattr(engine, "translate_batch", boom)
    monkeypatch.setattr(translate, "get_engine", lambda name=None, timeout=None: engine)
    translator = translate.Translator("echo", memory=translate.TermMemory(8))
    result = asyncio.run(translator.translate(["Привет"], "ru", "ru"))
    assert result.translations == ["Привет"]
    assert result.warnings and "kept the source text" in result.warnings[0]


def test_chunking_respects_limits() -> None:
    chunks = translate.chunk_texts(["a" * 30] * 10, max_items=3, max_chars=1000)
    assert [len(chunk) for chunk in chunks] == [3, 3, 3, 1]
    chunks = translate.chunk_texts(["a" * 60, "b" * 60, "c"], max_items=50, max_chars=100)
    assert [len(chunk) for chunk in chunks] == [1, 2]
    assert chunks[1][1][1] == "c"
