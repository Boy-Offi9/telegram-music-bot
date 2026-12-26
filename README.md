# Heavenly Bot v4.1

An ARM64-friendly Telegram bot for Termux that searches YouTube, queues up to
8 tracks, downloads audio with `yt-dlp`, and sends MP3 files back to a chat.
The v4 menu is button-first and includes music, media search, games, fonts,
Wikipedia, favorites, and group tools.

It has ten user features:

1. `/search` — find up to five tracks
2. `/play` — queue a search result or YouTube URL
3. `/queue` — inspect the current queue
4. `/now` — show the current track
5. `/skip` — clear pending tracks
6. `/clear` — empty the queue
7. `/shuffle` — randomize queued tracks
8. `/remove` — remove a queued track by number
9. `/history` — show the ten most recent tracks
10. `/quote` — get one of 125 inspirational quotes
11. `/favorite` — save a search result
12. `/favorites` — browse saved tracks
13. `/unfavorite` — remove a saved track
14. `/img <words>` — search the web and download a high-quality image
15. `/gif <words>` — search the web and download a GIF; no URL is required
16. `/download <URL>` — download a direct image/GIF URL when needed
17. `/wiki <topic>` — search Wikipedia and get a summary
18. `/font <style> <text>` — use bold, italic, mono, or bubble text
19. `/fonts` — list available font styles
20. `/chess start|join|stop` — play a two-player chat chess game
21. `/version` — show the installed bot version
22. `/help` — show the button menu
23. `/lyrics <keywords>` — find lyrics by song/artist keywords, or reply to an audio message with `/lyrics`
24. `/discover [keywords]` — find songs similar to a favorite or recent track
25. `/focus [minutes]` — start a focus session; completion earns coins and XP
26. `/stopfocus` — cancel your active focus session
27. `/wrapped` — show this chat’s total plays and top tracks

The `/start` menu also includes clickable buttons for these actions.
Search results now include one-tap play buttons. `/menu` reopens the button
menu, `/commands` shows help, and `/status` is an alias for `/now`.
Music searches return up to 30 choices in compact pages. Audio files include
title, artist, album, duration, and a thumbnail when Telegram accepts it.

## Group tools

General commands include `/rules`, `/admins`, `/staff`, `/report`, `/id`,
`/info`, `/groupinfo`, and `/invite`. Admins can also use `/ban`, `/unban`,
`/mute 30m`, `/unmute`, `/kick`, `/warn`, `/unwarn`, `/warns`,
`/resetwarns`, `/pin`, `/unpin`, `/unpinall`, `/purge`, `/del`, `/lock`,
`/unlock all`, `/setrules`, `/setwelcome`, `/setphoto`, `/settitle`,
`/filter`, `/notes`, `/save`, `/get`, `/promote`, and `/demote`.

`/clear` keeps its original music-queue behavior with no arguments; in a
group, `/clear <note>` deletes a saved note. `/save <name>` stores a replied
message, and `/get <name>` copies it back into the chat. Group rules, notes,
filters, locks, warnings, coins, and XP are stored in SQLite.

Telegram’s Bot API does not expose a group creation date and does not provide
a method for bots to change native slow mode, so `/groupinfo` reports the
creation date as unavailable and `/slowmode` explains how to use Telegram’s
native group settings.

## Games and economy

Fun commands include `/meme`, `/joke`, `/dice`, `/flip`, `/rps`, `/truth`,
`/dare`, `/8ball`, `/roast`, `/compliment`, `/ship`, `/love`, `/slot`,
`/blackjack`, `/trivia`, `/riddle`, `/wyr`, `/fact`, and `/horoscope`.

The local economy includes `/balance`, `/daily`, `/work`, `/pay @user amount`,
`/top`, `/leaderboard`, `/level`, `/shop`, and `/buy`. Activity in groups
generates XP and levels. Economy values are local per group and persist in the
same SQLite database as the rest of the bot.

Telegram does not allow a Bot API bot to silently join a group or channel from
someone else's link; a user or chat administrator must add it. When a Telegram
link is sent, the bot offers an add-to-group button instead.

## Group moderation

Add Heavenly Bot to a group as an administrator with **Delete messages**,
**Restrict members**, and **Ban users** permissions. Then use `/grouphelp`.
Admin-only tools include `/antispam on|off`, `/welcome on|off`, `/warn`,
`/warnings`, `/mute`, `/unmute`, `/kick`, `/ban`, and `/unban <user_id>`.
Moderation commands target the member whose message you reply to. Group
settings are kept in memory and reset when the bot restarts.

`/squid start` launches an admin-only Red Light, Green Light game. During
🔴 RED LIGHT, non-admin users who send text are eliminated by being removed
from the group. Use `/squid stop` to end the game. Only enable it in groups
where members understand and want to play.

## Install in Termux

The easiest option is the included installer:

```sh
cd "/storage/emulated/0/opencode Projects/telegram-music-bot"
sh install.sh
```

Then edit `.env`, add your BotFather token, and start the bot:

```sh
sh start.sh
```

Run the project health check with:

```sh
sh check.sh
```

The installer is safe to run again: it updates packages, installs missing
dependencies, and preserves an existing `.env` file.

Ordinary commands have a 3-second per-user cooldown by default. Group admins
and the configured `OWNER_ID` are exempt. Games, music controls, polls, and
multi-step commands are exempt so active play and follow-up inputs are not
interrupted. Set `COMMAND_COOLDOWN_SECONDS=0` in `.env` to disable it, or
choose another value from 1 to 60 seconds.

It does not upgrade pip itself because Termux protects its pip package.

Do not run `pip install telegram`; that is a different, incompatible package.
If you already installed it, repair the setup with:

```sh
sh install.sh
```

For manual installation, use:

```sh
pkg update
pkg install python ffmpeg
cd "/storage/emulated/0/opencode Projects/telegram-music-bot"
python3 -m pip install --no-cache-dir -r requirements.txt
cp .env.example .env
```

Create a bot with `@BotFather`, put its token in `.env`, then run:

```sh
sh start.sh
```

`python-telegram-bot`, `yt-dlp`, `python-dotenv`, and `chess` are pinned to
current stable releases in `requirements.txt`. They are Python packages with
no native ARM64 build requirement. Termux supplies the ARM64 `ffmpeg` binary.


## YouTube API

You can leave `YOUTUBE_API_KEY` blank. The bot automatically uses yt-dlp's
public YouTube search, so no Google Cloud account is required for basic use.

If you want to use Google's official API search, open the [YouTube Data API
setup guide](https://developers.google.com/youtube/data/getting-started), create
a Google Cloud project, enable **YouTube Data API v3**, then create an API key
under **APIs & Services → Credentials**. Put the key after `YOUTUBE_API_KEY=`
in `.env`. Never send the key to anyone or commit `.env`.

The official YouTube Data API v3 is free within its daily quota, but it requires
an API key. Set `YOUTUBE_API_KEY` in `.env` to use it for search. If it is
empty, the bot uses yt-dlp's public YouTube search instead. The Data API finds
videos; it does not provide downloadable audio. Only use content you are
allowed to download and redistribute, and follow YouTube and Telegram rules.

## Limits and notes

- Maximum queue: 8 tracks per chat.
- Maximum track length: 15 minutes by default; change `MAX_DURATION_SECONDS`.
- Audio is temporarily stored in `downloads/` and deleted after sending.
- Telegram bot uploads are subject to Telegram's current file-size limits.
- Keep Termux awake with `termux-wake-lock` and disable battery optimization.
- `start.sh` automatically restarts the bot after unexpected crashes, while
  normal exits and Ctrl+C still stop it.
- A local SQLite database stores the complete playback history, group settings,
  and member warning counts across restarts. It grows until available storage
  is exhausted and is saved as `heavenly.sqlite3`.
- Queued tracks and personal favorites also survive restarts. Pending queues
  resume automatically when the bot comes back online.

The bot profile is set to **Heavenly Bot** on startup, and `/start` sends a
Goku welcome GIF. You can change these with `BOT_NAME` and `WELCOME_GIF_URL`
in `.env`. `/img` uses Wikimedia Commons first and Openverse as a fallback;
`/gif` uses the same keyword-search approach, so neither command needs a URL.

## Local-only extensions

The optional `local_features.py` module adds local SQLite-backed profiles,
federation settings, temporary moderation, events, giveaways, lotteries,
mini-games, inventory, privacy controls, file IDs, verification buttons,
security toggles, uptime, server, and storage commands. It is loaded from
`main()` without replacing the existing music handlers.

Commands that require AI providers, cloud storage, cryptocurrency/news APIs,
advanced image processing, or voice-chat runtimes are intentionally disabled
in local-only mode and return a clear explanation.
