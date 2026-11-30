"""Help / feedback chat logic for ScanToPDF (no Tk here, so it can be tested on its own).

* answer()      - offline FAQ bot, works without internet
* ask_claude()  - optional: answers with Claude when the user adds their own API key
* log()         - every message is appended to ~/.scantopdf_chat.jsonl (unanswered questions are flagged)
"""
import json
import os
import re
import time
import urllib.error
import urllib.request

LOG_PATH = os.path.join(os.path.expanduser("~"), ".scantopdf_chat.jsonl")
DEFAULT_MODEL = "claude-sonnet-5-5"
API_URL = "https://api.anthropic.com/v1/messages"

# (strong keywords, weak keywords, answer)
FAQ = [
    ({"scan", "scanning", "scanner", "wia"}, {"multiple", "pages", "many", "feeder", "adf", "start"},
     "Click Scan, choose your scanner in the Windows dialog and scan. After each page the app asks "
     "'Scan another page?', so you can scan a whole stack. Pages appear in the list on the left."),
    ({"driver", "twain", "detect", "connected", "found", "listed", "appear"}, {"scanner", "scan", "not", "cannot", "no"},
     "Scanning uses Windows WIA. If your scanner is not listed: check it works in 'Windows Scan' / "
     "Windows Fax and Scan, install the manufacturer's WIA driver, and reconnect it. TWAIN-only scanners "
     "do not appear - scan with the manufacturer's software and use 'Add images…' or 'Add PDF…'."),
    ({"import", "open", "jpg", "png", "tiff", "jpeg", "upload"}, {"add", "image", "images", "pdf", "file", "files"},
     "Use 'Add images…' for JPG/PNG/TIFF/BMP files and 'Add PDF…' for existing PDFs (each PDF page becomes "
     "a page you can edit)."),
    ({"rotate", "reorder", "move", "delete", "remove", "order", "clear"}, {"page", "pages", "up", "down"},
     "Select a page in the list, then use Rotate ⟲/⟳, Up/Down to reorder, Delete to remove it, or Clear all."),
    ({"quality", "compress", "grayscale", "compression", "smaller"}, {"save", "pdf", "size", "mode", "black", "white", "export"},
     "Click 'Save as PDF' (or Ctrl+S). The Mode box (Color / Grayscale / Black & white) and the JPEG quality "
     "number at the bottom control the output - lower quality makes a smaller file."),
    ({"zoom", "pan", "wheel", "magnify", "fit"}, {"drag", "bigger", "smaller", "mouse", "in", "out"},
     "Hold Ctrl and turn the mouse wheel to zoom at the cursor, drag to pan, and double-click, press Ctrl+0 "
     "or click 'Fit' to fit the page to the window."),
    ({"shortcut", "shortcuts", "hotkey", "hotkeys", "keys"}, {"key", "ctrl", "keyboard"},
     "Ctrl+S save PDF, Ctrl+Wheel zoom, Ctrl+0 fit to window, Delete removes the selected page, "
     "double-click the preview to fit."),
    ({"trace", "tracing", "vectorize", "vectorise"}, {"line", "lines", "detect", "vector", "how"},
     "Select a page and click 'Trace lines'. Red lines show what was found. Use 'Line engine' to pick Classic "
     "(built-in), the built-in AI model or other engines, and set DPI correctly so lengths are right."),
    ({"dxf", "autocad", "cad"}, {"export", "save", "file", "how"},
     "Click 'Export DXF…'. Lines go on layer TRACE and recognised text on layer TEXT, in millimetres. "
     "For digital PDFs from CAD use 'Vector PDF → DXF…' - it is exact and keeps real text."),
    ({"scale", "units", "dpi", "tiny", "huge", "wrong", "small", "big", "large", "size"}, {"mm", "dxf", "measure", "length"},
     "DXF size comes from DPI (the scan resolution) and 'Scale 1:'. Wrong DPI = wrong size. Example: a 1:100 "
     "drawing scanned at 300 DPI needs DPI 300 and Scale 100. Check one known length after importing into CAD."),
    ({"ocr", "paddle", "recognize", "recognise", "words"}, {"text", "read", "ai"},
     "'Read text (AI)' finds and reads text (PaddleOCR models via RapidOCR). Blue boxes show what was read. "
     "With 'AI text in DXF' ticked, Export DXF writes it as real CAD text."),
    ({"vector", "exact"}, {"pdf", "autocad", "cad", "dxf", "convert"},
     "'Vector PDF → DXF…' converts digital PDFs (e.g. plotted from AutoCAD) exactly - lines, curves and text - "
     "without tracing. Use tracing only for scans or raster images."),
    ({"engine", "engines", "mlsd", "m-lsd", "deeplsd", "hawp", "letr", "model"}, {"ai", "which", "best", "difference"},
     "Line engines: Classic (fast, no setup), M-LSD tiny (built-in AI), and optional DeepLSD / HAWP / custom "
     "(see AI_ENGINES.md). AI models are trained on photos, so on CAD drawings Classic can be better - compare "
     "them on the same page."),
    ({"bad", "messy", "clutter", "junk", "diagonal", "inaccurate", "accuracy", "poor", "hallucinate", "terrible"},
     {"lines", "line", "trace", "wrong", "long", "extra"},
     "For bad AI lines: keep 'Verify AI lines on ink' ticked, set Tile size to 1024-1536 in AI settings, raise "
     "'Min line (mm)', tick 'Ignore text in lines', check DPI, and try the Classic engine. Scans: pick "
     "'Scan (uneven paper)'; clean digital plots: 'Clean / digital plot'."),
    ({"missing", "mlsd_model", "python", "path"}, {"settings", "setting", "error", "warning"},
     "'Missing settings' means that engine needs paths in 'AI settings…' (model file, Python). The built-in "
     "'M-LSD tiny (built-in)' and 'Classic' need no settings."),
    ({"slow", "freeze", "freezing", "hang", "hanging", "wait", "stuck"}, {"long", "time", "takes", "loading"},
     "Big pages take a while: AI engines work tile by tile, and the first 'Read text (AI)' loads the model. "
     "Lower DPI (150-200) is faster. The window stays usable while engines run."),
    ({"feedback", "bug", "suggest", "suggestion", "contact", "report", "feature"}, {"request", "idea", "problem"},
     "Thanks! Your messages here are saved. Click 'Send feedback' to send this chat to the developer."),
    ({"help", "hello", "hi", "start", "begin"}, {"what", "how", "use", "can", "do"},
     "I can help with scanning, importing, editing pages, saving PDFs, zooming, line tracing, text reading "
     "and DXF export. Ask a question in your own words - for example: 'why is my DXF too small?'"),
]
FALLBACK = ("I don't have an answer for that yet. I saved your question - click 'Send feedback' to send it "
            "to the developer, or rephrase it (for example mention scan, PDF, trace, DXF, zoom or text).")


def _tokens(q):
    return set(re.findall(r"[a-z0-9_\-]+", q.lower()))


def answer(question):
    """Return (answer_text, found). found=False means no FAQ entry matched."""
    toks = _tokens(question)
    best, best_score = None, 0
    for strong, weak, text in FAQ:
        score = 3 * len(toks & strong) + len(toks & weak)
        if score > best_score and (toks & strong or len(toks & weak) >= 2):
            best, best_score = text, score
    return (best, True) if best else (FALLBACK, False)


def log(role, text, answered=True, path=LOG_PATH):
    try:
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%d %H:%M:%S"), "role": role,
                                "text": text, "answered": answered}, ensure_ascii=False) + "\n")
    except OSError:
        pass


def transcript(path=LOG_PATH, last=30):
    try:
        with open(path, encoding="utf-8") as f:
            rows = [json.loads(l) for l in f.readlines()[-last:]]
    except (OSError, ValueError):
        return ""
    return "\n".join(f"[{r['t']}] {r['role']}{'' if r.get('answered', True) else ' (UNANSWERED)'}: {r['text']}"
                     for r in rows)


def system_prompt(context=""):
    guide = "\n".join("- " + a for _, _, a in FAQ)
    return ("You are the built-in help assistant of ScanToPDF, a Windows app that scans or imports pages, "
            "saves PDFs, traces lines and exports DXF. Answer briefly (max ~6 sentences) and only about this "
            "app and general scanning/CAD questions. If unsure, say so and suggest the 'Send feedback' button. "
            "Facts about the app:\n" + guide + ("\nCurrent app state: " + context if context else ""))


def ask_claude(history, api_key, model=DEFAULT_MODEL, context="", api_url=API_URL, timeout=60):
    """history: [{'role': 'user'|'assistant', 'content': str}, ...] ending with the user's question."""
    body = json.dumps({"model": model or DEFAULT_MODEL, "max_tokens": 600,
                       "system": system_prompt(context), "messages": history[-10:]}).encode()
    req = urllib.request.Request(api_url, data=body, method="POST", headers={
        "content-type": "application/json", "x-api-key": api_key, "anthropic-version": "2023-06-01"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read().decode("utf-8")).get("error", {}).get("message", "")
        except Exception:
            msg = ""
        raise RuntimeError(f"Claude API error {e.code}: {msg or e.reason}") from None
    except urllib.error.URLError as e:
        raise RuntimeError(f"Cannot reach the Claude API: {e.reason}") from None
    text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()
    if not text:
        raise RuntimeError("Empty answer from the Claude API.")
    return text
