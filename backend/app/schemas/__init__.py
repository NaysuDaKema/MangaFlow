"""Pydantic response/request models, one module per API area.

Imported directly (``from app.schemas.catalog import TitleCard``) so that no import
cycle is created between schemas and services.
"""

from __future__ import annotations

__all__: list[str] = []
