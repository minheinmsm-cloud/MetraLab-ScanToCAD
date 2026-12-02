"""
Gemini assistant for line_scan_ocr.py

What it does:
  1. reread_line()     - re-reads a low-confidence line crop with Gemini vision
  2. extract_fields()  - pulls structured data (JSON) out of the scanned text
  3. ask()             - answers questions about the scanned text

Install:
    pip install google-genai opencv-python

API key (never hardcode it):
    Linux/macOS:  export GEMINI_API_KEY="your-key"
    Windows:      setx GEMINI_API_KEY "your-key"
Get a key at https://aistudio.google.com/apikey

NOTE: line images and text are sent to Google's servers. Don't use this
for sensitive documents unless that is acceptable for your use case.
"""

import json
import os

import cv2
from google import genai
from google.genai import types


class GeminiAssistant:
    def __init__(self, api_key=None, model="gemini-2.5-flash"):
        # Check Google's docs for the current model names; change if needed.
        key = api_key or os.environ.get("GEMINI_API_KEY")
        if not key:
            raise ValueError("Set GEMINI_API_KEY or pass api_key=...")
        self.client = genai.Client(api_key=key)
        self.model = model

    # ---------- 1. fix weak OCR lines ----------
    def reread_line(self, crop, ocr_guess=""):
        """Send one line crop (numpy image) to Gemini and return its reading."""
        ok, buf = cv2.imencode(".png", crop)
        if not ok:
            return ocr_guess
        prompt = (
            "This image is a single line of text from a scanner. "
            "Transcribe it exactly, character for character. "
            "Do not correct spelling, translate, or add anything. "
            "Reply with only the text."
        )
        if ocr_guess:
            prompt += f" A basic OCR engine guessed: {ocr_guess!r} (it may be wrong)."
        try:
            resp = self.client.models.generate_content(
                model=self.model,
                contents=[
                    types.Part.from_bytes(data=buf.tobytes(), mime_type="image/png"),
                    prompt,
                ],
            )
            return (resp.text or "").strip() or ocr_guess
        except Exception as e:  # network error, quota, etc. -> keep the OCR guess
            print(f"[gemini] reread failed: {e}")
            return ocr_guess

    # ---------- 2. structured extraction ----------
    def extract_fields(self, lines, fields):
        """
        lines:  list of OCRLine (or plain strings)
        fields: e.g. ["invoice_number", "date", "total"]
        Returns a dict; missing values are null.
        """
        text = self._join(lines)
        prompt = (
            f"Extract these fields from the scanned text: {fields}.\n"
            "Return a JSON object with exactly those keys. "
            "Use null if a field is not present. The text may contain OCR errors; "
            "fix obvious ones only if you are confident.\n\n"
            f"TEXT:\n{text}"
        )
        resp = self.client.models.generate_content(
            model=self.model,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        try:
            return json.loads(resp.text)
        except (json.JSONDecodeError, TypeError):
            return {"error": "could not parse response", "raw": resp.text}

    # ---------- 3. Q&A ----------
    def ask(self, question, lines):
        text = self._join(lines)
        prompt = (
            "You are an assistant helping with text captured by an OCR scanner. "
            "The text may contain recognition errors. Answer using only this text; "
            "if the answer is not there, say so.\n\n"
            f"SCANNED TEXT:\n{text}\n\nQUESTION: {question}"
        )
        resp = self.client.models.generate_content(model=self.model, contents=prompt)
        return (resp.text or "").strip()

    @staticmethod
    def _join(lines):
        return "\n".join(getattr(l, "text", l) for l in lines)


# ---------- demo: scan an image, then chat about it ----------
if __name__ == "__main__":
    import sys
    from line_scan_ocr import LineScanOCR

    path = sys.argv[1] if len(sys.argv) > 1 else "sample.png"
    page = cv2.imread(path, cv2.IMREAD_GRAYSCALE)
    if page is None:
        raise SystemExit(f"Could not read {path}")

    assistant = GeminiAssistant()
    ocr = LineScanOCR(assistant=assistant, fallback_conf=60)

    lines = []
    for y in range(0, page.shape[0], 50):
        lines += ocr.feed(page[y:y + 50])
    lines += ocr.flush()

    for l in lines:
        print(f"({l.source:9}) {l.confidence:4.0f}%  {l.text}")

    print("\nAsk questions about the scan (blank line to quit).")
    while True:
        q = input("> ").strip()
        if not q:
            break
        print(assistant.ask(q, lines), "\n")
