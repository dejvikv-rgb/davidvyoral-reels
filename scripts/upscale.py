#!/usr/bin/env python3
"""AI upscaling of single frames for montages (Real-ESRGAN `realesr-animevideov3`, BSD-3, via ncnn on the CPU).

Optional: needs `pip install ncnn` and the model files in MODELS_DIR (default ../davidvyoral-reels-assets/models).
Cleans compression mush and edges; it cannot add detail that was never filmed, so blend it (0.5–0.7).
"""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ROOT = Path(__file__).resolve().parent.parent
MODELS_DIR = Path(os.environ.get("MODELS_DIR", ROOT.parent / "davidvyoral-reels-assets" / "models"))
NAME, PAD = "realesr-animevideov3-x4", 10


@lru_cache(maxsize=1)
def _net():
    import ncnn
    if not (MODELS_DIR / f"{NAME}.bin").is_file():
        raise FileNotFoundError(f"upscaling model missing in {MODELS_DIR}")
    net = ncnn.Net()
    net.opt.num_threads = int(os.environ.get("UPSCALE_THREADS", "2"))
    net.load_param(str(MODELS_DIR / f"{NAME}.param"))
    net.load_model(str(MODELS_DIR / f"{NAME}.bin"))
    return net


def upscale(img: np.ndarray, size: tuple[int, int]) -> np.ndarray:
    """BGR frame -> 4x upscaled, resized to `size` (width, height)."""
    import ncnn
    a = cv2.copyMakeBorder(img, PAD, PAD, PAD, PAD, cv2.BORDER_REFLECT_101)[:, :, ::-1].astype(np.float32) / 255
    buf = np.ascontiguousarray(a.transpose(2, 0, 1))
    ex = _net().create_extractor()
    ex.input("data", ncnn.Mat(buf).clone())
    _, out = ex.extract("output")
    o = np.array(out, copy=True).transpose(1, 2, 0)[:, :, ::-1]
    if not np.isfinite(o).all() or o.shape[0] != a.shape[0] * 4:
        raise RuntimeError("upscaler returned a broken frame")
    o = o[PAD * 4:-PAD * 4, PAD * 4:-PAD * 4]
    o = (np.clip(o, 0, 1) * 255).round().astype(np.uint8)
    return cv2.resize(o, size, interpolation=cv2.INTER_AREA if o.shape[1] >= size[0] else cv2.INTER_CUBIC)
