#!/usr/bin/env python3
"""Montage editor: an edit spec (JSON) → finished 1080×1920 Reels, through the council.

The daily batch turns ONE clip into one Reel. This tool cuts SEVERAL clips together,
with speed changes, freeze frames, timed texts and a 9:16 crop that follows the player.

Spec (see README, "Montage"):
  {"reels": [{"id": "E01", "theme": "action", "hook": "...", "hook_until": 2.8, "hook_px": 90, "hook_y": 0.5,
              "caption": "...", "hashtags": ["#..."],
              "music": "energy/track.m4a", "music_offset": 0.0,
              "segments": [{"src": "training/a.mp4", "in": 12.0, "out": 14.1, "speed": 1.0,
                            "track": true, "zoom": 1.2, "zoom_to": 1.4, "cx": 0.5, "cy": 0.5,
                            "freeze": 0.0, "dy": 0.04, "rotate180": false, "layout": "crop", "eq": "eq=gamma=1.5"}],
              "texts": [{"text": "...", "start": 3.0, "end": 4.5, "y": 0.5, "px": 90}]}]}

`ai` 0–1 blends in AI upscaling (see upscale.py); `zoom` 0.8–1 shows more of the scene (the ground gets stretched).
`dy` moves the framing relative to the tracked player (negative = player lower in the picture).
`xfade` dissolves a segment in over that many seconds (hides a cut).
`whip` joins two segments with a vertical camera-tumble blur of that many seconds.
A `\\n` in a text or hook forces a line break.
`src` is relative to INPUT_DIR, `music` to MUSIC_DIR.

Usage:  python scripts/edit_reel.py edits/2026-12-24.json --out work/edits [--only E01,E02] [--log]
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import cv2
import numpy as np
from scipy.ndimage import gaussian_filter1d

sys.path.insert(0, str(Path(__file__).resolve().parent))
import reel_text  # noqa: E402
from council import brand_safety_agent, qa_agent  # noqa: E402
from council.common import INPUT_DIR, MUSIC_DIR, PASS_SCORE, load_json  # noqa: E402
from council.render import FPS, H, W, burnable  # noqa: E402
from critic_agent import critique  # noqa: E402
from highlight_picker import HDR_TONEMAP, is_hdr  # noqa: E402
from media_analysis import probe  # noqa: E402
from performance_log import log_variants  # noqa: E402
from trend_scout import load_trends  # noqa: E402
from upscale import upscale  # noqa: E402

cv2.setNumThreads(1)  # reels already render in parallel processes


def seg_frames(s: dict) -> tuple[int, int]:
    """(moving frames, frozen frames)"""
    return (round((s["out"] - s["in"]) / s.get("speed", 1.0) * FPS), round(s.get("freeze", 0.0) * FPS))


def decode(s: dict) -> np.ndarray:
    src = INPUT_DIR / s["src"]
    info = probe(src)
    w, h = info.width, info.height
    n, _ = seg_frames(s)
    vf = [f"setpts=(PTS-STARTPTS)/{s.get('speed', 1.0)}", f"fps={FPS}"]
    if is_hdr(src):
        vf.append(HDR_TONEMAP)
    if s.get("eq"):
        vf.append(s["eq"])
    if s.get("rotate180"):
        vf.append("hflip,vflip")
    raw = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(s["in"]), "-t", str(s["out"] - s["in"] + 0.1), "-i", str(src),
                          "-an", "-vf", ",".join(vf), "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                         check=True, capture_output=True, timeout=300).stdout
    fr = np.frombuffer(raw, np.uint8).reshape(-1, h, w, 3)
    if len(fr) == 0:
        raise ValueError(f"{s['src']}: no frames in {s['in']}–{s['out']} s")
    return fr


def track_player(frames: np.ndarray, start_x: float | None) -> np.ndarray | None:
    """Smoothed (cx, cy) of the red training jersey per frame, or None when it is not visible."""
    h, w = frames.shape[1:3]
    sw, sh = 640, round(640 * h / w)
    pts, prev = [], start_x
    for f in frames:
        hsv = cv2.cvtColor(cv2.resize(f, (sw, sh), interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2HSV)
        hue = hsv[..., 0]
        m = (((hue < 4) | (hue > 168)) & (hsv[..., 1] > 120) & (hsv[..., 2] > 60)).astype(np.uint8)
        m = cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8))
        n, _, st, c = cv2.connectedComponentsWithStats(m)
        best = None
        for k in range(1, n):
            if st[k, 4] < 25 or st[k, 2] > 5 * st[k, 3]:  # specks, red net tape
                continue
            x = c[k][0] / sw
            score = st[k, 4] * (np.exp(-((x - prev) / 0.15) ** 2) if prev is not None else 1)
            if score > 15 and (best is None or score > best[0]):
                best = (score, x, c[k][1] / sh)
        if best:
            prev = best[1]
            pts.append(best[1:])
        else:
            pts.append((np.nan, np.nan))
    a = np.array(pts)
    ok = ~np.isnan(a[:, 0])
    if ok.sum() < max(3, 0.2 * len(a)):
        return None
    idx = np.arange(len(a))
    for j in (0, 1):
        a[:, j] = gaussian_filter1d(np.interp(idx, idx[ok], a[ok, j]), 5, mode="nearest")
    return a


def frames_of(s: dict):
    fr = decode(s)
    h, w = fr.shape[1:3]
    n, hold = seg_frames(s)
    path = track_player(fr, s.get("cx")) if s.get("track") else None
    z0, z1 = s.get("zoom", 1.0), s.get("zoom_to", s.get("zoom", 1.0))
    total = n + hold
    for i in range(total):
        k = min(i, len(fr) - 1)
        f = fr[k]
        z = z0 + (z1 - z0) * i / max(1, total - 1)
        cx, cy = (path[k][0], path[k][1] + s.get("dy", 0.04)) if path is not None else (s.get("cx", 0.5), s.get("cy", 0.5))
        if s.get("layout") == "fit":  # whole-ish landscape picture on a blurred background
            ch, cw = int(h / z), min(w, int(h / z * 1.25))
            x, y = int(np.clip(cx * w - cw / 2, 0, w - cw)), int(np.clip(cy * h - ch / 2, 0, h - ch))
            pic = f[y:y + ch, x:x + cw]
            ph = round(W * ch / cw)
            small = cv2.GaussianBlur(cv2.resize(pic, (54, 96), interpolation=cv2.INTER_AREA), (0, 0), 6)
            out = (cv2.resize(small, (W, H), interpolation=cv2.INTER_CUBIC) * 0.45).astype(np.uint8)
            top = int(0.28 * H)
            out[top:top + ph] = cv2.resize(pic, (W, ph), interpolation=cv2.INTER_LANCZOS4)
        else:
            ch = min(h, w * H / W) / z
            cw = ch * W / H
            x, y = np.clip(cx * w - cw / 2, 0, w - cw), np.clip(cy * h - ch / 2, 0, max(0, h - ch))
            M = np.array([[W / cw, 0, -x * W / cw], [0, H / ch, -y * H / ch]], np.float64)  # sub-pixel = no jitter
            shrink = W / cw < 0.9
            if ch > h:  # zoom < 1 shows more than the source height: the ground at the bottom is stretched, ever more downwards
                rows = np.arange(H) * ch / H
                keep = 0.72 * h                      # untouched part; below it `u` runs 0..1 over the stretched ground
                u = np.clip((rows - keep) / (ch - keep), 0, 1)
                k_ = (ch - keep) / (h - 1 - keep)    # starts with the original scale, ends exactly on the last row
                rows = np.where(rows < keep, rows, keep + (h - 1 - keep) * (k_ * u + (1 - k_) * u ** 2) if k_ <= 2 else rows)
                mx = np.tile((x + np.arange(W) * cw / W).astype(np.float32), (H, 1))
                my = np.tile(np.clip(rows, 0, h - 1).astype(np.float32)[:, None], (1, W))
                out = cv2.remap(f, mx, my, cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
            else:
                out = cv2.warpAffine(f, M, (W, H), flags=cv2.INTER_AREA if shrink else cv2.INTER_CUBIC,
                                     borderMode=cv2.BORDER_REPLICATE)
            if s.get("ai"):
                small = cv2.resize(out, (round(cw), round(ch)), interpolation=cv2.INTER_AREA)
                out = cv2.addWeighted(upscale(small, (W, H)), s["ai"], out, 1 - s["ai"], 0)
        yield out


def whip_frame(prev: np.ndarray, new: np.ndarray, t: float) -> np.ndarray:
    """Camera tumble: `prev` slides out upwards, `new` follows from below, with vertical motion blur."""
    e = t * t * (3 - 2 * t)
    y = int(e * H)
    f = np.vstack([prev[y:], new[:y]])
    k = max(1, int(0.22 * H * np.sin(np.pi * t)))
    return cv2.blur(f, (1, k), borderType=cv2.BORDER_REPLICATE)


def text_layers(r: dict, dur: float, tmp: Path) -> tuple[list[tuple[Path, float, float]], list[dict]]:
    """Hook and texts as full-frame PNG overlays [(file, start, end)] + boxes for the council."""
    texts = [{"text": r["hook"], "start": 0.0, "end": r.get("hook_until", 2.8), "kind": "hook", "px": r.get("hook_px", reel_text.PX),
              "y": r.get("hook_y", reel_text.CENTER_Y)}]
    texts += [{"kind": "text", **t} for t in r.get("texts", [])]
    layers, boxes = [], []
    for i, t in enumerate(texts):
        px, end = t.get("px", reel_text.PX), min(dur, t["end"])
        im, box = reel_text.render(t["text"], px, t.get("y", reel_text.CENTER_Y))
        im.save(tmp / f"t{i}.png")
        layers.append((tmp / f"t{i}.png", t["start"], end))
        boxes.append({"kind": t["kind"], "text": burnable(t["text"].replace("\n", " ").lower()), "start": t["start"],
                      "end": round(end, 2), "font_px": px, "box": box})
    return layers, boxes


def build(r: dict, out_dir: str, run_id: str, clean: bool = False) -> dict:
    out = Path(out_dir) / f"{r['id']}.mp4"
    out.parent.mkdir(parents=True, exist_ok=True)
    dur = sum(sum(seg_frames(s)) for s in r["segments"]) / FPS
    music = MUSIC_DIR / r["music"]
    meta = load_json(MUSIC_DIR / "library.json", {}).get("tracks", {}).get(r["music"], {})
    with tempfile.TemporaryDirectory() as tmp:
        layers, boxes = text_layers(r, dur, Path(tmp))
        chain, cur = ["[0:v]unsharp=5:5:0.5" + (",split[v0][raw]" if clean else "[v0]")], "v0"
        if clean:  # second file without text, for typing it in the Instagram app
            chain.append("[raw]setsar=1,format=yuv420p[vc]")
        for i, (_, a0, a1) in enumerate(layers):
            chain.append(f"[{cur}][{i + 2}:v]overlay=0:0:format=auto:enable='gte(t,{a0:.3f})*lt(t,{a1:.3f})'[v{i + 1}]")
            cur = f"v{i + 1}"
        pngs = [x for f, _, _ in layers for x in ("-i", str(f))]
        cmd = ["ffmpeg", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-",
               "-ss", str(r.get("music_offset", 0.0)), "-i", str(music), *pngs, "-filter_complex",
               f"{';'.join(chain)};[{cur}]setsar=1,format=yuv420p[v];"
               f"[1:a]aresample=48000,adelay={int(r.get('music_delay', 0) * 1000)}:all=1,apad,atrim=0:{dur:.3f},"
               f"loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,afade=t=out:st={max(0, dur - 0.4):.2f}:d=0.4,"
               "aformat=channel_layouts=stereo" + (",asplit[a][ac]" if clean else "[a]")]
        enc = ["-t", f"{dur:.3f}", "-c:v", "libx264", "-preset", os.environ.get("X264_PRESET", "fast"), "-crf", "20",
               "-profile:v", "high", "-level", "4.2", "-g", str(FPS * 2), "-colorspace", "bt709", "-color_primaries", "bt709",
               "-color_trc", "bt709", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart"]
        cmd += ["-map", "[v]", "-map", "[a]", *enc, str(out)]
        if clean:
            cmd += ["-map", "[vc]", "-map", "[ac]", *enc, str(out.with_name(f"{out.stem}_clean.mp4"))]
        p = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        try:
            last = None
            for s in r["segments"]:
                fade, prev = round(s.get("xfade", 0.0) * FPS), last  # dissolve from the previous segment's last frame
                for i, f in enumerate(frames_of(s)):
                    if prev is not None and i < fade:
                        a = (i + 1) / (fade + 1)
                        f = cv2.addWeighted(f, a, prev, 1 - a, 0)
                    whip = round(s.get("whip", 0.0) * FPS)
                    if prev is not None and i < whip:
                        f = whip_frame(prev, f, (i + 1) / (whip + 1))
                    p.stdin.write(f.tobytes())
                    last = f
        finally:
            p.stdin.close()
            code = p.wait(timeout=300)
        if code:
            raise RuntimeError(f"ffmpeg exit {code}")
    r = {**r, "hook": burnable(r["hook"].replace("\n", " "))}
    out.with_suffix(".overlays.json").write_text(json.dumps(boxes, ensure_ascii=False, indent=1))
    longest = max(r["segments"], key=lambda s: s["out"] - s["in"])
    v = {"id": r["id"], "theme": r["theme"], "hook": r["hook"], "caption": r["caption"], "hashtags": r["hashtags"],
         "format_id": r.get("format_id"), "hook_template_id": None, "video": str(out), "clip": str(out), "overlays": boxes,
         "duration_s": round(dur, 2), "source": f"input/{longest['src']}", "source_start": longest["in"],
         "source_end": longest["out"], "stage": "manual_edit",
         "extra_sources": [[f"input/{s['src']}", s["in"], s["out"]] for s in r["segments"] if s is not longest],
         "music": {"file": f"music/{r['music']}", "path": str(music), "folder": r["music"].split("/")[0],
                   "track": meta.get("title"), "artist": meta.get("artist"), "bpm": meta.get("bpm"), "mood": meta.get("mood"),
                   "license": meta.get("license")}}
    crit = critique(v, load_trends(), {})["critic"]
    brand = brand_safety_agent.review(v["theme"], " ".join(b["text"] for b in boxes), v["caption"], v["hashtags"], "")
    qa = qa_agent.check(out, boxes, hook=v["hook"])
    v["critic"] = crit
    v["council"] = {"critic": crit, "brand": brand, "qa": qa}
    v["failed_gates"] = [n for n, ok in (("critic", crit["score"] >= PASS_SCORE), ("brand", brand["passed"]),
                                         ("qa", qa["passed"])) if not ok]
    v["status"] = "rejected" if v["failed_gates"] else "approved"
    return v


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("spec", type=Path)
    ap.add_argument("--out", type=Path, default=Path("work/edits"))
    ap.add_argument("--only", help="comma separated reel ids")
    ap.add_argument("--workers", type=int, default=2)
    ap.add_argument("--clean", action="store_true", help="also write <id>_clean.mp4 without on-screen text")
    ap.add_argument("--log", action="store_true", help="write approved Reels to data/history.json")
    a = ap.parse_args(argv)
    reels = json.loads(a.spec.read_text(encoding="utf-8"))["reels"]
    if a.only:
        reels = [r for r in reels if r["id"] in a.only.split(",")]
    run_id, t0 = f"edit-{date.today().isoformat()}", time.time()
    with ProcessPoolExecutor(a.workers) as ex:
        res = list(ex.map(build, reels, [str(a.out)] * len(reels), [run_id] * len(reels), [a.clean] * len(reels)))
    for v in res:
        c = v["council"]
        print(f"{'✓' if v['status'] == 'approved' else '✗'} {v['id']} {v['duration_s']} s  critic {c['critic']['score']} "
              f"{c['critic']['subscores']}  brand {c['brand']['score']}  qa {'ok' if c['qa']['passed'] else c['qa']['errors']}  "
              f"{v['hook']}")
        for x in c["critic"].get("fixes", [])[:3] + c["brand"]["issues"][:2] + c["qa"]["warnings"][:3]:
            print("     ·", x)
    (a.out / "report.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str))
    if a.log:
        log_variants([v for v in res if v["status"] == "approved"], run_id)
    print(f"{time.time() - t0:.0f} s")
    return 0 if all(v["status"] == "approved" for v in res) else 1


if __name__ == "__main__":
    raise SystemExit(main())
