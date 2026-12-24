#!/usr/bin/env python3
"""Sponsor & Tone Agent (brand safety).

Checks every piece of text that ends up in front of fans and potential B2B
sponsors for season 2027 – hook, burned-in subtitles (faster-whisper transcript),
caption and hashtags:

  hard fails   vulgarity · disrespect to opponents/referees · gambling / alcohol /
               politics / drugs · unfilled {placeholder} · > 10 hashtags
  penalties    motivational clichés · ALL CAPS · !!!, emoji spam · "link in bio"
               spam · too long / too short caption · missing question/CTA

Rule score 0–10. If ANTHROPIC_API_KEY is set, Claude additionally judges
"natural, cliché-free, witty but professional, sponsor-safe" and suggests a
better hook – the final score is the lower of the two, and Claude's
sponsor_safe=false is a hard fail.

CLI:  python scripts/council/brand_safety_agent.py "hook" "caption #tag"
"""
from __future__ import annotations

import re
import sys
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from council.common import PASS_SCORE, ask_json  # noqa: E402


def _fold(s: str) -> str:
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower()


# word stems, matched on diacritics-free lowercase text
VULGAR = ["kurv", "pica", "picu", "pici", "kokot", "debil", "hovn", "prdel", "srack", "zmrd", "curak", "mrdk",
          "jebat", "jebe", "fuck", "shit", "bitch", "asshole", "wtf"]
DISRESPECT = ["lopat", "ubozak", "loser", "noob", "sudi je", "rozhodci je", "zlodej",
              "smejd", "budizknicemu", "idiot", "stupid", "pathetic"]
SENSITIVE = ["sazk", "sazen", "kasino", "casino", "betting", "tipsport", "fortuna", "chance.cz", "alkohol", "chlast",
             "opil", "panak", "politik", "volby", "drog", "trava", "gambl", "alcohol", "drunk", "beer", "vodka", "politic", "drugs", "doping", "energetak zdarma"]
CLICHES = ["no pain no gain", "never give up", "nikdy to nevzdavej", "nikdy se nevzdavej", "hard work pays off",
           "tvrda prace se vyplaci", "dream big", "sni ve velkem", "limity jsou jen v hlave", "beast mode",
           "grind never stops", "hustle", "jdi si za svym snem", "bez bolesti", "uspech neni nahoda",
           "kazdy den je novy zacatek", "motivation monday", "#motivation", "#nevzdavejse", "go hard",
           "jsi silnejsi nez si myslis", "make it happen"]
EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F]")


def _find(text: str, stems: list[str]) -> list[str]:
    t = _fold(text)
    return [s for s in stems if re.search(r"(?<![a-z])" + re.escape(s), t)]


def rule_check(hook: str, caption: str, hashtags: list[str], subtitles: str = "") -> dict:
    hard, issues = [], []
    score = 10.0
    fields = {"hook": hook or "", "popisek": caption or "", "titulky": subtitles or "",
              "hashtagy": " ".join(hashtags or [])}
    for name, text in fields.items():
        if not text:
            continue
        if v := _find(text, VULGAR):
            hard.append(f"vulgarita v {name}: {', '.join(v)}")
        if d := _find(text, DISRESPECT):
            hard.append(f"neuctivé vůči soupeři/rozhodčím ({name}): {', '.join(d)}")
        if s := _find(text, SENSITIVE):
            hard.append(f"citlivé téma pro sponzory ({name}): {', '.join(s)}")
        if "{" in text or "}" in text:
            hard.append(f"nevyplněný placeholder v {name}")
        if c := _find(text, CLICHES):
            score -= 2.5 if name == "hook" else 1.5
            issues.append(f"klišé v {name}: „{c[0]}“")
        caps = [w for w in re.findall(r"\b[A-ZÁ-Ž]{4,}\b", text) if w not in {"POV", "VŠE", "BEACH"}]
        if len(caps) > 1:
            score -= 1
            issues.append(f"příliš VELKÝCH písmen v {name}")
        if re.search(r"[!?]{3,}", text) or text.count("!") > 2:
            score -= 1
            issues.append(f"moc vykřičníků v {name}")
    if len(EMOJI.findall(hook or "")) > 2:
        score -= 1
        issues.append("moc emoji v hooku")
    if len(EMOJI.findall(caption or "")) > 5:
        score -= 1
        issues.append("moc emoji v popisku")
    n_tags = len(hashtags or [])
    if n_tags > 10:
        hard.append(f"{n_tags} hashtagů – max 10 (ideál 3–6)")
    elif n_tags > 6 or n_tags < 2:
        score -= 0.5
        issues.append(f"{n_tags} hashtagů – ideál 3–6")
    if re.search(r"link (je )?v bio|link in bio", _fold(caption or "")):
        score -= 1
        issues.append("„link v bio“ působí jako spam")
    clen = len(caption or "")
    if clen < 40:
        score -= 1
        issues.append("popisek je příliš krátký")
    elif clen > 900:
        score -= 1
        issues.append("popisek je příliš dlouhý")
    if caption and "?" not in caption:
        score -= 0.5
        issues.append("popisek bez otázky / výzvy pro komentáře")
    return {"score": max(0.0, round(score, 1)), "hard_fails": hard, "issues": issues}


LLM_SCHEMA = {
    "type": "object",
    "properties": {
        "natural": {"type": "boolean"},
        "cliche_free": {"type": "boolean"},
        "witty_or_warm": {"type": "boolean"},
        "professional": {"type": "boolean"},
        "sponsor_safe": {"type": "boolean"},
        "score": {"type": "integer", "description": "1-10"},
        "issues": {"type": "array", "items": {"type": "string"}},
        "suggested_hook": {"type": "string", "description": "better funny English hook, max 7 words, no emoji"},
    },
    "required": ["natural", "cliche_free", "witty_or_warm", "professional", "sponsor_safe", "score", "issues",
                 "suggested_hook"],
    "additionalProperties": False,
}

LLM_SYSTEM = (
    "You review Instagram Reel copy for David Vyoral, a Czech professional beach volleyball player who also "
    "studies finance at VŠE. His audience is fans AND potential B2B sponsors for the 2027 season. The tone must be "
    "casual native English, troll / self-ironic humour where David is the butt of the joke, never mean, never cringe, never cliché motivational-poster language, respectful to "
    "opponents, referees and partners, and safe for a corporate sponsor to share. Judge strictly and lower the score when it is not funny; write issues in "
    "Czech, one short sentence each."
)


def llm_check(theme: str, hook: str, caption: str, hashtags: list[str], subtitles: str) -> dict | None:
    prompt = (f"Téma: {theme}\nHook (text přes video v prvních 2 s): {hook}\n"
              f"Titulky z videa: {subtitles or '(žádné)'}\nPopisek: {caption}\nHashtagy: {' '.join(hashtags or [])}\n\n"
              "Ohodnoť text podle kritérií v systémové zprávě. score 1–10 (7+ = lze publikovat beze změn).")
    return ask_json(prompt, LLM_SCHEMA, system=LLM_SYSTEM, effort="low", max_tokens=4000)


def review(theme: str, hook: str, caption: str, hashtags: list[str], subtitles: str = "",
           use_llm: bool = True) -> dict:
    r = rule_check(hook, caption, hashtags, subtitles)
    score = r["score"]
    hard = list(r["hard_fails"])
    issues = list(r["issues"])
    llm = llm_check(theme, hook, caption, hashtags, subtitles) if use_llm and not hard else None
    suggested = None
    if llm:
        score = min(score, float(llm.get("score", 10)))
        issues += [f"Claude: {i}" for i in llm.get("issues", [])[:3]]
        if not llm.get("sponsor_safe", True):
            hard.append("Claude: není bezpečné pro sponzory")
        suggested = (llm.get("suggested_hook") or "").strip() or None
    passed = not hard and score >= PASS_SCORE
    speech_problem = any("titulky" in h for h in hard)
    note = ("V pořádku pro fanoušky i sponzory." if passed else "; ".join((hard + issues)[:3]))
    return {"passed": passed, "score": round(score, 1), "hard_fails": hard, "issues": issues, "note": note,
            "llm_used": bool(llm), "suggested_hook": suggested, "speech_problem": speech_problem}


def main(argv: list[str] | None = None) -> int:
    args = argv if argv is not None else sys.argv[1:]
    if len(args) < 2:
        print(__doc__)
        return 2
    hook, caption = args[0], args[1]
    tags = re.findall(r"#\w+", caption)
    res = review("cli", hook, caption, tags)
    print(res)
    return 0 if res["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
