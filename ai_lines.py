"""App-side glue for the AI line engines (DeepLSD, M-LSD, HAWP, custom command e.g. LETR).

Each engine runs in the user's own Python environment through ai_runner.py, so PyTorch /
TFLite are never bundled into the .exe.
"""
import json
import os
import subprocess
import sys
import tempfile
import time

import tracer

CLASSIC = "Classic (built-in)"
BUILTIN = "M-LSD tiny (built-in)"
ENGINES = [CLASSIC, BUILTIN, "DeepLSD", "M-LSD", "HAWP", "Custom command (LETR…)"]

# (config key, label, kind) - used by the settings dialog
FIELDS = {
    "DeepLSD": [("deeplsd_python", "Python with PyTorch (python.exe)", "file"),
                ("deeplsd_repo", "DeepLSD repo folder", "dir"),
                ("deeplsd_weights", "Weights (deeplsd_md.tar / deeplsd_wireframe.tar)", "file")],
    "M-LSD": [("mlsd_python", "Python with ai-edge-litert / tensorflow (python.exe)", "file"),
              ("mlsd_model", "M-LSD model (.tflite)", "file")],
    "HAWP": [("hawp_python", "Python of the HAWP environment (python.exe)", "file"),
             ("hawp_repo", "HAWP repo folder", "dir"),
             ("hawp_ckpt", "Checkpoint (.pth)", "file")],
    "Custom command (LETR…)": [("custom_cmd", "Command, use {image} {out} {python}", "text")],
}
DEFAULT_THRESHOLD = {"DeepLSD": 3.0, "M-LSD": 0.1, "HAWP": 0.05, BUILTIN: 0.1}
CONFIG_PATH = os.path.join(os.path.expanduser("~"), ".scantopdf.json")


def load_config():
    try:
        with open(CONFIG_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(cfg, f, indent=2)


def runner_path():
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "ai_runner.py")


def _python(cfg, key):
    py = cfg.get(key) or ("" if getattr(sys, "frozen", False) else sys.executable)
    if not py or not os.path.exists(py):
        raise RuntimeError("Set the Python path for this engine in 'AI settings…'.")
    return py


def _need(cfg, *keys):
    missing = [k for k in keys if not cfg.get(k)]
    if missing:
        raise RuntimeError("Missing settings: " + ", ".join(missing) + "\nOpen 'AI settings…'.")


def build_command(engine, cfg, image_path, out_path):
    """Return (argv or shell string, use_shell)."""
    tile, overlap = str(int(cfg.get("tile", 512))), str(int(cfg.get("overlap", 64)))
    thr = str(cfg.get(f"thr_{engine}", DEFAULT_THRESHOLD.get(engine, 0)))
    common = [runner_path(), None, "--image", image_path, "--out", out_path,
              "--tile", tile, "--overlap", overlap]

    def mk(py, name, extra):
        c = list(common)
        c[1] = name
        return [py] + c + extra, False

    if engine == "DeepLSD":
        _need(cfg, "deeplsd_repo", "deeplsd_weights")
        return mk(_python(cfg, "deeplsd_python"), "deeplsd",
                  ["--repo", cfg["deeplsd_repo"], "--weights", cfg["deeplsd_weights"], "--threshold", thr])
    if engine == "M-LSD":
        _need(cfg, "mlsd_model")
        return mk(_python(cfg, "mlsd_python"), "mlsd", ["--model", cfg["mlsd_model"], "--threshold", thr])
    if engine == "HAWP":
        _need(cfg, "hawp_ckpt")
        return mk(_python(cfg, "hawp_python"), "hawp",
                  ["--ckpt", cfg["hawp_ckpt"], "--repo", cfg.get("hawp_repo", ""), "--threshold", thr])
    if engine == "selftest":  # plumbing check, uses this Python
        return mk(sys.executable, "selftest", [])
    if engine.startswith("Custom"):
        _need(cfg, "custom_cmd")
        cmd = cfg["custom_cmd"].format(image=f'"{image_path}"', out=f'"{out_path}"',
                                       python=f'"{sys.executable}"')
        return cmd, True
    raise ValueError(f"Unknown engine {engine}")


def read_segments(path):
    """Accept [[x1,y1,x2,y2],...], [[[x1,y1],[x2,y2]],...] or a dict with segments/lines/lines_pred."""
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if isinstance(data, dict):
        for k in ("segments", "lines", "lines_pred"):
            if k in data:
                data = data[k]
                break
        else:
            raise ValueError("JSON needs a 'segments' (or 'lines') list; keys: " + ", ".join(data))
    segs = []
    for s in data:
        flat = [c for p in s for c in (p if hasattr(p, "__len__") else [p])]
        if len(flat) == 4:
            segs.append(tuple(float(v) for v in flat))
    return segs


def detect(engine, pil_img, cfg, dpi=200, min_len_mm=5.0, gap_mm=1.5, poll=None,
           verify=True, mode="Clean / digital plot", declutter=True):
    """Run an AI engine on pil_img and return cleaned segments in image pixel coordinates."""
    if engine == BUILTIN:  # runs in-process with onnxruntime, nothing to install
        import builtin_ai
        return builtin_ai.detect(pil_img, cfg, dpi=dpi, min_len_mm=min_len_mm, gap_mm=gap_mm,
                                 threshold=float(cfg.get(f"thr_{BUILTIN}", DEFAULT_THRESHOLD[BUILTIN])),
                                 poll=poll, verify=verify, mode=mode, declutter=declutter)
    with tempfile.TemporaryDirectory(prefix="stp_") as tmp:
        img_path, out_path = os.path.join(tmp, "page.png"), os.path.join(tmp, "lines.json")
        pil_img.convert("RGB").save(img_path)
        cmd, shell = build_command(engine, cfg, img_path, out_path)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        proc = subprocess.Popen(cmd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                text=True, creationflags=flags)
        while proc.poll() is None:          # keep the GUI alive while the model runs
            if poll:
                poll()
            time.sleep(0.05)
        out, err = proc.communicate()
        if proc.returncode != 0:
            raise RuntimeError(f"{engine} failed:\n" + ((err or out).strip()[-1500:] or "no output"))
        if not os.path.exists(out_path):
            raise RuntimeError(f"{engine} finished but wrote no result file.")
        raw = read_segments(out_path)
    return tracer.postprocess_segments(raw, dpi=dpi, min_len_mm=min_len_mm, gap_mm=gap_mm,
                                       image=pil_img if verify else None, mode=mode, declutter=declutter)
