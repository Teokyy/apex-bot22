# NewsMuds

Telegram RSS publisher for two channels:
- AniMuds: anime and manga news
- GameMuds: PC gaming and game industry news

## Deployment

Deploy the `main` branch to Railway. Mount a persistent volume at `/data` and configure:

- `BOT_TOKEN` — token of the existing Telegram bot (store only in Railway Variables)
- `ADMIN_IDS` — comma-separated Telegram numeric user IDs
- `ANIME_CHANNEL=@animuds`
- `GAMING_CHANNEL=@gamemuds`
- `DATABASE_PATH=/data/news.db`
- `POLL_INTERVAL_MINUTES=15`
- `MAX_POSTS_PER_FEED=2`
- `TIMEZONE=Europe/Moscow`
- `PORT=8080`

Add the bot as an administrator to both channels with permission to post messages.

## Admin commands

- `/id` — show your Telegram numeric ID (available before admin configuration)
- `/status` — show publishing pause state
- `/pause [anime|gaming|all]` — pause publishing
- `/resume [anime|gaming|all]` — resume publishing
- `/sources` — show configured RSS feeds
- `/testpost anime`, `/testpost gaming`, or `/testpost all` — send a clearly marked test message to the selected channel(s)

Only IDs listed in `ADMIN_IDS` can use management and test-publication commands.

## Current RSS sources

Anime: Anime News Network, MyAnimeList.
Gaming: PC Gamer, Gematsu, Steam news.

Posts are deduplicated by normalized source URL in SQLite. The SQLite database must remain on the persistent `/data` volume.
