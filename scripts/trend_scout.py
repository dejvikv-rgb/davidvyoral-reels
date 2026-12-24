#!/usr/bin/env python3
"""Weekly Trend Scout agent → data/trends.json

Builds the library of Reel formats + hook templates that generate_copy.py
draws from, for three niches:
    athlete           – general athlete / training content
    beach_volleyball  – beach volleyball specifically
    dual_career       – finance student × professional athlete

Sources (every one is optional; the script never fails on a dead source):
  1. Curated seed library (below) – always present, so trends.json is never empty.
  2. Public signals – Reddit weekly top posts in volleyball subs, Google Trends
     daily RSS (CZ), YouTube Data API (only if YOUTUBE_API_KEY is set).
  3. Claude + web search (only if ANTHROPIC_API_KEY is set) – reads the signals,
     searches what's working on Reels/TikTok right now and proposes fresh
     formats and hook templates.
  4. data/history.json – templates that scored well with the Critic or got good
     engagement are ranked higher; over-used ones are rotated down.

Usage:
    python scripts/trend_scout.py                  # full refresh
    python scripts/trend_scout.py --no-llm         # seed + public signals only
    python scripts/trend_scout.py --offline        # seed + history only (no network)

Library use (generate_copy.py):
    from trend_scout import load_trends, hooks_for, formats_for, fill_hook
    hook = hooks_for("beach_volleyball", lang="en", n=3)[0]
    text = fill_hook(hook["template"], situace="match point")
"""
from __future__ import annotations

import argparse
import json
import os
import re
import string
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from performance_log import hook_stats, load_history  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
TRENDS = ROOT / "data" / "trends.json"
NICHES = ("athlete", "beach_volleyball", "dual_career")
UA = "reels-trend-scout/1.0 (personal content pipeline)"
LLM_MODEL = "claude-opus-5-5"
EXPIRE_WEEKS = 8  # LLM-suggested items not re-confirmed for this long are dropped

# --------------------------------------------------------------------------- seed library
SEED_FORMATS = [
    {"id": "pov_rally", "niche": "beach_volleyball", "name": "POV rally",
     "structure": "POV text overlay at 0 s → best rally → freeze/slow-mo on the winning hit",
     "duration_s": [6, 10], "music_mood": "hype", "bpm_range": [120, 145]},
    {"id": "rate_the_point", "niche": "beach_volleyball", "name": "Rate this point 1–10",
     "structure": "Question overlay → full rally → end card asking for a comment score",
     "duration_s": [7, 12], "music_mood": "energetic", "bpm_range": [115, 135]},
    {"id": "slowmo_impact", "niche": "beach_volleyball", "name": "Slow-mo impact on the drop",
     "structure": "Build-up in real time → beat drop hits exactly on ball contact → slow-mo 50 %",
     "duration_s": [6, 9], "music_mood": "epic", "bpm_range": [80, 100]},
    {"id": "expectation_reality", "niche": "beach_volleyball", "name": "Expectation vs. reality",
     "structure": "Split: 'how it looks on TV' vs. sand/wind/sun chaos clip",
     "duration_s": [6, 10], "music_mood": "funny", "bpm_range": [100, 125]},
    {"id": "micro_tip", "niche": "athlete", "name": "1 tip in 10 seconds",
     "structure": "Problem hook → one drill shown twice (normal + slow) → result",
     "duration_s": [8, 12], "music_mood": "motivational", "bpm_range": [100, 120]},
    {"id": "training_beat_cuts", "niche": "athlete", "name": "Training montage on beat",
     "structure": "Hard cuts on every beat (gym → sand → recovery), last shot holds",
     "duration_s": [7, 12], "music_mood": "aggressive", "bpm_range": [130, 150]},
    {"id": "nobody_sees", "niche": "athlete", "name": "What nobody sees",
     "structure": "Early alarm / rain / empty court → grind shots → match highlight payoff",
     "duration_s": [8, 12], "music_mood": "emotional", "bpm_range": [85, 105]},
    {"id": "day_split", "niche": "dual_career", "name": "Lecture → training day split",
     "structure": "Morning lecture/notes → bag packing → training → evening study, timestamped",
     "duration_s": [9, 12], "music_mood": "chill", "bpm_range": [90, 110]},
    {"id": "finance_x_sport", "niche": "dual_career", "name": "Finance concept explained with sport",
     "structure": "Finance term as hook → rally clip as the analogy → one-line takeaway",
     "duration_s": [8, 12], "music_mood": "upbeat", "bpm_range": [100, 120]},
    {"id": "exam_vs_tournament", "niche": "dual_career", "name": "Exam week vs. tournament week",
     "structure": "Calendar overlay → fast cuts of both worlds → result (grade + match)",
     "duration_s": [7, 11], "music_mood": "energetic", "bpm_range": [115, 135]},
]

SEED_HOOKS = [
    # beach volleyball – cs
    {"id": "bv_pov_cs", "niche": "beach_volleyball", "lang": "cs", "type": "pov", "template": "POV: {situace} na písku 🏐"},
    {"id": "bv_rate_cs", "niche": "beach_volleyball", "lang": "cs", "type": "engagement", "template": "Ohodnoť tenhle bod 1–10 👇"},
    {"id": "bv_shouldnt_cs", "niche": "beach_volleyball", "lang": "cs", "type": "curiosity", "template": "Tenhle bod jsme neměli vyhrát…"},
    {"id": "bv_wait_cs", "niche": "beach_volleyball", "lang": "cs", "type": "curiosity", "template": "Počkej na konec 👀"},
    {"id": "bv_hardest_cs", "niche": "beach_volleyball", "lang": "cs", "type": "superlative", "template": "Nejtěžší míč, co jsem letos vybral"},
    {"id": "bv_out_cs", "niche": "beach_volleyball", "lang": "cs", "type": "story", "template": "Když si soupeř myslí, že je to aut…"},
    # beach volleyball – en
    {"id": "bv_wait_en", "niche": "beach_volleyball", "lang": "en", "type": "curiosity", "template": "Wait for the last touch 👀"},
    {"id": "bv_rate_en", "niche": "beach_volleyball", "lang": "en", "type": "engagement", "template": "Rate this point 1–10 👇"},
    # athlete – cs
    {"id": "ath_nobody_cs", "niche": "athlete", "lang": "cs", "type": "story", "template": "Tohle nikdo nevidí…"},
    {"id": "ath_alarm_cs", "niche": "athlete", "lang": "cs", "type": "routine", "template": "{cas} budík. Žádné výmluvy."},
    {"id": "ath_tip_cs", "niche": "athlete", "lang": "cs", "type": "value", "template": "1 cvik, který mi přidal {cislo} cm výskoku"},
    {"id": "ath_mistake_cs", "niche": "athlete", "lang": "cs", "type": "negative", "template": "Chyba, kterou dělá 90 % hráčů při {dovednost}"},
    # dual career – cs
    {"id": "dc_day_cs", "niche": "dual_career", "lang": "cs", "type": "contrast", "template": "Ráno zkouška z {predmet}, odpoledne turnaj"},
    {"id": "dc_vs_cs", "niche": "dual_career", "lang": "cs", "type": "contrast", "template": "Student financí vs. profi beachvolejbalista: můj den"},
    {"id": "dc_how_cs", "niche": "dual_career", "lang": "cs", "type": "question", "template": "Jak zvládám vysokou a vrcholový sport zároveň?"},
    {"id": "dc_compound_cs", "niche": "dual_career", "lang": "cs", "type": "value", "template": "Složené úročení funguje i v tréninku"},
    {"id": "dc_learned_cs", "niche": "dual_career", "lang": "cs", "type": "value", "template": "Co mě sport naučil o {tema}"},
    {"id": "dc_day_en", "niche": "dual_career", "lang": "en", "type": "contrast", "template": "Finance exam at 9. Tournament at 3."},
    {"id": "dc_excel_cs", "niche": "dual_career", "lang": "cs", "type": "contrast", "template": "Dopoledne Excel, odpoledne písek"},
    {"id": "dc_vse_cs", "niche": "dual_career", "lang": "cs", "type": "contrast", "template": "VŠE ráno, kurt večer. Každý den."},
    {"id": "dc_risk_cs", "niche": "dual_career", "lang": "cs", "type": "value", "template": "Řízení rizika: na burze i na síti"},
    # English troll / meme hooks – the account's main voice (REEL_LANG=en)
    {"id": "hu_pov_you_have_one_job_en", "niche": "athlete", "lang": "en", "type": "pov", "themes": ["humor_pov"], "template": "POV: you have one job"},
    {"id": "hu_pov_coach_said_water_bre_en", "niche": "athlete", "lang": "en", "type": "pov", "themes": ["humor_pov"], "template": "POV: coach said \"water break\""},
    {"id": "hu_pov_your_partner_yells_m_en", "niche": "athlete", "lang": "en", "type": "pov", "themes": ["humor_pov"], "template": "POV: your partner yells \"mine!\" and stops"},
    {"id": "hu_pov_you_skipped_the_warm_en", "niche": "athlete", "lang": "en", "type": "pov", "themes": ["humor_pov"], "template": "POV: you skipped the warm-up"},
    {"id": "hu_pov_you_said_one_last_ba_en", "niche": "athlete", "lang": "en", "type": "pov", "themes": ["humor_pov"], "template": "POV: you said \"one last ball\""},
    {"id": "hu_pov_and_your_brain_leave_en", "niche": "athlete", "lang": "en", "type": "pov", "themes": ["humor_pov"], "template": "POV: {situation} and your brain leaves"},
    {"id": "hu_me_vs_the_wind_wind_won_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Me vs. the wind. Wind won."},
    {"id": "hu_expectation_pro_athlete_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Expectation: pro athlete. Reality:"},
    {"id": "hu_sand_me_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Sand: 1. Me: 0."},
    {"id": "hu_allegedly_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Professional athlete. Allegedly."},
    {"id": "hu_my_coach_is_typing_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "My coach is typing…"},
    {"id": "hu_nobody_me_at_practice_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Nobody: … Me at practice:"},
    {"id": "hu_this_looked_better_in_my_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "This looked better in my head"},
    {"id": "hu_trust_me_i_m_a_professio_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Trust me, I'm a professional"},
    {"id": "hu_watch_me_overthink_one_b_en", "niche": "athlete", "lang": "en", "type": "funny", "themes": ["humor_pov"], "template": "Watch me overthink one ball"},
    {"id": "ac_wait_for_the_part_where_en", "niche": "athlete", "lang": "en", "type": "curiosity", "themes": ["action"], "template": "Wait for the part where I'm cool"},
    {"id": "ac_coach_use_your_head_me_en", "niche": "athlete", "lang": "en", "type": "curiosity", "themes": ["action"], "template": "Coach: \"use your head\" Me:"},
    {"id": "ac_this_is_my_serious_face_en", "niche": "athlete", "lang": "en", "type": "curiosity", "themes": ["action"], "template": "This is my serious face"},
    {"id": "ac_main_character_for_secon_en", "niche": "athlete", "lang": "en", "type": "curiosity", "themes": ["action"], "template": "Main character for 5 seconds"},
    {"id": "ac_rate_my_decision_making_en", "niche": "athlete", "lang": "en", "type": "curiosity", "themes": ["action"], "template": "Rate my decision making 1–10"},
    {"id": "ac_i_meant_to_do_that_en", "niche": "athlete", "lang": "en", "type": "curiosity", "themes": ["action"], "template": "I meant to do that"},
    {"id": "dc_finance_degree_still_buy_en", "niche": "dual_career", "lang": "en", "type": "contrast", "themes": ["dual_career"], "template": "Finance degree. Still buying more sand."},
    {"id": "dc_exam_at_sand_in_my_shoes_en", "niche": "dual_career", "lang": "en", "type": "contrast", "themes": ["dual_career"], "template": "Exam at 9. Sand in my shoes at 9."},
    {"id": "dc_me_explaining_to_a_volle_en", "niche": "dual_career", "lang": "en", "type": "contrast", "themes": ["dual_career"], "template": "Me explaining {subject} to a volleyball"},
    {"id": "dc_my_roi_on_volleyball_vib_en", "niche": "dual_career", "lang": "en", "type": "contrast", "themes": ["dual_career"], "template": "My ROI on volleyball: vibes"},
    {"id": "mi_recovery_day_my_best_dis_en", "niche": "athlete", "lang": "en", "type": "routine", "themes": ["mindset"], "template": "Recovery day. My best discipline."},
    {"id": "mi_doing_nothing_profession_en", "niche": "athlete", "lang": "en", "type": "routine", "themes": ["mindset"], "template": "Doing nothing, professionally"},
    {"id": "mi_my_body_no_my_coach_yes_en", "niche": "athlete", "lang": "en", "type": "routine", "themes": ["mindset"], "template": "My body: no. My coach: yes."},
    {"id": "mi_stretching_thinking_abou_en", "niche": "athlete", "lang": "en", "type": "routine", "themes": ["mindset"], "template": "Stretching (thinking about food)"},
    # humor / POV (themes field = explicit daily-batch theme)
    {"id": "hu_sand_cs", "niche": "beach_volleyball", "lang": "cs", "type": "funny", "themes": ["humor_pov"], "template": "Písek všude. Fakt všude."},
    {"id": "hu_lastset_cs", "niche": "athlete", "lang": "cs", "type": "funny", "themes": ["humor_pov"], "template": "Když trenér řekne „poslední série“…"},
    {"id": "hu_wind_cs", "niche": "beach_volleyball", "lang": "cs", "type": "funny", "themes": ["humor_pov"], "template": "Já vs. vítr na kurtu"},
    {"id": "hu_mine_cs", "niche": "beach_volleyball", "lang": "cs", "type": "pov", "themes": ["humor_pov"], "template": "POV: spoluhráč zavolá „moje!“ a pak…"},
    {"id": "hu_warmup_cs", "niche": "athlete", "lang": "cs", "type": "funny", "themes": ["humor_pov"], "template": "Rozcvička vs. realita"},
    {"id": "hu_waterbreak_cs", "niche": "beach_volleyball", "lang": "cs", "type": "pov", "themes": ["humor_pov"], "template": "Jak si trenér představuje pauzu na pití"},
    {"id": "hu_sun_cs", "niche": "beach_volleyball", "lang": "cs", "type": "pov", "themes": ["humor_pov"], "template": "POV: podáváš proti slunci"},
    # action
    {"id": "ac_block_cs", "niche": "beach_volleyball", "lang": "cs", "type": "superlative", "themes": ["action"], "template": "Blok, který bolel. Soupeře."},
    {"id": "ac_angle_cs", "niche": "beach_volleyball", "lang": "cs", "type": "curiosity", "themes": ["action"], "template": "Smeč z tohohle úhlu 👀"},
    {"id": "ac_squat_cs", "niche": "athlete", "lang": "cs", "type": "value", "themes": ["action"], "template": "Proto dřepuju 3× týdně"},
    {"id": "ac_sound_cs", "niche": "beach_volleyball", "lang": "cs", "type": "curiosity", "themes": ["action"], "template": "Zapni si zvuk 🔊"},
    {"id": "ac_one_cs", "niche": "beach_volleyball", "lang": "cs", "type": "superlative", "themes": ["action"], "template": "Jeden skok. Jeden bod."},
    # mindset / recovery
    {"id": "mi_recovery_cs", "niche": "athlete", "lang": "cs", "type": "value", "themes": ["mindset"], "template": "Regenerace je taky trénink"},
    {"id": "mi_loss_cs", "niche": "athlete", "lang": "cs", "type": "story", "themes": ["mindset"], "template": "Prohra, kterou jsem potřeboval"},
    {"id": "mi_clap_cs", "niche": "athlete", "lang": "cs", "type": "story", "themes": ["mindset"], "template": "V 6 ráno nikdo netleská. A to je ok."},
    {"id": "mi_head_cs", "niche": "athlete", "lang": "cs", "type": "value", "themes": ["mindset"], "template": "Hlava vyhrává víc bodů než ruce"},
    {"id": "mi_sleep_cs", "niche": "athlete", "lang": "cs", "type": "value", "themes": ["mindset"], "template": "Nejlepší doplněk stravy? Spánek."},
]

SEED_HASHTAGS = {
    "beach_volleyball": ["#beachvolleyball", "#volleyballhumor", "#volleyball", "#beachvolley", "#sandlife"],
    "athlete": ["#athlete", "#sportshumor", "#gymhumor", "#athletelife", "#relatable"],
    "dual_career": ["#dualcareer", "#studentathlete", "#student", "#finance", "#collegehumor"],
}

# --------------------------------------------------------------------------- helpers


def _get(url: str, timeout: int = 15, headers: dict | None = None) -> bytes | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": UA, **(headers or {})})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.read()
    except Exception as e:  # network is best-effort
        print(f"  ! {urllib.parse.urlparse(url).netloc}: {e}", file=sys.stderr)
        return None


def iso_week(d: date | None = None) -> str:
    y, w, _ = (d or date.today()).isocalendar()
    return f"{y}-W{w:02d}"


class _Safe(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def fill_hook(template: str, **values) -> str:
    """Fill {placeholders}; unknown ones stay visible so a human notices them."""
    return string.Formatter().vformat(template, (), _Safe(values))


def placeholders(template: str) -> list[str]:
    return [f for _, f, _, _ in string.Formatter().parse(template) if f]


# --------------------------------------------------------------------------- public signals

SUBREDDITS = {"beach_volleyball": ["beachvolleyball", "volleyball"], "dual_career": ["studentathletes"]}
STOP = set("the a an and or of to in on for with is are was my i you your this that it at from how what why "
           "do does be have has just so me we our they he she vs not no can will".split())


def reddit_signals() -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for niche, subs in SUBREDDITS.items():
        titles = []
        for sub in subs:
            raw = _get(f"https://www.reddit.com/r/{sub}/top.json?t=week&limit=25")
            if not raw:
                continue
            try:
                titles += [c["data"]["title"] for c in json.loads(raw)["data"]["children"]]
            except (KeyError, ValueError):
                pass
        if titles:
            out[niche] = titles[:40]
    return out


def google_trends_cz() -> list[str]:
    raw = _get("https://trends.google.com/trending/rss?geo=CZ")
    if not raw:
        return []
    try:
        return [i.findtext("title") for i in ET.fromstring(raw).iter("item") if i.findtext("title")][:25]
    except ET.ParseError:
        return []


def youtube_shorts_titles() -> dict[str, list[str]]:
    key = os.environ.get("YOUTUBE_API_KEY")
    if not key:
        return {}
    after = (datetime.now(timezone.utc).replace(microsecond=0).timestamp() - 7 * 86400)
    after_iso = datetime.fromtimestamp(after, timezone.utc).isoformat().replace("+00:00", "Z")
    queries = {"beach_volleyball": "beach volleyball #shorts", "dual_career": "student athlete day in my life #shorts",
               "athlete": "athlete training #shorts"}
    out = {}
    for niche, q in queries.items():
        params = urllib.parse.urlencode({"part": "snippet", "q": q, "type": "video", "order": "viewCount",
                                         "publishedAfter": after_iso, "maxResults": 20, "videoDuration": "short",
                                         "key": key})
        raw = _get(f"https://www.googleapis.com/youtube/v3/search?{params}")
        if raw:
            out[niche] = [i["snippet"]["title"] for i in json.loads(raw).get("items", [])]
    return out


def keywords(titles: list[str], n: int = 12) -> list[str]:
    words = Counter()
    for t in titles:
        for w in re.findall(r"[a-zá-žA-ZÁ-Ž']{3,}", t.lower()):
            if w not in STOP:
                words[w] += 1
    return [w for w, c in words.most_common(n) if c > 1]


# --------------------------------------------------------------------------- Claude refresh

LLM_PROMPT = """You are the trend scout for the Instagram/TikTok account of David Vyoral – a Czech \
professional beach volleyball player who also studies finance (dual career). Content is short \
vertical Reels (6–12 s highlight clips cut from match/training footage), always in English.
The account's voice is troll / meme humour: dry, self-ironic, David is the butt of the joke. No grind or motivational content.

Use web search to find which short-form video FORMATS and HOOK patterns are performing well \
right now (this week: {week}) for: athletes, beach volleyball / volleyball, and \
student-athlete / dual-career / finance-student creators. Prefer concrete, recent evidence \
(articles, creator newsletters, platform trend reports from the last ~30 days).

Raw signals collected this week (titles of top posts, trending searches):
{signals}

Formats and hooks we already have (don't repeat these, propose NEW ones or say which existing \
ids are currently hot):
{existing}

Reply with ONLY one JSON object, no prose, in a ```json fenced block, with this shape:
{{
  "summary": "2–3 sentences: what is trending this week and why",
  "hot_existing_ids": ["ids from the existing lists that fit this week's trends"],
  "formats": [{{"id": "snake_case", "niche": "athlete|beach_volleyball|dual_career", "name": "...",
               "structure": "shot-by-shot in one line", "duration_s": [min, max],
               "music_mood": "hype|energetic|epic|funny|motivational|aggressive|emotional|chill|upbeat",
               "bpm_range": [min, max], "why": "evidence / source"}}],
  "hook_templates": [{{"id": "snake_case", "niche": "...", "lang": "en",
                      "type": "pov|funny|curiosity|engagement|contrast|value|story|question|negative|routine|superlative",
                      "template": "max 8 words, may contain {{placeholders}}", "why": "..."}}],
  "hashtags": {{"athlete": [...], "beach_volleyball": [...], "dual_career": [...]}}
}}
Give 3–6 formats and 6–12 hook templates (all in English, all funny). Hooks must be readable in \
under 2 seconds."""


def claude_refresh(signals: dict, existing_formats: list, existing_hooks: list) -> dict | None:
    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        print("  · Claude refresh skipped (no ANTHROPIC_API_KEY)")
        return None
    try:
        import anthropic
    except ImportError:
        print("  ! `anthropic` package not installed – skipping Claude refresh", file=sys.stderr)
        return None

    prompt = LLM_PROMPT.format(
        week=iso_week(),
        signals=json.dumps(signals, ensure_ascii=False, indent=1)[:6000],
        existing=json.dumps({"formats": [f["id"] for f in existing_formats],
                             "hooks": [f"{h['id']}: {h['template']}" for h in existing_hooks]},
                            ensure_ascii=False),
    )
    client = anthropic.Anthropic()
    messages = [{"role": "user", "content": prompt}]
    tools = [{"type": "web_search_20260318", "name": "web_search", "max_uses": 8}]
    try:
        for _ in range(4):  # resume on pause_turn (long server-side search turns)
            with client.beta.messages.stream(
                model=LLM_MODEL,
                max_tokens=32000,
                thinking={"type": "adaptive"},
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                tools=tools,
                messages=messages,
            ) as stream:
                resp = stream.get_final_message()
            if resp.stop_reason == "pause_turn":
                messages = [messages[0], {"role": "assistant", "content": resp.content}]
                continue
            break
    except anthropic.APIStatusError as e:
        print(f"  ! Claude API error {e.status_code}: {e.message}", file=sys.stderr)
        return None
    except anthropic.APIConnectionError as e:
        print(f"  ! Claude API unreachable: {e}", file=sys.stderr)
        return None

    if resp.stop_reason == "refusal":
        print("  ! Claude declined the request – keeping last week's data", file=sys.stderr)
        return None
    text = "".join(b.text for b in resp.content if b.type == "text")
    m = re.search(r"```json\s*(\{.*\})\s*```", text, re.S) or re.search(r"(\{.*\})", text, re.S)
    if not m:
        print("  ! Claude reply contained no JSON", file=sys.stderr)
        return None
    try:
        return json.loads(m.group(1))
    except json.JSONDecodeError as e:
        print(f"  ! Claude JSON invalid: {e}", file=sys.stderr)
        return None


def _valid_format(f: dict) -> bool:
    return (isinstance(f, dict) and f.get("niche") in NICHES and re.fullmatch(r"[a-z0-9_]{3,40}", str(f.get("id", "")))
            and isinstance(f.get("structure"), str))


def _valid_hook(h: dict) -> bool:
    return (isinstance(h, dict) and h.get("niche") in NICHES and h.get("lang") in ("cs", "en")
            and re.fullmatch(r"[a-z0-9_]{3,40}", str(h.get("id", "")))
            and isinstance(h.get("template"), str) and 0 < len(h["template"].split()) <= 10)


# --------------------------------------------------------------------------- merge + rank


def _merge(old: list[dict], new: list[dict], source: str, week: str) -> list[dict]:
    by_id = {x["id"]: dict(x) for x in old}
    for item in new:
        cur = by_id.get(item["id"], {"first_seen": week})
        cur.update(item)
        cur["source"] = cur.get("source") if cur.get("source") == "seed" else source
        cur["last_seen"] = week
        by_id[item["id"]] = cur
    return list(by_id.values())


def _weeks_between(a: str, b: str) -> int:
    def to_date(w: str) -> date:
        y, n = w.split("-W")
        return date.fromisocalendar(int(y), int(n), 1)
    try:
        return abs((to_date(b) - to_date(a)).days) // 7
    except ValueError:
        return 0


def rank_hooks(hooks: list[dict], week: str, hot_ids: set[str]) -> list[dict]:
    stats = hook_stats()
    recent = Counter(e.get("hook_template_id") for e in load_history()["entries"][-6:])
    for h in hooks:
        s = stats.get(h["id"], {})
        score = 1.0
        if h.get("first_seen") == week and h.get("source") == "claude":
            score += 0.3                                   # fresh this week
        if h["id"] in hot_ids:
            score += 0.4                                   # Claude says it's hot now
        if s.get("avg_critic") is not None:
            score += (s["avg_critic"] - 7) * 0.15          # critic liked it
        if s.get("avg_engagement") is not None:
            score += min(s["avg_engagement"] / 0.05, 2) * 0.4  # 5 % engagement ≈ +0.4
        if (n := s.pop("insight_n", 0)):                   # real skip rate + sends; few Reels = small say
            score += s["insight"] * 0.8 * n / (n + 3)
        s.pop("insight", None)                             # private number, trends.json is public
        score -= 0.25 * recent.get(h["id"], 0)             # rotate: avoid repeating last posts
        h["weight"] = round(score, 3)
        h["stats"] = s or None
    return sorted(hooks, key=lambda h: -h["weight"])


def build(offline: bool, use_llm: bool) -> dict:
    week = iso_week()
    prev = json.loads(TRENDS.read_text()) if TRENDS.exists() else {}
    formats = _merge(prev.get("formats", []), SEED_FORMATS, "seed", week)
    hooks = _merge(prev.get("hook_templates", []), SEED_HOOKS, "seed", week)
    for x in formats + hooks:
        if x["id"] in {s["id"] for s in SEED_FORMATS + SEED_HOOKS}:
            x["source"] = "seed"
    hashtags = {k: list(dict.fromkeys(prev.get("hashtags", {}).get(k, []) + v)) for k, v in SEED_HASHTAGS.items()}

    sources = ["seed", "history"]
    signals: dict = {}
    if not offline:
        print("· collecting public signals …")
        if r := reddit_signals():
            signals["reddit_top_week"] = r
            sources.append("reddit")
        if g := google_trends_cz():
            signals["google_trends_cz"] = g
            sources.append("google_trends")
        if y := youtube_shorts_titles():
            signals["youtube_shorts"] = y
            sources.append("youtube")

    summary, hot = prev.get("summary"), set()
    if use_llm and not offline:
        print("· asking Claude (web search) for this week's formats/hooks …")
        res = claude_refresh(signals, formats, hooks)
        if res:
            sources.append("claude_web_search")
            summary = res.get("summary") or summary
            hot = set(res.get("hot_existing_ids") or [])
            formats = _merge(formats, [f for f in res.get("formats", []) if _valid_format(f)], "claude", week)
            hooks = _merge(hooks, [h for h in res.get("hook_templates", []) if _valid_hook(h)], "claude", week)
            for k, tags in (res.get("hashtags") or {}).items():
                if k in hashtags and isinstance(tags, list):
                    clean = [t if t.startswith("#") else f"#{t}" for t in tags if isinstance(t, str)]
                    hashtags[k] = list(dict.fromkeys(clean + hashtags[k]))[:15]

    # expire stale LLM suggestions
    keep = lambda x: x.get("source") == "seed" or _weeks_between(x.get("last_seen", week), week) <= EXPIRE_WEEKS  # noqa: E731
    formats = [f for f in formats if keep(f)]
    hooks = rank_hooks([h for h in hooks if keep(h)], week, hot)
    for f in formats:
        f["hot"] = f["id"] in hot

    trending_kw = {n: keywords(t) for n, t in signals.get("reddit_top_week", {}).items()}
    for n, t in signals.get("youtube_shorts", {}).items():
        trending_kw[n] = list(dict.fromkeys(trending_kw.get(n, []) + keywords(t)))
    weekly_focus = {}
    for n in NICHES:
        nf = sorted([f for f in formats if f["niche"] == n], key=lambda f: (not f["hot"], f.get("source") != "claude"))
        nh = [h for h in hooks if h["niche"] == n]
        weekly_focus[n] = {"formats": [f["id"] for f in nf[:2]], "hooks": [h["id"] for h in nh[:3]]}

    return {
        "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "week": week,
        "sources": sources,
        "summary": summary,
        "weekly_focus": weekly_focus,
        "trending_keywords": {**trending_kw, "google_trends_cz": signals.get("google_trends_cz", [])[:15]},
        "formats": formats,
        "hook_templates": hooks,
        "hashtags": hashtags,
    }


# --------------------------------------------------------------------------- consumer API


def load_trends(path: Path = TRENDS) -> dict:
    if not path.exists():
        return {"formats": SEED_FORMATS, "hook_templates": SEED_HOOKS, "hashtags": SEED_HASHTAGS, "weekly_focus": {}}
    return json.loads(path.read_text())


def hooks_for(niche: str, lang: str = "en", n: int = 5, trends: dict | None = None) -> list[dict]:
    t = trends or load_trends()
    hs = [h for h in t["hook_templates"] if h["niche"] == niche and h.get("lang", "cs") == lang]
    return sorted(hs, key=lambda h: -h.get("weight", 1))[:n]


def formats_for(niche: str, trends: dict | None = None) -> list[dict]:
    t = trends or load_trends()
    focus = t.get("weekly_focus", {}).get(niche, {}).get("formats", [])
    fs = [f for f in t["formats"] if f["niche"] == niche]
    return sorted(fs, key=lambda f: (f["id"] not in focus, not f.get("hot")))


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--offline", action="store_true", help="no network at all")
    ap.add_argument("--no-llm", action="store_true", help="skip the Claude web-search refresh")
    ap.add_argument("--out", type=Path, default=TRENDS)
    args = ap.parse_args(argv)
    data = build(offline=args.offline, use_llm=not args.no_llm)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")
    print(f"✓ {args.out.relative_to(ROOT) if args.out.is_relative_to(ROOT) else args.out}: "
          f"{len(data['formats'])} formats, {len(data['hook_templates'])} hooks, sources={data['sources']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
