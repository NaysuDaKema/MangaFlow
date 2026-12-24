"""Contract parity gate: ``docs/CONTRACTS.md`` section 1 vs the real route table, and
section 5 vs the ORM ``__tablename__`` set.

The contract is the single source of truth (and is read-only), so the cheapest way to
notice that an endpoint or a table silently disappeared is to parse the document and
compare it with the application. Path parameters are compared by position, not by name
(``/dedup/candidates/{id}/resolve`` == ``/dedup/candidates/{candidate_id}/resolve``),
because parameter names are not part of the wire contract.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from app.core.config import Settings
from app.db.base import Base
from app.main import create_app

BACKEND_DIR = Path(__file__).resolve().parents[1]
CONTRACTS = BACKEND_DIR.parent / "docs" / "CONTRACTS.md"

#: Documented as living on the translation worker (port 8100), not on this backend.
NON_BACKEND_PATHS = {"/golden/report"}

#: Prefix the API is mounted under (``docs/CONTRACTS.md`` section 0).
API_PREFIX = "/api/v1"

_METHODS = ("GET", "POST", "PUT", "PATCH", "DELETE")
_PARAM_RE = re.compile(r"\{[^}]*\}")


def _section(text: str, start_heading: str, end_heading: str) -> str:
    """Slice a document between two headings."""
    start = text.index(start_heading)
    end = text.index(end_heading, start)
    return text[start:end]


def _normalize(path: str) -> str:
    """Replace every path parameter with ``{}`` so names do not matter."""
    return _PARAM_RE.sub("{}", path)


@dataclass
class ContractSurface:
    """Endpoints of section 1, split by how precisely the contract names them."""

    #: Fully named ``(METHOD, path)`` pairs - checked exactly.
    strict: set[tuple[str, str]] = field(default_factory=set)
    #: ``(METHOD, path prefix)`` pairs from shorthand rows such as
    #: "`/library/bookmarks` · POST · DELETE", where the contract does not spell out the
    #: item path (``/library/bookmarks/{chapter_id}``). At least one route with the
    #: method must exist below the prefix.
    family: set[tuple[str, str]] = field(default_factory=set)


def parse_contract_endpoints(text: str | None = None) -> ContractSurface:
    """Every endpoint of ``docs/CONTRACTS.md`` section 1."""
    document = text if text is not None else CONTRACTS.read_text("utf-8")
    section = _section(document, "## 1. Карта эндпоинтов", "\n## 2. Модели")
    surface = ContractSurface()
    for line in section.splitlines():
        if not line.startswith("|"):
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) < 2:
            continue
        method_cell, path_cell = cells[0], cells[1]
        primary = [verb for verb in _METHODS if re.search(rf"\b{verb}\b", method_cell)]
        if not primary:
            continue
        tokens = [
            token for token in re.findall(r"`([^`]+)`", path_cell) if token.startswith("/")
        ]
        if not tokens:
            continue
        base, *suffixes = tokens
        if base in NON_BACKEND_PATHS:
            continue
        for method in primary:
            surface.strict.add((method, base))
        # "`/plugins/{id}/enable` · `/disable`" -> /plugins/{id}/disable
        parent = base.rsplit("/", 1)[0]
        for suffix in suffixes:
            if "/" in suffix[1:]:  # a full path, not a suffix of the base
                for method in primary:
                    surface.strict.add((method, suffix))
            else:
                for method in primary:
                    surface.strict.add((method, f"{parent}{suffix}"))
        # Bare verbs in the path column ("· POST · DELETE"). When the named path already
        # carries a parameter it *is* the complete resource ("/library/settings/
        # per-series/{title_id} · PUT"), so the pair is exact. On a bare collection path
        # ("/library/bookmarks · POST · DELETE") the contract does not spell out the item
        # path, so only the family (prefix) is required.
        bare = [
            verb
            for verb in _METHODS
            if verb not in primary and re.search(rf"·\s*{verb}\b", path_cell)
        ]
        for method in bare:
            if "{" in base:
                surface.strict.add((method, base))
            else:
                surface.family.add((method, base))
    return surface


def parse_contract_tables(text: str | None = None) -> set[str]:
    """Every table name declared in ``docs/CONTRACTS.md`` section 5."""
    document = text if text is not None else CONTRACTS.read_text("utf-8")
    section = _section(document, "## 5. Схема БД", "\n## 6. Update worker")
    return {
        match.group(1)
        for match in re.finditer(r"^([a-z_]+)\(", section, flags=re.MULTILINE)
    }


def app_routes() -> set[tuple[str, str]]:
    """``(METHOD, path)`` pairs exposed by the application factory."""
    app = create_app(Settings(env="test", host="127.0.0.1"))
    return {
        (method, _normalize(route.path))
        for route in app.routes
        for method in (getattr(route, "methods", None) or set())
    }


def test_every_contract_endpoint_is_mounted() -> None:
    """Section 1: nothing that the contract promises is missing from the app."""
    surface = parse_contract_endpoints()
    assert surface.strict, "the contract parser found no endpoints - check the layout"
    routes = app_routes()
    missing = sorted(
        (method, path)
        for method, path in surface.strict
        if (method, _normalize(f"{API_PREFIX}{path}")) not in routes
    )
    assert not missing, f"endpoints missing from the app: {missing}"
    orphan_families = sorted(
        (method, prefix)
        for method, prefix in surface.family
        if not any(
            route_method == method and route_path.startswith(f"{API_PREFIX}{prefix}")
            for route_method, route_path in routes
        )
    )
    assert not orphan_families, f"collection endpoints missing: {orphan_families}"


def test_every_contract_table_is_modelled() -> None:
    """Section 5: every table of the schema is declared by a mapper."""
    expected = parse_contract_tables()
    assert expected, "the contract parser found no tables - check the document layout"
    declared = set(Base.metadata.tables)
    missing = sorted(expected - declared)
    assert not missing, f"tables missing from the models: {missing}"


def test_parsers_see_the_documented_surface() -> None:
    """Guard against a silent parser regression (the gate must stay meaningful)."""
    surface = parse_contract_endpoints()
    tables = parse_contract_tables()
    assert len(surface.strict) >= 50, sorted(surface.strict)
    assert len(tables) >= 24, sorted(tables)
    assert ("GET", "/titles/{title_id}/similar") in surface.strict
    assert ("PUT", "/library/settings/per-series/{title_id}") in surface.strict
    assert ("PUT", "/titles/{title_id}/glossary") in surface.strict
    assert ("POST", "/plugins/{id}/disable") in surface.strict
    assert ("DELETE", "/library/bookmarks") in surface.family
    assert "reader_settings_per_series" in tables
    assert "secrets" in tables
    assert all(path != "/golden/report" for _, path in surface.strict)
