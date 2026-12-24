"""Shared config for the daily Agentic Council: themes, paths, Claude helper."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[1]
ROOT = SCRIPTS.parent
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

INPUT_DIR = Path(os.environ.get("INPUT_DIR", ROOT / "input"))
MUSIC_DIR = Path(os.environ.get("MUSIC_DIR", ROOT / "music"))
WORK_DIR = ROOT / "work"
VIDEO_EXT = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm"}
AUDIO_EXT = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac"}
MUSIC_FOLDERS = ("energy", "chill_pov", "meme_funny")
PASS_SCORE = 7

# --------------------------------------------------------------------------- daily themes
# quota       – how many Reels of this theme per day (sum = 10)
# energy      – acceptable clip energy range (0 calm … 1 intense), from the Highlight Picker
# ideal       – preferred energy, clips closer to it are assigned first
# tags        – input/<tag>/ sub-folders that fit this theme (optional, bonus)
# music       – music folders the Vibe Matcher may use, in order of preference
# hook_types  – trends.json hook types that fit when a hook has no explicit `themes`
# niches      – trends.json niches to draw hooks / hashtags from
THEMES: dict[str, dict] = {
    "humor_pov": {
        "label": "Humor / POV", "quota": 6, "energy": (0.15, 0.9), "ideal": 0.5,
        "tags": ["funny", "training", "pov", "sand"], "music": ["meme_funny", "chill_pov", "energy"],
        "hook_types": ["pov", "funny"], "niches": ["beach_volleyball", "athlete"],
        "formats": ["expectation_reality", "pov_rally", "rate_the_point"],
    },
    "action": {
        "label": "Akce s vtipem", "quota": 2, "energy": (0.45, 1.0), "ideal": 1.0,
        "tags": ["match", "gym", "training", "action"], "music": ["energy"],
        "hook_types": ["superlative", "curiosity", "engagement"], "niches": ["beach_volleyball", "athlete"],
        "formats": ["slowmo_impact", "training_beat_cuts", "pov_rally"], "beat_sync": True,
    },
    "dual_career": {
        "label": "Škola × sport (vtipně)", "quota": 1, "energy": (0.0, 0.85), "ideal": 0.4,
        "tags": ["campus", "school", "vse", "study", "dual_career"], "music": ["chill_pov", "meme_funny", "energy"],
        "hook_types": ["contrast", "value", "question"], "niches": ["dual_career"],
        "formats": ["day_split", "finance_x_sport", "exam_vs_tournament"],
    },
    "mindset": {
        "label": "Regenerace (vtipně)", "quota": 1, "energy": (0.0, 0.7), "ideal": 0.25,
        "tags": ["recovery", "mindset", "sunset", "training"], "music": ["chill_pov", "energy"],
        "hook_types": ["story", "routine", "value"], "niches": ["athlete"],
        "formats": ["nobody_sees", "micro_tip"],
    },
}

# language of hooks, captions and subtitles ("en" or "cs"); the account posts in English
REEL_LANG = os.environ.get("REEL_LANG", "en")
TONE = ("Troll / meme humour: dry, self-ironic, internet-native, David is always the butt of the joke. "
        "No grind, no motivational talk, no hype.")

# values for {placeholders} in hook templates
PLACEHOLDERS = {
    "situation": ["match point", "a tiebreak", "20:20 in the set"],
    "subject": ["accounting", "macroeconomics", "corporate finance", "statistics"],
    "situace": ["match point", "tiebreak", "první trénink po zimě", "turnaj v 35 °C", "set za stavu 20:20"],
    "predmet": ["účetnictví", "makroekonomie", "korporátních financí", "statistiky", "investic"],
    "skola": ["VŠE", "zkouškové"],
    "cas": ["5:30", "6:00", "6:15"],
    "cislo": ["5", "7", "10"],
    "dovednost": ["smeči", "příjmu", "bloku", "podání"],
    "tema": ["investování", "riziku", "disciplíně", "trpělivosti"],
    "misto": ["písku", "kurtu"],
}


def theme_hooks(theme: str, trends: dict, lang: str | None = None) -> list[dict]:
    """Hook templates from trends.json that fit a daily theme, best-ranked first."""
    cfg = THEMES[theme]
    lang = lang or REEL_LANG
    out = []
    for h in trends.get("hook_templates", []):
        if h.get("lang", "cs") != lang:
            continue
        explicit = h.get("themes")
        if explicit:
            ok = theme in explicit
        else:
            ok = h.get("niche") in cfg["niches"] and h.get("type") in cfg["hook_types"]
        if ok:
            out.append(h)
    return sorted(out, key=lambda h: -h.get("weight", 1.0))


def load_json(path: Path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


# --------------------------------------------------------------------------- Claude helper

LLM_MODEL = "claude-opus-5-5"


def llm_enabled() -> bool:
    if os.environ.get("COUNCIL_NO_LLM") == "1":
        return False
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


def ask_json(prompt: str, schema: dict, system: str | None = None, effort: str = "low",
             max_tokens: int = 8000) -> dict | None:
    """One Claude call with a JSON-schema constrained answer. Returns None on any failure
    (the council then falls back to its rule-based checks, so a dead API never blocks the batch)."""
    if not llm_enabled():
        return None
    try:
        import anthropic
    except ImportError:
        return None
    client = anthropic.Anthropic(max_retries=3, timeout=120)
    kwargs = dict(
        model=LLM_MODEL,
        max_tokens=max_tokens,
        messages=[{"role": "user", "content": prompt}],
        output_config={"effort": effort, "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )
    if system:
        kwargs["system"] = system
    try:
        resp = client.beta.messages.create(**kwargs)
    except anthropic.APIStatusError as e:
        print(f"  ! Claude API {e.status_code}: {e.message}", file=sys.stderr)
        return None
    except anthropic.APIConnectionError as e:
        print(f"  ! Claude unreachable: {e}", file=sys.stderr)
        return None
    if resp.stop_reason in ("refusal", "max_tokens"):
        print(f"  ! Claude stop_reason={resp.stop_reason}", file=sys.stderr)
        return None
    text = next((b.text for b in resp.content if b.type == "text"), None)
    try:
        return json.loads(text) if text else None
    except json.JSONDecodeError:
        return None
