"""Golden-set runner and CI gate: ``python -m worker.golden``.

Walks ``translator/golden/`` (12 synthetic pages with ``*.boxes.json`` ground
truth and ``*.ref.ru.txt`` reference translations), runs the real pipeline
stages over every page and computes

============================  ==================================================
``iou``                       detection: best IoU per reference box (mean)
``cer``                       OCR: length-weighted character error rate
``bleu``                      translation: corpus BLEU-4
``comet``                     translation: neural COMET (only with torch+comet)
============================  ==================================================

then writes ``--report`` (default ``golden/report.json``) and exits

* ``0`` -- every gated threshold is met (skipped metrics do not fail the run),
* ``1`` -- a threshold failed (or ``--strict`` and a metric was skipped/mocked),
* ``2`` -- the golden set or the configuration is broken.

Inputs, honestly labelled
-------------------------
The detector (lite numpy one, or YOLO when the weights and torch are installed)
always runs for real.  OCR and machine translation only run for real when the
corresponding engine is installed **and** configured; otherwise the runner falls
back to a **documented mock** and marks it as such:

* ``--ocr-source mock`` / auto-fallback: the OCR hypothesis is the fixture text
  passed through a deterministic corruption (``--mock-error-rate``), because no
  OCR engine is installed.  Real numbers only come from ``--ocr-source engine``.
* ``--mt-source mock`` / auto-fallback: the translation hypothesis is the
  reference translation with deterministic token noise.  It exercises the
  metric code and the MT plumbing; it does **not** measure a provider.

Every metric carries ``"mock": true`` in that case, the report has a top-level
``"mock"`` flag, and ``--strict`` turns any mock/skipped metric into a failure --
which is what CI with real credentials should use.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from PIL import Image

from . import languages
from .config import VERSION, Settings, get_settings
from .imaging import prepare_image
from .inpaint import InpaintPlan, resolve_plan
from .metrics import MetricValue, comet, corpus_bleu, corpus_cer, mean_iou
from .stages import detect, ocr, render, translate

log = logging.getLogger("mangaflow.worker.golden")

DEFAULT_GOLDEN_DIR = Path(__file__).resolve().parent.parent / "golden"
DEFAULT_REPORT_NAME = "report.json"
REF_SEPARATOR = "\t"

REQUIRED_COVERAGE: dict[str, int] = {
    "ja_vertical": 3,
    "ko_webtoon": 3,
    "zh_manhua": 2,
    "sfx": 2,
    "horizontal": 1,
    "complex_background": 1,
}

#: Deterministic look-alikes used by the mock OCR/MT (visually/lexically close).
_LOOKALIKES: dict[str, str] = {
    "гЃЇ": "г‚Џ",
    "г‚Џ": "гЃЇ",
    "гЃ—": "гЃ",
    "гЃ": "гЃ—",
    "гЃ¤": "гЃЈ",
    "гЃЈ": "гЃ¤",
    "гЃЊ": "гЃ‹",
    "гЃ‹": "гЃЊ",
    "кі ": "кµ¬",
    "кµ¬": "кі ",
    "мљ”": "м—¬",
    "м—¬": "мљ”",
    "дє†": "е­ђ",
    "е­ђ": "дє†",
    "Р°": "Рѕ",
    "Рѕ": "Р°",
    "Рµ": "Рё",
    "Рё": "Рµ",
    "С‚": "С‚",
}


# ---------------------------------------------------------------------------
# fixture loading
# ---------------------------------------------------------------------------
@dataclass
class GoldenBlock:
    id: int
    bbox: list[int]
    source_text: str
    ref_ru: str
    kind: str = "bubble"


@dataclass
class GoldenPage:
    page_id: str
    png_path: Path
    boxes_path: Path
    ref_path: Path | None
    lang: str
    category: str
    blocks: list[GoldenBlock] = field(default_factory=list)

    @property
    def reference_boxes(self) -> list[list[int]]:
        return [list(block.bbox) for block in self.blocks]


def parse_ref_ru(path: Path) -> dict[int, str]:
    """Parse ``<id>\\t<text>`` lines (``#`` comments and blank lines ignored)."""
    out: dict[int, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or REF_SEPARATOR not in line:
            continue
        index, _, text = line.partition(REF_SEPARATOR)
        try:
            out[int(index.strip())] = text.strip()
        except ValueError:
            continue
    return out


def load_page(boxes_path: Path) -> GoldenPage:
    document = json.loads(boxes_path.read_text(encoding="utf-8"))
    page_id = str(document.get("page_id") or boxes_path.name.replace(".boxes.json", ""))
    png_path = boxes_path.with_name(f"{page_id}.png")
    ref_path = boxes_path.with_name(f"{page_id}.ref.ru.txt")
    references = parse_ref_ru(ref_path)
    blocks: list[GoldenBlock] = []
    for index, raw in enumerate(document.get("blocks", [])):
        block_id = int(raw.get("id", index))
        blocks.append(
            GoldenBlock(
                id=block_id,
                bbox=[int(value) for value in raw.get("bbox", [0, 0, 0, 0])],
                source_text=str(raw.get("source_text", "")),
                ref_ru=str(raw.get("ref_ru") or references.get(block_id, "")),
                kind=str(raw.get("kind", "bubble")),
            )
        )
    return GoldenPage(
        page_id=page_id,
        png_path=png_path,
        boxes_path=boxes_path,
        ref_path=ref_path if ref_path.is_file() else None,
        lang=languages.normalize_lang(str(document.get("lang", "auto")), default="auto"),
        category=str(document.get("category", "unknown")),
        blocks=blocks,
    )


def load_golden_set(directory: str | Path) -> list[GoldenPage]:
    root = Path(directory)
    if not root.is_dir():
        raise FileNotFoundError(f"golden directory not found: {root}")
    pages = [load_page(path) for path in sorted(root.glob("*.boxes.json"))]
    if not pages:
        raise FileNotFoundError(
            f"no '*.boxes.json' fixtures in {root}; generate them with 'python golden/build_golden.py'"
        )
    return pages


def coverage_of(pages: list[GoldenPage]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for page in pages:
        counts[page.category] = counts.get(page.category, 0) + 1
    return counts


def coverage_gaps(pages: list[GoldenPage], required: dict[str, int] | None = None) -> list[str]:
    counts = coverage_of(pages)
    gaps: list[str] = []
    for name, minimum in (required or REQUIRED_COVERAGE).items():
        found = counts.get(name, 0)
        if found < minimum:
            gaps.append(f"{name}: {found}/{minimum}")
    return gaps


# ---------------------------------------------------------------------------
# mocks (deterministic, documented, always flagged)
# ---------------------------------------------------------------------------
def mock_ocr_text(text: str, rate: float, rng: random.Random) -> str:
    """Copy ``text`` with a controlled character error rate (mock OCR)."""
    if not text or rate <= 0:
        return text
    out: list[str] = []
    for char in text:
        if char.isspace() or rng.random() >= rate:
            out.append(char)
            continue
        out.append(_LOOKALIKES.get(char, ""))
    return "".join(out)


def mock_translation(reference: str, rate: float, rng: random.Random) -> str:
    """Reference translation with deterministic token noise (mock MT)."""
    tokens = reference.split()
    if not tokens or rate <= 0:
        return reference
    out: list[str] = []
    for token in tokens:
        if rng.random() < rate:
            if rng.random() < 0.5:
                continue  # dropped word
            out.append(_LOOKALIKES.get(token[-1], "") + token[:-1] if token else token)
            continue
        out.append(token)
    return " ".join(item for item in out if item) or reference


def _rng(page_id: str, salt: str, seed: int) -> random.Random:
    return random.Random(f"{seed}:{page_id}:{salt}")


# ---------------------------------------------------------------------------
# options / report
# ---------------------------------------------------------------------------
@dataclass
class GoldenOptions:
    golden_dir: Path = DEFAULT_GOLDEN_DIR
    report_path: Path | None = None
    fail_under_cer: float | None = None
    fail_under_iou: float | None = None
    fail_under_bleu: float | None = None
    fail_under_comet: float | None = None
    ocr_source: str = "auto"
    mt_source: str = "auto"
    detector: str = "auto"
    device: str = "auto"
    iou_threshold: float = 0.5
    mock_error_rate: float = 0.12
    render: bool = True
    inpaint_mode: str | None = None
    strict: bool = False
    limit: int | None = None
    quiet: bool = False
    seed: int = 20261224


def _metric(name: str, value: MetricValue) -> dict[str, Any]:
    payload = value.as_dict()
    payload["metric"] = name
    return payload


def _check(
    name: str,
    value: MetricValue,
    threshold: float | None,
    *,
    direction: str,
) -> dict[str, Any]:
    """``direction='max'``: fail when the value is *above* the threshold (CER)."""
    if threshold is None:
        return {"metric": name, "value": value.value, "threshold": None, "ok": True, "gated": False}
    if not value.measured:
        return {
            "metric": name,
            "value": None,
            "threshold": float(threshold),
            "ok": False,
            "gated": True,
            "reason": value.note or "metric not measured",
        }
    ok = float(value.value) <= threshold if direction == "max" else float(value.value) >= threshold
    return {
        "metric": name,
        "value": value.value,
        "threshold": float(threshold),
        "ok": bool(ok),
        "gated": True,
        "direction": direction,
    }


# ---------------------------------------------------------------------------
# per-page run
# ---------------------------------------------------------------------------
@dataclass
class PageOutcome:
    record: dict[str, Any]
    cer_pairs: list[tuple[str, str]]
    bleu_pairs: list[tuple[str, str]]
    comet_triples: list[tuple[str, str, str]]
    warnings: list[str] = field(default_factory=list)


def _align(ref_boxes: list[list[int]], pred_boxes: list[list[int]], threshold: float) -> dict[int, int]:
    """``{reference_index: predicted_index}`` from greedy IoU matching."""
    from .metrics import match_boxes

    report = match_boxes(pred_boxes, ref_boxes, threshold=threshold)
    return {int(pair["ref"]): int(pair["pred"]) for pair in report["pairs"]}


def run_page(
    page: GoldenPage,
    options: GoldenOptions,
    settings: Settings,
    *,
    ocr_mode: str,
    mt_mode: str,
    plan: InpaintPlan,
) -> PageOutcome:
    warnings: list[str] = []
    image = Image.open(page.png_path).convert("RGB")
    prepared = prepare_image(image, settings.max_image_side)

    # ---- detection (always real) --------------------------------------
    detection = detect.detect_blocks(
        prepared.image,
        device=options.device,
        weights=str(settings.detector_weights_file),
        mode=options.detector,
        conf=settings.detector_conf,
        max_blocks=settings.lite_max_blocks,
    )
    warnings.extend(detection.warnings)
    blocks = detection.blocks
    pred_boxes = [list(block.bbox) for block in blocks]
    ref_boxes = page.reference_boxes
    iou_value = mean_iou(pred_boxes, ref_boxes, threshold=options.iou_threshold)
    aligned = _align(ref_boxes, pred_boxes, options.iou_threshold)

    # ---- OCR ----------------------------------------------------------
    ocr_backend = "golden-fixture(mock)"
    ocr_outcome: ocr.OcrOutcome | None = None
    ocr_mock = True
    if ocr_mode == "engine":
        ocr_outcome = ocr.ocr_blocks(
            prepared.image,
            blocks,
            page_lang=page.lang,
            ja_backend=settings.ocr_ja_backend,
            cjk_backend=settings.ocr_cjk_backend,
            tesseract_cmd=settings.tesseract_cmd or None,
            upscale=settings.ocr_upscale,
            pad_ratio=settings.ocr_pad_ratio,
        )
        warnings.extend(ocr_outcome.warnings)
        ocr_backend = ocr_outcome.backend
        ocr_mock = False
    else:
        rng = _rng(page.page_id, "ocr", options.seed)
        for index, block in enumerate(blocks):
            reference_index = next((ref for ref, pred in aligned.items() if pred == index), None)
            source = page.blocks[reference_index].source_text if reference_index is not None else ""
            block.source_text = mock_ocr_text(source, options.mock_error_rate, rng)
            block.ocr_backend = "golden-fixture"

    # ---- translation ---------------------------------------------------
    if mt_mode == "engine":
        chain = translate.resolve_chain(None, settings.mt_engine, settings.mt_chain_list)
        translator = translate.Translator(
            settings.mt_engine,
            chain=chain,
            glossary_enabled=settings.glossary_enabled,
            cross_page=None,
            use_cross_page=False,
            batch_items=settings.mt_batch_items,
            batch_chars=settings.mt_batch_chars,
        )
        result = asyncio.run(translator.translate([block.source_text for block in blocks], page.lang, "ru"))
        warnings.extend(result.warnings)
        for block, translated in zip(blocks, result.translations, strict=False):
            block.translated_text = translated
        mt_engine = result.engine
        mt_mock = False
    else:
        mt_engine = "mock"
        mt_mock = True
        rng = _rng(page.page_id, "mt", options.seed)
        for index, block in enumerate(blocks):
            reference_index = next((ref for ref, pred in aligned.items() if pred == index), None)
            reference = page.blocks[reference_index].ref_ru if reference_index is not None else ""
            block.translated_text = mock_translation(reference, options.mock_error_rate, rng)

    # ---- paired metrics (in reference reading order) --------------------
    cer_pairs: list[tuple[str, str]] = []
    bleu_pairs: list[tuple[str, str]] = []
    for ref_index, reference in enumerate(page.blocks):
        pred_index = aligned.get(ref_index)
        hypothesis_source = blocks[pred_index].source_text if pred_index is not None else ""
        hypothesis_target = blocks[pred_index].translated_text if pred_index is not None else ""
        cer_pairs.append((hypothesis_source, reference.source_text))
        bleu_pairs.append((hypothesis_target, reference.ref_ru))

    # ---- inpainting / render (optional, D-06 path) -----------------------
    inpaint_backend = plan.backend
    if options.render and blocks and plan.erases:
        try:
            rendered = render.render_page(
                prepared.image,
                blocks,
                mode="replace",
                font_path=str(settings.font_file) if settings.font_file.is_file() else None,
                min_font=settings.render_min_font,
                padding_ratio=settings.render_padding_ratio,
                feather=settings.render_feather,
                inpaint_plan=plan,
                inpaint_radius=settings.inpaint_radius,
            )
            inpaint_backend = str(rendered.inpaint.get("backend") or plan.backend)
            warnings.extend(rendered.warnings)
        except render.FontResolutionError as exc:
            warnings.append(f"render: {exc}")

    record = {
        "page_id": page.page_id,
        "lang": page.lang,
        "category": page.category,
        "predicted": len(pred_boxes),
        "reference": len(ref_boxes),
        "detector": detection.backend,
        "iou": iou_value.as_dict(),
        "ocr_backend": ocr_backend,
        "ocr_mock": ocr_mock,
        "mt_engine": mt_engine,
        "mt_mock": mt_mock,
        "inpaint_backend": inpaint_backend,
        "cer": None,
        "bleu": None,
    }
    return PageOutcome(
        record=record,
        cer_pairs=cer_pairs,
        bleu_pairs=bleu_pairs,
        comet_triples=[
            (
                " ".join(item.source_text for item in page.blocks),
                " ".join(hypothesis for hypothesis, _ in bleu_pairs),
                " ".join(item.ref_ru for item in page.blocks),
            )
        ],
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# run
# ---------------------------------------------------------------------------
def run_golden(options: GoldenOptions, settings: Settings | None = None) -> dict[str, Any]:
    """Run the whole golden set and return the report document."""
    started = time.perf_counter()
    settings = settings or get_settings()
    pages = load_golden_set(options.golden_dir)
    if options.limit:
        pages = pages[: max(1, int(options.limit))]
    gaps = coverage_gaps(pages)
    # ``--limit`` is a "smoke run" flag: the required category coverage is only
    # enforced when the whole golden set is executed.
    coverage_enforced = options.limit is None
    plan = resolve_plan(options.inpaint_mode or settings.inpaint_mode, weights=settings.lama_weights_file)

    available_ocr = any(ocr.backend_availability().values()) or ocr.tesseract_available(settings.tesseract_cmd)
    primary_engine = translate.resolve_engine_name(None, settings.mt_engine)
    engine_ready = primary_engine != translate.OFFLINE_ENGINE and translate.get_engine(primary_engine).available()

    ocr_mode = options.ocr_source
    if ocr_mode == "auto":
        ocr_mode = "engine" if available_ocr else "mock"
    mt_mode = options.mt_source
    if mt_mode == "auto":
        mt_mode = "engine" if engine_ready else "mock"
    if ocr_mode == "engine" and not available_ocr:
        raise RuntimeError(
            "no OCR engine is installed (manga-ocr / paddleocr / tesseract all missing); "
            "install requirements-full.txt or run with --ocr-source mock"
        )
    if mt_mode == "engine" and not engine_ready:
        raise RuntimeError(
            f"MT engine '{primary_engine}' is not configured; set its credentials or run with --mt-source mock"
        )

    outcomes = [
        run_page(page, options, settings, ocr_mode=ocr_mode, mt_mode=mt_mode, plan=plan) for page in pages
    ]

    all_cer_pairs = [pair for outcome in outcomes for pair in outcome.cer_pairs]
    all_bleu_pairs = [pair for outcome in outcomes for pair in outcome.bleu_pairs]
    comet_triples = [triple for outcome in outcomes for triple in outcome.comet_triples]

    iou_metric = MetricValue.measured_value(
        sum(float(outcome.record["iou"]["value"] or 0.0) for outcome in outcomes) / len(outcomes),
        pages=len(outcomes),
    )
    cer_metric = corpus_cer([hyp for hyp, _ref in all_cer_pairs], [ref for _hyp, ref in all_cer_pairs])
    bleu_metric = corpus_bleu([hyp for hyp, _ref in all_bleu_pairs], [ref for _hyp, ref in all_bleu_pairs])
    comet_metric = comet(
        [src for src, _hyp, _ref in comet_triples],
        [hyp for _src, hyp, _ref in comet_triples],
        [ref for _src, _hyp, ref in comet_triples],
    )

    mock = ocr_mode == "mock" or mt_mode == "mock"
    # IoU is *never* mocked: the detector always runs for real.  CER is mocked
    # only when the OCR side is mock, BLEU/COMET only when the MT side is.
    if cer_metric.measured and ocr_mode == "mock":
        cer_metric.mock = True
        cer_metric.note = (
            f"METRICS ON MOCK: OCR text comes from the golden fixture with "
            f"{options.mock_error_rate:.0%} deterministic corruption (no OCR engine installed)"
        )
    if bleu_metric.measured and mt_mode == "mock":
        bleu_metric.mock = True
        bleu_metric.note = (
            f"METRICS ON MOCK: hypothesis is the reference translation with "
            f"{options.mock_error_rate:.0%} deterministic token noise (no MT provider configured)"
        )
    if comet_metric.measured and (ocr_mode == "mock" or mt_mode == "mock"):
        comet_metric.mock = True
    if iou_metric.measured:
        detectors = sorted({str(outcome.record.get("detector", "")) for outcome in outcomes if outcome.record})
        iou_metric.note = "measured on the real detector output (not mocked)"
        iou_metric.detail["detector"] = ",".join(name for name in detectors if name) or "unknown"

    # per-page CER/BLEU for the record
    for outcome in outcomes:
        pairs = outcome.cer_pairs
        page_cer = corpus_cer([hyp for hyp, _ref in pairs], [ref for _hyp, ref in pairs])
        page_bleu = corpus_bleu([hyp for hyp, _ref in outcome.bleu_pairs], [ref for _hyp, ref in outcome.bleu_pairs])
        outcome.record["cer"] = page_cer.value
        outcome.record["bleu"] = page_bleu.value

    thresholds = {
        "cer_max": options.fail_under_cer,
        "iou_min": options.fail_under_iou,
        "bleu_min": options.fail_under_bleu,
        "comet_min": options.fail_under_comet,
    }
    checks = [
        _check("iou", iou_metric, options.fail_under_iou, direction="min"),
        _check("cer", cer_metric, options.fail_under_cer, direction="max"),
        _check("bleu", bleu_metric, options.fail_under_bleu, direction="min"),
        _check("comet", comet_metric, options.fail_under_comet, direction="min"),
    ]
    failed = [check for check in checks if check.get("gated") and not check.get("ok")]

    notes: list[str] = []
    if ocr_mode == "mock":
        notes.append(
            "METRICS ON MOCK (OCR): no OCR engine installed -> CER uses the fixture text with deterministic noise"
        )
    if mt_mode == "mock":
        notes.append(
            "METRICS ON MOCK (MT): no configured provider -> BLEU/COMET use the reference translation with "
            "deterministic noise"
        )
    notes.append("IoU is measured on the real detector output; golden pages are synthetically generated")
    if plan.degraded:
        notes.append(
            f"inpainting '{plan.requested}' degraded to '{plan.mode}' ({plan.backend}): "
            + "; ".join(plan.warnings)
        )
    if gaps:
        notes.append(
            ("coverage gaps: " if coverage_enforced else "coverage gaps (not enforced with --limit): ")
            + ", ".join(gaps)
        )
    warnings_all: list[str] = []
    for outcome in outcomes:
        for warning in outcome.warnings:
            if warning not in warnings_all:
                warnings_all.append(warning)

    det_backend = ",".join(
        sorted({str(outcome.record.get("detector", "")) for outcome in outcomes if outcome.record.get("detector")})
    ) or "unknown"
    report: dict[str, Any] = {
        "version": VERSION,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "golden_dir": str(Path(options.golden_dir)),
        "mode": {
            "ocr_source": ocr_mode,
            "mt_source": mt_mode,
            "detector": options.detector,
            "detector_resolved": det_backend,
            "device": detect.resolve_device(options.device),
            "inpaint": plan.as_dict(),
            "render": bool(options.render),
            "mock_error_rate": options.mock_error_rate,
        },
        "mock": bool(mock),
        "pages": len(pages),
        "coverage": coverage_of(pages),
        "coverage_required": REQUIRED_COVERAGE,
        "coverage_ok": not gaps,
        "coverage_enforced": coverage_enforced,
        "metrics": {
            "iou": _metric("iou", iou_metric),
            "cer": _metric("cer", cer_metric),
            "bleu": _metric("bleu", bleu_metric),
            "comet": _metric("comet", comet_metric),
        },
        "thresholds": thresholds,
        "checks": checks,
        "passed": not failed and (not gaps or not coverage_enforced),
        "failed_checks": [check["metric"] for check in failed],
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
        "per_page": [outcome.record for outcome in outcomes],
        "notes": notes,
        "warnings": warnings_all,
    }

    if options.strict:
        soft = [
            name
            for name, value in (
                ("iou", iou_metric),
                ("cer", cer_metric),
                ("bleu", bleu_metric),
                ("comet", comet_metric),
            )
            if not value.measured or value.mock
        ]
        if soft:
            report["passed"] = False
            report["failed_checks"] = sorted({*report["failed_checks"], *soft})
            notes.append("--strict: refused mock or skipped metrics: " + ", ".join(soft))

    if options.report_path is not None:
        path = Path(options.report_path)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except OSError as exc:
            raise RuntimeError(f"cannot write the golden report to {path}: {exc}") from exc
        report["report_path"] = str(path)
    return report


# ---------------------------------------------------------------------------
# console output
# ---------------------------------------------------------------------------
def format_report(report: dict[str, Any]) -> str:
    lines: list[str] = []
    mode = report.get("mode", {})
    lines.append(
        f"MangaFlow golden run: {report.get('pages')} pages, "
        f"detector={mode.get('detector_resolved')}/{mode.get('device')}, "
        f"ocr={mode.get('ocr_source')}, mt={mode.get('mt_source')}, "
        f"inpaint={mode.get('inpaint', {}).get('mode')}"
    )
    if report.get("mock"):
        lines.append("  !! MOCK INPUTS: see the metric notes below -- these numbers do not measure real OCR/MT quality")
    lines.append(f"  {'page':<26}{'lang':<6}{'category':<20}{'pred/ref':<10}{'IoU':<8}{'CER':<8}{'BLEU':<8}")
    for record in report.get("per_page", []):
        iou = record.get("iou", {}).get("value")
        cer = record.get("cer")
        bleu = record.get("bleu")
        lines.append(
            f"  {record['page_id']:<26}{record['lang']:<6}{record['category']:<20}"
            f"{str(record['predicted']) + '/' + str(record['reference']):<10}"
            f"{_fmt(iou):<8}{_fmt(cer):<8}{_fmt(bleu):<8}"
        )
    metrics = report.get("metrics", {})
    lines.append("")
    for name in ("iou", "cer", "bleu", "comet"):
        entry = metrics.get(name, {})
        status = entry.get("status", "?")
        value = entry.get("value")
        extra = " (mock)" if entry.get("mock") else ""
        suffix = ""
        if name == "iou" and report.get("thresholds", {}).get("iou_min") is not None:
            suffix = f"  [min {report['thresholds']['iou_min']}]"
        if name == "cer" and report.get("thresholds", {}).get("cer_max") is not None:
            suffix = f"  [max {report['thresholds']['cer_max']}]"
        lines.append(f"  {name.upper():<6}{_fmt(value) if value is not None else status:<10}{extra}{suffix}")
        if entry.get("note"):
            lines.append(f"         note: {entry['note']}")
    coverage = report.get("coverage", {})
    required = report.get("coverage_required", {})
    rendered = ", ".join(f"{key}={coverage.get(key, 0)}/{value}" for key, value in required.items())
    lines.append(f"  coverage: {rendered}{'' if report.get('coverage_ok') else '  <-- GAPS'}")
    for check in report.get("checks", []):
        if check.get("gated"):
            state = "ok" if check.get("ok") else "FAIL"
            lines.append(f"  check {check['metric']}: value={_fmt(check.get('value'))} {state}")
    if report.get("report_path"):
        lines.append(f"  report: {report['report_path']}")
    lines.append(
        f"  RESULT: {'PASS' if report.get('passed') else 'FAIL'}"
        f"{' (mock inputs)' if report.get('mock') else ''} in {report.get('elapsed_ms')} ms"
    )
    return "\n".join(lines)


def _fmt(value: Any) -> str:
    if value is None:
        return "-"
    try:
        return f"{float(value):.4f}"
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return str(value)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m worker.golden",
        description="Run the golden set and gate on IoU / CER / BLEU / COMET.",
    )
    parser.add_argument("--golden-dir", default=str(DEFAULT_GOLDEN_DIR), help="fixture directory")
    parser.add_argument(
        "--report",
        default=str(DEFAULT_GOLDEN_DIR / DEFAULT_REPORT_NAME),
        help="where to write the JSON report",
    )
    parser.add_argument(
        "--fail-under-cer",
        type=float,
        default=None,
        help="fail when the corpus CER is ABOVE this value (e.g. 0.15)",
    )
    parser.add_argument(
        "--fail-under-iou",
        type=float,
        default=None,
        help="fail when the mean detection IoU is BELOW this value (e.g. 0.70)",
    )
    parser.add_argument("--fail-under-bleu", type=float, default=None, help="fail below this BLEU")
    parser.add_argument("--fail-under-comet", type=float, default=None, help="fail below this COMET")
    parser.add_argument("--ocr-source", choices=("auto", "engine", "mock"), default="auto")
    parser.add_argument("--mt-source", choices=("auto", "engine", "mock"), default="auto")
    parser.add_argument("--detector", choices=("auto", "lite", "yolo"), default="auto")
    parser.add_argument("--device", choices=("auto", "cpu", "cuda"), default="auto")
    parser.add_argument("--inpaint-mode", choices=("opencv", "lama", "diffusion", "overlay"), default=None)
    parser.add_argument("--iou-threshold", type=float, default=0.5, help="IoU used to count a match")
    parser.add_argument(
        "--mock-error-rate",
        type=float,
        default=0.12,
        help="deterministic noise rate of the mock OCR/MT (0 disables it)",
    )
    parser.add_argument("--limit", type=int, default=None, help="only run the first N pages")
    parser.add_argument("--no-render", action="store_true", help="skip the render/inpainting stage")
    parser.add_argument("--strict", action="store_true", help="fail when a metric is mocked or skipped")
    parser.add_argument("--json", action="store_true", help="print the full report JSON to stdout")
    parser.add_argument("--quiet", action="store_true", help="only print the RESULT line")
    return parser


def options_from_args(args: argparse.Namespace) -> GoldenOptions:
    return GoldenOptions(
        golden_dir=Path(args.golden_dir),
        report_path=Path(args.report) if args.report else None,
        fail_under_cer=args.fail_under_cer,
        fail_under_iou=args.fail_under_iou,
        fail_under_bleu=args.fail_under_bleu,
        fail_under_comet=args.fail_under_comet,
        ocr_source=args.ocr_source,
        mt_source=args.mt_source,
        detector=args.detector,
        device=args.device,
        iou_threshold=float(args.iou_threshold),
        mock_error_rate=float(args.mock_error_rate),
        render=not args.no_render,
        inpaint_mode=args.inpaint_mode,
        strict=bool(args.strict),
        limit=args.limit,
        quiet=bool(args.quiet),
    )


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    options = options_from_args(args)
    try:
        report = run_golden(options)
    except FileNotFoundError as exc:
        print(f"golden: {exc}", file=sys.stderr)
        return 2
    except RuntimeError as exc:
        print(f"golden: {exc}", file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    elif args.quiet:
        print(f"RESULT: {'PASS' if report['passed'] else 'FAIL'} (pages={report['pages']}, mock={report['mock']})")
    else:
        print(format_report(report))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
