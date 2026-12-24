"""``GET /health`` and the frozen environment contract (docs/API.md section 11)."""

from __future__ import annotations

import pytest

from worker.config import ENGINE_NAMES, Settings
from worker.stages import detect, ocr, render, translate

#: The six keys frozen by ``docs/API.md`` (v1).  v2 adds an *additive* ``golden``
#: section (the last ``python -m worker.golden`` summary) -- the backend keeps
#: reading the original six, so nothing breaks.
HEALTH_KEYS = {"status", "version", "device", "models", "engines", "fonts"}
HEALTH_V2_KEYS = HEALTH_KEYS | {"golden"}

#: Every variable from docs/API.md section 11 -> the Settings attribute it feeds.
SECTION_11_ENV: dict[str, tuple[str, str]] = {
    "MANGAFLOW_WORKER_PORT": ("worker_port", "8123"),
    "MANGAFLOW_DEVICE": ("device", "cuda"),
    "MANGAFLOW_DETECTOR_WEIGHTS": ("detector_weights", "models/custom.pt"),
    "MANGAFLOW_OCR_JA_BACKEND": ("ocr_ja_backend", "stub"),
    "MANGAFLOW_OCR_CJK_BACKEND": ("ocr_cjk_backend", "stub"),
    "MANGAFLOW_MT_ENGINE": ("mt_engine", "libre"),
    "MANGAFLOW_YANDEX_API_KEY": ("yandex_api_key", "yandex-key"),
    "MANGAFLOW_YANDEX_FOLDER_ID": ("yandex_folder_id", "folder-id"),
    "MANGAFLOW_GOOGLE_API_KEY": ("google_api_key", "google-key"),
    "MANGAFLOW_LIBRETRANSLATE_URL": ("libretranslate_url", "http://libre.test:5000"),
    "MANGAFLOW_OLLAMA_URL": ("ollama_url", "http://ollama.test:11434"),
    "MANGAFLOW_OLLAMA_MODEL": ("ollama_model", "llama3.1:8b"),
    "MANGAFLOW_FONT_PATH": ("font_path", "fonts/DejaVuSans.ttf"),
    "MANGAFLOW_CACHE_DIR": ("cache_dir", "./data/test-cache"),
}


def test_health_matches_contract(client) -> None:
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert set(body) == HEALTH_V2_KEYS
    assert HEALTH_KEYS.issubset(body), "the six frozen contract keys must still be present"
    assert body["status"] == "ok"
    assert body["version"] == "1.0.0"
    assert body["device"] in {"auto", "cpu", "cuda"}
    assert set(body["models"]) == {"detector", "ocr_ja", "ocr_cjk"}
    assert all(isinstance(value, bool) for value in body["models"].values())
    assert isinstance(body["engines"], list) and "echo" in body["engines"]
    assert set(body["engines"]) <= set(ENGINE_NAMES)
    assert isinstance(body["fonts"], list) and body["fonts"]
    # ``golden`` is ``None`` until a golden run happens in this workspace.
    assert body["golden"] is None or isinstance(body["golden"], dict)


def test_health_reports_font_fallback_on_this_host(client) -> None:
    """The lite install falls back to a system Cyrillic font."""
    fonts = client.get("/health").json()["fonts"]
    assert fonts, "at least one Cyrillic-capable font must be discoverable"
    assert all(name.lower().endswith((".ttf", ".otf", ".ttc")) for name in fonts)


def test_every_section_11_env_var_is_honoured(monkeypatch: pytest.MonkeyPatch) -> None:
    for key, (_attribute, value) in SECTION_11_ENV.items():
        monkeypatch.setenv(key, value)
    settings = Settings()
    for key, (attribute, value) in SECTION_11_ENV.items():
        actual = getattr(settings, attribute)
        if attribute in {"worker_port"}:
            assert actual == int(value), key
        else:
            assert str(actual) == value, key


def test_stages_read_the_same_env_names(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    """The CV/MT stages honour section 11 without importing Settings."""
    monkeypatch.setenv("MANGAFLOW_DETECTOR_WEIGHTS", "models/custom.pt")
    monkeypatch.setenv("MANGAFLOW_DEVICE", "cuda")
    monkeypatch.setenv("MANGAFLOW_LIBRETRANSLATE_URL", "http://libre.test:5000")
    monkeypatch.setenv("MANGAFLOW_OLLAMA_URL", "http://ollama.test:11434")
    monkeypatch.setenv("MANGAFLOW_OLLAMA_MODEL", "llama3.1:8b")
    monkeypatch.setenv("MANGAFLOW_FONT_PATH", str(tmp_path / "MyFont.ttf"))
    monkeypatch.setenv("MANGAFLOW_OCR_JA_BACKEND", "stub")

    assert detect.weights_path().name == "custom.pt"
    assert detect.resolve_device() == "cuda"
    assert translate.get_engine("libre").url == "http://libre.test:5000"
    ollama = translate.get_engine("ollama")
    assert ollama.url == "http://ollama.test:11434" and ollama.model == "llama3.1:8b"
    assert render.font_candidates()[0] == str(tmp_path / "MyFont.ttf")
    assert "stub" in ocr.configured_backend_chain("ja")


def test_health_reports_real_model_availability(client, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ocr, "manga_ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "paddle_available", lambda: True)
    body = client.get("/health").json()
    assert body["models"]["ocr_ja"] is True and body["models"]["ocr_cjk"] is True

    monkeypatch.setattr(ocr, "manga_ocr_available", lambda: False)
    monkeypatch.setattr(ocr, "paddle_available", lambda: False)
    body = client.get("/health").json()
    assert body["models"]["ocr_ja"] is False and body["models"]["ocr_cjk"] is False


def test_device_env_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANGAFLOW_DEVICE", "quantum")
    assert Settings().device == "auto"
    monkeypatch.setenv("MANGAFLOW_MT_ENGINE", "nope")
    assert Settings().mt_engine == "echo"
    monkeypatch.setenv("MANGAFLOW_MT_ENGINE", "echo")
    monkeypatch.setenv("MANGAFLOW_DEVICE", "cpu")
    assert Settings().device == "cpu"


def test_env_file_example_covers_section_11() -> None:
    """``.env.example`` must document every variable the contract freezes."""
    example = (render.FONT_SEARCH_ROOT.parent / ".env.example").read_text(encoding="utf-8")
    for key in SECTION_11_ENV:
        assert key in example, f"{key} missing from translator/.env.example"
