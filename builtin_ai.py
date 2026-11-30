"""Built-in AI line detector: M-LSD tiny (ONNX) running inside the app with onnxruntime."""
import os
import sys

import numpy as np
from PIL import Image

import ai_runner as R
import tracer

ENGINE_NAME = "M-LSD tiny (built-in)"
MODEL_FILE = "mlsd_fp16.onnx"
_session = None


def find_model(cfg=None):
    cands = []
    if cfg and cfg.get("builtin_model"):
        cands.append(cfg["builtin_model"])
    for base in (getattr(sys, "_MEIPASS", None), os.path.dirname(os.path.abspath(__file__)), os.getcwd()):
        if base:
            cands.append(os.path.join(base, "models", MODEL_FILE))
    for c in cands:
        if os.path.exists(c):
            return c
    raise FileNotFoundError(
        "Built-in AI model not found. Run 'python download_models.py' (source) or use the "
        "GitHub-built .exe, which already contains it.")


def get_session(cfg=None):
    global _session
    if _session is None:
        import onnxruntime as ort
        _session = ort.InferenceSession(find_model(cfg), providers=["CPUExecutionProvider"])
    return _session


# ---------------------------------------------------------------- decoding
def _sigmoid(x):
    return 1.0 / (1.0 + np.exp(-x))


def _maxfilter3(a):
    p = np.pad(a, 1, mode="constant", constant_values=-np.inf)
    out = a.copy()
    for dy in range(3):
        for dx in range(3):
            out = np.maximum(out, p[dy:dy + a.shape[0], dx:dx + a.shape[1]])
    return out


def topk_from_raw(raw, k=200):
    """Raw 9-channel map (9,h,w) -> (pts yx, scores, vmap(h,w,4)). Channel 0 = centre, 1:5 = displacement."""
    heat = _sigmoid(raw[0])
    heat = heat * (_maxfilter3(heat) == heat)
    flat = heat.ravel()
    idx = np.argsort(-flat)[:k]
    pts = np.stack([idx // heat.shape[1], idx % heat.shape[1]], axis=1)
    return pts, flat[idx], raw[1:5].transpose(1, 2, 0)


def decode_outputs(outs, score_thr=0.1, dist_thr=4.0):
    """Handles both TFLite-style decoded outputs (pts, scores, vmap) and a raw 9-channel map.
    Returns segments in the model's INPUT pixel coordinates."""
    pts = scores = vmap = raw = None
    for o in outs:
        t = np.asarray(o)
        if t.ndim >= 2 and t.shape[0] == 1:   # drop the batch dimension
            t = t[0]
        if t.ndim == 3 and t.shape[-1] == 4:
            vmap = t
        elif t.ndim == 3 and t.shape[0] == 9:
            raw = t
        elif t.ndim == 3 and t.shape[-1] == 9:
            raw = t.transpose(2, 0, 1)
        elif t.ndim == 2 and t.shape[-1] == 2:
            pts = t
        elif t.ndim == 1 and t.size <= 4096:
            scores = t
    if raw is not None and (pts is None or scores is None or vmap is None):
        pts, scores, vmap = topk_from_raw(raw)
    if pts is None or scores is None or vmap is None:
        raise RuntimeError("Unexpected model outputs, shapes: " + str([np.asarray(o).shape for o in outs]))
    return R.decode_mlsd(pts, scores, vmap, score_thr, dist_thr), vmap.shape[0]


def make_input(sess, rgb_tile):
    """Build the model input from a (S,S,3) uint8 tile, following the model's declared layout/dtype."""
    inp = sess.get_inputs()[0]
    shape, dtype = list(inp.shape), np.float16 if "float16" in inp.type else np.float32
    x = rgb_tile.astype(np.float32)                       # raw 0..255, as the official models expect
    if shape[-1] == 4:                                    # NHWC RGBA (official TFLite layout)
        x = np.concatenate([x, np.ones(x.shape[:2] + (1,), np.float32)], -1)[None]
    elif len(shape) == 4 and shape[1] == 4:               # NCHW RGBA
        x = np.concatenate([x, np.ones(x.shape[:2] + (1,), np.float32)], -1).transpose(2, 0, 1)[None]
    elif len(shape) == 4 and shape[1] == 3:               # NCHW RGB
        x = x.transpose(2, 0, 1)[None]
    else:                                                 # NHWC RGB
        x = x[None]
    return inp.name, x.astype(dtype)


# ---------------------------------------------------------------- main entry
def detect(pil_img, cfg=None, dpi=200, min_len_mm=5.0, gap_mm=1.5, threshold=0.1,
           poll=None, session=None, verify=True, mode="Clean / digital plot", declutter=True):
    cfg = cfg or {}
    sess = session or get_session(cfg)
    size = int((sess.get_inputs()[0].shape[1] if sess.get_inputs()[0].shape[-1] in (3, 4)
                else sess.get_inputs()[0].shape[2]) or 512)
    tile = int(cfg.get("tile") or size)
    overlap = int(cfg.get("overlap") or 64)
    arr = np.array(pil_img.convert("RGB"))
    H, W = arr.shape[:2]
    segs = []
    for y0 in R.tile_origins(H, tile, overlap):
        for x0 in R.tile_origins(W, tile, overlap):
            crop = arr[y0:y0 + tile, x0:x0 + tile]
            canvas = np.full((tile, tile, 3), 255, np.uint8)
            canvas[:crop.shape[0], :crop.shape[1]] = crop
            if tile != size:
                canvas = np.array(Image.fromarray(canvas).resize((size, size), Image.BILINEAR))
            name, x = make_input(sess, canvas)
            outs = sess.run(None, {name: x})
            found, map_size = decode_outputs(outs, threshold, 4.0)
            f = (size / map_size) * (tile / size)
            for a, b, c, d in found * f:
                segs.append([a + x0, b + y0, c + x0, d + y0])
            if poll:
                poll()
    return tracer.postprocess_segments(segs, dpi=dpi, min_len_mm=min_len_mm, gap_mm=gap_mm,
                                       image=pil_img if verify else None, mode=mode, declutter=declutter)
