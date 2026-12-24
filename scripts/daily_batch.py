#!/usr/bin/env python3
"""Daily autonomous batch – up to 10 Trial Reels through the Agentic Council.

    Highlight Picker → Diversity Agent → Vibe Matcher → Render (FFmpeg + faster-whisper)
        → Critic (≥ 7/10) → Brand Safety → Technical QA

Theme mix per day (scaled down if --max-reels < 10):
    3× humor_pov · 3× action · 2× dual_career · 2× mindset

Every Reel gets its own highlight, its own hook and – library permitting – its
own track. A variant failing ANY gate is re-planned once (new hook / track /
clip / muted speech, depending on what failed) and re-rendered; if it fails
again it is dropped with the reason. Nothing below the bar reaches Telegram.

Output: work/batch/<date>/{R01..R10}.mp4, report.json (all), approved.json
        data/history.json (approved only)

Usage:
    python scripts/daily_batch.py                    # full run
    python scripts/daily_batch.py --max-reels 4 --no-llm --no-log
Env:
    BATCH_DEADLINE_MIN (default 50) · MAX_WORKERS (2) · MAX_INPUT_MINUTES (60)
    WHISPER_MODEL (small) · COUNCIL_NO_LLM=1 · ANTHROPIC_API_KEY (optional)
"""
from __future__ import annotations

import argparse
import json
import math
import os
import random
import shutil
import sys
import time
import traceback
from concurrent.futures import ProcessPoolExecutor, TimeoutError as FutTimeout, as_completed
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))
from council.common import (INPUT_DIR, PASS_SCORE, ROOT, THEMES, VIDEO_EXT, WORK_DIR,  # noqa: E402
                            llm_enabled)
from council.diversity_agent import DiversityAgent, audit  # noqa: E402
from council.vibe_matcher import MusicLibrary, match, suggest_ig_sound  # noqa: E402
from council import brand_safety_agent, source_check  # noqa: E402
from generate_copy import pick_hook, write_copy  # noqa: E402
from media_analysis import probe  # noqa: E402
from performance_log import log_variants  # noqa: E402
from trend_scout import load_trends  # noqa: E402

TZ = ZoneInfo("Europe/Prague")
THEME_ORDER = ["humor_pov", "action", "dual_career", "mindset"]
ASSIGN_ORDER = ["dual_career", "action", "mindset", "humor_pov"]  # most constrained first
SUB_FIX = 6.0  # critic sub-score under this → that part gets changed on retry


def log(msg: str) -> None:
    print(f"[{datetime.now(TZ):%H:%M:%S}] {msg}", flush=True)


def rel(p) -> str:
    p = Path(p)
    return str(p.relative_to(ROOT)) if p.is_absolute() and p.is_relative_to(ROOT) else str(p)


# --------------------------------------------------------------------------- slots & clips


def make_slots(n: int) -> list[dict]:
    """Quota-proportional theme slots, round-robin so a smaller batch stays mixed."""
    n = max(1, min(n, sum(t["quota"] for t in THEMES.values())))
    remaining = {t: THEMES[t]["quota"] for t in THEME_ORDER}
    slots = []
    while len(slots) < n:
        for t in THEME_ORDER:
            if remaining[t] and len(slots) < n:
                slots.append(t)
                remaining[t] -= 1
    slots.sort(key=THEME_ORDER.index)
    return [{"id": f"R{i + 1:02d}", "theme": t} for i, t in enumerate(slots)]


def scan_inputs(input_dir: Path, per_video: int, max_minutes: float, deadline: float) -> tuple[list[dict], list[str]]:
    import highlight_picker as hp

    videos = sorted(p for p in input_dir.rglob("*") if p.suffix.lower() in VIDEO_EXT)
    cands, notes = [], []
    ex = ProcessPoolExecutor(int(os.environ.get("MAX_WORKERS", 2)))
    futs = {}
    for v in videos:
        try:
            dur = probe(v).duration
        except Exception as e:
            notes.append(f"{v.name}: analýza selhala ({e})")
            continue
        if dur > max_minutes * 60:
            notes.append(f"{v.name}: {dur / 60:.0f} min > limit {max_minutes:.0f} min – přeskočeno (rozstříhej ho)")
            continue
        futs[v] = ex.submit(hp.process, v.resolve(), WORK_DIR / "clips", per_video, 5.0, 12.0, True)
    late = 0
    for v, f in futs.items():  # file order keeps the plan reproducible
        try:
            for c in f.result(timeout=max(0.1, deadline - time.time())):
                c["source_abs"] = str(v.resolve())
                c["source"] = rel(v.resolve())
                cands.append(c)
        except FutTimeout:
            late += 1
        except Exception as e:
            notes.append(f"{v.name}: analýza selhala ({e})")
    if late:
        notes.append(f"časový limit: {late} vstupních videí nezpracováno")
        for p in list((ex._processes or {}).values()):
            p.terminate()
    ex.shutdown(wait=not late, cancel_futures=True)
    return cands, notes


def fit(theme: str, c: dict) -> float | None:
    cfg = THEMES[theme]
    lo, hi = cfg["energy"]
    e = c.get("energy", 0.5)
    if not lo <= e <= hi:
        return None
    s = 1.0 - abs(e - cfg["ideal"])
    tags = set(c.get("tags", []))
    if tags & set(cfg["tags"]):
        s += 0.4
    elif tags & {t for o, oc in THEMES.items() if o != theme for t in oc["tags"]}:
        s -= 0.6  # footage tagged for another theme → leave it to that theme if possible
    return s + 0.3 * c.get("peak_score", 0) + 0.2 * c.get("hook_energy", 0)


def take_clip(theme: str, pool: list[dict], div: DiversityAgent, slot_id: str, exclude: set[int]) -> dict | None:
    ranked = sorted(((f, i, c) for i, c in enumerate(pool)
                     if i not in exclude and (f := fit(theme, c)) is not None), key=lambda x: -x[0])
    for _, i, c in ranked:
        ok, _ = div.clip_ok(c["source"], c["start"], c["end"])
        if ok:
            div.reserve(slot_id, source=c["source"], start=c["start"], end=c["end"])
            exclude.add(i)
            return c
    return None


# --------------------------------------------------------------------------- planning


def plan_slot(slot: dict, clip: dict, div: DiversityAgent, lib: MusicLibrary, trends: dict, rng: random.Random,
              use_llm: bool, used_captions: list[str], exclude_hooks: set[str] = frozenset(),
              exclude_tracks: set[str] = frozenset(), forced_hook: str | None = None,
              forced_hook_id: str | None = None) -> dict:
    theme = slot["theme"]
    v = {**slot, "theme_label": THEMES[theme]["label"], "niche": THEMES[theme]["niches"][0],
         "source": clip["source"], "source_abs": clip["source_abs"], "source_start": clip["start"],
         "source_end": clip["end"], "energy": clip.get("energy"), "tags": clip.get("tags", []),
         "has_audio": clip.get("has_audio", True),
         "peak": clip["peak"], "clip_duration": clip["duration"]}
    fmt = next((f for f in THEMES[theme]["formats"] if div.format_ok(theme, f)), None)
    fmt_def = next((f for f in trends.get("formats", []) if f["id"] == fmt), None)
    v["format_id"] = fmt

    # hook (trend template) – brand-safety pre-check on rules only, to not waste a render
    hook = None
    if forced_hook and div.hook_ok(None, forced_hook)[0] and not brand_safety_agent.rule_check(forced_hook, "", [])["hard_fails"]:
        hook = {"hook": forced_hook, "hook_template_id": forced_hook_id,
                "hook_type": "kept" if forced_hook_id else "claude_suggestion"}
    tried = set(exclude_hooks)
    while hook is None:
        h = pick_hook(theme, div, rng, trends, exclude_ids=tried)
        if not h:
            return {**v, "status": "dropped", "drop_reason": "došly nepoužité hooky pro téma"}
        pre = brand_safety_agent.rule_check(h["hook"], "", [])
        if pre["hard_fails"] or pre["score"] < PASS_SCORE:
            tried.add(h["hook_template_id"])
            continue
        hook = h
    v.update(hook)
    div.reserve(slot["id"], hook=v["hook"], hook_id=v.get("hook_template_id"), theme=theme, format_id=fmt)

    # music
    m = match({"energy": clip.get("energy", 0.5), "duration": clip["duration"], "peak": clip["peak"],
               "start": clip["start"], "has_audio": clip.get("has_audio", True)}, theme, lib, div,
              exclude=set(exclude_tracks),
              bpm_range=tuple(fmt_def["bpm_range"]) if fmt_def and fmt_def.get("bpm_range") else None)
    if not m["ok"]:
        return {**v, "status": "dropped", "drop_reason": m["reason"]}
    v["music"] = dict(m["music"])
    v["music_offset"], v["beat_sync"] = m["offset"], m["beat_sync"]
    v["vibe"] = {k: m[k] for k in ("energy", "folders", "target_bpm", "fit_score", "warnings", "alternates")}
    v["ig_sound"] = suggest_ig_sound(theme, clip.get("energy", 0.5), div.__dict__.setdefault("ig_used", set()),
                                     div.today)
    div.reserve(slot["id"], track=v["music"]["file"])

    # copy
    copy = write_copy(theme, v["hook"], {"duration": clip["duration"], "energy": clip.get("energy", 0.5)}, rng,
                      trends, use_llm=use_llm, avoid=used_captions)
    used_captions.append(copy["caption"])
    v.update(copy)
    v.setdefault("captions_on", True)
    v.setdefault("speech", "keep")
    v["status"] = "planned"
    return v


# --------------------------------------------------------------------------- worker (separate process)


def run_variant(v: dict, out_dir: str, use_llm: bool) -> dict:
    """Cut → render → Critic → Brand Safety → QA. Runs in a worker process."""
    import highlight_picker as hp
    from council import qa_agent
    from council.render import render
    from critic_agent import critique

    v = dict(v)
    out = Path(out_dir)
    attempt = v.get("attempt", 1)
    try:
        clip = out / "clips" / f"{v['id']}_a{attempt}_src.mp4"
        clip.parent.mkdir(parents=True, exist_ok=True)
        hp.cut(Path(v["source_abs"]), clip, v["source_start"], v["source_end"])
        video = out / f"{v['id']}.mp4"
        mpath = v["music"].get("path")
        r = render(clip, video, v["hook"], Path(mpath) if mpath else None, v["music_offset"],
                   captions=v.get("captions_on", True), speech=v.get("speech", "keep"))
        v.update(clip=rel(clip), video=rel(video), overlays=r["overlays"], transcript=r["transcript"],
                 duration_s=r["duration"])

        crit = critique(v, load_trends(), {})["critic"]
        crit["passed"] = crit["score"] >= PASS_SCORE
        brand = brand_safety_agent.review(v["theme"], v["hook"], v["caption"], v["hashtags"], r["transcript"],
                                          use_llm=use_llm)
        qa = qa_agent.check(video, r["overlays"], hook=v["hook"])
        v["council"] = {"critic": crit, "brand": brand, "qa": qa}
        failed = [n for n, ok in (("critic", crit["passed"]), ("brand", brand["passed"]), ("qa", qa["passed"])) if not ok]
        v["failed_gates"] = failed
        v["status"] = "approved" if not failed else "rejected"
    except Exception as e:
        v["status"] = "rejected"
        v["failed_gates"] = ["render"]
        v["error"] = f"{type(e).__name__}: {str(e)[-300:]}"
        if hasattr(e, "stderr") and e.stderr:
            v["error"] += " | " + str(e.stderr)[-300:]
        traceback.print_exc()
    return v


def execute(variants: list[dict], out_dir: Path, workers: int, deadline: float, use_llm: bool) -> list[dict]:
    todo = [v for v in variants if v.get("status") == "planned"]
    done = {v["id"]: v for v in variants if v.get("status") != "planned"}
    if not todo:
        return variants
    pool = ProcessPoolExecutor(max_workers=workers)
    futs = {pool.submit(run_variant, v, str(out_dir), use_llm): v for v in todo}
    try:
        for f in as_completed(futs, timeout=max(30, deadline - time.time())):
            try:
                r = f.result()
            except Exception as e:  # worker crashed (e.g. out of memory)
                v = futs[f]
                r = {**v, "status": "rejected", "failed_gates": ["render"], "error": f"worker: {e}"}
            done[r["id"]] = r
            c = (r.get("council") or {}).get("critic", {})
            log(f"{r['id']} {r['theme']:<11} {r['status']:<8} critic={c.get('score', '-')} "
                f"failed={r.get('failed_gates')}")
        pool.shutdown(wait=True)
    except FutTimeout:
        log("⏱ časový limit batche – nedokončené varianty se vyřazují")
        pool.shutdown(wait=False, cancel_futures=True)
        for proc in list(getattr(pool, "_processes", {}).values()):  # stop running renders now
            proc.terminate()
        for v in futs.values():
            if v["id"] not in done:
                done[v["id"]] = {**v, "status": "dropped", "drop_reason": "nestihlo se v časovém limitu"}
    return [done[v["id"]] for v in variants]


# --------------------------------------------------------------------------- retry planning


def reasons(v: dict) -> list[str]:
    if v.get("drop_reason"):
        return [v["drop_reason"]]
    if v.get("error"):
        return [f"render selhal: {v['error'][:160]}"]
    c = v.get("council") or {}
    out = []
    if c.get("critic") and not c["critic"]["passed"]:
        out.append(f"Critic {c['critic']['score']}/10 – {c['critic']['note']}")
    if c.get("brand") and not c["brand"]["passed"]:
        out.append(f"Brand Safety {c['brand']['score']}/10 – {c['brand']['note']}")
    if c.get("qa") and not c["qa"]["passed"]:
        out.append("QA – " + "; ".join(c["qa"]["errors"][:2]))
    return out


def replan(v: dict, pool: list[dict], used_idx: set[int], div: DiversityAgent, lib: MusicLibrary, trends: dict,
           rng: random.Random, use_llm: bool, used_captions: list[str]) -> dict:
    c = v.get("council") or {}
    crit, brand, qa = c.get("critic") or {}, c.get("brand") or {}, c.get("qa") or {}
    sub = crit.get("subscores") or {}
    fixes = " ".join(crit.get("fixes", []))
    changes = []

    new_clip = "ořízni začátek" in fixes  # the action starts too late in this clip
    new_hook = sub.get("hook", 10) < SUB_FIX or (not brand.get("passed", True) and not brand.get("speech_problem"))
    new_track = sub.get("music", 10) < SUB_FIX
    if crit and not crit.get("passed") and not (new_clip or new_hook or new_track):
        new_hook = new_track = True  # generic low score: change both creative levers
    if v.get("failed_gates") == ["render"]:
        new_track = True

    clip = {"source": v["source"], "source_abs": v["source_abs"], "start": v["source_start"], "end": v["source_end"],
            "energy": v.get("energy"), "tags": v.get("tags", []), "peak": v["peak"], "duration": v["clip_duration"],
            "has_audio": v.get("has_audio", True)}
    old_hook_id, old_track = v.get("hook_template_id"), v["music"]["file"] if v.get("music") else None
    div.release(v["id"])
    if new_clip:
        alt = take_clip(v["theme"], pool, div, v["id"], used_idx)
        if alt:
            clip = alt
            changes.append("jiný záběr")
        else:
            div.reserve(v["id"], source=clip["source"], start=clip["start"], end=clip["end"])
    else:
        div.reserve(v["id"], source=clip["source"], start=clip["start"], end=clip["end"])

    forced, forced_id = None, None
    if new_hook and brand.get("suggested_hook"):
        forced = brand["suggested_hook"]
    elif not new_hook:
        forced, forced_id = v["hook"], v.get("hook_template_id")
    slot = {"id": v["id"], "theme": v["theme"]}
    nv = plan_slot(slot, clip, div, lib, trends, rng, use_llm, used_captions,
                   exclude_hooks={old_hook_id} if (new_hook and old_hook_id) else set(),
                   exclude_tracks={old_track} if (new_track and old_track) else set(),
                   forced_hook=forced, forced_hook_id=forced_id)
    if new_hook:
        changes.append("nový hook")
    if new_track:
        changes.append("jiný track")
    if brand.get("speech_problem"):
        nv["speech"] = "mute"
        changes.append("ztlumená řeč")
    if sub.get("text", 10) < SUB_FIX or any("bezpečnou zónu" in e for e in qa.get("errors", [])):
        nv["captions_on"] = False
        changes.append("bez titulků")
    nv["attempt"] = 2
    nv["retry_of"] = reasons(v)
    nv["retry_changes"] = changes or ["přerenderování"]
    return nv


# --------------------------------------------------------------------------- main


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--max-reels", type=int, default=int(os.environ.get("MAX_REELS", 10)))
    ap.add_argument("--input-dir", type=Path, default=INPUT_DIR)
    ap.add_argument("--date", default=os.environ.get("BATCH_DATE"))
    ap.add_argument("--no-llm", action="store_true", help="rule-based council only")
    ap.add_argument("--no-log", action="store_true", help="don't write data/history.json")
    ap.add_argument("--workers", type=int, default=int(os.environ.get("MAX_WORKERS", 2)))
    args = ap.parse_args(argv)

    t0 = time.time()
    deadline = t0 + float(os.environ.get("BATCH_DEADLINE_MIN", 50)) * 60
    day = args.date or datetime.now(TZ).date().isoformat()
    out_dir = WORK_DIR / "batch" / day
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    use_llm = llm_enabled() and not args.no_llm
    if not use_llm:
        os.environ["COUNCIL_NO_LLM"] = "1"
    rng = random.Random(day)
    trends = load_trends()
    div = DiversityAgent(today=datetime.fromisoformat(day).date())
    report = {"date": day, "target": args.max_reels, "llm": use_llm, "notes": [], "trends": {
        "week": trends.get("week"), "summary": trends.get("summary"), "sources": trends.get("sources")}}

    def finish(variants: list[dict], fatal: str | None = None) -> int:
        approved = [v for v in variants if v.get("status") == "approved"]
        for v in variants:
            if v.get("status") != "approved":
                v["drop_reasons"] = (v.get("retry_of") or []) + reasons(v) if v.get("attempt") == 2 else reasons(v)
        report.update(fatal=fatal, approved=len(approved), produced=len(variants),
                      duration_min=round((time.time() - t0) / 60, 1),
                      diversity_audit=audit(approved), variants=variants)
        report["hooks_used"] = [{"id": v.get("hook_template_id"), "hook": v.get("hook"), "theme": v["theme"]}
                                for v in approved]
        (out_dir / "report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False))
        (out_dir / "approved.json").write_text(json.dumps({"run_id": f"batch-{day}", "variants": approved},
                                                          indent=2, ensure_ascii=False))
        if approved and not args.no_log:
            log_variants([{**v, "council": {k: (v["council"][k] or {}).get("score") for k in ("critic", "brand")},
                           "critic": v["council"]["critic"]} for v in approved], run_id=f"batch-{day}")
        log(f"✓ {len(approved)}/{args.max_reels} Reels prošlo radou → {rel(out_dir)}")
        return 1 if fatal else 0

    lib = MusicLibrary()
    report["music_library"] = lib.counts()
    if not lib.tracks:
        report["notes"].append("hudební knihovna music/ je prázdná – všechna videa mají jen originální zvuk")

    slots = make_slots(args.max_reels)
    n_videos = sum(1 for p in args.input_dir.rglob("*") if p.suffix.lower() in VIDEO_EXT)
    if not n_videos:
        return finish([], f"ve složce {rel(args.input_dir)} nejsou žádná videa")
    per_video = int(min(12, max(3, math.ceil(len(slots) * 2.5 / n_videos))))
    log(f"Highlight Picker: {n_videos} videí, až {per_video} kandidátů z každého")
    pool, notes = scan_inputs(args.input_dir, per_video, float(os.environ.get("MAX_INPUT_MINUTES", 60)),
                              t0 + (deadline - t0) * 0.35)
    report["notes"] += notes
    report["candidates"] = len(pool)
    # calibrate energy on today's pool: half absolute motion, half rank among today's clips,
    # so theme assignment works for tripod (low motion) and handheld (high motion) footage alike
    if len(pool) >= 3:
        order = sorted(range(len(pool)), key=lambda i: pool[i]["energy"])
        for rank, i in enumerate(order):
            c = pool[i]
            c["energy_abs"] = c["energy"]
            c["energy"] = round(0.5 * c["energy"] + 0.5 * rank / (len(pool) - 1), 3)

    # Source Integrity Agent: drop footage that already has burned-in text (finished Reels, stories)
    if source_check.available():
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(4) as ex:
            words = list(ex.map(lambda c: source_check.burned_text(c["source_abs"], c["start"], c["end"]), pool))
        dirty = [c for c, w in zip(pool, words) if source_check.has_burned_text(w)]
        for c in dirty:
            report["notes"].append(f"{Path(c['source']).name} {c['start']:.0f}–{c['end']:.0f} s vyřazeno: "
                                   f"záběr už obsahuje vypálený text ({' '.join(words[pool.index(c)][:4])}…)")
        pool = [c for c in pool if c not in dirty]
    else:
        report["notes"].append("OCR (tesseract) není k dispozici – kontrola vypáleného textu ve zdroji vynechána")

    # Diversity Agent: assign one fresh clip per slot – globally best (theme, clip) fit first,
    # so a scarce clip goes to the theme it suits best, not to whichever theme asked first
    used_idx: set[int] = set()
    clips: dict[str, dict] = {}
    pairs = sorted(((f, ASSIGN_ORDER.index(s["theme"]), s["id"], i) for s in slots for i, c in enumerate(pool)
                    if (f := fit(s["theme"], c)) is not None), key=lambda x: (-x[0], x[1]))

    for _, _, sid, i in pairs:
        if sid in clips or i in used_idx:
            continue
        c = pool[i]
        if div.clip_ok(c["source"], c["start"], c["end"])[0]:
            div.reserve(sid, source=c["source"], start=c["start"], end=c["end"])
            used_idx.add(i)
            clips[sid] = c

    variants, used_captions = [], []
    for s in slots:
        if s["id"] not in clips:
            variants.append({**s, "theme_label": THEMES[s["theme"]]["label"], "status": "dropped",
                             "drop_reason": "chybí nový vhodný záběr (vše použito v posledních 30 dnech "
                                            "nebo neodpovídá energii tématu)"})
            continue
        variants.append(plan_slot(s, clips[s["id"]], div, lib, trends, rng, use_llm, used_captions))
    log(f"Naplánováno {sum(v['status'] == 'planned' for v in variants)}/{len(slots)} variant")

    variants = execute(variants, out_dir, args.workers, deadline, use_llm)

    # one retry for everything that failed a gate
    retry = []
    for i, v in enumerate(variants):
        if v.get("status") == "rejected" and time.time() < deadline - 120:
            nv = replan(v, pool, used_idx, div, lib, trends, rng, use_llm, used_captions)
            log(f"↻ {v['id']}: {', '.join(nv.get('retry_changes', []))}")
            variants[i] = nv
            retry.append(v["id"])
    if retry:
        variants = execute(variants, out_dir, args.workers, deadline, use_llm)
    for v in variants:  # don't ship files of rejected variants
        if v.get("status") != "approved" and v.get("video"):
            Path(ROOT / v["video"]).unlink(missing_ok=True)
    return finish(variants)


if __name__ == "__main__":
    sys.exit(main())
