#!/usr/bin/env python
"""
Runs an AI line detector in *your* Python environment and writes the segments to JSON.
ScanToPDF calls this script as a subprocess, so PyTorch / TFLite never go into the .exe.

  python ai_runner.py deeplsd --image page.png --out lines.json --repo DeepLSD --weights deeplsd_md.tar
  python ai_runner.py mlsd    --image page.png --out lines.json --model M-LSD_512_large_fp32.tflite
  python ai_runner.py hawp    --image page.png --out lines.json --ckpt hawpv3-imagenet-03a84.pth --repo hawp
"""
import argparse
import json
import os
import subprocess
import sys
import tempfile

import numpy as np
from PIL import Image

Image.MAX_IMAGE_PIXELS = None


# ------------------------------------------------------------------ tiling
def tile_origins(length, tile, overlap):
    if length <= tile:
        return [0]
    return list(range(0, length - tile, tile - overlap)) + [length - tile]


def run_tiled(arr, tile, overlap, fn):
    """Apply fn(crop)->(N,4) segments (crop coords) on overlapping tiles; return full-image coords."""
    H, W = arr.shape[:2]
    out = []
    for y0 in tile_origins(H, tile, overlap):
        for x0 in tile_origins(W, tile, overlap):
            for x1, y1, x2, y2 in fn(arr[y0:y0 + tile, x0:x0 + tile]):
                out.append([x1 + x0, y1 + y0, x2 + x0, y2 + y0])
    return out


# ------------------------------------------------------------------ DeepLSD
def make_deeplsd(a):
    import torch
    sys.path.insert(0, a.repo)
    from deeplsd.models.deeplsd_inference import DeepLSD

    dev = "cuda" if torch.cuda.is_available() else "cpu"
    try:
        ckpt = torch.load(a.weights, map_location=dev, weights_only=False)
    except TypeError:  # older torch
        ckpt = torch.load(a.weights, map_location=dev)
    conf = {"detect_lines": True,
            "line_detection_params": {"merge": False, "filtering": True,
                                      "grad_thresh": a.threshold, "grad_nfa": True}}
    net = DeepLSD(conf)
    net.load_state_dict(ckpt["model"])
    net = net.to(dev).eval()

    def fn(crop):
        gray = crop if crop.ndim == 2 else np.array(Image.fromarray(crop).convert("L"))
        inp = torch.tensor(gray, dtype=torch.float32, device=dev)[None, None] / 255.0
        with torch.no_grad():
            out = net({"image": inp})
        return np.asarray(out["lines"][0], dtype=float).reshape(-1, 4)  # (N,2,2) x,y points

    return fn


# ------------------------------------------------------------------ M-LSD (official tflite)
def _load_tflite(path):
    for mod, attr in (("ai_edge_litert.interpreter", "Interpreter"),
                      ("tflite_runtime.interpreter", "Interpreter"),
                      ("tensorflow.lite", "Interpreter")):
        try:
            m = __import__(mod, fromlist=[attr])
            return getattr(m, attr)(model_path=path)
        except ImportError:
            continue
    raise ImportError("Need ai-edge-litert, tflite-runtime or tensorflow for M-LSD .tflite models")


def decode_mlsd(pts, scores, vmap, score_thr, dist_thr):
    """Official M-LSD decoding. vmap: (h,w,4) displacements in map coords; returns input-size coords."""
    scale = 1.0  # caller multiplies by input_size / map_size
    start, end = vmap[:, :, :2], vmap[:, :, 2:]
    dist = np.sqrt(np.sum((start - end) ** 2, axis=-1))
    segs = []
    for (y, x), s in zip(pts, scores):
        y, x = int(y), int(x)
        if s > score_thr and dist[y, x] > dist_thr:
            dxs, dys, dxe, dye = vmap[y, x]
            segs.append([(x + dxs) * scale, (y + dys) * scale, (x + dxe) * scale, (y + dye) * scale])
    return np.asarray(segs, dtype=float).reshape(-1, 4)


def make_mlsd(a):
    it = _load_tflite(a.model)
    it.allocate_tensors()
    inp, outs = it.get_input_details()[0], it.get_output_details()
    size = int(inp["shape"][1])
    tile = a.tile

    def fn(crop):
        rgb = np.array(Image.fromarray(crop).convert("RGB"))
        canvas = np.full((tile, tile, 3), 255, np.uint8)       # pad edge tiles with white
        canvas[:rgb.shape[0], :rgb.shape[1]] = rgb[:tile, :tile]
        if tile != size:
            canvas = np.array(Image.fromarray(canvas).resize((size, size), Image.BILINEAR))
        x = np.concatenate([canvas.astype(np.float32), np.ones((size, size, 1), np.float32)], -1)[None]
        it.set_tensor(inp["index"], x)
        it.invoke()
        pts = scores = vmap = None
        for d in outs:                                          # identify outputs by shape
            t = it.get_tensor(d["index"])[0]
            if t.ndim == 3 and t.shape[-1] == 4:
                vmap = t
            elif t.ndim == 2 and t.shape[-1] == 2:
                pts = t
            elif t.ndim == 1:
                scores = t
        if pts is None or scores is None or vmap is None:
            raise RuntimeError("Unexpected M-LSD tflite outputs: "
                               + str([it.get_tensor(d['index']).shape for d in outs]))
        segs = decode_mlsd(pts, scores, vmap, a.threshold, a.dist_thr)
        return segs * (size / vmap.shape[0]) * (tile / size)

    return fn


# ------------------------------------------------------------------ HAWP (CLI wrapper)
def hawp_json_to_segments(d, width=None, height=None):
    """Tolerant parser: HAWP/ScaleLSD wireframe JSON -> [[x1,y1,x2,y2], ...]."""
    segs = []
    if "lines_pred" in d:
        segs = [list(map(float, l)) for l in d["lines_pred"]]
    elif "vertices" in d and "edges" in d:
        v = d["vertices"]
        segs = [[v[i][0], v[i][1], v[j][0], v[j][1]] for i, j in d["edges"]]
    else:
        raise ValueError("Unrecognised HAWP JSON keys: " + ", ".join(sorted(d.keys())))
    w, h = d.get("width", width), d.get("height", height)
    if segs and max(max(abs(c) for c in s) for s in segs) <= 1.5 and w and h:  # normalised coords
        segs = [[s[0] * w, s[1] * h, s[2] * w, s[3] * h] for s in segs]
    return segs


def run_hawp(img, a):
    arr = np.array(img.convert("RGB"))
    H, W = arr.shape[:2]
    tmp = tempfile.mkdtemp(prefix="hawp_")
    outdir = os.path.join(tmp, "out")
    os.makedirs(outdir)
    files = []
    for y0 in tile_origins(H, a.tile, a.overlap):
        for x0 in tile_origins(W, a.tile, a.overlap):
            crop = arr[y0:y0 + a.tile, x0:x0 + a.tile]
            p = os.path.join(tmp, f"t_{y0}_{x0}.png")
            Image.fromarray(crop).save(p)
            files.append((p, x0, y0, crop.shape[1], crop.shape[0]))
    cmd = [sys.executable, "-m", "hawp.ssl.predict", "--ckpt", a.ckpt, "--threshold", str(a.threshold),
           "--img", *[f[0] for f in files], "--saveto", outdir, "--ext", "json"]
    r = subprocess.run(cmd, cwd=a.repo or None, capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("hawp.ssl.predict failed:\n" + (r.stderr or r.stdout)[-1500:])
    segs = []
    for p, x0, y0, w, h in files:
        jp = os.path.join(outdir, os.path.splitext(os.path.basename(p))[0] + ".json")
        if not os.path.exists(jp):
            raise RuntimeError(f"HAWP wrote no JSON for {os.path.basename(p)} (files: {os.listdir(outdir)[:5]})")
        with open(jp) as f:
            for s in hawp_json_to_segments(json.load(f), w, h):
                segs.append([s[0] + x0, s[1] + y0, s[2] + x0, s[3] + y0])
    return segs


# ------------------------------------------------------------------ self-test engine (plumbing check)
def make_selftest(a):
    import cv2

    def fn(crop):
        g = crop if crop.ndim == 2 else cv2.cvtColor(crop, cv2.COLOR_RGB2GRAY)
        bw = (g < 128).astype(np.uint8) * 255
        l = cv2.HoughLinesP(bw, 1, np.pi / 180, 40, minLineLength=40, maxLineGap=5)
        return np.zeros((0, 4)) if l is None else l.reshape(-1, 4).astype(float)

    return fn


def main():
    p = argparse.ArgumentParser()
    p.add_argument("engine", choices=["deeplsd", "mlsd", "hawp", "selftest"])
    p.add_argument("--image", required=True)
    p.add_argument("--out", required=True)
    p.add_argument("--repo", default="")
    p.add_argument("--weights", default="")
    p.add_argument("--model", default="")
    p.add_argument("--ckpt", default="")
    p.add_argument("--threshold", type=float, default=None)
    p.add_argument("--dist-thr", type=float, default=4.0, help="M-LSD min length in map px")
    p.add_argument("--tile", type=int, default=512)
    p.add_argument("--overlap", type=int, default=64)
    a = p.parse_args()
    if a.threshold is None:
        a.threshold = {"deeplsd": 3.0, "mlsd": 0.1, "hawp": 0.05, "selftest": 0}[a.engine]

    img = Image.open(a.image)
    if a.engine == "hawp":
        segs = run_hawp(img, a)
    else:
        make = {"deeplsd": make_deeplsd, "mlsd": make_mlsd, "selftest": make_selftest}[a.engine]
        arr = np.array(img.convert("L") if a.engine == "deeplsd" else img.convert("RGB"))
        segs = run_tiled(arr, a.tile, a.overlap, make(a))
    with open(a.out, "w") as f:
        json.dump({"engine": a.engine, "segments": [[float(v) for v in s] for s in segs]}, f)
    print(f"{a.engine}: {len(segs)} raw segments")


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # readable message for the GUI
        print(f"{type(e).__name__}: {e}", file=sys.stderr)
        sys.exit(2)
