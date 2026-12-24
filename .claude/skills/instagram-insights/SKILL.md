---
name: instagram-insights
description: Pull and read the real numbers of @d.vyoral's Reels (reach, skip rate, watch time, sends) through the Windsor connector. Use when David asks how his Reels are doing, what works, what to post next, or after he posts a Reel from this pipeline.
---

# Instagram insights

1. **Pull.** Windsor `get_data`, connector `instagram`, `date_preset: last_29d` (the trial plan refuses anything older than 30 days), fields:
   `timestamp, media_permalink, media_type, media_caption, media_views, media_reach, media_like_count, media_comments_count, media_shares, media_saved, media_reel_avg_watch_time, media_reel_skip_rate`.
   `media_reposts` fails for this account (Instagram Login). Watch time is in milliseconds.
2. **Save** to `insights/instagram.json` in the **private** assets repo (never this public one). Merge by `url`, keep older Reels: the API forgets them after 30 days, so refresh at least every 4 weeks. Row: `date, url, caption, views, reach, likes, comments, shares, saves, avg_watch_s, skip_rate`.
3. **Link** Reels made here once David posts them: `python scripts/performance_log.py add-metrics <id> --url <reel url>`.
4. **Read:** `python scripts/performance_log.py insights`.

## Reading it honestly

- Skip rate (share of views that leave in the first 3 s) judges the opening shot and hook. Sends per reach judge whether the joke is worth sharing. Average watch time depends on length, so compare only similar lengths.
- Compare with the account's own median, not with benchmarks from blogs.
- Under about 20 Reels say "hint", not "rule", and name the number of Reels. Reels younger than 3 days are still growing.
- Report what flopped too, also when this pipeline made it.
