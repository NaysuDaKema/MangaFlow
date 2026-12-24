"""Контракт «клиент ↔ бэкенд»: пути клиента обязаны существовать на сервере.

Зачем этот тест. `client/test/endpoints_test.dart` проверяет строки, которые сам
же и объявляет, поэтому расхождение с сервером он заметить не может. Именно так
в клиенте жили `/title/{id}` и `/chapter/{id}` вместо `/titles/{id}` и
`/chapters/{id}`: карточка тайтла и главы получали 404, а интерфейс показывал
«Запрашиваемые данные не найдены». CI при этом был полностью зелёным.

Здесь фикстура `client/test/fixtures/backend_routes.json` сверяется с реальной
таблицей маршрутов FastAPI. Вместе с `endpoint_contract_test.dart` это
замыкает цепочку: приложение → фикстура → пути клиента.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
FIXTURE = REPO_ROOT / "client" / "test" / "fixtures" / "backend_routes.json"
ENDPOINTS_DART = REPO_ROOT / "client" / "lib" / "core" / "network" / "endpoints.dart"

_PARAM = re.compile(r"\{[^}]+\}")


def _normalise(path: str) -> str:
    return _PARAM.sub("{}", path)


@pytest.fixture(scope="module")
def app_routes() -> set[str]:
    from app.main import app

    return {route.path for route in app.routes if getattr(route, "path", None)}


def test_fixture_exists_and_matches_the_app(app_routes: set[str]) -> None:
    """Фикстура — снимок маршрутов приложения; если она отстала, тест падает."""
    assert FIXTURE.is_file(), f"нет фикстуры {FIXTURE}"

    recorded = set(json.loads(FIXTURE.read_text(encoding="utf-8"))["paths"])
    missing = sorted(app_routes - recorded)
    extra = sorted(recorded - app_routes)

    assert not missing, (
        "В приложении появились маршруты, которых нет в фикстуре — "
        f"перегенерируйте client/test/fixtures/backend_routes.json: {missing}"
    )
    assert not extra, (
        "В фикстуре есть маршруты, которых больше нет в приложении — "
        f"перегенерируйте client/test/fixtures/backend_routes.json: {extra}"
    )


def test_endpoints_dart_has_no_stale_singular_paths() -> None:
    """Прямая страховка от возврата `/title/` и `/chapter/` в единственном числе.

    Проверка намеренно текстовая: она срабатывает даже если кто-то поправит
    только константу, не тронув фикстуру.
    """
    source = ENDPOINTS_DART.read_text(encoding="utf-8")
    offenders = [
        line.strip()
        for line in source.splitlines()
        if re.search(r"['\"]/(title|chapter)/", line)
    ]
    assert not offenders, (
        "В endpoints.dart вернулись пути в единственном числе; контракт "
        f"(docs/CONTRACTS.md §1.6) требует /titles/ и /chapters/: {offenders}"
    )


def test_translate_image_path_has_no_extra_segment() -> None:
    source = ENDPOINTS_DART.read_text(encoding="utf-8")
    assert "/translate/image/" not in source, (
        "GET PNG перевода объявлен как /translate/{page_hash}, без сегмента image"
    )
