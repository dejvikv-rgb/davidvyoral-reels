#!/usr/bin/env python3
"""Critic / Red-Team agent.

Scores every generated variant 1–10 on three rules and only lets 7+ through:

  a) HOOK (40 %)  – is something happening on screen in the first 2 s, and is the
                    hook text short, punchy and on-trend?
  b) MUSIC (30 %) – does the track's BPM and mood fit the clip's pace/energy?
                    (half/double time counts as a match)
  c) TEXT (30 %)  – is the overlay readable in 9:16 (size, length, reading time,
                    Instagram/TikTok UI safe zones) and does it NOT cover the
                    key action (OpenCV motion heat-map)?

Input  : work/variants.json  (written by the variant/copy step, schema in README)
Output : work/critic_report.json  – every variant with score + note
         work/approved.json       – only variants with score >= threshold
         data/history.json        – approved variants are logged (performance log)
         Telegram                 – approved variants only (with --telegram)

Usage:
    python scripts/critic_agent.py                          # work/variants.json
    python scripts/critic_agent.py my_variants.json --threshold 7 --telegram
    python scripts/critic_agent.py --no-log                 # don't touch history.json
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sys
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
from media_analysis import GRID_HZ, action_rate_per_min, analyse, estimate_bpm, smooth  # noqa: E402
from performance_log import log_variants  # noqa: E402
from trend_scout import load_trends  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WEIGHTS = {"hook": 0.4, "music": 0.3, "text": 0.3}
# Mean frame difference (0–255, 160 px wide, noise-gated) that counts as "full intensity".
# Tune after a few real clips: tripod footage of a whole court sits lower than handheld close-ups.
MOTION_FULL = 6.0

# Instagram Reels / TikTok UI covers these parts of a 9:16 frame (normalised).
SAFE_TOP, SAFE_BOTTOM, SAFE_RIGHT = 0.12, 0.78, 0.86
POSITION_BOXES = {  # default overlay boxes (x, y, w, h) when the variant gives only a keyword
    "top": (0.08, 0.13, 0.76, 0.12),
    "center": (0.08, 0.44, 0.76, 0.12),
    "bottom": (0.08, 0.64, 0.76, 0.12),
}
MOOD_ENERGY = {  # 0 = calm … 1 = intense
    "chill": 0.15, "calm": 0.15, "lofi": 0.15, "emotional": 0.3, "cinematic": 0.4, "funny": 0.45,
    "upbeat": 0.55, "motivational": 0.6, "epic": 0.65, "energetic": 0.75, "hype": 0.85, "aggressive": 0.9,
}
HOOK_TRIGGERS = re.compile(
    r"(\bpov\b|\?|\d|počkej|wait|nikdo|nobody|neměli|nejtěž|nejlep|hardest|best|worst|chyba|mistake|"
    r"tohle|this|když|when|ty |you|vs\.?|👀|👇|🔥|😱|🏐)", re.I)


def clamp(x: float, lo: float = 0.0, hi: float = 10.0) -> float:
    return float(max(lo, min(hi, x)))


def resolve(p: str | None) -> Path | None:
    if not p:
        return None
    path = Path(p)
    return path if path.is_absolute() else ROOT / path


# --------------------------------------------------------------------------- a) hook


def score_hook(v: dict, sig, trends: dict) -> tuple[float, list[str], list[str]]:
    good, fix = [], []
    # visual half (0–5): is there action in the first 2 s?
    interest = smooth(0.45 * sig.onset + 0.15 * sig.rms + 0.40 * sig.motion, 0.4)
    first = interest[: 2 * GRID_HZ]
    first_max = float(first.max(initial=0))
    clip_max = float(interest.max(initial=1e-6)) or 1e-6
    peak_t = float(np.argmax(interest)) / GRID_HZ
    visual = 5 * clamp(0.55 * first_max + 0.45 * min(first_max / clip_max, 1), 0, 1)
    if first_max / clip_max >= 0.8:
        good.append("akce hned v prvních 2 s")
    elif peak_t > 2.5:
        fix.append(f"nejsilnější moment je až v {peak_t:.1f} s – ořízni začátek o ~{peak_t - 1.2:.1f} s")

    # text half (0–5)
    hook = (v.get("hook") or "").strip()
    text = 0.0
    if not hook:
        fix.append("chybí hook text")
    else:
        words = len(hook.split())
        text += 2.0 if words <= 6 else 1.2 if words <= 8 else 0.3
        if words > 8:
            fix.append(f"hook má {words} slov – zkrať na ≤ 7")
        if HOOK_TRIGGERS.search(hook):
            text += 1.5
        else:
            fix.append("hook bez spouštěče zvědavosti (POV / otázka / číslo / 'počkej…')")
        tid = v.get("hook_template_id")
        known = {h["id"]: h for h in trends.get("hook_templates", [])}
        focus = {i for f in trends.get("weekly_focus", {}).values() for i in f.get("hooks", [])}
        if tid in known:
            text += 1.0
            if tid in focus:
                text += 0.5
                good.append("hook je v týdenním trend fokusu")
        if "{" in hook:
            text = 0.5
            fix.append("hook obsahuje nevyplněný {placeholder}")
        if any((o.get("start") or 0) <= 0.3 for o in v.get("overlays") or [{"start": 0}]):
            text += 0.5
        else:
            fix.append("text naskočí pozdě – zobraz hook od 0 s")
    if hook and text >= 3.5:
        good.append(f"úderný hook „{hook}“")
    return clamp(visual + min(text, 5)), good, fix


# --------------------------------------------------------------------------- b) music


def target_bpm_range(energy: float) -> tuple[float, float]:
    if energy < 0.25:
        return 80, 105
    if energy < 0.5:
        return 100, 125
    return 120, 150


def score_music(v: dict, sig, trends: dict) -> tuple[float, list[str], list[str], dict]:
    good, fix = [], []
    music = v.get("music") or {}
    bpm = music.get("bpm")
    if not bpm and resolve(music.get("file")) and resolve(music["file"]).exists():
        bpm = estimate_bpm(resolve(music["file"]))
    mood = (music.get("mood") or "").lower()
    # absolute (not per-clip normalised) motion level + how often action peaks happen
    motion_abs = float(np.percentile(sig.motion_raw, 75)) / MOTION_FULL if sig.motion_raw.size else 0.0
    rate = action_rate_per_min(sig)
    energy = float(np.clip(0.6 * min(motion_abs, 1) + 0.4 * min(rate / 60, 1), 0, 1))

    fmt = next((f for f in trends.get("formats", []) if f["id"] == v.get("format_id")), None)
    lo, hi = fmt["bpm_range"] if fmt and fmt.get("bpm_range") else target_bpm_range(energy)
    facts = {"clip_energy": round(energy, 2), "action_rate_per_min": round(rate, 1),
             "bpm": bpm, "target_bpm": [lo, hi]}

    if not bpm:
        bpm_score = 3.0
        fix.append("neznámé BPM hudby – doplň music.bpm nebo music.file")
    else:
        center = (lo + hi) / 2
        # half/double time feels the same on a cut grid
        eff = min((bpm, bpm * 2, bpm / 2), key=lambda b: abs(b - center))
        dist = 0 if lo <= eff <= hi else min(abs(eff - lo), abs(eff - hi))
        bpm_score = clamp(6 - dist / 4, 0, 6)
        if dist == 0:
            good.append(f"{bpm:.0f} BPM sedí na tempo klipu ({lo:.0f}–{hi:.0f})")
        else:
            fix.append(f"{bpm:.0f} BPM mimo cíl {lo:.0f}–{hi:.0f} pro toto tempo klipu")

    if mood in MOOD_ENERGY:
        gap = abs(MOOD_ENERGY[mood] - energy)
        mood_score = clamp(4 - gap * 8, 0, 4)
        if gap <= 0.2:
            good.append(f"nálada „{mood}“ odpovídá energii záběru")
        elif MOOD_ENERGY[mood] > energy:
            fix.append(f"hudba „{mood}“ je energičtější než klip – zvol klidnější track nebo dynamičtější záběr")
        else:
            fix.append(f"hudba „{mood}“ je klidnější než akce v klipu – zvol energičtější track")
        if fmt and fmt.get("music_mood") and fmt["music_mood"] == mood:
            mood_score = min(4, mood_score + 0.5)
    else:
        mood_score = 2.0
        fix.append("chybí / neznámá nálada hudby (music.mood)")
    return clamp(bpm_score + mood_score), good, fix, facts


# --------------------------------------------------------------------------- c) text readability


def _box(o: dict) -> tuple[float, float, float, float]:
    b = o.get("box")
    if isinstance(b, (list, tuple)) and len(b) == 4:
        return tuple(float(x) for x in b)  # type: ignore[return-value]
    return POSITION_BOXES.get(str(o.get("position", "top")).lower(), POSITION_BOXES["top"])


def _motion_in(heat: np.ndarray, box) -> float:
    h, w = heat.shape
    x, y, bw, bh = box
    x0, x1 = int(x * w), max(int(x * w) + 1, int((x + bw) * w))
    y0, y1 = int(y * h), max(int(y * h) + 1, int((y + bh) * h))
    return float(heat[y0:y1, x0:x1].sum())


def best_position(heat: np.ndarray) -> str:
    return min(POSITION_BOXES, key=lambda k: _motion_in(heat, POSITION_BOXES[k]))


def score_text(v: dict, info, sig) -> tuple[float, list[str], list[str]]:
    good, fix = [], []
    score = 10.0
    ratio = info.width / info.height if info.height else 0
    if abs(ratio - 9 / 16) > 0.02:
        score -= 3
        fix.append(f"video není 9:16 ({info.width}×{info.height})")
    elif info.height < 1280:
        score -= 1
        fix.append(f"nízké rozlišení {info.width}×{info.height} – exportuj 1080×1920")

    overlays = v.get("overlays")
    if not overlays:
        if not v.get("hook"):
            return clamp(score - 2), good, fix + ["žádný text na videu"]
        overlays = [{"text": v["hook"], "start": 0, "end": 2.5, "position": "top"}]
        fix.append("chybí overlay metadata – předpokládám hook nahoře 0–2,5 s")

    worst_cover = 0.0
    for o in overlays:
        txt = (o.get("text") or "").strip()
        x, y, bw, bh = _box(o)
        # safe zones
        if y < SAFE_TOP or y + bh > SAFE_BOTTOM or x + bw > SAFE_RIGHT:
            score -= 2
            fix.append(f"„{txt[:24]}“ zasahuje pod UI Instagramu (drž se v pásmu {SAFE_TOP:.0%}–{SAFE_BOTTOM:.0%} výšky)")
        # size
        font_rel = (o["font_px"] / info.height) if o.get("font_px") and info.height else bh / max(1, txt.count("\n") + 1) * 0.7
        if font_rel < 0.025:
            score -= 3
            fix.append(f"písmo „{txt[:24]}“ je moc malé (min. ~{int(0.035 * (info.height or 1920))} px)")
        elif font_rel < 0.033:
            score -= 1
            fix.append("písmo by mohlo být o něco větší")
        # length per line + reading speed
        longest = max((len(line) for line in txt.split("\n")), default=0)
        if longest > 32:
            score -= 1.5
            fix.append(f"řádek má {longest} znaků – zalom na ≤ 32")
        shown = max(0.1, float(o.get("end", info.duration)) - float(o.get("start", 0)))
        wps = len(txt.split()) / shown
        if wps > 3.0:
            score -= 1.5
            fix.append(f"text je na obrazovce jen {shown:.1f} s ({wps:.1f} slov/s) – prodluž nebo zkrať")
        # occlusion of the action
        cover = _motion_in(sig.heatmap, (x, y, bw, bh))
        area = bw * bh
        worst_cover = max(worst_cover, cover)
        if cover > max(0.15, area * 1.6):
            score -= min(4, cover * 12)
            fix.append(f"text zakrývá {cover:.0%} pohybu – přesuň na pozici „{best_position(sig.heatmap)}“")
    if worst_cover <= 0.1:
        good.append("text nezakrývá hlavní akci")
    if score >= 8:
        good.append("dobře čitelné v 9:16")
    return clamp(score), good, fix


# --------------------------------------------------------------------------- run


def critique(v: dict, trends: dict, cache: dict) -> dict:
    src = resolve(v.get("video")) or resolve(v.get("clip"))
    if not src or not src.exists():
        return {**v, "critic": {"score": 1, "subscores": {}, "note": f"video nenalezeno: {v.get('video')}",
                                "approved": False}}
    if src not in cache:
        cache[src] = analyse(src)
    info, sig = cache[src]

    h, hg, hf = score_hook(v, sig, trends)
    m, mg, mf, facts = score_music(v, sig, trends)
    t, tg, tf = score_text(v, info, sig)
    total = WEIGHTS["hook"] * h + WEIGHTS["music"] * m + WEIGHTS["text"] * t
    score = int(clamp(round(total), 1, 10))

    good = hg + mg + tg
    fixes = hf + mf + tf
    if score >= 7:
        note = "Doporučuji: " + (", ".join(good[:3]) or "vyvážená varianta") + "."
        if fixes:
            note += " Drobnost: " + fixes[0] + "."
    else:
        note = "Upravit: " + "; ".join(fixes[:3]) + "."
    v = dict(v)
    v.setdefault("duration_s", round(info.duration, 2))
    v["critic"] = {
        "score": score,
        "subscores": {"hook": round(h, 1), "music": round(m, 1), "text": round(t, 1)},
        "note": note,
        "strengths": good,
        "fixes": fixes,
        "facts": facts,
    }
    return v


# --------------------------------------------------------------------------- telegram


def _tg(method: str, fields: dict, file: tuple[str, Path] | None = None) -> None:
    token = os.environ["TELEGRAM_BOT_TOKEN"]
    url = f"https://api.telegram.org/bot{token}/{method}"
    boundary = uuid.uuid4().hex
    body = bytearray()
    for k, val in fields.items():
        body += f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{val}\r\n".encode()
    if file:
        name, path = file
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{path.name}\"\r\n"
                 f"Content-Type: {ctype}\r\n\r\n").encode() + path.read_bytes() + b"\r\n"
    body += f"--{boundary}--\r\n".encode()
    req = urllib.request.Request(url, data=bytes(body), headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
    with urllib.request.urlopen(req, timeout=120) as r:
        r.read()


def send_telegram(approved: list[dict]) -> None:
    if not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print("! TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set – skipping Telegram", file=sys.stderr)
        return
    chat = os.environ["TELEGRAM_CHAT_ID"]
    for v in approved:
        c = v["critic"]
        music = v.get("music") or {}
        msg = (f"✅ Varianta {v.get('id')} – skóre {c['score']}/10 "
               f"(hook {c['subscores']['hook']}, hudba {c['subscores']['music']}, text {c['subscores']['text']})\n"
               f"🎣 {v.get('hook', '')}\n🎵 {music.get('track', '?')} · {music.get('bpm', '?')} BPM · {music.get('mood', '?')}\n"
               f"💬 {c['note']}\n\n{v.get('caption', '')}\n{' '.join(v.get('hashtags') or [])}")[:1024]
        video = resolve(v.get("video"))
        try:
            if video and video.exists() and video.stat().st_size < 50 * 1024 * 1024:
                _tg("sendVideo", {"chat_id": chat, "caption": msg, "supports_streaming": "true"}, ("video", video))
            else:
                _tg("sendMessage", {"chat_id": chat, "text": msg})
            print(f"  → Telegram: {v.get('id')}")
        except Exception as e:
            print(f"  ! Telegram failed for {v.get('id')}: {e}", file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("variants", nargs="?", type=Path, default=ROOT / "work" / "variants.json")
    ap.add_argument("--threshold", type=int, default=7)
    ap.add_argument("--out-dir", type=Path, default=None, help="default: next to the variants file")
    ap.add_argument("--telegram", action="store_true", help="send approved variants to Telegram")
    ap.add_argument("--no-log", action="store_true", help="don't append approved variants to data/history.json")
    args = ap.parse_args(argv)

    data = json.loads(args.variants.read_text())
    variants = data["variants"] if isinstance(data, dict) else data
    run_id = (data.get("run_id") if isinstance(data, dict) else None) or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    trends = load_trends()
    cache: dict = {}

    reviewed = []
    for v in variants:
        r = critique(v, trends, cache)
        c = r["critic"]
        c["approved"] = c["score"] >= args.threshold
        mark = "✅" if c["approved"] else "❌"
        print(f"{mark} {r.get('id')}: {c['score']}/10 {c.get('subscores', {})}\n   {c['note']}")
        reviewed.append(r)

    approved = sorted((r for r in reviewed if r["critic"]["approved"]), key=lambda r: -r["critic"]["score"])
    out = args.out_dir or args.variants.parent
    out.mkdir(parents=True, exist_ok=True)
    (out / "critic_report.json").write_text(json.dumps({"run_id": run_id, "threshold": args.threshold,
                                                       "variants": reviewed}, indent=2, ensure_ascii=False))
    (out / "approved.json").write_text(json.dumps({"run_id": run_id, "variants": approved}, indent=2, ensure_ascii=False))
    print(f"\n{len(approved)}/{len(reviewed)} variant(s) scored ≥ {args.threshold} → {out / 'approved.json'}")

    if approved and not args.no_log:
        log_variants(approved, run_id=run_id)
        print("✓ logged to data/history.json")
    if approved and args.telegram:
        send_telegram(approved)
    return 0 if approved else 2


if __name__ == "__main__":
    sys.exit(main())
