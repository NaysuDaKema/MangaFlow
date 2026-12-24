"""MT chain fallback (D-04): order, 5xx/timeout/quota failover and warnings."""

from __future__ import annotations

import asyncio

import pytest

from worker.context import CrossPageMemory
from worker.stages import translate


class RecordingEngine:
    """Engine double that records the batches it received."""

    def __init__(self, name: str, *, prefix: str = "MT") -> None:
        self.name = name
        self.prefix = prefix
        self.calls: list[list[str]] = []
        self.available_flag = True

    def available(self) -> bool:
        return self.available_flag

    async def translate_batch(self, texts, source_lang, target_lang, *, context=None, glossary=None):
        self.calls.append(list(texts))
        return [f"{self.prefix}({text})" for text in texts]


class FailingEngine(RecordingEngine):
    """Engine double that always fails with the given error."""

    def __init__(self, name: str, error: Exception) -> None:
        super().__init__(name)
        self.error = error

    async def translate_batch(self, texts, source_lang, target_lang, *, context=None, glossary=None):
        self.calls.append(list(texts))
        raise self.error


def _install(monkeypatch: pytest.MonkeyPatch, engines: dict[str, translate.TranslationEngine]) -> None:
    monkeypatch.setattr(translate, "get_engine", lambda name=None, timeout=None: engines[str(name)])


def _translator(engine: str, chain: list[str] | None = None, **kwargs) -> translate.Translator:
    return translate.Translator(
        engine,
        chain=chain,
        memory=translate.TermMemory(64),
        cross_page=CrossPageMemory(),
        use_cross_page=False,
        attempts=1,
        **kwargs,
    )


def test_chain_order_follows_the_configured_list(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANGAFLOW_MT_CHAIN", "libre,ollama")
    assert translate.resolve_chain("yandex") == ["yandex", "libre", "ollama"]
    monkeypatch.setenv("MANGAFLOW_MT_CHAIN", "yandex,google,libre,ollama")
    assert translate.resolve_chain(None, "google") == ["google", "yandex", "libre", "ollama"]


def test_echo_is_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    """The offline engine never falls back into a provider (and vice versa)."""
    monkeypatch.setenv("MANGAFLOW_MT_CHAIN", "yandex,google,libre,ollama")
    assert translate.resolve_chain("echo") == ["echo"]
    monkeypatch.setenv("MANGAFLOW_MT_CHAIN", "echo,yandex")
    assert translate.resolve_chain("yandex") == ["yandex"]


def test_yandex_503_falls_back_to_google(monkeypatch: pytest.MonkeyPatch) -> None:
    """Acceptance: a 503 from the primary engine moves the page to the next one."""
    yandex = FailingEngine("yandex", translate.TransientTranslateError("yandex returned HTTP 503"))
    google = RecordingEngine("google", prefix="google")
    _install(monkeypatch, {"yandex": yandex, "google": google})

    result = asyncio.run(
        _translator("yandex", ["yandex", "google", "libre", "ollama"]).translate(["こんにちは"], "ja", "ru")
    )

    assert result.engine == "google"
    assert result.fallback is True
    assert result.translations == ["google(こんにちは)"]
    assert yandex.calls == [["こんにちは"]]
    assert len(google.calls) == 1
    joined = " | ".join(result.warnings)
    assert "yandex" in joined and "503" in joined and "google" in joined, joined
    assert any("engine 'google' was used for this page" in warning for warning in result.warnings)


def test_timeout_and_quota_also_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    for error in (
        translate.TransientTranslateError("yandex request timed out"),
        translate.TransientTranslateError("yandex rate limited (429)"),
        translate.PermanentTranslateError("yandex returned HTTP 403: quota exceeded"),
    ):
        yandex = FailingEngine("yandex", error)
        google = RecordingEngine("google", prefix="google")
        _install(monkeypatch, {"yandex": yandex, "google": google})
        result = asyncio.run(
            _translator("yandex", ["yandex", "google", "libre", "ollama"]).translate(["тест"], "ru", "ru")
        )
        assert result.engine == "google", error


def test_exhausted_chain_keeps_the_source_text(monkeypatch: pytest.MonkeyPatch) -> None:
    engines = {
        name: FailingEngine(name, translate.TransientTranslateError(f"{name} returned HTTP 503"))
        for name in ("yandex", "google", "libre", "ollama")
    }
    _install(monkeypatch, engines)

    result = asyncio.run(
        _translator("yandex", ["yandex", "google", "libre", "ollama"]).translate(["こんにちは"], "ja", "ru")
    )

    assert result.translations == ["こんにちは"]
    assert any("kept the source text" in warning for warning in result.warnings)
    assert all(len(engine.calls) == 1 for engine in engines.values())


def test_unavailable_member_is_skipped_with_a_warning(monkeypatch: pytest.MonkeyPatch) -> None:
    yandex = FailingEngine("yandex", translate.TransientTranslateError("yandex returned HTTP 503"))
    google = RecordingEngine("google", prefix="google")
    google.available_flag = False
    libre = RecordingEngine("libre", prefix="libre")
    _install(monkeypatch, {"yandex": yandex, "google": google, "libre": libre})

    result = asyncio.run(
        _translator("yandex", ["yandex", "google", "libre"]).translate(["тест"], "ru", "ru")
    )

    assert result.engine == "libre"
    assert any("'google' is not configured" in warning for warning in result.warnings)
    assert google.calls == [], "an unavailable engine must not be called"


def test_unconfigured_primary_engine_is_a_configuration_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """v1 contract kept: a missing credential is a clear 400, not a silent failover."""
    yandex = RecordingEngine("yandex")
    yandex.available_flag = False
    google = RecordingEngine("google")
    _install(monkeypatch, {"yandex": yandex, "google": google})

    with pytest.raises(translate.EngineNotConfigured) as excinfo:
        asyncio.run(_translator("yandex", ["yandex", "google"]).translate(["тест"], "ru", "ru"))
    assert "not configured" in str(excinfo.value)


def test_second_chunk_goes_straight_to_the_working_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    yandex = FailingEngine("yandex", translate.TransientTranslateError("yandex returned HTTP 500"))
    google = RecordingEngine("google", prefix="google")
    _install(monkeypatch, {"yandex": yandex, "google": google})

    translator = _translator("yandex", ["yandex", "google"], batch_items=1)
    result = asyncio.run(translator.translate(["один", "два", "три"], "ru", "ru"))

    assert result.engine == "google"
    assert len(yandex.calls) == 1, "the broken provider must not be retried for every chunk"
    assert len(google.calls) == 3
    assert result.translations == ["google(один)", "google(два)", "google(три)"]
