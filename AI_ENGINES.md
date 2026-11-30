# AI line engines – setup

## Built-in engine (nothing to install)
**M-LSD tiny (built-in)** runs inside the app with ONNX Runtime. The GitHub workflow downloads the model
(`download_models.py`, checksum-verified, Apache-2.0) and packs it into `ScanToPDF.exe`, so just pick it in
**Line engine** and click **Trace lines**. Running from source? Run `python download_models.py` once.
The engines below are optional extras for comparing other models.

ScanToPDF runs each engine in **your own Python environment** by calling `ai_runner.py`
(so PyTorch / TFLite are never bundled into the .exe). In the app: pick the engine in
**Line engine**, open **AI settings…**, fill in the paths, then click **Trace lines**.
Settings are saved in `~/.scantopdf.json`. Large pages are cut into overlapping tiles
(default 512 px, 64 px overlap) and the results are merged afterwards.

Python path = the `python.exe` of the environment where you installed that engine.

## DeepLSD (github.com/cvg/DeepLSD)
```
git clone --recurse-submodules https://github.com/cvg/DeepLSD.git
cd DeepLSD
bash quickstart_install.sh        # inference-only install (a bash script: Linux / WSL / Git Bash)
mkdir weights
wget https://cvg-data.inf.ethz.ch/DeepLSD/deeplsd_wireframe.tar -O weights/deeplsd_wireframe.tar
wget https://cvg-data.inf.ethz.ch/DeepLSD/deeplsd_md.tar        -O weights/deeplsd_md.tar
```
Settings: Python (env with PyTorch), repo folder = the cloned `DeepLSD`, weights = one of the two `.tar` files
(try both: `wireframe` = easy indoor scenes, `md` = more generic). Threshold = `grad_thresh` (default 3; lower = more/longer lines).

## M-LSD (github.com/navervision/mlsd)
Official models are TFLite files in the repo's `tflite_models` folder
(e.g. `M-LSD_512_large_fp32.tflite`, `M-LSD_512_tiny_fp32.tflite`).
Install a TFLite runtime in some Python env: `pip install ai-edge-litert` (or `tensorflow`).
Settings: Python (that env), model = the `.tflite` file. Threshold = score threshold (default 0.1).

## HAWP (github.com/cherubicXN/hawp)
```
git clone https://github.com/cherubicXN/hawp.git
cd hawp
conda create -n hawp python==3.9 && conda activate hawp
# install PyTorch for your CUDA/CPU, then:
pip install -e .
sh downloads.sh                   # checkpoints
```
Needs `ninja-build` for its C++ extension (see the HAWP README). Settings: Python = the `hawp` env's python,
repo = the cloned folder, checkpoint = e.g. `checkpoints/hawpv3-imagenet-03a84.pth` (HAWPv3; the author notes the
ImageNet one usually works better on other images) or `hawpv3-fdc5487a.pth`. Threshold default 0.05.
The runner calls `python -m hawp.ssl.predict --ckpt … --threshold … --img … --ext json`.

## LETR (github.com/mlpc-ucsd/LETR) and anything else
LETR has no official Python inference API that I could verify, so it is not wrapped directly.
Use **Custom command**: write any script that reads the image and writes JSON, e.g.
```
C:\envs\letr\python.exe C:\tools\letr_infer.py {image} {out}
```
`{out}` must be JSON in one of these shapes (pixel coordinates of `{image}`):
```
{"segments": [[x1, y1, x2, y2], ...]}      or      [[x1, y1, x2, y2], ...]
```
