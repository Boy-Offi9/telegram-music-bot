# Architecture

## One process, one worker per chat

The bot runs as a single `python-telegram-bot` application. Music playback is serialized per chat: one asyncio worker task downloads and sends tracks one by one while handlers just append to the queue.

```
command handler ──► ChatState.queue ──► playback_worker(chat_id)
                        │                     │
                        ▼                     ▼
                  pending_queue table    yt-dlp ─► ffmpeg ─► send_audio
```

- `ChatState` (in `bot.py`) holds the in-memory queue, current track, skip flag and caches per chat.
- The queue is mirrored to the `pending_queue` table on every change, so a restart restores whatever was queued.
- `download_audio` shells out to `yt-dlp` for extraction; ffmpeg handles conversion. Temp files are cleaned up after upload.

## Concurrency rules

The original code had a class of bugs where racing commands lost writes or created coins out of nothing (two `/daily` claims both paying, two transfers both passing a balance check). Three rules prevent that now:

1. **Every sqlite write goes through `DATABASE_LOCK`.** One lock around the whole process; sqlite handles the file-level side.
2. **Guards live in the SQL, not in Python.** A cooldown claim is `UPDATE ... WHERE last_claim <= now - cooldown`; the second racer's `rowcount` is 0. A spend is `UPDATE ... WHERE coins >= amount`.
3. **Multi-row moves use one connection.** `/pay` debits and credits in the same transaction, so a failed debit never leaves a partial transfer.

The suites in `tests/` prove these with real SQLite and thread pools.

## Module layout

- `bot.py` - entrypoint and everything handler-shaped: command handlers, button callbacks, the playback worker, group moderation.
- `heavenly/config.py` - env parsing and constants, shared cache dicts. Nothing imports upward from here.
- `heavenly/db.py` - schema and the simple persistence helpers (queue mirror, history, group settings, favorites).
- `heavenly/economy.py` - the coin operations. If you touch anything money-related, start here.
- `heavenly/models.py` - `Track`.
- `heavenly/utils.py` - cache pruning (`_prune_cache` caps dicts that grow one entry per user).
- `local_features.py` - profiles, inventory, events and the fun commands; keeps its own sqlite file for local-only data.

Handlers stay in `bot.py` on purpose: splitting 200+ handlers across files is a bigger job than it sounds and this layout already isolates the parts that change independently.

## Termux notes

- yt-dlp and ffmpeg are the heavy deps; both install fine on ARM64 via `pkg`.
- Downloads go to `DOWNLOAD_DIR` (default `downloads/`) and are deleted after upload, so disk use stays bounded.
- The sqlite WAL mode keeps reads fast while the worker writes.
