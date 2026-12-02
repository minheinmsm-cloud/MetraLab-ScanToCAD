"""
Line-scan OCR
-------------
Feeds rows from a line-scan source into a rolling buffer, detects text lines,
and OCRs each line separately (Tesseract --psm 7).

Lines that touch the bottom of the buffer are held back until more rows
arrive, so text is never cut in half and never duplicated.

Install:
    pip install opencv-python numpy pytesseract
    (plus the Tesseract engine itself: https://github.com/tesseract-ocr/tesseract)
"""

from dataclasses import dataclass
import cv2
import numpy as np
import pytesseract


@dataclass
class OCRLine:
    y_start: int      # global row index (since the scan began)
    y_end: int
    text: str
    confidence: float  # 0-100
    source: str = "tesseract"  # or "gemini" when re-read by the assistant


class LineScanOCR:
    def __init__(
        self,
        lang="eng",
        hold_back=150,       # rows kept at the bottom to avoid cutting a line
        row_scale=1.0,       # >1 stretches rows; fixes encoder/line-rate mismatch
        pad=6,               # pixels of padding around each line crop
        min_line_height=8,
        merge_gap=4,         # gaps smaller than this merge into one line
        whitelist=None,      # e.g. "ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-"
        min_conf=0,          # drop lines below this confidence
        assistant=None,      # optional GeminiAssistant for weak lines
        fallback_conf=60,    # lines below this confidence go to the assistant
    ):
        self.lang = lang
        self.hold_back = hold_back
        self.row_scale = row_scale
        self.pad = pad
        self.min_line_height = min_line_height
        self.merge_gap = merge_gap
        self.min_conf = min_conf
        self.assistant = assistant
        self.fallback_conf = fallback_conf
        self.config = "--oem 1 --psm 7"
        if whitelist:
            self.config += f" -c tessedit_char_whitelist={whitelist}"

        self._rows = []        # list of 1-D (or HxW) uint8 rows
        self._buffered = 0
        self._offset = 0       # global index of the first buffered row

    # ---------- public API ----------
    def feed(self, rows, process_every=400):
        """Add one row (W,) or several rows (H, W) from the scanner."""
        rows = np.atleast_2d(rows)
        self._rows.append(rows)
        self._buffered += rows.shape[0]
        if self._buffered >= process_every + self.hold_back:
            return self._process(final=False)
        return []

    def flush(self):
        """Call when the scan ends to OCR whatever is left."""
        return self._process(final=True)

    # ---------- internals ----------
    def _preprocess(self, gray):
        if self.row_scale != 1.0:
            gray = cv2.resize(
                gray, None, fx=1.0, fy=self.row_scale, interpolation=cv2.INTER_CUBIC
            )
        gray = cv2.GaussianBlur(gray, (3, 3), 0)
        # Adaptive threshold copes with uneven lighting along the line
        binary = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 31, 15
        )
        return gray, binary

    def _find_lines(self, binary):
        """Horizontal projection: rows with enough dark pixels are text."""
        ink = (binary == 0).sum(axis=1)
        is_text = ink > max(2, 0.003 * binary.shape[1])

        lines, start = [], None
        for y, t in enumerate(is_text):
            if t and start is None:
                start = y
            elif not t and start is not None:
                lines.append([start, y])
                start = None
        if start is not None:
            lines.append([start, len(is_text)])

        # merge small gaps (e.g. dots on i/j, accents)
        merged = []
        for l in lines:
            if merged and l[0] - merged[-1][1] <= self.merge_gap:
                merged[-1][1] = l[1]
            else:
                merged.append(l)
        return [(a, b) for a, b in merged if b - a >= self.min_line_height]

    def _ocr_line(self, crop):
        crop = cv2.copyMakeBorder(crop, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=255)
        # Upscale short lines: Tesseract likes ~30-40 px x-height
        if crop.shape[0] < 40:
            f = 40 / crop.shape[0]
            crop = cv2.resize(crop, None, fx=f, fy=f, interpolation=cv2.INTER_CUBIC)
        data = pytesseract.image_to_data(
            crop, lang=self.lang, config=self.config,
            output_type=pytesseract.Output.DICT,
        )
        words, confs = [], []
        for w, c in zip(data["text"], data["conf"]):
            if w.strip() and float(c) >= 0:
                words.append(w)
                confs.append(float(c))
        return " ".join(words), (sum(confs) / len(confs) if confs else 0.0)

    def _process(self, final):
        if not self._rows:
            return []
        img = np.vstack(self._rows)
        gray, binary = self._preprocess(img)
        h = binary.shape[0]
        limit = h if final else h - self.hold_back

        results, trim_to = [], None
        for y0, y1 in self._find_lines(binary):
            if y1 > limit:                   # touches the hold-back zone: wait
                trim_to = max(0, y0 - self.pad)
                break
            a, b = max(0, y0 - self.pad), min(h, y1 + self.pad)
            crop = gray[a:b]
            text, conf = self._ocr_line(crop)
            source = "tesseract"
            if self.assistant and conf < self.fallback_conf:
                better = self.assistant.reread_line(crop, text)
                if better and better != text:
                    text, conf, source = better, 100.0, "gemini"
            if text and conf >= self.min_conf:
                results.append(
                    OCRLine(self._offset + y0, self._offset + y1, text, conf, source)
                )

        if final:
            self._rows, self._buffered = [], 0
        else:
            cut = trim_to if trim_to is not None else limit
            # note: with row_scale != 1, offsets are in scaled rows
            rest = (gray if self.row_scale != 1.0 else img)[cut:]
            self._rows = [rest]
            self._buffered = rest.shape[0]
            self._offset += cut
        return results


# ---------- demo: simulate a line-scan feed from an image ----------
if __name__ == "__main__":
    import sys

    path = sys.argv[1] if len(sys.argv) > 1 else "sample.png"
    page = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if page is None:
        raise SystemExit(f"Could not read {path}")

    ocr = LineScanOCR(lang="eng", min_conf=40)

    # Replace this loop with your camera/scanner SDK callback,
    # e.g. on_lines_received(buffer): results = ocr.feed(buffer)
    chunk = 50
    for y in range(0, page.shape[0], chunk):
        for line in ocr.feed(page[y:y + chunk]):
            print(f"[{line.y_start:>5}-{line.y_end:<5}] ({line.confidence:4.0f}%) {line.text}")

    for line in ocr.flush():
        print(f"[{line.y_start:>5}-{line.y_end:<5}] ({line.confidence:4.0f}%) {line.text}")
