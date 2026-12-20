"""Shared audio/video analysis helpers (librosa + OpenCV + FFmpeg).

Used by highlight_picker.py and critic_agent.py so both agents "see" a clip
the same way: an audio-energy curve, a motion curve and a motion heat-map,
all sampled on one common time grid.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

GRID_HZ = 10  # analysis resolution: 10 samples per second

# Instagram Reels UI safe zone (normalised 9:16 frame, Meta creative guidance):
# keep text out of the top 14 % (status/profile), bottom 35 % (caption, audio, CTA)
# and the right-hand action buttons.
SAFE_ZONE = {"top": 0.14, "bottom": 0.65, "left": 0.06, "right": 0.88}

# Mean frame difference (0–255, 160 px wide, noise-gated) that counts as "full intensity".
# Tune after a few real clips: tripod footage of a whole court sits lower than handheld close-ups.
MOTION_FULL = 10.0
CUT_DIFF = 45.0  # mean frame difference above this is a scene cut, not motion


def box_in_safe_zone(box) -> bool:
    x, y, w, h = box
    z = SAFE_ZONE
    return y >= z["top"] - 1e-6 and y + h <= z["bottom"] + 1e-6 and x >= z["left"] - 1e-6 and x + w <= z["right"] + 1e-6


def clip_energy(motion_raw: np.ndarray, action_rate: float) -> float:
    """0 = static/calm … 1 = intense. Absolute motion level + how often action peaks happen."""
    motion_abs = float(np.percentile(motion_raw, 60)) / MOTION_FULL if motion_raw.size else 0.0
    return float(np.clip(0.6 * min(motion_abs, 1) + 0.4 * min(action_rate / 60, 1), 0, 1))


def heat_centroid_x(heat: np.ndarray) -> float:
    """Horizontal centre of motion (0..1) – used for smart 9:16 cropping."""
    col = heat.sum(axis=0)
    if col.sum() <= 0:
        return 0.5
    return float((np.arange(col.size) + 0.5) @ col / col.sum() / col.size)


@dataclass
class VideoInfo:
    width: int
    height: int
    fps: float
    duration: float
    has_audio: bool


@dataclass
class Signals:
    times: np.ndarray        # seconds, GRID_HZ spaced
    onset: np.ndarray        # librosa onset strength, normalised 0..1
    rms: np.ndarray          # loudness, normalised 0..1
    motion: np.ndarray       # mean frame difference, normalised 0..1
    motion_raw: np.ndarray   # mean frame difference, 0..255 scale
    heatmap: np.ndarray      # (H, W) float32, where motion happens, sums to 1


def require_ffmpeg() -> None:
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        raise SystemExit("FFmpeg (ffmpeg + ffprobe) must be installed and on PATH.")


def probe(path: str | Path) -> VideoInfo:
    require_ffmpeg()
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        check=True, capture_output=True, text=True,
    ).stdout
    data = json.loads(out)
    v = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
    if v is None:
        raise ValueError(f"{path}: no video stream")
    num, _, den = (v.get("avg_frame_rate") or "30/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    w, h = int(v["width"]), int(v["height"])
    # Phone footage often stores portrait video as landscape + rotation flag.
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    rot = int(v.get("tags", {}).get("rotate", rot))
    if abs(rot) % 180 == 90:
        w, h = h, w
    duration = float(data["format"].get("duration") or v.get("duration") or 0)
    has_audio = any(s.get("codec_type") == "audio" for s in data["streams"])
    return VideoInfo(w, h, fps or 30.0, duration, has_audio)


def _norm(x: np.ndarray) -> np.ndarray:
    """Robust 0..1 normalisation (5th..98th percentile) so one spike doesn't flatten the rest."""
    if x.size == 0:
        return x
    lo, hi = np.percentile(x, 5), np.percentile(x, 98)
    if hi - lo < 1e-9:
        return np.zeros_like(x, dtype=np.float32)
    return np.clip((x - lo) / (hi - lo), 0, 1).astype(np.float32)


def _resample(src_t: np.ndarray, src_v: np.ndarray, dst_t: np.ndarray) -> np.ndarray:
    if src_t.size == 0:
        return np.zeros_like(dst_t, dtype=np.float32)
    return np.interp(dst_t, src_t, src_v).astype(np.float32)


def load_audio(path: str | Path, sr: int = 22050) -> np.ndarray:
    """Decode audio track to mono float32 via FFmpeg (works for any container)."""
    import librosa

    require_ffmpeg()
    with tempfile.TemporaryDirectory() as tmp:
        wav = Path(tmp) / "a.wav"
        r = subprocess.run(
            ["ffmpeg", "-v", "error", "-y", "-i", str(path), "-vn", "-ac", "1", "-ar", str(sr), str(wav)],
            capture_output=True, text=True,
        )
        if r.returncode != 0 or not wav.exists():
            return np.zeros(0, dtype=np.float32)
        y, _ = librosa.load(str(wav), sr=sr, mono=True)
    return y


def audio_curves(path: str | Path, times: np.ndarray, sr: int = 22050) -> tuple[np.ndarray, np.ndarray]:
    """Onset strength (ball hits, shouts, claps) and RMS loudness on the time grid."""
    import librosa

    y = load_audio(path, sr)
    if y.size < sr // 2:
        z = np.zeros_like(times, dtype=np.float32)
        return z, z
    hop = 512
    onset = librosa.onset.onset_strength(y=y, sr=sr, hop_length=hop)
    rms = librosa.feature.rms(y=y, hop_length=hop)[0]
    t_on = librosa.frames_to_time(np.arange(onset.size), sr=sr, hop_length=hop)
    t_rms = librosa.frames_to_time(np.arange(rms.size), sr=sr, hop_length=hop)
    # max-pool onset into grid bins so short percussive hits aren't averaged away
    on_grid = np.zeros_like(times, dtype=np.float32)
    idx = np.clip(np.searchsorted(times, t_on), 0, times.size - 1)
    np.maximum.at(on_grid, idx, onset.astype(np.float32))
    return _norm(on_grid), _norm(_resample(t_rms, rms, times))


def motion_curve(path: str | Path, times: np.ndarray, sample_fps: float = 8.0,
                 width: int = 160) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Mean absolute frame difference (OpenCV) + a spatial heat-map of motion.

    Frames are sampled at `sample_fps` and downscaled to `width` px for speed.
    Returns (normalised curve, raw curve, heatmap).
    """
    import cv2

    cap = cv2.VideoCapture(str(path))
    if not cap.isOpened():
        raise ValueError(f"OpenCV cannot open {path}")
    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps / sample_fps)))
    prev = None
    heat = None
    ts, vals = [], []
    i = 0
    while True:
        ok = cap.grab()
        if not ok:
            break
        if i % step == 0:
            ok, frame = cap.retrieve()
            if not ok:
                break
            h, w = frame.shape[:2]
            small = cv2.resize(frame, (width, max(1, int(h * width / w))), interpolation=cv2.INTER_AREA)
            gray = cv2.GaussianBlur(cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), (5, 5), 0)
            if prev is not None and prev.shape == gray.shape:
                diff = cv2.absdiff(gray, prev).astype(np.float32)
                # suppress sensor noise / tiny camera shake
                diff[diff < 12] = 0
                m = float(diff.mean())
                if m > CUT_DIFF:  # hard cut / flash → not "action"; reuse last value
                    m = vals[-1] if vals else 0.0
                else:
                    heat = diff if heat is None else heat + diff
                vals.append(m)
                ts.append(i / fps)
            prev = gray
        i += 1
    cap.release()
    raw = _resample(np.array(ts), np.array(vals), times)
    if heat is None or heat.sum() <= 0:
        heat = np.ones((16, 9), dtype=np.float32)
    heat = (heat / heat.sum()).astype(np.float32)
    return _norm(raw), raw, heat


def analyse(path: str | Path) -> tuple[VideoInfo, Signals]:
    info = probe(path)
    n = max(1, int(np.ceil(info.duration * GRID_HZ)))
    times = np.arange(n, dtype=np.float32) / GRID_HZ
    onset, rms = audio_curves(path, times) if info.has_audio else (np.zeros(n, np.float32),) * 2
    motion, motion_raw, heat = motion_curve(path, times)
    return info, Signals(times, onset, rms, motion, motion_raw, heat)


def smooth(x: np.ndarray, seconds: float) -> np.ndarray:
    k = max(1, int(seconds * GRID_HZ))
    if k <= 1 or x.size < k:
        return x
    kernel = np.hanning(k + 2)[1:-1]
    kernel /= kernel.sum()
    return np.convolve(x, kernel, mode="same").astype(np.float32)


def action_rate_per_min(sig: Signals) -> float:
    """How many distinct 'action peaks' (hits, sprints, dives) happen per minute.

    Used as the visual tempo of a clip when matching music BPM.
    """
    from scipy.signal import find_peaks  # scipy is a librosa dependency

    combo = smooth(0.5 * sig.onset + 0.5 * sig.motion, 0.3)
    if combo.size < 3:
        return 0.0
    peaks, _ = find_peaks(combo, height=0.45, distance=int(0.35 * GRID_HZ), prominence=0.15)
    dur = sig.times[-1] + 1 / GRID_HZ
    return float(len(peaks) / dur * 60) if dur > 0 else 0.0


def estimate_bpm(path: str | Path) -> float | None:
    """Tempo of an audio/music file (librosa beat tracker)."""
    import librosa

    y = load_audio(path)
    if y.size < 22050 * 3:
        return None
    tempo, _ = librosa.beat.beat_track(y=y, sr=22050)
    tempo = float(np.atleast_1d(tempo)[0])
    return round(tempo, 1) if tempo > 0 else None
