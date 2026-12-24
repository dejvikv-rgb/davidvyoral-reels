#!/usr/bin/env python3
"""Copywriter: hook (from trends.json) → Instagram caption + hashtags.

With ANTHROPIC_API_KEY, Claude writes the caption in David's voice (English,
troll / self-ironic humour, ends with a question, no grind talk). Without it a
template caption per theme is used, so the batch never depends on the API.

Library:
    from generate_copy import pick_hook, write_copy
CLI:
    python scripts/generate_copy.py action "POV: you have one job"
"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from council.common import PLACEHOLDERS, THEMES, TONE, ask_json, theme_hooks  # noqa: E402
from reel_text import EMOJI  # noqa: E402
from trend_scout import fill_hook, load_trends, placeholders  # noqa: E402

THEME_TAGS = {
    "humor_pov": ["#beachvolleyball", "#volleyballhumor", "#pov", "#sportshumor", "#relatable"],
    "action": ["#beachvolleyball", "#volleyballhumor", "#volleyball", "#sportshumor", "#athletelife"],
    "dual_career": ["#studentathlete", "#studentlife", "#beachvolleyball", "#collegehumor", "#sportshumor"],
    "mindset": ["#beachvolleyball", "#recovery", "#sportshumor", "#relatable", "#athletelife"],
}
CAPTIONS = {
    "humor_pov": [
        "The plan was great until the ball showed up. 😅\nWhat ruins your plan first?",
        "Practice footage nobody asked for. You're welcome. 🏐\nWho does this remind you of?",
        "Professional athlete. Allegedly. 🫠\nHow would you have saved this?",
        "50 % technique, 50 % sand in places I can't mention. 🏖️\nWhere do you still find sand?",
        "My coach has seen this. We don't talk about it. 🤐\nTag someone who would do the same.",
        "Zero thoughts, full commitment. 🧠💨\nRate the decision making 1–10?",
    ],
    "action": [
        "Looked way cooler in my head. 🏐\nRate it 1–10, but be nice?",
        "Physics had other plans. 🫡\nHit or block: which one hurts more?",
        "Yes, I practiced this. No, it doesn't show. 😅\nWould you have dug this?",
    ],
    "dual_career": [
        "Studying finance so I can calculate exactly how broke volleyball makes me. 📉\nWhat did you study instead of sleeping?",
        "My spreadsheet says I have time for this. My spreadsheet is lying. 🫠\nHow is your schedule doing?",
    ],
    "mindset": [
        "Recovery day. I'm extremely good at this part. 🛌\nWhat's your most professional way of doing nothing?",
        "Doing nothing, but in sportswear. 🫡\nDoes this count as cardio?",
    ],
}


def pick_hook(theme: str, diversity, rng: random.Random, trends: dict | None = None,
              exclude_ids: set[str] | None = None) -> dict | None:
    """Best-ranked trend hook for a theme that the Diversity Agent allows today."""
    trends = trends or load_trends()
    exclude_ids = exclude_ids or set()
    cands = [h for h in theme_hooks(theme, trends) if h["id"] not in exclude_ids]
    # keep trend ranking but shuffle within near-equal weights → variety day to day
    cands.sort(key=lambda h: -(h.get("weight", 1.0) + rng.uniform(0, 0.25)))
    for h in cands:
        values = {p: rng.choice(PLACEHOLDERS.get(p, [p])) for p in placeholders(h["template"])}
        text = fill_hook(h["template"], **values)
        ok, _ = diversity.hook_ok(h["id"], text) if diversity else (True, "")
        if ok:
            return {"hook": text, "hook_template_id": h["id"], "hook_type": h.get("type")}
    return None


COPY_SCHEMA = {
    "type": "object",
    "properties": {
        "caption": {"type": "string"},
        "hashtags": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["caption", "hashtags"],
    "additionalProperties": False,
}


def _clean_tags(tags: list[str]) -> list[str]:
    out = []
    for t in tags:
        t = "#" + re.sub(r"[^\wÁ-ž]", "", t.lstrip("#")).lower()
        if len(t) > 2 and t not in out:
            out.append(t)
    return out[:6]


def no_emoji(text: str) -> str:
    """David wants no emoji, neither on screen nor in captions."""
    return re.sub(r"[ \t]{2,}", " ", EMOJI.sub("", text)).strip()


def write_copy(theme: str, hook: str, clip: dict, rng: random.Random, trends: dict | None = None,
               use_llm: bool = True, avoid: list[str] | None = None) -> dict:
    trends = trends or load_trends()
    niches = THEMES[theme]["niches"]
    trend_tags = [t for n in niches for t in trends.get("hashtags", {}).get(n, [])]
    if use_llm:
        prompt = (
            "Write an Instagram Reel caption for David Vyoral, a professional beach volleyball player from Czechia "
            "who also studies finance. Audience: volleyball and sports-meme fans, plus possible 2027 sponsors reading along.\n"
            f"Tone: {TONE}\nTheme: {theme}\nHook on the video: {hook}\n"
            f"Video: {clip.get('duration', 8):.0f} s, clip energy {clip.get('energy', 0.5):.2f} (0 calm – 1 action)\n"
            f"Trends this week: {trends.get('summary') or '-'}\n"
            f"Don't reuse wording from today's other captions: {avoid or []}\n\n"
            "Rules: casual native English, first person, one good joke instead of three weak ones; joke about David, never "
            "about opponents, referees or anyone's body; no swearing, betting, alcohol or politics; 60–220 characters; "
            "no emoji; end with a short question for the comments; don't repeat the hook. "
            f"Hashtags: 4–6 in English, from {THEME_TAGS[theme] + trend_tags[:12]} or similar."
        )
        res = ask_json(prompt, COPY_SCHEMA, effort="low", max_tokens=3000)
        if res and 30 <= len(res.get("caption", "")) <= 900:
            return {"caption": no_emoji(res["caption"]), "hashtags": _clean_tags(res["hashtags"]), "copy_source": "claude"}
    caption = rng.choice([c for c in CAPTIONS[theme] if c not in (avoid or [])] or CAPTIONS[theme])
    pool = list(dict.fromkeys(THEME_TAGS[theme][:3] + rng.sample(trend_tags, min(3, len(trend_tags)))))
    return {"caption": no_emoji(caption), "hashtags": _clean_tags(pool), "copy_source": "template"}


if __name__ == "__main__":
    theme = sys.argv[1] if len(sys.argv) > 1 else "action"
    hook = sys.argv[2] if len(sys.argv) > 2 else "POV: you have one job"
    print(write_copy(theme, hook, {"duration": 8, "energy": 0.7}, random.Random()))
