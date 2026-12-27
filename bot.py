#!/usr/bin/env python3
"""Small Telegram music bot designed for Termux on ARM64.

The YouTube Data API is used for search when YOUTUBE_API_KEY is configured.
Audio extraction is performed by yt-dlp and ffmpeg, subject to the source's
terms and copyright law.
"""

from __future__ import annotations

import asyncio
from html import escape
import json
import logging
import random
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from mimetypes import guess_extension
from urllib.parse import parse_qs, quote as url_quote, urlencode, urlparse
from urllib.request import Request, urlopen

import yt_dlp
from telegram import BotCommand, ChatPermissions, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction, ChatType
from telegram.ext import (
    Application,
    ApplicationHandlerStop,
    CallbackQueryHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

try:
    import chess
except ImportError:
    chess = None

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(dotenv_path: Path, override: bool = False) -> None:
        if not dotenv_path.is_file():
            return
        for raw_line in dotenv_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, value = line.split("=", 1)
            name = name.strip()
            value = value.strip().strip("\"'")
            if name and (override or name not in os.environ):
                os.environ[name] = value

load_dotenv(dotenv_path=Path(__file__).with_name(".env"), override=True)
logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
LOGGER = logging.getLogger(__name__)

BOT_TOKEN = os.getenv("BOT_TOKEN", "").strip()
YOUTUBE_API_KEY = os.getenv("YOUTUBE_API_KEY", "").strip()
MAX_DURATION = max(30, int(os.getenv("MAX_DURATION_SECONDS", "900")))
DOWNLOAD_DIR = Path(os.getenv("DOWNLOAD_DIR", "downloads"))
DATABASE_PATH = Path(os.getenv("DATABASE_PATH", str(Path(__file__).with_name("heavenly.sqlite3"))))
MAX_QUEUE = 8
MAX_SEARCH_RESULTS = 30
COMMAND_COOLDOWN_SECONDS = max(0, min(int(os.getenv("COMMAND_COOLDOWN_SECONDS", "3")), 60))
BOT_VERSION = "v4.1.0"
BOT_NAME = os.getenv("BOT_NAME", "Heavenly Bot").strip() or "Heavenly Bot"
WELCOME_GIF_URL = os.getenv(
    "WELCOME_GIF_URL",
    "https://media1.tenor.com/m/JvHbm8YXFKMAAAAd/dragon-ball-z-goku.gif",
).strip()
TELEGRAM_LINK_RE = re.compile(r"(?:https?://)?t\.me/[A-Za-z0-9_+\-/]+", re.IGNORECASE)
DATABASE_LOCK = threading.Lock()
CHESS_GAMES: dict[int, dict[str, Any]] = {}
USER_COMMAND_TIMESTAMPS: dict[int, float] = {}
GROUP_CONTENT_CACHE: dict[int, dict[str, Any]] = {}
GROUP_FILTER_CACHE: dict[int, list[str]] = {}
ADMIN_STATUS_CACHE: dict[tuple[int, int], tuple[float, bool]] = {}
COOLDOWN_EXEMPT_COMMANDS = {
    "start", "menu", "help", "commands", "search", "play", "playlist", "mood", "randomsong",
    "queue", "now", "status", "skip", "clear", "shuffle", "remove", "history", "favorite",
    "favorites", "unfavorite", "quote", "trivia", "chess", "rps", "truth", "dare", "8ball",
    "slot", "blackjack", "riddle", "wyr", "guess", "hangman", "wordchain", "mathrace",
    "typingrace", "reaction", "bomb", "quizbattle", "giveaway", "events", "event", "lottery",
    "wheel", "poll", "timer", "remind", "squid", "verify", "discover", "focus", "stopfocus", "wrapped",
}


def _prune_cache(cache: dict, max_entries: int = 4096) -> None:
    """Caps a growing cache dict by dropping its oldest half.

    USER_COMMAND_TIMESTAMPS and ADMIN_STATUS_CACHE grow one entry per user or
    (chat, user) pair and never shrink otherwise; on a Termux box that is slow
    memory creep across weeks of group traffic.
    """
    if len(cache) <= max_entries:
        return
    for key in list(cache)[: len(cache) // 2]:
        del cache[key]


async def command_cooldown_guard(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    user = update.effective_user
    chat = update.effective_chat
    if not message or not message.text or not user or not chat or COMMAND_COOLDOWN_SECONDS <= 0:
        return
    command = message.text.split(maxsplit=1)[0].split("@")[0].lstrip("/").lower()
    if command in COOLDOWN_EXEMPT_COMMANDS:
        return
    if user.id == int(os.getenv("OWNER_ID", "0") or 0) and int(os.getenv("OWNER_ID", "0") or 0):
        return
    if chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
        if await is_chat_admin_cached(chat, user.id):
            return
    now = time.monotonic()
    last_used = USER_COMMAND_TIMESTAMPS.get(user.id, 0.0)
    remaining = COMMAND_COOLDOWN_SECONDS - (now - last_used)
    if remaining > 0:
        await message.reply_text(f"⏳ Give me {remaining:.1f}s, then try that command again.")
        raise ApplicationHandlerStop
    USER_COMMAND_TIMESTAMPS[user.id] = now
    _prune_cache(USER_COMMAND_TIMESTAMPS)


async def is_chat_admin_cached(chat, user_id: int) -> bool:
    key = (chat.id, user_id)
    cached = ADMIN_STATUS_CACHE.get(key)
    now = time.monotonic()
    if cached and now - cached[0] < 30:
        return cached[1]
    try:
        member = await chat.get_member(user_id)
        result = member.status in ("administrator", "creator")
    except Exception as exc:
        LOGGER.debug("Could not check group admin status: %s", exc)
        return False
    ADMIN_STATUS_CACHE[key] = (now, result)
    _prune_cache(ADMIN_STATUS_CACHE)
    return result


def init_database() -> None:
    DATABASE_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DATABASE_PATH) as database:
        database.execute("PRAGMA journal_mode=WAL")
        database.execute("PRAGMA synchronous=NORMAL")
        database.execute("PRAGMA busy_timeout=5000")
        database.executescript(
            """
            CREATE TABLE IF NOT EXISTS chat_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                played_at REAL NOT NULL
            );
            CREATE TABLE IF NOT EXISTS group_settings (
                chat_id INTEGER PRIMARY KEY,
                antispam INTEGER NOT NULL DEFAULT 0,
                welcome INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS warnings (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                count INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );
            CREATE TABLE IF NOT EXISTS pending_queue (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                duration INTEGER NOT NULL DEFAULT 0,
                requester TEXT NOT NULL DEFAULT '',
                position INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS favorites (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                title TEXT NOT NULL,
                url TEXT NOT NULL,
                duration INTEGER NOT NULL DEFAULT 0,
                saved_at REAL NOT NULL,
                PRIMARY KEY (chat_id, user_id, url)
            );
            CREATE TABLE IF NOT EXISTS group_content (
                chat_id INTEGER PRIMARY KEY,
                rules TEXT NOT NULL DEFAULT '',
                welcome_text TEXT NOT NULL DEFAULT '',
                photo_file_id TEXT NOT NULL DEFAULT '',
                locks TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS group_filters (
                chat_id INTEGER NOT NULL,
                word TEXT NOT NULL,
                PRIMARY KEY (chat_id, word)
            );
            CREATE TABLE IF NOT EXISTS notes (
                chat_id INTEGER NOT NULL,
                name TEXT NOT NULL,
                message_id INTEGER NOT NULL,
                PRIMARY KEY (chat_id, name)
            );
            CREATE TABLE IF NOT EXISTS economy (
                chat_id INTEGER NOT NULL,
                user_id INTEGER NOT NULL,
                coins INTEGER NOT NULL DEFAULT 0,
                xp INTEGER NOT NULL DEFAULT 0,
                last_daily REAL NOT NULL DEFAULT 0,
                last_work REAL NOT NULL DEFAULT 0,
                messages INTEGER NOT NULL DEFAULT 0,
                PRIMARY KEY (chat_id, user_id)
            );
            """
        )
        columns = {row[1] for row in database.execute("PRAGMA table_info(group_content)")}
        if "welcome_text" not in columns:
            database.execute("ALTER TABLE group_content ADD COLUMN welcome_text TEXT NOT NULL DEFAULT ''")
        if "photo_file_id" not in columns:
            database.execute("ALTER TABLE group_content ADD COLUMN photo_file_id TEXT NOT NULL DEFAULT ''")
        if "locks" not in columns:
            database.execute("ALTER TABLE group_content ADD COLUMN locks TEXT NOT NULL DEFAULT ''")


def load_history(chat_id: int) -> list[str]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute(
            "SELECT title FROM chat_history WHERE chat_id = ? ORDER BY played_at DESC LIMIT 20",
            (chat_id,),
        ).fetchall()
    return [row[0] for row in rows]


def save_history(chat_id: int, title: str) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT INTO chat_history (chat_id, title, played_at) VALUES (?, ?, ?)", (chat_id, title, time.time()))


def load_group_data(chat_id: int) -> tuple[bool, bool, dict[int, int]]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        settings = database.execute("SELECT antispam, welcome FROM group_settings WHERE chat_id = ?", (chat_id,)).fetchone()
        rows = database.execute("SELECT user_id, count FROM warnings WHERE chat_id = ?", (chat_id,)).fetchall()
    return bool(settings[0]) if settings else False, bool(settings[1]) if settings else False, {row[0]: row[1] for row in rows}


def save_group_settings(chat_id: int, antispam: bool, welcome: bool) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT INTO group_settings (chat_id, antispam, welcome) VALUES (?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET antispam=excluded.antispam, welcome=excluded.welcome",
            (chat_id, int(antispam), int(welcome)),
        )


def save_warning(chat_id: int, user_id: int, count: int) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT INTO warnings (chat_id, user_id, count) VALUES (?, ?, ?) "
            "ON CONFLICT(chat_id, user_id) DO UPDATE SET count=excluded.count",
            (chat_id, user_id, count),
        )


def load_pending_queue(chat_id: int) -> list[Track]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute(
            "SELECT title, url, duration, requester FROM pending_queue WHERE chat_id = ? ORDER BY position",
            (chat_id,),
        ).fetchall()
    return [Track(title=row[0], url=row[1], duration=row[2], requester=row[3]) for row in rows]


def load_pending_chat_ids() -> list[int]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT DISTINCT chat_id FROM pending_queue").fetchall()
    return [row[0] for row in rows]


def save_queue(chat_id: int, queue: list[Track]) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM pending_queue WHERE chat_id = ?", (chat_id,))
        database.executemany(
            "INSERT INTO pending_queue (chat_id, title, url, duration, requester, position) VALUES (?, ?, ?, ?, ?, ?)",
            [(chat_id, track.title, track.url, track.duration, track.requester, position) for position, track in enumerate(queue)],
        )


def save_favorite(chat_id: int, user_id: int, track: Track) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT OR REPLACE INTO favorites (chat_id, user_id, title, url, duration, saved_at) VALUES (?, ?, ?, ?, ?, ?)",
            (chat_id, user_id, track.title, track.url, track.duration, time.time()),
        )


def load_favorites(chat_id: int, user_id: int) -> list[Track]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute(
            "SELECT title, url, duration FROM favorites WHERE chat_id = ? AND user_id = ? ORDER BY saved_at DESC",
            (chat_id, user_id),
        ).fetchall()
    return [Track(title=row[0], url=row[1], duration=row[2]) for row in rows]


def delete_favorite(chat_id: int, user_id: int, position: int) -> Track | None:
    favorites = load_favorites(chat_id, user_id)
    if position < 0 or position >= len(favorites):
        return None
    track = favorites[position]
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM favorites WHERE chat_id = ? AND user_id = ? AND url = ?", (chat_id, user_id, track.url))
    return track


def group_content(chat_id: int) -> dict[str, Any]:
    cached = GROUP_CONTENT_CACHE.get(chat_id)
    if cached is not None:
        return {**cached, "locks": set(cached["locks"])}
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        row = database.execute(
            "SELECT rules, welcome_text, photo_file_id, locks FROM group_content WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
    if not row:
        content = {"rules": "", "welcome_text": "", "photo_file_id": "", "locks": set()}
    else:
        content = {
        "rules": row[0],
        "welcome_text": row[1],
        "photo_file_id": row[2],
        "locks": {item for item in row[3].split(",") if item},
        }
    GROUP_CONTENT_CACHE[chat_id] = {**content, "locks": set(content["locks"])}
    return content


def save_group_content(chat_id: int, **values: Any) -> None:
    current = group_content(chat_id)
    current.update(values)
    locks = current.get("locks", set())
    if isinstance(locks, set):
        locks = ",".join(sorted(locks))
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute(
            "INSERT INTO group_content (chat_id, rules, welcome_text, photo_file_id, locks) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(chat_id) DO UPDATE SET rules=excluded.rules, welcome_text=excluded.welcome_text, "
            "photo_file_id=excluded.photo_file_id, locks=excluded.locks",
            (chat_id, current.get("rules", ""), current.get("welcome_text", ""), current.get("photo_file_id", ""), locks),
        )
    GROUP_CONTENT_CACHE.pop(chat_id, None)


def group_filters(chat_id: int) -> list[str]:
    if chat_id in GROUP_FILTER_CACHE:
        return GROUP_FILTER_CACHE[chat_id]
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT word FROM group_filters WHERE chat_id = ? ORDER BY word", (chat_id,)).fetchall()
    GROUP_FILTER_CACHE[chat_id] = [row[0] for row in rows]
    return GROUP_FILTER_CACHE[chat_id]


def save_filter(chat_id: int, word: str) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO group_filters (chat_id, word) VALUES (?, ?)", (chat_id, word.lower()))
    GROUP_FILTER_CACHE.pop(chat_id, None)


def delete_filter(chat_id: int, word: str) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM group_filters WHERE chat_id = ? AND word = ?", (chat_id, word.lower()))
    GROUP_FILTER_CACHE.pop(chat_id, None)


def economy_row(chat_id: int, user_id: int) -> tuple[int, int, float, float, int]:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        return database.execute(
            "SELECT coins, xp, last_daily, last_work, messages FROM economy WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        ).fetchone()


def update_economy(chat_id: int, user_id: int, **values: Any) -> None:
    if not values:
        return
    assignments = ", ".join(f"{key} = ?" for key in values)
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        database.execute(
            f"UPDATE economy SET {assignments} WHERE chat_id = ? AND user_id = ?",
            (*values.values(), chat_id, user_id),
        )


def add_activity(chat_id: int, user_id: int, amount: int = 1) -> None:
    # Relative increments only: a read-modify-write here loses concurrent
    # message counts because every handler calls this at once in busy groups.
    add_economy(chat_id, user_id, xp=amount, messages=1)


def add_economy(chat_id: int, user_id: int, coins: int = 0, xp: int = 0, messages: int = 0) -> None:
    """Atomic relative increments. Concurrent commands cannot lose each other's writes."""
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        database.execute(
            "UPDATE economy SET coins = coins + ?, xp = xp + ?, messages = messages + ? WHERE chat_id = ? AND user_id = ?",
            (coins, xp, messages, chat_id, user_id),
        )


def claim_cooldown(chat_id: int, user_id: int, column: str, cooldown_seconds: int, coins: int, xp: int) -> bool:
    """Atomically claim a cooldown-gated reward. True when this call won the claim.

    The guard lives in the UPDATE's WHERE clause, so two racing claims can never
    both pass: the second sees the first's timestamp already applied.
    """
    now = time.time()
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        cursor = database.execute(
            f"UPDATE economy SET coins = coins + ?, xp = xp + ?, {column} = ? "
            f"WHERE chat_id = ? AND user_id = ? AND {column} <= ?",
            (coins, xp, now, chat_id, user_id, now - cooldown_seconds),
        )
        return cursor.rowcount > 0


def spend_coins(chat_id: int, user_id: int, amount: int) -> bool:
    """Atomically debit when (and only when) the balance covers it."""
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))
        cursor = database.execute(
            "UPDATE economy SET coins = coins - ? WHERE chat_id = ? AND user_id = ? AND coins >= ?",
            (amount, chat_id, user_id, amount),
        )
        return cursor.rowcount > 0


def transfer_coins(chat_id: int, sender_id: int, recipient_id: int, amount: int) -> bool:
    """Debit and credit in ONE connection (one transaction). Insufficient funds = no partial move."""
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, sender_id))
        database.execute("INSERT OR IGNORE INTO economy (chat_id, user_id) VALUES (?, ?)", (chat_id, recipient_id))
        cursor = database.execute(
            "UPDATE economy SET coins = coins - ? WHERE chat_id = ? AND user_id = ? AND coins >= ?",
            (amount, chat_id, sender_id, amount),
        )
        if cursor.rowcount == 0:
            return False
        database.execute(
            "UPDATE economy SET coins = coins + ? WHERE chat_id = ? AND user_id = ?",
            (amount, chat_id, recipient_id),
        )
    return True


def level_for_xp(xp: int) -> int:
    return max(1, int(xp ** 0.5) // 5 + 1)


@dataclass
class Track:
    title: str
    url: str
    duration: int = 0
    requester: str = ""


@dataclass
class ChatState:
    queue: list[Track] = field(default_factory=list)
    current: Track | None = None
    history: list[str] = field(default_factory=list)
    worker: asyncio.Task | None = None
    # Set by /skip while a download is running; the worker drops the finished
    # track instead of sending it, so a skip never costs the whole queue.
    skip_requested: bool = False


@dataclass
class GroupState:
    antispam: bool = False
    welcome: bool = False
    warnings: dict[int, int] = field(default_factory=dict)
    recent_messages: dict[int, list[float]] = field(default_factory=dict)
    squid_active: bool = False
    squid_red: bool = False
    squid_task: asyncio.Task | None = None


STATES: dict[int, ChatState] = {}
GROUP_STATES: dict[int, GroupState] = {}
FOCUS_TASKS: dict[tuple[int, int], asyncio.Task] = {}


def state_for(chat_id: int) -> ChatState:
    if chat_id not in STATES:
        STATES[chat_id] = ChatState(queue=load_pending_queue(chat_id), history=load_history(chat_id))
    return STATES[chat_id]


def group_state_for(chat_id: int) -> GroupState:
    if chat_id not in GROUP_STATES:
        antispam_enabled, welcome_enabled, warnings_data = load_group_data(chat_id)
        GROUP_STATES[chat_id] = GroupState(
            antispam=antispam_enabled,
            welcome=welcome_enabled,
            warnings=warnings_data,
        )
    return GROUP_STATES[chat_id]


def is_group(update: Update) -> bool:
    return bool(update.effective_chat and update.effective_chat.type in (ChatType.GROUP, ChatType.SUPERGROUP))


async def require_group_admin(update: Update) -> bool:
    if not is_group(update):
        await update.effective_message.reply_text("🏘️ This command works inside groups only.")
        return False
    member = await update.effective_chat.get_member(update.effective_user.id)
    if member.status not in ("administrator", "creator"):
        await update.effective_message.reply_text("🔐 Only group admins can use this tool.")
        return False
    return True


def replied_user(update: Update):
    reply = update.effective_message.reply_to_message
    return reply.from_user if reply else None


def menu_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("🎵 Music", callback_data="category:music"), InlineKeyboardButton("✨ Discover", callback_data="category:discover")],
        [InlineKeyboardButton("🎮 Games & events", callback_data="category:games"), InlineKeyboardButton("🖼️ Media & info", callback_data="category:media")],
        [InlineKeyboardButton("👤 Profile & economy", callback_data="category:profile"), InlineKeyboardButton("⏱️ Focus & utilities", callback_data="category:utilities")],
        [InlineKeyboardButton("🛡️ Group admin", callback_data="category:admin"), InlineKeyboardButton("🔐 Security & privacy", callback_data="category:security")],
        [InlineKeyboardButton("📁 Files", callback_data="category:files"), InlineKeyboardButton("❔ Help", callback_data="help")],
    ])


def fmt_duration(seconds: int) -> str:
    if not seconds:
        return "unknown length"
    minutes, remainder = divmod(seconds, 60)
    return f"{minutes}:{remainder:02d}"


def clean_title(title: str) -> str:
    return re.sub(r"[\x00-\x1f<>:\"/\\|?*]", "_", title).strip()[:120] or "track"


def api_search(query: str) -> list[Track]:
    params = urlencode({
        "part": "snippet",
        "type": "video",
        "maxResults": MAX_SEARCH_RESULTS,
        "q": query,
        "key": YOUTUBE_API_KEY,
    })
    with urlopen("https://www.googleapis.com/youtube/v3/search?" + params, timeout=15) as response:
        data = json.load(response)
    return [
        Track(
            title=item["snippet"]["title"],
            url="https://www.youtube.com/watch?v=" + item["id"]["videoId"],
        )
        for item in data.get("items", [])
        if item.get("id", {}).get("videoId")
    ]


def public_search(query: str) -> list[Track]:
    options = {"quiet": True, "no_warnings": True, "extract_flat": True, "skip_download": True}
    with yt_dlp.YoutubeDL(options) as downloader:
        data = downloader.extract_info(f"ytsearch{MAX_SEARCH_RESULTS}:{query}", download=False)
    return [
        Track(title=item.get("title", "Untitled"), url=item.get("webpage_url") or item["url"], duration=item.get("duration") or 0)
        for item in (data.get("entries") or [])
        if item.get("url") or item.get("webpage_url")
    ]


async def search_tracks(query: str) -> list[Track]:
    searcher = api_search if YOUTUBE_API_KEY else public_search
    return await asyncio.to_thread(searcher, query)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await update.message.reply_animation(animation=WELCOME_GIF_URL, caption=f"🔥 Heavenly Bot {BOT_VERSION}")
    except Exception as exc:
        LOGGER.warning("Welcome GIF failed: %s", exc)
    await update.message.reply_text(
        f"🔥 <b>Heavenly Bot {BOT_VERSION}</b> 🎵\n\n"
        "Your upgraded music playground is ready. ✨\n"
        "Music, games, images, fonts, and more—pick an option below! 🚀",
        parse_mode="HTML",
    )
    await update.message.reply_text("👇 <b>Choose your vibe:</b>", parse_mode="HTML", reply_markup=menu_keyboard())


help_command = start


async def search(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = context.user_data.pop("forced_search_query", "") or " ".join(context.args).strip()
    if not query:
        await update.message.reply_text("🔎 Tell me what you want to hear!\nExample: /search Drake One Dance")
        return
    await update.message.chat.send_action(ChatAction.TYPING)
    try:
        tracks = await search_tracks(query)
    except Exception as exc:
        LOGGER.warning("Search failed: %s", exc)
        await update.message.reply_text("😵‍💫 Search hit a tiny bump. Check your internet and try again!")
        return
    if not tracks:
        await update.message.reply_text("🕵️‍♂️ I couldn’t find that track. Try another artist or title!")
        return
    context.chat_data["search_results"] = tracks
    for page_start in range(0, len(tracks), 10):
        page_tracks = tracks[page_start:page_start + 10]
        lines = [f"🔎 <b>Results {page_start + 1}-{page_start + len(page_tracks)} of {len(tracks)}:</b>"]
        for offset, track in enumerate(page_tracks):
            index = page_start + offset + 1
            lines.append(f"{index}. {escape(track.title)} ({fmt_duration(track.duration)})")
        lines.append("\n🎧 Tap ▶️ to queue or ⭐ to save a track!")
        result_buttons = [
            [
                InlineKeyboardButton(f"▶️ {page_start + offset + 1}", callback_data=f"pick:{page_start + offset}"),
                InlineKeyboardButton("⭐ Save", callback_data=f"fav:{page_start + offset}"),
            ]
            for offset in range(len(page_tracks))
        ]
        await update.message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(result_buttons))


async def play(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip()
    if not query:
        await update.message.reply_text("▶️ What should I play?\nExample: /play The Weeknd Blinding Lights")
        return
    tracks: list[Track] = context.chat_data.get("search_results", [])
    if query.isdigit() and 1 <= int(query) <= len(tracks):
        track = tracks[int(query) - 1]
    else:
        if len(query) > 500:
            await update.message.reply_text("📝 That request is a little too long. Keep it under 500 characters.")
            return
        await update.message.chat.send_action(ChatAction.TYPING)
        try:
            found = await search_tracks(query) if not query.startswith(("http://", "https://")) else []
        except Exception:
            found = []
        if query.startswith(("http://", "https://")):
            track = Track(title="Requested YouTube track", url=query)
        elif found:
            track = found[0]
        else:
            await update.message.reply_text("😕 I couldn’t find a matching track.")
            return
    position = await enqueue_track(
        update.effective_chat.id,
        track,
        update.effective_user.full_name if update.effective_user else "user",
        context.application,
    )
    if position is None:
        await update.message.reply_text(f"🚦 Your queue is full! The limit is {MAX_QUEUE} tracks.")
        return
    await update.message.reply_text(f"➕ <b>Added to the vibe queue!</b>\n🎵 {escape(track.title)}\n📍 Position: {position}", parse_mode="HTML")


def extract_playlist(url: str) -> tuple[str, list[Track]]:
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    allowed_hosts = {"youtube.com", "www.youtube.com", "m.youtube.com", "music.youtube.com", "youtu.be", "www.youtu.be"}
    if host not in allowed_hosts or not parse_qs(parsed.query).get("list"):
        raise ValueError("Use a YouTube playlist URL that includes a list= ID.")
    options = {
        "quiet": True,
        "no_warnings": True,
        "extract_flat": "in_playlist",
        "skip_download": True,
        "playlistend": MAX_QUEUE,
        "noplaylist": False,
    }
    with yt_dlp.YoutubeDL(options) as downloader:
        data = downloader.extract_info(url, download=False)
    tracks = []
    for entry in data.get("entries") or []:
        if not entry:
            continue
        video_url = entry.get("webpage_url") or entry.get("url")
        if video_url and not video_url.startswith(("http://", "https://")):
            video_url = f"https://www.youtube.com/watch?v={video_url}"
        if video_url:
            tracks.append(Track(
                title=entry.get("title") or "Untitled track",
                url=video_url,
                duration=int(entry.get("duration") or 0),
            ))
    return data.get("title") or "YouTube playlist", tracks


async def playlist_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip()
    if not query:
        await update.effective_message.reply_text("🎼 What kind of playlist should I make? Example: /playlist chill afrobeats")
        return
    state = state_for(update.effective_chat.id)
    available = MAX_QUEUE - len(state.queue)
    if available <= 0:
        await update.effective_message.reply_text(f"🚦 The queue is full ({MAX_QUEUE} tracks). Clear or play some tracks first.")
        return
    if query.startswith(("https://", "http://")):
        try:
            title, tracks = await asyncio.to_thread(extract_playlist, query)
        except Exception as exc:
            LOGGER.warning("Playlist extraction failed: %s", exc)
            await update.effective_message.reply_text("😕 I couldn’t read that playlist link. Or use keywords, like /playlist chill afrobeats.")
            return
    else:
        try:
            tracks = await search_tracks(query)
        except Exception as exc:
            LOGGER.warning("Playlist keyword search failed: %s", exc)
            await update.effective_message.reply_text("😕 Playlist search failed. Check your internet and try again.")
            return
        title = f"{query} mix"
    if not tracks:
        await update.effective_message.reply_text("📭 That playlist has no available tracks.")
        return
    added = []
    for track in tracks[:available]:
        position = await enqueue_track(
            update.effective_chat.id,
            track,
            update.effective_user.full_name if update.effective_user else "user",
            context.application,
        )
        if position is None:
            break
        added.append(track.title)
    await update.effective_message.reply_text(
        f"🎶 Added {len(added)} track(s) for <b>{escape(title)}</b> to the queue.\n"
        + "\n".join(f"{index}. {escape(name)}" for index, name in enumerate(added, 1)),
        parse_mode="HTML",
    )


async def mood_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    moods = {
        "happy": "feel good pop hits",
        "chill": "chill relaxing music",
        "sad": "soft emotional songs",
        "focus": "instrumental focus music",
        "hype": "high energy workout music",
        "sleep": "calm ambient sleep music",
        "romantic": "romantic love songs",
    }
    mood = " ".join(context.args).strip().lower()
    if mood not in moods:
        await update.effective_message.reply_text("🌈 Choose a mood: happy, chill, sad, focus, hype, sleep, or romantic. Example: /mood chill")
        return
    context.user_data["forced_search_query"] = moods[mood]
    await search(update, context)


async def randomsong_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    seeds = ["popular new music", "classic soul hits", "afrobeats hits", "indie pop mix", "90s dance hits", "lofi beats"]
    context.user_data["forced_search_query"] = random.choice(seeds)
    await search(update, context)


async def discover_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    seed = " ".join(context.args).strip()
    if not seed:
        favorites = load_favorites(update.effective_chat.id, update.effective_user.id)
        if favorites:
            seed = f"music similar to {favorites[0].title}"
        else:
            try:
                with sqlite3.connect(DATABASE_PATH) as database:
                    row = database.execute("SELECT title FROM chat_history WHERE chat_id=? ORDER BY played_at DESC LIMIT 1", (update.effective_chat.id,)).fetchone()
                seed = f"songs similar to {row[0]}" if row else "new popular music mix"
            except sqlite3.Error:
                seed = "new popular music mix"
    context.user_data["forced_search_query"] = seed if seed.lower().startswith(("music similar", "songs similar")) else f"songs similar to {seed}"
    await search(update, context)


async def focus_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    minutes = int(context.args[0]) if context.args and context.args[0].isdigit() else 25
    if not 1 <= minutes <= 120:
        await update.effective_message.reply_text("⏳ Choose a focus session from 1 to 120 minutes.")
        return
    key = (update.effective_chat.id, update.effective_user.id)
    running = FOCUS_TASKS.get(key)
    if running and not running.done():
        await update.effective_message.reply_text("⏳ You already have a focus session running. Use /stopfocus to end it.")
        return
    await update.effective_message.reply_text(f"🧠 Focus session started for {minutes} minutes. I’ll let you know when it’s done. Use /stopfocus to cancel.")

    async def finish_focus() -> None:
        try:
            await asyncio.sleep(minutes * 60)
            add_economy(key[0], key[1], coins=20, xp=15)
            await context.bot.send_message(key[0], f"🎉 Focus session complete, {update.effective_user.mention_html()}! You earned 20 coins and 15 XP.", parse_mode="HTML")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            LOGGER.warning("Focus session completion failed: %s", exc)
        finally:
            FOCUS_TASKS.pop(key, None)

    FOCUS_TASKS[key] = asyncio.create_task(finish_focus())


async def stopfocus_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    key = (update.effective_chat.id, update.effective_user.id)
    task = FOCUS_TASKS.pop(key, None)
    if task and not task.done():
        task.cancel()
        await update.effective_message.reply_text("🛑 Focus session cancelled. No reward this time.")
    else:
        await update.effective_message.reply_text("There isn’t a focus session running.")


async def wrapped_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with sqlite3.connect(DATABASE_PATH) as database:
        total = database.execute("SELECT COUNT(*) FROM chat_history WHERE chat_id=?", (update.effective_chat.id,)).fetchone()[0]
        top = database.execute("SELECT title, COUNT(*) AS plays FROM chat_history WHERE chat_id=? GROUP BY title ORDER BY plays DESC, MAX(played_at) DESC LIMIT 5", (update.effective_chat.id,)).fetchall()
    if not total:
        await update.effective_message.reply_text("📻 Your listening recap is waiting for the first track. Play some music, then try /wrapped again.")
        return
    lines = [f"✨ <b>Your chat listening recap</b>\n🎶 Tracks played: {total}"]
    lines.extend(f"{index}. {escape(title)} — {plays} play(s)" for index, (title, plays) in enumerate(top, 1))
    await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")


async def timer_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("⏱️ Usage: /timer <seconds> (maximum 3600)")
        return
    seconds = int(context.args[0])
    if not 1 <= seconds <= 3600:
        await update.effective_message.reply_text("Choose a timer from 1 to 3600 seconds.")
        return
    await update.effective_message.reply_text(f"⏱️ Timer set for {seconds} seconds.")
    async def ring_timer() -> None:
        await asyncio.sleep(seconds)
        try:
            await context.bot.send_message(update.effective_chat.id, f"⏰ {update.effective_user.mention_html()}, your timer is up!", parse_mode="HTML")
        except Exception as exc:
            LOGGER.warning("Timer delivery failed: %s", exc)
    asyncio.create_task(ring_timer())


async def remind_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if len(context.args) < 2:
        await update.effective_message.reply_text("⏰ Usage: /remind <time, e.g. 10m> <message>")
        return
    delay = parse_duration(context.args[0], 0)
    if delay <= 0:
        await update.effective_message.reply_text("Use a time such as 30s, 10m, 2h, or 1d.")
        return
    reminder = " ".join(context.args[1:])[:800]
    await update.effective_message.reply_text(f"⏰ I’ll remind you in {context.args[0]}.")
    async def send_reminder() -> None:
        await asyncio.sleep(delay)
        try:
            await context.bot.send_message(update.effective_chat.id, f"⏰ Reminder for {update.effective_user.mention_html()}: {escape(reminder)}", parse_mode="HTML")
        except Exception as exc:
            LOGGER.warning("Reminder delivery failed: %s", exc)
    asyncio.create_task(send_reminder())


async def poll_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    raw = " ".join(context.args)
    parts = [part.strip() for part in raw.split("|") if part.strip()]
    if len(parts) < 3 or len(parts[1:]) > 10:
        await update.effective_message.reply_text("📊 Usage: /poll Question? | Option 1 | Option 2 (up to 10 options)")
        return
    try:
        await context.bot.send_poll(update.effective_chat.id, question=parts[0][:300], options=[option[:100] for option in parts[1:]], is_anonymous=False)
    except Exception as exc:
        LOGGER.warning("Poll creation failed: %s", exc)
        await update.effective_message.reply_text("I couldn’t create that poll here. Try a group chat with at least two options.")


async def profile_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    user_id, chat_id = update.effective_user.id, update.effective_chat.id
    try:
        with sqlite3.connect(DATABASE_PATH) as database:
            row = database.execute("SELECT nickname, emoji, color FROM local_users WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()
            economy = database.execute("SELECT coins, xp FROM economy WHERE chat_id=? AND user_id=?", (chat_id, user_id)).fetchone()
        nickname, badge, color = row if row else ("", "✨", "blue")
        coins, xp = economy if economy else (0, 0)
        await update.effective_message.reply_text(f"👤 <b>{escape(nickname or update.effective_user.full_name)}</b>\n{badge} Theme: {escape(color)}\n💰 Coins: {coins}\n✨ XP: {xp}", parse_mode="HTML")
    except sqlite3.Error as exc:
        LOGGER.warning("Profile lookup failed: %s", exc)
        await update.effective_message.reply_text("👤 Profile is ready. Use /setnickname and /setemoji to customize it.")


async def toptracks_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        with sqlite3.connect(DATABASE_PATH) as database:
            rows = database.execute("SELECT title, COUNT(*) AS plays FROM chat_history WHERE chat_id=? GROUP BY title ORDER BY plays DESC, MAX(played_at) DESC LIMIT 10", (update.effective_chat.id,)).fetchall()
    except sqlite3.Error as exc:
        LOGGER.warning("Top tracks lookup failed: %s", exc)
        rows = []
    if not rows:
        await update.effective_message.reply_text("🏆 No tracks played in this chat yet.")
        return
    lines = ["🏆 <b>Top tracks in this chat</b>"]
    lines.extend(f"{index}. {escape(title)} — {plays} play(s)" for index, (title, plays) in enumerate(rows, 1))
    await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML")


async def lyrics_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip()
    replied = update.effective_message.reply_to_message
    queries = [query] if query else []
    if not query and replied:
        audio = replied.audio
        if audio:
            # Telegram audio metadata is more reliable than the uploaded file
            # name, which often contains IDs and encoding suffixes.
            if audio.performer and audio.title:
                queries.append(f"{audio.performer} {audio.title}")
            if audio.title:
                queries.append(audio.title)
            if audio.performer:
                queries.append(audio.performer)
        fallback = replied.caption or replied.text or ""
        if fallback:
            queries.append(fallback.strip())
    queries = list(dict.fromkeys(value.strip() for value in queries if value and value.strip()))
    if not queries:
        await update.effective_message.reply_text("🎤 Search with /lyrics Adele Hello, or reply to a song/audio message with /lyrics.")
        return

    def get_json(url: str) -> dict[str, Any]:
        request = Request(url, headers={"User-Agent": "HeavenlyBot/4.0 (Telegram music bot)"})
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    try:
        matches_by_id = {}
        for term in queries:
            try:
                suggestions = await asyncio.to_thread(get_json, "https://api.lyrics.ovh/suggest/" + url_quote(term, safe=""))
                for match in suggestions.get("data") or []:
                    artist_name = (match.get("artist") or {}).get("name", "")
                    song_title = match.get("title", "")
                    if artist_name and song_title:
                        matches_by_id[(artist_name, song_title)] = match
            except Exception as exc:
                LOGGER.debug("Lyrics suggestion failed for %r: %s", term, exc)
        if not matches_by_id:
            await update.effective_message.reply_text("🔎 I couldn’t find a song matching those keywords. Try /lyrics Artist Song Title.")
            return

        def match_score(item: tuple[str, str]) -> int:
            artist_name, song_title = item
            combined = f"{artist_name} {song_title}".casefold()
            tokens = set(re.findall(r"[a-z0-9]+", " ".join(queries).casefold()))
            overlap = sum(token in set(re.findall(r"[a-z0-9]+", combined)) for token in tokens)
            return overlap * 10 + (20 if song_title.casefold() in " ".join(queries).casefold() else 0)

        candidates = sorted(matches_by_id, key=match_score, reverse=True)[:8]
        selected = None
        lyrics = ""
        for artist, title in candidates:
            try:
                payload = await asyncio.to_thread(get_json, "https://api.lyrics.ovh/v1/" + url_quote(artist, safe="") + "/" + url_quote(title, safe=""))
                lyrics = (payload.get("lyrics") or "").strip()
                if lyrics:
                    selected = (artist, title)
                    break
            except Exception as exc:
                LOGGER.debug("Lyrics fetch failed for %s - %s: %s", artist, title, exc)
        if not lyrics or not selected:
            await update.effective_message.reply_text("🎤 I found matching songs, but lyrics are unavailable for those results. Try adding the artist name.")
            return
        artist, title = selected
        excerpt = lyrics[:3500].strip()
        if len(lyrics) > len(excerpt):
            excerpt += "\n\n… (lyrics shortened to fit Telegram)"
        await update.effective_message.reply_text(
            f"🎤 <b>{escape(title)} — {escape(artist)}</b>\n\n{escape(excerpt)}\n\nSource: lyrics.ovh",
            parse_mode="HTML",
            disable_web_page_preview=True,
        )
    except Exception as exc:
        LOGGER.warning("Lyrics lookup failed for %r: %s", query, exc)
        await update.effective_message.reply_text("😕 Lyrics search is temporarily unavailable. Try another song or try again later.")


async def enqueue_track(chat_id: int, track: Track, requester: str, application: Application) -> int | None:
    track.requester = requester
    chat_state = state_for(chat_id)
    if len(chat_state.queue) >= MAX_QUEUE:
        return None
    chat_state.queue.append(track)
    save_queue(chat_id, chat_state.queue)
    if chat_state.worker is None or chat_state.worker.done():
        chat_state.worker = asyncio.create_task(playback_worker(chat_id, application))
    return len(chat_state.queue)


async def download_audio(track: Track) -> tuple[Path, dict[str, Any]]:
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    output_template = str(DOWNLOAD_DIR / "%(_id)s-%(title)s.%(ext)s")
    options: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": output_template,
        "noplaylist": True,
        "quiet": True,
        "no_warnings": True,
        "restrictfilenames": True,
        "max_filesize": 50 * 1024 * 1024,
        "postprocessors": [
            {"key": "FFmpegExtractAudio", "preferredcodec": "mp3", "preferredquality": "128"},
            {"key": "FFmpegMetadata"},
        ],
    }
    def fetch() -> tuple[Path, dict[str, Any]]:
        with yt_dlp.YoutubeDL(options) as downloader:
            info = downloader.extract_info(track.url, download=True)
            prepared = Path(downloader.prepare_filename(info)).with_suffix(".mp3")
            return prepared, info
    return await asyncio.to_thread(fetch)


async def playback_worker(chat_id: int, application: Application) -> None:
    chat_state = state_for(chat_id)
    while chat_state.queue:
        track = chat_state.queue.pop(0)
        save_queue(chat_id, chat_state.queue)
        chat_state.current = track
        chat_state.skip_requested = False
        path = None
        try:
            await application.bot.send_message(chat_id, f"✨ Loading your vibe…\n🎵 {track.title}")
            path, info = await download_audio(track)
            duration = int(info.get("duration") or track.duration or 0)
            if duration > MAX_DURATION:
                raise ValueError(f"Track is longer than the {MAX_DURATION // 60}-minute limit")
            # A /skip pressed while the download ran takes effect here: the track
            # was fetched, so just drop it instead of playing it.
            if chat_state.skip_requested:
                await application.bot.send_message(chat_id, f"⏭️ Skipped {info.get('title', track.title)}.")
                continue
            with path.open("rb") as audio_file:
                title = info.get("title", track.title)
                performer = info.get("artist") or info.get("uploader") or "Unknown artist"
                album = info.get("album") or "YouTube"
                audio_args = {
                    "chat_id": chat_id,
                    "audio": audio_file,
                    "title": title,
                    "performer": performer,
                    "duration": duration or None,
                    "caption": f"🎶 {title}\n👤 {performer}\n💿 {album}",
                }
                thumbnail = info.get("thumbnail")
                if thumbnail:
                    audio_args["thumbnail"] = thumbnail
                try:
                    await application.bot.send_audio(**audio_args)
                except Exception:
                    audio_args.pop("thumbnail", None)
                    audio_file.seek(0)
                    await application.bot.send_audio(**audio_args)
            played_title = info.get("title", track.title)
            chat_state.history.insert(0, played_title)
            save_history(chat_id, played_title)
            try:
                path.unlink()
            except OSError:
                pass
        except Exception as exc:
            LOGGER.warning("Playback failed for %s: %s", track.url, exc)
            await application.bot.send_message(chat_id, f"💥 I couldn’t load that track. Try another one!\n<i>{exc}</i>", parse_mode="HTML")
        finally:
            if path is not None:
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    LOGGER.warning("Could not remove temporary track %s: %s", path, exc)
            chat_state.current = None
    chat_state.worker = None


async def restore_pending_queues(application: Application) -> None:
    for chat_id in load_pending_chat_ids():
        chat_state = state_for(chat_id)
        if chat_state.queue and (chat_state.worker is None or chat_state.worker.done()):
            chat_state.worker = asyncio.create_task(playback_worker(chat_id, application))


async def queue_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_state = state_for(update.effective_chat.id)
    if not chat_state.queue and not chat_state.current:
        await update.message.reply_text("📭 Your queue is empty. Add some music with /search!")
        return
    lines = [f"🎶 <b>Now playing:</b> {escape(chat_state.current.title)}" if chat_state.current else "⏸️ Nothing is playing right now"]
    lines.extend(f"{index}. {escape(track.title)}" for index, track in enumerate(chat_state.queue, 1))
    await update.message.reply_text("\n".join(lines), parse_mode="HTML")


async def now_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    current = state_for(update.effective_chat.id).current
    await update.message.reply_text(f"🎶 <b>Now playing:</b> {escape(current.title)}" if current else "⏸️ Nothing is playing right now.", parse_mode="HTML")


async def skip(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_state = state_for(update.effective_chat.id)
    if chat_state.current is None:
        await update.message.reply_text("Nothing is playing.")
        return
    # The yt-dlp download itself cannot be aborted mid-flight, so the skip lands
    # when the load finishes: the track is dropped and the queue keeps playing.
    chat_state.skip_requested = True
    await update.message.reply_text("⏭️ Skipping as soon as the current track finishes loading. The queue stays intact.")


async def clear(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if context.args:
        await clear_note_command(update, context)
        return
    chat_state = state_for(update.effective_chat.id)
    chat_state.queue.clear()
    save_queue(update.effective_chat.id, chat_state.queue)
    await update.message.reply_text("🧹 Queue cleared.")


async def shuffle(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_state = state_for(update.effective_chat.id)
    random.shuffle(chat_state.queue)
    save_queue(update.effective_chat.id, chat_state.queue)
    await update.message.reply_text("🔀 Queue shuffled." if chat_state.queue else "Queue is empty.")


async def remove(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or not context.args[0].isdigit():
        await update.message.reply_text("Usage: /remove <queue number>")
        return
    position = int(context.args[0]) - 1
    chat_state = state_for(update.effective_chat.id)
    if position < 0 or position >= len(chat_state.queue):
        await update.message.reply_text("That queue number does not exist.")
        return
    removed = chat_state.queue.pop(position)
    save_queue(update.effective_chat.id, chat_state.queue)
    await update.message.reply_text(f"➖ Removed from the queue:\n🎵 {removed.title}")


QUOTES = [
    ("The future depends on what you do today.", "Mahatma Gandhi"),
    ("Great things are done by a series of small things brought together.", "Vincent van Gogh"),
    ("It always seems impossible until it’s done.", "Nelson Mandela"),
    ("Believe you can and you’re halfway there.", "Theodore Roosevelt"),
    ("Stay hungry, stay foolish.", "Steve Jobs"),
    ("The secret of getting ahead is getting started.", "Mark Twain"),
    ("Act as if what you do makes a difference. It does.", "William James"),
    ("Small steps still move you forward.", "Heavenly Bot"),
    ("Your pace is valid; keep moving.", "Heavenly Bot"),
    ("Make today a little brighter than yesterday.", "Heavenly Bot"),
    ("A calm mind can find a clear path.", "Heavenly Bot"),
    ("Progress begins with one honest attempt.", "Heavenly Bot"),
    ("You do not need perfect conditions to begin.", "Heavenly Bot"),
    ("Kindness is strength in a quiet form.", "Heavenly Bot"),
    ("Keep your focus gentle and your goals strong.", "Heavenly Bot"),
    ("Every skill starts as something unfamiliar.", "Heavenly Bot"),
    ("Hope is a direction, not just a feeling.", "Heavenly Bot"),
    ("A fresh start can happen on an ordinary day.", "Heavenly Bot"),
    ("Your effort counts even when nobody sees it.", "Heavenly Bot"),
    ("Choose consistency over intensity.", "Heavenly Bot"),
    ("The next step is often smaller than you think.", "Heavenly Bot"),
    ("Rest is part of the journey, not a failure.", "Heavenly Bot"),
    ("Curiosity turns obstacles into questions.", "Heavenly Bot"),
    ("Good days are built from small good choices.", "Heavenly Bot"),
    ("Be proud of the courage it took to continue.", "Heavenly Bot"),
    ("A patient heart can outlast a difficult season.", "Heavenly Bot"),
    ("Listen carefully; wisdom often speaks softly.", "Heavenly Bot"),
    ("You can learn without judging where you started.", "Heavenly Bot"),
    ("A setback is information, not an identity.", "Heavenly Bot"),
    ("Let your actions introduce your intentions.", "Heavenly Bot"),
    ("Make room for better ideas to arrive.", "Heavenly Bot"),
    ("The work becomes lighter when shared with care.", "Heavenly Bot"),
    ("One brave question can open a new door.", "Heavenly Bot"),
    ("You are allowed to change your plan.", "Heavenly Bot"),
    ("Simple habits create surprising results.", "Heavenly Bot"),
    ("Protect your peace and pursue your purpose.", "Heavenly Bot"),
    ("A thoughtful pause can prevent a rushed mistake.", "Heavenly Bot"),
    ("Celebrate the version of you that kept trying.", "Heavenly Bot"),
    ("Strong roots grow in quiet seasons.", "Heavenly Bot"),
    ("The best time to improve is the moment you notice.", "Heavenly Bot"),
    ("Your voice matters, especially when it is kind.", "Heavenly Bot"),
    ("Direction matters more than speed.", "Heavenly Bot"),
    ("A clear boundary can protect a good relationship.", "Heavenly Bot"),
    ("Keep learning; your future self is listening.", "Heavenly Bot"),
    ("You can be a beginner and still belong.", "Heavenly Bot"),
    ("A little discipline creates a lot of freedom.", "Heavenly Bot"),
    ("Do what you can with what you have today.", "Heavenly Bot"),
    ("The quiet work is still meaningful work.", "Heavenly Bot"),
    ("You are more adaptable than yesterday proved.", "Heavenly Bot"),
    ("Let mistakes teach you without defining you.", "Heavenly Bot"),
    ("A generous spirit makes every room warmer.", "Heavenly Bot"),
    ("Keep your standards high and your self-talk kind.", "Heavenly Bot"),
    ("A goal becomes real when it gets a next action.", "Heavenly Bot"),
    ("Your attention is one of your greatest resources.", "Heavenly Bot"),
    ("The answer can arrive after the pressure leaves.", "Heavenly Bot"),
    ("Choose the response that keeps your future open.", "Heavenly Bot"),
    ("A meaningful life is made of meaningful moments.", "Heavenly Bot"),
    ("You can move forward without having every answer.", "Heavenly Bot"),
    ("Confidence grows through evidence, one attempt at a time.", "Heavenly Bot"),
    ("Your best may look different each day.", "Heavenly Bot"),
    ("A thoughtful plan is a gift to your future self.", "Heavenly Bot"),
    ("Good questions are already a form of progress.", "Heavenly Bot"),
    ("Let patience do work that force cannot.", "Heavenly Bot"),
    ("You can make space for joy while solving problems.", "Heavenly Bot"),
    ("An open mind finds more than one way forward.", "Heavenly Bot"),
    ("Your boundaries teach others how to care for you.", "Heavenly Bot"),
    ("The habit of beginning is a powerful habit.", "Heavenly Bot"),
    ("You do not have to rush what deserves care.", "Heavenly Bot"),
    ("A little order can create a lot of calm.", "Heavenly Bot"),
    ("Your attention can turn an ordinary moment meaningful.", "Heavenly Bot"),
    ("Keep the lesson and release the shame.", "Heavenly Bot"),
    ("You can ask for help and remain strong.", "Heavenly Bot"),
    ("A sincere effort is never wasted learning.", "Heavenly Bot"),
    ("Your future is built from choices, not predictions.", "Heavenly Bot"),
    ("A peaceful answer is still a powerful answer.", "Heavenly Bot"),
    ("Make progress easy to repeat.", "Heavenly Bot"),
    ("You can take up space without taking it from others.", "Heavenly Bot"),
    ("A good idea grows when you give it practice.", "Heavenly Bot"),
    ("Every day offers one small chance to begin again.", "Heavenly Bot"),
    ("Be loyal to the life you are building.", "Heavenly Bot"),
    ("Your values are a compass when plans change.", "Heavenly Bot"),
    ("A little courage can interrupt a long fear.", "Heavenly Bot"),
    ("You can be proud without being finished.", "Heavenly Bot"),
    ("Keep your promises to yourself realistic and kind.", "Heavenly Bot"),
    ("A clear mind begins with one honest breath.", "Heavenly Bot"),
    ("You are allowed to outgrow old expectations.", "Heavenly Bot"),
    ("The right people will respect your growth.", "Heavenly Bot"),
    ("A better routine can begin with one better choice.", "Heavenly Bot"),
    ("Your story is still being written.", "Heavenly Bot"),
    ("Let your curiosity be louder than your doubt.", "Heavenly Bot"),
    ("A calm yes and a calm no are both powerful.", "Heavenly Bot"),
    ("You can create momentum by making one decision.", "Heavenly Bot"),
    ("There is strength in starting over wisely.", "Heavenly Bot"),
    ("Make room for the unexpected good.", "Heavenly Bot"),
    ("A patient plan beats a hurried promise.", "Heavenly Bot"),
    ("Your effort is proof that you care.", "Heavenly Bot"),
    ("Keep choosing what helps you grow.", "Heavenly Bot"),
    ("You can be gentle and determined at once.", "Heavenly Bot"),
    ("A small act of care can change someone’s day.", "Heavenly Bot"),
    ("Your next chapter does not need your old limits.", "Heavenly Bot"),
    ("Make your standards a guide, not a weapon.", "Heavenly Bot"),
    ("The most useful comparison is with your past self.", "Heavenly Bot"),
    ("You have survived every difficult day before this one.", "Heavenly Bot"),
    ("A focused hour can change the shape of a week.", "Heavenly Bot"),
    ("Choose progress that leaves room for living.", "Heavenly Bot"),
    ("Your kindness can be brave and boundaried.", "Heavenly Bot"),
    ("Keep going, but remember to breathe.", "Heavenly Bot"),
    ("A new perspective can be a new beginning.", "Heavenly Bot"),
    ("You are capable of more thoughtful choices.", "Heavenly Bot"),
    ("Let your consistency introduce your confidence.", "Heavenly Bot"),
    ("A good life is assembled one moment at a time.", "Heavenly Bot"),
    ("You can make today useful without making it perfect.", "Heavenly Bot"),
    ("Keep your heart open and your standards clear.", "Heavenly Bot"),
    ("The smallest honest step still points forward.", "Heavenly Bot"),
    ("Your courage may be quieter than you expected.", "Heavenly Bot"),
    ("Make something good from the time you have.", "Heavenly Bot"),
    ("You are not behind; you are becoming.", "Heavenly Bot"),
    ("A hopeful choice can be practical too.", "Heavenly Bot"),
    ("Keep building what you want to return to.", "Heavenly Bot"),
    ("Your growth deserves patience.", "Heavenly Bot"),
    ("Be present for the progress you once wished for.", "Heavenly Bot"),
    ("A steady heart can carry a changing life.", "Heavenly Bot"),
    ("You can choose a kinder interpretation.", "Heavenly Bot"),
    ("Make the next right thing small enough to do.", "Heavenly Bot"),
    ("Your future self will thank you for beginning.", "Heavenly Bot"),
]
MAX_MEDIA_BYTES = 15 * 1024 * 1024


async def quote_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    quote_text, author = random.choice(QUOTES)
    await update.effective_message.reply_text(f"💭 <i>“{quote_text}”</i>\n— <b>{author}</b>", parse_mode="HTML")


async def favorite_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("⭐ Search first, then use /favorite <result number>.")
        return
    results: list[Track] = context.chat_data.get("search_results", [])
    position = int(context.args[0]) - 1
    if position < 0 or position >= len(results):
        await update.effective_message.reply_text("⭐ That search result is not available. Run /search again.")
        return
    track = results[position]
    save_favorite(update.effective_chat.id, update.effective_user.id, track)
    await update.effective_message.reply_text(f"⭐ Saved to favorites:\n🎵 {track.title}")


async def favorites_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    favorites = load_favorites(update.effective_chat.id, update.effective_user.id)
    if not favorites:
        await update.effective_message.reply_text("⭐ Your favorites are empty. Save tracks from /search!")
        return
    lines = ["⭐ <b>Your favorites:</b>"]
    buttons = []
    for index, track in enumerate(favorites, 1):
        lines.append(f"{index}. {escape(track.title)}")
        buttons.append([
            InlineKeyboardButton(f"▶️ {index}", callback_data=f"favplay:{index - 1}"),
            InlineKeyboardButton("🗑️", callback_data=f"favdel:{index - 1}"),
        ])
    await update.effective_message.reply_text("\n".join(lines), parse_mode="HTML", reply_markup=InlineKeyboardMarkup(buttons))


async def unfavorite_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not context.args or not context.args[0].isdigit():
        await update.effective_message.reply_text("🗑️ Usage: /unfavorite <favorite number>")
        return
    removed = delete_favorite(update.effective_chat.id, update.effective_user.id, int(context.args[0]) - 1)
    await update.effective_message.reply_text(f"🗑️ Removed from favorites: {removed.title}" if removed else "🤔 That favorite does not exist.")


async def download_media(url: str) -> Path:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Please provide a direct http:// or https:// media URL.")

    def fetch() -> Path:
        with urlopen(url, timeout=30) as response:
            content_type = response.headers.get_content_type()
            suffix = guess_extension(content_type) or Path(parsed.path).suffix[:8] or ".bin"
            data = response.read(MAX_MEDIA_BYTES + 1)
        if len(data) > MAX_MEDIA_BYTES:
            raise ValueError("That file is larger than the 15 MB limit.")
        temporary = tempfile.NamedTemporaryFile(delete=False, suffix=suffix, dir=str(DOWNLOAD_DIR))
        try:
            temporary.write(data)
            return Path(temporary.name)
        finally:
            temporary.close()

    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    return await asyncio.to_thread(fetch)


def search_commons_media(query: str, media_type: str) -> list[tuple[str, str, int, int]]:
    params = urlencode({
        "action": "query",
        "generator": "search",
        "gsrsearch": query,
        "gsrnamespace": 6,
        "gsrlimit": 20,
        "prop": "imageinfo",
        # Width and height are included by imageinfo; `dimensions` is not a
        # valid iiprop value and can make Commons reject the whole search.
        "iiprop": "url|mime|size",
        "iiurlwidth": 1080,
        "format": "json",
        "formatversion": 2,
    })
    request = Request(
        "https://commons.wikimedia.org/w/api.php?" + params,
        headers={"User-Agent": "HeavenlyBot/4.0 (media search)"},
    )
    with urlopen(request, timeout=20) as response:
        data = json.load(response)
    candidates = []
    for page in data.get("query", {}).get("pages", []):
        info = (page.get("imageinfo") or [{}])[0]
        mime = info.get("mime", "")
        image_url = (info.get("url") if media_type == "gif" else info.get("thumburl")) or info.get("url")
        width = int(info.get("thumbwidth") or info.get("width") or 0)
        height = int(info.get("thumbheight") or info.get("height") or 0)
        if not image_url or not mime.startswith("image/"):
            continue
        # Use only source/thumbnail sizes from 480p through 1080p equivalent.
        if min(width, height) < 480 or max(width, height) > 1920:
            continue
        if media_type == "gif" and mime == "image/gif":
            candidates.append((image_url, page.get("title", query).replace("File:", ""), width, height))
        if media_type == "image" and mime not in ("image/svg+xml", "image/gif"):
            candidates.append((image_url, page.get("title", query).replace("File:", ""), width, height))
    return candidates


def search_openverse_media(query: str, media_type: str) -> list[tuple[str, str, int, int]]:
    params = urlencode({"q": query, "page_size": 30, "mature": "false", "size": "large"})
    with urlopen(Request("https://api.openverse.org/v1/images/?" + params, headers={"User-Agent": "HeavenlyBot/4.0"}), timeout=20) as response:
        data = json.load(response)
    candidates = []
    for item in data.get("results", []):
        file_type = (item.get("filetype") or "").lower()
        image_url = item.get("url")
        if not image_url:
            continue
        width, height = int(item.get("width") or 0), int(item.get("height") or 0)
        if min(width, height) < 480:
            continue
        if media_type == "gif" and (file_type == "gif" or image_url.lower().split("?")[0].endswith(".gif")):
            # Animated originals are needed for /gif; cap extreme sizes to
            # keep downloads practical while allowing 1080p landscape/portrait.
            if max(width, height) > 1920:
                continue
            candidates.append((image_url, item.get("title") or query, width, height))
        if media_type == "image" and file_type != "svg":
            # Prefer Openverse's quality thumbnail over its often huge original.
            # The thumbnail service provides at least 600px on the long edge.
            thumbnail_url = item.get("thumbnail") or image_url
            candidates.append((thumbnail_url, item.get("title") or query, width, height))
    return candidates


async def media_search_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = " ".join(context.args).strip()
    command = update.effective_message.text.split()[0].split("@")[0].lower()
    media_type = "gif" if command == "/gif" else "image"
    if not query:
        await update.effective_message.reply_text(f"{'🎞️' if media_type == 'gif' else '🖼️'} What should I search for?\nExample: /{media_type} Tokyo skyline")
        return
    path = None
    failures = []
    try:
        await update.effective_message.reply_text(f"🔍 Searching the web for a high-quality {media_type}…")
        candidates = []
        for provider in (search_commons_media, search_openverse_media):
            try:
                candidates.extend(await asyncio.to_thread(provider, query, media_type))
            except Exception as exc:
                failures.append(f"{provider.__name__}: {exc}")
        # Both sources are queried before selection. Prefer the largest usable
        # result up to 1080p, then try every candidate until Telegram accepts it.
        candidates.sort(key=lambda result: (min(result[2], result[3]), result[2] * result[3]), reverse=True)
        for media_url, title, width, height in candidates[:20]:
            try:
                path = await download_media(media_url)
                with path.open("rb") as media_file:
                    if media_type == "gif":
                        # Telegram animations accept GIF or MPEG-4. Providers may
                        # label a thumbnail as JPEG, so reject those as unsuitable.
                        if path.suffix.lower() not in (".gif", ".mp4", ".m4v"):
                            raise ValueError("Result is not an animation file")
                        await update.effective_message.reply_animation(animation=media_file, caption=f"🎞️ {title[:900]}")
                    else:
                        await update.effective_message.reply_photo(photo=media_file, caption=f"🖼️ {title[:900]}")
                return
            except Exception as exc:
                failures.append(f"{media_url}: {exc}")
                if path:
                    try:
                        path.unlink()
                    except OSError:
                        pass
                    path = None
        if not candidates:
            raise LookupError("No matching media found from the available public sources")
        raise LookupError("Found results, but Telegram rejected all candidate files")
    except Exception as exc:
        LOGGER.warning("%s search failed: %s; recent failures: %s", media_type, exc, failures[-4:])
        await update.effective_message.reply_text(f"😕 I couldn’t find a Telegram-compatible {media_type} for that search. Try a different keyword.")
    finally:
        if path:
            try:
                path.unlink()
            except OSError:
                pass


async def media_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    media_url = " ".join(context.args).strip()
    media_type = "gif" if update.effective_message.text.lower().startswith("/gif") else "image"
    emoji = "🖼️" if media_type == "image" else "🎞️"
    extension = "jpg" if media_type == "image" else "gif"
    if not media_url:
        await update.effective_message.reply_text(f"{emoji} Send a direct media URL.\nExample: /{media_type} https://example.com/file.{extension}")
        return
    path = None
    try:
        await update.effective_message.reply_text(f"📥 Downloading your {media_type}…")
        path = await download_media(media_url)
        with path.open("rb") as media_file:
            if media_type == "gif":
                await update.effective_message.reply_animation(animation=media_file, caption="🎞️ Delivered!")
            else:
                await update.effective_message.reply_photo(photo=media_file, caption="🖼️ Delivered!")
    except Exception as exc:
        await update.effective_message.reply_text(f"😕 I couldn’t download that file.\n{exc}")
    finally:
        if path:
            try:
                path.unlink()
            except OSError:
                pass


async def wiki_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    topic = " ".join(context.args).strip()
    if not topic:
        await update.effective_message.reply_text("📚 What should I look up?\nExample: /wiki Solar System")
        return

    def fetch_summary() -> dict[str, Any]:
        headers = {"User-Agent": "HeavenlyBot/1.0 (Telegram music bot)"}
        search_params = urlencode({
            "action": "query",
            "list": "search",
            "srsearch": topic,
            "srlimit": 1,
            "format": "json",
            "utf8": 1,
        })
        with urlopen(Request("https://en.wikipedia.org/w/api.php?" + search_params, headers=headers), timeout=15) as response:
            search_data = json.load(response)
        results = search_data.get("query", {}).get("search", [])
        if not results:
            raise LookupError("No article found")
        title = results[0]["title"]
        page_params = urlencode({
            "action": "query",
            "prop": "extracts|info",
            "exintro": 1,
            "explaintext": 1,
            "inprop": "url",
            "titles": title,
            "format": "json",
            "formatversion": 2,
        })
        with urlopen(Request("https://en.wikipedia.org/w/api.php?" + page_params, headers=headers), timeout=15) as response:
            page_data = json.load(response)
        page = page_data.get("query", {}).get("pages", [{}])[0]
        if page.get("missing"):
            raise LookupError("Article missing")
        return {
            "title": page.get("title", title),
            "extract": page.get("extract", ""),
            "url": page.get("fullurl", ""),
        }

    try:
        result = await asyncio.to_thread(fetch_summary)
        extract = result.get("extract") or "No summary was available."
        if len(extract) > 1200:
            extract = extract[:1197].rsplit(" ", 1)[0] + "…"
        page_url = result.get("url", "")
        link = f"\n\n🔗 {page_url}" if page_url else ""
        await update.effective_message.reply_text(
            f"📚 <b>{escape(result.get('title', topic))}</b>\n\n{escape(extract)}{escape(link)}",
            parse_mode="HTML",
        )
    except Exception:
        await update.effective_message.reply_text("🔍 I couldn’t find that Wikipedia article. Try a more specific topic.")


FONT_ALPHABETS = {
    "bold": ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", "𝗔𝗕𝗖𝗗𝗘𝗙𝗚𝗛𝗜𝗝𝗞𝗟𝗠𝗡𝗢𝗣𝗤𝗥𝗦𝗧𝗨𝗩𝗪𝗫𝗬𝗭𝗮𝗯𝗰𝗱𝗲𝗳𝗴𝗵𝗶𝗷𝗸𝗹𝗺𝗻𝗼𝗽𝗾𝗿𝘀𝘁𝘂𝘃𝘄𝘅𝘆𝘇𝟬𝟭𝟮𝟯𝟰𝟱𝟲𝟕𝟖𝟗"),
    "italic": ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz", "𝘈𝘉𝘊𝘋𝘌𝘍𝘎𝘏𝘐𝘑𝘒𝘓𝘔𝘕𝘖𝘗𝘘𝘙𝘚𝘛𝘜𝘝𝘞𝘟𝘠𝘡𝘢𝘣𝘤𝘥𝘦𝘧𝘨𝘩𝘪𝘫𝘬𝘭𝘮𝘯𝘰𝘱𝘲𝘳𝘴𝘵𝘶𝘷𝘸𝘹𝘺𝘻"),
    "mono": ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", "𝙰𝙱𝙲𝙳𝙴𝙵𝙶𝙷𝙸𝙹𝙺𝙻𝙼𝙽𝙾𝙿𝚀𝚁𝚂𝚃𝚄𝚅𝚆𝚇𝚈𝚉𝚊𝚋𝚌𝚍𝚎𝚏𝚐𝚑𝚒𝚓𝚔𝚕𝚖𝚗𝚘𝚙𝚚𝚛𝚜𝚝𝚞𝚟𝚠𝚡𝚢𝚣𝟶𝟷𝟸𝟹𝟺𝟻𝟼𝟽𝟾𝟿"),
    "bubble": ("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789", "ⒶⒷⒸⒹⒺⒻⒼⒽⒾⒿⓀⓁⓂⓃⓄⓅⓆⓇⓈⓉⓊⓋⓌⓍⓎⓏⓐⓑⓒⓓⓔⓕⓖⓗⓘⓙⓚⓛⓜⓝⓞⓟⓠⓡⓢⓣⓤⓥⓦⓧⓨⓩ⓪①②③④⑤⑥⑦⑧⑨"),
}


def stylize_text(style: str, text: str) -> str:
    source, target = FONT_ALPHABETS[style]
    return text.translate(str.maketrans(source, target))


async def fonts_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("🔤 Font styles: bold, italic, mono, bubble\nExample: /font bold Heavenly Bot")


async def font_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if len(context.args) < 2 or context.args[0].lower() not in FONT_ALPHABETS:
        await fonts_command(update, context)
        return
    style = context.args[0].lower()
    text = " ".join(context.args[1:])
    await update.effective_message.reply_text(stylize_text(style, text))


async def version_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(f"✨ Heavenly Bot {BOT_VERSION}\n🎵 Music • 🎮 Games • 🖼️ Media • 🔤 Fonts")


async def chess_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if chess is None:
        await update.effective_message.reply_text("♟️ Chess is not installed yet. Run sh install.sh and try again.")
        return
    chat_id = update.effective_chat.id
    action = context.args[0].lower() if context.args else "status"
    if action == "start":
        if chat_id in CHESS_GAMES:
            await update.effective_message.reply_text("♟️ A game is already active here. Use /chess stop first.")
            return
        CHESS_GAMES[chat_id] = {"board": chess.Board(), "players": {update.effective_user.id: chess.WHITE}}
        await update.effective_message.reply_text("♟️ Chess game started! You are White. Another player can use /chess join.\n\n" + CHESS_GAMES[chat_id]["board"].unicode(borders=True))
        return
    if action == "stop":
        game = CHESS_GAMES.get(chat_id)
        if game and update.effective_user.id not in game["players"]:
            if not await require_group_admin(update):
                return
        CHESS_GAMES.pop(chat_id, None)
        await update.effective_message.reply_text("🏁 Chess game ended.")
        return
    game = CHESS_GAMES.get(chat_id)
    if action == "join":
        if not game:
            await update.effective_message.reply_text("♟️ Start a game first with /chess start.")
        elif update.effective_user.id in game["players"]:
            await update.effective_message.reply_text("You are already playing this game.")
        elif chess.BLACK not in game["players"].values():
            game["players"][update.effective_user.id] = chess.BLACK
            await update.effective_message.reply_text("♟️ You are Black. White moves first!")
        else:
            await update.effective_message.reply_text("Both sides already have players.")
        return
    if not game:
        await update.effective_message.reply_text("♟️ Start a game with /chess start, then use /chess join.")
        return
    board = game["board"]
    if action == "status":
        await update.effective_message.reply_text(f"♟️ Turn: {'White' if board.turn else 'Black'}\n\n{board.unicode(borders=True)}")
        return
    player_color = game["players"].get(update.effective_user.id)
    if player_color is None:
        await update.effective_message.reply_text("♟️ You are not a player in this game. Use /chess join to take Black.")
        return
    if player_color != board.turn:
        await update.effective_message.reply_text("⏳ It is the other player’s turn.")
        return
    move_text = " ".join(context.args)
    try:
        move = board.parse_san(move_text)
        board.push(move)
        result = "\n🎉 Game over!" if board.is_game_over() else f"\n🎯 {'White' if board.turn else 'Black'} to move."
        await update.effective_message.reply_text(f"♟️ Move played: {move_text}\n\n{board.unicode(borders=True)}{result}")
    except ValueError:
        await update.effective_message.reply_text("🤔 Invalid move. Use chess notation like /chess e4 or /chess Nf3.")


async def grouphelp(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text(
        "🛡️ Group commands (admins only)\n\n"
        "/antispam on|off — delete flood messages and briefly mute offenders\n"
        "/welcome on|off — greet new members\n"
        "/warn — warn a replied-to member; 3 warnings mutes for 10 minutes\n"
        "/warnings — show warnings for a replied-to member\n"
        "/mute — mute a replied-to member for 10 minutes\n"
        "/unmute — restore a replied-to member\n"
        "/kick — remove a replied-to member\n"
        "/ban — permanently ban a replied-to member\n"
        "/unban <user_id> — unban by numeric Telegram ID\n\n"
        "/squid start|stop — start or stop the Red Light, Green Light game\n\n"
        "Reply to a member's message when using moderation commands. "
        "Make Heavenly Bot an admin with delete and restrict permissions."
    )


async def squid_loop(chat_id: int, application: Application) -> None:
    group_state = group_state_for(chat_id)
    try:
        # Start on green, then alternate reliably at the configured interval.
        group_state.squid_red = False
        await application.bot.send_message(chat_id, "🟢 <b>GREEN LIGHT!</b> Talk, dance, and vibe! 🎵", parse_mode="HTML")
        while group_state.squid_active:
            await asyncio.sleep(group_state.squid_interval)
            if not group_state.squid_active:
                break
            group_state.squid_red = not group_state.squid_red
            if group_state.squid_red:
                await application.bot.send_message(chat_id, "🔴 <b>RED LIGHT!</b> Freeze! 🤫", parse_mode="HTML")
            else:
                await application.bot.send_message(chat_id, "🟢 <b>GREEN LIGHT!</b> You’re safe to talk! 🗣️", parse_mode="HTML")
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        LOGGER.warning("Squid Game stopped: %s", exc)
    finally:
        group_state.squid_active = False
        group_state.squid_red = False
        group_state.squid_task = None


async def squid(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    group_state = group_state_for(update.effective_chat.id)
    action = context.args[0].lower() if context.args else "status"
    if action == "start":
        if group_state.squid_active:
            await update.effective_message.reply_text("🦑 Squid Game is already running!")
            return
        group_state.squid_active = True
        group_state.squid_red = False
        interval_arg = context.args[1] if len(context.args) > 1 else "5"
        try:
            group_state.squid_interval = max(1, min(int(interval_arg), 60))
        except ValueError:
            group_state.squid_interval = 5
        group_state.squid_task = asyncio.create_task(squid_loop(update.effective_chat.id, context.application))
        await update.effective_message.reply_text(f"🎮 Squid Game started! Lights change every {group_state.squid_interval}s. Admins are immune. Use /squid stop to end it.")
    elif action == "stop":
        group_state.squid_active = False
        group_state.squid_red = False
        if group_state.squid_task:
            group_state.squid_task.cancel()
            group_state.squid_task = None
        await update.effective_message.reply_text("🏁 Squid Game stopped. Everyone can talk again! 🎉")
    else:
        status = "🔴 RED LIGHT" if group_state.squid_red else "🟢 GREEN LIGHT"
        await update.effective_message.reply_text(f"🎮 Squid Game is {'running' if group_state.squid_active else 'off'}. {status}")


async def antispam(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        await update.effective_message.reply_text("🛡️ Choose a mode: /antispam on or /antispam off")
        return
    group_state = group_state_for(update.effective_chat.id)
    group_state.antispam = context.args[0].lower() == "on"
    save_group_settings(update.effective_chat.id, group_state.antispam, group_state.welcome)
    await update.effective_message.reply_text("🛡️ Anti-spam enabled." if context.args[0].lower() == "on" else "🛡️ Anti-spam disabled.")


async def welcome(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        await update.effective_message.reply_text("👋 Choose a mode: /welcome on or /welcome off")
        return
    group_state = group_state_for(update.effective_chat.id)
    group_state.welcome = context.args[0].lower() == "on"
    save_group_settings(update.effective_chat.id, group_state.antispam, group_state.welcome)
    await update.effective_message.reply_text("👋 Welcome messages enabled." if context.args[0].lower() == "on" else "👋 Welcome messages disabled.")


async def warn(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    user = replied_user(update)
    if not user:
        await update.effective_message.reply_text("⚠️ Reply to the member you want to warn.")
        return
    group_state = group_state_for(update.effective_chat.id)
    count = group_state.warnings.get(user.id, 0) + 1
    group_state.warnings[user.id] = count
    save_warning(update.effective_chat.id, user.id, count)
    if count >= 3:
        try:
            await update.effective_chat.restrict_member(
                user.id,
                permissions=ChatPermissions.no_permissions(),
                until_date=datetime.now(timezone.utc) + timedelta(minutes=10),
            )
            await update.effective_message.reply_text(f"⚠️ {user.mention_html()} reached 3 warnings and is muted for 10 minutes.", parse_mode="HTML")
        except Exception as exc:
            LOGGER.warning("Auto-mute failed: %s", exc)
            await update.effective_message.reply_text(f"⚠️ Warning {count}/3 for {user.mention_html()}.", parse_mode="HTML")
    else:
        await update.effective_message.reply_text(f"⚠️ Warning {count}/3 for {user.mention_html()}.", parse_mode="HTML")


async def warnings(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    user = replied_user(update)
    if not user:
        await update.effective_message.reply_text("📋 Reply to the member whose warnings you want to check.")
        return
    count = group_state_for(update.effective_chat.id).warnings.get(user.id, 0)
    await update.effective_message.reply_text(f"⚠️ {user.mention_html()} has {count}/3 warnings.", parse_mode="HTML")


async def mute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    user = replied_user(update)
    if not user:
        await update.effective_message.reply_text("🔇 Reply to the member you want to mute.")
        return
    try:
        duration = parse_duration(context.args[0], 600) if context.args else 600
        await update.effective_chat.restrict_member(
            user.id,
            permissions=ChatPermissions.no_permissions(),
            until_date=datetime.now(timezone.utc) + timedelta(seconds=duration),
        )
        await update.effective_message.reply_text(f"🔇 Muted {user.mention_html()} for {duration // 60} minutes.", parse_mode="HTML")
    except Exception:
        await update.effective_message.reply_text("I could not mute that member. Check my restrict-members permission.")


async def unmute(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    user = replied_user(update)
    if not user:
        await update.effective_message.reply_text("🔊 Reply to the member you want to unmute.")
        return
    try:
        await update.effective_chat.restrict_member(user.id, permissions=ChatPermissions.all_permissions())
        await update.effective_message.reply_text(f"🔊 Unmuted {user.mention_html()}.", parse_mode="HTML")
    except Exception:
        await update.effective_message.reply_text("I could not unmute that member. Check my restrict-members permission.")


async def kick(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    user = replied_user(update)
    if not user:
        await update.effective_message.reply_text("👢 Reply to the member you want to remove.")
        return
    try:
        await update.effective_chat.ban_member(user.id)
        await update.effective_chat.unban_member(user.id)
        await update.effective_message.reply_text(f"👢 Removed {user.mention_html()}.", parse_mode="HTML")
    except Exception:
        await update.effective_message.reply_text("I could not remove that member. Check my ban-members permission.")


async def ban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    user = replied_user(update)
    if not user:
        await update.effective_message.reply_text("🚫 Reply to the member you want to ban.")
        return
    try:
        await update.effective_chat.ban_member(user.id)
        await update.effective_message.reply_text(f"🚫 Banned {user.mention_html()}.", parse_mode="HTML")
    except Exception:
        await update.effective_message.reply_text("I could not ban that member. Check my ban-members permission.")


async def unban(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    if not context.args or not context.args[0].lstrip("-").isdigit():
        await update.effective_message.reply_text("✅ Usage: /unban <numeric user ID>")
        return
    try:
        await update.effective_chat.unban_member(int(context.args[0]))
        await update.effective_message.reply_text("✅ User unbanned.")
    except Exception:
        await update.effective_message.reply_text("I could not unban that user. Check my ban-members permission.")


async def anti_spam_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update) or not update.effective_message or not update.effective_user:
        return
    group_state = group_state_for(update.effective_chat.id)
    if update.effective_user.is_bot:
        return
    message = update.effective_message
    content = group_content(update.effective_chat.id)
    filters_list = group_filters(update.effective_chat.id)
    locks = content["locks"]
    has_moderation = group_state.antispam or group_state.squid_active or bool(locks) or bool(filters_list)
    if not has_moderation:
        return
    if await is_chat_admin_cached(update.effective_chat, update.effective_user.id):
        return
    # Squid Game and content locks work independently of anti-spam mode.
    if group_state.squid_active and group_state.squid_red:
        try:
            await update.effective_message.delete()
            await update.effective_chat.ban_member(update.effective_user.id)
            await update.effective_chat.unban_member(update.effective_user.id)
            await update.effective_chat.send_message(f"🦑 {update.effective_user.mention_html()} moved during RED LIGHT and was eliminated!", parse_mode="HTML")
        except Exception as exc:
            LOGGER.warning("Squid Game elimination failed: %s", exc)
        return
    text = (message.text or message.caption or "").lower()
    locked = (
        ("links" in locks and TELEGRAM_LINK_RE.search(text))
        or ("stickers" in locks and bool(message.sticker))
        or ("photos" in locks and bool(message.photo))
        or ("videos" in locks and bool(message.video))
        or ("voice" in locks and bool(message.voice))
        or ("media" in locks and any((message.photo, message.video, message.animation, message.audio, message.document, message.voice)))
        or (group_state.antispam and TELEGRAM_LINK_RE.search(text))
        or any(word in text for word in filters_list)
    )
    add_activity(update.effective_chat.id, update.effective_user.id)
    if locked:
        try:
            await message.delete()
        except Exception as exc:
            LOGGER.warning("Locked message could not be deleted: %s", exc)
        return
    if not group_state.antispam:
        return
    now = time.monotonic()
    timestamps = [stamp for stamp in group_state.recent_messages.get(update.effective_user.id, []) if now - stamp < 8]
    timestamps.append(now)
    group_state.recent_messages[update.effective_user.id] = timestamps
    if len(timestamps) < 6:
        return
    try:
        await update.effective_message.delete()
        await update.effective_chat.restrict_member(
            update.effective_user.id,
            permissions=ChatPermissions.no_permissions(),
            until_date=datetime.now(timezone.utc) + timedelta(minutes=1),
        )
    except Exception as exc:
        LOGGER.warning("Anti-spam action failed: %s", exc)


def replied_member(update: Update):
    reply = update.effective_message.reply_to_message
    return reply.from_user if reply and reply.from_user else None


def parse_duration(value: str, default: int = 600) -> int:
    match = re.fullmatch(r"(\d+)(s|m|h|d)?", value.lower())
    if not match:
        return default
    amount = int(match.group(1))
    multiplier = {"s": 1, "m": 60, "h": 3600, "d": 86400}.get(match.group(2) or "m", 60)
    return max(30, min(amount * multiplier, 30 * 86400))


async def group_info(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update):
        await update.effective_message.reply_text("🏘️ This command works inside groups only.")
        return
    chat = update.effective_chat
    try:
        count = await context.bot.get_chat_member_count(chat.id)
    except Exception:
        count = "unknown"
    await update.effective_message.reply_text(
        f"📊 <b>{escape(chat.title or 'Group')}</b>\n🆔 <code>{chat.id}</code>\n👥 Members: {count}\n📅 Created: unavailable (Telegram does not expose group creation dates to bots).",
        parse_mode="HTML",
    )


async def id_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = replied_member(update) or update.effective_user
    await update.effective_message.reply_text(f"🆔 {target.full_name}: <code>{target.id}</code>", parse_mode="HTML")


async def info_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = replied_member(update) or update.effective_user
    try:
        member = await update.effective_chat.get_member(target.id)
        status = member.status
    except Exception:
        status = "unknown"
    await update.effective_message.reply_text(
        f"👤 <b>{escape(target.full_name)}</b>\n🆔 <code>{target.id}</code>\n🔗 @{escape(target.username or 'none')}\n🏷️ Status: {escape(status)}",
        parse_mode="HTML",
    )


async def admins_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update):
        await update.effective_message.reply_text("🏘️ This command works inside groups only.")
        return
    members = await update.effective_chat.get_administrators()
    text = "👑 <b>Admins</b>\n" + "\n".join(f"• {escape(member.user.full_name)}" for member in members)
    await update.effective_message.reply_text(text, parse_mode="HTML")


async def staff_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await admins_command(update, context)


async def report_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update):
        await update.effective_message.reply_text("📝 Reports are for group messages.")
        return
    with sqlite3.connect(DATABASE_PATH) as database:
        setting = database.execute("SELECT reports FROM local_groups WHERE chat_id=?", (update.effective_chat.id,)).fetchone()
    if setting and not setting[0]:
        await update.effective_message.reply_text("🚩 Reporting is disabled by the group admins.")
        return
    target = replied_member(update)
    reason = " ".join(context.args).strip() or "No reason provided"
    try:
        administrators = await update.effective_chat.get_administrators()
        mentions = ", ".join(member.user.mention_html() for member in administrators)
    except Exception:
        mentions = "group admins"
    text = f"🚩 <b>Report</b>\nTarget: {target.mention_html() if target else 'reported message'}\nBy: {update.effective_user.mention_html()}\nReason: {escape(reason)}\n{mentions}"
    reply_id = update.effective_message.reply_to_message.message_id if update.effective_message.reply_to_message else None
    await context.bot.send_message(update.effective_chat.id, text, parse_mode="HTML", reply_to_message_id=reply_id)


async def invite_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    try:
        link = await context.bot.export_chat_invite_link(update.effective_chat.id)
        await update.effective_message.reply_text(f"🔗 Group invite link:\n{link}")
    except Exception:
        await update.effective_message.reply_text("I need permission to invite users to create an invite link.")


async def setrules_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    text = " ".join(context.args).strip()
    if not text:
        await update.effective_message.reply_text("📜 Usage: /setrules <rules text>")
        return
    save_group_content(update.effective_chat.id, rules=text)
    await update.effective_message.reply_text("📜 Group rules saved.")


async def rules_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update):
        await update.effective_message.reply_text("📜 This command works inside groups only.")
        return
    rules = group_content(update.effective_chat.id)["rules"]
    await update.effective_message.reply_text(f"📜 <b>Group rules</b>\n\n{escape(rules)}" if rules else "📜 No rules have been set yet.", parse_mode="HTML")


async def setwelcome_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    text = " ".join(context.args).strip()
    if not text:
        await update.effective_message.reply_text("👋 Usage: /setwelcome <welcome text>")
        return
    save_group_content(update.effective_chat.id, welcome_text=text)
    await update.effective_message.reply_text("👋 Custom welcome saved. Enable it with /welcome on.")


async def setphoto_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    reply = update.effective_message.reply_to_message
    if not reply or not reply.photo:
        await update.effective_message.reply_text("🖼️ Reply to a photo with /setphoto.")
        return
    try:
        await context.bot.set_chat_photo(update.effective_chat.id, reply.photo[-1].file_id)
        save_group_content(update.effective_chat.id, photo_file_id=reply.photo[-1].file_id)
        await update.effective_message.reply_text("🖼️ Group photo updated.")
    except Exception:
        await update.effective_message.reply_text("I could not change the group photo. Check my admin permissions.")


async def settitle_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    title = " ".join(context.args).strip()
    if not title:
        await update.effective_message.reply_text("✏️ Usage: /settitle <new title>")
        return
    try:
        await context.bot.set_chat_title(update.effective_chat.id, title[:128])
        await update.effective_message.reply_text("✏️ Group title updated.")
    except Exception:
        await update.effective_message.reply_text("I could not change the title. Check my admin permissions.")


async def pin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    reply = update.effective_message.reply_to_message
    if not reply:
        await update.effective_message.reply_text("📌 Reply to a message with /pin.")
        return
    try:
        await context.bot.pin_chat_message(update.effective_chat.id, reply.message_id, disable_notification=True)
        await update.effective_message.reply_text("📌 Message pinned.")
    except Exception:
        await update.effective_message.reply_text("I could not pin that message. Check my pin permission.")


async def unpin_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    try:
        command = update.effective_message.text.split()[0].split("@")[0].lower()
        if command == "/unpinall" or (context.args and context.args[0].lower() == "all"):
            await context.bot.unpin_all_chat_messages(update.effective_chat.id)
        elif update.effective_message.reply_to_message:
            await context.bot.unpin_chat_message(update.effective_chat.id, update.effective_message.reply_to_message.message_id)
        else:
            await context.bot.unpin_chat_message(update.effective_chat.id)
        await update.effective_message.reply_text("📌 Unpinned.")
    except Exception:
        await update.effective_message.reply_text("I could not unpin that message. Check my pin permission.")


async def purge_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    reply = update.effective_message.reply_to_message
    if not reply:
        await update.effective_message.reply_text("🧹 Reply to the first message and use /purge <count>.")
        return
    count = min(max(int(context.args[0]) if context.args and context.args[0].isdigit() else 10, 1), 100)
    deleted = 0
    for message_id in range(reply.message_id, reply.message_id + count):
        try:
            await context.bot.delete_message(update.effective_chat.id, message_id)
            deleted += 1
        except Exception:
            pass
    await update.effective_message.reply_text(f"🧹 Deleted {deleted} message(s).")


async def del_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    reply = update.effective_message.reply_to_message
    if not reply:
        await update.effective_message.reply_text("🗑️ Reply to the message you want to delete.")
        return
    try:
        await context.bot.delete_message(update.effective_chat.id, reply.message_id)
        await context.bot.delete_message(update.effective_chat.id, update.effective_message.message_id)
    except Exception:
        try:
            await context.bot.delete_message(update.effective_chat.id, reply.message_id)
        except Exception:
            await update.effective_message.reply_text("I could not delete that message.")


async def lock_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    kind = context.args[0].lower() if context.args else ""
    allowed = {"links", "stickers", "media", "photos", "videos", "voice"}
    if kind not in allowed:
        await update.effective_message.reply_text("🔒 Usage: /lock links|stickers|media|photos|videos|voice")
        return
    content = group_content(update.effective_chat.id)
    locks = content["locks"]
    locks.add(kind)
    save_group_content(update.effective_chat.id, locks=locks)
    await update.effective_message.reply_text(f"🔒 {kind.title()} are now locked.")


async def unlock_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    content = group_content(update.effective_chat.id)
    if context.args and context.args[0].lower() != "all":
        content["locks"].discard(context.args[0].lower())
    else:
        content["locks"].clear()
    save_group_content(update.effective_chat.id, locks=content["locks"])
    await update.effective_message.reply_text("🔓 All locks cleared." if not context.args or context.args[0].lower() == "all" else "🔓 Lock removed.")


async def filter_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    action = context.args[0].lower() if context.args else "list"
    if action == "list":
        words = group_filters(update.effective_chat.id)
        await update.effective_message.reply_text("🧹 Filters: " + (", ".join(words) if words else "none"))
    elif action == "add" and len(context.args) > 1:
        save_filter(update.effective_chat.id, " ".join(context.args[1:]).lower())
        await update.effective_message.reply_text("🧹 Filter added.")
    elif action == "remove" and len(context.args) > 1:
        delete_filter(update.effective_chat.id, " ".join(context.args[1:]).lower())
        await update.effective_message.reply_text("🧹 Filter removed.")
    else:
        await update.effective_message.reply_text("Usage: /filter add <word>, /filter list, or /filter remove <word>")


async def slowmode_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    if not context.args or context.args[0].lower() not in ("on", "off"):
        await update.effective_message.reply_text("⏱️ Usage: /slowmode on [time] or /slowmode off")
        return
    await update.effective_message.reply_text("⏱️ Telegram’s Bot API does not provide a method for bots to change native group slow mode. Use the group’s Telegram settings.")


async def save_note_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    reply = update.effective_message.reply_to_message
    name = " ".join(context.args).strip().lower()
    if not reply or not name:
        await update.effective_message.reply_text("📝 Reply to a message: /save <name>")
        return
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("INSERT OR REPLACE INTO notes (chat_id, name, message_id) VALUES (?, ?, ?)", (update.effective_chat.id, name, reply.message_id))
    await update.effective_message.reply_text(f"📝 Saved note: {name}")


async def notes_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update):
        await update.effective_message.reply_text("📝 Notes work inside groups only.")
        return
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT name FROM notes WHERE chat_id = ? ORDER BY name", (update.effective_chat.id,)).fetchall()
    await update.effective_message.reply_text("📝 Notes: " + (", ".join(row[0] for row in rows) if rows else "none"))


async def get_note_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(context.args).strip().lower()
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        row = database.execute("SELECT message_id FROM notes WHERE chat_id = ? AND name = ?", (update.effective_chat.id, name)).fetchone()
    if not row:
        await update.effective_message.reply_text("📝 Note not found.")
        return
    await context.bot.copy_message(update.effective_chat.id, update.effective_chat.id, row[0])


async def clear_note_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    name = " ".join(context.args).strip().lower()
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        database.execute("DELETE FROM notes WHERE chat_id = ? AND name = ?", (update.effective_chat.id, name))
    await update.effective_message.reply_text("📝 Note deleted.")


async def promote_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    target = replied_member(update)
    if not target:
        await update.effective_message.reply_text("⬆️ Reply to a member with /promote.")
        return
    try:
        await context.bot.promote_chat_member(update.effective_chat.id, target.id, can_manage_chat=True, can_delete_messages=True, can_restrict_members=True, can_invite_users=True, can_pin_messages=True)
        await update.effective_message.reply_text(f"⬆️ Promoted {target.mention_html()}.", parse_mode="HTML")
    except Exception:
        await update.effective_message.reply_text("I could not promote that member. Check my admin permissions.")


async def demote_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    target = replied_member(update)
    if not target:
        await update.effective_message.reply_text("⬇️ Reply to an admin with /demote.")
        return
    try:
        await context.bot.promote_chat_member(update.effective_chat.id, target.id, is_anonymous=False, can_manage_chat=False, can_delete_messages=False, can_manage_video_chats=False, can_restrict_members=False, can_promote_members=False, can_change_info=False, can_invite_users=False, can_pin_messages=False)
        await update.effective_message.reply_text(f"⬇️ Demoted {target.mention_html()}.", parse_mode="HTML")
    except Exception:
        await update.effective_message.reply_text("I could not demote that admin.")


async def unwarn_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not await require_group_admin(update):
        return
    target = replied_member(update)
    if not target:
        await update.effective_message.reply_text("⚠️ Reply to a member with /unwarn.")
        return
    group_state_for(update.effective_chat.id).warnings.pop(target.id, None)
    save_warning(update.effective_chat.id, target.id, 0)
    await update.effective_message.reply_text("✅ Warning removed.")


async def resetwarns_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await unwarn_command(update, context)


async def welcome_new_members(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_group(update) or not group_state_for(update.effective_chat.id).welcome:
        return
    names = ", ".join(member.full_name for member in update.effective_message.new_chat_members[:5])
    template = group_content(update.effective_chat.id)["welcome_text"] or "👋 Welcome, {name}! Type /help to see the menu."
    await update.effective_message.reply_text(template.replace("{name}", names))


FUN_ANSWERS = {
    "truth": ["What hobby would you try if you had a free month?", "What song always improves your mood?", "What is a goal you are quietly proud of?"],
    "dare": ["Send the group your best safe emoji art.", "Describe your day using only three emojis.", "Compliment the last person who chatted."],
    "wyr": ["Would you rather fly or become invisible?", "Would you rather explore space or the deep ocean?", "Would you rather always be early or never wait?"],
    "riddle": [("I have keys but no locks and space but no room. What am I?", "A keyboard."), ("What gets wetter the more it dries?", "A towel."), ("What has hands but cannot clap?", "A clock.")],
    "fact": ["Octopuses have three hearts.", "Honey can remain edible for an extremely long time when sealed.", "Bananas are berries, but strawberries are not botanical berries."],
}


async def simple_fun_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    command = update.effective_message.text.split()[0].split("@")[0].lower().lstrip("/")
    if command == "dice":
        result = random.randint(1, 6)
        text = f"🎲 You rolled <b>{result}</b>!"
    elif command == "flip":
        text = f"🪙 It’s <b>{random.choice(['Heads', 'Tails'])}</b>!"
    elif command in ("truth", "dare", "wyr", "fact"):
        text = f"🎭 {random.choice(FUN_ANSWERS[command])}"
    elif command == "riddle":
        question, answer = random.choice(FUN_ANSWERS["riddle"])
        text = f"🧩 {question}\n\nAnswer: <tg-spoiler>{escape(answer)}</tg-spoiler>"
    elif command == "joke":
        text = random.choice(["😂 Why did the music bot bring a ladder? To reach the high notes!", "🤣 I told my playlist a joke. It skipped the punchline.", "😄 Why was the computer cold? It left its Windows open."])
    elif command == "meme":
        text = "😂 <b>When the queue has 30 songs:</b>\nMe: I’ll listen to one.\nAlso me: /play another one"
    else:
        text = "✨ Try again—the fun menu is ready!"
    await update.effective_message.reply_text(text, parse_mode="HTML")


async def eight_ball_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    answers = ["🎱 Definitely!", "🎱 Probably.", "🎱 Ask again later.", "🎱 The signs are unclear.", "🎱 Not today.", "🎱 Absolutely not!"]
    await update.effective_message.reply_text(random.choice(answers))


async def roast_compliment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = replied_member(update) or update.effective_user
    command = update.effective_message.text.split()[0].split("@")[0].lower()
    if command == "/roast":
        text = random.choice(["Your playlist has more plot twists than a movie. 😄", "You bring legendary side-character energy. 🔥", "Even your loading screen has personality. 😂"])
    else:
        text = random.choice(["You make the chat brighter just by showing up. ✨", "Your energy is genuinely top-tier. 🌟", "You have excellent main-character kindness. 💛"])
    await update.effective_message.reply_text(f"{target.mention_html()} — {text}", parse_mode="HTML")


async def ship_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    first = replied_member(update) or update.effective_user
    second = update.effective_user
    if context.args:
        second_name = " ".join(context.args)
    else:
        second_name = second.full_name
    score = random.randint(30, 99)
    await update.effective_message.reply_text(f"💞 {escape(first.full_name)} + {escape(second_name)} = <b>{score}%</b> compatibility!", parse_mode="HTML")


async def slot_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    icons = ["🍒", "🍋", "⭐", "💎", "7️⃣"]
    roll = [random.choice(icons) for _ in range(3)]
    win = len(set(roll)) == 1 or len(set(roll)) == 2
    await update.effective_message.reply_text("🎰 | " + " | ".join(roll) + " |\n" + ("🎉 Nice win!" if win else "Try again!"))


async def blackjack_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    player = random.randint(12, 21)
    dealer = random.randint(14, 21)
    result = "🎉 You win!" if player > dealer or dealer > 21 else "🤝 Draw!" if player == dealer else "😅 Dealer wins."
    await update.effective_message.reply_text(f"🃏 You: {player}\n🤖 Dealer: {dealer}\n{result}")


async def trivia_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    questions = [("Which planet is known as the Red Planet?", ["Mars", "Venus", "Jupiter"], 0), ("How many sides does a hexagon have?", ["Five", "Six", "Eight"], 1), ("What gas do plants absorb?", ["Oxygen", "Nitrogen", "Carbon dioxide"], 2)]
    question, options, answer = random.choice(questions)
    context.chat_data["trivia_answer"] = answer
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(option, callback_data=f"trivia:{i}")] for i, option in enumerate(options)])
    await update.effective_message.reply_text(f"🧠 <b>Trivia</b>\n{question}", parse_mode="HTML", reply_markup=keyboard)


async def rps_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    choices = ["rock", "paper", "scissors"]
    user = context.args[0].lower() if context.args and context.args[0].lower() in choices else random.choice(choices)
    bot = random.choice(choices)
    result = "draw" if user == bot else "win" if (user, bot) in (("rock", "scissors"), ("paper", "rock"), ("scissors", "paper")) else "lose"
    await update.effective_message.reply_text(f"✊ You: {user}\n🤖 Bot: {bot}\n🏆 {result.title()}! Use /rps rock|paper|scissors.")


async def horoscope_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    sign = context.args[0].title() if context.args else "Your sign"
    await update.effective_message.reply_text(f"🔮 {sign}: Today is a good day to trust your curiosity and take one small positive step.")


async def balance_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    coins, xp, _, _, _ = economy_row(update.effective_chat.id, update.effective_user.id)
    await update.effective_message.reply_text(f"💰 {update.effective_user.first_name}: <b>{coins}</b> coins\n✨ Level {level_for_xp(xp)} • {xp} XP", parse_mode="HTML")


async def daily_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    if not claim_cooldown(chat_id, user_id, "last_daily", 86400, 100, 10):
        await update.effective_message.reply_text("🕒 Daily coins already claimed. Come back tomorrow!")
        return
    await update.effective_message.reply_text("🎁 You claimed 100 coins and 10 XP!")


async def work_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id, user_id = update.effective_chat.id, update.effective_user.id
    earned = random.randint(20, 80)
    if not claim_cooldown(chat_id, user_id, "last_work", 3600, earned, 5):
        await update.effective_message.reply_text("🕒 You’re tired. Work again in about an hour.")
        return
    await update.effective_message.reply_text(f"💼 You earned {earned} coins and 5 XP!")


async def pay_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if len(context.args) < 2 or not context.args[-1].isdigit():
        await update.effective_message.reply_text("💸 Usage: /pay @user <amount>")
        return
    amount = int(context.args[-1])
    if amount <= 0:
        await update.effective_message.reply_text("Amount must be positive.")
        return
    target = replied_member(update)
    if not target and context.args[0].startswith("@"):
        try:
            target = await context.bot.get_chat(context.args[0])
        except Exception:
            target = None
    if not target:
        await update.effective_message.reply_text("Reply to the recipient or use /pay @username <amount>.")
        return
    if not transfer_coins(update.effective_chat.id, update.effective_user.id, target.id, amount):
        await update.effective_message.reply_text("💸 You do not have enough coins.")
        return
    recipient = target.mention_html() if hasattr(target, "mention_html") else escape(getattr(target, "first_name", getattr(target, "full_name", "user")))
    await update.effective_message.reply_text(f"💸 Sent {amount} coins to {recipient}.", parse_mode="HTML")


async def top_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT e.user_id, e.coins FROM economy e WHERE e.chat_id = ? AND COALESCE((SELECT u.ghost FROM local_users u WHERE u.chat_id=e.chat_id AND u.user_id=e.user_id), 0)=0 ORDER BY e.coins DESC LIMIT 10", (update.effective_chat.id,)).fetchall()
    lines = ["💰 <b>Richest users</b>"]
    for index, (user_id, coins) in enumerate(rows, 1):
        try:
            user = await context.bot.get_chat(user_id)
            name = user.full_name
        except Exception:
            name = str(user_id)
        lines.append(f"{index}. {escape(name)} — {coins} coins")
    await update.effective_message.reply_text("\n".join(lines) if rows else "No economy data yet.", parse_mode="HTML")


async def leaderboard_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with DATABASE_LOCK, sqlite3.connect(DATABASE_PATH) as database:
        rows = database.execute("SELECT e.user_id, e.messages FROM economy e WHERE e.chat_id = ? AND COALESCE((SELECT u.ghost FROM local_users u WHERE u.chat_id=e.chat_id AND u.user_id=e.user_id), 0)=0 ORDER BY e.messages DESC LIMIT 10", (update.effective_chat.id,)).fetchall()
    lines = ["📈 <b>Activity leaderboard</b>"]
    for index, (user_id, messages) in enumerate(rows, 1):
        lines.append(f"{index}. <code>{user_id}</code> — {messages} messages")
    await update.effective_message.reply_text("\n".join(lines) if rows else "No activity data yet.", parse_mode="HTML")


async def level_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    coins, xp, daily, work, messages = economy_row(update.effective_chat.id, update.effective_user.id)
    level = level_for_xp(xp)
    await update.effective_message.reply_text(f"✨ Level {level}\nXP: {xp}\nMessages counted: {messages}")


SHOP_ITEMS = {"vip": 500, "lucky": 250, "sticker": 100}


async def shop_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await update.effective_message.reply_text("🛍️ <b>Shop</b>\n• vip — 500 coins\n• lucky — 250 coins\n• sticker — 100 coins\n\nUse /buy <item>.", parse_mode="HTML")


async def buy_command(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    item = context.args[0].lower() if context.args else ""
    if item not in SHOP_ITEMS:
        await update.effective_message.reply_text("🛍️ Choose: vip, lucky, or sticker. Use /shop.")
        return
    price = SHOP_ITEMS[item]
    if not spend_coins(update.effective_chat.id, update.effective_user.id, price):
        await update.effective_message.reply_text(f"You need {price} coins.")
        return
    await update.effective_message.reply_text(f"🛍️ Purchased {item} for {price} coins!")


async def button_callback(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    action = query.data
    # These callbacks are handled by local_features.local_callback in an
    # earlier handler group; stop the general menu handler from adding its
    # unrelated fallback reply as well.
    if action.startswith("localmenu:") or action == "local:verify":
        return
    if action.startswith("category:"):
        category = action.split(":", 1)[1]
        guides = {
            "music": "🎵 MUSIC\n/search <artist or title> — search tracks\n/play <keywords or number> — play or queue music\n/playlist <keywords> — queue a keyword mix\n/queue, /now, /skip, /clear, /shuffle, /remove\n/history, /favorites, /favorite, /unfavorite",
            "discover": "✨ DISCOVER\n/mood <happy|chill|sad|focus|hype|sleep|romantic>\n/discover [artist, song, or style] — recommendations from your favorites or listening\n/randomsong — surprise music mix\n/toptracks, /wrapped — listening stats",
            "games": "🎮 GAMES & EVENTS\n/chess start|join|stop or /chess <move>\n/trivia, /rps, /truth, /dare, /8ball, /dice, /flip\n/slot, /blackjack, /riddle, /wyr, /fact, /joke, /meme\n/event, /events, /giveaway, /lottery, /wheel, /typingrace, /mathrace, /guess",
            "media": "🖼️ MEDIA & INFO\n/img <keywords>, /gif <keywords>, /lyrics <keywords>\nReply to an audio with /lyrics to search its title and artist.\n/wiki <topic>, /quote, /font <style> <text>, /fonts",
            "profile": "👤 PROFILE & ECONOMY\n/profile, /setnickname, /nickname, /setemoji, /setcolor, /setbio\n/balance, /daily, /dailyreward, /work, /pay, /top, /leaderboard, /level\n/shop, /buy, /inventory, /badge, /achievements, /streak",
            "utilities": "⏱️ FOCUS & UTILITIES\n/focus [minutes] — finish for coins and XP; /stopfocus cancels\n/timer <seconds>, /remind <time> <text>\n/poll Question? | Option 1 | Option 2\n/uptime, /server, /storage",
            "admin": "🛡️ GROUP ADMIN\n/grouphelp, /rules, /admins, /staff, /invite, /groupinfo\n/warn, /warns, /unwarn, /mute, /unmute, /kick, /ban, /unban\n/pin, /unpin, /purge, /del, /lock, /unlock, /filter\n/setrules, /setwelcome, /settitle, /setphoto, /antispam, /welcome",
            "security": "🔐 SECURITY & PRIVACY\n/antiraid, /captcha, /verify, /lockdown, /unlockdown, /raidmode\n/ghostmode, /hide, /anon, /confess, /secret, /selfdestruct\n/delete my data, /exportdata",
            "files": "📁 FILES\nReply to a Telegram file and use /upload [name].\n/files, /getfile <name>, /rename <old> <new>, /sharefile @user <name>, /deletefile <name>",
        }
        await query.message.reply_text(guides.get(category, "Use /help to open the command categories."))
        return
    if action.startswith("pick:"):
        try:
            selected_index = int(action.split(":", 1)[1])
            selected_track = context.chat_data["search_results"][selected_index]
            position = await enqueue_track(
                query.message.chat.id,
                selected_track,
                query.from_user.full_name,
                context.application,
            )
            text = f"🎉 Added to the vibe queue!\n🎵 {selected_track.title}\n📍 Position: {position}" if position else "🚦 Queue is full (maximum 8 tracks)."
        except (KeyError, IndexError, ValueError):
            text = "Those search results have expired. Run /search again."
        await query.message.reply_text(text)
        return
    if action.startswith("fav:"):
        try:
            selected_index = int(action.split(":", 1)[1])
            selected_track = context.chat_data["search_results"][selected_index]
            save_favorite(query.message.chat.id, query.from_user.id, selected_track)
            text = f"⭐ Saved to your favorites:\n{selected_track.title}"
        except (KeyError, IndexError, ValueError):
            text = "⭐ Those search results expired. Run /search again."
        await query.message.reply_text(text)
        return
    if action.startswith("favplay:") or action.startswith("favdel:"):
        try:
            position = int(action.split(":", 1)[1])
            favorites = load_favorites(query.message.chat.id, query.from_user.id)
            selected_track = favorites[position]
            if action.startswith("favplay:"):
                queue_position = await enqueue_track(query.message.chat.id, selected_track, query.from_user.full_name, context.application)
                text = f"🎉 Added from favorites!\n🎵 {selected_track.title}\n📍 Position: {queue_position}" if queue_position else "🚦 Queue is full."
            else:
                delete_favorite(query.message.chat.id, query.from_user.id, position)
                text = f"🗑️ Removed from favorites:\n🎵 {selected_track.title}"
        except (IndexError, ValueError):
            text = "⭐ That favorite is no longer available. Run /favorites again."
        await query.message.reply_text(text)
        return
    if action == "queue":
        chat_state = state_for(query.message.chat.id)
        if not chat_state.queue and not chat_state.current:
            text = "📭 Queue is empty."
        else:
            lines = [f"🎶 Now playing: {chat_state.current.title}" if chat_state.current else "⏸️ Nothing playing"]
            lines.extend(f"{index}. 🎵 {track.title}" for index, track in enumerate(chat_state.queue, 1))
            text = "\n".join(lines)
    elif action == "now":
        current = state_for(query.message.chat.id).current
        text = f"🎶 Now playing: {current.title}" if current else "⏸️ Nothing is playing right now."
    elif action == "clear":
        chat_state = state_for(query.message.chat.id)
        chat_state.queue.clear()
        save_queue(query.message.chat.id, chat_state.queue)
        text = "🧹 Queue cleared! Fresh vibes incoming."
    elif action == "skip":
        chat_state = state_for(query.message.chat.id)
        chat_state.queue.clear()
        save_queue(query.message.chat.id, chat_state.queue)
        text = "⏭️ Skipping ahead! Pending tracks cleared." if chat_state.current else "⏭️ Nothing is playing."
    elif action == "shuffle":
        chat_state = state_for(query.message.chat.id)
        random.shuffle(chat_state.queue)
        save_queue(query.message.chat.id, chat_state.queue)
        text = "🔀 Queue shuffled! Let’s mix it up. 🎲" if chat_state.queue else "📭 Queue is empty."
    elif action == "history":
        items = state_for(query.message.chat.id).history
        text = "🕘 Recent tracks:\n" + "\n".join(f"{i}. {title}" for i, title in enumerate(items, 1)) if items else "No tracks played yet."
    elif action == "search_help":
        text = "🔎 Type /search followed by an artist or song name.\nExample: /search Drake One Dance"
    elif action == "play_help":
        text = "▶️ Type /play followed by a song name, result number, or YouTube URL."
    elif action == "playlist_help":
        text = "🎼 Type /playlist followed by keywords, like /playlist chill afrobeats. I’ll search and queue matching tracks. Public YouTube playlist links also work. Queue limit: 8 tracks."
    elif action == "mood_help":
        text = "🌈 Try /mood happy, chill, sad, focus, hype, sleep, or romantic. I’ll find tracks for that vibe."
    elif action == "randomsong_help":
        text = "🎲 Use /randomsong to discover a surprise track mix, then tap a result to queue it."
    elif action == "discover_help":
        text = "✨ Use /discover [artist, song, or style]. With no keywords, I’ll base picks on your favorites or recent listening."
    elif action == "focus_help":
        text = "🧠 Use /focus [minutes] to start a focus session. Finish it for 20 coins and 15 XP, or use /stopfocus to cancel."
    elif action == "wrapped_help":
        text = "📻 Use /wrapped to see this chat’s listening recap and top tracks."
    elif action == "poll_help":
        text = "📊 Create a poll with /poll Question? | Option 1 | Option 2."
    elif action == "remind_help":
        text = "⏰ Set a reminder with /remind 10m drink water. Timers and reminders are cleared if the bot restarts."
    elif action == "timer_help":
        text = "⏱️ Set a timer with /timer 60 (seconds, up to one hour)."
    elif action == "profile_help":
        text = "👤 View your bot profile with /profile. Customize it with /setnickname and /setemoji."
    elif action == "toptracks_help":
        text = "🏆 Use /toptracks to see the most played tracks in this chat."
    elif action == "lyrics_help":
        text = "🎤 Use /lyrics Adele Hello to search by keywords, or reply to an audio/song message with /lyrics."
    elif action == "remove_help":
        text = "➖ Type /remove followed by a queue number."
    elif action == "quote":
        quote_text, author = random.choice(QUOTES)
        text = f"💭 “{quote_text}”\n— {author}"
    elif action == "wiki_help":
        text = "📚 Type /wiki followed by a topic.\nExample: /wiki Black holes"
    elif action == "img_help":
        text = "🖼️ Type /img followed by a subject.\nExample: /img Tokyo skyline"
    elif action == "gif_help":
        text = "🎞️ Type /gif followed by a subject.\nExample: /gif Goku power up"
    elif action == "chess_help":
        text = "♟️ Start with /chess start, then /chess join. Make moves with /chess e4 or /chess Nf3."
    elif action == "font_help":
        text = "🔤 Use /font bold your text, /font italic your text, /font mono your text, or /font bubble your text."
    elif action == "favorites_help":
        text = "⭐ Use /favorites to browse saved songs and /unfavorite <number> to remove one."
    elif action.startswith("trivia:"):
        selected = int(action.split(":", 1)[1])
        correct = context.chat_data.get("trivia_answer")
        text = "✅ Correct answer!" if selected == correct else "❌ Not quite—try another round with /trivia."
    else:
        text = "✨ Use the buttons or type /help for instructions."
    await query.message.reply_text(text)


async def history(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    items = state_for(update.effective_chat.id).history
    await update.message.reply_text("🕘 Recent tracks:\n" + "\n".join(f"{i}. {title}" for i, title in enumerate(items, 1)) if items else "No tracks played yet.")


async def reject_plain_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if update.message and update.message.text and update.effective_chat.type == ChatType.PRIVATE and not update.message.text.startswith("/") and not TELEGRAM_LINK_RE.search(update.message.text):
        await update.message.reply_text("Use the buttons or type /search and /play. Type /help for the menu.")


async def error_handler(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    error = context.error
    LOGGER.error("Unhandled update error: %s", error, exc_info=error)
    if update and update.effective_message:
        try:
            await update.effective_message.reply_text("🛠️ I hit a small error, but I’m still online. Please try again!")
        except Exception as reply_error:
            LOGGER.warning("Could not send error notice: %s", reply_error)


async def telegram_link_notice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not update.message or not update.message.text or not TELEGRAM_LINK_RE.search(update.message.text):
        return
    bot_username = context.bot.username or ""
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton("➕ Add Heavenly Bot to a group", url=f"https://t.me/{bot_username}?startgroup=true")]
    ]) if bot_username else None
    await update.message.reply_text(
        "I can’t automatically join a group or channel from a link. Telegram requires a user or administrator to add the bot.\n\n"
        "Use the button below to add Heavenly Bot, then give it the permissions you need.",
        reply_markup=keyboard,
    )


def main() -> None:
    if not BOT_TOKEN:
        raise SystemExit("BOT_TOKEN is missing. Open .env and set BOT_TOKEN=your-token.")
    if not shutil.which("ffmpeg"):
        raise SystemExit("ffmpeg is missing. In Termux run: pkg install ffmpeg")
    init_database()
    async def configure_bot(application: Application) -> None:
        try:
            await application.bot.set_my_name(name=BOT_NAME)
            await application.bot.set_my_short_description(short_description=f"{BOT_NAME} {BOT_VERSION} • music, games, media")
            await application.bot.set_my_description(
                description="🎵 Music queue • 🖼️ image and GIF search • ♟️ chess • 🔤 fonts • 🛡️ group tools"
            )
            await application.bot.set_my_commands([
                BotCommand("start", "Open Heavenly Bot"),
                BotCommand("search", "Find music"),
                BotCommand("play", "Queue a track"),
                BotCommand("playlist", "Queue a YouTube playlist"),
                BotCommand("mood", "Find music for a mood"),
                BotCommand("randomsong", "Discover a random mix"),
                BotCommand("discover", "Get personalized music picks"),
                BotCommand("focus", "Start a focus session"),
                BotCommand("stopfocus", "Cancel your focus session"),
                BotCommand("wrapped", "Show listening recap"),
                BotCommand("timer", "Set a timer in seconds"),
                BotCommand("remind", "Set a reminder"),
                BotCommand("poll", "Create a group poll"),
                BotCommand("profile", "Show your bot profile"),
                BotCommand("toptracks", "Show this chat’s top tracks"),
                BotCommand("lyrics", "Find lyrics by song keywords"),
                BotCommand("queue", "Show the queue"),
                BotCommand("now", "Show current track"),
                BotCommand("skip", "Skip current track"),
                BotCommand("clear", "Clear the queue"),
                BotCommand("shuffle", "Shuffle the queue"),
                BotCommand("remove", "Remove a queued track"),
                BotCommand("history", "Show recent tracks"),
                BotCommand("help", "Show help"),
                BotCommand("quote", "Get a quote"),
                BotCommand("favorite", "Save a search result"),
                BotCommand("favorites", "Show saved tracks"),
                BotCommand("img", "Download an image"),
                BotCommand("gif", "Download a GIF"),
                BotCommand("wiki", "Search Wikipedia"),
                BotCommand("font", "Style your text"),
                BotCommand("fonts", "Show font styles"),
                BotCommand("chess", "Play chess"),
                BotCommand("grouphelp", "Show group tools"),
                BotCommand("antispam", "Toggle anti-spam"),
                BotCommand("welcome", "Toggle welcome messages"),
                BotCommand("warn", "Warn a member"),
                BotCommand("warnings", "Check warnings"),
                BotCommand("mute", "Mute a member"),
                BotCommand("unmute", "Unmute a member"),
                BotCommand("kick", "Remove a member"),
                BotCommand("ban", "Ban a member"),
                BotCommand("unban", "Unban a user ID"),
                BotCommand("squid", "Start the group game"),
                BotCommand("rules", "Show group rules"),
                BotCommand("admins", "List group admins"),
                BotCommand("staff", "List group staff"),
                BotCommand("report", "Report a message"),
                BotCommand("id", "Show a Telegram ID"),
                BotCommand("info", "Show member info"),
                BotCommand("groupinfo", "Show group info"),
                BotCommand("invite", "Get an invite link"),
                BotCommand("notes", "List group notes"),
                BotCommand("filter", "Manage word filters"),
                BotCommand("balance", "Show your coins"),
                BotCommand("daily", "Claim daily coins"),
                BotCommand("work", "Earn coins"),
                BotCommand("top", "Richest users"),
                BotCommand("level", "Show your level"),
                BotCommand("shop", "Show the shop"),
                BotCommand("trivia", "Play trivia"),
                BotCommand("buy", "Buy a shop item"),
                BotCommand("leaderboard", "Activity leaderboard"),
                BotCommand("meme", "Get a meme"),
                BotCommand("joke", "Get a joke"),
                BotCommand("dice", "Roll a dice"),
                BotCommand("flip", "Flip a coin"),
                BotCommand("rps", "Rock paper scissors"),
                BotCommand("truth", "Truth prompt"),
                BotCommand("dare", "Dare prompt"),
                BotCommand("8ball", "Ask the magic 8-ball"),
                BotCommand("roast", "Friendly roast"),
                BotCommand("compliment", "Get a compliment"),
                BotCommand("ship", "Compatibility game"),
                BotCommand("love", "Love calculator"),
                BotCommand("slot", "Spin the slots"),
                BotCommand("blackjack", "Play blackjack"),
                BotCommand("riddle", "Get a riddle"),
                BotCommand("wyr", "Would you rather"),
                BotCommand("fact", "Get a fact"),
                BotCommand("horoscope", "Daily horoscope"),
                BotCommand("setwelcome", "Set welcome text"),
                BotCommand("setrules", "Set group rules"),
                BotCommand("setphoto", "Set group photo"),
                BotCommand("settitle", "Set group title"),
                BotCommand("pin", "Pin a message"),
                BotCommand("unpin", "Unpin a message"),
                BotCommand("unpinall", "Unpin all messages"),
                BotCommand("purge", "Delete messages"),
                BotCommand("lock", "Lock a message type"),
                BotCommand("unlock", "Unlock messages"),
                BotCommand("filter", "Manage filters"),
                BotCommand("save", "Save a note"),
                BotCommand("get", "Get a note"),
                BotCommand("promote", "Promote a member"),
                BotCommand("demote", "Demote an admin"),
                BotCommand("unwarn", "Remove a warning"),
                BotCommand("warns", "Show warnings"),
                BotCommand("resetwarns", "Reset warnings"),
                BotCommand("slowmode", "Show slow mode help"),
            ])
        except Exception as exc:
            LOGGER.warning("Could not update bot profile: %s", exc)
        await restore_pending_queues(application)

    application = Application.builder().token(BOT_TOKEN).post_init(configure_bot).build()
    # Group -2 runs before the bot's regular handlers (group 0) and the
    # separately registered local feature handlers (group -1).
    application.add_handler(MessageHandler(filters.COMMAND, command_cooldown_guard), group=-2)
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("menu", start))
    application.add_handler(CommandHandler("help", help_command))
    application.add_handler(CommandHandler("commands", help_command))
    application.add_handler(CommandHandler("search", search))
    application.add_handler(CommandHandler("play", play))
    application.add_handler(CommandHandler("playlist", playlist_command))
    application.add_handler(CommandHandler("mood", mood_command))
    application.add_handler(CommandHandler("randomsong", randomsong_command))
    application.add_handler(CommandHandler("discover", discover_command))
    application.add_handler(CommandHandler("focus", focus_command))
    application.add_handler(CommandHandler("stopfocus", stopfocus_command))
    application.add_handler(CommandHandler("wrapped", wrapped_command))
    application.add_handler(CommandHandler("timer", timer_command))
    application.add_handler(CommandHandler("remind", remind_command))
    application.add_handler(CommandHandler("poll", poll_command))
    application.add_handler(CommandHandler("profile", profile_command))
    application.add_handler(CommandHandler("toptracks", toptracks_command))
    application.add_handler(CommandHandler("lyrics", lyrics_command))
    application.add_handler(CommandHandler("queue", queue_command))
    application.add_handler(CommandHandler("now", now_command))
    application.add_handler(CommandHandler("status", now_command))
    application.add_handler(CommandHandler("version", version_command))
    application.add_handler(CommandHandler("skip", skip))
    application.add_handler(CommandHandler("clear", clear))
    application.add_handler(CommandHandler("shuffle", shuffle))
    application.add_handler(CommandHandler("remove", remove))
    application.add_handler(CommandHandler("history", history))
    application.add_handler(CommandHandler("quote", quote_command))
    application.add_handler(CommandHandler("favorite", favorite_command))
    application.add_handler(CommandHandler("favorites", favorites_command))
    application.add_handler(CommandHandler("unfavorite", unfavorite_command))
    application.add_handler(CommandHandler(["img", "image"], media_search_command))
    application.add_handler(CommandHandler("download", media_command))
    application.add_handler(CommandHandler("gif", media_search_command))
    application.add_handler(CommandHandler("wiki", wiki_command))
    application.add_handler(CommandHandler("font", font_command))
    application.add_handler(CommandHandler("fonts", fonts_command))
    application.add_handler(CommandHandler("chess", chess_command))
    application.add_handler(CommandHandler("grouphelp", grouphelp))
    application.add_handler(CommandHandler("antispam", antispam))
    application.add_handler(CommandHandler("welcome", welcome))
    application.add_handler(CommandHandler("warn", warn))
    application.add_handler(CommandHandler("warnings", warnings))
    application.add_handler(CommandHandler("mute", mute))
    application.add_handler(CommandHandler("unmute", unmute))
    application.add_handler(CommandHandler("kick", kick))
    application.add_handler(CommandHandler("ban", ban))
    application.add_handler(CommandHandler("unban", unban))
    application.add_handler(CommandHandler("squid", squid))
    application.add_handler(CommandHandler("rules", rules_command))
    application.add_handler(CommandHandler("admins", admins_command))
    application.add_handler(CommandHandler("staff", staff_command))
    application.add_handler(CommandHandler("report", report_command))
    application.add_handler(CommandHandler("id", id_command))
    application.add_handler(CommandHandler("info", info_command))
    application.add_handler(CommandHandler("groupinfo", group_info))
    application.add_handler(CommandHandler("invite", invite_command))
    application.add_handler(CommandHandler("setrules", setrules_command))
    application.add_handler(CommandHandler("setwelcome", setwelcome_command))
    application.add_handler(CommandHandler("setphoto", setphoto_command))
    application.add_handler(CommandHandler("settitle", settitle_command))
    application.add_handler(CommandHandler("pin", pin_command))
    application.add_handler(CommandHandler("unpin", unpin_command))
    application.add_handler(CommandHandler("unpinall", unpin_command))
    application.add_handler(CommandHandler("purge", purge_command))
    application.add_handler(CommandHandler("del", del_command))
    application.add_handler(CommandHandler("lock", lock_command))
    application.add_handler(CommandHandler("unlock", unlock_command))
    application.add_handler(CommandHandler("slowmode", slowmode_command))
    application.add_handler(CommandHandler("filter", filter_command))
    application.add_handler(CommandHandler("notes", notes_command))
    application.add_handler(CommandHandler("save", save_note_command))
    application.add_handler(CommandHandler("get", get_note_command))
    application.add_handler(CommandHandler("promote", promote_command))
    application.add_handler(CommandHandler("demote", demote_command))
    application.add_handler(CommandHandler("unwarn", unwarn_command))
    application.add_handler(CommandHandler("warns", warnings))
    application.add_handler(CommandHandler("resetwarns", resetwarns_command))
    application.add_handler(CommandHandler("meme", simple_fun_command))
    application.add_handler(CommandHandler("joke", simple_fun_command))
    application.add_handler(CommandHandler("dice", simple_fun_command))
    application.add_handler(CommandHandler("flip", simple_fun_command))
    application.add_handler(CommandHandler("rps", rps_command))
    application.add_handler(CommandHandler("truth", simple_fun_command))
    application.add_handler(CommandHandler("dare", simple_fun_command))
    application.add_handler(CommandHandler("8ball", eight_ball_command))
    application.add_handler(CommandHandler("roast", roast_compliment))
    application.add_handler(CommandHandler("compliment", roast_compliment))
    application.add_handler(CommandHandler("ship", ship_command))
    application.add_handler(CommandHandler("love", ship_command))
    application.add_handler(CommandHandler("slot", slot_command))
    application.add_handler(CommandHandler("blackjack", blackjack_command))
    application.add_handler(CommandHandler("trivia", trivia_command))
    application.add_handler(CommandHandler("riddle", simple_fun_command))
    application.add_handler(CommandHandler("wyr", simple_fun_command))
    application.add_handler(CommandHandler("fact", simple_fun_command))
    application.add_handler(CommandHandler("horoscope", horoscope_command))
    application.add_handler(CommandHandler("balance", balance_command))
    application.add_handler(CommandHandler("daily", daily_command))
    application.add_handler(CommandHandler("work", work_command))
    application.add_handler(CommandHandler("pay", pay_command))
    application.add_handler(CommandHandler("top", top_command))
    application.add_handler(CommandHandler("leaderboard", leaderboard_command))
    application.add_handler(CommandHandler("level", level_command))
    application.add_handler(CommandHandler("shop", shop_command))
    application.add_handler(CommandHandler("buy", buy_command))
    application.add_handler(CallbackQueryHandler(button_callback))
    application.add_handler(MessageHandler(filters.StatusUpdate.NEW_CHAT_MEMBERS, welcome_new_members))
    application.add_handler(MessageHandler(filters.ALL & ~filters.COMMAND, anti_spam_message))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, telegram_link_notice))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, reject_plain_text))
    application.add_error_handler(error_handler)
    from local_features import register_local_features
    register_local_features(application)
    LOGGER.info("Bot started")
    event_loop = asyncio.new_event_loop()
    asyncio.set_event_loop(event_loop)
    try:
        application.run_polling(
            allowed_updates=Update.ALL_TYPES,
            bootstrap_retries=-1,
            poll_interval=1.0,
        )
    finally:
        event_loop.close()


if __name__ == "__main__":
    main()
