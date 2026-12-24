#!/usr/bin/env python3
"""Renderer: clip + music + hook + subtitles → finished 1080×1920 Reel (FFmpeg + libass).

  1. smart 9:16 crop centred on where the motion is (OpenCV heat-map)
  2. faster-whisper subtitles if somebody speaks (Czech, VAD-filtered)
  3. hook text 0–2.8 s inside the Reels safe zone, subtitles above the caption UI
  4. music from the Vibe Matcher at the beat-synced offset, mixed under the
     original sound (ball hits stay audible), loudness-normalised to −14 LUFS
  5. H.264 high / yuv420p / 30 fps / AAC 48 kHz / faststart

Writes <out>.mp4 and <out>.overlays.json (text boxes, read by Critic + QA).

The FFmpeg path is the default and needs nothing but ffmpeg (font in assets/fonts). A
Remotion template can replace `render()` later as long as it writes the same
two files.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
import textwrap
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from council.common import REEL_LANG  # noqa: E402
from media_analysis import SAFE_ZONE, analyse, heat_centroid_x, load_audio  # noqa: E402

W, H, FPS = 1080, 1920, 30
FONTS = Path(__file__).resolve().parents[2] / "assets" / "fonts"
FONT = os.environ.get("REEL_FONT", "Reel Serif")  # same look as scripts/reel_text.py
HOOK_PX, SUB_PX = 90, 60
ASS_SCALE = 1.474                    # libass sizes a font by ascent + descent, not by em
HOOK_CENTER = 0.5                    # middle of the screen; a bit higher when subtitles follow below
SUB_BOTTOM = SAFE_ZONE["bottom"] - 0.03  # subtitles end above the caption/CTA UI
SIDE = 0.08                          # left margin; right edge stays < SAFE_ZONE["right"]
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200d]")
FFMPEG_TIMEOUT = int(os.environ.get("FFMPEG_TIMEOUT", "300"))

TRACK_HZ = 5  # samples per second for the player-following crop

_whisper = None


def burnable(text: str) -> str:
    """libass cannot draw colour emoji → strip them from burned-in text (they stay in the caption)."""
    return re.sub(r"\s{2,}", " ", EMOJI.sub("", text or "")).strip()


def transcribe(clip: Path) -> list[dict]:
    """faster-whisper segments [{start, end, text}] – empty if no speech or whisper missing."""
    global _whisper
    if os.environ.get("WHISPER_DISABLE") == "1":
        return []
    try:
        from faster_whisper import WhisperModel
    except ImportError:
        return []
    if _whisper is None:
        _whisper = WhisperModel(os.environ.get("WHISPER_MODEL", "small"), device="cpu", compute_type="int8",
                                cpu_threads=int(os.environ.get("WHISPER_THREADS", "2")))
    segs, _ = _whisper.transcribe(load_audio(clip, 16000), language=os.environ.get("WHISPER_LANG", "cs"), vad_filter=True,
                                  task="translate" if REEL_LANG == "en" else "transcribe",  # Czech speech → English subtitles
                                  beam_size=1, condition_on_previous_text=False)
    out = []
    for s in segs:
        if s.no_speech_prob > 0.6 or s.avg_logprob < -1.0 or not s.text.strip():
            continue
        out.append({"start": round(s.start, 2), "end": round(s.end, 2), "text": s.text.strip()})
    return out


def _ts(t: float) -> str:
    t = max(0.0, t)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def _ass_escape(s: str) -> str:
    return s.replace("\\", "").replace("{", "(").replace("}", ")")


def _wrap(text: str, width: int, max_lines: int) -> list[str]:
    lines = textwrap.wrap(text, width=width, break_long_words=False) or [""]
    if len(lines) > max_lines:
        lines = lines[: max_lines - 1] + [" ".join(lines[max_lines - 1:])]
    return lines


def build_ass(hook: str, subs: list[dict], duration: float) -> tuple[str, list[dict]]:
    """ASS script + overlay boxes (normalised x, y, w, h) for Critic/QA."""
    overlays = []
    hook_txt = burnable(hook).lower()
    hook_px = HOOK_PX
    hook_lines = _wrap(hook_txt, 18, 2)
    if max((len(l) for l in hook_lines), default=0) > 20:
        hook_px, hook_lines = 72, _wrap(hook_txt, 21, 3)
    hook_end = min(duration, 2.8)
    side_px = int(SIDE * W)
    hh = len(hook_lines) * hook_px * ASS_SCALE / H
    hook_top = HOOK_CENTER - (0.05 if subs else 0) - hh / 2
    hook_margin_v = int(hook_top * H)
    head = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {W}
PlayResY: {H}
WrapStyle: 2
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Hook,{FONT},{round(hook_px * ASS_SCALE)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,5,1,8,{side_px},{side_px},{hook_margin_v},1
Style: Sub,{FONT},{round(SUB_PX * ASS_SCALE)},&H00FFFFFF,&H00FFFFFF,&H00000000,&H64000000,0,0,0,0,100,100,0,0,1,4,1,2,{side_px},{W - int(SAFE_ZONE['right'] * W)},{int((1 - SUB_BOTTOM) * H)},1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    events = []
    if hook_txt:
        events.append(f"Dialogue: 1,{_ts(0)},{_ts(hook_end)},Hook,,0,0,0,,{{\\fad(0,200)}}"
                      + "\\N".join(_ass_escape(l) for l in hook_lines))
        overlays.append({"kind": "hook", "text": hook_txt, "start": 0.0, "end": hook_end, "font_px": hook_px,
                         "box": [SIDE, round(hook_top, 4), SAFE_ZONE["right"] - SIDE, round(hh, 4)]})
    for s in subs:
        lines = _wrap(burnable(s["text"]), 26, 2)
        # long segments → chunks of max 2 lines, time split proportionally to length
        chunks, cur = [], []
        for w_ in burnable(s["text"]).split():
            cur.append(w_)
            if len(" ".join(cur)) > 46:
                chunks.append(" ".join(cur))
                cur = []
        if cur:
            chunks.append(" ".join(cur))
        total = sum(len(c) for c in chunks) or 1
        t = s["start"]
        for c in chunks:
            dt = (s["end"] - s["start"]) * len(c) / total
            start = t  # hook (middle) and subtitles (lower third) never share screen space
            end = min(duration, t + dt)
            t += dt
            if end - start < 0.3:
                continue
            lines = _wrap(c, 26, 2)
            events.append(f"Dialogue: 0,{_ts(start)},{_ts(end)},Sub,,0,0,0,,"
                          + "\\N".join(_ass_escape(l) for l in lines))
            sh = (len(lines) * SUB_PX * 1.22 + 10) / H
            overlays.append({"kind": "subtitle", "text": c, "start": round(start, 2), "end": round(end, 2),
                             "font_px": SUB_PX, "box": [SIDE, round(SUB_BOTTOM - sh, 4), SAFE_ZONE["right"] - SIDE, round(sh, 4)]})
    return head + "\n".join(events) + "\n", overlays


def player_path(clip: Path) -> list[float] | None:
    """Horizontal position (0–1) of the red training jersey, 5× per second, or None if not visible."""
    import cv2
    import numpy as np
    from scipy.ndimage import gaussian_filter1d

    p = subprocess.run(["ffmpeg", "-v", "error", "-i", str(clip), "-vf", f"fps={TRACK_HZ},scale=640:360", "-f", "rawvideo",
                        "-pix_fmt", "bgr24", "-"], capture_output=True, timeout=FFMPEG_TIMEOUT)
    fr = np.frombuffer(p.stdout, np.uint8)
    fr = fr[: fr.size // (640 * 360 * 3) * 640 * 360 * 3].reshape(-1, 360, 640, 3)
    xs, prev = [], None
    for f in fr:
        hsv = cv2.cvtColor(f, cv2.COLOR_BGR2HSV)
        m = (((hsv[..., 0] < 4) | (hsv[..., 0] > 168)) & (hsv[..., 1] > 120) & (hsv[..., 2] > 60)).astype(np.uint8)
        n, _, st, c = cv2.connectedComponentsWithStats(cv2.morphologyEx(m, cv2.MORPH_OPEN, np.ones((3, 3), np.uint8)))
        best = None
        for k in range(1, n):
            if st[k, 4] < 40 or st[k, 2] > 5 * st[k, 3]:  # specks, red net tape
                continue
            score = st[k, 4] * (np.exp(-((c[k][0] / 640 - prev) / 0.25) ** 2) if prev is not None else 1)
            if score > 15 and (best is None or score > best[0]):
                best = (score, c[k][0] / 640)
        prev = best[1] if best else prev
        xs.append(best[1] if best else np.nan)
    a = np.array(xs)
    ok = ~np.isnan(a)
    if ok.sum() < max(3, 0.4 * len(a)):
        return None
    i = np.arange(len(a))
    return [round(float(x), 4) for x in gaussian_filter1d(np.interp(i, i[ok], a[ok]), 1.2, mode="nearest")]


def _crop_filter(src_w: int, src_h: int, cx: float, path: list[float] | None = None) -> str:
    if src_w / src_h > W / H:  # wider than 9:16 → scale to height, crop around motion
        sw = int(round(src_w * H / src_h / 2) * 2)
        if path:  # follow the player: piecewise linear pan
            px = [min(max(x * sw - W / 2, 0), sw - W) for x in path]
            expr = f"{px[0]:.1f}" + "".join(f"+({b - a:.1f})*clip(t*{TRACK_HZ}-{i}\\,0\\,1)"
                                            for i, (a, b) in enumerate(zip(px, px[1:])) if abs(b - a) >= 0.1)
            return f"scale={sw}:{H}:flags=lanczos,crop={W}:{H}:{expr}:0"
        x = int(min(max(cx * sw - W / 2, 0), sw - W))
        return f"scale={sw}:{H}:flags=lanczos,crop={W}:{H}:{x}:0"
    sh = int(round(src_h * W / src_w / 2) * 2)
    y = max(0, (sh - H) // 2)
    return f"scale={W}:{sh}:flags=lanczos,crop={W}:{H}:0:{y}"


def render(clip: Path, out: Path, hook: str, music: Path | None, music_offset: float = 0.0,
           captions: bool = True, speech: str = "keep") -> dict:
    """speech: keep (original sound + subtitles) · mute (original sound off, no subtitles)."""
    clip, out = Path(clip), Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    info, sig = analyse(clip)
    cx = heat_centroid_x(sig.heatmap)
    path = player_path(clip) if info.width / info.height > W / H else None
    dur = round(info.duration, 3)
    subs = []
    if captions and speech == "keep" and info.has_audio:
        try:
            subs = transcribe(clip)
        except Exception as e:  # subtitles are optional – never lose the whole Reel over them
            print(f"  ! subtitles skipped: {type(e).__name__}: {e}")
    ass, overlays = build_ass(hook, subs, dur)

    with tempfile.TemporaryDirectory() as tmp:
        ass_path = Path(tmp) / "text.ass"
        ass_path.write_text(ass, encoding="utf-8")
        vf = (f"{_crop_filter(info.width, info.height, cx, path)},fps={FPS},setsar=1,"
              f"ass={ass_path.as_posix()}:fontsdir={FONTS.as_posix()},format=yuv420p")
        cmd = ["ffmpeg", "-v", "error", "-y", "-i", str(clip)]
        orig_vol = 0.0 if speech == "mute" or not info.has_audio else (1.0 if subs or not music else 0.55)
        music_vol = 0.45 if subs else 0.9
        fade_out = max(0.0, dur - 0.8)
        parts, mix = [], []
        if music:
            cmd += ["-ss", f"{music_offset:.3f}", "-i", str(music)]
            parts.append(f"[1:a]aresample=48000,volume={music_vol},afade=t=in:d=0.25,"
                         f"afade=t=out:st={fade_out:.2f}:d=0.8,atrim=0:{dur}[m]")
            mix.append("[m]")
        if orig_vol > 0:
            parts.append(f"[0:a]aresample=48000,volume={orig_vol},atrim=0:{dur}[o]")
            mix.append("[o]")
        if not mix:  # no music and no usable original sound → silence (QA will flag it)
            cmd += ["-f", "lavfi", "-t", str(dur), "-i", "anullsrc=r=48000:cl=stereo"]
            parts.append("[1:a]anull[mx]")  # anullsrc is input 1 (no music input)
        elif len(mix) == 1:
            parts.append(f"{mix[0]}anull[mx]")
        else:
            parts.append(f"{''.join(mix)}amix=inputs={len(mix)}:duration=first:normalize=0[mx]")
        parts.append("[mx]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000,alimiter=limit=0.9,"
                     "aformat=channel_layouts=stereo[a]")
        parts.insert(0, f"[0:v]{vf}[v]")
        cmd += ["-filter_complex", ";".join(parts), "-map", "[v]", "-map", "[a]", "-t", f"{dur}",
                "-c:v", "libx264", "-preset", os.environ.get("X264_PRESET", "medium"), "-crf", "20",
                "-profile:v", "high", "-level", "4.2", "-g", str(FPS * 2), "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", str(out)]
        subprocess.run(cmd, check=True, timeout=FFMPEG_TIMEOUT, capture_output=True, text=True)

    out.with_suffix(".overlays.json").write_text(json.dumps(overlays, ensure_ascii=False, indent=1))
    return {"video": str(out), "overlays": overlays, "subtitles": subs,
            "transcript": " ".join(s["text"] for s in subs), "duration": dur, "crop_center_x": round(cx, 3)}


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--hook", default="")
    ap.add_argument("--music", type=Path)
    ap.add_argument("--offset", type=float, default=0.0)
    a = ap.parse_args()
    r = render(a.clip, a.out, a.hook, a.music, a.offset)
    print(json.dumps({k: v for k, v in r.items() if k != "overlays"}, ensure_ascii=False, indent=1))
