"""CV stages: detect -> ocr -> translate -> render.

Every stage is importable with only Pillow + numpy present; heavy backends
(ultralytics, manga-ocr, paddleocr, tesseract, httpx, tenacity) are imported
lazily inside functions and each stage has a dependency-free fallback.
"""

from __future__ import annotations

__all__ = ["detect", "ocr", "render", "translate"]
