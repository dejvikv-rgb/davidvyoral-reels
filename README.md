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
