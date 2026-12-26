# Heavenly Bot v4.1

Telegram music bot for Termux (ARM64): searches YouTube, queues up to 8 tracks, downloads audio with `yt-dlp`, and sends MP3s. Also includes button menus, games, economy, and group moderation tools.

## Quick start

```sh
sh install.sh
cp .env.example .env   # add your BOT_TOKEN from @BotFather
sh start.sh
```

Checks: `sh check.sh`

## Main commands

- **Music:** `/search`, `/play`, `/queue`, `/now`, `/skip`, `/shuffle`, `/history`, `/lyrics`, `/favorites`
- **Fun & economy:** `/meme`, `/joke`, `/blackjack`, `/balance`, `/daily`, `/level`
- **Groups:** `/rules`, `/admins`, `/warn`, `/mute`, `/ban`, `/kick`, `/pin`, `/purge`
- **More:** `/help`, `/version`, `/wiki`, `/img`, `/gif`, `/font`, `/chess`, `/wrapped`

## Notes

- Never commit `.env` — it holds your `BOT_TOKEN`.
- `YOUTUBE_API_KEY` in `.env` is optional; leave it blank to use yt-dlp search.
- Data is stored locally in `heavenly.sqlite3`; downloads go to `downloads/`.
