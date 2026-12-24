"""Page pipeline: fetch/decode -> detect -> ocr -> translate -> render.

The orchestrator owns the request-scoped state: timings, warnings, the disk
cache and the mapping of block geometry back to the **original** image pixels
(``docs/API.md`` freezes ``bbox`` as original-image coordinates).

Blocking CV work runs in a worker thread via ``asyncio.to_thread`` so the
FastAPI event loop stays responsive and the API's semaphore actually bounds
CPU usage; network-bound work (image download, MT calls) stays on the loop.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from functools import partial
from typing import Any

from PIL import Image

from . import languages
from .cache import DiskCache
from .config import VERSION, Settings
from .context import PAGE_MEMORY
from .glossary import Glossary, parse_env_glossary
from .imaging import ImageError, decode_image, encode_png, prepare_image
from .inpaint import InpaintPlan, resolve_plan
from .stages import detect, ocr, render
from .stages.detect import Block
from .stages.render import FontResolutionError
from .stages.translate import (
    GLOBAL_MEMORY,
    EngineNotConfigured,
    TranslationResult,
    Translator,
    resolve_engine_name,
)

log = logging.getLogger("mangaflow.worker.pipeline")

IMAGE_MIME = "image/png"


@dataclass
class PageResult:
    """Everything ``POST /translate-page`` needs to answer."""

    page_hash: str
    width: int
    height: int
    source_lang: str
    target_lang: str
    engine: str
    cached: bool
    elapsed_ms: int
    blocks: list[Block] = field(default_factory=list)
    image_png: bytes | None = None
    image_mime: str = IMAGE_MIME
    warnings: list[str] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    detector: str = ""
    ocr_backend: str = ""
    render_mode: str = "replace"
    font_sizes: list[int] = field(default_factory=list)
    scale: float = 1.0
    #: Effective MT chain (D-04) and the engine that really produced the text.
    chain: list[str] = field(default_factory=list)
    fallback: bool = False
    #: Terms the glossary/cross-page memory contributed to this page.
    glossary_terms: int = 0
    #: Effective inpainting configuration (D-06).
    inpaint: dict[str, Any] = field(default_factory=dict)

    def blocks_api(self) -> list[dict[str, Any]]:
        return [block.to_api() for block in self.blocks]


def add_warnings(target: list[str], items: Iterable[str]) -> list[str]:
    """Append warnings without duplicates, preserving order."""
    for item in items:
        if item and item not in target:
            target.append(item)
    return target


def _resolve_render_mode(requested: str | None, settings: Settings) -> str:
    value = (requested or settings.render_mode or "replace").strip().lower()
    return value if value in render.RENDER_MODES else "replace"


def resolve_glossary(
    settings: Settings,
    request_glossary: Any = None,
) -> Glossary:
    """Request glossary over ``MANGAFLOW_GLOSSARY``; honour the enable flag."""
    from_request = Glossary.from_payload(request_glossary) if request_glossary else None
    from_env = parse_env_glossary(settings.glossary)
    return Glossary.merge(from_request, from_env, enabled=bool(settings.glossary_enabled))


def cache_extra(
    glossary: Glossary,
    *,
    title_id: str | None = None,
    context: str | None = None,
    inpaint_mode: str = "",
) -> str:
    """Extra cache-key material for the v2 knobs.

    Returns ``""`` when every knob is at its default, so v1 keys and page hashes
    stay byte-identical for existing clients.
    """
    payload: dict[str, Any] = {}
    if len(glossary):
        payload["glossary"] = glossary.as_payload()
        payload["glossary_enabled"] = bool(glossary.enabled)
    if title_id:
        payload["title"] = str(title_id)
    if context:
        payload["context"] = str(context)
    if inpaint_mode and inpaint_mode != "opencv":
        payload["inpaint"] = str(inpaint_mode)
    if not payload:
        return ""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


async def translate_page(
    image_bytes: bytes,
    *,
    settings: Settings,
    cache: DiskCache,
    source_lang: str = "auto",
    target_lang: str = "ru",
    engine: str | None = None,
    render_flag: bool = True,
    ocr_only: bool = False,
    force: bool = False,
    render_mode: str | None = None,
    glossary: Any = None,
    context: str | None = None,
    title_id: str | None = None,
    inpaint_mode: str | None = None,
    warnings: Sequence[str] | None = None,
) -> PageResult:
    """Run the full pipeline for one page.

    Raises :class:`ImageError` for undecodable payloads and
    :class:`EngineNotConfigured` when the selected MT engine has no credentials.
    Everything else degrades into ``warnings``.
    """
    started = time.perf_counter()
    warnings_out: list[str] = []
    add_warnings(warnings_out, list(warnings or []))
    timings: dict[str, float] = {}

    engine_name = resolve_engine_name(engine, settings.mt_engine)
    src = languages.normalize_lang(source_lang, default="auto")
    tgt = languages.normalize_lang(target_lang, default="ru")
    mode = _resolve_render_mode(render_mode, settings)
    glossary_obj = resolve_glossary(settings, glossary)
    plan: InpaintPlan = resolve_plan(inpaint_mode or settings.inpaint_mode, weights=settings.lama_weights_file)
    add_warnings(warnings_out, plan.warnings)
    extra = cache_extra(
        glossary_obj,
        title_id=title_id,
        context=context,
        inpaint_mode=plan.mode,
    )
    key = cache.key(image_bytes, src, tgt, engine_name, mode, extra)

    def _finish(result: PageResult) -> PageResult:
        result.elapsed_ms = int((time.perf_counter() - started) * 1000)
        result.timings["total_ms"] = result.elapsed_ms
        return result

    # ---- cache ------------------------------------------------------
    if not force:
        hit = cache.get(key, want_image=not ocr_only)
        if hit is not None and bool(hit.meta.get("ocr_only", False)) != bool(ocr_only):
            # The frozen cache key does not include ocr_only: never serve an
            # OCR-only entry to a render request (or the other way round).
            hit = None
        if hit is not None and (ocr_only or hit.image is not None):
            blocks = [Block.from_api(item) for item in hit.meta.get("blocks", [])]
            add_warnings(warnings_out, hit.meta.get("warnings", []))
            log.info("pipeline cache hit key=%s age_s=%.0f", key[:12], hit.age_s)
            return _finish(
                PageResult(
                    page_hash=key,
                    width=int(hit.meta.get("width") or 0),
                    height=int(hit.meta.get("height") or 0),
                    source_lang=hit.meta.get("source_lang", src),
                    target_lang=hit.meta.get("target_lang", tgt),
                    engine=hit.meta.get("engine", engine_name),
                    cached=True,
                    elapsed_ms=0,
                    blocks=blocks,
                    image_png=hit.image,
                    image_mime=hit.meta.get("image_mime", IMAGE_MIME),
                    warnings=warnings_out,
                    detector=hit.meta.get("detector", ""),
                    ocr_backend=hit.meta.get("ocr_backend", ""),
                    render_mode=hit.meta.get("render_mode", mode),
                    font_sizes=list(hit.meta.get("font_sizes", [])),
                    scale=1.0,
                    chain=list(hit.meta.get("chain", [])),
                    fallback=bool(hit.meta.get("fallback", False)),
                    glossary_terms=int(hit.meta.get("glossary_terms", 0)),
                    inpaint=dict(hit.meta.get("inpaint", {}) or plan.as_dict()),
                )
            )

    # ---- decode -----------------------------------------------------
    tick = time.perf_counter()
    original = decode_image(image_bytes)
    prepared = prepare_image(original, settings.max_image_side)
    timings["decode_ms"] = round((time.perf_counter() - tick) * 1000, 2)

    # ---- detect -----------------------------------------------------
    tick = time.perf_counter()
    detection: detect.DetectionResult = await asyncio.to_thread(
        partial(
            detect.detect_blocks,
            prepared.image,
            device=settings.device,
            weights=str(settings.detector_weights_file),
            mode=settings.detector_mode,
            conf=settings.detector_conf,
            max_blocks=settings.lite_max_blocks,
        )
    )
    timings["detect_ms"] = round((time.perf_counter() - tick) * 1000, 2)
    add_warnings(warnings_out, detection.warnings)
    blocks = detection.blocks
    if not blocks:
        add_warnings(warnings_out, ["pipeline: no text blocks were detected on this page"])

    # ---- ocr --------------------------------------------------------
    tick = time.perf_counter()
    ocr_outcome = await asyncio.to_thread(
        partial(
            ocr.ocr_blocks,
            prepared.image,
            blocks,
            page_lang=src,
            ja_backend=settings.ocr_ja_backend,
            cjk_backend=settings.ocr_cjk_backend,
            tesseract_cmd=settings.tesseract_cmd or None,
            upscale=settings.ocr_upscale,
            pad_ratio=settings.ocr_pad_ratio,
        )
    )
    timings["ocr_ms"] = round((time.perf_counter() - tick) * 1000, 2)
    blocks = ocr_outcome.blocks
    add_warnings(warnings_out, ocr_outcome.warnings)
    resolved_src = src if src != "auto" else (ocr_outcome.page_lang or src)

    # ---- translate --------------------------------------------------
    if not ocr_only and blocks:
        tick = time.perf_counter()
        translator = Translator(
            engine_name,
            memory=GLOBAL_MEMORY,
            context=context if context is not None else settings.mt_context,
            glossary=glossary_obj,
            glossary_enabled=settings.glossary_enabled,
            chain=settings.mt_chain_list,
            title_id=title_id,
            cross_page=PAGE_MEMORY,
            use_cross_page=settings.cross_page_context,
            context_terms=settings.cross_page_terms,
            batch_items=settings.mt_batch_items,
            batch_chars=settings.mt_batch_chars,
        )
        translation = await translator.translate(
            [block.source_text for block in blocks],
            resolved_src,
            tgt,
        )
        timings["translate_ms"] = round((time.perf_counter() - tick) * 1000, 2)
        add_warnings(warnings_out, translation.warnings)
        for block, translated in zip(blocks, translation.translations, strict=False):
            block.translated_text = translated
        engine_name = translation.engine
        chain = list(translation.chain)
        fallback = bool(translation.fallback)
    else:
        timings["translate_ms"] = 0.0
        chain = list(settings.mt_chain_list)
        fallback = False

    result_image: Image.Image | None = prepared.image
    font_sizes: list[int] = []
    inpaint_info: dict[str, Any] = plan.as_dict()

    # ---- render -----------------------------------------------------
    if ocr_only:
        result_image = None
    elif render_flag and blocks:
        tick = time.perf_counter()
        font_path = str(settings.font_file) if settings.font_file.is_file() else None
        try:
            rendered = await asyncio.to_thread(
                partial(
                    render.render_page,
                    prepared.image,
                    blocks,
                    mode=mode,
                    font_path=font_path,
                    min_font=settings.render_min_font,
                    padding_ratio=settings.render_padding_ratio,
                    feather=settings.render_feather,
                    inpaint_plan=plan,
                    inpaint_radius=settings.inpaint_radius,
                )
            )
        except FontResolutionError as exc:
            add_warnings(
                warnings_out,
                [f"render: {exc}", "render: page returned without typesetting (original lettering kept)"],
            )
            rendered = None
        timings["render_ms"] = round((time.perf_counter() - tick) * 1000, 2)
        if rendered is not None:
            result_image = rendered.image
            font_sizes = rendered.font_sizes
            inpaint_info = dict(rendered.inpaint or inpaint_info)
            add_warnings(warnings_out, rendered.warnings)
    else:
        timings["render_ms"] = 0.0

    # ---- back to original pixels ------------------------------------
    if prepared.resized and blocks:
        detect.scale_blocks(blocks, 1.0 / prepared.scale)
    width = prepared.original_width
    height = prepared.original_height
    image_png: bytes | None = None
    if result_image is not None:
        if prepared.resized and result_image.size != (width, height):
            result_image = result_image.resize((width, height), Image.LANCZOS)
        tick = time.perf_counter()
        image_png = await asyncio.to_thread(encode_png, result_image)
        timings["encode_ms"] = round((time.perf_counter() - tick) * 1000, 2)

    result = PageResult(
        page_hash=key,
        width=width,
        height=height,
        source_lang=resolved_src,
        target_lang=tgt,
        engine=engine_name,
        cached=False,
        elapsed_ms=0,
        blocks=blocks,
        image_png=image_png,
        image_mime=IMAGE_MIME,
        warnings=warnings_out,
        timings=timings,
        detector=detection.backend,
        ocr_backend=ocr_outcome.backend,
        render_mode=mode,
        font_sizes=font_sizes,
        scale=prepared.scale,
        chain=chain,
        fallback=fallback,
        glossary_terms=len(glossary_obj),
        inpaint=inpaint_info,
    )

    # ---- store ------------------------------------------------------
    if cache.enabled:
        cache.put(key, _cache_meta(result, ocr_only, render_flag), image_png)
    log.info(
        "pipeline page_hash=%s blocks=%d detector=%s ocr=%s engine=%s cached=false timings=%s",
        key[:12],
        len(blocks),
        detection.backend,
        ocr_outcome.backend,
        engine_name,
        timings,
    )
    return _finish(result)


def _cache_meta(result: PageResult, ocr_only: bool, render_flag: bool) -> dict[str, Any]:
    return {
        "version": VERSION,
        "width": result.width,
        "height": result.height,
        "source_lang": result.source_lang,
        "target_lang": result.target_lang,
        "engine": result.engine,
        "render_mode": result.render_mode,
        "render": bool(render_flag),
        "ocr_only": bool(ocr_only),
        "detector": result.detector,
        "ocr_backend": result.ocr_backend,
        "font_sizes": result.font_sizes,
        "chain": result.chain,
        "fallback": result.fallback,
        "glossary_terms": result.glossary_terms,
        "inpaint": result.inpaint,
        "blocks": result.blocks_api(),
        "warnings": result.warnings,
        "timings": result.timings,
        "image_mime": result.image_mime,
    }


async def translate_texts(
    texts: Sequence[str],
    *,
    settings: Settings,
    engine: str | None = None,
    source_lang: str = "auto",
    target_lang: str = "ru",
    glossary: Any = None,
    context: str | None = None,
    title_id: str | None = None,
) -> TranslationResult:
    """``POST /translate-text`` -- batching, retries and term memory."""
    translator = Translator(
        engine,
        memory=GLOBAL_MEMORY,
        context=context if context is not None else settings.mt_context,
        glossary=resolve_glossary(settings, glossary),
        glossary_enabled=settings.glossary_enabled,
        chain=settings.mt_chain_list,
        title_id=title_id,
        cross_page=PAGE_MEMORY,
        use_cross_page=settings.cross_page_context,
        context_terms=settings.cross_page_terms,
        batch_items=settings.mt_batch_items,
        batch_chars=settings.mt_batch_chars,
    )
    return await translator.translate(
        list(texts),
        languages.normalize_lang(source_lang, default="auto"),
        languages.normalize_lang(target_lang, default="ru"),
    )


__all__ = [
    "IMAGE_MIME",
    "EngineNotConfigured",
    "ImageError",
    "PageResult",
    "add_warnings",
    "cache_extra",
    "resolve_glossary",
    "translate_page",
    "translate_texts",
]
