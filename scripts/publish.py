#!/usr/bin/env python3
"""Approval queue between a finished Reel and Instagram.

`queue/queue.json` in the private assets repo holds one entry per Reel:
  {"id", "file", "kind": "trial" | "main", "caption", "hashtags", "thumb_ms", "status", "approved_by", "url"}
status: waiting → approved → published (or rejected). Only David's own yes moves a Reel to approved.

  publish.py list
  publish.py approve <id> --by "<link or id of David's message>"
  publish.py host <id>            put an APPROVED Reel on GitHub Pages, wait until it is reachable, print the arguments for
                                  the Windsor action instagram_create_video_post (Claude calls it, see the skill reels-autopilot)
  publish.py done <id> --url <instagram permalink>
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = Path(os.environ.get("ASSETS_DIR", ROOT.parent / "davidvyoral-reels-assets"))
QUEUE = ASSETS / "queue/queue.json"
PAGES = "https://dejvikv-rgb.github.io/davidvyoral-reels/reels/"


def git(*a: str, cwd: Path = ROOT) -> str:
    return subprocess.run(["git", *a], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def host(src: Path, name: str, wait_s: int = 420) -> str:
    """Commit one file to reels/ on main (the cleanup workflow removes it after 3 days) and wait for Pages."""
    git("fetch", "-q", "--depth", "1", "origin", "+refs/heads/main:refs/remotes/origin/main")
    with tempfile.TemporaryDirectory() as tmp:
        tree = Path(tmp) / "main"
        git("worktree", "add", "-q", "--detach", str(tree), "origin/main")
        try:
            shutil.copy(src, tree / "reels" / name)
            git("add", f"reels/{name}", cwd=tree)
            if git("status", "--porcelain", cwd=tree):
                git("commit", "-q", "-m", f"reels: host {name} for publishing", cwd=tree)
                git("push", "-q", "origin", "HEAD:refs/heads/main", cwd=tree)
        finally:
            git("worktree", "remove", "--force", str(tree))
    url, size, end = PAGES + name, src.stat().st_size, time.time() + wait_s
    while time.time() < end:
        try:
            with urllib.request.urlopen(urllib.request.Request(url, method="HEAD"), timeout=20) as r:
                if int(r.headers.get("Content-Length", 0)) == size:
                    return url
        except urllib.error.URLError:
            pass
        time.sleep(10)
    raise SystemExit(f"{url} is not reachable after {wait_s} s")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cmd", choices=["list", "approve", "reject", "host", "done"])
    ap.add_argument("id", nargs="?")
    ap.add_argument("--by")
    ap.add_argument("--url")
    a = ap.parse_args()
    q = json.loads(QUEUE.read_text(encoding="utf-8"))
    if a.cmd == "list":
        for r in q["reels"]:
            print(f"{r['status']:10} {r['kind']:6} {r['id']:24} {r['caption']}  {r.get('url') or ''}")
        return 0
    r = next((x for x in q["reels"] if x["id"] == a.id), None) or sys.exit(f"unknown id {a.id}")
    if a.cmd == "host":
        if r["status"] != "approved":
            sys.exit(f"{r['id']} is '{r['status']}', only an approved Reel may go out")
        lib = json.loads((ASSETS / "music/library.json").read_text(encoding="utf-8"))
        track = lib.get("tracks", lib).get(r.get("music"))
        if track is None or track.get("ig_only"):
            sys.exit(f"{r['id']} contains '{r.get('music')}', which may not be hosted publicly or published. "
                     "David posts it by hand and picks the original song in Instagram.")
        args = {"video_url": host(ASSETS / r["file"], Path(r["file"]).name), "caption": f"{r['caption']}\n\n{' '.join(r['hashtags'])}",
                "thumb_offset": r["thumb_ms"]}
        if r["kind"] == "trial":
            args["trial_params"] = {"graduation_strategy": "MANUAL"}
        print(json.dumps(args, ensure_ascii=False, indent=1))
        return 0
    if a.cmd == "approve":
        if r["status"] == "published":
            sys.exit("already published")
        r.update(status="approved", approved_by=a.by or sys.exit("--by is required: David's own yes"))
    elif a.cmd == "reject":
        r["status"] = "rejected"
    else:
        r.update(status="published", url=a.url or sys.exit("--url is required"))
    QUEUE.write_text(json.dumps(q, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(r["id"], r["status"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
