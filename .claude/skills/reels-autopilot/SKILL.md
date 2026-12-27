---
name: reels-autopilot
description: The whole path of a Reel for @d.vyoral, from David's raw clips to a published Reel. Use when David sends footage, asks for Reels, or approves or rejects one that is waiting.
---

# Reels autopilot

David sends clips and says yes. Everything else is ours. Read `reels-taste` first.

## 1. Footage → cut
1. Setup: `pip install -r requirements.txt`, `apt-get install tesseract-ocr`; clone the private `davidvyoral-reels-assets` next to this repo. Set `INPUT_DIR` and `MUSIC_DIR` to its `input/` and `music/`.
2. Save new clips to `input/<match|gym|training|funny|campus|recovery>/`. Draw a contact sheet with times for each and look at it before choosing anything.
3. Check what is already used: `queue/queue.json`, `edits/`, and the last Reels on Instagram. No shot from a published Reel.
4. Write a draft spec in beats, then `python scripts/beat_fit.py draft.json edits/<date>.json` puts every cut on the beat. Look at stills of each segment (start, middle, end) before rendering.
5. `python scripts/edit_reel.py edits/<date>.json --out work/edits --clean`. Check a frame strip and `.claude/skills/recut/scripts/qa.py`.

`recut` also learns the style of a Reel David likes (`breakdown.py`, `analyze.py`). Its "stills before renders" rule does not apply here: David wants finished videos to judge.

## 2. Music
The connector cannot attach a song from Instagram's library or a location. So a Reel that publishes itself uses a **CC0 track** (`cc0_*` in `music/`, listed in `library.json`).
Never publish a file that contains an `ig_only` track. If David wants a song from the app, give him the `_clean`/text version and he posts that one by hand.

## 3. Approval
Copy the MP4 to `output/<set>/` in the assets repo, add it to `queue/queue.json` as `waiting`, and send David the video together with caption, hashtags, trial or main, music and cover. Trial is the default.
Only David's own words approve, one Reel at a time or "all". A changed video or caption needs a new yes.

## 4. Publish, right after the yes
1. `python scripts/publish.py approve <id> --by <his message>` then `python scripts/publish.py host <id>`. It prints the arguments.
2. Call the Windsor action `instagram_create_video_post` with exactly these arguments and the account from `get_connectors` (d.vyoral).
   If the call errors, look at the account's newest posts before trying again, so that nothing goes out twice.
3. Several approved at once: publish the first now and the others on the following days, one a day, unless David says otherwise.
4. `python scripts/publish.py done <id> --url <permalink>`, commit both repos, send David the link.
5. After 3 days read the numbers with `instagram-insights`.
