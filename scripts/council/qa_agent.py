#!/usr/bin/env python3
"""Technical QA Agent.

Last gate before a Reel reaches Telegram. With ffprobe/ffmpeg it verifies the
final MP4 is publishable as an Instagram Reel:

  * exactly 1080×1920, no rotation flag, H.264 + yuv420p, 24–60 fps
  * duration 3–90 s
  * a working AAC audio track that is not silent (volumedetect) and not clipping
  * the whole file decodes without errors, no long black sections (blackdetect)
  * moov atom at the start (faststart → Instagram Graph API / Telegram streaming)
  * size < 50 MB (Telegram bot upload limit)
  * every overlay (hook + faster-whisper subtitles) sits inside the Reels UI
    safe zone – boxes come from the renderer's sidecar <video>.overlays.json

CLI:  python scripts/council/qa_agent.py work/batch/2026-12-20/A.mp4 [...]
"""
from __future__ import annotations

import json
import re
import struct
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from council import source_check  # noqa: E402
from media_analysis import SAFE_ZONE, box_in_safe_zone  # noqa: E402

MAX_BYTES = 50 * 1024 * 1024


def _ffprobe(path: Path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
                         capture_output=True, text=True, timeout=60)
    if out.returncode != 0:
        raise ValueError(out.stderr.strip() or "ffprobe failed")
    return json.loads(out.stdout)


def _moov_first(path: Path) -> bool:
    with open(path, "rb") as f:
        while True:
            head = f.read(8)
            if len(head) < 8:
                return False
            size, kind = struct.unpack(">I4s", head)
            if kind == b"moov":
                return True
            if kind == b"mdat":
                return False
            if size == 1:
                size = struct.unpack(">Q", f.read(8))[0]
                f.seek(size - 16, 1)
            elif size == 0:
                return False
            else:
                f.seek(size - 8, 1)


def _decode_scan(path: Path, timeout: int = 180) -> dict:
    """One full decode pass: decoder errors + loudness (volumedetect) + black frames (blackdetect)."""
    r = subprocess.run(["ffmpeg", "-loglevel", "level+info", "-nostats", "-hide_banner", "-i", str(path),
                        "-vf", "blackdetect=d=0.5:pix_th=0.08", "-af", "volumedetect", "-f", "null", "-"],
                       capture_output=True, text=True, timeout=timeout)
    log = r.stderr
    mean = re.search(r"mean_volume:\s*(-?[\d.]+) dB", log)
    peak = re.search(r"max_volume:\s*(-?[\d.]+) dB", log)
    black = sum(float(d) for d in re.findall(r"black_duration:\s*([\d.]+)", log))
    errs = [l for l in log.splitlines() if "[error]" in l or "[fatal]" in l]
    if r.returncode != 0 and not errs:
        errs = [log.strip().splitlines()[-1] if log.strip() else "ffmpeg selhal"]
    return {"errors": errs[:5], "mean_db": float(mean.group(1)) if mean else None,
            "max_db": float(peak.group(1)) if peak else None, "black_s": black}


def check(video: str | Path, overlays: list[dict] | None = None, hook: str | None = None) -> dict:
    path = Path(video)
    errors, warnings = [], []
    if not path.exists() or path.stat().st_size == 0:
        return {"passed": False, "errors": ["soubor neexistuje nebo je prázdný"], "warnings": [], "facts": {}}
    try:
        meta = _ffprobe(path)
    except (ValueError, subprocess.TimeoutExpired) as e:
        return {"passed": False, "errors": [f"ffprobe: {e}"], "warnings": [], "facts": {}}

    v = next((s for s in meta["streams"] if s.get("codec_type") == "video"), None)
    a = next((s for s in meta["streams"] if s.get("codec_type") == "audio"), None)
    dur = float(meta["format"].get("duration") or 0)
    facts = {"duration": round(dur, 2), "size_mb": round(path.stat().st_size / 1e6, 2)}
    if not v:
        errors.append("chybí video stopa")
    else:
        w, h = int(v["width"]), int(v["height"])
        rot = int(v.get("tags", {}).get("rotate", 0) or 0)
        for sd in v.get("side_data_list", []) or []:
            rot = int(sd.get("rotation", rot) or rot)
        num, _, den = (v.get("avg_frame_rate") or "0/1").partition("/")
        fps = float(num) / float(den) if float(den or 0) else 0
        facts.update(width=w, height=h, fps=round(fps, 2), vcodec=v.get("codec_name"), pix_fmt=v.get("pix_fmt"))
        if (w, h) != (1080, 1920):
            errors.append(f"rozlišení {w}×{h}, musí být 1080×1920")
        if rot:
            errors.append(f"rotace {rot}° v metadatech")
        if v.get("codec_name") != "h264":
            errors.append(f"video kodek {v.get('codec_name')}, má být h264")
        if v.get("pix_fmt") != "yuv420p":
            errors.append(f"pix_fmt {v.get('pix_fmt')}, má být yuv420p")
        if not 23.9 <= fps <= 60.1:
            errors.append(f"fps {fps:.2f} mimo 24–60")
    if not 3 <= dur <= 90:
        errors.append(f"délka {dur:.1f} s mimo 3–90 s")
    if not a:
        errors.append("chybí audio stopa")
    else:
        facts.update(acodec=a.get("codec_name"), sample_rate=int(a.get("sample_rate", 0)))
        if a.get("codec_name") != "aac":
            errors.append(f"audio kodek {a.get('codec_name')}, má být aac")
    if path.stat().st_size > MAX_BYTES:
        errors.append(f"soubor má {facts['size_mb']} MB – limit Telegram bota je 50 MB")
    if not _moov_first(path):
        errors.append("chybí faststart (moov atom není na začátku)")

    try:
        scan = _decode_scan(path)
    except subprocess.TimeoutExpired:
        scan = {"errors": ["dekódování trvalo příliš dlouho"], "mean_db": None, "max_db": None, "black_s": 0}
    facts.update(mean_db=scan["mean_db"], max_db=scan["max_db"], black_s=round(scan["black_s"], 2))
    if scan["errors"]:
        errors.append("chyba dekódování: " + scan["errors"][0][:120])
    if a and (scan["mean_db"] is None or scan["mean_db"] < -45):
        errors.append(f"audio je prakticky tiché ({scan['mean_db']} dB)")
    elif a and scan["mean_db"] < -30:
        errors.append(f"audio je příliš potichu ({scan['mean_db']} dB, cíl ≈ −14 LUFS) – loudnorm selhal")
    elif a and scan["mean_db"] < -24:
        warnings.append(f"audio je spíš potichu ({scan['mean_db']} dB)")
    if scan["max_db"] is not None and scan["max_db"] > -0.05:
        warnings.append("audio se dotýká 0 dBFS (možné ořezání)")
    if dur and scan["black_s"] / dur > 0.3:
        errors.append(f"{scan['black_s']:.1f} s černého obrazu")

    if overlays is None:
        side = path.with_suffix(".overlays.json")
        overlays = json.loads(side.read_text()) if side.exists() else None
    if overlays is None:
        warnings.append("chybí metadata overlayů – bezpečnou zónu nelze ověřit")
    else:
        for o in overlays:
            if not box_in_safe_zone(o["box"]):
                x, y, bw, bh = o["box"]
                errors.append(f"text „{o.get('text', '')[:24]}“ mimo bezpečnou zónu Reels "
                              f"(y {y:.2f}–{y + bh:.2f}, povoleno {SAFE_ZONE['top']}–{SAFE_ZONE['bottom']})")
    if hook and not errors:
        vis = source_check.hook_visible(path, hook)
        facts["hook_ocr"] = vis
        if vis is False:
            warnings.append("OCR nepřečetl hook ve videu – zkontroluj čitelnost")
    return {"passed": not errors, "errors": errors, "warnings": warnings, "facts": facts}


def main(argv: list[str] | None = None) -> int:
    files = argv if argv is not None else sys.argv[1:]
    if not files:
        print(__doc__)
        return 2
    bad = 0
    for f in files:
        r = check(f)
        bad += not r["passed"]
        print(("✅" if r["passed"] else "❌"), f, r["facts"])
        for e in r["errors"]:
            print("   ✗", e)
        for w in r["warnings"]:
            print("   !", w)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
