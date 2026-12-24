#!/usr/bin/env python3
"""Diversity / Anti-Duplicate Agent.

Runs BEFORE rendering. Guarantees that one day's batch never repeats
  * the same clip   – no overlapping window of the same source video, today or
                      in the last CLIP_LOOKBACK_DAYS days of data/history.json
  * the same hook   – template id and normalised text unique today, and not
                      used in the last HOOK_LOOKBACK_DAYS days
  * the same track  – a music file is used at most once per day (when the library
                      is too small this degrades to "least used" + a warning),
                      tracks from the last TRACK_LOOKBACK_DAYS days are de-prioritised
  * the same format – one format per theme per day

The daily batch uses it as a stateful object (reserve/release); the CLI audits a
finished plan:  python scripts/council/diversity_agent.py work/batch/<date>/plan.json
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from council.common import ROOT  # noqa: E402
from performance_log import load_history  # noqa: E402

CLIP_LOOKBACK_DAYS = 30
HOOK_LOOKBACK_DAYS = 5
TRACK_LOOKBACK_DAYS = 3
MAX_OVERLAP = 0.3  # share of the shorter window that may overlap


def norm_text(s: str | None) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9 ]+", "", re.sub(r"\s+", " ", s)).strip()


def norm_src(p: str | None) -> str:
    return Path(p).name.lower() if p else ""


def overlap(a: tuple[float, float], b: tuple[float, float]) -> float:
    inter = max(0.0, min(a[1], b[1]) - max(a[0], b[0]))
    shorter = max(1e-6, min(a[1] - a[0], b[1] - b[0]))
    return inter / shorter


class DiversityAgent:
    def __init__(self, today: date | None = None, history: dict | None = None):
        self.today = today or date.today()
        entries = (history or load_history())["entries"]

        def recent(days: int):
            cut = (self.today - timedelta(days=days)).isoformat()
            return [e for e in entries if (e.get("date") or "") >= cut]

        self.past_windows = [(norm_src(e.get("source")), (e["source_start"], e["source_end"]))
                             for e in recent(CLIP_LOOKBACK_DAYS)
                             if e.get("source") and e.get("source_start") is not None]
        self.past_windows += [(norm_src(s), (a, b)) for e in recent(CLIP_LOOKBACK_DAYS)
                              for s, a, b in e.get("extra_sources") or []]
        hook_e = recent(HOOK_LOOKBACK_DAYS)
        self.past_hook_ids = {e.get("hook_template_id") for e in hook_e} - {None}
        self.past_hook_texts = {norm_text(e.get("hook")) for e in hook_e} - {""}
        self.past_tracks = Counter(norm_src(e.get("track_file")) for e in recent(TRACK_LOOKBACK_DAYS) if e.get("track_file"))

        self.clips: dict[str, tuple[str, tuple[float, float]]] = {}
        self.hook_ids: dict[str, str] = {}
        self.hook_texts: dict[str, str] = {}
        self.tracks: Counter = Counter()
        self.track_owner: dict[str, list[str]] = {}
        self.formats: dict[str, str] = {}

    # ----------------------------------------------------------------- checks
    def clip_ok(self, source: str, start: float, end: float) -> tuple[bool, str]:
        key = norm_src(source)
        for k, (s, w) in self.clips.items():
            if s == key and overlap(w, (start, end)) > MAX_OVERLAP:
                return False, f"stejný záběr už má varianta {k}"
        for s, w in self.past_windows:
            if s == key and overlap(w, (start, end)) > MAX_OVERLAP:
                return False, f"záběr použit v posledních {CLIP_LOOKBACK_DAYS} dnech"
        return True, ""

    def hook_ok(self, hook_id: str | None, text: str) -> tuple[bool, str]:
        t = norm_text(text)
        if hook_id and hook_id in self.hook_ids.values():
            return False, "hook šablona už je v dnešním batchi"
        if t in self.hook_texts.values():
            return False, "stejný hook text už je v dnešním batchi"
        if hook_id and hook_id in self.past_hook_ids:
            return False, f"hook šablona použita v posledních {HOOK_LOOKBACK_DAYS} dnech"
        if t in self.past_hook_texts:
            return False, f"hook text použit v posledních {HOOK_LOOKBACK_DAYS} dnech"
        return True, ""

    def track_penalty(self, track_file: str) -> float:
        """0 fresh · 1 used in the last days · 10 per use already today."""
        k = norm_src(track_file)
        return 10.0 * self.tracks[k] + (1.0 if self.past_tracks.get(k) else 0.0)

    def format_ok(self, theme: str, format_id: str | None) -> bool:
        return not format_id or f"{theme}:{format_id}" not in self.formats.values()

    # ----------------------------------------------------------------- state
    def reserve(self, slot_id: str, *, source=None, start=None, end=None, hook_id=None, hook=None,
                track=None, theme=None, format_id=None) -> None:
        if source is not None:
            self.clips[slot_id] = (norm_src(source), (start, end))
        if hook is not None:
            self.hook_texts[slot_id] = norm_text(hook)
            if hook_id:
                self.hook_ids[slot_id] = hook_id
        if track is not None:
            self.release_track(slot_id)
            k = norm_src(track)
            self.tracks[k] += 1
            self.track_owner.setdefault(k, []).append(slot_id)
        if theme and format_id:
            self.formats[slot_id] = f"{theme}:{format_id}"

    def release_hook(self, slot_id: str) -> None:
        self.hook_ids.pop(slot_id, None)
        self.hook_texts.pop(slot_id, None)

    def release_track(self, slot_id: str) -> None:
        for k, owners in self.track_owner.items():
            if slot_id in owners:
                owners.remove(slot_id)
                self.tracks[k] -= 1

    def release(self, slot_id: str) -> None:
        self.clips.pop(slot_id, None)
        self.release_hook(slot_id)
        self.release_track(slot_id)
        self.formats.pop(slot_id, None)


def audit(variants: list[dict]) -> list[str]:
    """Stateless final check over a list of planned/rendered variants."""
    problems = []
    seen_clip, seen_hook, seen_track, seen_fmt = [], {}, {}, {}
    for v in variants:
        vid = v.get("id")
        src, s, e = norm_src(v.get("source")), v.get("source_start"), v.get("source_end")
        for other, (os_, w) in seen_clip:
            if src and os_ == src and s is not None and overlap(w, (s, e)) > MAX_OVERLAP:
                problems.append(f"{vid}: stejný klip jako {other}")
        seen_clip.append((vid, (src, (s, e))))
        h = v.get("hook_template_id") or norm_text(v.get("hook"))
        if h in seen_hook:
            problems.append(f"{vid}: stejný hook jako {seen_hook[h]}")
        seen_hook[h] = vid
        t = norm_src((v.get("music") or {}).get("file"))
        if t and t in seen_track:
            problems.append(f"{vid}: stejný track jako {seen_track[t]} (varování)")
        seen_track[t] = vid
        f = f"{v.get('theme')}:{v.get('format_id')}"
        if v.get("format_id") and f in seen_fmt:
            problems.append(f"{vid}: stejný formát jako {seen_fmt[f]}")
        seen_fmt[f] = vid
    return problems


def main(argv: list[str] | None = None) -> int:
    path = Path((argv or sys.argv[1:] or [str(ROOT / "work" / "variants.json")])[0])
    data = json.loads(path.read_text())
    problems = audit(data["variants"] if isinstance(data, dict) else data)
    print("\n".join(problems) or "✓ žádné duplicity")
    return 1 if any("varování" not in p for p in problems) else 0


if __name__ == "__main__":
    sys.exit(main())
