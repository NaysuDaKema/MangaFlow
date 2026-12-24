"""MangaFlow backend application package.

The public entry point is :func:`app.main.create_app`, which builds the FastAPI
application served by ``run.py`` (``uvicorn app.main:app``).
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
