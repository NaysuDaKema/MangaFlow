# golden/

Quality gate for the translation worker: 12 **synthetic** pages (drawn with
Pillow by [`build_golden.py`](build_golden.py)) plus per-page ground truth, the
metrics that score a run and the JSON report of the last run.

The set is synthetic on purpose: real manga pages cannot be redistributed, and a
golden set has to be reproducible byte-for-byte in CI. Re-running the generator
on any machine with Pillow produces the same PNGs (no randomness beyond a fixed,
seeded grain field).

## Files

| File | Content |
|---|---|
| `<id>.png` | the page (source spec JSON is embedded as an iTXt chunk `mangaflow:golden`) |
| `<id>.boxes.json` | ground truth: `bbox` (the balloon / lettering region a detector should return), `text_bbox`, `polygon`, `source_text`, `ref_ru` per block |
| `<id>.ref.ru.txt` | the same Russian reference as `<id><TAB><перевод>` lines (`#` comments allowed) |
| `manifest.json` | inventory + coverage |
| `report.json` | written by `python -m worker.golden --report golden/report.json` |

## Composition (>= 12 pages)

| Category | Pages | What it exercises |
|---|---|---|
| `ja_vertical` | `g01`, `g02`, `g03` | Japanese vertical dialogue with furigana/ruby above kanji |
| `ko_webtoon` | `g04`, `g05`, `g06` | Korean webtoon panels, horizontal Hangul, coloured background |
| `zh_manhua` | `g07`, `g08` | Chinese manhua dialogue, horizontal Han |
| `sfx` | `g09`, `g10` | display onomatopoeia over artwork (white flash plate) |
| `horizontal` | `g11` | horizontal Japanese lettering (the Hayai-OCR case of D-05) |
| `complex_background` | `g12` | noisy photo-like background, balloons over it (inpainting) |

`--fail-under-*` runs validate that coverage; `--limit N` smoke runs skip it.

## Commands

```bash
python golden/build_golden.py --check                    # fixtures present?
python -m worker.golden --report golden/report.json \
    --fail-under-cer 0.15 --fail-under-iou 0.70          # CI gate (0/1/2)
python -m worker.golden --strict --mt-source engine      # CI with real keys
curl -s localhost:8100/health | python -m json.tool      # "golden": {...}
curl -s localhost:8100/golden/report                     # the whole report
```

See the "Golden set, metrics and CI" section of [`../README.md`](../README.md)
for what the metrics mean and which secrets a real run needs.

## Honest labels

* **IoU is always real** -- it comes from the detector running on this machine.
* `cer`/`bleu`/`comet` are `"mock": true` whenever the matching engine is absent:
  the hypothesis then comes from the fixture through a deterministic corruption
  (`--mock-error-rate`), so the numbers measure the metric code and the pipeline
  plumbing, **not** an engine's quality. The report says so in `notes`.
* `comet` needs `torch` + `unbabel-comet`; without them it is reported as
  `skipped` with the exact reason instead of a fake `0.0`.
