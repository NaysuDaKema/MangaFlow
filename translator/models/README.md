# models/

## `bubble_yolov8n.pt` (YOLOv8 nano, speech-bubble / text-region detector)

The worker looks for the weights at the path in `MANGAFLOW_DETECTOR_WEIGHTS`
(default `models/bubble_yolov8n.pt`, resolved relative to `translator/`).

**If the file is missing the worker still works**: `stages/detect.py` falls back
to the dependency-free numpy/Pillow detector (adaptive binarisation + connected
components).  `GET /health` then reports `"models": {"detector": false}` and every
`/translate-page` response carries a warning that says which detector was used.

### Where to get weights

* Train your own (below) -- a single-class "text bubble" model is enough and
  converges quickly on ~200-500 annotated pages.
* Ultralytics' `yolov8n.pt` COCO checkpoint is **not** a bubble detector, but it
  is a good backbone to fine-tune from (start from it, not from scratch).

### Dataset format (YOLO)

```
models/dataset/
├── images/{train,val}/*.jpg
├── labels/{train,val}/*.txt        # "0 cx cy w h" normalised, one line per bubble
└── data.yaml
```

`data.yaml`:

```yaml
path: ./models/dataset
train: images/train
val: images/val
names:
  0: bubble
```

Annotate with any YOLO-compatible tool (Label Studio, CVAT, labelImg,
Roboflow).  Label the **whole speech balloon** (including the tail) -- the
renderer erases everything inside the detected polygon and typesets the
translation into the box, so a generous box gives the layout room it needs.

### Training / fine-tuning

```bash
pip install -r requirements-full.txt

# fine-tune from the COCO nano checkpoint
yolo detect train \
  model=yolov8n.pt \
  data=models/dataset/data.yaml \
  epochs=100 imgsz=1024 batch=8 patience=25 \
  project=models/runs name=bubble

# sanity check + copy the best weights into place
yolo detect predict model=models/runs/bubble/weights/best.pt source=samples/ save=True
cp models/runs/bubble/weights/best.pt models/bubble_yolov8n.pt
```

Notes:

* `imgsz=1024` (or 1280) matters: manga pages are tall and bubbles are small.
* Extra useful classes: `0: bubble`, `1: narration` (rectangular caption boxes),
  `2: sfx` (sound effects you may want to leave untouched).
* Segmentation (`yolo segment train`) gives polygons for curved balloons; the
  detector already consumes `result.masks` when the model provides them.
* Export for CPU-only deployments: `yolo export model=models/bubble_yolov8n.pt format=onnx`.

### Verifying

```bash
curl -s localhost:8100/health | python -m json.tool    # "detector": true
```

`MANGAFLOW_DETECTOR_MODE=yolo` forces the neural path (and surfaces a warning if
the weights or ultralytics are missing); `lite` forces the numpy fallback.

## `lama.onnx` (LaMa inpainting, optional, D-06)

`MANGAFLOW_INPAINT_MODE=lama` uses a LaMa ONNX checkpoint at
`MANGAFLOW_LAMA_WEIGHTS` (default `models/lama.onnx`).  Requirements are
deliberately strict -- **weights + `onnxruntime` + a GPU provider** -- because
the whole point of the decision is interactive latency:

* weights missing -> warning + `opencv` (this is the normal state of a lite
  install, and it is *not* an error),
* `onnxruntime` missing -> warning + `opencv`,
* no `CUDAExecutionProvider`/`TensorrtExecutionProvider` -> warning + `opencv`.

The model is fed an RGB crop (`[1,3,H,W]`, 0..1) and a binary mask
(`[1,1,H,W]`, 1 = erase) and must return the inpainted crop in the same shape;
crops larger than 1024 px are downscaled and upscaled back.  Export a checkpoint
you are allowed to use with:

```bash
pip install -r requirements-full.txt onnx onnxruntime-gpu
python -c "import torch, torch.onnx; print('see the LaMa repo export script')"
# then drop the result at translator/models/lama.onnx (git-ignored) and run
MANGAFLOW_INPAINT_MODE=lama python run.py
```

Diffusion inpainting (`MANGAFLOW_INPAINT_MODE=diffusion`) is a third, explicitly
opt-in path that needs `torch` + `diffusers` + a GPU and is never selected
automatically.
