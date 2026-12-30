# NewsMuds

Telegram RSS publisher for two channels:
- **AniMuds** — anime, manga and film news from international and Japanese-language sources (including AnimeAnime.jp and Comic Natalie), translated into Russian.
- **GameMuds** — broad coverage from gaming publications and game news feeds: reviews, guides, patches, releases, announcements, esports and industry stories.

## How publishing works

1. RSS feeds are collected every `POLL_INTERVAL_MINUTES` (default: 10).
2. AniMuds applies an anime-focused editorial filter. GameMuds does not filter by article format or importance: all stories from its gaming-focused feeds are eligible.
3. Stories are translated into Russian (including Japanese-language titles and summaries) and placed in a persistent SQLite queue. A failed translation is skipped; original foreign-language text is never published as a fallback.
4. The publisher sends one queued story every `POST_INTERVAL_MINUTES` (default: 2; set to 2 for a faster pace). It alternates AniMuds and GameMuds when both have queued stories and prioritizes higher editorial scores.
5. Duplicate URLs are suppressed. There is no daily publishing cap. Stale stories are not intentionally backfilled by the RSS collector; queue contents can be reviewed with `/queue`.

Posts include a category, short translated lead, source link and relevant franchise/game hashtags (up to five tags).

## Railway configuration

Deploy the `main` branch to Railway. Mount a persistent volume at `/data` and configure:

- `BOT_TOKEN` — bot token (keep it secret in Railway Variables)
- `ADMIN_IDS` — comma-separated Telegram numeric user IDs
- `ANIME_CHANNEL=@animuds`
- `GAMING_CHANNEL=@gamemuds`
- `DATABASE_PATH=/data/news.db`
- `POLL_INTERVAL_MINUTES=10`
- `POST_INTERVAL_MINUTES=2` (allowed admin command values: 2, 5 or 10)
- `MAX_POSTS_PER_FEED=12`
- `TRANSLATE_TO_RUSSIAN=true`
- `EDITORIAL_API_KEY` — API key for an OpenAI-compatible editorial model (required to enable AI judgment)
- `EDITORIAL_API_URL` — Chat Completions endpoint (default: `https://api.openai.com/v1/chat/completions`)
- `EDITORIAL_MODEL` — model name (default: `gpt-4.1-mini`)
- `EDITORIAL_MIN_AUTO_PUBLISH_SCORE=55` — minimum AI score for automatic publication; lower-scoring items are held/rejected
- `PORT=8080`

When the editorial API is configured, broad relevant candidates are sent to the AI editor after article extraction. The editor labels factual news vs opinion/review/guide/rumor/advertising, assigns S/A/B/C/D and a 0–100 score, and stores its rationale and confidence. C items are held for review; D and non-news items are not published. Without an available editorial provider, ordinary news waits rather than publishing unreviewed content. A single review also returns the Russian headline and two-sentence lead. Filters reject irrelevant merchandise, tourist stories and author bios; duplicates are checked across regular news and rubrics. Existing pending articles from before the quality upgrade are held for review, not deleted.

`DAILY_EDITORIAL_CAP=6` is the maximum editorial publications per channel per local day including scheduled rubrics. Automatic daily rubrics rotate one per channel (weekly anime schedule on Monday); admin-triggered rubrics remain available subject to the same cap. Suggested production pacing is 120 minutes between ordinary items; collection stops when a channel has reached its cap or enough queued stories. The editorial floor is 70/100, confidence ≥0.70, with complete Russian headline and lead. The same image, color, and source-linked card layout is retained.

Add the bot as an administrator to both channels with permission to post messages.

## Admin commands

- `/id` — show your Telegram numeric ID
- `/status` — pause state, queue sizes and intervals
- `/queue` — up to 12 next stories with their editorial scores
- `/setpostinterval 2|5|10|90|120` — change publishing pace for the current process
- `/pause [anime|gaming|all]` — pause collection and publication for a channel
- `/resume [anime|gaming|all]` — resume a channel
- `/sources` — list RSS sources
- `/testtranslation` — test Russian translation
- `/testpost anime|gaming|all` — send a clearly marked test message

Only IDs listed in `ADMIN_IDS` can use management commands. SQLite must remain on the persistent `/data` volume.

## Breaking-news lane

`URGENT_POLL_INTERVAL_MINUTES=30` checks a small set of established anime/gaming news and official feeds between ordinary 120-minute cycles. Only known-fresh headlines (≤6 hours) with a concrete urgent-event cue are eligible. The same editorial judge must return factual news, `is_urgent=true`, score ≥90 and confidence ≥0.90 plus the normal headline/lead gate. Such posts skip long-form translation and the regular cooldown, using a concise alert with the original source. `URGENT_EXTRA_POSTS=2` caps emergency overflow at two additional items per channel/day (eight total); ordinary posts never exceed six. `URGENT_DAILY_REVIEW_BUDGET=4` is a persistent per-channel cap on extra AI reviews to bound costs. Nonurgent items remain in the regular workflow. No automatic mass mentions.
