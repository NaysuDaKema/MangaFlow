# MangaFlow translation worker

FastAPI service that turns an untranslated manga / manhwa / manhua page into a
Russian (or any target-language) page: **detect bubbles -> OCR the lettering ->
machine-translate -> erase and typeset**.

It implements the frozen contract in [`../docs/API.md`](../docs/API.md)
("Translation worker API", port **8100**) field by field, and honours every
variable from section 11 / `translator/.env`.

```
POST /translate-page   JSON or multipart  -> page_hash, blocks[], image_base64
POST /translate-text   {"texts":[...]}    -> {"translations":[...],"engine":...,"cached":[...]}
GET  /health                               -> status, device, models, engines, fonts, golden
GET  /golden/report                        -> the last golden run (golden/report.json)
GET  /cache/stats                          -> {"entries": n, "bytes": n}
DELETE /cache                              -> {"cleared": n}
```

Since v2 the worker also implements the translation decisions of
[`../docs/DECISIONS.md`](../docs/DECISIONS.md): an ordered MT **chain** with
automatic fallback (D-04), a title **glossary** applied through placeholder
tokens, **cross-page** term memory, and **inpainting** with graceful degradation
(D-06).  All of it is optional and backwards compatible.

---

## 1. Install tiers

### Lite (default: no ML models, no GPU, works offline)

```bash
cd translator
python -m venv .venv && . .venv/Scripts/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
python run.py                                          # http://127.0.0.1:8100
curl -s localhost:8100/health
```

What you get: the numpy lite detector, Tesseract OCR when the binary exists
(otherwise a stub that never raises), and the offline `echo` engine. Every
degradation is reported in `warnings` and in `GET /health`.

### Full (real pipeline)

```bash
pip install -r requirements-full.txt      # torch + ultralytics + manga-ocr + paddleocr
# optional but recommended: the tesseract binary
python run.py
```

* `models/bubble_yolov8n.pt` -> YOLOv8 bubble detector (see [`models/README.md`](models/README.md)).
* `fonts/NotoSans-Regular.ttf` -> Cyrillic typesetting (see [`fonts/README.md`](fonts/README.md)).
* `MANGAFLOW_OCR_JA_BACKEND=manga_ocr`, `MANGAFLOW_OCR_CJK_BACKEND=paddle`.
* `MANGAFLOW_MT_ENGINE=yandex|google|libre|ollama` (or keep `echo`).
* `MANGAFLOW_MT_CHAIN` for the fallback order, `MANGAFLOW_INPAINT_MODE=opencv`.

### Docker

```bash
docker build -t mangaflow-translator .                          # lite (~120 MB)
docker build --build-arg INSTALL_FULL=true -t mangaflow-translator .   # full (GBs)
docker run -p 8100:8100 --env-file .env mangaflow-translator
```

The image already ships DejaVu (Cyrillic) and Tesseract, so it runs with no
extra configuration.

---

## 2. Pipeline

```
                bytes ──► decode (EXIF, RGB) ──► optional downscale (MAX_IMAGE_SIDE)
                   │
      ┌────────────┴─────────────┐
      │ cache lookup             │  key = sha256(image_bytes + src + tgt + engine + render_mode)
      └────────────┬─────────────┘  hit -> {"cached": true, page_hash, blocks, image_base64}
                   ▼
  1. DETECT    stages/detect.py     YOLOv8 (lazy import) ── fail/missing ──► numpy lite detector
                                     -> Block(bbox=[x,y,w,h], polygon, confidence, angle)
  2. OCR       stages/ocr.py        per-language routing, padded/upscaled crops, language
                                     re-detection on the crop, stub fallback that never raises
  3. TRANSLATE stages/translate.py  glossary placeholders -> batching (50 items /
                                      5000 chars) -> MT **chain** with fallback ->
                                      placeholder restore; term memory + cross-page
                                      memory; degradation to the source text + warning
  4. RENDER    stages/render.py     inpaint erase (D-06) + typeset (binary-searched
                                      font size, hyphenation, auto contrast)
                   │
                   ▼
             encode PNG ──► cache write (png + json) ──► response (original-pixel bboxes)
```

Everything blocking runs in a worker thread (`asyncio.to_thread`), the request
count is bounded by `asyncio.Semaphore(MANGAFLOW_MAX_CONCURRENCY)` and a page
never fails because one stage degraded: failures become `warnings`.

### MT chain, glossary and cross-page context (v2, D-04)

```
requested engine ──► yandex ──5xx/timeout/quota──► google ──► libre ──► ollama
                    (order comes from MANGAFLOW_MT_CHAIN; `echo` is terminal)
```

* every failure moves the **whole page** to the next configured member and the
  engine that actually produced the text is named in `warnings`
  (`translate: engine 'google' was used for this page (requested 'yandex', …)`);
* a *missing credential* is still a clear `400 not configured` (v1 contract) --
  the chain handles runtime failures, not misconfiguration;
* when the chain is exhausted the source text is kept, as in v1.

The glossary (`glossary` in the request body, or `MANGAFLOW_GLOSSARY`) never lets
a provider see a character name: every matched term is replaced by a token built
from Unicode's private use area (`U+E000…U+E001`), the masked text is translated,
and the tokens are expanded back into the Russian term afterwards.  Entries carry
`case_sensitive` (the `glossaries` column of `docs/CONTRACTS.md` section 5).

The cross-page memory keeps a small LRU of `title_id -> {source: translation}`
pairs; on the next page of the same title those pairs act as an extra glossary,
so a name translated on page 1 is reused verbatim on page 3
(`MANGAFLOW_CROSS_PAGE_CONTEXT=false` disables it, and the optional request field
`context` is passed to LLM engines unchanged).

### Inpainting (v2, D-06)

| `MANGAFLOW_INPAINT_MODE` | Backend | When it is used |
|---|---|---|
| `opencv` (default) | `cv2.inpaint` Telea, or a numpy diffusive fill without OpenCV | always |
| `lama` | LaMa ONNX (`MANGAFLOW_LAMA_WEIGHTS`) | only with weights **and** a GPU provider |
| `diffusion` | Stable Diffusion inpainting | only when explicitly requested **and** torch+diffusers+GPU exist |
| `overlay` | no inpainting: translucent plate over the original lettering | safest fallback |

Nothing here can fail a request: a missing model, a missing GPU or a missing
library degrades to `opencv` (and to `overlay` when the render mode says so) and
adds a warning. `MANGAFLOW_RENDER_MODE=overlay` keeps its v1 meaning.

### Lite detector (no ML dependencies)

`MANGAFLOW_DETECTOR_MODE=auto` tries the YOLO weights first and **always** falls
back to `detect_lite()`:

1. local-mean adaptive binarisation via an integral image (numpy only),
2. run-length connected components (union-find, no scipy/OpenCV),
3. component filter by area / height / aspect / fill-ratio / solidity
   (panel borders, balloon outlines and dotted rules are rejected),
4. row-band line-height estimate, then union of nearby components into lines and
   paragraphs (gaps in units of the line height),
5. block filter (page-sized blobs and solid panels are rejected),
6. polygon expansion plus a short "grow to the balloon outline" walk so the box
   covers the balloon interior without eating the outline.

Stroke geometry is returned per block; the tight lettering box is kept
separately (`Block.text_box`) so the erase mask never touches the balloon line
art even though the typesetting box is bigger.

### Rendering guard rails

* font size is binary-searched between 9 px and the box height,
* padding shrinks (x1, x0.5, x0.25, 0) **before** the font goes under 9 px,
* long Russian words are hyphenated, preferably after a vowel,
* text that still cannot fit is truncated with `…` and reported in `warnings`,
* the ink box is clamped inside `bbox` (verified by `tests/test_render.py`),
* text colour is black or white, chosen from the luminance of the erased region,
* `render_mode=overlay` keeps the original lettering and draws a translucent
  panel + translation instead (safe fallback for hard pages).

---

## 3. API examples

### Health

```bash
curl -s localhost:8100/health
```
```json
{
  "status": "ok",
  "version": "1.0.0",
  "device": "cpu",
  "models": {"detector": true, "ocr_ja": true, "ocr_cjk": true},
  "engines": ["libre", "ollama", "echo"],
  "fonts": ["NotoSans-Regular.ttf"],
  "golden": {"pages": 12, "mock": true, "passed": true, "metrics": {"iou": {"value": 0.7693}}}
}
```
`models.detector` = YOLO weights present **and** ultralytics importable;
`ocr_ja` = Manga-OCR importable; `ocr_cjk` = PaddleOCR importable. `engines`
lists the engines that are actually configured (the URLs for `libre`/`ollama`
default to localhost, `yandex`/`google` need keys) plus `echo`, which is always
there. `golden` is an **additive v2 key** carrying the summary of the last
`python -m worker.golden` run (`null` until one happens); the six keys above are
unchanged for existing clients.

### Translate a page (JSON, URL or base64)

```bash
curl -s -X POST localhost:8100/translate-page \
  -H 'Content-Type: application/json' \
  -d '{"image_url":"https://example.org/1.png","source_lang":"auto","target_lang":"ru","engine":"echo"}' \
  | python -m json.tool
```

```bash
# base64
B64=$(base64 -w0 page.png)
curl -s -X POST localhost:8100/translate-page -H 'Content-Type: application/json' \
  -d "{\"image_base64\":\"$B64\",\"target_lang\":\"ru\"}"

# multipart upload
curl -s -X POST localhost:8100/translate-page \
  -F file=@page.png -F target_lang=ru -F engine=echo
```

Response (contract shape; `image_base64` is omitted when `ocr_only=true`):

```json
{
  "page_hash": "3f9c1a…e0",
  "width": 800, "height": 1200,
  "source_lang": "ja", "target_lang": "ru", "engine": "yandex",
  "cached": false, "elapsed_ms": 4210,
  "blocks": [{
    "id": 0, "bbox": [120, 340, 260, 180],
    "polygon": [[120,340],[380,340],[380,520],[120,520]],
    "source_text": "こんにちは", "translated_text": "Привет",
    "confidence": 0.94, "angle": 0.0, "font_size": 18
  }],
  "image_base64": "iVBORw0KGgo…",
  "image_mime": "image/png",
  "warnings": []
}
```

Emergency switches: `"force": true` bypasses the cache, `"ocr_only": true`
returns text without rendering (`image_base64` omitted), `"render": false`
returns the page with blocks but no typesetting, `"render_mode": "overlay"`
switches the drawing style.

### Translate text only

```bash
curl -s -X POST localhost:8100/translate-text -H 'Content-Type: application/json' \
  -d '{"texts":["こんにちは","ありがとう"],"source_lang":"ja","target_lang":"ru","engine":"echo"}'
```
```json
{"translations":["[ru] こんにちは","[ru] ありがとう"],"engine":"echo","cached":[false,false]}
```
`cached[i]` is `true` when the string came from the term memory (no engine call).
Repeating the same source string inside a page — or across the process — reuses
the previous translation, which is what keeps character names consistent.

### Cache

```bash
curl -s localhost:8100/cache/stats          # {"entries": 412, "bytes": 734003200}
curl -s -X DELETE 'localhost:8100/cache'    # {"cleared": 412}
curl -s -X DELETE 'localhost:8100/cache?older_than_days=30'
```
On-disk layout: `data/cache/<aa>/<hash>.png` + `<hash>.json` (blocks + metadata,
so a cache hit needs no re-render). TTL (`MANGAFLOW_CACHE_TTL_SECONDS`) and
total-size LRU eviction (`MANGAFLOW_CACHE_MAX_BYTES`) are enforced on every
read/write; hit/miss counters are logged.

---

## 4. Translation engines

| `engine` | Needs | Batching | Notes |
|---|---|---|---|
| `echo` (default) | nothing | local | offline passthrough, prefixes `[ru] ` — the app works with no keys/network |
| `yandex` | `MANGAFLOW_YANDEX_API_KEY` + `MANGAFLOW_YANDEX_FOLDER_ID` | `texts[]` in one request | Yandex Translate v2 REST, `Api-Key` header |
| `google` | `MANGAFLOW_GOOGLE_API_KEY` | `q[]` in one request | Google Cloud Translation v2 |
| `libre` | a running LibreTranslate | `q[]` | self-hosted, `MANGAFLOW_LIBRETRANSLATE_URL` |
| `ollama` | a running Ollama | 20 items per chat | local LLM, strict JSON prompt + context/glossary |

* Retries: 3 attempts, exponential backoff (tenacity), **only** on timeouts/5xx/429.
* Permanent failure (bad key, 4xx) keeps the source text for the affected chunk
  and appends a warning — the page still renders.
* `MANGAFLOW_MT_CONTEXT` (story context) and `MANGAFLOW_GLOSSARY`
  (`ルフィ=Луффи,ナミ=Нами`) are fed to the LLM prompt and to the per-page term
  memory, so names stay stable.
* `MANGAFLOW_MT_CHAIN=yandex,google,libre,ollama` is the fallback order (D-04);
  the requested `engine` always goes first and `echo` never falls back.

---

## 5. Environment

All variables (prefix `MANGAFLOW_`, optional `translator/.env`). The first block
is frozen by `docs/API.md` section 11.

| Variable | Default | Meaning |
|---|---|---|
| `MANGAFLOW_WORKER_PORT` | `8100` | listen port |
| `MANGAFLOW_DEVICE` | `auto` | `auto` \| `cpu` \| `cuda` |
| `MANGAFLOW_DETECTOR_WEIGHTS` | `models/bubble_yolov8n.pt` | YOLOv8 weights |
| `MANGAFLOW_OCR_JA_BACKEND` | `manga_ocr` | `manga_ocr` \| `paddle` \| `tesseract` \| `stub` |
| `MANGAFLOW_OCR_CJK_BACKEND` | `paddle` | `paddle` \| `tesseract` \| `stub` |
| `MANGAFLOW_MT_ENGINE` | `echo` | `yandex` \| `google` \| `libre` \| `ollama` \| `echo` |
| `MANGAFLOW_YANDEX_API_KEY` / `_FOLDER_ID` | – | Yandex credentials |
| `MANGAFLOW_GOOGLE_API_KEY` | – | Google credentials |
| `MANGAFLOW_LIBRETRANSLATE_URL` | `http://127.0.0.1:5000` | LibreTranslate |
| `MANGAFLOW_OLLAMA_URL` | `http://127.0.0.1:11434` | Ollama |
| `MANGAFLOW_OLLAMA_MODEL` | `qwen2.5:7b-instruct` | Ollama model |
| `MANGAFLOW_FONT_PATH` | `fonts/NotoSans-Regular.ttf` | Cyrillic TTF |
| `MANGAFLOW_CACHE_DIR` | `./data/cache` | disk cache |

Extensions: `WORKER_HOST`, `WORKER_TOKEN`, `LOG_LEVEL`, `RELOAD`, `DETECTOR_MODE`,
`DETECTOR_CONF`, `LITE_*`, `OCR_UPSCALE`, `OCR_PAD_RATIO`, `TESSERACT_CMD`,
`MANGA_OCR_MODEL`, `MT_TIMEOUT`, `MT_BATCH_ITEMS`, `MT_BATCH_CHARS`, `MT_CONTEXT`,
`GLOSSARY`, `SUPPORTED_TARGET_LANGS`, `RENDER_MODE`, `RENDER_MIN_FONT`,
`RENDER_PADDING_RATIO`, `RENDER_FEATHER`, `MAX_IMAGE_SIDE`, `CACHE_TTL_SECONDS`,
`CACHE_MAX_BYTES`, `CACHE_ENABLED`, `MAX_CONCURRENCY`, `MAX_UPLOAD_BYTES`,
`HTTP_TIMEOUT`, `IMAGE_FETCH_TIMEOUT`, `ALLOW_PRIVATE_IMAGE_HOSTS`, `USER_AGENT`.

v2 additions (`docs/CONTRACTS.md` section 7): `MT_CHAIN`, `GLOSSARY_ENABLED`,
`CROSS_PAGE_CONTEXT`, `INPAINT_MODE`, `CROSS_PAGE_TERMS`, `CROSS_PAGE_MAX_TITLES`,
`CROSS_PAGE_MAX_TERMS`, `LAMA_WEIGHTS`, `INPAINT_RADIUS`,
`INPAINT_DIFFUSION_MODEL`, `INPAINT_DIFFUSION_STEPS`, `GOLDEN_DIR`,
`GOLDEN_REPORT`, `GOLDEN_IOU_THRESHOLD`, `COMET_MODEL`.
See [`.env.example`](.env.example).

---

## 6. Errors

| Status | When |
|---|---|
| 400 | no image provided / more than one image source / unsupported target language / unsupported engine / unconfigured engine / undecodable image / payload or image too large / private `image_url` |
| 401 | `MANGAFLOW_WORKER_TOKEN` is set and the bearer token is wrong |
| 422 | pydantic validation error (FastAPI default body) |
| 500 | unexpected bug (the page-level stages degrade instead of raising) |

Error body is always `{"detail": "<human readable>"}` (docs/API.md conventions).
Image bytes and API keys are never logged.

---

## 7. Tests

```bash
pip install -r requirements.txt pytest
python -m pytest -q          # from translator/
```

The suite runs with **no ML models at all**: the synthetic page is generated with
Pillow, detection uses the lite fallback, OCR uses the stub and translation uses
`echo`. It covers the health/list contract, the whole section 11 env table, cache
key/TTL/LRU/clear, script detection, render guard rails (fit, hyphenation, no
overflow, Cyrillic), the text endpoint, a full lite page run, the MT chain
fallback, the glossary placeholder round-trip, the cross-page memory, inpainting
degradation, the frozen response key sets and the golden CLI.

`python -m compileall -q translator` (from the repo root) is enough for a quick
syntax check; the CV stages import with only Pillow + numpy installed.

---

## 8. Golden set, metrics and CI

`golden/` holds a **synthetic** 12-page set (Japanese vertical with furigana,
Korean webtoon, Chinese manhua, SFX over artwork, horizontal text, complex
background) with per-page ground truth. Each page ships three files: the PNG, a
`*.boxes.json` (balloon bboxes, source text, Russian reference) and a
`*.ref.ru.txt` (`<id><TAB><перевод>`). Regenerate with:

```bash
python golden/build_golden.py          # writes PNG + boxes.json + ref.ru.txt + manifest.json
python golden/build_golden.py --check  # verify the checked-in set is complete
```

Run the metrics and gate on them:

```bash
python -m worker.golden --report golden/report.json \
    --fail-under-cer 0.15 --fail-under-iou 0.70
echo $?     # 0 = thresholds met, 1 = a threshold failed, 2 = broken set/config
```

| Metric | Meaning | Gate |
|---|---|---|
| `iou` | mean best IoU per reference box (detection) | `--fail-under-iou` (fail below) |
| `cer` | length-weighted character error rate (OCR) | `--fail-under-cer` (fail **above**) |
| `bleu` | corpus BLEU-4 with brevity penalty (translation) | `--fail-under-bleu` |
| `comet` | neural COMET (`unbabel-comet`, needs torch) | `--fail-under-comet` |

The detector always runs for real. OCR and MT only run for real when the engine
is installed **and** configured; otherwise the runner falls back to a documented
deterministic mock, sets `"mock": true` on the affected metrics, prints a
`MOCK INPUTS` banner and records the reason in `notes`. `--strict` refuses
mocked or skipped metrics (use it in CI with real credentials); a skipped metric
never fails a plain run. The full report lands in `golden/report.json` and its
summary in `GET /health` (`golden`), the raw document in `GET /golden/report`.

### CI secrets for a real golden run

| Secret | Used by |
|---|---|
| `MANGAFLOW_YANDEX_API_KEY` + `MANGAFLOW_YANDEX_FOLDER_ID` | `--mt-source engine` via the Yandex chain head |
| `MANGAFLOW_GOOGLE_API_KEY` | chain fallback (`google`) |
| *(optional)* `MANGAFLOW_LIBRE_API_KEY` | self-hosted LibreTranslate |
| *(optional)* `MANGAFLOW_COMET_MODEL` | COMET checkpoint name (still needs torch) |

No secret is needed for the lite tier: OCR/TE mock fallbacks keep the command
runnable on a laptop, and `--ocr-source engine`/`--mt-source engine` fail fast
(exit 2) with a plain-language message when the engine is absent.

### Recorded lite run

`data/_selftest_before.png` / `data/_selftest_after.png` are the synthetic page
before and after a full lite run (numpy detector -> stub OCR -> `echo` engine ->
renderer). `data/_selftest_after_ru.png` is the same page typeset with
representative Russian dialogue, which is the useful one to eyeball: the original
lettering is erased, the balloon outlines survive, and the translation is
centred/left-aligned per block without ever leaving its box.
