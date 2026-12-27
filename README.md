# davidvyoral-reels

Temporary public hosting for Instagram trial reels.

Videos are uploaded to `reels/` and served via GitHub Pages at
`https://dejvikv-rgb.github.io/davidvyoral-reels/reels/<file>.mp4`
so the Instagram Graph API can fetch them before publishing.

**Files here are temporary.** A daily GitHub Action (`cleanup`) deletes every file in
`reels/` whose last commit is older than 3 days. Do not store anything here permanently.

## Agentic council (`scripts/`)

```
input/*.mp4 ──► highlight_picker.py ──► work/clips/*_hlN.mp4 + highlights.json
                                              │
                 data/trends.json ◄── trend_scout.py (weekly, .github/workflows/trends.yml)
                        │
                        ▼
              generate_copy.py / render ──► work/variants.json
                                              │
                                     critic_agent.py ──► work/approved.json (score ≥ 7)
                                              │                ├─► Telegram (--telegram)
                                              │                └─► data/history.json
```

Setup: `pip install -r requirements.txt` + FFmpeg on PATH. `input/` and `work/` are git-ignored.

| Agent | Command | What it does |
|---|---|---|
| Highlight Picker | `python scripts/highlight_picker.py [video …] --top 3 --min 5 --max 12` | librosa onset/RMS + OpenCV motion → 3 best 5–12 s moments, cut so the action starts within the first 2 s |
| Critic / Red-Team | `python scripts/critic_agent.py work/variants.json --telegram` | Scores hook (40 %), music BPM/mood fit (30 %), 9:16 text readability + occlusion of the action (30 %) → 1–10 + note; only ≥ 7 goes on |
| Trend Scout | `python scripts/trend_scout.py [--no-llm \| --offline]` | Refreshes `data/trends.json` (formats, hook templates, hashtags) for `athlete`, `beach_volleyball`, `dual_career` |
| Performance Log | `python scripts/performance_log.py summary` / `add-metrics <id> --views … --likes …` | Every approved variant is appended to `data/history.json` by the Critic |

### `work/variants.json` (input of the Critic)

```json
{
  "run_id": "2026-12-20-match",
  "variants": [{
    "id": "A",
    "video": "work/out/A.mp4",
    "clip": "work/clips/match_hl1.mp4",
    "niche": "beach_volleyball",
    "format_id": "pov_rally",
    "hook": "POV: match point na písku 🏐",
    "hook_template_id": "bv_pov_cs",
    "caption": "…", "hashtags": ["#beachvolleyball"],
    "music": {"track": "…", "bpm": 128, "mood": "hype", "file": "music/track.mp3"},
    "overlays": [{"text": "POV: match point na písku 🏐", "start": 0, "end": 2.5,
                  "position": "top", "font_px": 72}]
  }]
}
```

`overlays[].box` (`[x, y, w, h]`, 0–1) can replace `position` (`top|center|bottom`). If `music.bpm` is missing the
Critic estimates it from `music.file`. Mood vocabulary: `chill, emotional, cinematic, funny, upbeat, motivational,
epic, energetic, hype, aggressive`.

### Using trends in `generate_copy.py`

```python
from trend_scout import load_trends, hooks_for, formats_for, fill_hook
hook = hooks_for("dual_career", lang="cs", n=3)[0]          # ranked by trend + your history
text = fill_hook(hook["template"], predmet="účetnictví")
fmt  = formats_for("beach_volleyball")[0]                   # this week's focus first
```

Pass `hook_template_id=hook["id"]` and `format_id=fmt["id"]` into the variant so the Critic and the
history can attribute results to them.

### Secrets

| Secret | Used by | Required |
|---|---|---|
| `ANTHROPIC_API_KEY` | trends workflow (Claude + web search refresh) | optional – without it only seed + public signals |
| `YOUTUBE_API_KEY` | trends workflow (top Shorts of the week) | optional |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | `critic_agent.py --telegram` (env vars) | for Telegram delivery |

> ⚠️ GitHub Pages publishes the whole repository, so `data/trends.json` and `data/history.json` are publicly
> readable. Don't put anything private in them.

## Daily autonomous batch (`.github/workflows/daily_batch.yml`)

Every day at 05:00 UTC (06:00 Prague in winter) the workflow produces **up to 10 Trial Reels** and sends the ones
that passed every gate to Telegram for a one-tap human OK.

| Theme | Per day | Clip energy | Music folders |
|---|---|---|---|
| `humor_pov` – humor / POV from sand and training | 3 | 0.15–0.9 | `meme_funny` → `chill_pov` → `energy` |
| `action` – spike / block / gym, beat-synced | 3 | ≥ 0.45 | `energy` |
| `dual_career` – finance student at VŠE × pro athlete | 2 | ≤ 0.85 | `chill_pov` → `meme_funny` → `energy` |
| `mindset` – motivation / recovery / mindset | 2 | ≤ 0.7 | `chill_pov` → `energy` |

```
input/ ─► Highlight Picker ─► Diversity Agent ─► Vibe Matcher ─► copy (trends.json + Claude)
       ─► Render (FFmpeg + libass + faster-whisper) ─► Critic ≥ 7 ─► Brand Safety ─► Technical QA
       ─► 1 retry if any gate fails (new hook / track / clip / muted speech / no subtitles) ─► drop
       ─► Telegram summary + approved MP4s ─► data/history.json
```

`python scripts/daily_batch.py [--max-reels N] [--no-llm] [--no-log]` runs the same thing locally;
`python scripts/send_telegram.py --dry-run` prints what would be sent.

### Council agents (`scripts/council/`)

| Agent | Checks |
|---|---|
| `diversity_agent.py` | no clip window reused (today / 30 days), no hook template or text repeated (today / 5 days), one track per day (falls back to "least used" + warning when the library is small), one format per theme |
| `vibe_matcher.py` | clip energy (OpenCV frame diff + action peaks) → folder + BPM + mood; never `chill_pov` under energy ≥ 0.6, never `energy` under ≤ 0.3; beat-sync puts the strongest beat on the clip's peak |
| `render.py` | smart 9:16 crop on the motion, hook 0–2.8 s, Whisper subtitles, music under original sound, −14 LUFS, H.264/AAC faststart |
| `brand_safety_agent.py` | vulgarity, disrespect, gambling/alcohol/politics → hard fail; clichés, CAPS, emoji/“!!!” spam, hashtag count, long captions → penalty; + Claude judge (natural, witty, professional, sponsor-safe) if `ANTHROPIC_API_KEY` |
| `source_check.py` | Source Integrity: Tesseract OCR drops footage that already has burned-in text (exported Reels, stories) before planning; QA uses it to confirm the hook is really readable |
| `qa_agent.py` | ffprobe: exactly 1080×1920, h264/yuv420p, 24–60 fps, 3–90 s, AAC audio not silent, decodes cleanly, < 30 % black, faststart, < 50 MB, all text boxes inside the Reels safe zone (top 14 %, bottom 35 %, right buttons) |

Other safeguards: HDR phone footage (HLG/PQ) is tone-mapped to SDR when cut; when `music/` has no fitting
track the Reel keeps its original court/gym sound (loudness-normalised) instead of a mismatched song, and
Telegram tells you to add a trending sound in the app; motion energy is calibrated on each day's clip pool so
tripod and handheld footage both get sorted into the right themes.

### Montage (`scripts/edit_reel.py`)

Cuts several clips into one Reel from a JSON spec: speed, freeze frames, timed texts, 180° rotation and a 9:16 crop that
follows the red jersey. The result goes through Critic, Brand Safety and QA. Specs live in the private assets repo (`edits/`).

```bash
INPUT_DIR=../davidvyoral-reels-assets/input MUSIC_DIR=../davidvyoral-reels-assets/music \
  python scripts/edit_reel.py ../davidvyoral-reels-assets/edits/2026-12-24.json --out work/edits
```

`music/library.json` flags: `"ig_only": true` marks a guide snippet that must be replaced by the licensed in-app sound before
publishing (Telegram says so), `"season": ["12-01", "01-06"]` limits a track to that window.

`telegram-set` (Actions, manual) sends such a finished set from the assets repo to Telegram: `output/<set>/set.json` + the MP4s.

`scripts/beat_fit.py` turns lengths in beats into exact cuts for a spec, and `scripts/publish.py` holds the approval queue and hosts an
approved Reel for Instagram. The whole flow is in the skill `reels-autopilot`.

### On-screen text

Same look as @d.vyoral's own Reels (measured on his screenshot): heavy serif, lowercase, white with a thin black outline, in the
middle of the screen, **no emoji** (captions neither). Font: `assets/fonts/ReelSerif.ttf`, an instance of Fraunces (OFL), the closest free match.
`scripts/reel_text.py` draws it for montages, the daily batch uses the same font through libass. In a spec, `y` / `hook_y`
move a text and `px` / `hook_px` resize it. `edit_reel.py --clean` also writes a version without text, for typing it in the app.

### Real Instagram numbers

`python scripts/performance_log.py insights` ranks the Reels on the account by reach with skip rate, watch time and sends.
The numbers are private, so they stay in the assets repo (`insights/instagram.json`, override with `INSIGHTS_FILE`); a Claude
session refreshes them through the Windsor connector (skill `instagram-insights`). A published Reel is linked with
`performance_log.py add-metrics <id> --url <reel url>`; from then on its result moves the weight of its hook template in the
weekly trends run (small effect while there are few Reels). Captions follow David's own: one dry line, 3–8 words, 5 hashtags.

### Claude skills (`.claude/skills/`)

Loaded by every Claude Code session on this repo. Own: `instagram-insights`, `trend-check`, `studium`, `visual-explainer`,
`portfolio-math`. Third-party, unmodified, with their licences: see `.claude/skills/THIRD_PARTY.md`.

### Language and tone

Hooks, captions and subtitles are English troll / self-ironic humour (`REEL_LANG=en`, `TONE` in `scripts/council/common.py`);
set `REEL_LANG=cs` for the Czech hooks. Mix per day: 6 humour, 2 action, 1 student life, 1 recovery. Czech speech is
translated to English subtitles by Whisper.

### One-time setup

1. **Footage + music outside this public repo** – either
   **(A)** a private GitHub repo with `input/` and `music/` (variable `ASSETS_REPO` = `owner/name`, secret
   `ASSETS_REPO_TOKEN` = fine-grained PAT with *Contents: read* on that repo), or **(B)** an rclone remote
   (Google Drive / Dropbox / S3 / R2 …) with this layout:
   ```
   <remote>/input/match/…  input/gym/…  input/training/…  input/funny/…  input/campus/…  input/recovery/…
   <remote>/music/energy/…  music/chill_pov/…  music/meme_funny/…  music/library.json
   ```
   Sub-folder names under `input/` are tags that help assign footage to themes (`campus`/`vse`/`study` →
   dual career, `recovery`/`mindset` → mindset, `funny`/`pov` → humor, `match`/`gym` → action). Only files
   from the last 21 days are downloaded. Aim for ≥ 5 tracks per music folder.
2. **Repository secrets:** `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` (exactly these names), `RCLONE_CONFIG` for (B),
   `ANTHROPIC_API_KEY` (optional – without it captions use templates and brand safety is rule-based).
3. **Repository variable:** `ASSETS_REPO` for (A) or `RCLONE_REMOTE` (e.g. `gdrive:Reels/`) for (B).
4. Merge to the default branch – scheduled workflows only run from there.

### Limits

`timeout-minutes: 75` for the job, 55 for the batch step; the batch itself stops starting renders after
`BATCH_DEADLINE_MIN` (45) and ships what already passed. `concurrency: daily-batch` prevents overlapping runs.
`MAX_WORKERS` (3) parallel renders, raw videos longer than `MAX_INPUT_MINUTES` (60) are skipped, every ffmpeg
call has `FFMPEG_TIMEOUT`. Approved MP4s are also kept as a workflow artifact for 3 days.
