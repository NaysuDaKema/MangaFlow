"""OCR stage.

Language routing (all heavy backends imported lazily):

===========  ==========================================================
``ja``       Manga-OCR (``manga_ocr``), else PaddleOCR ``japan``,
             else Tesseract ``jpn``, else the stub
``zh``/``ko`` PaddleOCR (``ch`` / ``korean``), else Tesseract
             (``chi_sim`` / ``kor``), else the stub
other        Tesseract, else the stub
===========  ==========================================================

The stub never raises: it returns ``"[OCR unavailable]"`` and pushes a warning,
which keeps ``/translate-page`` alive (and testable) on a laptop with no OCR
engine at all.  Backend choice is overridable with
``MANGAFLOW_OCR_JA_BACKEND`` / ``MANGAFLOW_OCR_CJK_BACKEND``.

Crops are padded, grayscaled and upscaled when small; the language of every
crop is re-detected from the recognised text (a Japanese page may contain an
English sound effect) and the crop is re-OCR'd with the matching backend.
"""

from __future__ import annotations

import logging
import os
import re
import threading
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from typing import Any

from PIL import Image

from .. import languages
from .detect import Block

log = logging.getLogger("mangaflow.worker.stages.ocr")

STUB_TEXT = "[OCR unavailable]"
DEFAULT_JA_BACKENDS = ("manga_ocr", "paddle", "tesseract", "stub")
DEFAULT_CJK_BACKENDS = ("paddle", "tesseract", "stub")
_CJK_LANGS = ("ja", "zh", "ko")

_CJK_SPACE_RE = re.compile(
    r"(?<=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7a3])\s+(?=[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7a3])"
)
_WS_RE = re.compile(r"[ \t\u3000]+")

_LOCK = threading.RLock()
_MODELS: dict[str, Any] = {}
_TESSERACT_STATE: dict[str, bool] = {}


@dataclass
class OcrOutcome:
    blocks: list[Block]
    backend: str
    page_lang: str = "auto"
    warnings: list[str] = field(default_factory=list)
    availability: dict[str, bool] = field(default_factory=dict)


# ---------------------------------------------------------------------------
# backend availability / discovery
# ---------------------------------------------------------------------------
def _importable(module: str) -> bool:
    try:
        __import__(module)
        return True
    except Exception:
        return False


def manga_ocr_available() -> bool:
    return _importable("manga_ocr")


def paddle_available() -> bool:
    return _importable("paddleocr")


def tesseract_available(cmd: str | None = None) -> bool:
    """True when pytesseract is importable *and* the binary responds."""
    key = cmd or os.environ.get("MANGAFLOW_TESSERACT_CMD", "")
    if key in _TESSERACT_STATE:
        return _TESSERACT_STATE[key]
    ok = False
    try:  # pragma: no cover - depends on the host
        import pytesseract

        if cmd:
            pytesseract.pytesseract.tesseract_cmd = cmd
        pytesseract.get_tesseract_version()
        ok = True
    except Exception:
        ok = False
    _TESSERACT_STATE[key] = ok
    return ok


def backend_availability() -> dict[str, bool]:
    """Health payload: real availability of the primary OCR models."""
    return {"ocr_ja": manga_ocr_available(), "ocr_cjk": paddle_available()}


def configured_backend_chain(lang: str, *, ja_backend: str | None = None, cjk_backend: str | None = None) -> list[str]:
    """Ordered backend names to try for ``lang``."""
    lang = languages.normalize_lang(lang, default="auto")
    ja_pref = (ja_backend or os.environ.get("MANGAFLOW_OCR_JA_BACKEND") or "manga_ocr").strip().lower()
    cjk_pref = (cjk_backend or os.environ.get("MANGAFLOW_OCR_CJK_BACKEND") or "paddle").strip().lower()
    if lang == "ja":
        chain = [ja_pref, *DEFAULT_JA_BACKENDS]
    elif lang in ("zh", "ko"):
        chain = [cjk_pref, *DEFAULT_CJK_BACKENDS]
    elif lang == "auto":
        chain = ["auto", ja_pref, cjk_pref, "tesseract", "stub"]
    else:
        chain = ["tesseract", "stub"]
    seen: list[str] = []
    for name in chain:
        if name and name not in seen:
            seen.append(name)
    return seen


# ---------------------------------------------------------------------------
# backends
# ---------------------------------------------------------------------------
class OcrBackend:
    """Minimal OCR backend interface."""

    name = "stub"
    model = ""

    def available(self) -> bool:  # pragma: no cover - overridden
        return False

    def recognize(self, image: Image.Image, lang: str) -> tuple[str, float | None]:
        raise NotImplementedError

    def __repr__(self) -> str:  # pragma: no cover - debug helper
        return f"<{type(self).__name__} name={self.name}>"


class StubBackend(OcrBackend):
    """Always-available placeholder -- never raises."""

    name = "stub"

    def available(self) -> bool:
        return True

    def recognize(self, image: Image.Image, lang: str) -> tuple[str, float | None]:
        return STUB_TEXT, None


class MangaOcrBackend(OcrBackend):
    """Manga-OCR (Japanese only)."""

    name = "manga_ocr"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or os.environ.get("MANGAFLOW_MANGA_OCR_MODEL", "kha-white/manga-ocr-base")

    def available(self) -> bool:
        return manga_ocr_available()

    def _instance(self) -> Any:  # pragma: no cover - needs torch
        with _LOCK:
            cached = _MODELS.get(f"manga_ocr:{self.model}")
            if cached is None:
                from manga_ocr import MangaOcr

                log.info("loading Manga-OCR model=%s", self.model)
                cached = MangaOcr(pretrained_model_name_or_path=self.model)
                _MODELS[f"manga_ocr:{self.model}"] = cached
            return cached

    def recognize(self, image: Image.Image, lang: str) -> tuple[str, float | None]:  # pragma: no cover
        text = self._instance()(image.convert("RGB"))
        return str(text or ""), None


class PaddleOcrBackend(OcrBackend):
    """PaddleOCR (Chinese / Korean / Japanese)."""

    name = "paddle"

    def __init__(self, lang_code: str) -> None:
        self.model = lang_code

    def available(self) -> bool:
        return paddle_available()

    def _instance(self) -> Any:  # pragma: no cover - needs paddle
        with _LOCK:
            key = f"paddle:{self.model}"
            cached = _MODELS.get(key)
            if cached is None:
                from paddleocr import PaddleOCR

                log.info("loading PaddleOCR lang=%s", self.model)
                try:
                    cached = PaddleOCR(use_angle_cls=True, lang=self.model, show_log=False)
                except TypeError:  # PaddleOCR 3.x dropped these kwargs
                    cached = PaddleOCR(lang=self.model)
                _MODELS[key] = cached
            return cached

    def recognize(self, image: Image.Image, lang: str) -> tuple[str, float | None]:  # pragma: no cover
        import numpy as np

        engine = self._instance()
        array = np.asarray(image.convert("RGB"))
        try:
            result = engine.ocr(array, cls=True)
        except TypeError:
            result = engine.ocr(array)
        texts, scores = _parse_paddle_result(result)
        if not texts:
            return "", None
        return " ".join(texts), (sum(scores) / len(scores) if scores else None)


def _parse_paddle_result(result: Any) -> tuple[list[str], list[float]]:  # pragma: no cover - needs paddle
    """Tolerant parser for PaddleOCR 2.x (nested lists) and 3.x (dict) output."""
    texts: list[str] = []
    scores: list[float] = []

    def walk(node: Any) -> None:
        if node is None:
            return
        if isinstance(node, dict):
            for key in ("rec_texts", "rec_text", "text"):
                value = node.get(key)
                if isinstance(value, str):
                    texts.append(value)
                    score = node.get("rec_scores") or node.get("score")
                    if isinstance(score, int | float):
                        scores.append(float(score))
                    elif isinstance(score, list | tuple) and score:
                        scores.append(float(score[0]))
                    return
            for key in ("rec_texts", "texts"):
                value = node.get(key)
                if isinstance(value, list | tuple):
                    for item in value:
                        if isinstance(item, str):
                            texts.append(item)
            for value in node.values():
                if isinstance(value, list | tuple | dict):
                    walk(value)
            return
        if isinstance(node, list | tuple):
            if len(node) == 2 and isinstance(node[0], str) and isinstance(node[1], int | float):
                texts.append(node[0])
                scores.append(float(node[1]))
                return
            if len(node) == 2 and isinstance(node[1], list | tuple) and node[1] and isinstance(node[1][0], str):
                texts.append(node[1][0])
                if len(node[1]) > 1 and isinstance(node[1][1], int | float):
                    scores.append(float(node[1][1]))
                return
            for item in node:
                walk(item)

    walk(result)
    return texts, scores


class TesseractBackend(OcrBackend):
    """Tesseract via pytesseract -- the universal last resort."""

    name = "tesseract"

    def __init__(self, lang_code: str, cmd: str | None = None) -> None:
        self.model = lang_code
        self.cmd = cmd or os.environ.get("MANGAFLOW_TESSERACT_CMD", "")

    def available(self) -> bool:
        return tesseract_available(self.cmd)

    def recognize(self, image: Image.Image, lang: str) -> tuple[str, float | None]:  # pragma: no cover - needs binary
        import pytesseract

        if self.cmd:
            pytesseract.pytesseract.tesseract_cmd = self.cmd
        code = languages.ocr_lang_code(lang, "tesseract") if lang not in ("auto", "cjk") else "jpn+chi_sim+kor+eng"
        data = pytesseract.image_to_data(image.convert("L"), lang=code, output_type=pytesseract.Output.DICT)
        words = [w for w in data.get("text", []) if str(w).strip()]
        confs = [float(c) for c in data.get("conf", []) if str(c).strip() and float(c) >= 0]
        if not words:
            return "", None
        return " ".join(words), (sum(confs) / len(confs) / 100.0 if confs else None)


def _make_backend(name: str, lang: str, *, tesseract_cmd: str | None = None) -> OcrBackend:
    name = (name or "stub").strip().lower()
    if name == "manga_ocr":
        backend = MangaOcrBackend()
    elif name == "paddle":
        backend = PaddleOcrBackend(languages.ocr_lang_code(lang, "paddle"))
    elif name == "tesseract":
        backend = TesseractBackend(languages.ocr_lang_code(lang, "tesseract"), tesseract_cmd)
    elif name in ("auto", ""):
        backend = _auto_backend(lang, tesseract_cmd=tesseract_cmd)
    else:
        backend = StubBackend()
    return backend if backend.available() else StubBackend()


def _auto_backend(lang: str, *, tesseract_cmd: str | None = None) -> OcrBackend:
    """Pick the strongest backend available for an unknown page language."""
    if manga_ocr_available():
        return MangaOcrBackend()
    if paddle_available():
        return PaddleOcrBackend(languages.ocr_lang_code("ja" if lang == "auto" else lang, "paddle"))
    if tesseract_available(tesseract_cmd):
        return TesseractBackend("jpn+chi_sim+kor+eng", tesseract_cmd)
    return StubBackend()


def select_backend(
    lang: str,
    *,
    ja_backend: str | None = None,
    cjk_backend: str | None = None,
    tesseract_cmd: str | None = None,
) -> OcrBackend:
    """First *available* backend in the configured chain for ``lang``."""
    for name in configured_backend_chain(lang, ja_backend=ja_backend, cjk_backend=cjk_backend):
        backend = _make_backend(name, lang, tesseract_cmd=tesseract_cmd)
        if backend.available():
            return backend
    return StubBackend()


# ---------------------------------------------------------------------------
# crops
# ---------------------------------------------------------------------------
def crop_block(
    image: Image.Image,
    block: Block,
    *,
    pad_ratio: float | None = None,
    min_pad: int = 2,
    upscale: float | None = None,
    min_side: int = 48,
) -> Image.Image:
    """Crop ``block`` with padding, upscaling small crops for the OCR model."""
    ratio = float(pad_ratio if pad_ratio is not None else os.environ.get("MANGAFLOW_OCR_PAD_RATIO", 0.08))
    scale = float(upscale if upscale is not None else os.environ.get("MANGAFLOW_OCR_UPSCALE", 2.0))
    width, height = image.size
    pad = max(min_pad, int(round(ratio * min(max(block.w, 1), max(block.h, 1)))))
    x0 = max(0, block.x - pad)
    y0 = max(0, block.y - pad)
    x1 = min(width, block.x + max(1, block.w) + pad)
    y1 = min(height, block.y + max(1, block.h) + pad)
    if x1 <= x0 or y1 <= y0:
        x0, y0 = max(0, block.x), max(0, block.y)
        x1 = min(width, x0 + max(1, block.w))
        y1 = min(height, y0 + max(1, block.h))
    crop = image.crop((x0, y0, x1, y1)).convert("RGB")
    if scale > 1.0 and min(crop.size) < min_side:
        crop = crop.resize(
            (max(1, int(crop.width * scale)), max(1, int(crop.height * scale))),
            Image.LANCZOS,
        )
    return crop


# ---------------------------------------------------------------------------
# text cleaning
# ---------------------------------------------------------------------------
def clean_text(text: str | None, lang: str | None = None) -> str:
    """Normalise OCR output: drop control noise, fix CJK spacing."""
    if not text:
        return ""
    cleaned = str(text).replace("\r", "\n")
    cleaned = _WS_RE.sub(" ", cleaned)
    lines = [line.strip() for line in cleaned.split("\n")]
    cleaned = " ".join(line for line in lines if line).strip()
    if languages.normalize_lang(lang) in _CJK_LANGS:
        cleaned = _CJK_SPACE_RE.sub("", cleaned)
    return cleaned


# ---------------------------------------------------------------------------
# stage entry point
# ---------------------------------------------------------------------------
def ocr_blocks(
    image: Image.Image,
    blocks: Sequence[Block],
    *,
    page_lang: str = "auto",
    ja_backend: str | None = None,
    cjk_backend: str | None = None,
    tesseract_cmd: str | None = None,
    upscale: float | None = None,
    pad_ratio: float | None = None,
    progress: Callable[[int, int], None] | None = None,
) -> OcrOutcome:
    """Recognise text in every block (per-block language routing + re-detect)."""
    blocks = list(blocks)
    warnings: list[str] = []
    lang = languages.normalize_lang(page_lang, default="auto")
    availability = backend_availability()
    if not blocks:
        return OcrOutcome(
            blocks=[],
            backend="none",
            page_lang=lang,
            warnings=warnings,
            availability=availability,
        )

    backend = select_backend(lang, ja_backend=ja_backend, cjk_backend=cjk_backend, tesseract_cmd=tesseract_cmd)
    used_langs = _run_pass(
        image,
        blocks,
        backend,
        lang,
        ja_backend=ja_backend,
        cjk_backend=cjk_backend,
        tesseract_cmd=tesseract_cmd,
        upscale=upscale,
        pad_ratio=pad_ratio,
        progress=progress,
    )

    texts = [block.source_text for block in blocks]
    resolved_page_lang = lang
    if lang == "auto":
        resolved_page_lang = languages.majority_language(texts)
        if resolved_page_lang not in ("unknown", "auto") and resolved_page_lang != used_langs.get("page"):
            fallback = select_backend(
                resolved_page_lang,
                ja_backend=ja_backend,
                cjk_backend=cjk_backend,
                tesseract_cmd=tesseract_cmd,
            )
            if fallback.name != backend.name:
                log.info("ocr: page language %s -> re-running with %s", resolved_page_lang, fallback.name)
                candidate = [Block.from_api(block.to_api()) for block in blocks]
                _run_pass(
                    image,
                    candidate,
                    fallback,
                    resolved_page_lang,
                    ja_backend=ja_backend,
                    cjk_backend=cjk_backend,
                    tesseract_cmd=tesseract_cmd,
                    upscale=upscale,
                    pad_ratio=pad_ratio,
                )
                if _total_letters(candidate) > _total_letters(blocks):
                    blocks = candidate
                    backend = fallback
    if resolved_page_lang in ("unknown", "auto"):
        resolved_page_lang = languages.majority_language([block.source_text for block in blocks])
    if resolved_page_lang in ("unknown", "auto"):
        resolved_page_lang = "ja" if backend.name == "manga_ocr" else "auto"

    if backend.name == "stub" or any(block.ocr_backend == "stub" for block in blocks):
        warnings.append(
            "ocr: no OCR engine installed (manga-ocr / paddleocr / tesseract all missing) -> "
            "text was replaced with the stub marker; install requirements-full.txt for real OCR"
        )
    elif backend.name == "tesseract":
        warnings.append("ocr: using the Tesseract fallback backend (reduced accuracy on manga lettering)")
    log.info(
        "ocr backend=%s lang=%s blocks=%d stub_blocks=%d",
        backend.name,
        resolved_page_lang,
        len(blocks),
        sum(1 for block in blocks if block.ocr_backend == "stub"),
    )
    return OcrOutcome(
        blocks=blocks,
        backend=backend.name,
        page_lang=resolved_page_lang,
        warnings=warnings,
        availability=availability,
    )


def _run_pass(
    image: Image.Image,
    blocks: list[Block],
    backend: OcrBackend,
    lang: str,
    *,
    ja_backend: str | None,
    cjk_backend: str | None,
    tesseract_cmd: str | None,
    upscale: float | None,
    pad_ratio: float | None,
    progress: Callable[[int, int], None] | None = None,
) -> dict[str, str]:
    """OCR every block with ``backend``; re-route blocks whose script differs."""
    used = {"page": lang}
    for index, block in enumerate(blocks):
        crop = crop_block(image, block, pad_ratio=pad_ratio, upscale=upscale)
        try:
            text, score = backend.recognize(crop, lang)
        except Exception as exc:  # pragma: no cover - backend dependent
            log.warning("ocr backend=%s failed on block=%d: %s: %s", backend.name, block.id, type(exc).__name__, exc)
            text, score = "", None
        text = clean_text(text, lang)
        detected = languages.detect_script_language(text)
        block.ocr_backend = backend.name
        block.ocr_confidence = score
        if detected and detected != languages.normalize_lang(lang, default="auto"):
            other = select_backend(
                detected,
                ja_backend=ja_backend,
                cjk_backend=cjk_backend,
                tesseract_cmd=tesseract_cmd,
            )
            if other.name != backend.name:
                try:
                    alt_text, alt_score = other.recognize(crop, detected)
                except Exception:  # pragma: no cover - backend dependent
                    alt_text, alt_score = "", None
                alt_text = clean_text(alt_text, detected)
                if _letter_count(alt_text) > _letter_count(text):
                    text, score = alt_text, alt_score
                    block.ocr_backend = other.name
                    block.ocr_confidence = score
                detected = languages.detect_script_language(text) or detected
        block.source_text = text
        block.detected_lang = detected
        if not block.confidence and score:
            block.confidence = round(float(score), 3)
        elif score is not None:
            block.ocr_confidence = round(float(score), 3)
        if progress:
            progress(index + 1, len(blocks))
    return used


def _letter_count(text: str | None) -> int:
    if not text:
        return 0
    return sum(1 for char in text if languages.char_script(char))


def _total_letters(blocks: Iterable[Block]) -> int:
    return sum(_letter_count(block.source_text) for block in blocks)


__all__ = [
    "STUB_TEXT",
    "MangaOcrBackend",
    "OcrBackend",
    "OcrOutcome",
    "PaddleOcrBackend",
    "StubBackend",
    "TesseractBackend",
    "backend_availability",
    "clean_text",
    "configured_backend_chain",
    "crop_block",
    "manga_ocr_available",
    "ocr_blocks",
    "paddle_available",
    "select_backend",
    "tesseract_available",
]
