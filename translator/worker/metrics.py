"""Quality metrics for the golden set: IoU, CER, BLEU and COMET.

Everything that can be computed without ML dependencies is implemented here in
pure Python/numpy so the lite install can still measure a page:

======================  ===========================================================
``iou``                 detection quality: best IoU of every reference box against
                        the predicted boxes (+ precision/recall at a threshold)
``cer``                 OCR quality: character error rate (Levenshtein / |ref|)
``bleu``                translation quality: corpus BLEU-4 with brevity penalty and
                        add-one smoothing (CJK tokens are split per character)
``comet``               translation quality: neural metric; **only** computed when
                        ``unbabel-comet`` + torch are installed, otherwise reported
                        as ``skipped`` with the exact reason
======================  ===========================================================

Every metric returns a :class:`MetricValue`, so a report can say *why* a number is
missing instead of silently printing ``0.0``.  A value computed on synthetic or
mocked input is marked ``mock=True`` and must be reported as such.
"""

from __future__ import annotations

import logging
import math
import os
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

log = logging.getLogger("mangaflow.worker.metrics")

Box = Sequence[float]

#: ``tokenize``: one token per CJK character, one token per Latin/Cyrillic word.
_TOKEN_RE = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7a3]|[^\W_]+", re.UNICODE)

DEFAULT_COMET_MODEL = "wmt22-comet-da"


@dataclass
class MetricValue:
    """One measured (or refused) metric."""

    value: float | None = None
    status: str = "skipped"  # measured | skipped | failed
    mock: bool = False
    note: str = ""
    detail: dict[str, Any] = field(default_factory=dict)

    @property
    def measured(self) -> bool:
        return self.status == "measured" and self.value is not None

    def as_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "value": None if self.value is None else round(float(self.value), 6),
            "status": self.status,
            "mock": bool(self.mock),
        }
        if self.note:
            payload["note"] = self.note
        if self.detail:
            payload["detail"] = self.detail
        return payload

    @classmethod
    def measured_value(cls, value: float, *, mock: bool = False, note: str = "", **detail: Any) -> MetricValue:
        return cls(value=float(value), status="measured", mock=mock, note=note, detail=detail)

    @classmethod
    def skipped(cls, reason: str, *, mock: bool = False, **detail: Any) -> MetricValue:
        return cls(value=None, status="skipped", mock=mock, note=reason, detail=detail)

    @classmethod
    def failed(cls, reason: str, **detail: Any) -> MetricValue:
        return cls(value=None, status="failed", note=reason, detail=detail)


# ---------------------------------------------------------------------------
# detection: IoU
# ---------------------------------------------------------------------------
def normalize_box(box: Box) -> tuple[float, float, float, float]:
    """Accept ``[x, y, w, h]`` or ``[x0, y0, x1, y1]``; return ``(x0, y0, x1, y1)``."""
    values = [float(value) for value in box]
    if len(values) != 4:
        raise ValueError(f"a box needs 4 numbers, got {len(values)}")
    x, y, w, h = values
    if w <= 0 or h <= 0:  # already xyxy
        return x, y, w, h
    return x, y, x + w, y + h


def iou(box_a: Box, box_b: Box) -> float:
    """Intersection over union of two boxes (``[x, y, w, h]`` by default)."""
    ax0, ay0, ax1, ay1 = normalize_box(box_a)
    bx0, by0, bx1, by1 = normalize_box(box_b)
    inter_w = max(0.0, min(ax1, bx1) - max(ax0, bx0))
    inter_h = max(0.0, min(ay1, by1) - max(ay0, by0))
    inter = inter_w * inter_h
    area_a = max(0.0, ax1 - ax0) * max(0.0, ay1 - ay0)
    area_b = max(0.0, bx1 - bx0) * max(0.0, by1 - by0)
    union = area_a + area_b - inter
    return float(inter / union) if union > 0 else 0.0


def match_boxes(predicted: Sequence[Box], reference: Sequence[Box], *, threshold: float = 0.5) -> dict[str, Any]:
    """Greedy IoU matching of predicted against reference boxes.

    ``mean_iou`` averages the *best* IoU of every reference box (an unmatched
    reference contributes 0), which is the number the golden CLI gates on.
    """
    pairs: list[tuple[float, int, int]] = []
    for ref_index, ref_box in enumerate(reference):
        for pred_index, pred_box in enumerate(predicted):
            value = iou(pred_box, ref_box)
            if value > 0:
                pairs.append((value, ref_index, pred_index))
    pairs.sort(reverse=True)

    used_ref: set[int] = set()
    used_pred: set[int] = set()
    matched: list[dict[str, Any]] = []
    for value, ref_index, pred_index in pairs:
        if value < threshold or ref_index in used_ref or pred_index in used_pred:
            continue
        used_ref.add(ref_index)
        used_pred.add(pred_index)
        matched.append({"ref": ref_index, "pred": pred_index, "iou": round(value, 4)})

    best_per_ref = [0.0] * len(reference)
    for ref_index, ref_box in enumerate(reference):
        best = 0.0
        for pred_box in predicted:
            best = max(best, iou(pred_box, ref_box))
        best_per_ref[ref_index] = best

    mean_iou = sum(best_per_ref) / len(best_per_ref) if best_per_ref else 0.0
    precision = len(matched) / len(predicted) if predicted else 0.0
    recall = len(matched) / len(reference) if reference else 0.0
    return {
        "mean_iou": round(float(mean_iou), 4),
        "matched": len(matched),
        "predicted": len(predicted),
        "reference": len(reference),
        "precision": round(float(precision), 4),
        "recall": round(float(recall), 4),
        "threshold": float(threshold),
        "per_reference_iou": [round(value, 4) for value in best_per_ref],
        "pairs": matched,
    }


def mean_iou(predicted: Sequence[Box], reference: Sequence[Box], *, threshold: float = 0.5) -> MetricValue:
    """``MetricValue`` wrapper around :func:`match_boxes`."""
    report = match_boxes(predicted, reference, threshold=threshold)
    return MetricValue.measured_value(
        report["mean_iou"],
        precision=report["precision"],
        recall=report["recall"],
        matched=report["matched"],
        reference=report["reference"],
        predicted=report["predicted"],
    )


# ---------------------------------------------------------------------------
# OCR: CER
# ---------------------------------------------------------------------------
_WS_RE = re.compile(r"\s+")


def normalize_text(text: str | None) -> str:
    """Collapse whitespace; used before every text metric."""
    return _WS_RE.sub(" ", str(text or "")).strip()


def levenshtein(source: str, target: str) -> int:
    """Edit distance with a two-row DP (insert/delete/substitute = 1)."""
    if source == target:
        return 0
    if not source:
        return len(target)
    if not target:
        return len(source)
    previous = list(range(len(target) + 1))
    for i, source_char in enumerate(source, start=1):
        current = [i]
        for j, target_char in enumerate(target, start=1):
            cost = 0 if source_char == target_char else 1
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost))
        previous = current
    return previous[-1]


def cer(hypothesis: str | None, reference: str | None) -> float:
    """Character error rate of one pair (``0.0`` is perfect, ``1.0`` = "all wrong")."""
    hyp = normalize_text(hypothesis)
    ref = normalize_text(reference)
    if not ref:
        return 0.0 if not hyp else 1.0
    return float(levenshtein(hyp, ref)) / float(len(ref))


def corpus_cer(hypotheses: Sequence[str], references: Sequence[str]) -> MetricValue:
    """Length-weighted CER over a whole corpus (what the CLI gates on)."""
    if not references:
        return MetricValue.skipped("no reference text in the golden set")
    total_distance = 0
    total_length = 0
    per_item: list[float] = []
    for index, reference in enumerate(references):
        hypothesis = hypotheses[index] if index < len(hypotheses) else ""
        total_distance += levenshtein(normalize_text(hypothesis), normalize_text(reference))
        total_length += max(1, len(normalize_text(reference)))
        per_item.append(round(cer(hypothesis, reference), 4))
    value = float(total_distance) / float(max(1, total_length))
    return MetricValue.measured_value(value, per_pair=per_item, distance=total_distance, characters=total_length)


# ---------------------------------------------------------------------------
# translation: BLEU
# ---------------------------------------------------------------------------
def tokenize(text: str | None) -> list[str]:
    """Word tokens, with CJK characters split one per token."""
    return _TOKEN_RE.findall(str(text or ""))


def _ngrams(tokens: Sequence[str], size: int) -> Counter[tuple[str, ...]]:
    return Counter(tuple(tokens[index : index + size]) for index in range(len(tokens) - size + 1))


def sentence_bleu(hypothesis: str | None, reference: str | None, *, max_n: int = 4) -> float:
    """BLEU of one pair against one reference (add-one smoothed)."""
    hyp = tokenize(hypothesis)
    ref = tokenize(reference)
    if not hyp or not ref:
        return 0.0
    precisions: list[float] = []
    for size in range(1, max(1, max_n) + 1):
        hyp_grams = _ngrams(hyp, size)
        ref_grams = _ngrams(ref, size)
        total = sum(hyp_grams.values())
        if total == 0:
            precisions.append(1.0 if size > len(hyp) else 0.0)
            continue
        clipped = sum(min(count, ref_grams.get(gram, 0)) for gram, count in hyp_grams.items())
        precisions.append((clipped + 1.0) / (total + 1.0))  # add-one smoothing
    if min(precisions) <= 0:
        return 0.0
    score = math.exp(sum(math.log(value) for value in precisions) / len(precisions))
    if len(hyp) < len(ref):
        score *= math.exp(1.0 - len(ref) / len(hyp))
    return float(score)


def corpus_bleu(hypotheses: Sequence[str], references: Sequence[str], *, max_n: int = 4) -> MetricValue:
    """Corpus BLEU-4 with brevity penalty (the number the CLI gates on).

    Orders that no hypothesis reaches (a corpus of two-token lines has no
    3-grams) are dropped and the weights are renormalised, instead of forcing
    the whole score to zero.
    """
    if not references:
        return MetricValue.skipped("no reference translation in the golden set")
    hyp_tokens = [tokenize(item) for item in hypotheses]
    ref_tokens = [tokenize(item) for item in references]
    precisions: list[float] = []
    orders: list[int] = []
    for size in range(1, max(1, max_n) + 1):
        clipped_total = 0
        hyp_total = 0
        for hyp, ref in zip(hyp_tokens, ref_tokens, strict=False):
            hyp_grams = _ngrams(hyp, size)
            ref_grams = _ngrams(ref, size)
            hyp_total += sum(hyp_grams.values())
            clipped_total += sum(min(count, ref_grams.get(gram, 0)) for gram, count in hyp_grams.items())
        if hyp_total <= 0:
            continue
        orders.append(size)
        precisions.append((clipped_total + 1.0) / (hyp_total + 1.0))
    if not precisions:
        return MetricValue.measured_value(0.0, precisions=[], orders=[])
    if min(precisions) <= 0:
        return MetricValue.measured_value(
            0.0,
            precisions=[round(value, 4) for value in precisions],
            orders=orders,
        )
    hyp_length = sum(len(item) for item in hyp_tokens)
    ref_length = sum(len(item) for item in ref_tokens)
    penalty = 1.0 if hyp_length >= ref_length else math.exp(1.0 - ref_length / max(1, hyp_length))
    score = penalty * math.exp(sum(math.log(value) for value in precisions) / len(precisions))
    return MetricValue.measured_value(
        score,
        precisions=[round(value, 4) for value in precisions],
        orders=orders,
        brevity_penalty=round(float(penalty), 4),
        hypothesis_tokens=hyp_length,
        reference_tokens=ref_length,
    )


# ---------------------------------------------------------------------------
# translation: COMET (optional, needs torch)
# ---------------------------------------------------------------------------
def comet_available() -> bool:
    """True when ``unbabel-comet`` and torch can actually be imported."""
    try:  # pragma: no cover - depends on the install
        import torch  # noqa: F401
        from comet import download_model  # noqa: F401
    except Exception:
        return False
    return True


_COMET_CACHE: dict[str, Any] = {}


def _load_comet(model_name: str) -> Any:  # pragma: no cover - needs torch + weights
    cached = _COMET_CACHE.get(model_name)
    if cached is not None:
        return cached
    from comet import download_model, load_from_checkpoint

    path = download_model(model_name)
    model = load_from_checkpoint(path)
    _COMET_CACHE[model_name] = model
    return model


def comet(
    sources: Sequence[str],
    hypotheses: Sequence[str],
    references: Sequence[str],
    *,
    model_name: str | None = None,
    mock: bool = False,
) -> MetricValue:
    """COMET score, or a ``skipped`` :class:`MetricValue` with the exact reason.

    Real COMET needs ``torch`` + ``unbabel-comet`` + a model checkpoint; the lite
    install has none of them, so this returns ``skipped`` instead of raising.
    """
    if not sources or not references:
        return MetricValue.skipped("no source/reference pairs in the golden set")
    if not comet_available():
        return MetricValue.skipped(
            "COMET unavailable: torch/unbabel-comet are not installed "
            "(pip install -r requirements-full.txt, then re-run the golden CLI)"
        )
    resolved = model_name or os.environ.get("MANGAFLOW_COMET_MODEL", DEFAULT_COMET_MODEL)
    try:  # pragma: no cover - needs torch
        model = _load_comet(resolved)
        data = [
            {"src": source, "mt": hypothesis, "ref": reference}
            for source, hypothesis, reference in zip(sources, hypotheses, references, strict=False)
        ]
        output = model.predict(data, batch_size=int(os.environ.get("MANGAFLOW_COMET_BATCH", 8)))
        score = float(getattr(output, "system_score", 0.0) or 0.0)
        return MetricValue.measured_value(score, mock=mock, model=resolved, pairs=len(data))
    except Exception as exc:  # pragma: no cover - host dependent
        log.warning("COMET failed: %s: %s", type(exc).__name__, exc)
        return MetricValue.failed(f"COMET run failed: {type(exc).__name__}: {exc}", model=resolved)


__all__ = [
    "DEFAULT_COMET_MODEL",
    "MetricValue",
    "cer",
    "comet",
    "comet_available",
    "corpus_bleu",
    "corpus_cer",
    "iou",
    "levenshtein",
    "match_boxes",
    "mean_iou",
    "normalize_box",
    "normalize_text",
    "sentence_bleu",
    "tokenize",
]
