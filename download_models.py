"""Downloads the built-in AI line model (M-LSD tiny, ONNX) into ./models and verifies its SHA-256.

Used by the GitHub workflow (so the model is packed into ScanToPDF.exe) and by anyone running
from source:  python download_models.py
Model: mlboydaisuke/M-LSD-tiny-OpenVINO on Hugging Face (Apache-2.0; ONNX conversion of
litert-community/M-LSD-tiny-LiteRT, itself from navervision/mlsd).
"""
import hashlib
import os
import sys
import urllib.request

URL = "https://huggingface.co/mlboydaisuke/M-LSD-tiny-OpenVINO/resolve/main/mlsd_fp16.onnx"
SHA256 = "73d41b40feb169e88bfa6428c5a4b2c735069d9848538f6d47535483a50c3537"
DEST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "models", "mlsd_fp16.onnx")


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main():
    os.makedirs(os.path.dirname(DEST), exist_ok=True)
    if os.path.exists(DEST) and sha256(DEST) == SHA256:
        print("Model already present and verified:", DEST)
        return 0
    print("Downloading", URL)
    req = urllib.request.Request(URL, headers={"User-Agent": "ScanToPDF-build"})
    with urllib.request.urlopen(req, timeout=120) as r, open(DEST, "wb") as f:
        f.write(r.read())
    got = sha256(DEST)
    if got != SHA256:
        os.remove(DEST)
        print(f"ERROR: checksum mismatch.\n expected {SHA256}\n got      {got}", file=sys.stderr)
        return 1
    print("OK:", DEST, os.path.getsize(DEST), "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
