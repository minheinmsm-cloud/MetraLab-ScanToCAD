"""Zoom / pan maths for the preview canvas (pure Pillow, no Tk)."""
import math

from PIL import Image


def render_view(img, cw, ch, zoom, pan, margin=10):
    """Render only the visible part of `img` for a cw x ch canvas.

    zoom=1 fits the whole image; pan is the (x, y) offset of the image centre in pixels.
    Returns (tile or None, (x, y) where to draw tile, image box on canvas, canvas px per image px).
    """
    iw, ih = img.size
    s = min((cw - 2 * margin) / iw, (ch - 2 * margin) / ih) * zoom
    ox = cw / 2 + pan[0] - iw * s / 2
    oy = ch / 2 + pan[1] - ih * s / 2
    box = (ox, oy, ox + iw * s, oy + ih * s)
    x0, y0 = max(0, math.floor(-ox / s)), max(0, math.floor(-oy / s))
    x1, y1 = min(iw, math.ceil((cw - ox) / s)), min(ih, math.ceil((ch - oy) / s))
    if x1 <= x0 or y1 <= y0:
        return None, (0, 0), box, s
    tile = img.crop((x0, y0, x1, y1)).resize(
        (max(1, round((x1 - x0) * s)), max(1, round((y1 - y0) * s))), Image.BILINEAR)
    return tile, (ox + x0 * s, oy + y0 * s), box, s


def zoom_at(zoom, pan, box, cw, ch, mx, my, factor, lo=0.2, hi=40.0):
    """New (zoom, pan) after zooming by `factor` keeping the point under (mx, my) fixed."""
    new = min(max(zoom * factor, lo), hi)
    f = new / zoom
    ox, oy, ex, ey = box
    nox, noy = mx - (mx - ox) * f, my - (my - oy) * f
    return new, [nox + (ex - ox) * f / 2 - cw / 2, noy + (ey - oy) * f / 2 - ch / 2]
