"""MangaFlow translation worker.

The package is import-safe with only Pillow + numpy installed: the API layer
(``worker.main``, ``worker.config``) needs FastAPI/pydantic-settings, but the
computer-vision stages under ``worker.stages`` never import them, so the whole
detect -> ocr -> translate -> render pipeline can be exercised on a laptop with
zero ML dependencies.
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "1.0.0"
