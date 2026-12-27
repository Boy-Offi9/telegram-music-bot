# Heavenly Bot

Telegram music bot built for Termux on ARM64. It searches YouTube, keeps a queue of up to 8 tracks, pulls audio with `yt-dlp` and ffmpeg, and sends MP3s straight into the chat. On top of the music side there are games, a coin economy, and group moderation tools.

## Setup

Needs Python 3.10+, `yt-dlp`, and `ffmpeg`. On Termux everything comes from the repos:

```sh
sh install.sh
cp .env.example .env   # paste your BOT_TOKEN from @BotFather
sh start.sh
```

Sanity check before starting: `sh check.sh`

### Environment

| Variable | Default | Purpose |
|---|---|---|
| `BOT_TOKEN` | required | token from @BotFather |
| `YOUTUBE_API_KEY` | empty | optional, uses the Data API for search instead of yt-dlp |
| `MAX_DURATION_SECONDS` | 900 | reject tracks longer than this |
| `DOWNLOAD_DIR` | downloads | where audio lands before upload |
| `DATABASE_PATH` | heavenly.sqlite3 | sqlite file location |
| `COMMAND_COOLDOWN_SECONDS` | 3 | per-user cooldown between commands (0 to disable) |
| `BOT_NAME` | Heavenly Bot | shown in menus |
| `WELCOME_GIF_URL` | goku gif | sent when group welcome is toggled on |

Never commit `.env`.

## Layout

```
bot.py                 entrypoint: wiring, handlers, playback worker
heavenly/
  config.py            env parsing, constants, shared caches
  db.py                sqlite schema + queue/history/group/favorite helpers
  economy.py           coin operations (all writes atomic)
  models.py            Track dataclass
  utils.py             cache pruning
local_features.py      profiles, inventory, events, fun commands
tests/                 race-condition regression suites
```

`tests/` covers the parts that break under concurrency: double claims, double spends, racing gifts. Run them with:

```sh
python3 tests/test_economy_race.py
python3 tests/test_round2.py
```

## Commands

The full list with usage lives in [docs/commands.md](docs/commands.md). Quick tour:

- **Music:** `/search` `/play` `/queue` `/now` `/skip` `/shuffle` `/history` `/lyrics` `/favorites`
- **Economy:** `/daily` `/work` `/balance` `/pay` `/shop` `/leaderboard`
- **Fun:** `/blackjack` `/trivia` `/chess` `/slot` `/truth` `/dare` `/8ball`
- **Groups:** `/rules` `/setrules` `/warn` `/mute` `/ban` `/purge` `/lock` `/filters`

## Notes

- Data lives locally in `heavenly.sqlite3`; delete it for a fresh start.
- Downloaded audio stays in `downloads/` until sent, then gets cleaned up.
- Audio extraction goes through yt-dlp, so its terms and your local copyright law apply.
