#!/usr/bin/env python3
"""Music & Vibe Matcher Agent.

Measures how dynamic a clip is (OpenCV frame difference + action peaks → energy
0..1) and pairs it with a royalty-free track from music/:

    music/energy/       high dynamics – smeč, blok, fitko, beat-sync
    music/chill_pov/    slower shots, mindset, regeneration, dual career
    music/meme_funny/   humour / POV

Hard vibe rules (never broken):
    energy >= 0.60  → never chill_pov   (no slow song under an action clip)
    energy <= 0.30  → never energy      (no hype track under a calm clip)
Within the allowed folders tracks are ranked by BPM fit (half/double time ok),
mood fit, theme preference and freshness (Diversity Agent).

For action themes the track is beat-synced: the music offset is chosen so the
strongest beat ("drop") lands exactly on the clip's peak moment.

Track metadata (optional, recommended – licence/source for sponsors):
    music/library.json  {"tracks": {"energy/song.mp3": {"title": "", "artist": "",
                         "bpm": 128, "mood": "hype", "license": "", "source": ""}}}
Missing BPMs are estimated with librosa and cached in work/music_cache.json.

CLI:  python scripts/council/vibe_matcher.py work/clips/x_hl1.mp4 --theme action
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import date
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from council.common import AUDIO_EXT, MUSIC_DIR, MUSIC_FOLDERS, THEMES, WORK_DIR, load_json  # noqa: E402
from media_analysis import load_audio  # noqa: E402
from critic_agent import MOOD_ENERGY, target_bpm_range  # noqa: E402

FOLDER_MOOD = {"energy": "energetic", "chill_pov": "chill", "meme_funny": "funny"}
HIGH, LOW = 0.60, 0.30
CACHE = WORK_DIR / "music_cache.json"


def allowed_folders(theme: str, energy: float) -> list[str]:
    folders = list(THEMES[theme]["music"])
    if energy >= HIGH:
        folders = [f for f in folders if f != "chill_pov"]
        if "energy" not in folders and theme != "humor_pov":
            folders.append("energy")
    if energy <= LOW:
        folders = [f for f in folders if f != "energy"]
        if not folders:
            folders = ["chill_pov"]
    return folders


def _analyse_track(path: Path) -> dict:
    import librosa

    sr = 22050
    y = load_audio(path, sr)  # via FFmpeg: librosa alone cannot open .m4a/.aac
    if y.size < sr:
        raise ValueError("no readable audio")
    dur = y.size / sr
    y = y[: 90 * sr]
    tempo, beats = librosa.beat.beat_track(y=y, sr=sr)
    onset = librosa.onset.onset_strength(y=y, sr=sr)
    bt = librosa.frames_to_time(beats, sr=sr)
    strength = onset[np.clip(beats, 0, onset.size - 1)] if beats.size else np.array([])
    return {"bpm": round(float(np.atleast_1d(tempo)[0]), 1), "duration": round(dur, 2),
            "beats": [round(float(b), 3) for b in bt], "beat_strength": [round(float(s), 3) for s in strength]}


def in_season(item: dict, today) -> bool:
    """`season`: ["12-01", "01-06"] = only use in this window (may wrap over new year)."""
    win = item.get("season")
    if not win:
        return True
    md = today.strftime("%m-%d")
    return win[0] <= md <= win[1] if win[0] <= win[1] else (md >= win[0] or md <= win[1])


class MusicLibrary:
    def __init__(self, music_dir: Path = MUSIC_DIR):
        self.dir = music_dir
        meta = load_json(music_dir / "library.json", {}).get("tracks", {})
        cache = load_json(CACHE, {})
        self.tracks: list[dict] = []
        dirty = False
        for folder in MUSIC_FOLDERS:
            for f in sorted((music_dir / folder).glob("*")):
                if f.suffix.lower() not in AUDIO_EXT:
                    continue
                rel = f"{folder}/{f.name}"
                key = f"{rel}:{f.stat().st_size}:{int(f.stat().st_mtime)}"
                if key not in cache:
                    try:
                        cache[key] = _analyse_track(f)
                        dirty = True
                    except Exception as e:  # unreadable audio → skip, QA would fail anyway
                        print(f"  ! {rel}: {e}", file=sys.stderr)
                        continue
                m = meta.get(rel, {})
                if not in_season(m, date.today()):
                    continue
                a = cache[key]
                bpm = m.get("bpm") or a["bpm"]
                mood = (m.get("mood") or (("hype" if bpm >= 135 else "energetic") if folder == "energy"
                                          else FOLDER_MOOD[folder])).lower()
                self.tracks.append({"file": str(f.relative_to(music_dir.parent)) if f.is_relative_to(music_dir.parent) else str(f),
                                    "path": str(f), "folder": folder, "track": m.get("title") or f.stem,
                                    "artist": m.get("artist"), "license": m.get("license"), "source_url": m.get("source"), "ig_only": bool(m.get("ig_only")),
                                    "bpm": float(bpm), "mood": mood, "duration": a["duration"],
                                    "beats": a["beats"], "beat_strength": a["beat_strength"]})
        if dirty:
            CACHE.parent.mkdir(parents=True, exist_ok=True)
            CACHE.write_text(json.dumps(cache))

    def counts(self) -> dict[str, int]:
        return {f: sum(t["folder"] == f for t in self.tracks) for f in MUSIC_FOLDERS}


def bpm_distance(bpm: float, lo: float, hi: float) -> float:
    eff = min((bpm, bpm * 2, bpm / 2), key=lambda b: 0 if lo <= b <= hi else min(abs(b - lo), abs(b - hi)))
    return 0.0 if lo <= eff <= hi else min(abs(eff - lo), abs(eff - hi))


def beat_sync_offset(track: dict, peak_rel: float, clip_dur: float) -> float:
    """Music start offset so the strongest beat after the intro lands on the clip's peak."""
    beats, strength = track["beats"], track["beat_strength"]
    room = track["duration"] - clip_dur - 0.5
    cands = [(s, b) for b, s in zip(beats, strength) if b - peak_rel >= 4.0 and b - peak_rel <= min(room, 60)]
    if not cands:
        return max(0.0, beats[0]) if beats else 0.0
    _, b = max(cands)
    return round(b - peak_rel, 3)


def suggest_ig_sound(theme: str, energy: float, used: set[str], today=None) -> dict | None:
    """Instagram in-app sound to add by hand when publishing (music/ig_sounds.json).

    These are licensed songs from Instagram's music library: they are never rendered
    into the MP4, only suggested in Telegram, so the licence stays with Instagram."""
    import datetime as _dt

    sounds = load_json(MUSIC_DIR / "ig_sounds.json", {}).get("sounds", [])
    today = today or _dt.date.today()
    folders = allowed_folders(theme, energy)

    cands = [s for s in sounds if s.get("folder") in folders and in_season(s, today)]
    cands.sort(key=lambda s: (s["title"] in used, folders.index(s["folder"]),
                              abs(MOOD_ENERGY.get(s.get("mood", ""), energy) - energy)))
    if not cands:
        return None
    pick = cands[0]
    used.add(pick["title"])
    return {k: pick.get(k) for k in ("title", "artist", "folder", "mood", "note")}


def match(clip: dict, theme: str, library: MusicLibrary, diversity=None, exclude: set[str] | None = None,
          bpm_range: tuple[float, float] | None = None) -> dict:
    """Pick the best track. `clip` needs energy, duration, peak, start (Highlight Picker entry)."""
    energy = float(clip.get("energy", 0.5))
    folders = allowed_folders(theme, energy)
    lo, hi = bpm_range or target_bpm_range(energy)
    exclude = exclude or set()
    ranked = []
    for t in library.tracks:
        if t["folder"] not in folders or t["file"] in exclude:
            continue
        if t["duration"] < clip.get("duration", 10) + 0.3:
            continue  # would go silent before the clip ends
        score = 1.5 * folders.index(t["folder"])
        score += bpm_distance(t["bpm"], lo, hi) / 8
        if t["mood"] in MOOD_ENERGY:
            score += 3 * abs(MOOD_ENERGY[t["mood"]] - energy) * (0.5 if theme == "humor_pov" else 1)
        if diversity is not None:
            score += diversity.track_penalty(t["file"])
        ranked.append((round(score, 3), t))
    if not ranked:
        reason = f"v music/{{{','.join(folders)}}} chybí vhodná hudba pro energii {energy:.2f}"
        if clip.get("has_audio", True):  # court / gym sound instead of a mismatched track
            return {"ok": True, "energy": round(energy, 3), "folders": folders, "target_bpm": [lo, hi],
                    "music": {"file": None, "path": None, "folder": "original", "track": "originální zvuk",
                              "artist": None, "license": None, "source_url": None, "bpm": None, "mood": "original"},
                    "offset": 0.0, "beat_sync": False, "fit_score": None,
                    "warnings": [reason + " → originální zvuk"], "alternates": []}
        return {"ok": False, "reason": reason}
    ranked.sort(key=lambda x: x[0])
    score, best = ranked[0]
    peak_rel = float(clip.get("peak", 0)) - float(clip.get("start", 0))
    sync = bool(THEMES[theme].get("beat_sync")) or energy >= HIGH
    offset = beat_sync_offset(best, peak_rel, clip.get("duration", 10)) if sync else (best["beats"][0] if best["beats"] else 0.0)
    offset = min(offset, max(0.0, best["duration"] - clip.get("duration", 10) - 0.1))
    warn = []
    if diversity is not None and diversity.track_penalty(best["file"]) >= 10:
        warn.append("knihovna je malá – track se dnes opakuje")
    return {
        "ok": True, "energy": round(energy, 3), "folders": folders, "target_bpm": [lo, hi],
        "music": {k: best[k] for k in ("file", "path", "folder", "track", "artist", "license", "source_url", "bpm", "mood", "ig_only")},
        "offset": round(max(0.0, offset), 3), "beat_sync": sync, "fit_score": score, "warnings": warn,
        "alternates": [t["file"] for _, t in ranked[1:4]],
    }


def main(argv: list[str] | None = None) -> int:
    from media_analysis import action_rate_per_min, analyse, clip_energy

    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("clip", type=Path)
    ap.add_argument("--theme", choices=list(THEMES), default="action")
    args = ap.parse_args(argv)
    info, sig = analyse(args.clip)
    rate = action_rate_per_min(sig)
    peak = float(np.argmax(0.5 * sig.onset + 0.5 * sig.motion)) / 10
    clip = {"energy": clip_energy(sig.motion_raw, rate), "duration": info.duration, "peak": peak, "start": 0}
    lib = MusicLibrary()
    print(f"energy={clip['energy']:.2f}  library={lib.counts()}")
    print(json.dumps(match(clip, args.theme, lib), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
