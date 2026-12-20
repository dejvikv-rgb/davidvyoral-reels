#!/usr/bin/env python3
"""Copywriter: hook (from trends.json) → Instagram caption + hashtags.

With ANTHROPIC_API_KEY, Claude writes the caption in David's voice (natural Czech,
witty but professional, ends with a question, no clichés). Without it a
template caption per theme is used, so the batch never depends on the API.

Library:
    from generate_copy import pick_hook, write_copy
CLI:
    python scripts/generate_copy.py action "Smeč z tohohle úhlu"
"""
from __future__ import annotations

import random
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from council.common import PLACEHOLDERS, THEMES, ask_json, theme_hooks  # noqa: E402
from trend_scout import fill_hook, load_trends, placeholders  # noqa: E402

THEME_TAGS = {
    "humor_pov": ["#beachvolejbal", "#beachvolleyball", "#pov", "#volleyballlife", "#sandlife"],
    "action": ["#beachvolleyball", "#beachvolejbal", "#volleyballspike", "#athletetraining", "#jumptraining"],
    "dual_career": ["#dualcareer", "#studentathlete", "#vse", "#beachvolejbal", "#studentlife"],
    "mindset": ["#beachvolejbal", "#athletemindset", "#recovery", "#sportpsychology", "#vrcholovysport"],
}
CAPTIONS = {
    "humor_pov": [
        "Písek, vítr a jeden plán, který vydržel přesně do prvního míče. Kdo z vás to zná? 😅",
        "Tohle se na trénincích neplánuje, to se prostě stane. Jak by to dopadlo u vás?",
        "Beach volejbal je 50 % techniky a 50 % boje s živly. Který živel je nejhorší?",
    ],
    "action": [
        "Jeden skok, jedna šance. Tohle jsou momenty, kvůli kterým trénujeme celou zimu. Smeč, nebo blok – co je lepší pocit?",
        "Výskok se nedělá na kurtu, ale v posilovně. Tady je výsledek. Chcete vidět i trénink, který za tím stojí?",
        "Rychlost, timing a trochu odvahy. Ohodnoťte tenhle míč 1–10 👇",
    ],
    "dual_career": [
        "Ráno přednáška na VŠE, odpoledne trénink na písku. Rozvrh je náročný, ale obojí mě učí to samé: plánovat a vydržet. Jak to zvládáte vy?",
        "Finance a beach volejbal mají víc společného, než se zdá: řízení rizika, trpělivost a dobré rozhodnutí pod tlakem. Chcete víc takových paralel?",
    ],
    "mindset": [
        "Výsledky se dělají i ve dnech, kdy se nic neděje. Regenerace, spánek, hlava. Co je pro vás nejtěžší dodržet?",
        "Ne každý trénink je vítězství. Ale každý se počítá. Co vás drží v rytmu, když se nedaří?",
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


def write_copy(theme: str, hook: str, clip: dict, rng: random.Random, trends: dict | None = None,
               use_llm: bool = True, avoid: list[str] | None = None) -> dict:
    trends = trends or load_trends()
    niches = THEMES[theme]["niches"]
    trend_tags = [t for n in niches for t in trends.get("hashtags", {}).get(n, [])]
    if use_llm:
        prompt = (
            "Napiš popisek k Instagram Reelu pro Davida Vyorala – profesionálního beachvolejbalistu, "
            "který studuje finance na VŠE. Publikum: fanoušci i potenciální B2B sponzoři pro sezónu 2027.\n"
            f"Téma: {THEMES[theme]['label']}\nHook na videu: {hook}\n"
            f"Video: {clip.get('duration', 8):.0f} s, energie záběru {clip.get('energy', 0.5):.2f} (0 klid – 1 akce)\n"
            f"Trendy týdne: {trends.get('summary') or '-'}\n"
            f"Nepoužívej tyto formulace z dnešních jiných popisků: {avoid or []}\n\n"
            "Pravidla: přirozená mluvená čeština, 1. osoba, vtipně nebo s nadhledem, ale profesionálně; "
            "žádná motivační klišé (nikdy se nevzdávej, no pain no gain…), žádné sázky/alkohol/politika, "
            "respekt k soupeřům; 120–300 znaků; max 2 emoji; konec otázkou pro komentáře; neopakuj doslova hook. "
            f"Hashtagy: 4–6, mix CZ a EN, vyber z {trend_tags[:12] + THEME_TAGS[theme]} nebo podobné."
        )
        res = ask_json(prompt, COPY_SCHEMA, effort="low", max_tokens=3000)
        if res and 60 <= len(res.get("caption", "")) <= 900:
            return {"caption": res["caption"].strip(), "hashtags": _clean_tags(res["hashtags"]), "copy_source": "claude"}
    caption = rng.choice([c for c in CAPTIONS[theme] if c not in (avoid or [])] or CAPTIONS[theme])
    pool = list(dict.fromkeys(THEME_TAGS[theme][:3] + rng.sample(trend_tags, min(3, len(trend_tags)))))
    return {"caption": caption, "hashtags": _clean_tags(pool), "copy_source": "template"}


if __name__ == "__main__":
    theme = sys.argv[1] if len(sys.argv) > 1 else "action"
    hook = sys.argv[2] if len(sys.argv) > 2 else "Smeč z tohohle úhlu"
    print(write_copy(theme, hook, {"duration": 8, "energy": 0.7}, random.Random()))
