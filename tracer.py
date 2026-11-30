"""Raster -> vector line tracing and DXF export (OpenCV + numpy + ezdxf)."""
import math

import cv2
import numpy as np

MAX_SIDE = 5000  # larger images are downscaled for tracing, results scaled back


def _binarize(gray, mode, px_mm=7.9, declutter=True):
    if mode == "Scan (uneven paper)":
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        bw = cv2.adaptiveThreshold(gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
                                   cv2.THRESH_BINARY_INV, 35, 12)
    else:  # clean / digital plot
        _, bw = cv2.threshold(gray, 0, 255, cv2.THRESH_BINARY_INV + cv2.THRESH_OTSU)
    # drop tiny specks (dust, noise)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(bw, connectivity=8)
    bw_w, bw_h = stats[:, cv2.CC_STAT_WIDTH], stats[:, cv2.CC_STAT_HEIGHT]
    ext = np.maximum(bw_w, bw_h)
    aspect = ext / np.maximum(np.minimum(bw_w, bw_h), 1)
    drop = stats[:, cv2.CC_STAT_AREA] < 6
    if declutter:
        # text, numbers and tiny symbols: short compact blobs. Keep long/large/thin shapes.
        drop |= (ext < 18 * px_mm) & (aspect < 6)
    drop[0] = False  # background label
    if drop.any():
        bw[drop[labels]] = 0
    return bw


def _skeleton(bw, max_iter=8):
    """Morphological (Lantuejoul) skeleton: thick strokes -> ~1px centre lines."""
    kernel = cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3))
    skel = np.zeros_like(bw)
    cur = bw.copy()
    for _ in range(max_iter):
        opened = cv2.morphologyEx(cur, cv2.MORPH_OPEN, kernel)
        skel = cv2.bitwise_or(skel, cv2.subtract(cur, opened))
        cur = cv2.erode(cur, kernel)
        if not cv2.countNonZero(cur):
            break
    return skel


def _merge(segs, ang_tol, dist_tol, gap):
    """Merge collinear / overlapping / near-touching segments into longer lines."""
    if not segs:
        return []
    s = np.asarray(segs, dtype=float)
    ang = np.degrees(np.arctan2(s[:, 3] - s[:, 1], s[:, 2] - s[:, 0])) % 180.0
    theta = np.radians(ang)
    ux, uy = np.cos(theta), np.sin(theta)
    nx, ny = -uy, ux
    rho = nx * s[:, 0] + ny * s[:, 1]
    t1 = ux * s[:, 0] + uy * s[:, 1]
    t2 = ux * s[:, 2] + uy * s[:, 3]
    ta, tb = np.minimum(t1, t2), np.maximum(t1, t2)
    abin = (ang // ang_tol).astype(int)

    out = []
    order = np.lexsort((rho, abin))
    i, n = 0, len(order)
    while i < n:
        # cluster: same angle bin, rho chained within dist_tol
        j = i
        while (j + 1 < n and abin[order[j + 1]] == abin[order[i]]
               and rho[order[j + 1]] - rho[order[j]] <= dist_tol):
            j += 1
        idx = order[i:j + 1]
        i = j + 1
        length = tb[idx] - ta[idx]
        w = np.maximum(length, 1e-6)
        th = math.atan2(np.sum(w * np.sin(theta[idx])), np.sum(w * np.cos(theta[idx])))
        r = float(np.sum(w * rho[idx]) / np.sum(w))
        cx, cy = math.cos(th), math.sin(th)
        # re-project interval ends on the fitted direction
        sub = idx[np.argsort(ta[idx])]
        cur_a, cur_b = ta[sub[0]], tb[sub[0]]
        spans = []
        for k in sub[1:]:
            if ta[k] <= cur_b + gap:
                cur_b = max(cur_b, tb[k])
            else:
                spans.append((cur_a, cur_b))
                cur_a, cur_b = ta[k], tb[k]
        spans.append((cur_a, cur_b))
        for a, b in spans:
            out.append((cx * a - cy * r, cy * a + cx * r, cx * b - cy * r, cy * b + cx * r))
    return out


def _ortho_snap(segs, tol_deg):
    res = []
    for x1, y1, x2, y2 in segs:
        a = math.degrees(math.atan2(y2 - y1, x2 - x1)) % 180.0
        if a < tol_deg or a > 180 - tol_deg:      # horizontal
            y = (y1 + y2) / 2
            res.append((x1, y, x2, y))
        elif abs(a - 90) < tol_deg:               # vertical
            x = (x1 + x2) / 2
            res.append((x, y1, x, y2))
        else:
            res.append((x1, y1, x2, y2))
    return res


def verify_segments(segs, pil_img, dpi=200, mode="Clean / digital plot", tol_mm=0.4,
                    gap_mm=1.5, min_len_mm=5.0, declutter=True):
    """Keep only the parts of proposed segments that really lie on ink, and centre them on it.

    AI detectors hallucinate lines in white space and extend real ones past their ends; this
    trims every proposal to the drawn pixels (gaps up to gap_mm are bridged, e.g. dashes)."""
    gray = np.array(pil_img.convert("L"))
    H, W = gray.shape
    px_mm = dpi / 25.4
    ink = _binarize(gray, mode, px_mm, declutter=declutter) > 0
    tol = max(1, int(round(tol_mm * px_mm)))
    near = cv2.dilate(ink.astype(np.uint8), np.ones((2 * tol + 1, 2 * tol + 1), np.uint8)) > 0
    gap_px = max(2, int(gap_mm * px_mm))
    min_len = max(8, int(min_len_mm * px_mm))
    offs = np.arange(-tol, tol + 1)
    out = []
    for x1, y1, x2, y2 in segs:
        L = math.hypot(x2 - x1, y2 - y1)
        if L < min_len:
            continue
        n = int(L) + 1
        t = np.linspace(0.0, 1.0, n)
        xs, ys = x1 + (x2 - x1) * t, y1 + (y2 - y1) * t
        ix, iy = np.clip(np.rint(xs).astype(int), 0, W - 1), np.clip(np.rint(ys).astype(int), 0, H - 1)
        hit = np.flatnonzero(near[iy, ix])
        if hit.size == 0:
            continue
        cuts = np.flatnonzero(np.diff(hit) > gap_px + 1)
        starts = np.r_[hit[0], hit[cuts + 1]]
        ends = np.r_[hit[cuts], hit[-1]]
        ux, uy = (x2 - x1) / L, (y2 - y1) / L
        for a, b in zip(starts, ends):
            if b - a < min_len:
                continue
            # centre the run on the ink: mean perpendicular offset of ink pixels inside the band
            m = np.arange(a, b + 1, 2)
            px, py = xs[m], ys[m]
            sx = np.clip(np.rint(px[None, :] - uy * offs[:, None]).astype(int), 0, W - 1)
            sy = np.clip(np.rint(py[None, :] + ux * offs[:, None]).astype(int), 0, H - 1)
            counts = ink[sy, sx].sum(axis=1).astype(float)
            shift = float((counts * offs).sum() / counts.sum()) if counts.sum() > 0 else 0.0
            out.append((xs[a] - uy * shift, ys[a] + ux * shift, xs[b] - uy * shift, ys[b] + ux * shift))
    return out


def postprocess_segments(segs, dpi=200, min_len_mm=5.0, gap_mm=1.5, ortho_snap=True,
                         image=None, mode="Clean / digital plot", declutter=True):
    """Clean up raw segments from any detector. If `image` is given, first trim them to real ink."""
    px_mm = dpi / 25.4
    min_len = max(8, int(min_len_mm * px_mm))
    gap_px = max(2.0, gap_mm * px_mm)
    segs = [tuple(map(float, s)) for s in segs]
    if image is not None:
        segs = verify_segments(segs, image, dpi, mode, gap_mm=gap_mm, min_len_mm=min_len_mm,
                               declutter=declutter)
    if ortho_snap:
        segs = _ortho_snap(segs, 1.5)
    segs = _merge(segs, ang_tol=1.0, dist_tol=max(2.0, 0.6 * px_mm), gap=gap_px)
    return [s for s in segs if math.hypot(s[2] - s[0], s[3] - s[1]) >= min_len]


def trace_lines(pil_img, dpi=200, mode="Clean / digital plot", min_len_mm=5.0,
                gap_mm=1.5, votes=40, ortho_snap=True, declutter=True):
    """Return straight line segments [(x1,y1,x2,y2), ...] in the image's pixel coords."""
    gray = np.array(pil_img.convert("L"))
    h, w = gray.shape
    k = min(1.0, MAX_SIDE / max(h, w))
    if k < 1.0:
        gray = cv2.resize(gray, (int(w * k), int(h * k)), interpolation=cv2.INTER_AREA)
    px_mm = dpi * k / 25.4
    min_len = max(8, int(min_len_mm * px_mm))
    gap_px = max(2.0, gap_mm * px_mm)

    skel = _skeleton(_binarize(gray, mode, px_mm, declutter))
    lines = cv2.HoughLinesP(skel, 1, np.pi / 360, int(votes),
                            minLineLength=min_len, maxLineGap=int(gap_px))
    if lines is None:
        return []
    segs = [tuple(map(float, l)) for l in np.asarray(lines).reshape(-1, 4)]
    if ortho_snap:
        segs = _ortho_snap(segs, 1.5)
    segs = _merge(segs, ang_tol=1.0, dist_tol=max(2.0, 0.6 * px_mm), gap=gap_px)
    segs = [s for s in segs if math.hypot(s[2] - s[0], s[3] - s[1]) >= min_len]
    return [(x1 / k, y1 / k, x2 / k, y2 / k) for x1, y1, x2, y2 in segs]


# ---------------------------------------------------------------- AI text (OCR)
_engine = None


def _starts(length, tile, step):
    if length <= tile:
        return [0]
    return list(range(0, length - tile, step)) + [length - tile]


def _bbox(pts):
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    return min(xs), min(ys), max(xs), max(ys)


def _dedupe(items):
    """Tiles overlap, so the same text can be found twice: keep the longer / more confident."""
    items = sorted(items, key=lambda t: (-len(t["text"]), -t["conf"]))
    kept = []
    for t in items:
        a = _bbox(t["pts"])
        area_a = max((a[2] - a[0]) * (a[3] - a[1]), 1e-6)
        dup = False
        for k in kept:
            b = _bbox(k["pts"])
            iw = min(a[2], b[2]) - max(a[0], b[0])
            ih = min(a[3], b[3]) - max(a[1], b[1])
            if iw > 0 and ih > 0:
                area_b = max((b[2] - b[0]) * (b[3] - b[1]), 1e-6)
                if iw * ih / min(area_a, area_b) > 0.5:
                    dup = True
                    break
        if not dup:
            kept.append(t)
    return kept


def ocr_text(pil_img, min_conf=0.5, tile=1600, overlap=200):
    """AI text recognition. Returns [{'text', 'pts' (4 corners, image px), 'conf'}, ...]."""
    global _engine
    from rapidocr_onnxruntime import RapidOCR  # PaddleOCR detection + recognition models

    if _engine is None:
        _engine = RapidOCR()
    arr = cv2.cvtColor(np.array(pil_img.convert("RGB")), cv2.COLOR_RGB2BGR)
    h, w = arr.shape[:2]
    found = []
    for y0 in _starts(h, tile, tile - overlap):
        for x0 in _starts(w, tile, tile - overlap):
            res, _ = _engine(arr[y0:y0 + tile, x0:x0 + tile])
            for box, text, conf in res or []:
                if float(conf) >= min_conf and str(text).strip():
                    found.append({"text": str(text).strip(), "conf": float(conf),
                                  "pts": [(float(p[0]) + x0, float(p[1]) + y0) for p in box]})
    return _dedupe(found)


def save_dxf(lines, img_height_px, path, dpi=200, scale=1.0, layer="TRACE", texts=None):
    """Write lines to DXF in millimetres. scale = drawing scale denominator (1:125 -> 125)."""
    import ezdxf
    from ezdxf import units

    f = 25.4 / dpi * scale
    doc = ezdxf.new("R2010")
    doc.units = units.MM
    doc.layers.add(layer, color=3)
    msp = doc.modelspace()
    for x1, y1, x2, y2 in lines:
        msp.add_line((x1 * f, (img_height_px - y1) * f), (x2 * f, (img_height_px - y2) * f),
                     dxfattribs={"layer": layer})
    if texts:
        doc.layers.add("TEXT", color=2)
        for t in texts:
            (x0, y0), (x1, y1), _, (x3, y3) = t["pts"]
            box_h = math.hypot(x3 - x0, y3 - y0)
            msp.add_text(t["text"], dxfattribs={
                "layer": "TEXT",
                "height": max(box_h * f * 0.8, 0.1),
                "rotation": -math.degrees(math.atan2(y1 - y0, x1 - x0)),  # image y is down
                "insert": (x3 * f, (img_height_px - y3) * f),              # bottom-left corner
            })
    doc.saveas(path)


def pdf_to_dxf(pdf_path, dxf_path, page_no=0, scale=1.0):
    """Exact conversion for VECTOR PDFs (e.g. AutoCAD plots): lines, curves, rects, text."""
    import ezdxf
    import pymupdf
    from ezdxf import units

    f = 25.4 / 72.0 * scale
    doc = ezdxf.new("R2010")
    doc.units = units.MM
    doc.layers.add("PDF_LINES", color=7)
    doc.layers.add("PDF_TEXT", color=2)
    msp = doc.modelspace()
    with pymupdf.open(pdf_path) as pdf:
        page = pdf[page_no]
        H = page.rect.height

        def P(p):
            return (p.x * f, (H - p.y) * f)

        n = 0
        for d in page.get_drawings():
            for it in d["items"]:
                kind = it[0]
                if kind == "l":
                    msp.add_line(P(it[1]), P(it[2]), dxfattribs={"layer": "PDF_LINES"}); n += 1
                elif kind == "re":
                    r = it[1]
                    pts = [(r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1)]
                    msp.add_lwpolyline([(x * f, (H - y) * f) for x, y in pts], close=True,
                                       dxfattribs={"layer": "PDF_LINES"}); n += 1
                elif kind == "qu":
                    q = it[1]
                    msp.add_lwpolyline([P(q.ul), P(q.ur), P(q.lr), P(q.ll)], close=True,
                                       dxfattribs={"layer": "PDF_LINES"}); n += 1
                elif kind == "c":  # cubic bezier -> polyline approximation
                    p0, p1, p2, p3 = it[1:5]
                    pts = []
                    for i in range(13):
                        t = i / 12
                        a, b, c, e = (1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t ** 3
                        pts.append(((a * p0.x + b * p1.x + c * p2.x + e * p3.x) * f,
                                    (H - (a * p0.y + b * p1.y + c * p2.y + e * p3.y)) * f))
                    msp.add_lwpolyline(pts, dxfattribs={"layer": "PDF_LINES"}); n += 1
        for b in page.get_text("dict")["blocks"]:
            for ln in b.get("lines", []):
                for sp in ln["spans"]:
                    if sp["text"].strip():
                        x, y = sp["origin"]
                        msp.add_text(sp["text"], dxfattribs={
                            "layer": "PDF_TEXT", "height": sp["size"] * f * 0.72,
                            "insert": (x * f, (H - y) * f)})
    doc.saveas(dxf_path)
    return n
