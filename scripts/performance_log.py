#!/usr/bin/env python3
"""Simple Performance Log → data/history.json

Every successful pipeline run appends the generated + approved variant(s):
date, mood, BPM, hook, video length, critic score … so preferences can be
tracked over time (and fed back into trend_scout.py hook ranking).

Library use (critic_agent.py does this automatically):
    from performance_log import log_variants
    log_variants([variant_dict, ...], run_id="2026-12-20T10:00")

CLI:
    python scripts/performance_log.py summary              # what works best so far
    python scripts/performance_log.py add-metrics <id> --views 12000 --likes 900 --saves 40
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from statistics import mean

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "data" / "history.json"


def load_history(path: Path = HISTORY) -> dict:
    if path.exists():
        data = json.loads(path.read_text() or "{}")
        data.setdefault("version", 1)
        data.setdefault("entries", [])
        return data
    return {"version": 1, "entries": []}


def _atomic_write(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".history-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, path)


def _entry(v: dict, run_id: str) -> dict:
    music = v.get("music") or {}
    critic = v.get("critic") or {}
    now = datetime.now(timezone.utc)
    return {
        "id": f"{run_id}:{v.get('id', '?')}",
        "date": now.date().isoformat(),
        "logged_at": now.isoformat(timespec="seconds"),
        "run_id": run_id,
        "variant_id": v.get("id"),
        "niche": v.get("niche"),
        "mood": music.get("mood") or v.get("mood"),
        "bpm": music.get("bpm") or v.get("bpm"),
        "track": music.get("track"),
        "hook": v.get("hook"),
        "hook_template_id": v.get("hook_template_id"),
        "format_id": v.get("format_id"),
        "duration_s": v.get("duration_s"),
        "video": v.get("video"),
        "source_clip": v.get("clip"),
        "critic_score": critic.get("score"),
        "critic_subscores": critic.get("subscores"),
        "critic_note": critic.get("note"),
        # daily batch extras (diversity agent reads these to avoid repeats across days)
        "theme": v.get("theme"),
        "source": v.get("source"),
        "source_start": v.get("source_start"),
        "source_end": v.get("source_end"),
        "extra_sources": v.get("extra_sources") or [],  # montage: [[source, start, end], …]
        "track_file": music.get("file"),
        "music_folder": music.get("folder"),
        "council": v.get("council"),
        "stage": v.get("stage", "council_approved"),
        "approved": True,
        "published_url": v.get("published_url"),
        # filled in later with `add-metrics` once the Reel has been live a few days
        "metrics": {"views": None, "likes": None, "comments": None, "shares": None, "saves": None},
    }


def log_variants(variants: list[dict], run_id: str | None = None, path: Path = HISTORY) -> list[dict]:
    """Append approved variants. Re-logging the same run_id+variant updates instead of duplicating."""
    if not variants:
        return []
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M")
    data = load_history(path)
    by_id = {e["id"]: i for i, e in enumerate(data["entries"])}
    new = [_entry(v, run_id) for v in variants]
    for e in new:
        if e["id"] in by_id:
            old = data["entries"][by_id[e["id"]]]
            e["metrics"] = old.get("metrics", e["metrics"])
            data["entries"][by_id[e["id"]]] = e
        else:
            data["entries"].append(e)
    data["updated_at"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _atomic_write(path, data)
    return new


def add_metrics(entry_id: str, metrics: dict, path: Path = HISTORY) -> bool:
    data = load_history(path)
    for e in data["entries"]:
        if e["id"] == entry_id or e["id"].endswith(entry_id):
            e.setdefault("metrics", {}).update({k: v for k, v in metrics.items() if v is not None})
            _atomic_write(path, data)
            return True
    return False


def engagement(e: dict) -> float | None:
    m = e.get("metrics") or {}
    views = m.get("views")
    if not views:
        return None
    inter = sum((m.get(k) or 0) for k in ("likes", "comments", "shares", "saves"))
    return inter / views


def hook_stats(path: Path = HISTORY) -> dict[str, dict]:
    """Per hook_template_id: uses, avg critic score, avg engagement (used by trend_scout)."""
    agg: dict[str, dict] = defaultdict(lambda: {"uses": 0, "scores": [], "eng": []})
    for e in load_history(path)["entries"]:
        key = e.get("hook_template_id")
        if not key:
            continue
        a = agg[key]
        a["uses"] += 1
        if e.get("critic_score") is not None:
            a["scores"].append(e["critic_score"])
        if (er := engagement(e)) is not None:
            a["eng"].append(er)
    return {k: {"uses": v["uses"],
                "avg_critic": round(mean(v["scores"]), 2) if v["scores"] else None,
                "avg_engagement": round(mean(v["eng"]), 4) if v["eng"] else None}
            for k, v in agg.items()}


def summary(path: Path = HISTORY) -> str:
    entries = load_history(path)["entries"]
    if not entries:
        return "history.json is empty – no approved variants logged yet."
    lines = [f"{len(entries)} approved variant(s), {entries[0]['date']} → {entries[-1]['date']}"]

    def table(title: str, keyf):
        groups: dict = defaultdict(list)
        for e in entries:
            groups[keyf(e)].append(e)
        lines.append(f"\n{title}:")
        for k, es in sorted(groups.items(), key=lambda kv: -len(kv[1])):
            sc = [e["critic_score"] for e in es if e.get("critic_score") is not None]
            en = [x for e in es if (x := engagement(e)) is not None]
            lines.append(f"  {str(k):<22} n={len(es):<3} critic={mean(sc):.1f}" if sc else f"  {str(k):<22} n={len(es):<3}")
            if en:
                lines[-1] += f"  engagement={mean(en):.2%}"

    table("By mood", lambda e: e.get("mood"))
    table("By BPM band", lambda e: f"{int(e['bpm'] // 10 * 10)}–{int(e['bpm'] // 10 * 10 + 9)}" if e.get("bpm") else None)
    table("By length", lambda e: f"{int(e['duration_s'])}s" if e.get("duration_s") else None)
    table("By hook template", lambda e: e.get("hook_template_id"))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("summary")
    m = sub.add_parser("add-metrics", help="attach Instagram/TikTok numbers to a logged entry")
    m.add_argument("id", help="entry id (or its suffix, e.g. '2026-12-20T10:00:A')")
    for k in ("views", "likes", "comments", "shares", "saves"):
        m.add_argument(f"--{k}", type=int)
    m.add_argument("--url", dest="published_url")
    args = ap.parse_args(argv)

    if args.cmd == "summary":
        print(summary())
        return 0
    metrics = {k: getattr(args, k) for k in ("views", "likes", "comments", "shares", "saves")}
    if not add_metrics(args.id, metrics):
        print(f"entry {args.id!r} not found", file=sys.stderr)
        return 1
    if args.published_url:
        data = load_history()
        for e in data["entries"]:
            if e["id"].endswith(args.id):
                e["published_url"] = args.published_url
        _atomic_write(HISTORY, data)
    print("✓ metrics saved")
    return 0


if __name__ == "__main__":
    sys.exit(main())
