#!/usr/bin/env python3
"""Fit a montage spec to the music, so every cut lands on a beat (uses the beat finder of the `recut` skill).

In a spec for edit_reel.py write lengths in beats instead of seconds:
  "beat_sync": 26.657                  the moment in the track that must land on the first frame of segment `drop_seg`
  "drop_seg": 2
  segments: {"src": ..., "in": 12.0, "beats": 4}       `out` is computed from the beats
  texts:    {"text": ..., "from_seg": 2, "to_seg": 5}  shown from the start of one segment to the end of another
  "hook_to_seg": 1                     the hook stays until the end of that segment
Reels without `beat_sync` pass through unchanged.

Usage:  python scripts/beat_fit.py edits/draft.json edits/2026-12-27.json
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "scripts"), str(ROOT / ".claude/skills/recut/scripts")]
import beats as recut_beats  # noqa: E402
from council.common import MUSIC_DIR  # noqa: E402
from council.render import FPS  # noqa: E402


def track_beats(path: Path) -> np.ndarray:
    env = recut_beats.onset_envelope(recut_beats.load(str(path)))
    _, period = recut_beats.tempo(env)
    return recut_beats.track(env, period) * recut_beats.HOP / recut_beats.SR


def fit(r: dict) -> dict:
    if "beat_sync" not in r:
        return r
    r = json.loads(json.dumps(r))
    grid = track_beats(MUSIC_DIR / r["music"])
    segs = r["segments"]
    drop = int(np.argmin(np.abs(grid - r.pop("beat_sync"))))
    first = drop - sum(s["beats"] for s in segs[:r.pop("drop_seg", 0)])
    marks = first + np.cumsum([0] + [s["beats"] for s in segs])
    if marks[0] < 0 or marks[-1] >= len(grid):
        raise SystemExit(f"{r['id']}: the track has no beats {marks[0]}..{marks[-1]} (0..{len(grid) - 1})")
    r["music_offset"] = round(float(grid[marks[0]]), 3)
    cuts = np.round((grid[marks] - grid[marks[0]]) * FPS).astype(int)  # whole frames, no drift
    for s, a, b in zip(segs, cuts, cuts[1:]):
        s.pop("beats")
        s["out"] = round(s["in"] + (b - a) / FPS * s.get("speed", 1.0), 4)
    if "hook_to_seg" in r:
        r["hook_until"] = round(cuts[r.pop("hook_to_seg") + 1] / FPS, 3)
    for t in r.get("texts", []):
        if "from_seg" in t:
            t["start"] = round(cuts[t.pop("from_seg")] / FPS, 3)
            t["end"] = round(cuts[t.pop("to_seg") + 1] / FPS, 3)
    print(f"{r['id']}: {cuts[-1] / FPS:.2f} s, cuts at {[round(c / FPS, 2) for c in cuts[1:-1].tolist()]}")
    return r


if __name__ == "__main__":
    src, dst = map(Path, sys.argv[1:3])
    spec = json.loads(src.read_text(encoding="utf-8"))
    spec["reels"] = [fit(r) for r in spec["reels"]]
    dst.write_text(json.dumps(spec, ensure_ascii=False, indent=1), encoding="utf-8")
