#!/usr/bin/env python3
"""Source Integrity Agent – finds burned-in text in footage (Tesseract OCR).

A clip that already carries text (an exported Reel, a story with captions, a
screen recording) would end up with two competing texts and is recycled
content. Such candidates are removed before planning.

Also used by QA to confirm the hook is really readable in the final video.

Needs the `tesseract` binary (apt: tesseract-ocr) + pytesseract; without them
the check is skipped (returns None) and the batch report says so.

CLI:  python scripts/council/source_check.py input/match.mp4 [start end]
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

MIN_CONF = 70
OCR_TIMEOUT = 8  # s per frame and colour
os.environ.setdefault("OMP_THREAD_LIMIT", "1")  # callers already run several OCRs in parallel


def available() -> bool:
    if not shutil.which("tesseract"):
        return False
    try:
        import pytesseract  # noqa: F401
    except ImportError:
        return False
    return True


def _frame(video: Path, t: float, width: int = 810):
    import cv2

    r = subprocess.run(["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(video), "-frames:v", "1",
                        "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
                       capture_output=True, timeout=60)
    if r.returncode != 0 or not r.stdout:
        return None
    return cv2.imdecode(np.frombuffer(r.stdout, np.uint8), cv2.IMREAD_COLOR)


def ocr_words(img) -> list[str]:
    """Words of caption-style text: white or yellow glyphs (usually outlined) on any background."""
    import cv2
    import pytesseract

    hsv = cv2.cvtColor(img, cv2.COLOR_BGR2HSV)
    masks = [
        (hsv[:, :, 2] > 215) & (hsv[:, :, 1] < 45),                                      # white
        (hsv[:, :, 0] >= 18) & (hsv[:, :, 0] <= 35) & (hsv[:, :, 1] > 140) & (hsv[:, :, 2] > 190),  # yellow
    ]
    words = []
    for m in masks:
        mask = cv2.morphologyEx(m.astype(np.uint8) * 255, cv2.MORPH_OPEN, np.ones((2, 2), np.uint8))
        if mask.mean() < 0.3:  # almost nothing of that colour
            continue
        n, lab, st, _ = cv2.connectedComponentsWithStats(mask)
        h = st[:, cv2.CC_STAT_HEIGHT]
        glyph = (h >= 9) & (h <= 160) & (st[:, cv2.CC_STAT_AREA] >= 25)  # caption-sized letters only
        glyph[0] = False
        if not 3 <= glyph.sum() <= 250:  # nothing, or a texture (sand, net) – OCR would choke on it
            continue
        mask = np.where(glyph[lab], 255, 0).astype(np.uint8)
        try:
            d = pytesseract.image_to_data(255 - mask, config="--psm 11", output_type=pytesseract.Output.DICT,
                                          timeout=OCR_TIMEOUT)
        except RuntimeError:  # timed out → certainly not a clean caption
            continue
        for w, c in zip(d["text"], d["conf"]):
            w = w.strip()
            if float(c) >= MIN_CONF and len(re.findall(r"[^\W\d_]", w)) >= 3:
                words.append(w)
    return words


def burned_text(video: str | Path, start: float = 0.0, end: float | None = None, samples: int = 3) -> list[str] | None:
    """Words found in `samples` frames of [start, end]; None if OCR is unavailable."""
    if not available():
        return None
    video = Path(video)
    if end is None:
        from media_analysis import probe
        end = probe(video).duration
    found: list[str] = []
    for k in range(samples):
        t = start + (end - start) * (k + 0.5) / samples
        img = _frame(video, t)
        if img is not None:
            found += ocr_words(img)
    return found


def has_burned_text(words: list[str] | None) -> bool:
    return bool(words) and len(words) >= 2


def hook_visible(video: str | Path, hook: str, t: float = 1.2) -> bool | None:
    """Does OCR read at least one word of the hook in the final Reel?"""
    if not available():
        return None
    img = _frame(Path(video), t)
    if img is None:
        return False
    seen = {w.lower().strip(".,!?…:;\"'„“") for w in ocr_words(img)}
    want = {w.lower().strip(".,!?…:;\"'„“") for w in hook.split() if len(w) >= 4}
    return bool(seen & want) if want else None


if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    a = sys.argv[1:]
    if not a:
        print(__doc__)
        sys.exit(2)
    words = burned_text(a[0], float(a[1]) if len(a) > 1 else 0.0, float(a[2]) if len(a) > 2 else None)
    print("OCR unavailable" if words is None else (f"burned-in text: {words}" if has_burned_text(words) else "clean"))
