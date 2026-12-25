#!/usr/bin/env python3
"""Morning Telegram delivery of the daily batch.

1. Summary: how many of the 10 Reels passed the council (per theme), which
   trends/hooks were used, and why anything was dropped.
2. Every approved MP4 with its details (theme, track + BPM, council scores,
   hook) followed by a ready-to-copy caption + hashtags message.

Env: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
Usage:
    python scripts/send_telegram.py                          # today's work/batch/<date>/report.json
    python scripts/send_telegram.py --report path/report.json --dry-run
    python scripts/send_telegram.py --failure "batch crashed: …"
    python scripts/send_telegram.py --set ../davidvyoral-reels-assets/output/2026-12-25   # hand-made set (set.json)
"""
from __future__ import annotations

import argparse
import html
import json
import mimetypes
import os
import sys
import time
import urllib.error
import urllib.request
import uuid
from collections import Counter
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
THEME_ORDER = ["humor_pov", "action", "dual_career", "mindset"]
DRY = False


def e(s) -> str:
    return html.escape(str(s if s is not None else ""), quote=False)


def tg(method: str, fields: dict, file: tuple[str, Path] | None = None, attempts: int = 4) -> dict:
    """Telegram Bot API call (multipart), retries on 429 / 5xx / network errors."""
    if DRY:
        print(f"\n--- {method} {'+ ' + file[1].name if file else ''}\n{fields.get('caption') or fields.get('text')}")
        return {"ok": True}
    url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/{method}"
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
    for i in range(attempts):
        req = urllib.request.Request(url, data=bytes(body),
                                     headers={"Content-Type": f"multipart/form-data; boundary={boundary}"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as err:
            info = json.loads(err.read() or b"{}")
            if err.code == 429 or err.code >= 500:
                time.sleep(int(info.get("parameters", {}).get("retry_after", 2 ** i * 3)))
                continue
            raise RuntimeError(f"Telegram {method} {err.code}: {info.get('description')}") from None
        except urllib.error.URLError:
            time.sleep(2 ** i * 3)
    raise RuntimeError(f"Telegram {method}: no success after {attempts} attempts")


def send_text(text: str) -> None:
    chat = os.environ.get("TELEGRAM_CHAT_ID", "dry")
    for i in range(0, len(text), 4000):  # Telegram message limit 4096
        tg("sendMessage", {"chat_id": chat, "text": text[i:i + 4000], "parse_mode": "HTML",
                           "disable_web_page_preview": "true"})


def summary_text(rep: dict) -> str:
    vs = rep.get("variants", [])
    ok = [v for v in vs if v.get("status") == "approved"]
    lines = [f"🏐 <b>Denní Reels batch {e(rep['date'])}</b>"]
    if rep.get("fatal"):
        lines.append(f"🛑 Batch se nepodařilo spustit: {e(rep['fatal'])}")
        return "\n".join(lines + [f"• {e(n)}" for n in rep.get("notes", [])])
    lines.append(f"✅ <b>{len(ok)}/{rep['target']}</b> Reels prošlo sítem rady agentů "
                 f"(⏱ {rep.get('duration_min', '?')} min{', Claude ✓' if rep.get('llm') else ', bez Claude'})")
    if not ok:
        lines.append("📭 <b>Dnes nepřijde žádné video.</b> Důvody jsou níže, z tvojí strany není potřeba nic, "
                     "pokud tu není napsané, že chybí videa.")
    else:
        lines.append(f"👇 Pod touhle zprávou přijde {len(ok)}× video a popisek ke zkopírování.")
    tot, got = Counter(v["theme"] for v in vs), Counter(v["theme"] for v in ok)
    labels = {v["theme"]: v.get("theme_label", v["theme"]) for v in vs}
    lines.append(" · ".join(f"{e(labels[t])} {got[t]}/{tot[t]}" for t in THEME_ORDER if tot[t]))
    tr = rep.get("trends") or {}
    lines.append(f"\n📈 <b>Trendy</b> ({e(tr.get('week') or '-')})")
    if tr.get("summary"):
        lines.append(e(tr["summary"]))
    if rep.get("hooks_used"):
        lines.append("Hooky: " + " | ".join(e(h["hook"]) for h in rep["hooks_used"]))
    bad = [v for v in vs if v.get("status") != "approved"]
    if bad:
        lines.append("\n❌ <b>Vypadly</b>")
        reasons: dict[str, list[str]] = {}
        for v in bad:                                  # one line per reason, not ten times the same error
            why = "; ".join(v.get("drop_reasons") or [v.get("drop_reason", "?")])
            reasons.setdefault(why[:300], []).append(v["id"])
        for why, ids in reasons.items():
            lines.append(f"• {e(', '.join(ids))}: {e(why)}")
    retried = [v for v in ok if v.get("attempt") == 2]
    if retried:
        lines.append("\n↻ Opraveno 2. pokusem: " + ", ".join(f"{e(v['id'])} ({e(', '.join(v.get('retry_changes', [])))})"
                                                       for v in retried))
    warn = list(rep.get("notes", [])) + [w for w in rep.get("diversity_audit", [])]
    lib = rep.get("music_library") or {}
    if lib and not any(lib.values()):
        warn.append("music/ je prázdná – nahraj royalty-free tracky (energy / chill_pov / meme_funny)")
    elif lib and min(lib.values()) < 4:
        warn.append(f"malá hudební knihovna {lib} – tracky se budou opakovat")
    if rep.get("candidates") is not None and rep["candidates"] < rep["target"] * 1.5:
        warn.append(f"jen {rep['candidates']} kandidátních záběrů – nahraj nová videa do input/")
    if warn:
        lines.append("\n⚠️ " + "\n⚠️ ".join(e(w) for w in warn[:8]))
    return "\n".join(lines)


def video_caption(v: dict) -> str:
    c = v.get("council") or {}
    cr, br, qa = c.get("critic") or {}, c.get("brand") or {}, c.get("qa") or {}
    m = v.get("music") or {}
    sub = cr.get("subscores") or {}
    artist = f" – {m['artist']}" if m.get("artist") else ""
    if m.get("folder") == "original":
        music_line = "🎵 originální zvuk z kurtu/fitka (bez tracku) – v IG můžeš přidat trending audio\n"
    else:
        music_line = (f"🎵 {e(m.get('track'))}{e(artist)} · {e(round(m.get('bpm') or 0))} BPM · {e(m.get('mood'))} "
                      f"({e(m.get('folder'))}){' · beat-sync' if v.get('beat_sync') else ''}\n")
    ig = v.get("ig_sound")
    if m.get("ig_only"):
        music_line += (f"⚠️ <b>Hudba je jen dočasná.</b> Před publikací v IG ztlum zvuk videa a přidej "
                       f"<b>{e(m.get('track'))}</b>{e(artist)}\n")
    elif ig:
        music_line += (f"🎧 Zvuk v IG aplikaci: <b>{e(ig['title'])}</b> – {e(ig.get('artist'))}"
                       f"{' (' + e(ig['note']) + ')' if ig.get('note') else ''}\n")
    txt = (f"<b>{e(v['id'])} · {e(v.get('theme_label'))}</b>  ({e(v.get('duration_s'))} s)\n"
           f"🎣 <b>{e(v.get('hook'))}</b>\n" + music_line +
           f"🏛 Critic <b>{e(cr.get('score'))}/10</b> (hook {e(sub.get('hook'))} · hudba {e(sub.get('music'))} · "
           f"text {e(sub.get('text'))}) · Brand {e(br.get('score'))}/10 · QA {'✅' if qa.get('passed') else '❌'}\n"
           f"💬 {e(cr.get('note'))}")
    if m.get("license"):
        txt += f"\n📄 Licence: {e(m['license'])}"
    return txt[:1024]


def copy_text(v: dict) -> str:
    return f"📋 {e(v['id'])} – popisek:\n<pre>{e(v.get('caption'))}\n\n{e(' '.join(v.get('hashtags') or []))}</pre>"


def deliver(rep: dict, video_root: Path = ROOT) -> int:
    chat = os.environ.get("TELEGRAM_CHAT_ID", "dry")
    send_text(summary_text(rep))
    ok = sorted((v for v in rep.get("variants", []) if v.get("status") == "approved"),
                key=lambda v: (THEME_ORDER.index(v["theme"]) if v["theme"] in THEME_ORDER else 9, v["id"]))
    failed = 0
    for v in ok:
        path = video_root / v["video"]
        try:
            if path.exists() and path.stat().st_size < 50 * 1024 * 1024:
                tg("sendVideo", {"chat_id": chat, "caption": video_caption(v), "parse_mode": "HTML",
                                 "supports_streaming": "true", "width": "1080", "height": "1920",
                                 "duration": str(int(round(v.get("duration_s") or 0)))}, ("video", path))
            else:
                send_text(video_caption(v) + "\n⚠️ video soubor chybí nebo je > 50 MB")
            send_text(copy_text(v))
            time.sleep(1)
        except Exception as err:
            failed += 1
            print(f"! {v['id']}: {err}", file=sys.stderr)
    return 1 if failed else 0


def deliver_set(folder: Path) -> int:
    """Hand-made Reels: set.json = {"title", "reels": [{"file", "name", "sound", "caption", "hashtags"}]}"""
    chat = os.environ.get("TELEGRAM_CHAT_ID", "dry")
    data = json.loads((folder / "set.json").read_text())
    missing = [r["file"] for r in data["reels"] if not (folder / r["file"]).is_file()]
    if missing:
        print(f"missing files: {missing}", file=sys.stderr)
        return 1
    send_text(f"🎬 <b>{e(data['title'])}</b>\n👇 {len(data['reels'])}× video, pod každým popisek ke zkopírování.")
    for r in data["reels"]:
        tg("sendVideo", {"chat_id": chat, "parse_mode": "HTML", "supports_streaming": "true", "width": "1080", "height": "1920",
                         "caption": f"<b>{e(r['name'])}</b>\n⚠️ V IG ztlum zvuk videa a přidej <b>{e(r['sound'])}</b>"},
           ("video", folder / r["file"]))
        send_text(f"<pre>{e(r['caption'])}\n\n{e(' '.join(r['hashtags']))}</pre>")
        print(f"sent {r['file']}")
    return 0


def main(argv: list[str] | None = None) -> int:
    global DRY
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    today = datetime.now(ZoneInfo("Europe/Prague")).date().isoformat()
    ap.add_argument("--report", type=Path, default=ROOT / "work" / "batch" / today / "report.json")
    ap.add_argument("--dry-run", action="store_true", help="print instead of sending")
    ap.add_argument("--set", type=Path, help="send a hand-made set (folder with set.json)")
    ap.add_argument("--failure", help="send only a failure notice with this text")
    args = ap.parse_args(argv)
    DRY = args.dry_run
    if not DRY and not (os.environ.get("TELEGRAM_BOT_TOKEN") and os.environ.get("TELEGRAM_CHAT_ID")):
        print("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set", file=sys.stderr)
        return 2
    if args.set:
        return deliver_set(args.set)
    if args.failure:
        send_text(f"🛑 <b>Reels batch {e(today)} selhal</b>\n{e(args.failure)}")
        return 0
    if not args.report.exists():
        send_text(f"🛑 <b>Reels batch {e(today)}</b>: report nevznikl – batch spadl dřív, než doběhl. "
                  "Detail je v logu GitHub Actions.")
        return 1
    return deliver(json.loads(args.report.read_text()))


if __name__ == "__main__":
    sys.exit(main())
