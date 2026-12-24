#!/usr/bin/env python3
"""Highlight Picker agent.

Finds the N most interesting 5–12 s moments in long raw footage from `input/`
by combining
  * audio peaks   – librosa onset strength (ball contact, shouts, claps) + RMS loudness
  * motion peaks  – OpenCV frame differencing (sprints, dives, jumps)
and cuts them into clips for the rest of the pipeline.

Each clip is cut so the strongest moment lands ~1.5 s in → the hook happens
inside the first 2 seconds of the Reel.

Usage:
    python scripts/highlight_picker.py                    # every video in input/
    python scripts/highlight_picker.py input/match.mp4 --top 3 --min 5 --max 12
    python scripts/highlight_picker.py --dry-run          # only print what would be cut

Output:
    work/clips/<video>_hl<N>.mp4
    work/clips/highlights.json   (manifest read by the next pipeline steps)
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from media_analysis import (GRID_HZ, Signals, action_rate_per_min, analyse, clip_energy,  # noqa: E402
                            require_ffmpeg, smooth)

ROOT = Path(__file__).resolve().parent.parent
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}

# Weights of the "interest" score. Audio onset catches the ball hit / shout,
# motion catches the rally itself; RMS gives crowd/team noise some say.
W_ONSET, W_RMS, W_MOTION = 0.45, 0.15, 0.40
LEAD_IN = 1.5          # seconds before the peak → hook lands inside the first 2 s
TRIPOD_MOTION = 1.5    # median frame difference below this = static camera
HANDLING_MOTION = 17.0  # static camera suddenly moving = somebody grabbed the phone
MIN_GAP = 2.0          # seconds between two picked highlights


def interest_curve(sig) -> np.ndarray:
    raw = W_ONSET * sig.onset + W_RMS * sig.rms + W_MOTION * sig.motion
    return smooth(raw, 0.5)


def pick_windows(score: np.ndarray, duration: float, top: int, min_len: float, max_len: float) -> list[dict]:
    n = score.size
    available = np.ones(n, dtype=bool)
    picks: list[dict] = []
    if duration <= min_len:
        return [{"start": 0.0, "end": round(duration, 2), "peak": float(np.argmax(score)) / GRID_HZ,
                 "peak_score": float(score.max(initial=0)), "mean_score": float(score.mean() if n else 0)}]
    for _ in range(top * 6):
        if len(picks) >= top:
            break
        masked = np.where(available, score, -1.0)
        p = int(np.argmax(masked))
        if masked[p] <= 0.05:  # nothing interesting left
            break
        peak_t = p / GRID_HZ
        # extend after the peak while the action continues (score stays high)
        thr = 0.35 * score[p]
        e = p
        while e + 1 < n and (e + 1 - p) / GRID_HZ < max_len - LEAD_IN and score[e + 1] >= thr:
            e += 1
        length = float(np.clip(LEAD_IN + (e - p) / GRID_HZ + 1.0, min_len, max_len))
        # walk back to where the action starts (serve / approach) – that's the hook
        b = p
        while b > 0 and (p - b) / GRID_HZ < 3.0 and score[b - 1] >= 0.5 * score[p]:
            b -= 1
        start = max(0.0, min(peak_t - LEAD_IN, b / GRID_HZ - 0.5))
        length = float(np.clip(max(length, (e / GRID_HZ + 1.0) - start), min_len, max_len))
        end = min(duration, start + length)
        start = max(0.0, end - length)  # near the end of the file: shift left
        s_i, e_i = int(start * GRID_HZ), max(int(start * GRID_HZ) + 1, int(end * GRID_HZ))
        lo_m = max(0, int((peak_t - 0.5) * GRID_HZ))
        if any(min(end, q["end"]) - max(start, q["start"]) > 0.3 * min(end - start, q["end"] - q["start"])
               for q in picks):  # would duplicate an already picked moment
            available[lo_m:min(n, p + int(0.5 * GRID_HZ) + 1)] = False
            continue
        picks.append({
            "start": round(start, 2), "end": round(end, 2), "peak": round(peak_t, 2),
            "peak_score": round(float(score[p]), 3),
            "mean_score": round(float(score[s_i:e_i].mean()), 3),
        })
        lo = max(0, int((start - MIN_GAP) * GRID_HZ))
        hi = min(n, int((end + MIN_GAP) * GRID_HZ))
        available[lo:hi] = False
        if not available.any():
            break
    # rank by a mix of the peak and how sustained the action is
    picks.sort(key=lambda w: 0.6 * w["peak_score"] + 0.4 * w["mean_score"], reverse=True)
    return picks


HDR_TONEMAP = ("zscale=t=linear:npl=100,format=gbrpf32le,zscale=p=bt709,tonemap=tonemap=hable:desat=0,"
               "zscale=t=bt709:m=bt709:r=tv,format=yuv420p")


def is_hdr(src: Path) -> bool:
    """iPhone/Android HDR (HLG / PQ) footage looks washed out unless tone-mapped to SDR."""
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=color_transfer,color_primaries", "-of", "default=nw=1", str(src)],
                         capture_output=True, text=True).stdout
    return "arib-std-b67" in out or "smpte2084" in out


def cut(src: Path, dst: Path, start: float, end: float, timeout: int = 300) -> None:
    """Frame-accurate cut (re-encode) so the hook frame is exactly where we want it.
    HDR sources are tone-mapped to SDR bt709 here, once, for the rest of the pipeline."""
    vf = ["-vf", HDR_TONEMAP] if is_hdr(src) else []
    cmd = [
        "ffmpeg", "-v", "error", "-y", "-ss", f"{start:.3f}", "-i", str(src), "-t", f"{end - start:.3f}",
        "-map", "0:v:0", "-map", "0:a:0?", *vf, "-c:v", "libx264", "-preset", "veryfast", "-crf", "18",
        "-pix_fmt", "yuv420p", "-color_primaries", "bt709", "-color_trc", "bt709", "-colorspace", "bt709",
        "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(dst),
    ]
    subprocess.run(cmd, check=True, timeout=timeout, capture_output=True, text=True)


def process(src: Path, out_dir: Path, top: int, min_len: float, max_len: float, dry_run: bool) -> list[dict]:
    print(f"▶ analysing {src.name} …", flush=True)
    info, sig = analyse(src)
    score, handling = interest_curve(sig), np.zeros(sig.times.size, dtype=bool)
    if np.median(sig.motion_raw) < TRIPOD_MOTION:  # phone stands still → the player is what moves
        near = int(1.5 * GRID_HZ)
        handling = np.convolve(sig.motion_raw > HANDLING_MOTION, np.ones(2 * near + 1), mode="same") > 0
        motion = np.clip(sig.motion_raw / 8.0, 0, 1)  # picking the phone up must not dwarf the sprints
        score = smooth(0.25 * sig.onset + 0.10 * sig.rms + 0.65 * motion, 0.5)
        score[handling] = 0
    windows = [w for w in pick_windows(score, info.duration, top * 2, min_len, max_len)
               if handling[int(w["start"] * GRID_HZ):int(w["end"] * GRID_HZ)].mean() < 0.15][:top]
    results = []
    for rank, w in enumerate(windows, 1):
        clip = out_dir / f"{src.stem}_hl{rank}.mp4"
        s_i, e_i = int(w["start"] * GRID_HZ), int(w["end"] * GRID_HZ)
        hook_e = min(e_i, s_i + 2 * GRID_HZ)
        entry = {
            "rank": rank,
            "source": str(src.relative_to(ROOT) if src.is_relative_to(ROOT) else src),
            "clip": str(clip.relative_to(ROOT) if clip.is_relative_to(ROOT) else clip),
            **w,
            "duration": round(w["end"] - w["start"], 2),
            "hook_energy": round(float(score[s_i:hook_e].max(initial=0)), 3),
            "audio_peak": round(float(sig.onset[s_i:e_i].max(initial=0)), 3),
            "motion_peak": round(float(sig.motion[s_i:e_i].max(initial=0)), 3),
            "width": info.width, "height": info.height,
        }
        # visual tempo of the clip → used by the Critic to match music BPM
        sub = Signals(sig.times[s_i:e_i] - sig.times[s_i], sig.onset[s_i:e_i], sig.rms[s_i:e_i],
                      sig.motion[s_i:e_i], sig.motion_raw[s_i:e_i], sig.heatmap)
        entry["action_rate_per_min"] = round(action_rate_per_min(sub), 1)
        entry["energy"] = round(clip_energy(sub.motion_raw, entry["action_rate_per_min"]), 3)
        entry["has_audio"] = info.has_audio
        # sub-folder of input/ is a free-form tag: input/campus/…, input/gym/…, input/funny/…
        entry["tags"] = [src.parent.name.lower()] if src.parent.name.lower() != "input" else []
        print(f"  #{rank}: {w['start']:7.2f}s → {w['end']:7.2f}s  peak@{w['peak']:.2f}s  "
              f"score={w['peak_score']:.2f}  → {clip.name}")
        if not dry_run:
            cut(src, clip, w["start"], w["end"])
        results.append(entry)
    return results


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("videos", nargs="*", type=Path, help="videos to scan (default: everything in input/)")
    ap.add_argument("--input-dir", type=Path, default=ROOT / "input")
    ap.add_argument("--out-dir", type=Path, default=ROOT / "work" / "clips")
    ap.add_argument("--top", type=int, default=3)
    ap.add_argument("--min", dest="min_len", type=float, default=5.0)
    ap.add_argument("--max", dest="max_len", type=float, default=12.0)
    ap.add_argument("--dry-run", action="store_true", help="analyse only, don't cut")
    args = ap.parse_args(argv)
    if args.min_len > args.max_len:
        ap.error("--min must be <= --max")

    require_ffmpeg()
    videos = [p.resolve() for p in args.videos] or sorted(
        p.resolve() for p in args.input_dir.rglob("*") if p.suffix.lower() in VIDEO_EXT)
    if not videos:
        print(f"No videos found in {args.input_dir}", file=sys.stderr)
        return 1
    out_dir = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    all_clips = []
    for v in videos:
        try:
            all_clips += process(v, out_dir, args.top, args.min_len, args.max_len, args.dry_run)
        except (ValueError, subprocess.CalledProcessError) as e:
            print(f"  ✗ {v.name}: {e}", file=sys.stderr)

    manifest = {"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "dry_run": args.dry_run, "clips": all_clips}
    (out_dir / "highlights.json").write_text(json.dumps(manifest, indent=2, ensure_ascii=False))
    print(f"✓ {len(all_clips)} highlight(s) → {out_dir / 'highlights.json'}")
    return 0 if all_clips else 1


if __name__ == "__main__":
    sys.exit(main())
