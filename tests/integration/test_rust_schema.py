"""Паритет схемы: Rust-миграция против Python-моделей.

Зачем. SQLx-миграции для Rust-бэкенда сгенерированы из SQLAlchemy-метаданных, но
сгенерированный файл живёт своей жизнью: кто-то поправит модель и забудет
перегенерировать SQL, и Rust-бэкенд начнёт работать со старой схемой. Ошибка
проявится не на сборке, а в проде на конкретном запросе.

Тест сверяет и НАБОР таблиц, и НАБОР колонок каждой таблицы. Плюс фиксирует, что
в схему не просочились таблицы-легаси v1.
"""

from __future__ import annotations

import pathlib
import re
import sys

import pytest

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
MIGRATION = REPO_ROOT / "rust" / "migrations" / "0001_initial.sql"

#: Таблицы контракта v2 — ровно те, что перечислены в docs/CONTRACTS.md.
CONTRACT_TABLES: tuple[str, ...] = (
    "titles",
    "chapters",
    "pages_cache",
    "users_local",
    "library",
    "history",
    "bookmarks",
    "subscriptions",
    "known_titles",
    "known_chapters",
    "sync_state",
    "plugins",
    "translations_cache",
    "source_settings",
    "dedup_candidates",
    "title_merges",
    "update_jobs",
    "update_events",
    "job_locks",
    "sync_devices",
    "sync_conflicts",
    "sync_log",
    "plugin_configs",
    "plugin_audit",
    "secrets",
    "glossaries",
    "reader_settings_per_series",
)

#: Легаси v1: их роль перешла к library/bookmarks/subscriptions.
LEGACY_TABLES: tuple[str, ...] = (
    "cached_chapters",
    "cached_titles",
    "downloads",
    "favorites",
    "profiles",
    "settings",
    "source_configs",
    "translation_cache",
)

#: Слова, начинающие строку внутри CREATE TABLE, но не являющиеся колонкой.
#:
#: `KEY` и `INDEX` здесь СОЗНАТЕЛЬНО отсутствуют: в MySQL `KEY idx (col)` —
#: табличное ограничение, но в Postgres-варианте такая строка невозможна, зато
#: `key VARCHAR(...)` — совершенно законное имя колонки (есть в sync_state,
#: secrets, plugin_configs и ещё двух таблицах). Со слепым списком парсер
#: «терял» эти колонки и выдавал ложное расхождение схемы.
_CONSTRAINT_KEYWORDS = {
    "PRIMARY",
    "FOREIGN",
    "UNIQUE",
    "CHECK",
    "CONSTRAINT",
    "EXCLUDE",
}


def _strip_sql_comments(sql: str) -> str:
    return "\n".join(line for line in sql.splitlines() if not line.strip().startswith("--"))


def _create_table_blocks(sql: str) -> dict[str, str]:
    """Тело каждого CREATE TABLE: имя -> текст в скобках."""
    body = _strip_sql_comments(sql)
    blocks: dict[str, str] = {}
    for match in re.finditer(r"CREATE TABLE\s+(\w+)\s*\(", body, flags=re.IGNORECASE):
        name = match.group(1)
        depth = 1
        index = match.end()
        while index < len(body) and depth > 0:
            if body[index] == "(":
                depth += 1
            elif body[index] == ")":
                depth -= 1
            index += 1
        blocks[name] = body[match.end() : index - 1]
    return blocks


def _columns_of(block: str) -> set[str]:
    """Колонки из тела CREATE TABLE, без табличных ограничений и индексов."""
    columns: set[str] = set()
    for line in block.splitlines():
        stripped = line.strip().rstrip(",")
        if not stripped:
            continue
        token = stripped.split()[0].strip('"')
        if token.upper() in _CONSTRAINT_KEYWORDS:
            continue
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token):
            continue
        columns.add(token)
    return columns


@pytest.fixture(scope="module")
def migration_sql() -> str:
    assert MIGRATION.is_file(), f"нет миграции {MIGRATION}"
    return MIGRATION.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def python_tables() -> dict[str, set[str]]:
    """Таблицы и колонки из Python-моделей — эталон."""
    sys.path.insert(0, str(REPO_ROOT / "backend"))
    from app.db.base import Base
    import app.db.models  # noqa: F401  — v1-модели нужны для bookmarks/history
    import app.db.models_v2  # noqa: F401

    return {name: {column.name for column in table.columns} for name, table in Base.metadata.tables.items()}


def test_migration_declares_exactly_the_contract_tables(migration_sql: str) -> None:
    declared = set(_create_table_blocks(migration_sql))
    expected = set(CONTRACT_TABLES)

    assert declared == expected, (
        f"лишние: {sorted(declared - expected)}; "
        f"отсутствуют: {sorted(expected - declared)}"
    )
    assert len(declared) == 27, "контракт v2 — ровно 27 таблиц"


def test_legacy_tables_are_not_smuggled_in(migration_sql: str) -> None:
    declared = set(_create_table_blocks(migration_sql))
    leaked = declared & set(LEGACY_TABLES)
    assert not leaked, f"в схему v2 просочились таблицы-легаси: {sorted(leaked)}"


def test_every_contract_table_exists_in_python_models(python_tables: dict[str, set[str]]) -> None:
    missing = [name for name in CONTRACT_TABLES if name not in python_tables]
    assert not missing, f"таблицы контракта не найдены в Python-моделях: {missing}"


def test_columns_match_python_models(
    migration_sql: str, python_tables: dict[str, set[str]]
) -> None:
    """Ключевая проверка: Rust-схема и модели не должны разойтись по колонкам."""
    blocks = _create_table_blocks(migration_sql)
    mismatches: list[str] = []

    for name in CONTRACT_TABLES:
        sql_columns = _columns_of(blocks[name])
        model_columns = python_tables[name]
        if sql_columns != model_columns:
            only_sql = sorted(sql_columns - model_columns)
            only_model = sorted(model_columns - sql_columns)
            mismatches.append(f"{name}: только в SQL {only_sql}, только в моделях {only_model}")

    assert not mismatches, "схема разошлась с моделями:\n  " + "\n  ".join(mismatches)
